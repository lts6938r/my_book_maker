from __future__ import annotations

from task_system import Task, TaskQueue

from .repository import TaskRepository


class TaskSubmitter:
    """
    Responsible for durable task submission.

    Persistence happens before queue submission.
    """

    def __init__(
        self,
        repository: TaskRepository,
        queue: TaskQueue,
    ):
        self.repository = repository
        self.queue = queue

    def submit(self, task: Task) -> bool:
        """
        Persist and enqueue a task.

        Returns:
            True if the task was newly created.
            False if task_id already exists.
        """

        created = self.repository.save_task(task)

        if not created:
            return False

        self.queue.enqueue(task)

        return True