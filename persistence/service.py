from __future__ import annotations

from task_system import Task, TaskQueue

from .repository import TaskRepository
from .startup import TaskStartup


class TaskService:
    """
    Application-level orchestration boundary for Tasks.

    Responsibilities:
    - persist newly submitted tasks
    - enqueue runtime tasks
    - startup recovery

    It intentionally does not implement WorkerPool execution.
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
        Persist a new Task and enqueue it.

        Persistence happens before enqueue.

        This prevents a task from entering the runtime queue
        without first having a durable representation.
        """
        created = self.repository.save_task(task)

        if not created:
            return False

        self.queue.enqueue(task)

        return True

    # =========================================================
    # Startup
    # =========================================================

    def recover(
        self,
    ) -> int:
        """
        Recover persisted tasks after process restart.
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
    ):
        return self.repository.get_task(
            task_id
        )

    # =========================================================
    # Explicit persistence transitions
    # =========================================================

    def mark_running(
        self,
        task_id: str,
    ) -> bool:
        return self.repository.transition(
            task_id=task_id,
            from_status="PENDING",
            to_status="RUNNING",
        ) or self.repository.transition(
            task_id=task_id,
            from_status="RETRYING",
            to_status="RUNNING",
        )

    def mark_success(
        self,
        task_id: str,
    ) -> bool:
        return self.repository.transition(
            task_id=task_id,
            from_status="RUNNING",
            to_status="SUCCESS",
        )

    def mark_retry(
        self,
        task_id: str,
        error: str | None = None,
    ) -> bool:
        changed = self.repository.transition(
            task_id=task_id,
            from_status="RUNNING",
            to_status="RETRYING",
        )

        if changed:
            self.repository.increment_retry(
                task_id=task_id,
                error=error,
            )

        return changed

    def mark_failed(
        self,
        task_id: str,
        error: str | None = None,
    ) -> bool:
        return self.repository.update_status(
            task_id=task_id,
            status="FAILED",
            error=error,
        )

    def mark_cancelled(
        self,
        task_id: str,
    ) -> bool:
        return self.repository.transition(
            task_id=task_id,
            from_status="RUNNING",
            to_status="CANCELLED",
        )