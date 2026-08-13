

import sqlite3

from persistence.database import SQLiteDatabase
from persistence.repository import AttemptRepository, ChapterRepository, TaskRepository


def test_task_repository_lifecycle(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    repository = TaskRepository(database)

    repository.create(
        task_id="task-1",
    )

    task = repository.get("task-1")

    assert task is not None
    assert task["task_id"] == "task-1"
    assert task["status"] == "PENDING"
    assert task["retry_count"] == 0

    changed = repository.transition(
        task_id="task-1",
        from_status="PENDING",
        to_status="RUNNING",
    )

    assert changed is True

    task = repository.get("task-1")

    assert task["status"] == "RUNNING"
    assert task["started_at"] is not None

    changed = repository.transition(
        task_id="task-1",
        from_status="RUNNING",
        to_status="SUCCESS",
    )

    assert changed is True

    task = repository.get("task-1")

    assert task["status"] == "SUCCESS"
    assert task["finished_at"] is not None

def test_transition_requires_expected_current_state(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    repository = TaskRepository(database)

    repository.create(
        task_id="task-1",
    )

    assert repository.transition(
        task_id="task-1",
        from_status="RUNNING",
        to_status="SUCCESS",
    ) is False

    task = repository.get("task-1")

    assert task["status"] == "PENDING"


import pytest


def test_chapter_unique_per_task(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    task_repository = TaskRepository(database)
    chapter_repository = ChapterRepository(database)

    task_repository.create(
        task_id="task-1",
    )

    chapter_repository.create(
        chapter_id="chapter-1",
        task_id="task-1",
        chapter_index=1,
    )

    with pytest.raises(sqlite3.IntegrityError):
        chapter_repository.create(
            chapter_id="chapter-2",
            task_id="task-1",
            chapter_index=1,
        )


def test_attempt_repository(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    task_repository = TaskRepository(database)
    chapter_repository = ChapterRepository(database)
    attempt_repository = AttemptRepository(database)

    task_repository.create(
        task_id="task-1",
    )

    chapter_repository.create(
        chapter_id="chapter-1",
        task_id="task-1",
        chapter_index=1,
    )

    attempt_id = attempt_repository.start(
        task_id="task-1",
        chapter_id="chapter-1",
        attempt=1,
        worker_id="WorkerPool-0",
    )

    attempt_repository.finish(
        attempt_id=attempt_id,
        status="FAILED",
        error="HTTP 429",
    )

    attempts = attempt_repository.get_for_chapter(
        "chapter-1",
    )

    assert len(attempts) == 1
    assert attempts[0]["attempt"] == 1
    assert attempts[0]["status"] == "FAILED"
    assert attempts[0]["error"] == "HTTP 429"
    assert attempts[0]["finished_at"] is not None