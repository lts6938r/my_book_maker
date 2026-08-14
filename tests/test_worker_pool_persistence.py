from __future__ import annotations

import threading
import time
from pathlib import Path

from persistence.database import SQLiteDatabase
from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from task_system import (
    Task,
    TaskExecutionResult,
    TaskQueue,
    TaskStatus,
    WorkerPool,
)

# ============================================================
# Helpers
# ============================================================


def create_database(tmp_path: Path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )
    database.initialize()

    return database


def create_task(
    task_id: str = "task-1",
    book_id: str = "book-1",
) -> Task:
    return Task.create_translation_task(
        task_id=task_id,
        book_id=book_id,
        total_chapters=1,
    )


def create_chapter(
    chapter_id: str,
    task_id: str,
):
    from task_system import ChapterTask

    return ChapterTask(
        chapter_id=chapter_id,
        task_id=task_id,
    )


# ============================================================
# Basic WorkerPool
# ============================================================


def test_worker_pool_executes_task():
    queue = TaskQueue()

    task = create_task()

    queue.enqueue(task)

    executed = []

    def handler(task, worker_pool):
        executed.append(task.task_id)

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=2,
    )

    pool.start()

    assert queue.join(timeout=2.0)

    pool.shutdown()

    assert executed == ["task-1"]


def test_worker_pool_supports_multiple_workers():
    queue = TaskQueue()

    tasks = [
        create_task(f"task-{i}")
        for i in range(10)
    ]

    for task in tasks:
        queue.enqueue(task)

    executed = []

    lock = threading.Lock()

    def handler(task, worker_pool):
        with lock:
            executed.append(task.task_id)

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=4,
    )

    pool.start()

    assert queue.join(timeout=3.0)

    pool.shutdown()

    assert len(executed) == 10
    assert set(executed) == {
        f"task-{i}"
        for i in range(10)
    }


# ============================================================
# Retry
# ============================================================


def test_worker_pool_retry_requeues_task():
    queue = TaskQueue()

    task = create_task()

    queue.enqueue(task)

    attempts = []

    def handler(task, worker_pool):
        attempts.append(task.task_id)

        if len(attempts) == 1:
            return TaskExecutionResult.retry_result(
                "temporary error"
            )

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=3.0)

    pool.shutdown()

    assert attempts == [
        "task-1",
        "task-1",
    ]


def test_retry_does_not_break_queue_join():
    queue = TaskQueue()

    task = create_task()

    queue.enqueue(task)

    attempts = 0

    def handler(task, worker_pool):
        nonlocal attempts

        attempts += 1

        if attempts < 3:
            return TaskExecutionResult.retry_result(
                f"temporary-{attempts}"
            )

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=3.0)

    pool.shutdown()

    assert attempts == 3


# ============================================================
# Failure
# ============================================================


def test_worker_pool_does_not_retry_permanent_failure():
    queue = TaskQueue()

    task = create_task()

    queue.enqueue(task)

    attempts = 0

    def handler(task, worker_pool):
        nonlocal attempts

        attempts += 1

        return TaskExecutionResult.failure_result(
            "permanent error"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=2.0)

    pool.shutdown()

    assert attempts == 1


# ============================================================
# Worker exception isolation
# ============================================================


def test_worker_exception_does_not_kill_pool():
    queue = TaskQueue()

    queue.enqueue(
        create_task("task-1")
    )

    queue.enqueue(
        create_task("task-2")
    )

    executed = []

    def handler(task, worker_pool):
        if task.task_id == "task-1":
            raise RuntimeError(
                "worker handler crashed"
            )

        executed.append(task.task_id)

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=3.0)

    pool.shutdown()

    assert executed == ["task-2"]


# ============================================================
# Graceful shutdown
# ============================================================


def test_worker_pool_graceful_shutdown():
    queue = TaskQueue()

    started = threading.Event()
    release = threading.Event()

    queue.enqueue(
        create_task()
    )

    def handler(task, worker_pool):
        started.set()

        release.wait(timeout=2.0)

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=2,
    )

    pool.start()

    assert started.wait(timeout=1.0)

    release.set()

    assert queue.join(timeout=3.0)

    pool.shutdown()

    assert not pool.is_running()


# ============================================================
# Persistent task state
# ============================================================


def test_successful_task_is_persisted(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(database)

    task = create_task()

    assert repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    def handler(task, worker_pool):
        repository.update_status(
            task.task_id,
            TaskStatus.RUNNING,
        )

        repository.update_status(
            task.task_id,
            TaskStatus.SUCCESS,
        )

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=2.0)

    pool.shutdown()

    record = repository.get_task(
        "task-1"
    )

    assert record is not None

    assert record["status"] == (
        TaskStatus.SUCCESS.value
    )


def test_failed_task_is_persisted(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    repository = TaskRepository(database)

    task = create_task()

    repository.save_task(task)

    queue = TaskQueue()

    queue.enqueue(task)

    def handler(task, worker_pool):
        repository.update_status(
            task.task_id,
            TaskStatus.RUNNING,
        )

        repository.update_status(
            task.task_id,
            TaskStatus.FAILED,
            error="translation failed",
        )

        return TaskExecutionResult.failure_result(
            "translation failed"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    assert queue.join(timeout=2.0)

    pool.shutdown()

    record = repository.get_task(
        "task-1"
    )

    assert record is not None

    assert record["status"] == (
        TaskStatus.FAILED.value
    )

    assert record["error"] == (
        "translation failed"
    )


# ============================================================
# Chapter-level persistence
# ============================================================


def test_chapter_retry_count_is_persisted(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    task_repository = TaskRepository(
        database
    )

    chapter_repository = ChapterRepository(
        database
    )

    task = create_task()

    task_repository.save_task(task)

    chapter = create_chapter(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    retry_count = (
        chapter_repository.increment_retry(
            "chapter-1",
            "temporary failure",
        )
    )

    assert retry_count == 1

    retry_count = (
        chapter_repository.increment_retry(
            "chapter-1",
            "temporary failure",
        )
    )

    assert retry_count == 2

    record = chapter_repository.get(
        "chapter-1"
    )

    assert record is not None

    assert record["retry_count"] == 2

    assert record["error"] == (
        "temporary failure"
    )


# ============================================================
# Attempt tracking
# ============================================================


def test_attempt_lifecycle_is_persisted(
    tmp_path: Path,
):
    database = create_database(tmp_path)

    task_repository = TaskRepository(
        database
    )

    chapter_repository = ChapterRepository(
        database
    )

    task = create_task()

    task_repository.save_task(task)

    chapter = create_chapter(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    attempt_id = (
        chapter_repository.create_attempt(
            task_id="task-1",
            chapter_id="chapter-1",
            attempt=1,
            worker_id="worker-1",
            status="RUNNING",
        )
    )

    assert attempt_id > 0

    assert chapter_repository.finish_attempt(
        attempt_id,
        status="FAILED",
        error="timeout",
    )

    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM task_attempts
            WHERE id = ?
            """,
            (attempt_id,),
        ).fetchone()

    assert row is not None
    assert row["status"] == "FAILED"
    assert row["error"] == "timeout"
    assert row["finished_at"] is not None


# ============================================================
# Concurrency safety
# ============================================================


def test_each_task_is_executed_once(
    tmp_path: Path,
):
    queue = TaskQueue()

    tasks = [
        create_task(f"task-{i}")
        for i in range(50)
    ]

    for task in tasks:
        queue.enqueue(task)

    counts: dict[str, int] = {}
    lock = threading.Lock()

    def handler(task, worker_pool):
        with lock:
            counts[task.task_id] = (
                counts.get(task.task_id, 0)
                + 1
            )

        time.sleep(0.005)

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=8,
    )

    pool.start()

    assert queue.join(timeout=5.0)

    pool.shutdown()

    assert len(counts) == 50

    assert all(
        count == 1
        for count in counts.values()
    )


# ============================================================
# Empty queue
# ============================================================


def test_worker_pool_can_start_with_empty_queue():
    queue = TaskQueue()

    pool = WorkerPool(
        queue=queue,
        handler=lambda task, worker_pool:
            TaskExecutionResult.success_result(),
        worker_count=2,
    )

    pool.start()

    time.sleep(0.1)

    pool.shutdown()

    assert not pool.is_running()