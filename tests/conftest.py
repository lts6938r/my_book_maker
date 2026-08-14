from __future__ import annotations

import pytest

from persistence.database import SQLiteDatabase
from persistence.repository import (
    AttemptRepository,
    ChapterRepository,
    TaskRepository,
)
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskQueue,
    TaskStatus,
)


@pytest.fixture
def database(tmp_path):
    """
    Create an isolated SQLite database for one test.
    """
    database = SQLiteDatabase(
        tmp_path / "test.db"
    )

    database.initialize()

    return database


@pytest.fixture
def repositories(database):
    """
    Provide all persistence repositories sharing
    the same SQLite database.
    """
    return {
        "database": database,
        "task": TaskRepository(database),
        "chapter": ChapterRepository(database),
        "attempt": AttemptRepository(database),
        "queue": TaskQueue(),
    }


@pytest.fixture
def create_task():
    """
    Factory for creating a Task compatible with the current runtime model.

    Chapter identity is persisted through the chapter table, not Task.
    """

    def _create_task(
        *,
        task_id: str = "task-1",
        book_id: str = "book-1",
        total_chapters: int = 1,
        completed_chapters: int = 0,
        failed_chapters: int = 0,
        status=None,
        error: str | None = None,
    ) -> Task:

        kwargs = {
            "task_id": task_id,
            "book_id": book_id,
            "total_chapters": total_chapters,
            "completed_chapters": completed_chapters,
            "failed_chapters": failed_chapters,
            "error": error,
        }

        if status is not None:
            kwargs["status"] = (
                TaskStatus(status)
                if isinstance(status, str)
                else status
            )

        return Task(**kwargs)

    return _create_task


@pytest.fixture
def create_chapter_task():
    """
    Factory for creating a ChapterTask compatible with the current model.
    """

    def _create_chapter_task(
        *,
        task_id: str = "task-1",
        chapter_id: str = "chapter-1",
        status=None,
        retry_count: int = 0,
        error: str | None = None,
    ) -> ChapterTask:

        kwargs = {
            "task_id": task_id,
            "chapter_id": chapter_id,
            "retry_count": retry_count,
            "error": error,
        }

        if status is not None:
            kwargs["status"] = (
                ChapterTaskStatus(status)
                if isinstance(status, str)
                else status
            )

        return ChapterTask(**kwargs)

    return _create_chapter_task
