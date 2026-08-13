from __future__ import annotations

from task_system import TaskQueue

from .recovery import TaskRecovery
from .repository import TaskRepository
from .task_loader import TaskLoader


class TaskStartup:
    """
    Coordinates persistence recovery.

    Recovery flow:

        RUNNING
            ↓
        RETRYING
            ↓
        PENDING / RETRYING
            ↓
        TaskQueue
    """

    def __init__(
        self,
        repository: TaskRepository,
        queue: TaskQueue,
    ):
        self.repository = repository
        self.queue = queue

    def recover(
        self,
        task_ids: list[str] | None = None,
    ) -> int:
        """
        Recover and enqueue runnable tasks.

        If task_ids is provided, only those tasks are loaded.
        This prevents tasks from another JSON file from entering
        the current WorkerPool.
        """

        recovery = TaskRecovery(
            self.repository
        )

        recovery.recover(
            task_ids=task_ids
        )

        loader = TaskLoader(
            repository=self.repository,
            queue=self.queue,
        )

        return loader.load(
            task_ids=task_ids
        )