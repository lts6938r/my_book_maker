from __future__ import annotations

import time
from unittest.mock import Mock

from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from persistence.task_loader import TaskLoader
from task_system import (
    ChapterTaskStatus,
    TaskExecutionResult,
    TaskExecutionStatus,
    TaskQueue,
    WorkerPool,
)

# ============================================================
# Helpers
# ============================================================


def wait_until(
    predicate,
    timeout: float = 3.0,
    interval: float = 0.01,
):
    """
    Wait until predicate() returns True.
    """
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(interval)

    return False


# ============================================================
# 1. Successful translation
# ============================================================


def test_translation_pipeline_success(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    ChapterTask:

        PENDING
           ↓
        RUNNING
           ↓
        SUCCESS
    """

    task_repository: TaskRepository = (
        repositories["task"]
    )

    chapter_repository: ChapterRepository = (
        repositories["chapter"]
    )

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=1,
        )
    )

    chapter = create_chapter_task(
        task_id="task-1",
        chapter_id="chapter-1",
    )

    chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    queue = TaskQueue()

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    assert loader.load() == 1

    handler = Mock(
        return_value=TaskExecutionResult.success_result(
            result_path="/tmp/chapter-1.txt"
        )
    )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: queue.is_empty()
        )

        assert wait_until(
            lambda: handler.called
        )

    finally:
        worker.shutdown()

    assert handler.call_count == 1

    executed_task = (
        handler.call_args.args[0]
    )

    assert executed_task.task_id == "task-1"
    assert executed_task.chapter_id == "chapter-1"

    assert (
        executed_task.status
        == ChapterTaskStatus.SUCCESS
    )

    assert (
        executed_task.result_path
        == "/tmp/chapter-1.txt"
    )


# ============================================================
# 2. Translation result is persisted
# ============================================================


def test_translation_pipeline_persists_success(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    Verify that the persistence layer contains the final
    ChapterTask state after successful execution.
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=1,
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
        ),
        chapter_index=0,
    )

    queue = TaskQueue()

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    loader.load()

    chapter_task = queue.dequeue()

    assert chapter_task is not None

    assert (
        chapter_task.status
        == ChapterTaskStatus.PENDING
    )

    chapter_task.mark_running()

    result = TaskExecutionResult.success_result(
        result_path="/tmp/chapter-1.txt"
    )

    assert (
        result.status
        == TaskExecutionStatus.SUCCESS
    )

    chapter_task.mark_success(
        result.result_path
    )

    # Runtime state should be SUCCESS.
    assert (
        chapter_task.status
        == ChapterTaskStatus.SUCCESS
    )

    assert (
        chapter_task.result_path
        == "/tmp/chapter-1.txt"
    )

    # Persist the final runtime state.
    chapter_repository.update_from_task(
        chapter_task
    )

    queue.task_done()

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record is not None

    assert record["status"] == "SUCCESS"

    assert (
        record["result_path"]
        == "/tmp/chapter-1.txt"
    )

    assert record["finished_at"] is not None


# ============================================================
# 3. Retry
# ============================================================


def test_translation_pipeline_retries_transient_failure(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    A transient translation failure should:

        RUNNING
           ↓
        RETRYING
           ↓
        RUNNING
           ↓
        SUCCESS
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=1,
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
        ),
        chapter_index=0,
    )

    queue = TaskQueue()

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    loader.load()

    calls = []

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        calls.append(
            chapter_task.retry_count
        )

        if len(calls) == 1:
            return (
                TaskExecutionResult.retry_result(
                    "temporary translation failure"
                )
            )

        return (
            TaskExecutionResult.success_result(
                "/tmp/chapter-1.txt"
            )
        )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: len(calls) >= 2
        )

        assert wait_until(
            lambda: queue.is_empty()
        )

    finally:
        worker.shutdown()

    assert len(calls) == 2

    assert calls[0] == 0
    assert calls[1] == 1


# ============================================================
# 4. Retry eventually fails
# ============================================================


def test_translation_pipeline_retry_exhaustion(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    Repeated transient failures eventually become FAILED.
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=1,
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
        ),
        chapter_index=0,
    )

    queue = TaskQueue()

    TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    ).load()

    handler = Mock(
        return_value=TaskExecutionResult.retry_result(
            "temporary failure"
        )
    )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: (
                handler.call_count >= 2
            )
        )

    finally:
        worker.shutdown()

    executed_task = (
        handler.call_args.args[0]
    )

    assert (
        executed_task.status
        == ChapterTaskStatus.FAILED
    )

    assert (
        executed_task.error
        == "temporary failure"
    )


# ============================================================
# 5. Permanent failure
# ============================================================


def test_translation_pipeline_permanent_failure(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    FAILURE must not enter the retry loop.
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=1,
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
        ),
        chapter_index=0,
    )

    queue = TaskQueue()

    TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    ).load()

    handler = Mock(
        return_value=TaskExecutionResult.failure_result(
            "invalid source document"
        )
    )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: handler.called
        )

        # Allow worker to finish.
        assert wait_until(
            lambda: queue.is_empty()
        )

    finally:
        worker.shutdown()

    assert handler.call_count == 1

    executed_task = (
        handler.call_args.args[0]
    )

    assert (
        executed_task.status
        == ChapterTaskStatus.FAILED
    )

    assert (
        executed_task.error
        == "invalid source document"
    )

    assert executed_task.retry_count == 0


# ============================================================
# 6. Multiple chapters execute independently
# ============================================================


def test_translation_pipeline_multiple_chapters(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    One parent Task can contain multiple ChapterTasks.

    Each ChapterTask is independently executable.
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=3,
        )
    )

    for index in range(3):
        chapter_repository.create(
            create_chapter_task(
                task_id="task-1",
                chapter_id=f"chapter-{index + 1}",
            ),
            chapter_index=index,
        )

    queue = TaskQueue()

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    assert loader.load() == 3

    executed = []

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        executed.append(
            chapter_task.chapter_id
        )

        return (
            TaskExecutionResult.success_result()
        )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=2,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: len(executed) == 3
        )

    finally:
        worker.shutdown()

    assert set(executed) == {
        "chapter-1",
        "chapter-2",
        "chapter-3",
    }


# ============================================================
# 7. Chapter identity is preserved through pipeline
# ============================================================


def test_translation_pipeline_preserves_identity(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    task_id + chapter_id must remain stable throughout:

        DB
        ↓
        TaskLoader
        ↓
        Queue
        ↓
        WorkerPool
        ↓
        Handler
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="book-task-123",
            total_chapters=1,
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="book-task-123",
            chapter_id="chapter-42",
        ),
        chapter_index=0,
    )

    queue = TaskQueue()

    TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    ).load()

    handler = Mock(
        return_value=TaskExecutionResult.success_result()
    )

    worker = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: handler.called
        )

    finally:
        worker.shutdown()

    chapter_task = (
        handler.call_args.args[0]
    )

    assert (
        chapter_task.task_id
        == "book-task-123"
    )

    assert (
        chapter_task.chapter_id
        == "chapter-42"
    )

    assert (
        chapter_task.execution_id
        == "book-task-123:chapter-42"
    )


# ============================================================
# 8. Complete translation pipeline
# ============================================================


def test_translation_pipeline_end_to_end(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    End-to-end persistence/runtime pipeline:

        Parent Task
             ↓
        Chapter persistence
             ↓
        TaskLoader
             ↓
        TaskQueue
             ↓
        WorkerPool
             ↓
        Translation handler
             ↓
        ChapterTask SUCCESS
    """

    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

    # --------------------------------------------------------
    # 1. Persist parent Task
    # --------------------------------------------------------

    task_repository.save_task(
        create_task(
            task_id="task-1",
            total_chapters=2,
        )
    )

    # --------------------------------------------------------
    # 2. Persist chapters
    # --------------------------------------------------------

    for index in range(2):
        chapter_repository.create(
            create_chapter_task(
                task_id="task-1",
                chapter_id=f"chapter-{index + 1}",
            ),
            chapter_index=index,
        )

    # --------------------------------------------------------
    # 3. Load runnable chapters
    # --------------------------------------------------------

    queue = TaskQueue()

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    assert loader.load() == 2

    # --------------------------------------------------------
    # 4. Translation handler
    # --------------------------------------------------------

    completed = []

    def translation_handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        completed.append(
            (
                chapter_task.task_id,
                chapter_task.chapter_id,
            )
        )

        return (
            TaskExecutionResult.success_result(
                result_path=(
                    f"/tmp/"
                    f"{chapter_task.chapter_id}.txt"
                )
            )
        )

    # --------------------------------------------------------
    # 5. Start WorkerPool
    # --------------------------------------------------------

    worker = WorkerPool(
        queue=queue,
        handler=translation_handler,
        worker_count=2,
    )

    worker.start()

    try:
        assert wait_until(
            lambda: len(completed) == 2
        )

    finally:
        worker.shutdown()

    # --------------------------------------------------------
    # 6. Verify runtime execution
    # --------------------------------------------------------

    assert set(completed) == {
        ("task-1", "chapter-1"),
        ("task-1", "chapter-2"),
    }

    # --------------------------------------------------------
    # 7. Verify no runnable chapters remain
    # --------------------------------------------------------

    assert queue.is_empty()