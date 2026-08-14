from __future__ import annotations

from task_system import Task

from .repository import TaskRepository


class TaskSubmitter:
    """
    Responsible for durable submission of top-level Tasks.

    A top-level Task represents the whole translation job.

    IMPORTANT:
        The runtime TaskQueue contains ChapterTask objects,
        not top-level Task objects.

    Therefore this class only persists the Task.

    ChapterTask objects are created by the chapter registration
    layer and loaded into the runtime queue by TaskLoader.
    """

    def __init__(
        self,
        repository: TaskRepository,
    ):
        self.repository = repository

    def submit(
        self,
        task: Task,
    ) -> bool:
        """
        Persist a new top-level Task.

        Returns:
            True:
                Task was newly inserted.

            False:
                task_id already exists.

        The task is intentionally NOT enqueued here.

        ChapterTask enqueueing is handled separately by
        TaskStartup / TaskLoader.
        """
        return self.repository.save_task(task)