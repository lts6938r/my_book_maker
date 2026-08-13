import json
import time

import pytest

from task_system import (
    APIKeyPool,
    APIKeyStatus,
    ChapterTask,
    ChapterTaskStatus,
    ErrorClassification,
    IdempotentResultStore,
    JsonTaskRepository,
    RateLimiter,
    RetryPolicy,
    StructuredLogger,
    Task,
    TaskEngine,
    TaskExecutionResult,
    TaskOutputStore,
    TaskProgressTracker,
    TaskQueue,
    TaskRecoveryService,
    TaskStateMachine,
    TaskStatus,
    TranslationClient,
    TranslationService,
    WorkerPool,
)

# ============================================================
# Task / State Machine
# ============================================================


def test_task_status_machine_allows_valid_transitions():
    task = Task(
        task_id="task-001",
        book_id="book-001",
        total_chapters=3,
    )

    assert TaskStateMachine.can_transition(
        TaskStatus.PENDING,
        TaskStatus.RUNNING,
    )
    assert TaskStateMachine.can_transition(
        TaskStatus.RUNNING,
        TaskStatus.SUCCESS,
    )
    assert TaskStateMachine.can_transition(
        TaskStatus.RUNNING,
        TaskStatus.RETRYING,
    )
    assert TaskStateMachine.can_transition(
        TaskStatus.RETRYING,
        TaskStatus.RUNNING,
    )

    task.transition_to(TaskStatus.RUNNING)
    task.transition_to(TaskStatus.SUCCESS)

    assert task.status == TaskStatus.SUCCESS
    assert task.started_at is not None
    assert task.finished_at is not None


def test_task_status_machine_rejects_invalid_transition():
    task = Task(
        task_id="task-002",
        book_id="book-002",
        total_chapters=2,
    )

    with pytest.raises(ValueError):
        task.transition_to(TaskStatus.SUCCESS)


def test_task_status_machine_rejects_pending_to_retrying():
    task = Task(
        task_id="task-002b",
        book_id="book-002b",
        total_chapters=1,
    )

    with pytest.raises(ValueError):
        task.transition_to(TaskStatus.RETRYING)


def test_task_retry_state_transition():
    task = Task(
        task_id="task-002c",
        book_id="book-002c",
        total_chapters=1,
    )

    task.transition_to(TaskStatus.RUNNING)
    task.transition_to(TaskStatus.RETRYING)
    task.transition_to(TaskStatus.RUNNING)
    task.transition_to(TaskStatus.SUCCESS)

    assert task.status == TaskStatus.SUCCESS
    assert task.retry_count == 0


# ============================================================
# ChapterTask
# ============================================================


def test_chapter_task_valid_transitions():
    task = ChapterTask(
        chapter_id="chapter-001",
        task_id="task-010",
    )

    assert task.status == ChapterTaskStatus.PENDING

    task.transition_to(ChapterTaskStatus.RUNNING)

    assert task.status == ChapterTaskStatus.RUNNING
    assert task.started_at is not None

    task.transition_to(ChapterTaskStatus.SUCCESS)

    assert task.status == ChapterTaskStatus.SUCCESS
    assert task.finished_at is not None


def test_chapter_task_rejects_invalid_transition():
    task = ChapterTask(
        chapter_id="chapter-002",
        task_id="task-011",
    )

    with pytest.raises(ValueError):
        task.transition_to(ChapterTaskStatus.SUCCESS)


# ============================================================
# Repository
# ============================================================


def test_repository_persists_task_and_chapter_task(tmp_path):
    repo_path = tmp_path / "tasks.json"
    repo = JsonTaskRepository(repo_path)

    task = Task(
        task_id="task-100",
        book_id="book-100",
        total_chapters=4,
    )

    chapter = ChapterTask(
        chapter_id="ch-1",
        task_id="task-100",
        status=ChapterTaskStatus.PENDING,
    )

    repo.save_task(task)
    repo.save_chapter_task(chapter)

    loaded_task = repo.get_task("task-100")
    loaded_chapter = repo.get_chapter_task(
        "task-100",
        "ch-1",
    )

    assert loaded_task is not None
    assert loaded_chapter is not None

    assert loaded_task.task_id == "task-100"
    assert loaded_task.status == TaskStatus.PENDING

    assert loaded_chapter.chapter_id == "ch-1"
    assert loaded_chapter.task_id == "task-100"

    saved = json.loads(
        repo_path.read_text(encoding="utf-8")
    )

    assert "tasks" in saved
    assert "chapters" in saved


# ============================================================
# Task progress
# ============================================================


def test_task_progress_updates_after_completion():
    task = Task(
        task_id="task-003",
        book_id="book-003",
        total_chapters=2,
    )

    task.transition_to(TaskStatus.RUNNING)

    task.mark_chapter_completed("ch-1")
    assert task.completed_chapters == 1
    assert task.status == TaskStatus.RUNNING

    task.mark_chapter_completed("ch-2")

    assert task.completed_chapters == 2
    assert task.status == TaskStatus.SUCCESS


def test_task_mark_same_chapter_only_once():
    task = Task(
        task_id="task-004",
        book_id="book-004",
        total_chapters=2,
    )

    task.transition_to(TaskStatus.RUNNING)

    task.mark_chapter_completed("ch-1")
    task.mark_chapter_completed("ch-1")

    assert task.completed_chapters == 1
    assert task.chapter_ids == ["ch-1"]


# ============================================================
# TaskQueue
# ============================================================


def test_task_queue_enqueues_and_dequeues_in_fifo_order():
    queue = TaskQueue()

    first = Task(
        task_id="task-201",
        book_id="book-201",
        total_chapters=1,
    )

    second = Task(
        task_id="task-202",
        book_id="book-202",
        total_chapters=1,
    )

    queue.enqueue(first)
    queue.enqueue(second)

    assert queue.dequeue() == first
    queue.task_done()

    assert queue.dequeue() == second
    queue.task_done()

    assert queue.is_empty()


def test_task_queue_join_waits_for_task_done():
    queue = TaskQueue()

    task = Task(
        task_id="task-203",
        book_id="book-203",
        total_chapters=1,
    )

    queue.enqueue(task)

    assert queue.join(timeout=0.05) is False

    queue.dequeue(timeout=0.1)
    queue.task_done()

    assert queue.join(timeout=0.1) is True


def test_task_queue_wake_workers():
    queue = TaskQueue()

    queue.wake_workers(2)

    assert queue.dequeue(timeout=0.1) is None
    assert queue.dequeue(timeout=0.1) is None


# ============================================================
# Recovery
# ============================================================


def test_recovery_service_requeues_pending_running_and_retrying_tasks(
    tmp_path,
):
    repo = JsonTaskRepository(
        tmp_path / "recovery_tasks.json"
    )

    # PENDING
    pending_task = Task(
        task_id="task-301",
        book_id="book-301",
        total_chapters=1,
    )

    repo.save_task(pending_task)

    # RUNNING -> stale
    stale_running = Task(
        task_id="task-302",
        book_id="book-302",
        total_chapters=1,
    )

    stale_running.transition_to(TaskStatus.RUNNING)

    # Make it stale.
    stale_running.started_at = stale_running.started_at.replace(
        year=2000
    )

    repo.save_task(stale_running)

    # RETRYING must be reached through RUNNING.
    retry_task = Task(
        task_id="task-303",
        book_id="book-303",
        total_chapters=1,
    )

    retry_task.transition_to(TaskStatus.RUNNING)
    retry_task.transition_to(TaskStatus.RETRYING)

    repo.save_task(retry_task)

    queue = TaskQueue()

    recovery = TaskRecoveryService(
        repo=repo,
        queue=queue,
        stale_running_timeout_seconds=60,
    )

    recovered = recovery.recover_pending_tasks()

    assert recovered == [
        "task-301",
        "task-302",
        "task-303",
    ]

    assert queue.size() == 3

    recovered_task_ids = []

    for _ in range(3):
        task = queue.dequeue(timeout=0.1)
        assert task is not None

        recovered_task_ids.append(task.task_id)
        queue.task_done()

    assert recovered_task_ids == [
        "task-301",
        "task-302",
        "task-303",
    ]

    loaded = repo.get_task("task-302")

    assert loaded is not None
    assert loaded.status == TaskStatus.RETRYING


# ============================================================
# WorkerPool
# ============================================================


def test_worker_pool_processes_successful_tasks():
    queue = TaskQueue()

    processed = []

    def handler(task, pool):
        processed.append(task.task_id)
        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
        max_retries=3,
    )

    task = Task(
        task_id="task-400",
        book_id="book-400",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert processed == ["task-400"]
    assert task.status == TaskStatus.SUCCESS
    assert pool.processed_count == 1
    assert pool.success_count == 1
    assert pool.failed_count == 0


def test_worker_pool_retries_task_using_task_execution_result():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        if len(attempts) == 1:
            return TaskExecutionResult.retry_result(
                "HTTP 429 Too Many Requests"
            )

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
        max_retries=3,
    )

    task = Task(
        task_id="task-401",
        book_id="book-401",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert task.status == TaskStatus.SUCCESS

    assert attempts == [0, 1]

    assert task.retry_count == 1

    assert pool.retry_count == 1
    assert pool.success_count == 1
    assert pool.failed_count == 0


def test_worker_pool_marks_permanent_failure():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.task_id)

        return TaskExecutionResult.failure_result(
            "401 Unauthorized"
        )

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
        max_retries=3,
    )

    task = Task(
        task_id="task-402",
        book_id="book-402",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert attempts == ["task-402"]
    assert task.status == TaskStatus.FAILED
    assert task.error == "401 Unauthorized"

    assert pool.failed_count == 1
    assert pool.retry_count == 0


def test_worker_pool_exhausts_retry_budget():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        return TaskExecutionResult.retry_result(
            "HTTP 503 Service Unavailable"
        )

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
        max_retries=2,
    )

    task = Task(
        task_id="task-403",
        book_id="book-403",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert task.status == TaskStatus.FAILED

    # Initial attempt + 2 retries.
    assert attempts == [0, 1, 2]

    assert task.retry_count == 2
    assert pool.retry_count == 2
    assert pool.failed_count == 1


def test_worker_pool_supports_boolean_handler_for_compatibility():
    queue = TaskQueue()

    processed = []

    def handler(task, pool):
        processed.append(task.task_id)
        return True

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
    )

    task = Task(
        task_id="task-404",
        book_id="book-404",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert processed == ["task-404"]
    assert task.status == TaskStatus.SUCCESS


def test_worker_pool_handles_handler_exception():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        if len(attempts) == 1:
            raise RuntimeError("temporary worker error")

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
        max_retries=2,
    )

    task = Task(
        task_id="task-405",
        book_id="book-405",
        total_chapters=1,
    )

    queue.enqueue(task)

    pool.start()

    assert queue.join(timeout=2.0) is True

    pool.shutdown(wait=True)

    assert task.status == TaskStatus.SUCCESS
    assert task.retry_count == 1
    assert attempts == [0, 1]


# ============================================================
# Translation Service
# ============================================================


def test_translation_service_retries_transient_failures_and_uses_key_pool():
    key_pool = APIKeyPool(
        [
            {
                "key_id": "translator-key-1",
                "api_key": "secret-1",
            },
            {
                "key_id": "translator-key-2",
                "api_key": "secret-2",
            },
        ]
    )

    service = TranslationService(
        client=TranslationClient(),
        key_pool=key_pool,
        retry_policy=RetryPolicy(
            base_delay=0.01,
            max_delay=0.05,
            jitter_ratio=0.0,
        ),
        rate_limiter=RateLimiter(
            max_requests=10,
            per_seconds=1.0,
        ),
    )

    responses = iter(
        [
            RuntimeError(
                "HTTP 429 Too Many Requests"
            ),
            "translated text",
        ]
    )

    def fake_translate(_text: str, **_: object) -> str:
        response = next(responses)

        if isinstance(response, Exception):
            raise response

        return response

    service.client.translate = fake_translate

    result = service.translate(
        "hello",
        task_id="task-500",
        chapter_id="chapter-1",
    )

    assert result == "translated text"

    assert service.retry_attempts == 2

    key1 = service.key_pool.get_key(
        "translator-key-1"
    )

    key2 = service.key_pool.get_key(
        "translator-key-2"
    )

    assert key1 is not None
    assert key2 is not None

    assert key1.status == APIKeyStatus.COOLDOWN
    assert key2.status == APIKeyStatus.ACTIVE


def test_translation_service_fails_on_permanent_error():
    key_pool = APIKeyPool(
        [
            {
                "key_id": "translator-key-1",
                "api_key": "secret-1",
            },
        ]
    )

    service = TranslationService(
        client=TranslationClient(),
        key_pool=key_pool,
        retry_policy=RetryPolicy(
            base_delay=0.01,
            max_delay=0.05,
            jitter_ratio=0.0,
        ),
        rate_limiter=RateLimiter(
            max_requests=10,
            per_seconds=1.0,
        ),
    )

    def fake_translate(_text: str, **_: object) -> str:
        raise RuntimeError("401 Unauthorized")

    service.client.translate = fake_translate

    with pytest.raises(RuntimeError, match="401 Unauthorized"):
        service.translate("hello")

    assert service.retry_attempts == 1

    key = key_pool.get_key(
        "translator-key-1"
    )

    assert key is not None
    assert key.status == APIKeyStatus.FAILED


# ============================================================
# Idempotent Result Store
# ============================================================


def test_idempotent_result_store_skips_duplicate_writes(tmp_path):
    store = IdempotentResultStore(
        tmp_path / "results.json"
    )

    assert store.write_if_absent(
        "task-700",
        "chapter-1",
        {"text": "translated"},
    ) is True

    assert store.write_if_absent(
        "task-700",
        "chapter-1",
        {"text": "translated"},
    ) is False

    assert store.write_if_absent(
        "task-700",
        "chapter-1",
        {"text": "new translation"},
    ) is False

    assert store.get_result(
        "task-700",
        "chapter-1",
    ) == {"text": "translated"}


# ============================================================
# TaskEngine
# ============================================================


def test_graceful_shutdown_and_structured_logging():
    queue = TaskQueue()

    logger = StructuredLogger()

    engine = TaskEngine(
        queue=queue,
        logger=logger,
        worker_count=1,
        stop_event_timeout_seconds=0.1,
    )

    assert engine.start() is True

    assert engine.shutdown() is True

    assert engine.is_stopped is True

    assert logger.records

    assert logger.records[0]["event"] == "engine_started"
    assert logger.records[-1]["event"] == "shutdown_complete"


def test_engine_logs_required_fields_and_handles_shutdown():
    queue = TaskQueue()

    logger = StructuredLogger()

    engine = TaskEngine(
        queue=queue,
        logger=logger,
        worker_count=1,
        stop_event_timeout_seconds=0.05,
    )

    assert engine.start() is True

    time.sleep(0.05)

    assert engine.shutdown() is True
    assert engine.is_stopped is True

    assert logger.records

    record = logger.records[-1]

    required_keys = {
        "timestamp",
        "level",
        "task_id",
        "chapter_id",
        "worker_id",
        "key_id",
        "event",
        "attempt",
        "duration",
        "error",
    }

    assert required_keys.issubset(record.keys())
    assert record["event"] == "shutdown_complete"


def test_engine_request_shutdown():
    queue = TaskQueue()

    logger = StructuredLogger()

    engine = TaskEngine(
        queue=queue,
        logger=logger,
    )

    assert engine.start() is True

    assert engine.request_shutdown() is True

    assert logger.records[-1]["event"] == "shutdown_requested"

    assert engine.shutdown() is True
    assert engine.is_stopped is True


# ============================================================
# Progress / Output Store
# ============================================================


def test_progress_tracker_and_output_store_cover_progress_and_json_output_separation(
    tmp_path,
):
    tracker = TaskProgressTracker(
        total_chapters=3
    )

    tracker.record_success("ch-1")
    tracker.record_failure(
        "ch-2",
        "timeout",
    )
    tracker.record_success("ch-3")

    snapshot = tracker.snapshot()

    assert snapshot["completed_chapters"] == 2
    assert snapshot["failed_chapters"] == 1
    assert snapshot["progress"] == 2 / 3

    output = TaskOutputStore(
        tmp_path / "task-output.json"
    )

    payload = {
        "text": "translated"
    }

    assert output.save_output(
        "task-202",
        "chapter-1",
        payload,
    ) == payload

    assert output.get_output(
        "task-202",
        "chapter-1",
    ) == payload


# ============================================================
# Retry Policy
# ============================================================


def test_retry_policy_classifies_transient_and_permanent_errors():
    policy = RetryPolicy()

    assert (
        policy.classify_error(
            "HTTP 429 Too Many Requests"
        )
        == ErrorClassification.TRANSIENT
    )

    assert (
        policy.classify_error("timeout")
        == ErrorClassification.TRANSIENT
    )

    assert (
        policy.classify_error("401 Unauthorized")
        == ErrorClassification.PERMANENT
    )

    assert (
        policy.classify_error("bad request")
        == ErrorClassification.PERMANENT
    )


def test_retry_policy_uses_exponential_backoff_with_retry_after_and_jitter():
    policy = RetryPolicy(
        base_delay=1.0,
        max_delay=8.0,
        jitter_ratio=0.2,
    )

    assert policy.should_retry(
        "HTTP 429 Too Many Requests",
        attempt=1,
    )

    assert policy.should_retry(
        "timeout",
        attempt=2,
    )

    assert not policy.should_retry(
        "401 Unauthorized",
        attempt=1,
    )

    delay = policy.next_delay(
        attempt=1,
        retry_after=3.0,
    )

    assert delay == 3.0

    exp_delay = policy.next_delay(
        attempt=3
    )

    assert exp_delay <= 8.0
    assert exp_delay >= 4.0


def test_retry_policy_stops_after_max_retries():
    policy = RetryPolicy(
        max_retries=2
    )

    assert policy.should_retry(
        "timeout",
        attempt=1,
    )

    assert policy.should_retry(
        "timeout",
        attempt=2,
    )

    assert not policy.should_retry(
        "timeout",
        attempt=3,
    )


# ============================================================
# RateLimiter
# ============================================================


def test_rate_limiter_blocks_requests_after_limit_is_reached():
    limiter = RateLimiter(
        max_requests=2,
        per_seconds=1.0,
    )

    assert limiter.acquire()
    assert limiter.acquire()
    assert not limiter.acquire()

    retry_after = limiter.retry_after_seconds()

    assert retry_after > 0


def test_rate_limiter_resets_after_window():
    limiter = RateLimiter(
        max_requests=1,
        per_seconds=0.05,
    )

    assert limiter.acquire()
    assert not limiter.acquire()

    time.sleep(0.07)

    assert limiter.acquire()


# ============================================================
# API Key Pool
# ============================================================


def test_api_key_pool_tracks_key_cooldown_and_recovery():
    pool = APIKeyPool(
        [
            {
                "key_id": "k1",
                "api_key": "secret-1",
            },
            {
                "key_id": "k2",
                "api_key": "secret-2",
            },
        ]
    )

    active_key = pool.acquire_key()

    assert active_key is not None
    assert active_key.status == APIKeyStatus.ACTIVE

    pool.handle_error(
        active_key.key_id,
        "HTTP 429 Too Many Requests",
    )

    updated_key = pool.get_key(
        active_key.key_id
    )

    assert updated_key is not None
    assert updated_key.status == APIKeyStatus.COOLDOWN

    next_key = pool.acquire_key()

    assert next_key is not None
    assert next_key.key_id != active_key.key_id

    pool.handle_error(
        next_key.key_id,
        "401 Unauthorized",
    )

    failed_key = pool.get_key(
        next_key.key_id
    )

    assert failed_key is not None
    assert failed_key.status == APIKeyStatus.FAILED


def test_api_key_pool_returns_none_when_all_keys_unavailable():
    pool = APIKeyPool(
        [
            {
                "key_id": "k1",
                "api_key": "secret-1",
            },
        ]
    )

    key = pool.acquire_key()

    assert key is not None

    pool.handle_error(
        key.key_id,
        "401 Unauthorized",
    )

    assert pool.acquire_key() is None


# ============================================================
# Serialization
# ============================================================


def test_task_round_trip_serialization():
    task = Task(
        task_id="task-1000",
        book_id="book-1000",
        total_chapters=2,
    )

    task.transition_to(TaskStatus.RUNNING)

    task.mark_chapter_completed("chapter-1")

    payload = task.to_dict()

    restored = Task.from_dict(payload)

    assert restored.task_id == task.task_id
    assert restored.book_id == task.book_id
    assert restored.status == task.status
    assert restored.total_chapters == task.total_chapters
    assert restored.completed_chapters == 1
    assert restored.chapter_ids == ["chapter-1"]


def test_chapter_task_round_trip_serialization():
    chapter = ChapterTask(
        chapter_id="chapter-1000",
        task_id="task-1000",
    )

    chapter.transition_to(
        ChapterTaskStatus.RUNNING
    )

    chapter.transition_to(
        ChapterTaskStatus.SUCCESS
    )

    payload = chapter.to_dict()

    restored = ChapterTask.from_dict(payload)

    assert restored.chapter_id == chapter.chapter_id
    assert restored.task_id == chapter.task_id
    assert restored.status == ChapterTaskStatus.SUCCESS
    assert restored.started_at is not None
    assert restored.finished_at is not None