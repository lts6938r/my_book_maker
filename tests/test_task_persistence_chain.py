# tests/test_task_persistence_chain.py

from __future__ import annotations

import pytest

from persistence.database import SQLiteDatabase
from persistence.repository import ChapterRepository, TaskRepository
from persistence.startup import TaskStartup
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskQueue,
    TaskStatus,
)

# ============================================================
# Helpers
# ============================================================


def create_database(tmp_path):
    """
    Create an isolated SQLite database for each test.
    """
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    return database


def create_task(
    task_repository: TaskRepository,
    *,
    task_id: str = "task-001",
    book_id: str = "book-001",
    total_chapters: int = 1,
    status: TaskStatus = TaskStatus.PENDING,
) -> Task:
    """
    Create and persist a parent Task.
    """

    task = Task(
        task_id=task_id,
        book_id=book_id,
        total_chapters=total_chapters,
        status=status,
    )

    task_repository.save_task(task)

    return task


def create_chapter(
    chapter_repository: ChapterRepository,
    *,
    chapter_id: str,
    task_id: str,
    chapter_index: int = 0,
    status: ChapterTaskStatus = ChapterTaskStatus.PENDING,
    retry_count: int = 0,
) -> ChapterTask:
    """
    Create and persist a ChapterTask.
    """

    chapter = ChapterTask(
        chapter_id=chapter_id,
        task_id=task_id,
        status=status,
        retry_count=retry_count,
    )

    chapter_repository.create(
        chapter,
        chapter_index=chapter_index,
    )

    return chapter


def build_startup(
    task_repository: TaskRepository,
    chapter_repository: ChapterRepository,
    queue: TaskQueue,
) -> TaskStartup:
    return TaskStartup(
        repository=task_repository,
        chapter_repository=chapter_repository,
        queue=queue,
    )


def drain_queue(
    queue: TaskQueue,
) -> list[ChapterTask]:
    """
    Drain all currently queued ChapterTask objects.

    Important:
    dequeue() does NOT call task_done() for real tasks.
    Therefore this helper calls task_done() after consuming them.
    """

    tasks: list[ChapterTask] = []

    while True:
        task = queue.dequeue(
            timeout=0.01
        )

        if task is None:
            break

        tasks.append(task)

        queue.task_done()

    return tasks


# ============================================================
# Fixtures
# ============================================================


@pytest.fixture
def persistence(tmp_path):
    """
    Complete isolated persistence/runtime setup.
    """

    database = create_database(
        tmp_path
    )

    task_repository = TaskRepository(
        database
    )

    chapter_repository = ChapterRepository(
        database
    )

    queue = TaskQueue()

    startup = build_startup(
        task_repository,
        chapter_repository,
        queue,
    )

    return {
        "database": database,
        "task_repository": task_repository,
        "chapter_repository": chapter_repository,
        "queue": queue,
        "startup": startup,
    }


# ============================================================
# 1. Startup loads PENDING / RETRYING chapters
# ============================================================


def test_startup_loads_pending_and_retrying_tasks(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    # --------------------------------------------------------
    # Parent Task
    # --------------------------------------------------------

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=3,
    )

    # --------------------------------------------------------
    # Chapters
    # --------------------------------------------------------

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.PENDING,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-002",
        task_id="task-001",
        chapter_index=1,
        status=ChapterTaskStatus.RETRYING,
        retry_count=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-003",
        task_id="task-001",
        chapter_index=2,
        status=ChapterTaskStatus.SUCCESS,
    )

    # --------------------------------------------------------
    # Startup
    # --------------------------------------------------------

    loaded = startup.recover()

    assert loaded == 2

    queued = drain_queue(queue)

    assert len(queued) == 2

    assert {
        chapter.chapter_id
        for chapter in queued
    } == {
        "chapter-001",
        "chapter-002",
    }

    # --------------------------------------------------------
    # Verify retry count survived persistence
    # --------------------------------------------------------

    retrying = next(
        chapter
        for chapter in queued
        if chapter.chapter_id
        == "chapter-002"
    )

    assert retrying.retry_count == 1

    # SUCCESS must not be reloaded.
    assert all(
        chapter.chapter_id
        != "chapter-003"
        for chapter in queued
    )


# ============================================================
# 2. RUNNING chapter recovery
# ============================================================


def test_startup_recovers_running_task(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=2,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-running",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.RUNNING,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-pending",
        task_id="task-001",
        chapter_index=1,
        status=ChapterTaskStatus.PENDING,
    )

    loaded = startup.recover()

    assert loaded == 2

    running_record = (
        chapter_repository.get(
            "chapter-running"
        )
    )

    assert running_record is not None

    assert (
        running_record["status"]
        == ChapterTaskStatus.RETRYING.value
    )

    queued = drain_queue(queue)

    assert {
        chapter.chapter_id
        for chapter in queued
    } == {
        "chapter-running",
        "chapter-pending",
    }

    recovered_running = next(
        chapter
        for chapter in queued
        if chapter.chapter_id
        == "chapter-running"
    )

    assert (
        recovered_running.status
        == ChapterTaskStatus.RETRYING
    )


# ============================================================
# 3. Parent Task recovery
# ============================================================


def test_startup_recovers_running_parent_task(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-running",
        total_chapters=1,
        status=TaskStatus.RUNNING,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-running",
        chapter_index=0,
        status=ChapterTaskStatus.RUNNING,
    )

    startup.recover()

    task_record = task_repository.get(
        "task-running"
    )

    assert task_record is not None

    assert (
        task_record["status"]
        == TaskStatus.RETRYING.value
    )

    chapter_record = (
        chapter_repository.get(
            "chapter-001"
        )
    )

    assert chapter_record is not None

    assert (
        chapter_record["status"]
        == ChapterTaskStatus.RETRYING.value
    )

    queued = drain_queue(queue)

    assert len(queued) == 1

    assert (
        queued[0].chapter_id
        == "chapter-001"
    )


# ============================================================
# 4. SUCCESS chapter is never reloaded
# ============================================================


def test_successful_chapter_is_not_reloaded(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=2,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-success",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.SUCCESS,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-pending",
        task_id="task-001",
        chapter_index=1,
        status=ChapterTaskStatus.PENDING,
    )

    loaded = startup.recover()

    assert loaded == 1

    queued = drain_queue(queue)

    assert len(queued) == 1

    assert (
        queued[0].chapter_id
        == "chapter-pending"
    )


# ============================================================
# 5. FAILED chapter is not automatically runnable
# ============================================================


def test_failed_chapter_is_not_loaded(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-failed",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.FAILED,
        retry_count=3,
    )

    loaded = startup.recover()

    assert loaded == 0

    assert queue.is_empty()


# ============================================================
# 6. Chapter mapper correctness
# ============================================================


def test_chapter_record_is_restored_as_chapter_task(
    persistence,
):
    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        persistence["task_repository"],
        task_id="task-001",
        total_chapters=1,
    )

    chapter = create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.RETRYING,
        retry_count=2,
    )

    record = chapter_repository.get(
        "chapter-001"
    )

    assert record is not None

    from persistence.task_mapper import (
        record_to_chapter_task,
    )

    restored = record_to_chapter_task(
        record
    )

    assert isinstance(
        restored,
        ChapterTask,
    )

    assert (
        restored.chapter_id
        == chapter.chapter_id
    )

    assert (
        restored.task_id
        == chapter.task_id
    )

    assert (
        restored.status
        == ChapterTaskStatus.RETRYING
    )

    assert restored.retry_count == 2

    # Most importantly:
    # ChapterTask must not be treated as Task.
    assert not hasattr(
        restored,
        "book_id",
    )


# ============================================================
# 7. Task mapper correctness
# ============================================================


def test_task_record_is_restored_as_task(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    task = create_task(
        task_repository,
        task_id="task-001",
        book_id="book-001",
        total_chapters=5,
        status=TaskStatus.PENDING,
    )

    record = task_repository.get(
        "task-001"
    )

    assert record is not None

    from persistence.task_mapper import (
        record_to_task,
    )

    restored = record_to_task(
        record
    )

    assert isinstance(
        restored,
        Task,
    )

    assert (
        restored.task_id
        == task.task_id
    )

    assert (
        restored.book_id
        == task.book_id
    )

    assert (
        restored.total_chapters
        == 5
    )

    assert (
        restored.status
        == TaskStatus.PENDING
    )


# ============================================================
# 8. Retry increment
# ============================================================


def test_chapter_retry_count_is_persisted(
    persistence,
):
    chapter_repository = persistence[
        "chapter_repository"
    ]

    task_repository = persistence[
        "task_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.RETRYING,
        retry_count=0,
    )

    retry_count = (
        chapter_repository.increment_retry(
            "chapter-001",
            error="temporary error",
        )
    )

    assert retry_count == 1

    record = chapter_repository.get(
        "chapter-001"
    )

    assert record is not None

    assert record["retry_count"] == 1

    assert (
        record["error"]
        == "temporary error"
    )


# ============================================================
# 9. Retry chapter becomes runnable
# ============================================================


def test_retrying_chapter_is_runnable(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.RETRYING,
        retry_count=2,
    )

    runnable = (
        chapter_repository.get_runnable()
    )

    assert len(runnable) == 1

    assert (
        runnable[0]["chapter_id"]
        == "chapter-001"
    )


# ============================================================
# 10. Queue join with normal task
# ============================================================


def test_queue_join_after_normal_task(
    persistence,
):
    queue = persistence["queue"]

    task = ChapterTask(
        chapter_id="chapter-001",
        task_id="task-001",
    )

    queue.enqueue(task)

    dequeued = queue.dequeue(
        timeout=0.1
    )

    assert dequeued is not None

    assert (
        dequeued.chapter_id
        == "chapter-001"
    )

    queue.task_done()

    assert queue.join(
        timeout=1.0
    ) is True


# ============================================================
# 11. Queue join after retry simulation
# ============================================================


def test_worker_pool_retry_does_not_break_queue_join(
    persistence,
):
    queue = persistence["queue"]

    task = ChapterTask(
        chapter_id="chapter-001",
        task_id="task-001",
    )

    queue.enqueue(task)

    first = queue.dequeue(
        timeout=0.1
    )

    assert first is not None

    # Simulate worker deciding to retry.
    #
    # The important invariant:
    # the currently consumed queue item must eventually
    # receive exactly one task_done().
    first.retry_count += 1
    first.status = ChapterTaskStatus.RETRYING

    queue.task_done()

    # Re-enqueue the retry.
    queue.enqueue(first)

    second = queue.dequeue(
        timeout=0.1
    )

    assert second is not None

    assert (
        second.retry_count == 1
    )

    queue.task_done()

    assert queue.join(
        timeout=1.0
    ) is True


# ============================================================
# 12. Queue wake sentinel does not break join
# ============================================================


def test_queue_wake_sentinel_does_not_break_join(
    persistence,
):
    queue = persistence["queue"]

    queue.wake_workers(
        count=2
    )

    # Sentinel is consumed internally.
    assert (
        queue.dequeue(
            timeout=0.1
        )
        is None
    )

    assert (
        queue.dequeue(
            timeout=0.1
        )
        is None
    )

    assert queue.join(
        timeout=1.0
    ) is True


# ============================================================
# 13. Graceful shutdown wakeup
# ============================================================


def test_worker_pool_graceful_shutdown(
    persistence,
):
    queue = persistence["queue"]

    queue.wake_workers(
        count=3
    )

    results = []

    for _ in range(3):
        result = queue.dequeue(
            timeout=0.2
        )

        results.append(result)

    assert results == [
        None,
        None,
        None,
    ]

    assert queue.join(
        timeout=1.0
    ) is True


# ============================================================
# 14. Attempt persistence
# ============================================================


def test_chapter_attempt_can_be_recorded(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
    )

    attempt_id = (
        chapter_repository.create_attempt(
            task_id="task-001",
            chapter_id="chapter-001",
            attempt=1,
            worker_id="worker-001",
            status="RUNNING",
        )
    )

    assert attempt_id > 0

    assert (
        chapter_repository.finish_attempt(
            attempt_id,
            status="FAILED",
            error="temporary API error",
        )
        is True
    )

    with persistence["database"].connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM task_attempts
            WHERE id = ?
            """,
            (attempt_id,),
        ).fetchone()

    assert row is not None

    assert row["task_id"] == "task-001"

    assert (
        row["chapter_id"]
        == "chapter-001"
    )

    assert row["attempt"] == 1

    assert (
        row["worker_id"]
        == "worker-001"
    )

    assert row["status"] == "FAILED"

    assert (
        row["error"]
        == "temporary API error"
    )

    assert (
        row["finished_at"]
        is not None
    )


# ============================================================
# 15. Chapter result persistence
# ============================================================


def test_chapter_result_is_persisted(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
    )

    updated = (
        chapter_repository.update_result(
            "chapter-001",
            result_path="/tmp/chapter-001.json",
            source_hash="abc123",
        )
    )

    assert updated is True

    record = chapter_repository.get(
        "chapter-001"
    )

    assert record is not None

    assert (
        record["result_path"]
        == "/tmp/chapter-001.json"
    )

    assert (
        record["source_hash"]
        == "abc123"
    )


# ============================================================
# 16. Process restart recovery
# ============================================================


def test_full_process_restart_recovery(
    tmp_path,
):
    database_path = (
        tmp_path / "tasks.db"
    )

    # ========================================================
    # Process #1
    # ========================================================

    database1 = SQLiteDatabase(
        database_path
    )

    database1.initialize()

    task_repository1 = TaskRepository(
        database1
    )

    chapter_repository1 = ChapterRepository(
        database1
    )

    queue1 = TaskQueue()

    task = create_task(
        task_repository1,
        task_id="task-001",
        book_id="book-001",
        total_chapters=2,
        status=TaskStatus.RUNNING,
    )

    create_chapter(
        chapter_repository1,
        chapter_id="chapter-running",
        task_id=task.task_id,
        chapter_index=0,
        status=ChapterTaskStatus.RUNNING,
    )

    create_chapter(
        chapter_repository1,
        chapter_id="chapter-pending",
        task_id=task.task_id,
        chapter_index=1,
        status=ChapterTaskStatus.PENDING,
    )

    # Simulate process crash.
    del queue1
    del task_repository1
    del chapter_repository1
    del database1

    # ========================================================
    # Process #2
    # ========================================================

    database2 = SQLiteDatabase(
        database_path
    )

    database2.initialize()

    task_repository2 = TaskRepository(
        database2
    )

    chapter_repository2 = ChapterRepository(
        database2
    )

    queue2 = TaskQueue()

    startup2 = build_startup(
        task_repository2,
        chapter_repository2,
        queue2,
    )

    loaded = startup2.recover()

    assert loaded == 2

    # Parent Task must be recovered.
    task_record = task_repository2.get(
        "task-001"
    )

    assert task_record is not None

    assert (
        task_record["status"]
        == TaskStatus.RETRYING.value
    )

    # Running Chapter must be recovered.
    chapter_record = (
        chapter_repository2.get(
            "chapter-running"
        )
    )

    assert chapter_record is not None

    assert (
        chapter_record["status"]
        == ChapterTaskStatus.RETRYING.value
    )

    # Both runnable chapters must be queued.
    queued = drain_queue(queue2)

    assert {
        chapter.chapter_id
        for chapter in queued
    } == {
        "chapter-running",
        "chapter-pending",
    }


# ============================================================
# 17. Repeated startup is idempotent at persistence level
# ============================================================


def test_recovery_does_not_duplicate_database_records(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    chapter = ChapterTask(
        chapter_id="chapter-001",
        task_id="task-001",
    )

    first = chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    second = chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    assert first is True
    assert second is False

    records = (
        chapter_repository.get_by_task(
            "task-001"
        )
    )

    assert len(records) == 1


# ============================================================
# 18. Parent task duplicate protection
# ============================================================


def test_task_duplicate_is_ignored(
    persistence,
):
    repository = persistence[
        "task_repository"
    ]

    task1 = Task(
        task_id="task-001",
        book_id="book-001",
        total_chapters=1,
    )

    task2 = Task(
        task_id="task-001",
        book_id="book-002",
        total_chapters=999,
    )

    assert (
        repository.save_task(task1)
        is True
    )

    assert (
        repository.save_task(task2)
        is False
    )

    record = repository.get(
        "task-001"
    )

    assert record is not None

    # Original record must remain unchanged.
    assert (
        record["book_id"]
        == "book-001"
    )

    assert (
        record["total_chapters"]
        == 1
    )


# ============================================================
# 19. Chapter state update
# ============================================================


def test_chapter_status_update(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
        status=ChapterTaskStatus.PENDING,
    )

    assert (
        chapter_repository.update_status(
            "chapter-001",
            ChapterTaskStatus.RUNNING,
        )
        is True
    )

    record = chapter_repository.get(
        "chapter-001"
    )

    assert record is not None

    assert (
        record["status"]
        == ChapterTaskStatus.RUNNING.value
    )

    assert (
        record["started_at"]
        is not None
    )

    assert (
        chapter_repository.update_status(
            "chapter-001",
            ChapterTaskStatus.SUCCESS,
        )
        is True
    )

    record = chapter_repository.get(
        "chapter-001"
    )

    assert record is not None

    assert (
        record["status"]
        == ChapterTaskStatus.SUCCESS.value
    )

    assert (
        record["finished_at"]
        is not None
    )


# ============================================================
# 20. Parent Task state update
# ============================================================


def test_parent_task_state_update(
    persistence,
):
    repository = persistence[
        "task_repository"
    ]

    create_task(
        repository,
        task_id="task-001",
        total_chapters=1,
        status=TaskStatus.PENDING,
    )

    assert (
        repository.update_status(
            "task-001",
            TaskStatus.RUNNING,
        )
        is True
    )

    record = repository.get(
        "task-001"
    )

    assert record is not None

    assert (
        record["status"]
        == TaskStatus.RUNNING.value
    )

    assert (
        record["started_at"]
        is not None
    )

    assert (
        repository.update_status(
            "task-001",
            TaskStatus.SUCCESS,
        )
        is True
    )

    record = repository.get(
        "task-001"
    )

    assert record is not None

    assert (
        record["status"]
        == TaskStatus.SUCCESS.value
    )

    assert (
        record["finished_at"]
        is not None
    )


# ============================================================
# 21. Task transition is conditional
# ============================================================


def test_task_transition_is_compare_and_set_like(
    persistence,
):
    repository = persistence[
        "task_repository"
    ]

    create_task(
        repository,
        task_id="task-001",
        total_chapters=1,
        status=TaskStatus.PENDING,
    )

    first = repository.transition(
        "task-001",
        TaskStatus.PENDING.value,
        TaskStatus.RUNNING.value,
    )

    assert first is True

    # Same transition cannot succeed twice.
    second = repository.transition(
        "task-001",
        TaskStatus.PENDING.value,
        TaskStatus.RUNNING.value,
    )

    assert second is False


# ============================================================
# 22. Multiple tasks / chapters isolation
# ============================================================


def test_multiple_tasks_are_isolated(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=1,
    )

    create_task(
        task_repository,
        task_id="task-002",
        total_chapters=1,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-002",
        task_id="task-002",
        chapter_index=0,
    )

    loaded = startup.recover()

    assert loaded == 2

    queued = drain_queue(queue)

    assert {
        (
            chapter.task_id,
            chapter.chapter_id,
        )
        for chapter in queued
    } == {
        (
            "task-001",
            "chapter-001",
        ),
        (
            "task-002",
            "chapter-002",
        ),
    }


# ============================================================
# 23. Chapter ordering
# ============================================================


def test_runnable_chapters_are_loaded_in_chapter_order(
    persistence,
):
    task_repository = persistence[
        "task_repository"
    ]

    chapter_repository = persistence[
        "chapter_repository"
    ]

    queue = persistence["queue"]

    startup = persistence["startup"]

    create_task(
        task_repository,
        task_id="task-001",
        total_chapters=3,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-003",
        task_id="task-001",
        chapter_index=2,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-001",
        task_id="task-001",
        chapter_index=0,
    )

    create_chapter(
        chapter_repository,
        chapter_id="chapter-002",
        task_id="task-001",
        chapter_index=1,
    )

    loaded = startup.recover()

    assert loaded == 3

    queued = drain_queue(queue)

    assert [
        chapter.chapter_id
        for chapter in queued
    ] == [
        "chapter-001",
        "chapter-002",
        "chapter-003",
    ]


# ============================================================
# 24. Empty startup
# ============================================================


def test_startup_with_empty_database(
    persistence,
):
    startup = persistence["startup"]

    queue = persistence["queue"]

    loaded = startup.recover()

    assert loaded == 0

    assert queue.is_empty()


# ============================================================
# 25. Retry -> queue -> task_done invariant
# ============================================================


def test_retry_cycle_preserves_queue_join_invariant(
    persistence,
):
    queue = persistence["queue"]

    task = ChapterTask(
        chapter_id="chapter-001",
        task_id="task-001",
        status=ChapterTaskStatus.RETRYING,
        retry_count=1,
    )

    queue.enqueue(task)

    consumed = queue.dequeue(
        timeout=0.1
    )

    assert consumed is not None

    assert (
        consumed.status
        == ChapterTaskStatus.RETRYING
    )

    # First queue item completed.
    queue.task_done()

    # Retry becomes another queue item.
    consumed.status = (
        ChapterTaskStatus.RETRYING
    )
    consumed.retry_count += 1

    queue.enqueue(consumed)

    retry = queue.dequeue(
        timeout=0.1
    )

    assert retry is not None

    assert retry.retry_count == 2

    queue.task_done()

    assert queue.join(
        timeout=1.0
    ) is True