from __future__ import annotations

import time

import pytest

from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskEngine,
    TaskExecutionResult,
    TaskQueue,
)


def make_chapter():
    return ChapterTask(
        task_id="task-1",
        chapter_id="chapter-1",
    )


def wait_until(
    predicate,
    timeout=1.0,
):
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(0.01)

    return False


def test_engine_starts_worker_pool():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
        worker_count=1,
    )

    assert engine.start()
    assert engine.worker_pool is not None
    assert engine.worker_pool.is_running()

    engine.shutdown()


def test_engine_start_is_idempotent():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    assert engine.start()
    first_pool = engine.worker_pool

    assert engine.start()

    assert engine.worker_pool is first_pool

    engine.shutdown()


def test_engine_submit_accepts_chapter_task():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    chapter = make_chapter()

    engine.start()

    engine.submit(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.SUCCESS
    )

    engine.shutdown()


def test_engine_rejects_parent_task():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    engine.start()

    with pytest.raises(TypeError):
        engine.submit(
            Task(
                task_id="task-1",
                book_id="book-1",
            )
        )

    engine.shutdown()


def test_engine_shutdown():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    engine.start()

    assert engine.shutdown()

    assert engine.is_stopped
    assert not engine.worker_pool.is_running()


def test_engine_shutdown_before_start():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    assert engine.shutdown()


def test_engine_request_shutdown():
    queue = TaskQueue()

    engine = TaskEngine(
        queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
    )

    engine.start()

    assert engine.request_shutdown()

    engine.shutdown()