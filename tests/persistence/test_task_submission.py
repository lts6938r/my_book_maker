from __future__ import annotations

from persistence.task_submission import TaskSubmitter


def test_submission_persists_task(
    repositories,
    create_task,
):
    repository = repositories["task"]

    task = create_task(
        task_id="task-1",
    )

    submitter = TaskSubmitter(
        repository=repository,
    )

    assert submitter.submit(task)

    record = repository.get(
        "task-1"
    )

    assert record is not None


def test_duplicate_submission_is_idempotent(
    repositories,
    create_task,
):
    repository = repositories["task"]

    task = create_task(
        task_id="task-1",
    )

    repository.save_task(task)

    submitter = TaskSubmitter(
        repository=repository,
    )

    assert not submitter.submit(task)

