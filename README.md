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

## 开发过程中发现并修复的真实 Bug

以下问题全部由真实运行或专门测试（故障注入、硬崩溃、中批量基准）暴露，
修复后均配套回归测试。记录于此作为设计依据：错误分类体系与两层重试的
现状，是被这些真实故障塑造的。

**1. 未映射 HTTP 错误（404 等）穿透 Gateway，直接打死章节**
- 现象：多章节真实测试中 SenseNova 间歇性返回 404，章节立即 FAILED，
  且 `retry_count=2` 配置下没有任何重试发生。
- 根因：`_raise_translation_error` 只映射 429/401/超时/连接/5xx，其余
  SDK 异常原样上抛；Gateway 不认识便无法冷却 Key 或 failover。
- 修复：新增 `TranslationAPIStatusError`，未映射的 `APIStatusError`
  统一转换；Gateway 按"Key 冷却 + 重试（自然切换到其他 Key）"处理。

**2. Chapter 级重试是死代码**
- 现象：同上——executor 捕获任何异常后返回 `failure_result`，而
  WorkerPool 只对 `RETRY` 结果走重试预算，章节一次失败即终态。
- 修复：异常路径改返回 `retry_result`，由 WorkerPool 的 RetryPolicy
  预算决定重试还是 FAILED（配置错误类失败仍为不可重试的 FAILURE）。

**3. 429 时全局睡眠，健康 Key 陪等**
- 现象：故障注入场景中一次 429 导致整体停摆 96 秒并触发多余的章节重试。
- 根因：429 分支把 `retry_after`（默认 30s 冷却）同时用作全局重试前
  睡眠——即使池里有健康 Key，每个 worker 也先睡满冷却窗口。
- 修复：被限流的 Key 已在池内冷却，重试前只做常规指数退避；仅当所有
  Key 都在冷却时才由 `acquire()` 阻塞等待。修复后该场景 <2s。

**4. 空响应（reasoning 模型只返回思考过程）绕过错误分类**
- 现象：中批量运行中一个 SenseNova 请求耗时 8 分钟，HTTP 200 但
  `content` 为空；抛裸 `RuntimeError` 穿透 Gateway，被迫走昂贵的整章重试。
- 修复：新增 `TranslationEmptyResponseError`，按 Key 级可重试处理
  （冷却 + 换 Key），不再升级到章节重试。

**5. 单请求无显式超时，慢请求拖垮流水线**
- 现象：上述 8 分钟请求期间，一个 worker 全程挂起，另一 worker 被单 Key
  并发限流阻塞，有效并发跌到接近 1 且健康 Key 闲置。
- 修复：OpenAI 客户端显式 `timeout=120s`（SDK 默认 600s），超时后按
  TranslationTimeoutError 冷却并 failover。

**6. join 超时 / Ctrl+C 路径从未真正跑通过**
- 现象：中批量触发 `queue.join` 超时后，`cmd_translate` 调用
  `pool.shutdown(wait=True, cancel_pending=True)` 抛 `TypeError`，
  进程以退出码 1 崩溃。
- 根因：`WorkerPool.shutdown()` 从不接受 `cancel_pending` 参数，
  该路径此前无任何测试覆盖。
- 修复：移除错误参数（现有语义已满足需求：停止接新任务、在途跑完），
  未完成章节保持 PENDING 由下次恢复拾起；后续真实 resume 验证干净退出。

**7. API Key 明文写入日志**
- 现象：中批量日志的 `[key=...]` 上下文字段输出完整 api_key。
- 根因：`log_context(api_key_id=key_id)` 使用的 key_id 在未显式配置时
  回退为 api_key 本身。
- 修复：上下文字段统一走 `_safe_key_id` 掩码（`nvap...l1SO`）；
  已产生的日志文件同步清洗。

**8. 跨任务章节身份泄漏（最严重）**
- 现象：新建任务被打印 "Existing chapter: chapter_001 status=SUCCESS"
  后跳过执行，任务永远停在 0/0，JSON 未翻译。
- 根因：`ChapterRepository` 的 `get`/`update_status`/`increment_retry`/
  `update_result` 只按 `chapter_id` 查询更新、忽略 `task_id`——而表结构
  本身以 `(task_id, chapter_id)` 为复合主键。两本书存在同名章节时，
  状态读写会串到另一本书上，直接破坏断点恢复与幂等。
- 修复：四个方法全部改为复合键签名，task_cli 持久化回调与全部测试
  调用点同步更新。此前的测试恰好单书运行而未暴露。

**9. 崩溃残留的 open attempt 永不关闭**
- 现象：硬崩溃后在途 attempt 永远停留在 RUNNING、`finished_at` 为
  NULL，执行历史失真。
- 修复：`TaskStartup` 恢复时将所有未关闭 attempt 标记为 INTERRUPTED
  并补齐 finished_at（幂等，已有结果的 attempt 不受影响）。

**10. 日志上下文字段恒为 None、后台运行时输出积压**
- 现象：`[task=][chapter=][worker=]` 字段全为 None（信息只能从消息体
  解析）；stdout 重定向到文件时块缓冲，`[Task]` 进度行直到进程退出才出现；
  且 `task_cli` 从未调用 `configure_logging()`，真实运行时无 INFO 日志。
- 修复：executor 执行期间进入 `log_context`；入口对 stdout/stderr 启用
  行缓冲；`configure_logging` 在已有 handler 时也设置 level，
  `cmd_translate` 入口统一调用。

**11. 小型本地模型把英文译成日语（两个叠加诱因）**
- 现象：切换到本地 Hy-MT2 跑真实测试，输出为日语而非简体中文；
  且故障是间歇性的（同批 3 章中仅部分章节中招）。
- 根因一：`{language}` 把 BCP-47 代码 `zh-hans` 原样填进 prompt，强模型
  能推断、小模型不能，目标语言处于含糊状态。
- 根因二：名称保持规则里固定的 "When translating into Japanese or
  Korean…" 字句在目标为中文时是纯干扰项——目标含糊时小模型会抓住
  "Japanese" 直接输出日语（对照实验：带该字句 4/5 输出日语，去掉 0/5）。
- 修复：1) `language_display_name()` 把语言代码映射为
  "Simplified Chinese (简体中文)" 式可读名（未知值透传，兼容自定义语言串）；
  2) JP/KR 字句改为动态拼接，仅在目标语言为日/韩时注入 prompt；
  3) 真实测试增加全章节语言断言（含 CJK、不含假名），此类错误不再漏检。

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
  不做 100% 强保证；自定义 prompt 时由自定义内容接管。其中"日/韩目标可保持
  汉字"的规则**仅在目标语言为日/韩时**拼入 prompt——小模型会被无关语言字句
  带偏目标语言（见 Bug 11）。prompt 中的目标语言始终使用可读名称
  （`zh-hans` → `Simplified Chinese (简体中文)`）。
- `hash(key_id)` 的 key 指纹按进程随机（Python hash 加盐），仅用于单次运行内的
  key 分布统计，跨日志不可比对。
- **已知未修复限制**：APIKeyPool 无在途（in-flight）感知——当一个 Key 的请求
  占满单 Key 并发额度时，后来者会在该 Key 的限流器上阻塞，即使此刻有健康的
  其他 Key 空闲（中批量实测：一个 8 分钟慢请求期间另一 worker 被阻塞）。
  120s 请求超时显著缩短了最坏阻塞时长；如需彻底解决，需让 acquire 感知
  各 Key 的在途数量并跳过饱和 Key。
