from __future__ import annotations

import time

from persistence.recovery import TaskRecovery
from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from persistence.task_loader import TaskLoader
from task_system import (
    ChapterTaskStatus,
)


def wait_until(
    predicate,
    timeout=2.0,
):
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(0.01)

    return False


def test_running_chapter_is_recovered_and_executed(
    repositories,
    create_task,
    create_chapter_task,
):
    task_repository: TaskRepository = (
        repositories["task"]
    )

    chapter_repository: ChapterRepository = (
        repositories["chapter"]
    )

    task_repository.save_task(
        create_task(
            task_id="task-1",
        )
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
            status=ChapterTaskStatus.RUNNING,
        )
    )

    # -----------------------------------------------------
    # Simulate application restart
    # -----------------------------------------------------

    recovery = TaskRecovery(
        repository=task_repository,
        chapter_repository=chapter_repository,
    )

    assert recovery.recover() == 1

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record["status"] == "RETRYING"

    # -----------------------------------------------------
    # Startup loader
    # -----------------------------------------------------

    queue = repositories["queue"]

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    assert loader.load() == 1

    chapter = queue.dequeue()

    assert chapter is not None

    assert chapter.chapter_id == (
        "chapter-1"
    )

    queue.task_done()