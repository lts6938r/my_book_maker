from __future__ import annotations

from persistence.repository import ChapterRepository
from persistence.task_loader import TaskLoader


def test_loader_loads_only_runnable_chapters(
    repositories,
    create_task,
    create_chapter_task,
):
    task_repository = repositories["task"]
    chapter_repository: ChapterRepository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
        )
    )

    for chapter_index, (chapter_id, status) in enumerate(
        (
            ("pending", "PENDING"),
            ("retrying", "RETRYING"),
            ("success", "SUCCESS"),
            ("failed", "FAILED"),
        )
    ):
        chapter_repository.create(
            create_chapter_task(
                task_id="task-1",
                chapter_id=chapter_id,
                status=status,
            ),
            chapter_index=chapter_index,
        )

    queue = repositories["queue"]

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    loaded = loader.load()

    assert loaded == 2


def test_loader_preserves_chapter_identity(
    repositories,
    create_task,
    create_chapter_task,
):
    task_repository = repositories["task"]
    chapter_repository = repositories["chapter"]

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

    loader = TaskLoader(
        chapter_repository=chapter_repository,
        queue=queue,
    )

    assert loader.load() == 1

    loaded = queue.dequeue()

    assert loaded.task_id == "task-1"
    assert loaded.chapter_id == "chapter-1"
