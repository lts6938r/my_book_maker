from __future__ import annotations

import time

from persistence.repository import (
    TaskRepository,
)
from retry.backoff import ExponentialBackoff
from retry.policy import RetryPolicy
from task_system import (
    Task,
    TaskExecutionResult,
    TaskStatus,
)


class PersistentTaskHandler:
    """
    Persistent execution adapter.

    Responsibilities:

    - transition persisted task to RUNNING
    - execute business operation
    - classify failures
    - apply retry policy
    - persist retry count
    - persist RETRYING / FAILED / SUCCESS
    - apply retry backoff

    WorkerPool remains unaware of retry semantics.
    """

    def __init__(
        self,
        *,
        repository: TaskRepository,
        executor,
        retry_policy: RetryPolicy | None = None,
        backoff: ExponentialBackoff | None = None,
    ):
        self.repository = repository
        self.executor = executor

        self.retry_policy = (
            retry_policy
            or RetryPolicy()
        )

        self.backoff = backoff

    def __call__(
        self,
        task: Task,
        worker_pool,
    ) -> TaskExecutionResult:

        task_id = task.task_id

        record = self.repository.get_task(
            task_id
        )

        if record is None:
            return (
                TaskExecutionResult.failure_result(
                    f"Task does not exist: {task_id}"
                )
            )

        current_status = record[
            "status"
        ]

        # ----------------------------------------------------
        # Only runnable states may enter execution.
        # ----------------------------------------------------

        if current_status not in {
            TaskStatus.PENDING.value,
            TaskStatus.RETRYING.value,
        }:
            return (
                TaskExecutionResult.failure_result(
                    f"Task {task_id} is not runnable: "
                    f"{current_status}"
                )
            )

        # ----------------------------------------------------
        # PENDING / RETRYING -> RUNNING
        # ----------------------------------------------------

        if not self.repository.update_status(
            task_id,
            TaskStatus.RUNNING,
        ):
            return (
                TaskExecutionResult.failure_result(
                    f"Failed to transition "
                    f"{task_id} to RUNNING"
                )
            )

        # ----------------------------------------------------
        # Execute business operation
        # ----------------------------------------------------

        try:
            result = self.executor(
                task
            )

        except Exception as exc:
            return self._handle_exception(
                task,
                exc,
            )

        # ----------------------------------------------------
        # Explicit result
        # ----------------------------------------------------

        if result.status == "SUCCESS":
            self.repository.update_status(
                task_id,
                TaskStatus.SUCCESS,
            )

            return (
                TaskExecutionResult.success_result()
            )

        if result.status == "RETRY":
            error = RuntimeError(
                result.error
                or "retry requested"
            )

            return self._handle_exception(
                task,
                error,
            )

        error = RuntimeError(
            result.error
            or "task failed"
        )

        self.repository.update_status(
            task_id,
            TaskStatus.FAILED,
            error=str(error),
        )

        return (
            TaskExecutionResult.failure_result(
                str(error)
            )
        )

    # ========================================================
    # Exception / Retry
    # ========================================================

    def _handle_exception(
        self,
        task: Task,
        error: BaseException,
    ) -> TaskExecutionResult:

        task_id = task.task_id

        record = self.repository.get_task(
            task_id
        )

        if record is None:
            return (
                TaskExecutionResult.failure_result(
                    f"Task does not exist: {task_id}"
                )
            )

        retry_count = int(
            record.get(
                "retry_count",
                0,
            )
        )

        decision = (
            self.retry_policy.should_retry(
                error,
                retry_count,
            )
        )

        if not decision.retry:
            self.repository.update_status(
                task_id,
                TaskStatus.FAILED,
                error=str(error),
            )

            return (
                TaskExecutionResult.failure_result(
                    str(error)
                )
            )

        # ----------------------------------------------------
        # Increment retry counter FIRST.
        # ----------------------------------------------------

        new_retry_count = (
            self.repository.increment_retry(
                task_id,
                error=str(error),
            )
        )

        # ----------------------------------------------------
        # Persist RETRYING.
        # ----------------------------------------------------

        self.repository.update_status(
            task_id,
            TaskStatus.RETRYING,
            error=str(error),
        )

        # ----------------------------------------------------
        # Backoff.
        # ----------------------------------------------------

        if self.backoff is not None:
            delay = self.backoff.delay(
                new_retry_count - 1
            )

            if delay > 0:
                time.sleep(delay)

        return (
            TaskExecutionResult.retry_result(
                str(error)
            )
        )