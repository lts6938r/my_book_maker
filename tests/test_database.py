from persistence.database import SQLiteDatabase


def test_database_initializes(tmp_path):
    database_path = tmp_path / "worker_pool.db"

    database = SQLiteDatabase(database_path)

    database.initialize()

    assert database_path.exists()

    with database.connection() as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            )
        }

    assert "tasks" in tables
    assert "chapters" in tables
    assert "task_attempts" in tables


def test_chapter_is_unique_per_task(tmp_path):
    database = SQLiteDatabase(
        tmp_path / "worker_pool.db"
    )

    database.initialize()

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
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "task-1",
                "book-1",
                "PENDING",
                "2026-08-13T00:00:00+00:00",
                "2026-08-13T00:00:00+00:00",
            ),
        )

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
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "chapter-1",
                "task-1",
                1,
                "PENDING",
                "2026-08-13T00:00:00+00:00",
                "2026-08-13T00:00:00+00:00",
            ),
        )