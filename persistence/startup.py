from __future__ import annotations

from task_system import ChapterTask, TaskQueue

from .recovery import TaskRecovery
from .repository import (
    ChapterRepository,
    TaskRepository,
)
from .task_loader import TaskLoader


class TaskStartup:
    """
    Coordinates persistence recovery during application startup.

    Startup sequence:

        1. Recover interrupted parent Tasks.
        2. Recover interrupted ChapterTasks.
        3. Synchronize parent task progress.
        4. Load PENDING / RETRYING ChapterTasks.
        5. Enqueue runnable ChapterTasks.

    Runtime execution unit:
        ChapterTask

    Top-level Task:
        persistence / progress / bookkeeping only.
    """

    def __init__(
        self,
        repository: TaskRepository,
        chapter_repository: ChapterRepository,
        queue: TaskQueue[ChapterTask],
    ):
        self.repository = repository
        self.chapter_repository = chapter_repository
        self.queue = queue

    # =========================================================
    # Startup recovery
    # =========================================================

    def recover(self) -> int:
        """
        Recover persisted state and enqueue runnable chapters.

        Recovery is performed before loading the runtime queue.

        Returns:
            Number of ChapterTask objects loaded into the queue.
        """

        recovery = TaskRecovery(
            repository=self.repository,
            chapter_repository=self.chapter_repository,
        )

        recovery.recover()

        loader = TaskLoader(
            chapter_repository=self.chapter_repository,
            queue=self.queue,
        )

        return loader.load()