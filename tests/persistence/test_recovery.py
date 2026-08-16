from __future__ import annotations

from persistence.recovery import TaskRecovery
from persistence.repository import (
    AttemptRepository,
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
        "task-1",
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

def test_recovery_closes_stale_attempts(
    repositories,
    create_task,
    create_chapter_task,
):
    """
    Attempts left RUNNING by a dead process must be closed as
    INTERRUPTED during startup recovery; finished attempts keep
    their recorded outcome.
    """
    task_repository: TaskRepository = repositories["task"]
    chapter_repository: ChapterRepository = repositories["chapter"]

    task_repository.save_task(
        create_task(task_id="task-1")
    )

    chapter_repository.create(
        create_chapter_task(
            task_id="task-1",
            chapter_id="chapter-1",
            status=ChapterTaskStatus.RUNNING,
        ),
        chapter_index=0,
    )

    stale_id = chapter_repository.create_attempt(
        task_id="task-1",
        chapter_id="chapter-1",
        attempt=1,
        worker_id="worker-dead",
        status="RUNNING",
    )

    finished_id = chapter_repository.create_attempt(
        task_id="task-1",
        chapter_id="chapter-1",
        attempt=2,
        worker_id="worker-alive",
        status="RUNNING",
    )

    chapter_repository.finish_attempt(
        finished_id,
        status="SUCCESS",
    )

    recovery = TaskRecovery(
        repository=task_repository,
        chapter_repository=chapter_repository,
    )

    recovery.recover()

    attempts = repositories[
        "attempt"
    ].get_for_chapter("chapter-1")

    by_id = {
        attempt["id"]: attempt
        for attempt in attempts
    }

    stale = by_id[stale_id]
    finished = by_id[finished_id]

    assert stale["status"] == "INTERRUPTED"
    assert stale["finished_at"] is not None
    assert stale["error"] == (
        "interrupted by process restart"
    )

    assert finished["status"] == "SUCCESS"

    # Idempotent: nothing left open, second recovery is a no-op.
    assert (
        chapter_repository.interrupt_stale_attempts()
        == 0
    )
