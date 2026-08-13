from __future__ import annotations

from .repository import TaskRepository


class TaskRecovery:
    """
    Recover interrupted persisted tasks.

    Recovery rule:

        RUNNING -> RETRYING
    """

    def __init__(
        self,
        repository: TaskRepository,
    ):
        self.repository = repository

    def recover(
        self,
        task_ids: list[str] | None = None,
    ) -> int:
        return (
            self.repository
            .recover_interrupted_chapter_tasks(
                task_ids=task_ids
            )
        )