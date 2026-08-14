from __future__ import annotations

from typing import Any

from task_system import (
    Task,
    TaskQueue,
    TaskStatus,
)

from .repository import TaskRepository
from .startup import TaskStartup


class TaskService:
    """
    Application-level orchestration boundary for top-level Tasks.

    Responsibilities:
        - create/persist top-level tasks
        - coordinate startup loading of runnable chapters
        - startup recovery
        - top-level task state transitions
        - top-level task progress queries

    This service intentionally does NOT own:
        - ChapterTask execution
        - paragraph translation
        - WorkerPool lifecycle
        - retry policy implementation
        - JSON file persistence

    Chapter-level state is owned by ChapterRepository.
    """

    def __init__(
        self,
        repository: TaskRepository,
        queue: TaskQueue,
    ):
        self.repository = repository
        self.queue = queue

    # =========================================================
    # Submit
    # =========================================================

    def submit(
        self,
        task: Task,
    ) -> bool:
        """
        Persist a new top-level Task.

        The top-level Task is an aggregate and is never enqueued. Runnable
        ChapterTasks are loaded separately by TaskStartup / TaskLoader.

        Returns:
            True  -> task was newly persisted.
            False -> task already exists.
        """
        created = self.repository.save_task(task)

        if not created:
            return False

        return True

    # =========================================================
    # Submit / Resume
    # =========================================================

    def submit_or_resume(
        self,
        task: Task,
    ) -> bool:
        """
        Persist a task if it does not exist.

        Existing task state is preserved.

        This method is useful for CLI restart/resume flows where
        the same task_id may already exist in SQLite.

        Returns:
            True if the task already exists or was created.
        """
        existing = self.repository.get_task(
            task.task_id
        )

        if existing is None:
            self.repository.save_task(task)
            return True

        return True

    # =========================================================
    # Startup / Recovery
    # =========================================================

    def recover(
        self,
    ) -> int:
        """
        Recover persisted tasks after process restart.

        Delegates recovery to TaskStartup.
        """
        startup = TaskStartup(
            repository=self.repository,
            queue=self.queue,
        )

        return startup.recover()

    # =========================================================
    # Query
    # =========================================================

    def get_task(
        self,
        task_id: str,
    ) -> dict[str, Any] | None:
        """
        Return the persisted task record.
        """
        return self.repository.get_task(
            task_id
        )

    def get_recoverable_tasks(
        self,
    ) -> list[dict[str, Any]]:
        """
        Return tasks that can participate in recovery.
        """
        return self.repository.get_recoverable_tasks()

    def get_runnable_tasks(
        self,
    ) -> list[dict[str, Any]]:
        """
        Return tasks currently runnable.
        """
        return self.repository.get_runnable_tasks()

    # =========================================================
    # State helpers
    # =========================================================

    @staticmethod
    def _status_value(
        status: TaskStatus | str,
    ) -> str:
        """
        Normalize TaskStatus/string into its persisted value.
        """
        if isinstance(status, TaskStatus):
            return status.value

        return str(status)

    # =========================================================
    # Running
    # =========================================================

    def mark_running(
        self,
        task_id: str,
    ) -> bool:
        """
        Move a task into RUNNING.

        Valid transitions:

            PENDING  -> RUNNING
            RETRYING -> RUNNING
        """
        if self.repository.transition(
            task_id=task_id,
            from_status=TaskStatus.PENDING.value,
            to_status=TaskStatus.RUNNING.value,
        ):
            return True

        return self.repository.transition(
            task_id=task_id,
            from_status=TaskStatus.RETRYING.value,
            to_status=TaskStatus.RUNNING.value,
        )

    # =========================================================
    # Success
    # =========================================================

    def mark_success(
        self,
        task_id: str,
    ) -> bool:
        """
        Move a running task into SUCCESS.

        RUNNING -> SUCCESS
        """
        return self.repository.transition(
            task_id=task_id,
            from_status=TaskStatus.RUNNING.value,
            to_status=TaskStatus.SUCCESS.value,
        )

    # =========================================================
    # Retry
    # =========================================================

    def mark_retry(
        self,
        task_id: str,
        error: str | None = None,
    ) -> bool:
        """
        Move a running task into RETRYING and increment retry_count.

        RUNNING -> RETRYING
        """
        changed = self.repository.transition(
            task_id=task_id,
            from_status=TaskStatus.RUNNING.value,
            to_status=TaskStatus.RETRYING.value,
        )

        if not changed:
            return False

        self.repository.increment_retry(
            task_id=task_id,
            error=error,
        )

        return True

    # =========================================================
    # Failed
    # =========================================================

    def mark_failed(
        self,
        task_id: str,
        error: str | None = None,
    ) -> bool:
        """
        Move a task into FAILED.

        Unlike transition(), this deliberately allows the current
        state to be overwritten because failure may originate from
        an executor/worker after an unexpected exception.
        """
        return self.repository.update_status(
            task_id=task_id,
            status=TaskStatus.FAILED,
            error=error,
        )

    # =========================================================
    # Cancelled
    # =========================================================

    def mark_cancelled(
        self,
        task_id: str,
    ) -> bool:
        """
        Move a running task into CANCELLED.

        RUNNING -> CANCELLED
        """
        return self.repository.transition(
            task_id=task_id,
            from_status=TaskStatus.RUNNING.value,
            to_status=TaskStatus.CANCELLED.value,
        )

    # =========================================================
    # Progress
    # =========================================================

    def refresh_progress(
        self,
        task_id: str,
    ) -> bool:
        """
        Recalculate top-level task progress from chapters.

        The source of truth for chapter progress is the
        chapters table.
        """
        return self.repository.refresh_task_progress(
            task_id
        )

    def get_progress(
        self,
        task_id: str,
    ) -> dict[str, int]:
        """
        Return calculated chapter progress.

        Returns:
            {
                "total": ...,
                "completed": ...,
                "failed": ...,
            }
        """
        return self.repository.get_chapter_counts(
            task_id
        )

    # =========================================================
    # Explicit status update
    # =========================================================

    def update_status(
        self,
        task_id: str,
        status: TaskStatus | str,
        *,
        error: str | None = None,
    ) -> bool:
        """
        Low-level explicit status update.

        Prefer mark_running(), mark_success(), mark_retry(),
        mark_failed(), or mark_cancelled() when the transition
        semantics are known.
        """
        return self.repository.update_status(
            task_id=task_id,
            status=self._status_value(status),
            error=error,
        )
