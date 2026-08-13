from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from task_system import ChapterTask, ChapterTaskStatus, Task, TaskStatus

from .database import SQLiteDatabase
from .task_mapper import task_to_record


def utc_now() -> datetime:
    """
    Return a timezone-aware UTC datetime.
    """
    return datetime.now(UTC)


class TaskRepository:
    """
    Persistence boundary for top-level Task objects.

    This class owns SQLite persistence.

    It does NOT own:
    - task execution
    - WorkerPool lifecycle
    - TaskQueue
    - retry policy
    - task orchestration
    """

    def __init__(
        self,
        database: SQLiteDatabase,
    ):
        self.database = database

    # =========================================================
    # Timestamp
    # =========================================================

    # =========================================================
    # Timestamp
    # =========================================================

    @staticmethod
    def _format_timestamp(
        timestamp: Any,
    ) -> str | None:
        if timestamp is None:
            return None

        if isinstance(timestamp, datetime):
            return timestamp.isoformat()

        if isinstance(timestamp, (int, float)):
            return datetime.fromtimestamp(
                timestamp,
                tz=UTC,
            ).isoformat()

        return str(timestamp)

    @classmethod
    def _now_string(
        cls,
        timestamp: Any = None,
    ) -> str:
        return cls._format_timestamp(timestamp) or datetime.now(UTC).isoformat()

    # =========================================================
    # ChapterTask persistence
    # =========================================================

    def save_chapter_task(
        self,
        task: ChapterTask,
    ) -> bool:
        """
        Insert a ChapterTask if it does not already exist.

        Existing task state is intentionally preserved.

        This is important for restart/resume:
        SUCCESS tasks must not be overwritten with PENDING.
        """

        now = self._now_string(task.updated_at)

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tasks (
                    task_id,
                    book_id,
                    total_chapters,
                    completed_chapters,
                    failed_chapters,
                    status,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at,
                    chapter_ids
                )
                VALUES (
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?
                )
                """,
                (
                    task.task_id,
                    task.chapter_id,
                    1,
                    0,
                    0,
                    task.status.value,
                    task.retry_count,
                    task.error,
                    now,
                    now,
                    self._format_timestamp(task.started_at),
                    self._format_timestamp(task.finished_at),
                    task.chapter_id,
                ),
            )

            return cursor.rowcount == 1

    def get_chapter_task(
        self,
        task_id: str,
    ) -> ChapterTask | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT
                    task_id,
                    book_id,
                    status,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                FROM tasks
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()

        if row is None:
            return None

        return self._row_to_chapter_task(row)

    @staticmethod
    def _row_to_chapter_task(
        row: Any,
    ) -> ChapterTask:
        created_chapter_id = row["book_id"]

        updated_at = datetime.fromisoformat(row["updated_at"])

        task = ChapterTask(
            task_id=row["task_id"],
            chapter_id=created_chapter_id,
            status=ChapterTaskStatus(row["status"]),
            retry_count=int(row["retry_count"]),
            error=row["error"],
            updated_at=updated_at,
        )

        if row["started_at"]:
            task.started_at = datetime.fromisoformat(row["started_at"])

        if row["finished_at"]:
            task.finished_at = datetime.fromisoformat(row["finished_at"])

        return task

    def update_chapter_task(
        self,
        task: ChapterTask,
    ) -> bool:
        """
        Persist the current runtime state of a ChapterTask.
        """

        now = self._now_string(task.updated_at)

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = ?,
                    retry_count = ?,
                    error = ?,
                    updated_at = ?,
                    started_at = ?,
                    finished_at = ?
                WHERE task_id = ?
                """,
                (
                    task.status.value,
                    task.retry_count,
                    task.error,
                    now,
                    self._format_timestamp(task.started_at),
                    self._format_timestamp(task.finished_at),
                    task.task_id,
                ),
            )

            return cursor.rowcount == 1

    def save_or_update_chapter_task(
        self,
        task: ChapterTask,
    ) -> bool:
        """
        Insert if missing; otherwise update.
        """

        existing = self.get_chapter_task(task.task_id)

        if existing is None:
            return self.save_chapter_task(task)

        return self.update_chapter_task(task)

    # =========================================================
    # Batch
    # =========================================================

    def save_or_update_chapter_tasks(
        self,
        tasks: list[ChapterTask],
    ) -> int:
        count = 0

        for task in tasks:
            if self.save_or_update_chapter_task(task):
                count += 1

        return count

    # =========================================================
    # Query
    # =========================================================

    def get_chapter_tasks(
        self,
        task_ids: list[str],
    ) -> list[ChapterTask]:
        if not task_ids:
            return []

        placeholders = ",".join("?" for _ in task_ids)

        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    task_id,
                    book_id,
                    status,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                FROM tasks
                WHERE task_id IN ({placeholders})
                ORDER BY created_at ASC
                """,
                task_ids,
            ).fetchall()

        return [self._row_to_chapter_task(row) for row in rows]

    def get_runnable_chapter_tasks(
        self,
        task_ids: list[str],
    ) -> list[ChapterTask]:
        if not task_ids:
            return []

        placeholders = ",".join("?" for _ in task_ids)

        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    task_id,
                    book_id,
                    status,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                FROM tasks
                WHERE
                    task_id IN ({placeholders})
                    AND status IN (
                        'PENDING',
                        'RETRYING'
                    )
                ORDER BY created_at ASC
                """,
                task_ids,
            ).fetchall()

        return [self._row_to_chapter_task(row) for row in rows]

    # =========================================================
    # Recovery
    # =========================================================

    def recover_interrupted_chapter_tasks(
        self,
        task_ids: list[str] | None = None,
    ) -> int:
        """
        RUNNING -> RETRYING.

        If task_ids is supplied, only those tasks are recovered.
        """

        now = datetime.now(UTC).isoformat()

        with self.database.connection() as connection:
            if task_ids:
                placeholders = ",".join("?" for _ in task_ids)

                cursor = connection.execute(
                    f"""
                    UPDATE tasks
                    SET
                        status = 'RETRYING',
                        updated_at = ?
                    WHERE
                        task_id IN ({placeholders})
                        AND status = 'RUNNING'
                    """,
                    [now, *task_ids],
                )

            else:
                cursor = connection.execute(
                    """
                    UPDATE tasks
                    SET
                        status = 'RETRYING',
                        updated_at = ?
                    WHERE status = 'RUNNING'
                    """,
                    (now,),
                )

        return cursor.rowcount

    @classmethod
    def _now_string(
        cls,
        timestamp: Any = None,
    ) -> str:
        return cls._format_timestamp(timestamp) or utc_now().isoformat()

    # =========================================================
    # Create
    # =========================================================

    def create(
        self,
        task_id: str,
        book_id: str = "default-book",
        total_chapters: int = 0,
        status: str = "PENDING",
        **kwargs: Any,
    ) -> bool:
        """
        Legacy-compatible low-level create API.

        Prefer save_task() for new code.
        """
        now = self._now_string(kwargs.get("created_at"))

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tasks (
                    task_id,
                    book_id,
                    total_chapters,
                    status,
                    completed_chapters,
                    failed_chapters,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    book_id,
                    total_chapters,
                    status,
                    kwargs.get(
                        "completed_chapters",
                        0,
                    ),
                    kwargs.get(
                        "failed_chapters",
                        0,
                    ),
                    kwargs.get(
                        "retry_count",
                        0,
                    ),
                    kwargs.get("error"),
                    now,
                    now,
                    self._format_timestamp(kwargs.get("started_at")),
                    self._format_timestamp(kwargs.get("finished_at")),
                ),
            )

            return cursor.rowcount == 1

    def create_task(
        self,
        task: Task,
    ) -> bool:
        """
        Persist a Task object.

        INSERT OR IGNORE guarantees that an existing task_id
        is not duplicated.
        """
        record = task_to_record(task)

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tasks (
                    task_id,
                    book_id,
                    total_chapters,
                    status,
                    completed_chapters,
                    failed_chapters,
                    retry_count,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["task_id"],
                    record["book_id"],
                    record["total_chapters"],
                    record["status"],
                    record["completed_chapters"],
                    record["failed_chapters"],
                    record["retry_count"],
                    record["error"],
                    record["created_at"],
                    record["updated_at"],
                    record["started_at"],
                    record["finished_at"],
                ),
            )

            return cursor.rowcount == 1

    def save_task(
        self,
        task: Task,
    ) -> bool:
        """
        Canonical Task persistence API.
        """
        return self.create_task(task)

    # =========================================================
    # Read
    # =========================================================

    def get(
        self,
        task_id: str,
    ) -> dict[str, Any] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()

        if row is None:
            return None

        return dict(row)

    def get_task(
        self,
        task_id: str,
    ) -> dict[str, Any] | None:
        return self.get(task_id)

    def get_by_status(
        self,
        status: str,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE status = ?
                ORDER BY created_at ASC
                """,
                (status,),
            ).fetchall()

        return [dict(row) for row in rows]

    # =========================================================
    # State transition
    # =========================================================

    def transition(
        self,
        task_id: str,
        from_status: str,
        to_status: str,
        **kwargs: Any,
    ) -> bool:
        """
        Atomically transition a task.

        The transition succeeds only if the task is currently
        in from_status.
        """
        now = self._now_string(kwargs.get("updated_at"))

        started_at = None

        if to_status == "RUNNING":
            started_at = now

        finished_at = None

        if to_status in {
            "SUCCESS",
            "FAILED",
            "CANCELLED",
        }:
            finished_at = now

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = ?,
                    updated_at = ?,
                    started_at = COALESCE(
                        ?,
                        started_at
                    ),
                    finished_at = COALESCE(
                        ?,
                        finished_at
                    )
                WHERE
                    task_id = ?
                    AND status = ?
                """,
                (
                    to_status,
                    now,
                    started_at,
                    finished_at,
                    task_id,
                    from_status,
                ),
            )

            return cursor.rowcount == 1

    def update_status(
        self,
        task_id: str,
        status: str | TaskStatus,
        error: str | None = None,
        **kwargs: Any,
    ) -> bool:
        """
        Low-level status update.

        New orchestration code should prefer transition()
        whenever the previous state is known.
        """
        status_value = status.value if hasattr(status, "value") else str(status)

        now = self._now_string(kwargs.get("updated_at"))

        started_at = self._format_timestamp(kwargs.get("started_at"))

        if started_at is None and status_value == "RUNNING":
            started_at = now

        finished_at = self._format_timestamp(
            kwargs.get(
                "completed_at",
                kwargs.get("finished_at"),
            )
        )

        if finished_at is None and status_value in {
            "SUCCESS",
            "FAILED",
            "CANCELLED",
        }:
            finished_at = now

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = ?,
                    error = COALESCE(
                        ?,
                        error
                    ),
                    updated_at = ?,
                    started_at = COALESCE(
                        ?,
                        started_at
                    ),
                    finished_at = COALESCE(
                        ?,
                        finished_at
                    )
                WHERE task_id = ?
                """,
                (
                    status_value,
                    error,
                    now,
                    started_at,
                    finished_at,
                    task_id,
                ),
            )

            return cursor.rowcount == 1

    # =========================================================
    # Progress
    # =========================================================

    def update_progress(
        self,
        task_id: str,
        *,
        completed_chapters: int | None = None,
        failed_chapters: int | None = None,
        error: str | None = None,
    ) -> bool:
        """
        Update task progress without changing its status.
        """
        values: list[Any] = []
        assignments: list[str] = []

        if completed_chapters is not None:
            assignments.append("completed_chapters = ?")
            values.append(completed_chapters)

        if failed_chapters is not None:
            assignments.append("failed_chapters = ?")
            values.append(failed_chapters)

        if error is not None:
            assignments.append("error = ?")
            values.append(error)

        assignments.append("updated_at = ?")
        values.append(utc_now().isoformat())

        values.append(task_id)

        sql = f"""
            UPDATE tasks
            SET
                {", ".join(assignments)}
            WHERE task_id = ?
        """

        with self.database.connection() as connection:
            cursor = connection.execute(
                sql,
                values,
            )

            return cursor.rowcount == 1

    def increment_retry(
        self,
        task_id: str,
        error: str | None = None,
    ) -> int:
        """
        Atomically increment task retry_count.
        """
        with self.database.connection() as connection:
            connection.execute(
                """
                UPDATE tasks
                SET
                    retry_count = retry_count + 1,
                    error = COALESCE(?, error),
                    updated_at = ?
                WHERE task_id = ?
                """,
                (
                    error,
                    utc_now().isoformat(),
                    task_id,
                ),
            )

            row = connection.execute(
                """
                SELECT retry_count
                FROM tasks
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()

        if row is None:
            raise KeyError(f"Task does not exist: {task_id}")

        return int(row["retry_count"])

    # =========================================================
    # Recovery
    # =========================================================

    def get_recoverable_tasks(
        self,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE status IN (
                    'PENDING',
                    'RETRYING',
                    'RUNNING'
                )
                ORDER BY created_at ASC
                """
            ).fetchall()

        return [dict(row) for row in rows]

    def get_runnable_tasks(
        self,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE status IN (
                    'PENDING',
                    'RETRYING'
                )
                ORDER BY created_at ASC
                """
            ).fetchall()

        return [dict(row) for row in rows]

    def recover_interrupted_tasks(
        self,
        now: Any = None,
        **kwargs: Any,
    ) -> int:
        """
        Recover all RUNNING tasks after process restart.

        RUNNING -> RETRYING
        """
        timestamp = self._now_string(now)

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = 'RETRYING',
                    updated_at = ?
                WHERE status = 'RUNNING'
                """,
                (timestamp,),
            )

            return cursor.rowcount


class ChapterRepository:
    """
    Persistence operations for translation chapters.
    """

    def __init__(
        self,
        database: SQLiteDatabase,
    ):
        self.database = database

    def create(
        self,
        *,
        chapter_id: str,
        task_id: str,
        chapter_index: int,
        status: str = "PENDING",
        source_hash: str | None = None,
        result_path: str | None = None,
    ) -> None:
        now = utc_now().isoformat()

        with self.database.connection() as connection:
            connection.execute(
                """
                INSERT INTO chapters (
                    chapter_id,
                    task_id,
                    chapter_index,
                    status,
                    source_hash,
                    result_path,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chapter_id,
                    task_id,
                    chapter_index,
                    status,
                    source_hash,
                    result_path,
                    now,
                    now,
                ),
            )

    def get(
        self,
        chapter_id: str,
    ) -> dict[str, Any] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM chapters
                WHERE chapter_id = ?
                """,
                (chapter_id,),
            ).fetchone()

        if row is None:
            return None

        return dict(row)

    def get_by_task(
        self,
        task_id: str,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM chapters
                WHERE task_id = ?
                ORDER BY chapter_index ASC
                """,
                (task_id,),
            ).fetchall()

        return [dict(row) for row in rows]

    def get_by_status(
        self,
        status: str,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM chapters
                WHERE status = ?
                ORDER BY created_at ASC
                """,
                (status,),
            ).fetchall()

        return [dict(row) for row in rows]

    def get_completed(
        self,
        task_id: str,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM chapters
                WHERE
                    task_id = ?
                    AND status = 'SUCCESS'
                ORDER BY chapter_index ASC
                """,
                (task_id,),
            ).fetchall()

        return [dict(row) for row in rows]

    def transition(
        self,
        *,
        chapter_id: str,
        from_status: str,
        to_status: str,
    ) -> bool:
        now = utc_now().isoformat()

        started_at = now if to_status == "RUNNING" else None

        finished_at = (
            now
            if to_status
            in {
                "SUCCESS",
                "FAILED",
                "CANCELLED",
            }
            else None
        )

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE chapters
                SET
                    status = ?,
                    updated_at = ?,
                    started_at = COALESCE(
                        ?,
                        started_at
                    ),
                    finished_at = COALESCE(
                        ?,
                        finished_at
                    )
                WHERE
                    chapter_id = ?
                    AND status = ?
                """,
                (
                    to_status,
                    now,
                    started_at,
                    finished_at,
                    chapter_id,
                    from_status,
                ),
            )

            return cursor.rowcount == 1

    def increment_retry(
        self,
        *,
        chapter_id: str,
        error: str | None = None,
    ) -> int:
        now = utc_now().isoformat()

        with self.database.connection() as connection:
            connection.execute(
                """
                UPDATE chapters
                SET
                    retry_count = retry_count + 1,
                    error = ?,
                    updated_at = ?
                WHERE chapter_id = ?
                """,
                (
                    error,
                    now,
                    chapter_id,
                ),
            )

            row = connection.execute(
                """
                SELECT retry_count
                FROM chapters
                WHERE chapter_id = ?
                """,
                (chapter_id,),
            ).fetchone()

        if row is None:
            raise KeyError(f"Chapter does not exist: {chapter_id}")

        return int(row["retry_count"])

    def save_result(
        self,
        *,
        chapter_id: str,
        result_path: str,
        source_hash: str | None = None,
    ) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                UPDATE chapters
                SET
                    result_path = ?,
                    source_hash = COALESCE(
                        ?,
                        source_hash
                    ),
                    updated_at = ?
                WHERE chapter_id = ?
                """,
                (
                    result_path,
                    source_hash,
                    utc_now().isoformat(),
                    chapter_id,
                ),
            )

    def set_error(
        self,
        *,
        chapter_id: str,
        error: str | None,
    ) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                UPDATE chapters
                SET
                    error = ?,
                    updated_at = ?
                WHERE chapter_id = ?
                """,
                (
                    error,
                    utc_now().isoformat(),
                    chapter_id,
                ),
            )

    def get_recoverable(
        self,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            if task_id is None:
                rows = connection.execute(
                    """
                    SELECT *
                    FROM chapters
                    WHERE status IN (
                        'PENDING',
                        'RETRYING',
                        'RUNNING'
                    )
                    ORDER BY created_at ASC
                    """
                ).fetchall()

            else:
                rows = connection.execute(
                    """
                    SELECT *
                    FROM chapters
                    WHERE
                        task_id = ?
                        AND status IN (
                            'PENDING',
                            'RETRYING',
                            'RUNNING'
                        )
                    ORDER BY chapter_index ASC
                    """,
                    (task_id,),
                ).fetchall()

        return [dict(row) for row in rows]


class AttemptRepository:
    """
    Execution history for tasks and chapters.
    """

    def __init__(
        self,
        database: SQLiteDatabase,
    ):
        self.database = database

    def start(
        self,
        *,
        task_id: str,
        chapter_id: str | None,
        attempt: int,
        worker_id: str,
    ) -> int:
        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO task_attempts (
                    task_id,
                    chapter_id,
                    attempt,
                    worker_id,
                    status,
                    started_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    chapter_id,
                    attempt,
                    worker_id,
                    "RUNNING",
                    utc_now().isoformat(),
                ),
            )

            return int(cursor.lastrowid)

    def finish(
        self,
        *,
        attempt_id: int,
        status: str,
        error: str | None = None,
    ) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                UPDATE task_attempts
                SET
                    status = ?,
                    error = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    error,
                    utc_now().isoformat(),
                    attempt_id,
                ),
            )

    def get_for_chapter(
        self,
        chapter_id: str,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM task_attempts
                WHERE chapter_id = ?
                ORDER BY attempt ASC
                """,
                (chapter_id,),
            ).fetchall()

        return [dict(row) for row in rows]
