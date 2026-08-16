from __future__ import annotations

from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from task_system import (
    ChapterTaskStatus,
    TaskStatus,
)


def test_task_create_is_idempotent(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    task = create_task(
        task_id="task-1",
    )

    assert repository.save_task(task)
    assert not repository.save_task(task)


def test_get_task_returns_persisted_record(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    task = create_task(
        task_id="task-1",
    )

    repository.save_task(task)

    record = repository.get_task("task-1")

    assert record is not None
    assert record["task_id"] == "task-1"


def test_get_by_status(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    repository.save_task(
        create_task(
            task_id="pending",
            status=TaskStatus.PENDING,
        )
    )

    repository.save_task(
        create_task(
            task_id="running",
            status=TaskStatus.RUNNING,
        )
    )

    result = repository.get_by_status(
        "PENDING"
    )

    assert len(result) == 1
    assert result[0]["task_id"] == "pending"


def test_transition_is_compare_and_set(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    repository.save_task(
        create_task(
            task_id="task-1",
            status=TaskStatus.PENDING,
        )
    )

    assert repository.transition(
        "task-1",
        "PENDING",
        "RUNNING",
    )

    assert not repository.transition(
        "task-1",
        "PENDING",
        "RUNNING",
    )

    record = repository.get("task-1")

    assert record["status"] == "RUNNING"


def test_transition_sets_finished_at(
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

    assert repository.transition(
        "task-1",
        "RUNNING",
        "SUCCESS",
    )

    record = repository.get("task-1")

    assert record["status"] == "SUCCESS"
    assert record["finished_at"] is not None


def test_increment_retry(
    repositories,
    create_task,
):
    repository: TaskRepository = repositories["task"]

    repository.save_task(
        create_task(
            task_id="task-1",
        )
    )

    assert repository.increment_retry(
        "task-1"
    ) == 1

    assert repository.increment_retry(
        "task-1"
    ) == 2


def test_increment_retry_missing_task_raises(
    repositories,
):
    repository: TaskRepository = repositories["task"]

    try:
        repository.increment_retry(
            "missing-task"
        )
    except KeyError:
        return

    raise AssertionError(
        "Expected KeyError"
    )


def test_chapter_create_requires_parent(
    repositories,
    create_chapter_task,
):
    repository: ChapterRepository = repositories["chapter"]

    chapter = create_chapter_task(
        task_id="missing-task",
        chapter_id="chapter-1",
    )

    try:
        repository.create(chapter)
    except Exception as exc:
        assert "FOREIGN KEY" in str(exc).upper()
        return

    raise AssertionError(
        "Expected foreign-key violation"
    )


def test_chapter_create_and_get(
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

    chapter = create_chapter_task(
        task_id="task-1",
        chapter_id="chapter-1",
    )

    assert chapter_repository.create(
        chapter,
        chapter_index=0,
    )

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record is not None
    assert record["task_id"] == "task-1"


def test_chapter_status_update(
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
        )
    )

    assert chapter_repository.update_status(
        "task-1",
        "chapter-1",
        ChapterTaskStatus.RUNNING,
    )

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record["status"] == "RUNNING"
    assert record["started_at"] is not None


def test_chapter_success_sets_finished_at(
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
        )
    )

    chapter_repository.update_status(
        "task-1",
        "chapter-1",
        ChapterTaskStatus.SUCCESS,
    )

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record["status"] == "SUCCESS"
    assert record["finished_at"] is not None


def test_chapter_retry_count_is_independent_of_status(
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
        )
    )

    chapter_repository.update_status(
        "task-1",
        "chapter-1",
        ChapterTaskStatus.FAILED,
    )

    retry_count = chapter_repository.increment_retry(
        "task-1",
        "chapter-1"
    )

    assert retry_count == 1

    record = chapter_repository.get(
        "task-1",
        "chapter-1"
    )

    assert record["status"] == "FAILED"
    assert record["retry_count"] == 1