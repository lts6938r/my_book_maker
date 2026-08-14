from __future__ import annotations

from datetime import UTC, datetime

from persistence.task_mapper import (
    chapter_record_to_task,
    chapter_task_to_record,
    record_to_chapter_task,
    record_to_task,
    task_to_record,
)
from task_system import (
    ChapterTaskStatus,
    TaskStatus,
)


def test_task_to_record():
    from task_system import Task

    task = Task(
        task_id="task-1",
        book_id="book-1",
        total_chapters=3,
        status=TaskStatus.PENDING,
        completed_chapters=1,
        failed_chapters=0,
    )

    record = task_to_record(task)

    assert record["task_id"] == "task-1"
    assert record["book_id"] == "book-1"
    assert record["total_chapters"] == 3
    assert record["status"] == "PENDING"
    assert record["completed_chapters"] == 1


def test_record_to_task():
    record = {
        "task_id": "task-1",
        "book_id": "book-1",
        "total_chapters": 2,
        "completed_chapters": 1,
        "failed_chapters": 0,
        "status": "RUNNING",
        "error": None,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T01:00:00+00:00",
        "started_at": "2026-01-01T00:30:00+00:00",
        "finished_at": None,
    }

    task = record_to_task(record)

    assert task.task_id == "task-1"
    assert task.book_id == "book-1"
    assert task.total_chapters == 2
    assert task.completed_chapters == 1
    assert task.failed_chapters == 0
    assert task.status == TaskStatus.RUNNING
    assert task.error is None

    assert task.created_at is not None
    assert task.updated_at is not None
    assert task.started_at is not None
    assert task.finished_at is None

    
def test_invalid_task_status_falls_back_to_pending():
    record = {
        "task_id": "task-1",
        "book_id": "book-1",
        "status": "INVALID",
    }

    task = record_to_task(record)

    assert task.status == TaskStatus.PENDING


def test_chapter_task_record_round_trip():
    from task_system import ChapterTask

    chapter = ChapterTask(
        task_id="task-1",
        chapter_id="chapter-1",
        status=ChapterTaskStatus.RETRYING,
        retry_count=3,
        error="temporary",
        result_path="/tmp/result.txt",
    )

    now = datetime.now(UTC)

    chapter.updated_at = now
    chapter.started_at = now

    record = chapter_task_to_record(
        chapter,
        chapter_index=5,
        source_hash="abc123",
    )

    assert record["chapter_id"] == "chapter-1"
    assert record["task_id"] == "task-1"
    assert record["chapter_index"] == 5
    assert record["retry_count"] == 3
    assert record["source_hash"] == "abc123"
    assert record["result_path"] == "/tmp/result.txt"


def test_record_to_chapter_task():
    record = {
        "chapter_id": "chapter-1",
        "task_id": "task-1",
        "chapter_index": 2,
        "status": "SUCCESS",
        "retry_count": 1,
        "error": None,
        "result_path": "/tmp/result.txt",
        "started_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T01:00:00+00:00",
        "finished_at": "2026-01-01T01:30:00+00:00",
    }

    chapter = record_to_chapter_task(record)

    assert chapter.chapter_id == "chapter-1"
    assert chapter.task_id == "task-1"
    assert chapter.status == ChapterTaskStatus.SUCCESS
    assert chapter.retry_count == 1
    assert chapter.result_path == "/tmp/result.txt"


def test_chapter_mapper_alias_has_same_semantics():
    record = {
        "chapter_id": "chapter-1",
        "task_id": "task-1",
        "status": "PENDING",
        "retry_count": 0,
        "error": None,
        "result_path": None,
    }

    first = record_to_chapter_task(record)
    second = chapter_record_to_task(record)

    assert first.chapter_id == second.chapter_id
    assert first.task_id == second.task_id
    assert first.status == second.status
    assert first.retry_count == second.retry_count
