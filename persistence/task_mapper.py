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

# ============================================================
# Generic helpers
# ============================================================


def _parse_datetime(
    value: Any,
) -> datetime | None:
    """
    Parse persisted timestamp into timezone-aware datetime.

    Supported formats:

        datetime
        Unix timestamp
        ISO-8601 string
    """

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
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

    # --------------------------------------------------------
    # Normalize naive datetime to UTC.
    # --------------------------------------------------------

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)

    return parsed


def _datetime_to_string(
    value: Any,
) -> str | None:
    """
    Convert datetime-like value into ISO-8601 string.
    """

    if value is None:
        return None

    if isinstance(value, datetime):
        return value.isoformat()

    parsed = _parse_datetime(value)

    if parsed is None:
        return None

    return parsed.isoformat()


def _parse_chapter_ids(
    value: Any,
) -> list[str]:
    """
    Parse persisted chapter_ids.

    Supported:

        list
        JSON encoded list
        None
    """

    if value is None:
        return []

    if isinstance(value, list):
        return [str(item) for item in value]

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []

        if isinstance(parsed, list):
            return [str(item) for item in parsed]

    return []


# ============================================================
# Task -> record
# ============================================================


def task_to_record(
    task: Task,
) -> dict[str, Any]:
    """
    Convert a runtime Task into a persistence record.

    The persistence layer tolerates Task implementations that
    do not expose retry_count explicitly.
    """

    now = datetime.now(UTC)

    created_at = getattr(
        task,
        "created_at",
        None,
    )

    updated_at = getattr(
        task,
        "updated_at",
        None,
    )

    started_at = getattr(
        task,
        "started_at",
        None,
    )

    finished_at = getattr(
        task,
        "finished_at",
        None,
    )

    retry_count = getattr(
        task,
        "retry_count",
        0,
    )

    chapter_ids = getattr(
        task,
        "chapter_ids",
        [],
    )

    return {
        "task_id": task.task_id,
        "book_id": task.book_id,
        "total_chapters": int(
            getattr(
                task,
                "total_chapters",
                0,
            )
        ),
        "status": (
            task.status.value if hasattr(task.status, "value") else str(task.status)
        ),
        "completed_chapters": int(
            getattr(
                task,
                "completed_chapters",
                0,
            )
        ),
        "failed_chapters": int(
            getattr(
                task,
                "failed_chapters",
                0,
            )
        ),
        "retry_count": int(retry_count or 0),
        "error": getattr(
            task,
            "error",
            None,
        ),
        "created_at": (
            created_at.isoformat()
            if isinstance(created_at, datetime)
            else str(created_at)
            if created_at is not None
            else now.isoformat()
        ),
        "updated_at": (
            updated_at.isoformat()
            if isinstance(updated_at, datetime)
            else str(updated_at)
            if updated_at is not None
            else now.isoformat()
        ),
        "started_at": (
            started_at.isoformat()
            if isinstance(started_at, datetime)
            else str(started_at)
            if started_at is not None
            else None
        ),
        "finished_at": (
            finished_at.isoformat()
            if isinstance(finished_at, datetime)
            else str(finished_at)
            if finished_at is not None
            else None
        ),
        "chapter_ids": json.dumps([str(chapter_id) for chapter_id in chapter_ids]),
    }


# ============================================================
# record -> Task
# ============================================================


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

    created_at = _parse_datetime(record.get("created_at"))

    updated_at = _parse_datetime(record.get("updated_at"))

    started_at = _parse_datetime(record.get("started_at"))

    finished_at = _parse_datetime(record.get("finished_at"))

    if created_at is not None:
        task.created_at = created_at

    if updated_at is not None:
        task.updated_at = updated_at

    task.started_at = started_at
    task.finished_at = finished_at

    task.chapter_ids = _parse_chapter_ids(record.get("chapter_ids"))

    return task


# ============================================================
# ChapterTask -> record
# ============================================================


def chapter_task_to_record(
    chapter_task: ChapterTask,
    *,
    chapter_index: int = 0,
    source_hash: str | None = None,
) -> dict[str, Any]:
    """
    Convert runtime ChapterTask into a persistence record.

    Corresponds to one row in the `chapters` table.
    """

    now = datetime.now(UTC)

    # IMPORTANT:
    # created_at must NOT use started_at.
    #
    # A ChapterTask may be created before it ever starts.
    created_at = (
        getattr(
            chapter_task,
            "created_at",
            None,
        )
        or now
    )

    updated_at = (
        getattr(
            chapter_task,
            "updated_at",
            None,
        )
        or now
    )

    return {
        "chapter_id": chapter_task.chapter_id,
        "task_id": chapter_task.task_id,
        "chapter_index": int(chapter_index),
        "status": (
            chapter_task.status.value
            if hasattr(
                chapter_task.status,
                "value",
            )
            else str(chapter_task.status)
        ),
        "retry_count": int(chapter_task.retry_count),
        "source_hash": source_hash,
        "result_path": getattr(
            chapter_task,
            "result_path",
            None,
        ),
        "error": chapter_task.error,
        "created_at": (created_at.isoformat()),
        "updated_at": (updated_at.isoformat()),
        "started_at": _datetime_to_string(
            getattr(
                chapter_task,
                "started_at",
                None,
            )
        ),
        "finished_at": _datetime_to_string(
            getattr(
                chapter_task,
                "finished_at",
                None,
            )
        ),
    }


# ============================================================
# record -> ChapterTask
# ============================================================


def record_to_chapter_task(
    record: dict[str, Any],
) -> ChapterTask:
    """
    Convert a row from `chapters` into a runtime ChapterTask.

    This is the canonical ChapterTask mapper.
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
        chapter_id=str(record["chapter_id"]),
        task_id=str(record["task_id"]),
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

    created_at = _parse_datetime(record.get("created_at"))

    updated_at = _parse_datetime(record.get("updated_at"))

    started_at = _parse_datetime(record.get("started_at"))

    finished_at = _parse_datetime(record.get("finished_at"))

    if created_at is not None and hasattr(
        chapter_task,
        "created_at",
    ):
        chapter_task.created_at = created_at

    if updated_at is not None:
        chapter_task.updated_at = updated_at

    if started_at is not None:
        chapter_task.started_at = started_at

    if finished_at is not None:
        chapter_task.finished_at = finished_at

    return chapter_task


# ============================================================
# Backward-compatible alias
# ============================================================


def chapter_record_to_task(
    record: dict[str, Any],
) -> ChapterTask:
    """
    Backward-compatible alias for TaskLoader.

    Prefer record_to_chapter_task() in new code.
    """

    return record_to_chapter_task(record)
