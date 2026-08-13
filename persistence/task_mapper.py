from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from task_system import Task, TaskStatus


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

    value = str(value)

    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_chapter_ids(
    value: Any,
) -> list[str]:
    if value is None:
        return []

    if isinstance(value, list):
        return [
            str(item)
            for item in value
        ]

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
        "completed_chapters": (
            task.completed_chapters
        ),
        "failed_chapters": (
            task.failed_chapters
        ),
        "retry_count": (
            task.retry_count
        ),
        "error": task.error,
        "created_at": (
            task.created_at.isoformat()
            if task.created_at is not None
            else datetime.now(UTC).isoformat()
        ),
        "updated_at": (
            task.updated_at.isoformat()
            if task.updated_at is not None
            else datetime.now(UTC).isoformat()
        ),
        "started_at": (
            task.started_at.isoformat()
            if task.started_at is not None
            else None
        ),
        "finished_at": (
            task.finished_at.isoformat()
            if task.finished_at is not None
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
    Reconstruct a runtime Task from a persistence record.

    Persistence records are dictionaries.
    Runtime code receives an actual Task instance.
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
    )

    # Restore state without going through transition_to().
    task.status = status

    task.completed_chapters = int(
        record.get(
            "completed_chapters",
            0,
        )
    )

    task.failed_chapters = int(
        record.get(
            "failed_chapters",
            0,
        )
    )

    task.retry_count = int(
        record.get(
            "retry_count",
            0,
        )
    )

    task.error = record.get("error")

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

    chapter_ids = _parse_chapter_ids(
        record.get("chapter_ids")
    )

    # Task.chapter_ids is expected to be a mutable list
    # in the current Task implementation.
    task.chapter_ids = chapter_ids

    return task