from __future__ import annotations

import time

import pytest

from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    TaskExecutionResult,
    TaskQueue,
    WorkerPool,
)


class FakeRetryPolicy:
    def __init__(
        self,
        should_retry=True,
        delay=0,
    ):
        self._should_retry = should_retry
        self._delay = delay

    def should_retry(
        self,
        error,
        *,
        attempt,
    ):
        return self._should_retry

    def next_delay(
        self,
        *,
        retry_count,
    ):
        return self._delay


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


def test_worker_executes_successful_chapter():
    queue = TaskQueue()

    chapter = make_chapter()

    executed = []

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        executed.append(chapter_task)
        return TaskExecutionResult.success_result(
            "/tmp/result"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.SUCCESS
    )

    pool.shutdown()

    assert executed == [chapter]
    assert chapter.result_path == "/tmp/result"


def test_worker_marks_failure():
    queue = TaskQueue()

    chapter = make_chapter()

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        return TaskExecutionResult.failure_result(
            "permanent failure"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.FAILED
    )

    pool.shutdown()

    assert chapter.error == (
        "permanent failure"
    )


def test_worker_retries_retry_result():
    queue = TaskQueue()

    chapter = make_chapter()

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
            return TaskExecutionResult.retry_result(
                "temporary failure"
            )

        return TaskExecutionResult.success_result()

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
        retry_policy=FakeRetryPolicy(
            should_retry=True
        ),
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.SUCCESS
    )

    pool.shutdown()

    assert len(calls) == 2
    assert chapter.retry_count == 1


def test_worker_stops_retry_when_policy_denies():
    queue = TaskQueue()

    chapter = make_chapter()

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        return TaskExecutionResult.retry_result(
            "permanent failure"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
        retry_policy=FakeRetryPolicy(
            should_retry=False
        ),
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.FAILED
    )

    pool.shutdown()

    assert chapter.retry_count == 0
    assert chapter.error == (
        "permanent failure"
    )


def test_unexpected_handler_exception_marks_failed():
    queue = TaskQueue()

    chapter = make_chapter()

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        raise RuntimeError(
            "unexpected error"
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.FAILED
    )

    pool.shutdown()

    assert chapter.error == (
        "unexpected error"
    )


def test_handler_must_return_execution_result():
    queue = TaskQueue()

    chapter = make_chapter()

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        return None

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.FAILED
    )

    pool.shutdown()


def test_worker_started_callback():
    queue = TaskQueue()

    chapter = make_chapter()

    events = []

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        return TaskExecutionResult.success_result()

    def on_started(
        chapter_task,
        worker_id,
    ):
        events.append(
            (
                chapter_task.chapter_id,
                worker_id,
            )
        )

    pool = WorkerPool(
        queue=queue,
        handler=handler,
        worker_count=1,
        on_task_started=on_started,
    )

    pool.start()

    chapter.mark_running()
    queue.enqueue(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.SUCCESS
    )

    pool.shutdown()

    assert len(events) == 1
    assert events[0][0] == "chapter-1"


def test_worker_count_must_be_positive():
    queue = TaskQueue()

    with pytest.raises(ValueError):
        WorkerPool(
            queue=queue,
            handler=lambda *_: (
                TaskExecutionResult.success_result()
            ),
            worker_count=0,
        )


def test_worker_shutdown_is_idempotent():
    queue = TaskQueue()

    pool = WorkerPool(
        queue=queue,
        handler=lambda *_: (
            TaskExecutionResult.success_result()
        ),
        worker_count=1,
    )

    pool.shutdown()
    pool.shutdown()

    assert not pool.is_running()