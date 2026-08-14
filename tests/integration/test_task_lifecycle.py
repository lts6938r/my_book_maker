from __future__ import annotations

import time

from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from task_system import (
    ChapterTaskStatus,
    TaskEngine,
    TaskExecutionResult,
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


def test_chapter_full_success_lifecycle(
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
        )
    )

    queue = repositories["queue"]

    def handler(
        chapter_task,
        worker_pool,
        worker_id,
    ):
        return TaskExecutionResult.success_result(
            "/tmp/chapter-1.txt"
        )

    engine = TaskEngine(
        queue,
        handler=handler,
        worker_count=1,
    )

    engine.start()

    chapter = create_chapter_task(
        task_id="task-1",
        chapter_id="chapter-1",
    )

    chapter.mark_running()

    engine.submit(chapter)

    assert wait_until(
        lambda: chapter.status
        == ChapterTaskStatus.SUCCESS
    )

    engine.shutdown()

    assert chapter.status == (
        ChapterTaskStatus.SUCCESS
    )

    assert chapter.result_path == (
        "/tmp/chapter-1.txt"
    )