from __future__ import annotations

from persistence.recovery import TaskRecovery
from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from task_system import (
    ChapterTaskStatus,
    TaskStatus,
)


def test_recovery_moves_running_task_to_retrying(
    repositories,
    create_task,
):
    task_repository: TaskRepository = repositories["task"]
    chapter_repository: ChapterRepository = repositories["chapter"]

    task_repository.save_task(
        create_task(
            task_id="task-1",
            status=TaskStatus.RUNNING,
        )
    )

    recovery = TaskRecovery(
        repository=task_repository,
        chapter_repository=chapter_repository,
    )

    recovered = recovery.recover()

    assert recovered == 1

    record = task_repository.get("task-1")

    assert record["status"] == "RETRYING"


def test_recovery_moves_running_chapter_to_retrying(
    repositories,
    create_task,
    create_chapter_task,
):
    task_repository: TaskRepository = repositories["task"]
    chapter_repository: ChapterRepository = repositories["chapter"]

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

    recovery = TaskRecovery(
        repository=task_repository,
        chapter_repository=chapter_repository,
    )

    recovered = recovery.recover()

    assert recovered == 1

    record = chapter_repository.get(
        "chapter-1"
    )

    assert record["status"] == "RETRYING"


def test_recovery_does_not_modify_terminal_tasks(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    for status in (
        TaskStatus.SUCCESS,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    ):
        task_id = f"task-{status.value}"

        repository.save_task(
            create_task(
                task_id=task_id,
                status=status,
            )
        )

    recovery = TaskRecovery(
        repository=repository,
        chapter_repository=repositories["chapter"],
    )

    recovery.recover()

    for status in (
        TaskStatus.SUCCESS,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    ):
        record = repository.get(
            f"task-{status.value}"
        )

        assert record["status"] == status.value


def test_recovery_is_idempotent(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    repository.save_task(
        create_task(
            task_id="task-1",
            status=TaskStatus.RUNNING,
        )
    )

    recovery = TaskRecovery(
        repository=repository,
        chapter_repository=repositories["chapter"],
    )

    assert recovery.recover() == 1
    assert recovery.recover() == 0

    record = repository.get("task-1")

    assert record["status"] == "RETRYING"