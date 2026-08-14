from __future__ import annotations

from persistence.repository import (
    TaskRepository,
)
from task_system import (
    Task,
    TaskExecutionResult,
    TaskStatus,
)


class PersistentTaskHandler:
    """
    Adapter between WorkerPool and persistence.

    WorkerPool does not know SQLite.

    This handler coordinates:

        runtime Task
            ↓
        persistence state
            ↓
        business execution
    """

    def __init__(
        self,
        repository: TaskRepository,
        executor,
    ):
        self.repository = repository
        self.executor = executor

    def __call__(
        self,
        task: Task,
        worker_pool,
    ) -> TaskExecutionResult:

        task_id = task.task_id

        # ----------------------------------------------------
        # PENDING / RETRYING -> RUNNING
        # ----------------------------------------------------

        current = self.repository.get_task(
            task_id
        )

        if current is None:
            error = (
                f"Task does not exist: "
                f"{task_id}"
            )

            return (
                TaskExecutionResult.failure_result(
                    error
                )
            )

        current_status = current["status"]

        if current_status in {
            TaskStatus.PENDING.value,
            TaskStatus.RETRYING.value,
        } and not self.repository.update_status(
            task_id,
            TaskStatus.RUNNING,
        ):
            return (
                TaskExecutionResult.failure_result(
                    "Failed to transition "
                    f"{task_id} to RUNNING"
                )
            )

        # ----------------------------------------------------
        # Execute business task
        # ----------------------------------------------------

        try:
            result = self.executor(
                task
            )

        except Exception as exc:
            error = str(exc)

            self.repository.update_status(
                task_id,
                TaskStatus.FAILED,
                error=error,
            )

            return (
                TaskExecutionResult.failure_result(
                    error
                )
            )

        # ----------------------------------------------------
        # SUCCESS
        # ----------------------------------------------------

        if result.status == "SUCCESS":
            self.repository.update_status(
                task_id,
                TaskStatus.SUCCESS,
            )

            return (
                TaskExecutionResult.success_result()
            )

        # ----------------------------------------------------
        # RETRY
        # ----------------------------------------------------

        if result.status == "RETRY":
            error = result.error

            retry_count = (
                self.repository.increment_retry(
                    task_id,
                    error,
                )
            )

            self.repository.update_status(
                task_id,
                TaskStatus.RETRYING,
                error=error,
            )

            return (
                TaskExecutionResult.retry_result(
                    error or
                    f"retry #{retry_count}"
                )
            )

        # ----------------------------------------------------
        # FAILURE
        # ----------------------------------------------------

        error = result.error

        self.repository.update_status(
            task_id,
            TaskStatus.FAILED,
            error=error,
        )

        return (
            TaskExecutionResult.failure_result(
                error or "task failed"
            )
        )