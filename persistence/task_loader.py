from __future__ import annotations

from task_system import ChapterTask, TaskQueue

from .repository import ChapterRepository
from .task_mapper import chapter_record_to_task


class TaskLoader:
    """
    Load runnable ChapterTask objects into the runtime queue.
    """

    def __init__(
        self,
        chapter_repository: ChapterRepository,
        queue: TaskQueue[ChapterTask],
    ):
        self.chapter_repository = chapter_repository
        self.queue = queue

    def load(self) -> int:
        records = (
            self.chapter_repository.get_runnable()
        )

        loaded = 0

        for record in records:
            chapter_task = chapter_record_to_task(
                record
            )

            self.queue.enqueue(chapter_task)

            loaded += 1

        return loaded