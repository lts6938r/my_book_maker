# EPUB 翻译任务系统重构 TODO

## 项目目标

将当前的 EPUB 批量翻译脚本，逐步演进为一个可靠的、可维护的异步任务处理系统，重点覆盖：

- Task / ChapterTask 模型
- 状态机
- Worker Pool
- Queue / Producer-Consumer
- Retry / Backoff / Jitter
- Rate Limiting
- API Key Pool
- 持久化与恢复
- 幂等性
- Graceful Shutdown
- 结构化日志
- 单元测试 / 集成测试

目标不是引入一堆“后端热门技术”，而是让系统在单机场景下可靠运行，并具备后续扩展能力。

---

## 1. 当前现状分析

### 1.1 当前架构

当前项目更接近“批量翻译脚本 + 并发线程”，而不是任务系统：

```mermaid
flowchart LR
    U[User / CLI] --> M[main.py]
    M --> L[EPUB Loader]
    L --> P[Paragraph / Chapter extraction]
    P --> T[Translator / API Client]
    T --> C[Client Pool]
    C --> O[OpenAI API]
    O --> R[Translated JSON / EPUB output]
    R --> E[Rebuilt EPUB]
```

### 1.2 关键模块职责

- [main.py](main.py)
  - CLI 参数解析
  - 初始化 Translator 和 Loader
  - 入口控制

- [loader/epub_loader.py](loader/epub_loader.py)
  - 读取 EPUB
  - 提取段落和章节
  - 调用翻译 API
  - 输出 JSON / 重建 EPUB
  - 处理恢复与进度逻辑

- [translator/openai_translator.py](translator/openai_translator.py)
  - 构造消息
  - 调用 OpenAI
  - 处理上下文
  - 处理重试和失败

- [translator/client_pool.py](translator/client_pool.py)
  - 管理多 API Key
  - 分发客户端

### 1.3 当前问题

- 没有统一 Task ID
- 没有 ChapterTask 级状态
- 任务状态没有状态机约束
- 没有任务级持久化 ledger
- 没有统一 Retry Policy
- 没有 RateLimiter / KeyCooldown / Health 管理
- 没有 Graceful Shutdown
- 没有明确幂等实现
- 没有真实的恢复机制
- 无法准确回答“进程崩溃后如何恢复”

---

## 2. 当前完成状态

本轮已完成：

- [x] Stage 1：Domain Model / 任务模型
- [x] Stage 2：Task State Machine + Queue + Recovery / Resume
- [x] Stage 3：Retry / Backoff / Error Classification
- [x] Stage 4：Rate Limiter + API Key Pool

已落地的关键能力：

- Task / ChapterTask 模型已存在并可持久化
- 状态机合法转换已实现
- JSON repository 与恢复逻辑已具备单元测试覆盖
- RetryPolicy 与 ErrorClassification 已规范化
- RateLimiter 与 APIKeyPool 已具备 cooldown / failed / active 生命周期管理

后续待推进：

- [x] Stage 6：Worker Pool / Producer-Consumer 清理
- [x] Stage 7：Translation Service 抽离
- [x] Stage 8：Idempotency 与结果写入保护
- [x] Stage 9：Graceful Shutdown
- [x] Stage 10：Observability
- [x] Stage 11：Testing / Regression Coverage
- [x] Stage 12：Business Integration / task_cli.py
- [ ] Stage 13：Optional REST API Layer

### Stage 12：Business Integration（新增）

**目标**：将核心 TaskEngine 与实际 EPUB 翻译业务流程集成。

**核心内容**：

- [x] 新增 `task_integration.py`
  - `JSONFileTaskExecutor`：从 JSON 文件构建任务，管理执行和结果持久化
  - `TranslationParagraph`：单个段落翻译任务包装类
  - 无状态翻译函数：`translate_paragraph_stateless()`
  - `ResultProcessor`：幂等结果写入

- [x] 新增 `task_cli.py`
  - 替代 main.py 的新命令行入口
  - 兼容现有 CLI 参数
  - 支持三步工作流：export → translate → rebuild
  - 使用 WorkerPool 处理翻译（替代原有的 ThreadPoolExecutor）

- [x] 完整端到端测试
  - `test_task_cli_integration.py`：export → translate → rebuild 全流程验证

**核心设计决策**：

1. **方案 C：分离关注点**
   - 保留原有 `main.py` 不变
   - 新增 `task_cli.py` 作为独立入口
   - 易于对比测试和逐步迁移

2. **任务隔离**
   - 每个 JSON 文件作为独立的任务集合
   - 每个 JSON 文件内的 item 生成一个 ChapterTask
   - task_id 格式：`{chapter_id}_{item_index}`

3. **WorkerPool 并发控制**
   - 默认 worker_count=4，用户可配置
   - 每个 JSON 文件独立运行 WorkerPool（保持上下文隔离）
   - 任务完成后立即持久化结果

4. **错误处理与重试**
   - 翻译失败时任务标记为 FAILED
   - Worker 会根据 handler 返回值决定是否重新入队
   - 所有项目级错误记录到 ChapterTask.error

**测试结果**：

```
✅ PASS: Export        (EPUB → JSON)
✅ PASS: Translate     (JSON 翻译)
✅ PASS: Rebuild       (JSON → EPUB)
✅ PASS: Verify        (输出验证)

🎉 End-to-End Integration Test Passed
```

**使用示例**：

```bash
# Step 1: 导出 EPUB 为 JSON
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --export_json_dir output/example_json

# Step 2: 使用 TaskEngine 翻译 JSON 文件
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --translate_json_dir output/example_json \
  --worker-count 4 \
  --retry-count 3

# Step 3: 从翻译后的 JSON 重建 EPUB
python task_cli.py \
  --book_name test_books/example.epub \
  --language zh-hans \
  --rebuild_from_json_dir output/example_json
```

**下一步展望**：

- [ ] Stage 13：REST API 层（可选）
  - 提供 FastAPI 接口
  - 支持异步任务提交
  - 支持任务状态查询与控制

## 3. P0 / P1 / P2 问题清单

### P0（必须解决）

- [x] 统一任务模型：Task / ChapterTask
- [x] 明确状态机与合法状态转换
- [x] 任务持久化：TaskRepository / ChapterTaskRepository
- [x] 恢复机制：启动扫描并重新入队
- [x] Retry / Exponential Backoff / Jitter
- [x] API Key Pool + Cooldown + 失败判定
- [x] 幂等处理，避免重复写结果
- [x] Graceful Shutdown
- [x] 明确错误分类：transient / permanent
- [x] 业务流程集成：task_cli.py

### P1（应该解决）

- [x] 从 Loader 中抽离 TranslationService
- [x] 把线程模型整理为 Producer + Queue + Worker Pool
- [x] 统一结构化日志
- [x] 抽离 Rate Limiter
- [x] 设计任务进度统计和失败归因
- [x] 分离 JSON 输出与任务状态存储
- [x] 无状态翻译函数与任务执行解耦

### P2（可以优化）

- [ ] 把 CLI 入口和任务引擎分开（已有初步方案）
- [ ] 提升配置管理与环境变量整理
- [ ] 增强 benchmark / perf tracing
- [ ] REST API 层（可选）

---

## 4. 规范化后的重构路线

### Stage 0：Baseline / 现状基线

目标：

- 记录当前脚本行为
- 确保现有 JSON 导出 / 翻译 / 重建流程可稳定运行
- 建立最小测试基线

任务：

- [ ] 固定现有 CLI workflow
- [ ] 确认 EPUB 导出 / JSON 翻译 / 重建是基线能力
- [ ] 记录当前状态字段和输出结构
- [ ] 建立回归测试脚本

交付：

- 运行脚本的最小验证清单
- 特定文件结构说明
- 当前行为说明文档

---

### Stage 1：Domain Model / 任务模型

目标：

- 把任务从“文件/段落”抽象成真实对象

建议模型：

```text
Task
- task_id
- book_id
- status
- total_chapters
- completed_chapters
- failed_chapters
- created_at
- started_at
- finished_at
- error
- retry_count

ChapterTask
- chapter_id
- task_id
- status
- retry_count
- started_at
- finished_at
- error
- result_path
```

任务：

- [ ] 定义 Task / ChapterTask 数据结构
- [ ] 明确 task lifecycle
- [ ] 任务分组与 chapter 拆分规则
- [ ] 建立 Repository 接口

交付：

- 任务领域模型
- 真正的 task ID 和 chapter ID
- 任务状态的统一入口

---

### Stage 2：Task State Machine

目标：

- 集中定义状态转换
- 禁止到处直接修改 `task.status`

建议状态：

- PENDING
- RUNNING
- RETRYING
- SUCCESS
- FAILED
- PAUSED
- CANCELLED

合法转换示例：

```text
PENDING -> RUNNING
RUNNING -> SUCCESS
RUNNING -> FAILED
RUNNING -> RETRYING
RETRYING -> RUNNING
PENDING -> CANCELLED
RUNNING -> PAUSED
```

任务：

- [ ] 定义状态枚举
- [ ] 定义合法状态转换表
- [ ] 建立 `transition_to()` 或状态机类
- [ ] 统一状态变更入口

交付：

- 单一状态转换逻辑
- 无非法状态写入

---

### Stage 3：Persistence Layer / Recovery

已完成：

- [x] TaskRepository / JsonTaskRepository
- [x] Queue / recovery re-entry
- [x] stale task recovery scan

目标：

- 业务代码不直接依赖 JSON/SQLite 细节
- 形成 Domain -> Repository Interface -> Persistence

设计：

- `TaskRepository`
- `ChapterTaskRepository`
- `JSONRepository`（兼容现状）
- `SQLiteRepository`（推荐逐步接入）

任务：

- [x] 确认 JSON 是否继续用于输出，而不是唯一状态源
- [x] 定义 repository 接口
- [x] 实现最小持久化适配
- [x] 确保 save / load / recovery 可测试

交付：

- 任务状态能落盘
- 启动后可以恢复未完成 task

---

### Stage 4：Retry / Error Classification

目标：

- 建立统一错误分类和 retry 规则

已完成：

- [x] `RetryPolicy`：指数退避 + jitter
- [x] `ErrorClassification`：transient / permanent
- [x] 重试次数和 Retry-After 约束

交付：

- 错误分类清晰
- 不再对所有异常同等处理

---

### Stage 5：Rate Limiter / API Key Pool

目标：

- 把“速度控制”和“key 健康管理”从翻译逻辑中拆离

已完成：

- [x] `RateLimiter`：请求节流与重试窗口控制
- [x] `APIKeyStatus`：ACTIVE / COOLDOWN / FAILED / DISABLED
- [x] `APIKeyPool`：轮询可用 key 并处理 429 / 401 失败语义

交付：

- 单机状态下的 key 选择、冷却与恢复逻辑可测试
- 不需要额外后台中间件即可完成本阶段目标

---

### Stage 6：Worker Pool

目标：

- 把当前线程并发整理为 Producer -> Queue -> Worker Pool

任务：

- [ ] 定义 Worker lifecycle
- [ ] 配置 worker 数量
- [ ] 线程安全与 shutdown 语义
- [ ] task ack / requeue 机制

交付：

- 统一的 worker 运行方式
- 无裸线程散落在业务逻辑中

---

### Stage 7：Translation Service

目标：

- 把翻译 API 调用从 worker 中抽离出来

分层：

- Worker
- TranslationService
- TranslationClient
- RetryPolicy
- RateLimiter
- APIKeyPool

任务：

- [ ] 抽离 `TranslationService`
- [ ] 让 Worker 只调用 service
- [ ] 让 TranslationClient 只负责 HTTP 请求与响应解析
- [ ] 禁止 worker 直接处理 key 选择和 retry 细节

交付：

- 职责边界清晰
- 业务层更容易测试

---

### Stage 8：Idempotency

目标：

- 解决“翻译成功但保存前崩溃”的问题

任务：

- [ ] 定义 chapter-level unique key
- [ ] 在写入结果前先检查
- [ ] 防止重复结果写入
- [ ] 允许重复执行时安全跳过

交付：

- 能说明 At-least-once + idempotent result storage
- 不声称“真正 Exactly Once”

---

### Stage 9：Graceful Shutdown

目标：

- 处理 SIGINT / SIGTERM

任务：

- [x] 停止接收新任务
- [x] 允许当前任务安全退出
- [x] 保存任务状态
- [x] 关闭 HTTP client / DB connection
- [x] 清理线程与队列

交付：

- 不会因进程被杀掉导致严重状态丢失

---

### Stage 10：Observability

目标：

- 建立结构化日志

必须包含：

- timestamp
- level
- task_id
- chapter_id
- worker_id
- key_id
- event
- attempt
- duration
- error

任务：

- [x] 标准化 logger
- [x] 增加 task progress logs
- [x] 增加 retry logs
- [x] 不记录明文 API Key

交付：

- 可诊断报错原因
- 可追踪任务生命周期

---

### Stage 11：Testing

目标：

- 建立真正的验证机制

任务：

- [x] Unit tests
- [x] Integration tests
- [x] Failure injection tests
- [x] Recovery tests
- [x] Shutdown tests

建议覆盖：

- 状态机
- Repository
- Worker Pool
- Retry
- Rate Limiter
- Key Pool
- Idempotency
- Resume logic

---

### Stage 12：Optional API Layer

目标：

- 在核心系统稳定后增加 API 接口

接口示例：

- POST /tasks
- GET /tasks/{task_id}
- POST /tasks/{task_id}/pause
- POST /tasks/{task_id}/resume
- POST /tasks/{task_id}/cancel

任务：

- [ ] 仅作为扩展层，不作为核心依赖
- [ ] CLI / Core Engine 保持独立运行

---

## 5. 推荐的实施顺序

建议按如下顺序推进：

1. Stage 0：Baseline
2. Stage 1：Task Model
3. Stage 2：State Machine
4. Stage 3：Persistence Layer
5. Stage 4：Retry / Error Classification
6. Stage 5：Rate Limiter / API Key Pool
7. Stage 6：Worker Pool
8. Stage 7：Translation Service
9. Stage 8：Idempotency
10. Stage 9：Graceful Shutdown
11. Stage 10：Observability
12. Stage 11：Testing
13. Stage 12：Optional API Layer

注意：不要跳过“理解现状”和“设计”直接写代码。

---

## 6. 第一阶段优先建议

优先解决的是：

- Task / ChapterTask 模型
- Repository 接口
- 状态机
- 基础持久化

原因：

- 当前系统最严重的问题不是“代码不好看”，而是“没有统一的任务真相”
- 没有任务状态和恢复机制，后续所有重试、队列、key 管理都无法真正可靠

这也是最应该先做的模块，因为它能为后续其他重构提供可验证的根基。

---

## 7. 非目标

以下内容当前不建议作为重构目标：

- 直接引入 MySQL
- 直接引入 RabbitMQ / Kafka / Celery
- 直接引入 FastAPI 作为核心任务设计
- 直接声称实现 Exactly Once
- 直接为了“简历”堆技术栈

如果未来需要扩展到多实例、多用户、多机部署，再考虑更大规模的系统方案。

---

## 8. 成功标准

重构完成的标志是：

- 可以创建任务
- 能追踪任务状态
- 能查询任务进度
- 能恢复崩溃任务
- 能处理 API 429 / 500 / timeout
- 能管理 API key cooldown
- 能保证 chapter 级幂等
- 能 safe shutdown
- 能通过单元测试和故障测试

---

## 9. 备注

本重构方案遵循 README 中的核心原则：

- 先理解现状，不做大规模重写
- 优先可靠性，而非技术堆砌
- 每阶段小步推进并验证
- 先修复根因，再扩展功能

---

## 10. 下一步行动

下一步应当做：

- [ ] 确认 Stage 0 的 baseline 评估结果
- [ ] 定义 Task / ChapterTask 数据结构草案
- [ ] 设计状态机和合法状态转换表
- [ ] 确认是否采用 JSONRepository 先行，再逐步扩展 SQLiteRepository

完成这些后，再开始具体工程落地。