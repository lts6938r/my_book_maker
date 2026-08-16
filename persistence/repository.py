from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskStatus,
)

from .database import SQLiteDatabase
from .task_mapper import task_to_record


def utc_now() -> datetime:
    return datetime.now(UTC)


def _status_value(status: str | TaskStatus | ChapterTaskStatus) -> str:
    return status.value if hasattr(status, "value") else str(status)


class TaskRepository:
    """
    SQLite persistence for the parent Task.

    Task is an aggregate/root record only.

    Runtime execution is performed by ChapterTask and persisted in
    ChapterRepository. Parent Task progress/status is derived from
    chapter records via refresh_task_progress().
    """

    def __init__(self, database: SQLiteDatabase):
        self.database = database

    # =========================================================
    # Task creation / persistence
    # =========================================================

    def create_task(self, task: Task) -> bool:
        record = task_to_record(task)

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
                    finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["task_id"],
                    record["book_id"],
                    record["total_chapters"],
                    record["completed_chapters"],
                    record["failed_chapters"],
                    record["status"],
                    record["retry_count"],
                    record["error"],
                    record["created_at"],
                    record["updated_at"],
                    record["started_at"],
                    record["finished_at"],
                ),
            )

        return cursor.rowcount == 1

    def save_task(self, task: Task) -> bool:
        """
        Canonical parent-task persistence API.

        Existing tasks are deliberately not overwritten. This prevents
        resuming a task from resetting its aggregate state.
        """
        return self.create_task(task)

    def create(
        self,
        task_id: str,
        book_id: str = "default-book",
        total_chapters: int = 0,
        status: str = TaskStatus.PENDING.value,
        **kwargs: Any,
    ) -> bool:
        """
        Compatibility API for callers that still create a task from
        primitive values.
        """
        now = self._timestamp(kwargs.get("created_at"))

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
                    finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    book_id,
                    int(total_chapters),
                    int(kwargs.get("completed_chapters", 0)),
                    int(kwargs.get("failed_chapters", 0)),
                    _status_value(status),
                    int(kwargs.get("retry_count", 0)),
                    kwargs.get("error"),
                    now,
                    now,
                    self._timestamp(kwargs.get("started_at"))
                    if kwargs.get("started_at") is not None
                    else None,
                    self._timestamp(kwargs.get("finished_at"))
                    if kwargs.get("finished_at") is not None
                    else None,
                ),
            )

        return cursor.rowcount == 1

    # =========================================================
    # Read
    # =========================================================

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()

        return dict(row) if row is not None else None

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.get(task_id)

    def get_by_status(
        self,
        status: str | TaskStatus,
    ) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE status = ?
                ORDER BY created_at ASC
                """,
                (_status_value(status),),
            ).fetchall()

        return [dict(row) for row in rows]

    def get_recoverable_tasks(self) -> list[dict[str, Any]]:
        """
        Return parent tasks that may need startup recovery.

        Note that actual runnable units are ChapterTasks. This method is
        retained for startup/orchestration compatibility.
        """
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE status IN (
                    'PENDING',
                    'RUNNING',
                    'RETRYING'
                )
                ORDER BY created_at ASC
                """
            ).fetchall()

        return [dict(row) for row in rows]

    def get_runnable_tasks(self) -> list[dict[str, Any]]:
        """
        Return parent tasks with unfinished work.

        The actual queueable records must come from ChapterRepository.
        """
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

    # =========================================================
    # Parent task state
    # =========================================================

    def transition(
        self,
        task_id: str,
        from_status: str | TaskStatus,
        to_status: str | TaskStatus,
        **kwargs: Any,
    ) -> bool:
        from_value = _status_value(from_status)
        to_value = _status_value(to_status)
        now = self._timestamp(kwargs.get("updated_at"))

        started_at = now if to_value == TaskStatus.RUNNING.value else None

        finished_at = (
            now
            if to_value
            in {
                TaskStatus.SUCCESS.value,
                TaskStatus.FAILED.value,
                TaskStatus.CANCELLED.value,
            }
            else None
        )

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = ?,
                    updated_at = ?,
                    started_at = COALESCE(?, started_at),
                    finished_at = COALESCE(?, finished_at)
                WHERE
                    task_id = ?
                    AND status = ?
                """,
                (
                    to_value,
                    now,
                    started_at,
                    finished_at,
                    task_id,
                    from_value,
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
        status_value = _status_value(status)
        now = self._timestamp(kwargs.get("updated_at"))

        started_at = kwargs.get("started_at")

        if started_at is not None:
            started_at = self._timestamp(started_at)
        elif status_value == TaskStatus.RUNNING.value:
            started_at = now

        finished_at = kwargs.get(
            "finished_at",
            kwargs.get("completed_at"),
        )

        if finished_at is not None:
            finished_at = self._timestamp(finished_at)
        elif status_value in {
            TaskStatus.SUCCESS.value,
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
        }:
            finished_at = now

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    status = ?,
                    error = COALESCE(?, error),
                    updated_at = ?,
                    started_at = COALESCE(?, started_at),
                    finished_at = COALESCE(?, finished_at)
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
    # Parent progress aggregation
    # =========================================================

    def get_chapter_counts(
        self,
        task_id: str,
    ) -> dict[str, int]:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN status = 'SUCCESS' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS completed,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN status = 'FAILED' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS failed,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN status = 'RETRYING' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS retrying,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN status = 'RUNNING' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS running,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN status = 'PENDING' THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS pending
                FROM chapters
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()

        return {
            "total": int(row["total"] or 0),
            "completed": int(row["completed"] or 0),
            "failed": int(row["failed"] or 0),
            "retrying": int(row["retrying"] or 0),
            "running": int(row["running"] or 0),
            "pending": int(row["pending"] or 0),
        }

    def refresh_task_progress(
        self,
        task_id: str,
    ) -> bool:
        """
        Synchronize top-level Task progress from chapters.

        Chapter state is the source of truth.

        Rules:

            any FAILED
                -> FAILED

            all SUCCESS
                -> SUCCESS

            any RETRYING
                -> RETRYING

            otherwise
                -> RUNNING
        """

        counts = self.get_chapter_counts(task_id)

        total = counts["total"]
        completed = counts["completed"]
        failed = counts["failed"]

        with self.database.connection() as connection:
            retrying_row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM chapters
                WHERE
                    task_id = ?
                    AND status = 'RETRYING'
                """,
                (task_id,),
            ).fetchone()

        retrying = int(retrying_row["count"] or 0)

        if failed > 0:
            status = "FAILED"

        elif total > 0 and completed == total:
            status = "SUCCESS"

        elif retrying > 0:
            status = "RETRYING"

        else:
            status = "RUNNING"

        now = datetime.now(UTC).isoformat()

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET
                    total_chapters = ?,
                    completed_chapters = ?,
                    failed_chapters = ?,
                    status = ?,
                    updated_at = ?,
                    finished_at = CASE
                        WHEN ? IN (
                            'SUCCESS',
                            'FAILED'
                        )
                        THEN ?
                        ELSE NULL
                    END
                WHERE task_id = ?
                """,
                (
                    total,
                    completed,
                    failed,
                    status,
                    now,
                    status,
                    now,
                    task_id,
                ),
            )

        return cursor.rowcount == 1

    def update_chapter_progress(
        self,
        task_id: str,
        *,
        completed_chapters: int | None = None,
        failed_chapters: int | None = None,
        error: str | None = None,
    ) -> bool:
        """
        Compatibility API.

        New code should call refresh_task_progress() because chapter
        records are the source of truth.
        """
        assignments: list[str] = []
        values: list[Any] = []

        if completed_chapters is not None:
            assignments.append("completed_chapters = ?")
            values.append(int(completed_chapters))

        if failed_chapters is not None:
            assignments.append("failed_chapters = ?")
            values.append(int(failed_chapters))

        if error is not None:
            assignments.append("error = ?")
            values.append(error)

        if not assignments:
            return False

        assignments.append("updated_at = ?")
        values.append(utc_now().isoformat())
        values.append(task_id)

        with self.database.connection() as connection:
            cursor = connection.execute(
                f"""
                UPDATE tasks
                SET {", ".join(assignments)}
                WHERE task_id = ?
                """,
                values,
            )

        return cursor.rowcount == 1

    def update_progress(
        self,
        task_id: str,
        *,
        completed_chapters: int | None = None,
        failed_chapters: int | None = None,
        error: str | None = None,
    ) -> bool:
        return self.update_chapter_progress(
            task_id,
            completed_chapters=completed_chapters,
            failed_chapters=failed_chapters,
            error=error,
        )

    # =========================================================
    # Retry
    # =========================================================

    def increment_retry(
        self,
        task_id: str,
        error: str | None = None,
    ) -> int:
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

    def recover_interrupted_tasks(
        self,
        now: Any = None,
        **kwargs: Any,
    ) -> int:
        """
        Compatibility helper.

        Parent Task state is not the runtime execution state. Actual
        RUNNING ChapterTasks are recovered by ChapterRepository.
        """
        timestamp = self._timestamp(now)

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

    def recover_interrupted_chapter_tasks(
        self,
        task_ids: list[str] | None = None,
    ) -> int:
        """
        Compatibility method retained for callers from the previous
        persistence API.

        Runtime recovery should normally be performed through
        ChapterRepository.recover_running().
        """
        now = utc_now().isoformat()

        with self.database.connection() as connection:
            if task_ids:
                placeholders = ",".join("?" for _ in task_ids)

                cursor = connection.execute(
                    f"""
                    UPDATE chapters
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
                    UPDATE chapters
                    SET
                        status = 'RETRYING',
                        updated_at = ?
                    WHERE status = 'RUNNING'
                    """,
                    (now,),
                )

        return cursor.rowcount

    # =========================================================
    # Helpers
    # =========================================================

    @staticmethod
    def _timestamp(value: Any = None) -> str:
        if value is None:
            return utc_now().isoformat()

        if isinstance(value, datetime):
            return value.isoformat()

        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(
                value,
                tz=UTC,
            ).isoformat()

        return str(value)


class ChapterRepository:
    """
    SQLite persistence for ChapterTask.

    ChapterTask is the only runtime execution unit.

    This repository is the source of truth for:
        - chapter status
        - retry count
        - errors
        - execution timestamps
        - result path
        - execution attempts
    """

    def __init__(self, database: SQLiteDatabase):
        self.database = database

    # =========================================================
    # Timestamp
    # =========================================================

    @staticmethod
    def _timestamp(value: Any = None) -> str | None:
        if value is None:
            return None

        if isinstance(value, datetime):
            return value.isoformat()

        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(
                value,
                tz=UTC,
            ).isoformat()

        return str(value)

    def get_task_ids(self) -> list[str]:
        """
        Return all distinct task IDs represented by chapters.
        """

        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT task_id
                FROM chapters
                ORDER BY task_id ASC
                """
            ).fetchall()

        return [str(row["task_id"]) for row in rows]

    # =========================================================
    # Create
    # =========================================================

    def create(
        self,
        task: ChapterTask,
        *,
        chapter_index: int = 0,
        source_hash: str | None = None,
        result_path: str | None = None,
    ) -> bool:
        now = self._timestamp(task.updated_at) or utc_now().isoformat()

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO chapters (
                    chapter_id,
                    task_id,
                    chapter_index,
                    status,
                    retry_count,
                    source_hash,
                    result_path,
                    error,
                    created_at,
                    updated_at,
                    started_at,
                    finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.chapter_id,
                    task.task_id,
                    int(chapter_index),
                    task.status.value,
                    int(task.retry_count),
                    source_hash,
                    result_path,
                    task.error,
                    now,
                    now,
                    self._timestamp(task.started_at),
                    self._timestamp(task.finished_at),
                ),
            )

        return cursor.rowcount == 1

    # =========================================================
    # Read
    # =========================================================

    def get(
        self,
        task_id: str,
        chapter_id: str,
    ) -> dict[str, Any] | None:
        """
        Fetch one chapter by its composite identity.

        ChapterTask is identified by (task_id, chapter_id); querying
        by chapter_id alone would leak state across tasks/books.
        """
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM chapters
                WHERE
                    task_id = ?
                    AND chapter_id = ?
                """,
                (task_id, chapter_id),
            ).fetchone()

        return dict(row) if row is not None else None

    def get_by_id(
        self,
        task_id: str,
        chapter_id: str,
    ) -> dict[str, Any] | None:
        return self.get(task_id, chapter_id)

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

    def get_runnable(
        self,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if task_id is None:
            sql = """
                SELECT *
                FROM chapters
                WHERE status IN ('PENDING', 'RETRYING')
                ORDER BY task_id ASC, chapter_index ASC
            """
            params: tuple[Any, ...] = ()
        else:
            sql = """
                SELECT *
                FROM chapters
                WHERE
                    task_id = ?
                    AND status IN ('PENDING', 'RETRYING')
                ORDER BY chapter_index ASC
            """
            params = (task_id,)

        with self.database.connection() as connection:
            rows = connection.execute(
                sql,
                params,
            ).fetchall()

        return [dict(row) for row in rows]

    # =========================================================
    # ChapterTask conversion
    # =========================================================

    def get_task(
        self,
        task_id: str,
        chapter_id: str,
    ) -> ChapterTask | None:
        row = self.get(chapter_id)

        if row is None or row["task_id"] != task_id:
            return None

        return self._row_to_chapter_task(row)

    def get_chapter_task(
        self,
        task_id: str,
        chapter_id: str,
    ) -> ChapterTask | None:
        return self.get_task(task_id, chapter_id)

    def _row_to_chapter_task(
        self,
        row: dict[str, Any] | Any,
    ) -> ChapterTask:
        updated_at = datetime.fromisoformat(str(row["updated_at"]))

        chapter_task = ChapterTask(
            chapter_id=str(row["chapter_id"]),
            task_id=str(row["task_id"]),
            status=ChapterTaskStatus(str(row["status"])),
            retry_count=int(row["retry_count"] or 0),
            updated_at=updated_at,
            error=row["error"],
            result_path=row["result_path"],
        )

        if row["started_at"]:
            chapter_task.started_at = datetime.fromisoformat(str(row["started_at"]))

        if row["finished_at"]:
            chapter_task.finished_at = datetime.fromisoformat(str(row["finished_at"]))

        return chapter_task

    # =========================================================
    # State persistence
    # =========================================================

    def update_status(
        self,
        task_id: str,
        chapter_id: str,
        status: ChapterTaskStatus | str,
        *,
        error: str | None = None,
    ) -> bool:
        status_value = _status_value(status)
        now = utc_now().isoformat()

        started_at = now if status_value == ChapterTaskStatus.RUNNING.value else None

        finished_at = (
            now
            if status_value
            in {
                ChapterTaskStatus.SUCCESS.value,
                ChapterTaskStatus.FAILED.value,
                ChapterTaskStatus.CANCELLED.value,
            }
            else None
        )

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE chapters
                SET
                    status = ?,
                    error = CASE
                        WHEN ? IS NOT NULL THEN ?
                        WHEN ? = 'SUCCESS' THEN NULL
                        ELSE error
                    END,
                    updated_at = ?,
                    started_at = CASE
                        WHEN ? = 'RUNNING'
                             AND started_at IS NULL
                        THEN ?
                        ELSE started_at
                    END,
                    finished_at = CASE
                        WHEN ? IN (
                            'SUCCESS',
                            'FAILED',
                            'CANCELLED'
                        )
                        THEN ?
                        ELSE finished_at
                    END
                WHERE
                    task_id = ?
                    AND chapter_id = ?
                """,
                (
                    status_value,
                    error,
                    error,
                    status_value,
                    now,
                    status_value,
                    now,
                    status_value,
                    finished_at,
                    task_id,
                    chapter_id,
                ),
            )

        return cursor.rowcount == 1

    def update_chapter_task(
        self,
        task: ChapterTask,
    ) -> bool:
        """
        Persist the complete runtime state of a ChapterTask.
        """
        now = self._timestamp(task.updated_at) or utc_now().isoformat()

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE chapters
                SET
                    status = ?,
                    retry_count = ?,
                    error = ?,
                    result_path = ?,
                    updated_at = ?,
                    started_at = ?,
                    finished_at = ?
                WHERE
                    chapter_id = ?
                    AND task_id = ?
                """,
                (
                    task.status.value,
                    int(task.retry_count),
                    task.error,
                    task.result_path,
                    now,
                    self._timestamp(task.started_at),
                    self._timestamp(task.finished_at),
                    task.chapter_id,
                    task.task_id,
                ),
            )

        return cursor.rowcount == 1

    def update_from_task(
        self,
        task: ChapterTask,
    ) -> bool:
        """Persist the current runtime state of a ChapterTask.

        This name makes the runtime-to-persistence direction explicit for
        translation pipeline callers.  The canonical implementation remains
        ``update_chapter_task``.
        """

        return self.update_chapter_task(task)

    def save_or_update(
        self,
        task: ChapterTask,
        *,
        chapter_index: int = 0,
        source_hash: str | None = None,
        result_path: str | None = None,
    ) -> bool:
        existing = self.get(
            task.task_id,
            task.chapter_id,
        )

        if existing is None:
            return self.create(
                task,
                chapter_index=chapter_index,
                source_hash=source_hash,
                result_path=result_path or task.result_path,
            )

        return self.update_chapter_task(task)

    # =========================================================
    # Retry
    # =========================================================

    def increment_retry(
        self,
        task_id: str,
        chapter_id: str,
        error: str | None = None,
    ) -> int:
        """
        Atomically increment chapter retry_count.

        IMPORTANT:
            This method only updates retry metadata.

            It does NOT change chapter status.

            The caller is responsible for deciding whether the
            chapter should transition to RETRYING.
        """
        now = datetime.now(UTC).isoformat()

        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE chapters
                SET
                    retry_count = retry_count + 1,
                    error = COALESCE(?, error),
                    updated_at = ?
                WHERE
                    task_id = ?
                    AND chapter_id = ?
                """,
                (
                    error,
                    now,
                    task_id,
                    chapter_id,
                ),
            )

            if cursor.rowcount != 1:
                raise KeyError(
                    f"Chapter does not exist: "
                    f"{task_id}/{chapter_id}"
                )

            row = connection.execute(
                """
                SELECT retry_count
                FROM chapters
                WHERE
                    task_id = ?
                    AND chapter_id = ?
                """,
                (task_id, chapter_id),
            ).fetchone()

        if row is None:
            raise KeyError(
                f"Chapter does not exist: "
                f"{task_id}/{chapter_id}"
            )

        return int(row["retry_count"])

    # =========================================================
    # Result
    # =========================================================

    def update_result(
        self,
        task_id: str,
        chapter_id: str,
        *,
        result_path: str | None = None,
        source_hash: str | None = None,
    ) -> bool:
        assignments = [
            "updated_at = ?",
        ]
        values: list[Any] = [
            utc_now().isoformat(),
        ]

        if result_path is not None:
            assignments.append("result_path = ?")
            values.append(result_path)

        if source_hash is not None:
            assignments.append("source_hash = ?")
            values.append(source_hash)

        values.extend((task_id, chapter_id))

        with self.database.connection() as connection:
            cursor = connection.execute(
                f"""
                UPDATE chapters
                SET {", ".join(assignments)}
                WHERE
                    task_id = ?
                    AND chapter_id = ?
                """,
                values,
            )

        return cursor.rowcount == 1

    # =========================================================
    # Recovery
    # =========================================================

    def recover_running(
        self,
        task_id: str | None = None,
    ) -> int:
        """
        Recover interrupted ChapterTasks.

        RUNNING -> RETRYING

        This is the canonical startup recovery operation for runtime
        execution units.
        """
        now = utc_now().isoformat()

        with self.database.connection() as connection:
            if task_id is None:
                cursor = connection.execute(
                    """
                    UPDATE chapters
                    SET
                        status = 'RETRYING',
                        updated_at = ?
                    WHERE status = 'RUNNING'
                    """,
                    (now,),
                )
            else:
                cursor = connection.execute(
                    """
                    UPDATE chapters
                    SET
                        status = 'RETRYING',
                        updated_at = ?
                    WHERE
                        task_id = ?
                        AND status = 'RUNNING'
                    """,
                    (now, task_id),
                )

        return cursor.rowcount

    def recover_pending(
        self,
        task_id: str | None = None,
    ) -> list[ChapterTask]:
        """
        Return PENDING/RETRYING ChapterTasks ready for queueing.
        """
        records = self.get_runnable(task_id)

        return [self._row_to_chapter_task(record) for record in records]

    # =========================================================
    # Attempts
    # =========================================================

    def create_attempt(
        self,
        *,
        task_id: str,
        chapter_id: str,
        attempt: int,
        worker_id: str,
        status: str = "RUNNING",
        error: str | None = None,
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
                    error,
                    started_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    chapter_id,
                    int(attempt),
                    worker_id,
                    status,
                    error,
                    utc_now().isoformat(),
                ),
            )

        return int(cursor.lastrowid)

    def finish_attempt(
        self,
        attempt_id: int,
        *,
        status: str,
        error: str | None = None,
    ) -> bool:
        with self.database.connection() as connection:
            cursor = connection.execute(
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
                    int(attempt_id),
                ),
            )

        return cursor.rowcount == 1

    def interrupt_stale_attempts(
        self,
    ) -> int:
        """
        Close attempt rows left open by a dead process.

        A hard crash (kill -9, power loss) leaves attempts in
        RUNNING with finished_at NULL forever.  Startup recovery
        calls this so the attempt history reflects reality: those
        attempts were interrupted, and finished attempts keep
        their recorded outcome untouched.

        Returns:
            Number of attempt rows closed.
        """
        with self.database.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE task_attempts
                SET
                    status = 'INTERRUPTED',
                    error = COALESCE(
                        error,
                        'interrupted by process restart'
                    ),
                    finished_at = ?
                WHERE finished_at IS NULL
                """,
                (utc_now().isoformat(),),
            )

        return int(cursor.rowcount or 0)


class AttemptRepository:
    """
    Execution history repository.

    Kept separate from TaskRepository and ChapterRepository so execution
    history remains append/update-only and does not become task state.
    """

    def __init__(self, database: SQLiteDatabase):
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
                VALUES (?, ?, ?, ?, 'RUNNING', ?)
                """,
                (
                    task_id,
                    chapter_id,
                    int(attempt),
                    worker_id,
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
                    int(attempt_id),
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


__all__ = [
    "AttemptRepository",
    "ChapterRepository",
    "TaskRepository",
    "utc_now",
]
