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

    PENDING / RETRYING remain unchanged.
    SUCCESS / FAILED / CANCELLED remain unchanged.
    """

    def __init__(
        self,
        repository: TaskRepository,
        chapter_repository: ChapterRepository,
    ):
        self.repository = repository
        self.chapter_repository = chapter_repository

    def recover(self) -> int:
        """
        Recover interrupted parent tasks and chapters.

        Returns:
            Total number of recovered records.
        """

        recovered_tasks = (
            self.repository.recover_interrupted_tasks()
        )

        recovered_chapters = (
            self.chapter_repository.recover_running()
        )

        return (
            recovered_tasks
            + recovered_chapters
        )