from __future__ import annotations

from task_system import TaskQueue

from .repository import TaskRepository


class TaskLoader:
    """
    Load persisted ChapterTasks into the runtime queue.
    """

    def __init__(
        self,
        repository: TaskRepository,
        queue: TaskQueue,
    ):
        self.repository = repository
        self.queue = queue

    def load(
        self,
        task_ids: list[str],
    ) -> int:
        """
        Load only the specified PENDING / RETRYING tasks.
        """

        tasks = (
            self.repository
            .get_runnable_chapter_tasks(
                task_ids
            )
        )

        loaded = 0

        for task in tasks:
            self.queue.enqueue(task)
            loaded += 1

        return loaded