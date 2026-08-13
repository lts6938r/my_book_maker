from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


class SQLiteDatabase:
    """
    SQLite database infrastructure.

    Responsibilities:
        - create/open SQLite database
        - configure SQLite connection
        - initialize schema
        - provide transactional connections

    Every operation gets its own SQLite connection so that
    WorkerPool threads do not share sqlite3.Connection objects.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def initialize(self) -> None:
        """
        Create database directory and initialize schema.
        """
        self.path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with self.connection() as connection:
            self._create_schema(connection)

    @contextmanager
    def connection(
        self,
    ) -> Generator[sqlite3.Connection, None, None]:
        """
        Open an independent SQLite connection.

        Each call creates a new connection.
        """
        connection = sqlite3.connect(
            self.path,
            timeout=30.0,
        )

        try:
            self._configure(connection)

            yield connection

            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

    @staticmethod
    def _configure(
        connection: sqlite3.Connection,
    ) -> None:
        connection.row_factory = sqlite3.Row

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        connection.execute(
            "PRAGMA journal_mode = WAL"
        )

        connection.execute(
            "PRAGMA synchronous = NORMAL"
        )

        connection.execute(
            "PRAGMA busy_timeout = 30000"
        )

    @staticmethod
    def _create_schema(
        connection: sqlite3.Connection,
    ) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,

                total_chapters INTEGER NOT NULL DEFAULT 0,
                completed_chapters INTEGER NOT NULL DEFAULT 0,
                failed_chapters INTEGER NOT NULL DEFAULT 0,

                status TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,

                error TEXT,

                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,

                chapter_ids TEXT
            );


            CREATE TABLE IF NOT EXISTS chapters (
                chapter_id TEXT PRIMARY KEY,

                task_id TEXT NOT NULL,

                chapter_index INTEGER NOT NULL,

                status TEXT NOT NULL,

                retry_count INTEGER NOT NULL DEFAULT 0,

                source_hash TEXT,

                result_path TEXT,

                error TEXT,

                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,

                started_at TEXT,
                finished_at TEXT,

                FOREIGN KEY (task_id)
                    REFERENCES tasks(task_id)
                    ON DELETE CASCADE,

                UNIQUE (
                    task_id,
                    chapter_index
                )
            );


            CREATE TABLE IF NOT EXISTS task_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                task_id TEXT NOT NULL,

                chapter_id TEXT,

                attempt INTEGER NOT NULL,

                worker_id TEXT,

                status TEXT NOT NULL,

                error TEXT,

                started_at TEXT NOT NULL,

                finished_at TEXT,

                FOREIGN KEY (task_id)
                    REFERENCES tasks(task_id)
                    ON DELETE CASCADE,

                FOREIGN KEY (chapter_id)
                    REFERENCES chapters(chapter_id)
                    ON DELETE CASCADE
            );


            CREATE INDEX IF NOT EXISTS idx_tasks_status
                ON tasks(status);


            CREATE INDEX IF NOT EXISTS idx_chapters_task_id
                ON chapters(task_id);


            CREATE INDEX IF NOT EXISTS idx_chapters_status
                ON chapters(status);


            CREATE INDEX IF NOT EXISTS idx_attempts_task_id
                ON task_attempts(task_id);


            CREATE INDEX IF NOT EXISTS idx_attempts_chapter_id
                ON task_attempts(chapter_id);
            """
        )