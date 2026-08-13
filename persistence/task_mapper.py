from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskStatus,
)


def _parse_datetime(
    value: Any,
) -> datetime | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        return value

    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(
            value,
            tz=UTC,
        )

    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _parse_chapter_ids(
    value: Any,
) -> list[str]:
    if value is None:
        return []

    if isinstance(value, list):
        return [str(item) for item in value]

    if isinstance(value, str):
        try:
            parsed = json.loads(value)

            if isinstance(parsed, list):
                return [
                    str(item)
                    for item in parsed
                ]

        except json.JSONDecodeError:
            pass

    return []


# ============================================================
# Task
# ============================================================

def task_to_record(
    task: Task,
) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "book_id": task.book_id,
        "total_chapters": task.total_chapters,
        "status": (
            task.status.value
            if hasattr(task.status, "value")
            else str(task.status)
        ),
        "completed_chapters": task.completed_chapters,
        "failed_chapters": task.failed_chapters,
        "retry_count": task.retry_count,
        "error": task.error,
        "created_at": (
            task.created_at.isoformat()
            if task.created_at
            else datetime.now(UTC).isoformat()
        ),
        "updated_at": (
            task.updated_at.isoformat()
            if task.updated_at
            else datetime.now(UTC).isoformat()
        ),
        "started_at": (
            task.started_at.isoformat()
            if task.started_at
            else None
        ),
        "finished_at": (
            task.finished_at.isoformat()
            if task.finished_at
            else None
        ),
        "chapter_ids": json.dumps(
            list(task.chapter_ids)
        ),
    }


def record_to_task(
    record: dict[str, Any],
) -> Task:
    """
    Convert a row from `tasks` into a runtime Task.

    This mapper MUST only be used for records from
    the `tasks` table.
    """

    status_value = record.get(
        "status",
        TaskStatus.PENDING.value,
    )

    try:
        status = TaskStatus(status_value)
    except ValueError:
        status = TaskStatus.PENDING

    task = Task(
        task_id=str(record["task_id"]),
        book_id=str(record["book_id"]),
        total_chapters=int(
            record.get(
                "total_chapters",
                0,
            )
        ),
        status=status,
        completed_chapters=int(
            record.get(
                "completed_chapters",
                0,
            )
        ),
        failed_chapters=int(
            record.get(
                "failed_chapters",
                0,
            )
        ),
        retry_count=int(
            record.get(
                "retry_count",
                0,
            )
        ),
        error=record.get("error"),
    )

    created_at = _parse_datetime(
        record.get("created_at")
    )
    updated_at = _parse_datetime(
        record.get("updated_at")
    )
    started_at = _parse_datetime(
        record.get("started_at")
    )
    finished_at = _parse_datetime(
        record.get("finished_at")
    )

    if created_at is not None:
        task.created_at = created_at

    if updated_at is not None:
        task.updated_at = updated_at

    task.started_at = started_at
    task.finished_at = finished_at

    task.chapter_ids = _parse_chapter_ids(
        record.get("chapter_ids")
    )

    return task


# ============================================================
# ChapterTask
# ============================================================

def chapter_task_to_record(
    chapter_task: ChapterTask,
    *,
    chapter_index: int = 0,
    source_hash: str | None = None,
) -> dict[str, Any]:
    """
    Convert a runtime ChapterTask into a persistence record.

    This corresponds to one row in `chapters`.
    """

    return {
        "chapter_id": chapter_task.chapter_id,
        "task_id": chapter_task.task_id,
        "chapter_index": chapter_index,
        "status": (
            chapter_task.status.value
            if hasattr(chapter_task.status, "value")
            else str(chapter_task.status)
        ),
        "retry_count": chapter_task.retry_count,
        "source_hash": source_hash,
        "result_path": chapter_task.result_path,
        "error": chapter_task.error,
        "created_at": (
            chapter_task.started_at.isoformat()
            if chapter_task.started_at
            else datetime.now(UTC).isoformat()
        ),
        "updated_at": (
            chapter_task.updated_at.isoformat()
            if chapter_task.updated_at
            else datetime.now(UTC).isoformat()
        ),
        "started_at": (
            chapter_task.started_at.isoformat()
            if chapter_task.started_at
            else None
        ),
        "finished_at": (
            chapter_task.finished_at.isoformat()
            if chapter_task.finished_at
            else None
        ),
    }


def record_to_chapter_task(
    record: dict[str, Any],
) -> ChapterTask:
    """
    Convert a row from `chapters` into a runtime ChapterTask.

    IMPORTANT:
        This is the mapper used by TaskLoader.

    Do NOT use record_to_task() here.
    """

    status_value = record.get(
        "status",
        ChapterTaskStatus.PENDING.value,
    )

    try:
        status = ChapterTaskStatus(status_value)
    except ValueError:
        status = ChapterTaskStatus.PENDING

    chapter_task = ChapterTask(
        chapter_id=str(
            record["chapter_id"]
        ),
        task_id=str(
            record["task_id"]
        ),
        status=status,
        retry_count=int(
            record.get(
                "retry_count",
                0,
            )
        ),
        error=record.get("error"),
        result_path=record.get("result_path"),
    )

    started_at = _parse_datetime(
        record.get("started_at")
    )

    updated_at = _parse_datetime(
        record.get("updated_at")
    )

    finished_at = _parse_datetime(
        record.get("finished_at")
    )

    if started_at is not None:
        chapter_task.started_at = started_at

    if updated_at is not None:
        chapter_task.updated_at = updated_at

    if finished_at is not None:
        chapter_task.finished_at = finished_at

    return chapter_task


def chapter_record_to_task(
    record: dict[str, Any],
) -> ChapterTask:
    """
    Reconstruct a runtime ChapterTask from a persisted chapter record.

    Persistence:
        chapters table row

    Runtime:
        ChapterTask
    """

    status_value = record.get(
        "status",
        ChapterTaskStatus.PENDING.value,
    )

    try:
        status = ChapterTaskStatus(status_value)
    except ValueError:
        status = ChapterTaskStatus.PENDING

    task = ChapterTask(
        chapter_id=str(record["chapter_id"]),
        task_id=str(record["task_id"]),
        status=status,
        retry_count=int(
            record.get("retry_count", 0)
        ),
        error=record.get("error"),
        result_path=record.get("result_path"),
    )

    started_at = _parse_datetime(
        record.get("started_at")
    )

    finished_at = _parse_datetime(
        record.get("finished_at")
    )

    updated_at = _parse_datetime(
        record.get("updated_at")
    )

    if started_at is not None:
        task.started_at = started_at

    if finished_at is not None:
        task.finished_at = finished_at

    if updated_at is not None:
        task.updated_at = updated_at

    return task