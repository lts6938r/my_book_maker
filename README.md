# my_book_maker

基于 Python 的 EPUB / 书籍自动翻译系统：将原始 EPUB 拆分为按章节的 JSON，通过
OpenAI-compatible API 并发翻译，最终重建为双语 EPUB。系统采用任务驱动架构，
支持多章节并发、多 API Key 轮换、断点恢复与幂等重跑。

```
EPUB ──► 章节 JSON ──► ChapterTask ──► 多 Key 并发/限流翻译 ──► 翻译 JSON ──► 双语 EPUB
                         (SQLite 持久化 / 崩溃恢复 / 两层重试)
```

## 核心能力

| 能力 | 说明 |
|---|---|
| 异步任务处理 | TaskQueue + WorkerPool 线程池异步执行章节任务 |
| 并发控制 | 三层：WorkerPool `worker_count` / 全局并发限流 / 单 Key 并发限流 |
| 任务状态机 | Task 与 ChapterTask 双层状态枚举 + 合法迁移校验（PENDING/RUNNING/RETRYING/SUCCESS/FAILED/CANCELLED） |
| 断点恢复 | 进程崩溃/超时中断后重启自动恢复：RUNNING→RETRYING 重新入队，已完成章节不重跑 |
| Retry / 指数退避 | 两层各司其职：API 级（TranslationGateway，backoff + retry-after）与 Chapter 级（WorkerPool RetryPolicy） |
| API Key Pool | 多 Key 轮换、429/5xx/超时冷却、认证失败禁用、自动 failover |
| Rate Limiting | 全局与单 Key 均支持并发数与时间窗口双限制 |
| 幂等性 | SUCCESS 任务重跑零 API 调用；段落级"已译优先"；JSON 原子写（temp + fsync + os.replace） |
| 持久化 | SQLite（WAL），tasks / chapters / task_attempts 三表完整记录执行历史 |
| Graceful Shutdown | 停止接新任务、在途章节跑完；Ctrl+C / 超时路径均安全退出，未完成章节下次恢复 |
| 日志与错误处理 | 结构化上下文日志（task/chapter/worker/key/request，Key 脱敏）；异常分类体系按类施策 |
| 名称保持 | 人名、地名等专有名词保持原文不翻译（目标为日/韩语时可保持汉字） |

## 架构与职责边界

```
task_cli.cmd_translate
    │
    ├─ SQLiteDatabase / TaskRepository / ChapterRepository   持久化
    ├─ TaskStartup.recover()                                 断点恢复
    ├─ TaskQueue                                             章节队列
    │
    └─ WorkerPool (worker_count 个线程)
           │  Chapter 级调度与重试（RetryPolicy 预算）
           ▼
       JSONFileTaskExecutor                                  单章一次执行
           │  跳过已译段落 / 章节级 JSON 原子写
           ▼
       TranslationGateway                                    API 可靠性边界
           │  Key 池 / 全局+单Key限流 / 冷却 / failover / API 级重试
           ▼
       OpenaiAPI                                             prompt 构造与请求
           │
           ▼
       OpenAI-compatible Chat Completions API
```

职责边界约定（防止重复实现）：

- **WorkerPool** 拥有 Chapter 级重试；不感知 API 细节。
- **TranslationGateway** 拥有 API 级重试/冷却/failover；不感知 Chapter。
- **JSONFileTaskExecutor** 只执行一次章节尝试，异常上交为 RETRY 请求。
- **Repository** 独占持久化；Parent Task 状态由 Chapter 状态聚合（`refresh_task_progress`）。
- **OpenaiAPI** 只构造 prompt 与发起单次请求（SDK `max_retries=0`，避免嵌套重试）。

## 快速开始

### 环境

- Python ≥ 3.12（推荐 [uv](https://docs.astral.sh/uv/) 管理虚拟环境）
- 安装依赖：`uv sync`（或按 `pyproject.toml` 手动安装依赖）

### 配置 API Key

`client_config.json`（JSON 数组，每项一个 OpenAI-compatible 客户端）：

```json
[
  {
    "api_key": "sk-xxx",
    "base_url": "https://api.example.com/v1",
    "model": "some-model"
  },
  {
    "api_key": "sk-yyy",
    "base_url": "https://api.other.com/v1",
    "model": "another-model"
  }
]
```

### 1) EPUB 导出为章节 JSON

```python
from loader.epub_loader import EPUBBookLoader

loader = EPUBBookLoader(
    "test_books/animal_farm.epub",
    model=None, key=None, resume=False, language="zh-hans",
)
loader.export_to_json_dir("output/book_json")
# 生成 book_json/<文件名>.json，每段一条:
# {"id", "order", "original", "translated": null, "navigable", "meta"}
```

### 2) 翻译章节 JSON

主入口为 `task_cli.cmd_translate`（编程式调用，参数通过 `argparse.Namespace` 传入，
参考 `scripts/medium_batch_run.py`）：

```python
from argparse import Namespace
from task_cli import cmd_translate

args = Namespace(
    book_name="output/book.epub",        # 仅用于生成 task_id（取 stem）
    language="zh-hans",
    translate_json_dir="output/book_json",
    client_config="client_config.json",
    worker_count=2,                      # 并发 worker 数
    retry_count=2,                       # Chapter 级最大重试次数
    task_timeout=1800,                   # 全部章节完成的超时（秒）
    temperature=0.2,
    context_flag=False,                  # 是否携带上文段落
    context_paragraph_limit=3,
    prompt_arg=None,                     # 自定义 prompt（.txt/.json/.md）
)
cmd_translate(None, None, None, "zh-hans", args)
```

翻译结果**原位写回**各章节 JSON 的 `translated` 字段（原子写）。
重复执行同一任务：已 SUCCESS 的任务直接跳过，零 API 调用；中断后重跑自动续传。

### 3) 重建双语 EPUB

```python
loader = EPUBBookLoader(
    "test_books/animal_farm.epub",
    model=None, key=None, resume=False, language="zh-hans",
)
loader.rebuild_from_json_dir(
    "output/book_json",
    "output/animal_farm_bilingual.epub",
)
```

译文以 `<p class="bbm-translated">…</p>` 追加在原文段落后（双语排版，幂等）。

## 可靠性行为速查

| 场景 | 行为 |
|---|---|
| 单 Key 429 | 该 Key 冷却（服务端 retry-after 或默认 30s），请求立即切换到健康 Key，不做全局等待 |
| 5xx / 超时 / 连接错误 / 未映射 HTTP 错误（如 404） | Key 冷却 + 指数退避重试（默认 3 次），期间自动 failover |
| API 返回空内容（reasoning 模型只返回思考） | 按 Key 级可重试错误处理：冷却 + 换 Key |
| API 级重试耗尽 | 上交 WorkerPool：Chapter 级重试（预算 `retry_count`），内存中已译段落不重翻 |
| Chapter 重试也耗尽 | Chapter 置 FAILED（保留 error），其余章节继续；Parent Task 聚合为 FAILED |
| 进程崩溃 / kill -9 / 超时中断 | 重启后 TaskStartup 恢复：RUNNING→RETRYING 重跑、PENDING 继续执行、SUCCESS 跳过；残留 attempt 关闭为 INTERRUPTED |
| 单请求耗时过长 | 显式 120s 超时，避免一个慢请求拖住整个流水线 |

## 项目结构

```
task_cli.py                 # 翻译命令入口（任务编排、持久化回调、WorkerPool 装配）
task_system.py              # Task/ChapterTask 状态机、TaskQueue、WorkerPool
task_integration.py         # JSONFileTaskExecutor：单章执行 + JSON 原子写
persistence/                # SQLite、Repository、TaskStartup/TaskRecovery 断点恢复
translation/                # TranslationGateway、API Key Pool、限流器、异常体系、日志
translator/openai_translator.py  # OpenaiAPI：prompt 构造（含名称保持规则）与请求
retry/                      # RetryPolicy、错误分类、指数退避
loader/epub_loader.py       # EPUB 读取、导出章节 JSON、重建双语 EPUB
scripts/                    # 运维/基准脚本（中批量运行与分析、日志验证、EPUB 验收）
tests/                      # 单元、集成（故障注入、崩溃恢复）、真实 API 测试
test_data/                  # 测试数据（Animal Farm 导出 JSON、中批量数据、日志）
```

## 测试

```bash
# 单元 + 集成（无网络，秒级）
python -m pytest tests/ --ignore=tests/test_real_translation.py --ignore=tests/test_real_multi_chapter.py

# 真实 API 测试（需配置 client_config.json，会真实调用、产生费用）
python -m pytest tests/test_real_translation.py tests/test_real_multi_chapter.py -s

# 真实中批量基准（Animal Farm 18 章 × 前 6 段，断点可续）
python scripts/medium_batch_run.py > test_data/medium_batch.log 2>&1
python scripts/medium_batch_analyze.py test_data/medium_batch.log   # 统计 429 比例/重试/耗时
```

测试分层说明：

- `tests/persistence/` — 持久化与恢复语义（状态迁移、幂等、stale attempt 关闭）。
- `tests/test_execution_chain.py` — Gateway 冷却/failover、executor 重试语义、日志上下文。
- `tests/integration/test_failure_scenarios.py` — 全链路故障注入（429 failover、
  Gateway 耗尽→Chapter 重试、永久失败收敛），验证两层重试不重复不冲突。
- `tests/integration/test_interrupt_recovery.py` — 子进程 `os._exit` 硬崩溃 + 恢复，
  验证已持久化章节零重翻、attempt 历史如实。
- `tests/test_real_*.py` — 真实 API 端到端（小批量、多章节并发、幂等重跑）。

## 已知设计约定

- 持久化粒度为**章节**：章节完成才写 JSON；中断章节在进程内重试时利用内存状态从失败段
  继续，但跨进程恢复会整章重翻。
- 名称保持为 prompt 级约束（默认 system message 携带规则），受模型遵循度影响，
  不做 100% 强保证；自定义 prompt 时由自定义内容接管。
- `hash(key_id)` 的 key 指纹按进程随机（Python hash 加盐），仅用于单次运行内的
  key 分布统计，跨日志不可比对。
