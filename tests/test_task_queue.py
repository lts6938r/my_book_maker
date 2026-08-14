from __future__ import annotations

import pytest

from task_system import (
    ChapterTask,
    Task,
    TaskQueue,
)


def make_chapter(
    chapter_id="chapter-1",
    task_id="task-1",
):
    return ChapterTask(
        chapter_id=chapter_id,
        task_id=task_id,
    )


def test_queue_accepts_chapter_task():
    queue = TaskQueue()

    chapter = make_chapter()

    queue.enqueue(chapter)

    assert queue.size() == 1


def test_queue_rejects_parent_task():
    queue = TaskQueue()

    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    with pytest.raises(TypeError):
        queue.enqueue(task)


def test_dequeue_returns_same_chapter_task():
    queue = TaskQueue()

    chapter = make_chapter()

    queue.enqueue(chapter)

    result = queue.dequeue()

    assert result is chapter


def test_dequeue_empty_returns_none():
    queue = TaskQueue()

    assert queue.dequeue(
        timeout=0.01
    ) is None


def test_task_done_balances_dequeue():
    queue = TaskQueue()

    chapter = make_chapter()

    queue.enqueue(chapter)

    result = queue.dequeue()

    assert result is chapter

    queue.task_done()

    assert queue.join(timeout=0.1)


def test_requeue_puts_chapter_back_into_queue():
    queue = TaskQueue()

    chapter = make_chapter()

    queue.requeue(chapter)

    result = queue.dequeue()

    assert result is chapter

    queue.task_done()


def test_requeue_rejects_parent_task():
    queue = TaskQueue()

    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    with pytest.raises(TypeError):
        queue.requeue(task)


def test_queue_shutdown_rejects_new_tasks():
    queue = TaskQueue()

    queue.shutdown()

    with pytest.raises(RuntimeError):
        queue.enqueue(
            make_chapter()
        )


def test_queue_shutdown_is_idempotent():
    queue = TaskQueue()

    queue.shutdown()
    queue.shutdown()

    assert queue.is_shutdown()


def test_queue_size():
    queue = TaskQueue()

    queue.enqueue(
        make_chapter("chapter-1")
    )

    queue.enqueue(
        make_chapter("chapter-2")
    )

    assert queue.size() == 2


def test_queue_wake_workers():
    queue = TaskQueue()

    queue.wake_workers(1)

    assert queue.dequeue() is None