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

        1. Recover interrupted parent Tasks
        2. Recover interrupted ChapterTasks
        3. Load PENDING / RETRYING ChapterTasks
        4. Enqueue ChapterTasks into runtime queue

    The runtime queue contains ChapterTask objects,
    not top-level Task objects.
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

    def recover(self) -> int:
        """
        Recover persistent state and load runnable chapters.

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