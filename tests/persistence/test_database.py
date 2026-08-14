from __future__ import annotations

import sqlite3

from persistence.database import SQLiteDatabase


def test_initialize_creates_database_and_schema(tmp_path):
    db_path = tmp_path / "data" / "tasks.db"

    database = SQLiteDatabase(db_path)

    database.initialize()

    assert db_path.exists()

    with database.connection() as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            ).fetchall()
        }

    assert "tasks" in tables
    assert "chapters" in tables
    assert "task_attempts" in tables


def test_connection_uses_row_factory(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT 1 AS value
            """
        ).fetchone()

    assert row["value"] == 1


def test_foreign_keys_are_enabled(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    with database.connection() as connection:
        result = connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()

    assert result[0] == 1


def test_schema_contains_expected_indexes(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    with database.connection() as connection:
        indexes = {
            row["name"]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'index'
                """
            ).fetchall()
        }

    expected_indexes = {
        "idx_tasks_status",
        "idx_chapters_task_id",
        "idx_chapters_status",
        "idx_attempts_task_id",
        "idx_attempts_chapter",
    }

    assert expected_indexes <= indexes
    
def test_connection_rolls_back_on_exception(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    try:
        with database.connection() as connection:
            connection.execute(
                """
                INSERT INTO tasks (
                    task_id,
                    book_id,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (
                    'rollback-task',
                    'book',
                    'PENDING',
                    'now',
                    'now'
                )
                """
            )

            raise RuntimeError("force rollback")

    except RuntimeError:
        pass

    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM tasks
            WHERE task_id = ?
            """,
            ("rollback-task",),
        ).fetchone()

    assert row is None


def test_foreign_key_prevents_orphan_chapter(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "tasks.db"
    )

    database.initialize()

    with database.connection() as connection:
        try:
            connection.execute(
                """
                INSERT INTO chapters (
                    chapter_id,
                    task_id,
                    chapter_index,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (
                    'chapter-1',
                    'missing-task',
                    0,
                    'PENDING',
                    'now',
                    'now'
                )
                """
            )
        except sqlite3.IntegrityError:
            return

    raise AssertionError(
        "Expected foreign-key constraint to reject orphan chapter"
    )