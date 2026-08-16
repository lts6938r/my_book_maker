from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from persistence.database import SQLiteDatabase
from persistence.repository import (
    AttemptRepository,
    ChapterRepository,
    TaskRepository,
)
from persistence.startup import TaskStartup
from task_system import (
    APIKeyStatus,
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskExecutionStatus,
    TaskQueue,
    TaskStatus,
)
from task_integration import JSONFileTaskExecutor
from translation.api_key_pool import APIKeyPool
from translation.exceptions import (
    TranslationAPIStatusError,
    TranslationAuthenticationError,
    TranslationEmptyResponseError,
)
from translation.key_rate_limiter import KeyRateLimiter
from translation.rate_limiter import RateLimiter
from translation.translation_gateway import TranslationGateway

# ============================================================
# Fake Translator
# ============================================================


class FakeTranslator:
    """
    Deterministic fake external translation API.

    Used to test TranslationGateway without network access.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        self.calls.append(
            {
                "text": text,
                "language": language,
                "api_key": api_key,
                "kwargs": kwargs,
            }
        )

        return f"[{language}] {text}"


class FailingTranslator:
    """
    Fake translator that simulates authentication failure.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        self.calls.append(api_key)

        raise TranslationAuthenticationError("invalid API key")


class StatusErrorFailoverTranslator:
    """
    Fake translator that simulates a provider returning an unmapped
    HTTP status error (e.g. transient 404) for one key only.
    """

    def __init__(self, broken_api_key: str) -> None:
        self.broken_api_key = broken_api_key
        self.calls: list[str] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        self.calls.append(api_key)

        if api_key == self.broken_api_key:
            raise TranslationAPIStatusError(
                "Error code: 404",
                status_code=404,
            )

        return f"[{language}] {text}"


# ============================================================
# Fixtures
# ============================================================


@pytest.fixture
def database(
    tmp_path: Path,
) -> SQLiteDatabase:
    database = SQLiteDatabase(tmp_path / "integration.sqlite3")

    database.initialize()

    return database


@pytest.fixture
def repositories(
    database: SQLiteDatabase,
):
    return {
        "task": TaskRepository(database),
        "chapter": ChapterRepository(database),
        "attempt": AttemptRepository(database),
    }


@pytest.fixture
def queue() -> TaskQueue[ChapterTask]:
    return TaskQueue()


@pytest.fixture
def api_key_pool() -> APIKeyPool:
    return APIKeyPool(
        configs=[
            {
                "key_id": "key-1",
                "api_key": "test-key-1",
            },
        ]
    )


@pytest.fixture
def rate_limiter() -> RateLimiter:
    return RateLimiter(
        max_requests=100,
        per_seconds=1.0,
    )


@pytest.fixture
def translator() -> FakeTranslator:
    return FakeTranslator()


@pytest.fixture
def key_rate_limiter() -> KeyRateLimiter:
    return KeyRateLimiter(
        max_concurrent_per_key=1,
        max_requests_per_key=100,
        per_seconds_per_key=1.0,
    )


@pytest.fixture
def gateway(
    translator: FakeTranslator,
    api_key_pool: APIKeyPool,
    rate_limiter: RateLimiter,
    key_rate_limiter: KeyRateLimiter,
) -> TranslationGateway:
    return TranslationGateway(
        translator=translator,
        api_key_pool=api_key_pool,
        rate_limiter=rate_limiter,
        key_rate_limiter=key_rate_limiter,
        max_retries=0,
        backoff_base=0.001,
        backoff_max=0.01,
        cooldown_seconds=0.01,
    )


# ============================================================
# Helpers
# ============================================================


def create_task(
    *,
    task_id: str = "task-1",
    book_id: str = "book-1",
    chapter_ids: list[str] | None = None,
) -> Task:
    chapter_ids = chapter_ids or [
        "chapter-1",
        "chapter-2",
    ]

    task = Task(
        task_id=task_id,
        book_id=book_id,
        total_chapters=len(chapter_ids),
        status=TaskStatus.PENDING,
    )

    task.chapter_ids = chapter_ids

    return task


def create_chapter_task(
    *,
    task_id: str,
    chapter_id: str,
    status: ChapterTaskStatus = ChapterTaskStatus.PENDING,
    retry_count: int = 0,
) -> ChapterTask:
    return ChapterTask(
        task_id=task_id,
        chapter_id=chapter_id,
        status=status,
        retry_count=retry_count,
    )


# ============================================================
# 1. Submission
# ============================================================


def test_task_submission_persists_before_enqueue(
    repositories,
    queue: TaskQueue[ChapterTask],
):
    """
    TaskSubmitter must persist the task before enqueueing it.

    Note:
        Current runtime queue contains ChapterTask, so this test
        verifies the persistence half of submission and the
        repository contract.
    """

    repository: TaskRepository = repositories["task"]

    task = create_task(
        task_id="submit-task",
        chapter_ids=["chapter-1"],
    )

    # TaskSubmitter is intended for TaskQueue.
    #
    # If your final runtime architecture has a dedicated
    # ChapterTask queue, replace this test with the corresponding
    # ChapterTask submission flow.
    #
    # Here we only verify durable creation.
    created = repository.save_task(task)

    assert created is True

    record = repository.get_task("submit-task")

    assert record is not None
    assert record["task_id"] == "submit-task"
    assert record["book_id"] == "book-1"
    assert record["total_chapters"] == 1
    assert record["status"] == "PENDING"


# ============================================================
# 2. Chapter persistence
# ============================================================


def test_chapter_task_persistence_round_trip(
    repositories,
):
    task_repository: TaskRepository = repositories["task"]

    chapter_repository: ChapterRepository = repositories["chapter"]

    task = create_task(
        task_id="task-1",
        chapter_ids=["chapter-1"],
    )

    assert task_repository.save_task(task)

    chapter = create_chapter_task(
        task_id="task-1",
        chapter_id="chapter-1",
    )

    created = chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    assert created is True

    record = chapter_repository.get(
        "task-1",
        "chapter-1",
    )

    assert record is not None
    assert record["chapter_id"] == "chapter-1"
    assert record["task_id"] == "task-1"
    assert record["chapter_index"] == 0
    assert record["status"] == "PENDING"
    assert record["retry_count"] == 0


# ============================================================
# 3. Startup recovery
# ============================================================


def test_startup_recovers_running_chapters_and_enqueues_runnable(
    repositories,
    queue: TaskQueue[ChapterTask],
):
    task_repository: TaskRepository = repositories["task"]

    chapter_repository: ChapterRepository = repositories["chapter"]

    task = create_task(
        task_id="recovery-task",
        chapter_ids=[
            "chapter-1",
            "chapter-2",
        ],
    )

    task_repository.save_task(task)

    chapter_repository.create(
        create_chapter_task(
            task_id="recovery-task",
            chapter_id="chapter-1",
            status=ChapterTaskStatus.RUNNING,
        ),
        chapter_index=0,
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="recovery-task",
            chapter_id="chapter-2",
            status=ChapterTaskStatus.PENDING,
        ),
        chapter_index=1,
    )

    startup = TaskStartup(
        repository=task_repository,
        chapter_repository=chapter_repository,
        queue=queue,
    )

    loaded = startup.recover()

    assert loaded == 2

    chapter_1 = chapter_repository.get(
        "recovery-task",
        "chapter-1",
    )

    chapter_2 = chapter_repository.get(
        "recovery-task",
        "chapter-2",
    )

    assert chapter_1 is not None
    assert chapter_2 is not None

    assert chapter_1["status"] == "RETRYING"
    assert chapter_2["status"] == "PENDING"


# ============================================================
# 4. TranslationGateway
# ============================================================


def test_translation_gateway_uses_api_key(
    gateway: TranslationGateway,
    translator: FakeTranslator,
):
    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "[zh] hello"

    assert len(translator.calls) == 1

    call = translator.calls[0]

    assert call["text"] == "hello"
    assert call["language"] == "zh"
    assert call["api_key"] == "test-key-1"


# ============================================================
# 5. API key failure / disable
# ============================================================


def test_translation_gateway_disables_authentication_failed_key():
    translator = FailingTranslator()

    pool = APIKeyPool(
        configs=[
            {
                "key_id": "bad-key",
                "api_key": "invalid-key",
            },
        ]
    )

    limiter = RateLimiter(
        max_concurrent=1,
        max_requests=100,
        per_seconds=1.0,
    )

    key_rate_limiter = KeyRateLimiter(
        max_concurrent_per_key=1,
        max_requests_per_key=100,
        per_seconds_per_key=1.0,
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=pool,
        rate_limiter=limiter,
        key_rate_limiter=key_rate_limiter,
        max_retries=0,
    )

    with pytest.raises(TranslationAuthenticationError):
        gateway.translate(
            "hello",
            "zh",
        )

    key = pool.get_key("bad-key")

    assert key is not None
    assert key.status == APIKeyStatus.DISABLED


# ============================================================
# 6. Full chapter execution
# ============================================================


def test_full_chapter_execution_chain(
    repositories,
    queue: TaskQueue[ChapterTask],
    gateway: TranslationGateway,
):
    """
    Complete persistence -> queue -> gateway -> persistence flow.

    This intentionally executes the worker logic inline instead
    of starting a real WorkerPool. The purpose is to verify that
    all persistence and translation boundaries agree on the data
    contract.
    """

    task_repository: TaskRepository = repositories["task"]

    chapter_repository: ChapterRepository = repositories["chapter"]

    attempt_repository: AttemptRepository = repositories["attempt"]

    # --------------------------------------------------------
    # Create parent task
    # --------------------------------------------------------

    task = create_task(
        task_id="full-task",
        chapter_ids=["chapter-1"],
    )

    assert task_repository.save_task(task)

    # --------------------------------------------------------
    # Create chapter
    # --------------------------------------------------------

    chapter = create_chapter_task(
        task_id="full-task",
        chapter_id="chapter-1",
    )

    assert chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    # --------------------------------------------------------
    # Startup
    # --------------------------------------------------------

    startup = TaskStartup(
        repository=task_repository,
        chapter_repository=chapter_repository,
        queue=queue,
    )

    loaded = startup.recover()

    assert loaded == 1

    # --------------------------------------------------------
    # Queue
    # --------------------------------------------------------

    queued_chapter = queue.dequeue()

    assert queued_chapter is not None

    assert queued_chapter.task_id == "full-task"
    assert queued_chapter.chapter_id == "chapter-1"

    # --------------------------------------------------------
    # Mark RUNNING
    # --------------------------------------------------------

    assert chapter_repository.update_status(
        "full-task",
        "chapter-1",
        ChapterTaskStatus.RUNNING,
    )

    # --------------------------------------------------------
    # Attempt
    # --------------------------------------------------------

    attempt_id = attempt_repository.start(
        task_id="full-task",
        chapter_id="chapter-1",
        attempt=1,
        worker_id="worker-test",
    )

    # --------------------------------------------------------
    # Translation
    # --------------------------------------------------------

    result = gateway.translate(
        "hello world",
        "zh",
    )

    assert result == "[zh] hello world"

    # --------------------------------------------------------
    # Persist result
    # --------------------------------------------------------

    assert chapter_repository.update_result(
        "full-task",
        "chapter-1",
        result_path="memory://chapter-1",
        source_hash="hash-1",
    )

    # --------------------------------------------------------
    # Mark chapter SUCCESS
    # --------------------------------------------------------

    assert chapter_repository.update_status(
        "full-task",
        "chapter-1",
        ChapterTaskStatus.SUCCESS,
    )

    # --------------------------------------------------------
    # Finish attempt
    # --------------------------------------------------------

    attempt_repository.finish(
        attempt_id=attempt_id,
        status="SUCCESS",
    )

    # --------------------------------------------------------
    # Refresh parent progress
    # --------------------------------------------------------

    assert task_repository.refresh_task_progress("full-task")

    # --------------------------------------------------------
    # Verify chapter
    # --------------------------------------------------------

    chapter_record = chapter_repository.get(
        "full-task",
        "chapter-1",
    )

    assert chapter_record is not None

    assert chapter_record["status"] == "SUCCESS"
    assert chapter_record["retry_count"] == 0
    assert chapter_record["result_path"] == ("memory://chapter-1")
    assert chapter_record["source_hash"] == "hash-1"

    # --------------------------------------------------------
    # Verify parent task
    # --------------------------------------------------------

    task_record = task_repository.get("full-task")

    assert task_record is not None

    assert task_record["total_chapters"] == 1
    assert task_record["completed_chapters"] == 1
    assert task_record["failed_chapters"] == 0
    assert task_record["status"] == "SUCCESS"

    # --------------------------------------------------------
    # Verify attempt
    # --------------------------------------------------------

    attempts = attempt_repository.get_for_chapter("chapter-1")

    assert len(attempts) == 1

    assert attempts[0]["status"] == "SUCCESS"
    assert attempts[0]["attempt"] == 1
    assert attempts[0]["worker_id"] == "worker-test"


# ============================================================
# 7. Failure -> retry persistence
# ============================================================


def test_failed_chapter_can_be_retried(
    repositories,
):
    task_repository: TaskRepository = repositories["task"]

    chapter_repository: ChapterRepository = repositories["chapter"]

    task = create_task(
        task_id="retry-task",
        chapter_ids=["retry-chapter"],
    )

    assert task_repository.save_task(task)

    chapter = create_chapter_task(
        task_id="retry-task",
        chapter_id="retry-chapter",
    )

    assert chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    assert chapter_repository.update_status(
        "retry-task",
        "retry-chapter",
        ChapterTaskStatus.FAILED,
        error="temporary translation error",
    )

    retry_count = chapter_repository.increment_retry(
        "retry-task",
        "retry-chapter",
        error="temporary translation error",
    )

    assert retry_count == 1

    record = chapter_repository.get(
        "retry-task",
        "retry-chapter",
    )

    assert record is not None
    assert record["status"] == "FAILED"
    assert record["retry_count"] == 1


# ============================================================
# 8. Restart simulation
# ============================================================


def test_restart_simulation(
    tmp_path: Path,
):
    """
    Simulate:

        process A
            -> persist RUNNING chapter
            -> process terminates

        process B
            -> opens same SQLite database
            -> startup recovery
            -> chapter becomes RETRYING
            -> chapter is queued again
    """

    database_path = tmp_path / "restart.sqlite3"

    # ========================================================
    # Process A
    # ========================================================

    database_a = SQLiteDatabase(database_path)

    database_a.initialize()

    task_repository_a = TaskRepository(database_a)

    chapter_repository_a = ChapterRepository(database_a)

    task = create_task(
        task_id="restart-task",
        chapter_ids=["restart-chapter"],
    )

    task_repository_a.save_task(task)

    chapter_repository_a.create(
        create_chapter_task(
            task_id="restart-task",
            chapter_id="restart-chapter",
            status=ChapterTaskStatus.RUNNING,
        ),
        chapter_index=0,
    )

    # Simulate process termination by deleting
    # repository/database objects.
    del chapter_repository_a
    del task_repository_a
    del database_a

    # ========================================================
    # Process B
    # ========================================================

    database_b = SQLiteDatabase(database_path)

    database_b.initialize()

    task_repository_b = TaskRepository(database_b)

    chapter_repository_b = ChapterRepository(database_b)

    queue: TaskQueue[ChapterTask] = TaskQueue()

    startup = TaskStartup(
        repository=task_repository_b,
        chapter_repository=chapter_repository_b,
        queue=queue,
    )

    loaded = startup.recover()

    assert loaded == 1

    recovered = chapter_repository_b.get(
        "restart-task",
        "restart-chapter",
    )

    assert recovered is not None

    assert recovered["status"] == "RETRYING"

    queued = queue.dequeue()

    assert queued is not None

    assert queued.chapter_id == ("restart-chapter")

    assert queued.status == (ChapterTaskStatus.RETRYING)


# ============================================================
# 9. Parent progress aggregation
# ============================================================


def test_parent_progress_is_derived_from_chapters(
    repositories,
):
    task_repository: TaskRepository = repositories["task"]

    chapter_repository: ChapterRepository = repositories["chapter"]

    task = create_task(
        task_id="progress-task",
        chapter_ids=[
            "chapter-1",
            "chapter-2",
            "chapter-3",
        ],
    )

    task_repository.save_task(task)

    for index, chapter_id in enumerate(
        [
            "chapter-1",
            "chapter-2",
            "chapter-3",
        ]
    ):
        chapter_repository.create(
            create_chapter_task(
                task_id="progress-task",
                chapter_id=chapter_id,
            ),
            chapter_index=index,
        )

    # Two successful chapters.
    chapter_repository.update_status(
        "progress-task",
        "chapter-1",
        ChapterTaskStatus.SUCCESS,
    )

    chapter_repository.update_status(
        "progress-task",
        "chapter-2",
        ChapterTaskStatus.SUCCESS,
    )

    assert task_repository.refresh_task_progress("progress-task")

    record = task_repository.get("progress-task")

    assert record is not None

    assert record["total_chapters"] == 3
    assert record["completed_chapters"] == 2
    assert record["failed_chapters"] == 0
    assert record["status"] == "RUNNING"

    # Last chapter succeeds.
    chapter_repository.update_status(
        "progress-task",
        "chapter-3",
        ChapterTaskStatus.SUCCESS,
    )

    assert task_repository.refresh_task_progress("progress-task")

    record = task_repository.get("progress-task")

    assert record is not None

    assert record["total_chapters"] == 3
    assert record["completed_chapters"] == 3
    assert record["failed_chapters"] == 0
    assert record["status"] == "SUCCESS"


def create_persisted_task_with_chapters(
    task_repository: TaskRepository,
    chapter_repository: ChapterRepository,
    *,
    task_id: str,
    chapter_ids: list[str],
) -> Task:
    task = create_task(
        task_id=task_id,
        chapter_ids=chapter_ids,
    )

    created = task_repository.save_task(task)

    assert created is True

    for index, chapter_id in enumerate(chapter_ids):
        chapter = create_chapter_task(
            task_id=task_id,
            chapter_id=chapter_id,
        )

        created = chapter_repository.create(
            chapter,
            chapter_index=index,
        )

        assert created is True

    return task


# ============================================================
# 10. Gateway failover on unmapped API status errors (404 etc.)
# ============================================================


def test_translation_gateway_fails_over_on_api_status_error():
    """
    An unmapped HTTP status error (e.g. transient 404) must:
        - cool down the offending key
        - retry and fail over to the other key
        - ultimately succeed
    """

    translator = StatusErrorFailoverTranslator(
        broken_api_key="key-1-value",
    )

    pool = APIKeyPool(
        configs=[
            {
                "key_id": "key-1",
                "api_key": "key-1-value",
            },
            {
                "key_id": "key-2",
                "api_key": "key-2-value",
            },
        ]
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=pool,
        rate_limiter=RateLimiter(
            max_concurrent=2,
        ),
        key_rate_limiter=KeyRateLimiter(
            max_concurrent_per_key=1,
        ),
        max_retries=2,
        backoff_base=0.001,
        backoff_max=0.01,
        cooldown_seconds=30.0,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "[zh] hello"

    assert translator.calls == [
        "key-1-value",
        "key-2-value",
    ]

    key_1 = pool.get_key("key-1")

    assert key_1 is not None
    assert key_1.status == APIKeyStatus.COOLDOWN


def test_translation_gateway_raises_api_status_error_when_exhausted():
    """
    When every attempt fails with an API status error, the gateway
    gives up after the retry budget instead of hanging.
    """

    class AlwaysStatusErrorTranslator:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def translate(
            self,
            text: str,
            language: str,
            *,
            api_key: str,
            **kwargs: Any,
        ) -> str:
            self.calls.append(api_key)

            raise TranslationAPIStatusError(
                "Error code: 404",
                status_code=404,
            )

    translator = AlwaysStatusErrorTranslator()

    pool = APIKeyPool(
        configs=[
            {
                "key_id": "key-1",
                "api_key": "key-1-value",
            },
        ]
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=pool,
        rate_limiter=RateLimiter(
            max_concurrent=1,
        ),
        key_rate_limiter=KeyRateLimiter(
            max_concurrent_per_key=1,
        ),
        max_retries=1,
        backoff_base=0.001,
        backoff_max=0.01,
        cooldown_seconds=0.0,
    )

    with pytest.raises(
        TranslationAPIStatusError,
    ):
        gateway.translate(
            "hello",
            "zh",
        )

    assert len(translator.calls) == 2


# ============================================================
# 11. Empty API responses fail over at gateway level
# ============================================================


def test_translation_gateway_fails_over_on_empty_response():
    """
    A reasoning model that answers with empty content must be
    treated as a retryable key-level failure: cool the key down
    and translate via the other key without escalating to a
    chapter retry.
    """

    class EmptyThenWorkingTranslator:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def translate(
            self,
            text: str,
            language: str,
            *,
            api_key: str,
            **kwargs: Any,
        ) -> str:
            self.calls.append(api_key)

            if api_key == "empty-key-value":
                raise TranslationEmptyResponseError(
                    "Translation API returned empty content"
                )

            return f"[{language}] {text}"

    translator = EmptyThenWorkingTranslator()

    pool = APIKeyPool(
        configs=[
            {
                "key_id": "empty-key",
                "api_key": "empty-key-value",
            },
            {
                "key_id": "good-key",
                "api_key": "good-key-value",
            },
        ]
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=pool,
        rate_limiter=RateLimiter(
            max_concurrent=2,
        ),
        key_rate_limiter=KeyRateLimiter(
            max_concurrent_per_key=1,
        ),
        max_retries=2,
        backoff_base=0.001,
        backoff_max=0.01,
        cooldown_seconds=30.0,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "[zh] hello"

    assert translator.calls == [
        "empty-key-value",
        "good-key-value",
    ]

    key = pool.get_key("empty-key")

    assert key is not None
    assert key.status == APIKeyStatus.COOLDOWN


# ============================================================
# 12. Executor delegates retry decisions to WorkerPool
# ============================================================


def test_executor_propagates_log_context(
    tmp_path: Path,
):
    """
    Chapter execution must run inside log_context so that
    [task=][chapter=][worker=] fields are populated for every
    log record emitted by executor, gateway and translator.
    """

    from translation.observability import (
        current_log_context,
    )

    json_path = tmp_path / "chapter_ctx.json"

    json_path.write_text(
        '[{"original": "hello", "translated": ""}]',
        encoding="utf-8",
    )

    observed = []

    class ContextCapturingGateway:
        def translate(
            self,
            text: str,
            language: str,
            **kwargs: Any,
        ) -> str:
            observed.append(
                current_log_context()
            )
            return f"[{language}] {text}"

    executor = JSONFileTaskExecutor(
        json_path=str(json_path),
        translator=None,
        language="zh",
        task_id="ctx-task",
        chapter_id="chapter_ctx",
        chapter_index=0,
        translation_gateway=(
            ContextCapturingGateway()
        ),
    )

    chapter_task = ChapterTask(
        task_id="ctx-task",
        chapter_id="chapter_ctx",
        status=ChapterTaskStatus.RUNNING,
    )

    result = executor.execute_chapter(
        chapter_task,
        worker_id="worker-ctx",
    )

    assert (
        result.status == TaskExecutionStatus.SUCCESS
    )

    assert len(observed) == 1

    context = observed[0]

    assert context.task_id == "ctx-task"
    assert context.chapter_id == "chapter_ctx"
    assert context.worker_id == "worker-ctx"

    # Context is scoped: it does not leak outside execution.
    assert (
        current_log_context().task_id is None
    )


def test_executor_requests_retry_on_runtime_failure(
    tmp_path: Path,
):
    """
    A runtime exception during chapter execution must surface as a
    RETRY result.  WorkerPool then applies its RetryPolicy budget;
    the executor must not pre-decide permanent failure.
    """

    json_path = tmp_path / "chapter_retry.json"

    json_path.write_text(
        '[{"original": "hello", "translated": ""}]',
        encoding="utf-8",
    )

    class BrokenGateway:
        def translate(
            self,
            text: str,
            language: str,
            **kwargs: Any,
        ) -> str:
            raise RuntimeError("API exploded")

    executor = JSONFileTaskExecutor(
        json_path=str(json_path),
        translator=None,
        language="zh",
        task_id="retry-task",
        chapter_id="chapter_retry",
        chapter_index=0,
        translation_gateway=BrokenGateway(),
    )

    chapter_task = ChapterTask(
        task_id="retry-task",
        chapter_id="chapter_retry",
        status=ChapterTaskStatus.RUNNING,
    )

    result = executor.execute_chapter(
        chapter_task,
        worker_id="worker-1",
    )

    assert result.status == TaskExecutionStatus.RETRY

    assert result.error is not None
    assert "API exploded" in result.error
