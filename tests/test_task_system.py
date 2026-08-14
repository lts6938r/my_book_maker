from __future__ import annotations

import pytest

from task_system import (
    ChapterTask,
    ChapterTaskStateMachine,
    ChapterTaskStatus,
    Task,
    TaskStateMachine,
    TaskStatus,
)

# =========================================================
# Task state machine
# =========================================================


def test_task_pending_can_transition_to_running():
    assert TaskStateMachine.can_transition(
        TaskStatus.PENDING,
        TaskStatus.RUNNING,
    )


def test_task_running_can_transition_to_success():
    assert TaskStateMachine.can_transition(
        TaskStatus.RUNNING,
        TaskStatus.SUCCESS,
    )


def test_task_success_is_terminal():
    assert not TaskStateMachine.can_transition(
        TaskStatus.SUCCESS,
        TaskStatus.RUNNING,
    )

    assert not TaskStateMachine.can_transition(
        TaskStatus.SUCCESS,
        TaskStatus.RETRYING,
    )


def test_task_cancelled_is_terminal():
    assert not TaskStateMachine.can_transition(
        TaskStatus.CANCELLED,
        TaskStatus.RUNNING,
    )


def test_task_invalid_transition_raises():
    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    with pytest.raises(ValueError):
        task.transition_to(TaskStatus.SUCCESS)


# =========================================================
# Task
# =========================================================


def test_task_transition_to_running_sets_started_at():
    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    assert task.started_at is None

    task.transition_to(TaskStatus.RUNNING)

    assert task.status == TaskStatus.RUNNING
    assert task.started_at is not None
    assert task.finished_at is None


def test_task_transition_to_success_sets_finished_at():
    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    task.transition_to(TaskStatus.RUNNING)
    task.transition_to(TaskStatus.SUCCESS)

    assert task.status == TaskStatus.SUCCESS
    assert task.finished_at is not None


def test_task_transition_to_failed_sets_finished_at():
    task = Task(
        task_id="task-1",
        book_id="book-1",
    )

    task.transition_to(TaskStatus.RUNNING)
    task.transition_to(TaskStatus.FAILED)

    assert task.finished_at is not None


def test_task_to_dict_and_from_dict_roundtrip():
    task = Task(
        task_id="task-1",
        book_id="book-1",
        total_chapters=10,
        completed_chapters=3,
        failed_chapters=1,
        status=TaskStatus.RUNNING,
        error="test error",
    )

    restored = Task.from_dict(
        task.to_dict()
    )

    assert restored.task_id == task.task_id
    assert restored.book_id == task.book_id
    assert restored.total_chapters == 10
    assert restored.completed_chapters == 3
    assert restored.failed_chapters == 1
    assert restored.status == TaskStatus.RUNNING
    assert restored.error == "test error"


# =========================================================
# ChapterTask state machine
# =========================================================


def test_chapter_pending_can_transition_to_running():
    assert ChapterTaskStateMachine.can_transition(
        ChapterTaskStatus.PENDING,
        ChapterTaskStatus.RUNNING,
    )


def test_chapter_running_can_transition_to_retrying():
    assert ChapterTaskStateMachine.can_transition(
        ChapterTaskStatus.RUNNING,
        ChapterTaskStatus.RETRYING,
    )


def test_chapter_retrying_can_transition_to_running():
    assert ChapterTaskStateMachine.can_transition(
        ChapterTaskStatus.RETRYING,
        ChapterTaskStatus.RUNNING,
    )


def test_chapter_success_is_terminal():
    assert not ChapterTaskStateMachine.can_transition(
        ChapterTaskStatus.SUCCESS,
        ChapterTaskStatus.RUNNING,
    )


def test_chapter_invalid_transition_raises():
    chapter = ChapterTask(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    with pytest.raises(ValueError):
        chapter.transition_to(
            ChapterTaskStatus.SUCCESS
        )


# =========================================================
# ChapterTask lifecycle
# =========================================================


def test_chapter_mark_running():
    chapter = ChapterTask(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter.mark_running()

    assert chapter.status == ChapterTaskStatus.RUNNING
    assert chapter.started_at is not None


def test_chapter_mark_retrying_increments_retry_count():
    chapter = ChapterTask(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter.mark_running()
    chapter.mark_retrying("temporary failure")

    assert chapter.status == ChapterTaskStatus.RETRYING
    assert chapter.retry_count == 1
    assert chapter.error == "temporary failure"


def test_chapter_mark_success():
    chapter = ChapterTask(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter.mark_running()
    chapter.mark_success(
        "/tmp/result.txt"
    )

    assert chapter.status == ChapterTaskStatus.SUCCESS
    assert chapter.result_path == "/tmp/result.txt"
    assert chapter.finished_at is not None
    assert chapter.error is None


def test_chapter_mark_failed():
    chapter = ChapterTask(
        chapter_id="chapter-1",
        task_id="task-1",
    )

    chapter.mark_running()
    chapter.mark_failed("translation failed")

    assert chapter.status == ChapterTaskStatus.FAILED
    assert chapter.error == "translation failed"
    assert chapter.finished_at is not None


def test_chapter_execution_id():
    chapter = ChapterTask(
        task_id="task-123",
        chapter_id="chapter-7",
    )

    assert chapter.execution_id == (
        "task-123:chapter-7"
    )


def test_chapter_to_dict_and_from_dict_roundtrip():
    chapter = ChapterTask(
        task_id="task-1",
        chapter_id="chapter-1",
        retry_count=2,
        status=ChapterTaskStatus.RETRYING,
        error="temporary error",
        result_path="/tmp/result",
    )

    restored = ChapterTask.from_dict(
        chapter.to_dict()
    )

    assert restored.task_id == "task-1"
    assert restored.chapter_id == "chapter-1"
    assert restored.retry_count == 2
    assert restored.status == ChapterTaskStatus.RETRYING
    assert restored.error == "temporary error"
    assert restored.result_path == "/tmp/result"