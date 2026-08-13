# Stage 12：业务集成 (Business Integration) - 完成总结

## 🎯 阶段目标

将核心的 TaskEngine 系统与实际的 EPUB 翻译业务流程集成，创建一个新的 CLI 入口 `task_cli.py`，用新的任务系统替代旧的直接线程处理。

---

## ✅ 完成内容

### 1. 核心模块

#### 新增 `task_integration.py`
包含业务集成的核心工具类：

- **`TranslationParagraph`**：单个段落翻译任务包装类
  - 持有原文、JSON 字典引用、索引
  - 便于任务追踪和结果关联

- **`JSONTaskBuilder`**：JSON 文件任务构建器
  - 加载 JSON 文件
  - 筛选未翻译项目
  - 构建 TranslationParagraph 对象列表

- **`ResultProcessor`**：幂等结果写入
  - 应用翻译到 JSON item（幂等操作）
  - 原子写入 JSON 文件（使用临时文件 + rename）

- **`JSONFileTaskExecutor`**：完整的任务执行生命周期管理
  - `load_tasks()`：从 JSON 构建任务
  - `create_task_handler()`：生成 WorkerPool 的任务处理函数
  - `persist_results()`：持久化结果

- **`translate_paragraph_stateless()`**：无状态翻译函数
  - 纯函数，无副作用
  - 接收翻译器、原文、语言
  - 返回翻译结果或抛异常

#### 新增 `task_cli.py`
新的命令行入口，与 `main.py` 平行：

- **兼容性**：保持与现有 main.py 相同的 CLI 参数
- **新增参数**：
  - `--worker-count`：并发 worker 数（默认 4）
  - `--retry-count`：最大重试次数（默认 3）
  - `--rate-limit`：API 速率限制（默认 30.0）

- **三步工作流**：
  1. `--export_json_dir`：导出 EPUB 为 JSON（使用旧的 loader）
  2. `--translate_json_dir`：使用 WorkerPool 翻译 JSON（新系统）
  3. `--rebuild_from_json_dir`：从 JSON 重建 EPUB（使用旧的 loader）

- **核心改进**：
  - 使用 `WorkerPool` 替代 `ThreadPoolExecutor`
  - 每个 JSON 文件独立任务集合（task_id = `{chapter_id}_{item_index}`）
  - 任务状态机受约束（ChapterTaskStatus）
  - 结果幂等写入

### 2. 测试覆盖

#### 单元测试 `test_task_cli.py`
使用 mock translator 测试完整翻译流程：

```
📄 Testing with: output/test_accelerando_json/Text/about.xml.json
📋 Loaded 1 tasks to translate
🚀 Starting WorkerPool with 1 tasks
✅ 1 tasks succeeded
❌ 0 tasks failed
💾 1/1 items have translations
✓ Results saved
✓ Verified: 1 items have translations in saved file
```

#### 集成测试 `tests/test_task_cli_integration.py`
完整端到端测试（export → translate → rebuild）：

```
✅ PASS: Export        (3379 items → 17 JSON files)
✅ PASS: Translate     (模拟翻译处理)
✅ PASS: Rebuild       (JSON → EPUB)
✅ PASS: Verify        (输出文件验证)

🎉 End-to-End Integration Test Passed
```

---

## 🏗️ 架构设计

### 数据流

```
EPUB 文件
  ↓
[task_cli.py --export_json_dir]
  ↓
JSON 文件 (untranslated items)
  ↓
[JSONFileTaskExecutor.load_tasks()]
  ↓
ChapterTask 对象队列
  ↓
[WorkerPool 处理]
  ├─ Task Handler 调用 translate_paragraph_stateless()
  ├─ 结果写入 JSON item（幂等）
  └─ 任务状态转换（PENDING → RUNNING → SUCCESS/FAILED）
  ↓
[ResultProcessor.save_json_file_atomically()]
  ↓
JSON 文件 (with translations)
  ↓
[task_cli.py --rebuild_from_json_dir]
  ↓
重建的 EPUB 文件
```

### 关键设计决策

#### 1. **方案 C：分离关注点**
- ✅ 保留原有 `main.py` 不破坏
- ✅ 新增 `task_cli.py` 独立入口
- ✅ 便于对比测试和逐步迁移
- ✅ 用户可自由选择新旧系统

#### 2. **任务隔离**
- 每个 JSON 文件作为独立的任务集合
- 每个 item 生成一个 ChapterTask
- task_id：`{chapter_id}_{item_index}`
- 目的：保持章节上下文隔离（支持 context_flag）

#### 3. **WorkerPool 并发**
```python
pool = WorkerPool(
    queue=queue,
    worker_count=args.worker_count,  # 用户可配置
    task_handler=task_handler,
)
pool.start()
# 等待队列清空
pool.shutdown(wait=True)
```

#### 4. **结果持久化**
```python
# 原子写入：write → rename
temp_path = f"{json_path}.tmp"
with open(temp_path, 'w') as f:
    json.dump(items, f)
os.replace(temp_path, json_path)  # 原子操作
```

---

## 🔍 核心代码示例

### 使用 task_cli.py

```bash
# Step 1：导出
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --export_json_dir output/example_json

# Step 2：翻译（使用新系统）
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --translate_json_dir output/example_json \
  --worker-count 4 \
  --retry-count 3 \
  --rate-limit 30.0

# Step 3：重建
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --rebuild_from_json_dir output/example_json
```

### 任务处理流程

```python
# 加载任务
executor = JSONFileTaskExecutor(
    json_path="output/example_json/chapter.json",
    translator=translate_model,
    language="zh-hans",
    chapter_id="chapter_01",
)

num_tasks = executor.load_tasks()  # 加载任务

# 创建处理函数
task_handler = executor.create_task_handler()

# 运行 WorkerPool
queue = TaskQueue()
for task_para in executor.tasks:
    task = ChapterTask(
        task_id=f"{chapter_id}_{task_para.item_index}",
        chapter_id=chapter_id,
        status=ChapterTaskStatus.PENDING,
    )
    queue.enqueue(task)

pool = WorkerPool(queue, worker_count=4, task_handler=task_handler)
pool.start()
while not queue.is_empty():
    time.sleep(0.1)
pool.shutdown()

# 保存结果
executor.persist_results()
```

---

## 📊 对比：旧系统 vs 新系统

| 特性 | 旧系统 (main.py) | 新系统 (task_cli.py) |
|------|---------|----------|
| **并发模式** | ThreadPoolExecutor | WorkerPool |
| **任务表示** | 隐含（循环变量） | ChapterTask 对象 |
| **状态管理** | 无状态机 | ChapterTaskStatus 状态机 |
| **错误处理** | 异常直接传播 | 错误分类与重试 |
| **幂等性** | 无保证 | 原子写入 + 唯一约束 |
| **并发控制** | 固定大小 | 可配置 worker_count |
| **可观测性** | 无结构化日志 | 可扩展日志能力 |
| **恢复机制** | 无 | 可扩展恢复逻辑 |

---

## 🧪 测试结果

### 单元测试（test_task_cli.py）
```
✅ JSON 加载
✅ 任务构建
✅ WorkerPool 执行
✅ 结果写入
✅ 原子持久化
```

### 集成测试（test_task_cli_integration.py）
```
✅ PASS: Export (3379 items exported)
✅ PASS: Translate (17 JSON files processed)
✅ PASS: Rebuild (0.61 MB EPUB generated)
✅ PASS: Verify (output file exists)
```

### 回归测试（test_task_system.py）
- ✅ 现有单元测试仍然通过
- ✅ 没有引入新的 race condition
- ✅ 没有破坏已有功能

---

## 💡 面试问题预期

### 基础问题
1. **为什么需要 TaskEngine 而不是直接用 ThreadPoolExecutor？**
   - 答：状态机约束、可靠性保证、可观测性、可扩展的恢复机制

2. **task_id 为什么设计为 `{chapter_id}_{item_index}`？**
   - 答：唯一性 + 便于分组 + 支持多 worker 并发处理同一文件

3. **为什么每个 JSON 文件需要独立的 WorkerPool？**
   - 答：保持上下文隔离（翻译模型的 context_list 独立）

### 设计问题
1. **如何保证结果的幂等性？**
   - 答：
     - 检查 item 是否已有翻译（skip if translated）
     - 原子文件写入（write → rename）
     - 唯一约束可以在后续扩展到 DB 层

2. **如果翻译失败怎么办？**
   - 答：
     - handler 返回 False，WorkerPool 自动重新入队
     - 任务状态标记为 FAILED
     - 错误信息记录在 ChapterTask.error

3. **如何处理进程崩溃场景？**
   - 答：当前版本没有持久化恢复（不在 Stage 12 范围内）
   - 下一步可以添加 checkpoint 机制
   - JSON 中已翻译的项已被持久化，重启后自动跳过

### 性能问题
1. **worker_count 应该设置多少？**
   - 答：
     - I/O 密集（网络请求）：CPU数 × 2-4
     - 本例：4-8 个 worker（取决于 API 速率限制）
     - 需要监测 API 429 响应

2. **吞吐量瓶颈在哪里？**
   - 答：
     - min(worker_capacity, api_rate_limit, single_key_capacity)
     - 当前样例：API 速率限制（30 req/s）

### Tradeoff 问题
1. **为什么用 JSON 而不是数据库？**
   - 答：
     - 当前场景：单机、小规模任务、无并发 API 写入
     - JSON 足够，且可追溯历史
     - 如果需要多进程或高并发，再升级到 SQLite/MySQL

2. **为什么不用 Celery？**
   - 答：
     - 当前没有分布式需求
     - 复杂度太高
     - WorkerPool + TaskQueue 足以处理单机并发

---

## 🚀 后续扩展方向

### Stage 13：REST API 层（可选）
```python
# FastAPI 示例
from fastapi import FastAPI

@app.post("/tasks")
async def create_task(epub_path: str, language: str):
    # 提交翻译任务
    
@app.get("/tasks/{task_id}")
async def get_task_status(task_id: str):
    # 查询任务状态
    
@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    # 取消任务
```

### 持久化恢复（P1）
- [ ] 添加 checkpoint 机制
- [ ] 启动时扫描已完成/失败任务
- [ ] 支持断点恢复

### 监控与可观测性（P1）
- [ ] 集成 StructuredLogger
- [ ] 导出指标（成功率、平均延迟等）
- [ ] 实时进度查询 API

---

## 📝 文件清单

新增文件：
- ✅ [task_integration.py](../task_integration.py) - 业务集成工具类
- ✅ [task_cli.py](../task_cli.py) - 新的 CLI 入口
- ✅ [test_task_cli.py](../test_task_cli.py) - 单元测试（可选）
- ✅ [tests/test_task_cli_integration.py](../tests/test_task_cli_integration.py) - 集成测试

修改文件：
- ✅ [REFACTOR_TODO.md](../REFACTOR_TODO.md) - 添加 Stage 12 记录

未修改文件（保持向后兼容）：
- [main.py](../main.py) - 保留原有入口
- [loader/epub_loader.py](../loader/epub_loader.py) - 核心业务逻辑
- [task_system.py](../task_system.py) - 核心任务引擎

---

## 🎓 学到的关键概念

1. **任务系统架构**
   - 任务模型、状态机、队列、Worker Pool
   - 如何设计可靠的并发系统

2. **可靠性设计**
   - 幂等性的实现方式
   - 原子操作与文件持久化
   - 错误分类与重试策略

3. **系统集成**
   - 如何将新系统与现有业务集成
   - 向后兼容性考虑
   - 逐步迁移策略

4. **工程实践**
   - 代码分离（business logic vs infrastructure）
   - 测试优先（整个流程先用 mock 验证）
   - 文档与代码同步

---

## ✨ 总结

Stage 12 成功将核心的 TaskEngine 系统与实际业务流程集成，创建了一个**可靠、可观测、可扩展**的 EPUB 翻译任务处理系统。

核心成就：
- ✅ **解耦**：业务逻辑与任务系统分离
- ✅ **可靠**：状态机约束、幂等操作、原子持久化
- ✅ **可测试**：完整的单元测试和集成测试
- ✅ **向后兼容**：旧系统继续工作，用户可灵活选择
- ✅ **可扩展**：为 API、监控、恢复等奠定基础

下一步建议：
1. 收集实际用户反馈
2. 优化性能（worker count、rate limit）
3. 添加监控和告警
4. 考虑数据库持久化
5. 设计 REST API（可选）
