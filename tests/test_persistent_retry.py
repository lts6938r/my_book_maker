from __future__ import annotations

from pathlib import Path

from application.task_handler import (
    PersistentTaskHandler,
)
from persistence.database import (
    SQLiteDatabase,
)
from persistence.repository import (
    TaskRepository,
)
from retry.policy import (
    RetryPolicy,
)
from task_system import (
    Task,
    TaskExecutionResult,
    TaskQueue,
    TaskStatus,
    WorkerPool,
)


def create_database(tmp_path: Path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    return database


def create_task() -> Task:
    return Task.create_translation_task(
        task_id="task-1",
        book_id="book-1",
        total_chapters=1,
    )


def test_retryable_error_becomes_retrying(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(
        database
    )

    task = create_task()

    repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    attempts = 0

    def executor(task):
        nonlocal attempts

        attempts += 1

        if attempts == 1:
            raise TimeoutError(
                "translation timeout"
            )

        return TaskExecutionResult.success_result()

    handler = PersistentTaskHandler(
        repository=repository,
        executor=executor,
        retry_policy=RetryPolicy(
            max_retries=3
        ),
        backoff=None,
    )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(
        timeout=5.0
    )

    pool.shutdown()

    assert attempts == 2

    record = repository.get_task(
        "task-1"
    )

    assert record is not None

    assert record["status"] == (
        TaskStatus.SUCCESS.value
    )

    assert record["retry_count"] == 1


def test_non_retryable_error_becomes_failed(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(
        database
    )

    task = create_task()

    repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    attempts = 0

    def executor(task):
        nonlocal attempts

        attempts += 1

        raise RuntimeError(
            "HTTP 401 Unauthorized"
        )

    handler = PersistentTaskHandler(
        repository=repository,
        executor=executor,
        retry_policy=RetryPolicy(
            max_retries=3
        ),
        backoff=None,
    )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(
        timeout=3.0
    )

    pool.shutdown()

    assert attempts == 1

    record = repository.get_task(
        "task-1"
    )

    assert record is not None

    assert record["status"] == (
        TaskStatus.FAILED.value
    )

    assert record["retry_count"] == 0


def test_retry_budget_is_enforced(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(
        database
    )

    task = create_task()

    repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    attempts = 0

    def executor(task):
        nonlocal attempts

        attempts += 1

        raise TimeoutError(
            "timeout"
        )

    handler = PersistentTaskHandler(
        repository=repository,
        executor=executor,
        retry_policy=RetryPolicy(
            max_retries=2
        ),
        backoff=None,
    )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(
        timeout=5.0
    )

    pool.shutdown()

    # Initial attempt + 2 retries
    assert attempts == 3

    record = repository.get_task(
        "task-1"
    )

    assert record is not None

    assert record["status"] == (
        TaskStatus.FAILED.value
    )

    assert record["retry_count"] == 2


def test_429_is_retryable(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(
        database
    )

    task = create_task()

    repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    attempts = 0

    def executor(task):
        nonlocal attempts

        attempts += 1

        if attempts == 1:
            raise RuntimeError(
                "HTTP 429 Too Many Requests"
            )

        return TaskExecutionResult.success_result()

    handler = PersistentTaskHandler(
        repository=repository,
        executor=executor,
        retry_policy=RetryPolicy(
            max_retries=3
        ),
        backoff=None,
    )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(
        timeout=5.0
    )

    pool.shutdown()

    assert attempts == 2

    record = repository.get_task(
        "task-1"
    )

    assert record["status"] == (
        TaskStatus.SUCCESS.value
    )