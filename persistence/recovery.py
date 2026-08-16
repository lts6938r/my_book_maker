from __future__ import annotations

from .repository import (
    ChapterRepository,
    TaskRepository,
)


class TaskRecovery:
    """
    Recover interrupted Task and ChapterTask state.

    Recovery rules:

        Task:
            RUNNING -> RETRYING

        Chapter:
            RUNNING -> RETRYING

        PENDING / RETRYING:
            unchanged

        SUCCESS / FAILED / CANCELLED:
            unchanged

    Chapter state is the source of truth for chapter-level
    execution. Parent task progress is synchronized from
    the chapters table after recovery.
    """

    def __init__(
        self,
        repository: TaskRepository,
        chapter_repository: ChapterRepository,
    ):
        self.repository = repository
        self.chapter_repository = chapter_repository

    # =========================================================
    # Recover
    # =========================================================

    def recover(self) -> int:
        """
        Recover interrupted parent tasks and chapters.

        Recovery is idempotent.

        Returns:
            Total number of records changed from RUNNING
            to RETRYING.
        """

        recovered_tasks = (
            self.repository.recover_interrupted_tasks()
        )

        recovered_chapters = (
            self.chapter_repository.recover_running()
        )

        # -----------------------------------------------------
        # Close attempt rows left open by a dead process so the
        # execution history reflects reality.
        # -----------------------------------------------------

        self.chapter_repository.interrupt_stale_attempts()

        # -----------------------------------------------------
        # Recalculate parent task progress.
        # -----------------------------------------------------

        task_ids = (
            self.chapter_repository.get_task_ids()
        )

        for task_id in task_ids:
            self.repository.refresh_task_progress(
                task_id
            )

        return (
            recovered_tasks
            + recovered_chapters
        )