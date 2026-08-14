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
        - provide independent transactional connections

    Runtime model:

        Task
        |
        +-- ChapterTask
        +-- ChapterTask
        +-- ChapterTask

    ChapterTask is identified by:

        (task_id, chapter_id)

    WorkerPool workers never share sqlite3.Connection objects.
    Every repository operation obtains its own connection.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    # =========================================================
    # Initialization
    # =========================================================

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

    # =========================================================
    # Connections
    # =========================================================

    @contextmanager
    def connection(
        self,
    ) -> Generator[sqlite3.Connection, None, None]:
        """
        Open an independent transactional SQLite connection.

        A new connection is created for every repository operation.
        This is required because WorkerPool workers run concurrently.
        """
        connection = sqlite3.connect(
            self.path,
            timeout=30.0,
            isolation_level="DEFERRED",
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

    # =========================================================
    # SQLite configuration
    # =========================================================

    @staticmethod
    def _configure(
        connection: sqlite3.Connection,
    ) -> None:
        connection.row_factory = sqlite3.Row

        # Foreign-key enforcement must be enabled per connection.
        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        # WAL allows concurrent readers while a worker writes.
        connection.execute(
            "PRAGMA journal_mode = WAL"
        )

        # NORMAL is appropriate for this task ledger while retaining
        # reasonable durability.
        connection.execute(
            "PRAGMA synchronous = NORMAL"
        )

        # Wait for another worker's short transaction instead of
        # immediately raising "database is locked".
        connection.execute(
            "PRAGMA busy_timeout = 30000"
        )

    # =========================================================
    # Schema
    # =========================================================

    @staticmethod
    def _create_schema(
        connection: sqlite3.Connection,
    ) -> None:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;


            -- =================================================
            -- Parent Task
            -- =================================================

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

                -- JSON representation of chapter ids is retained
                -- only as compatibility metadata. The canonical
                -- chapter relation is the chapters table.
                chapter_ids TEXT
            );


            -- =================================================
            -- Runtime execution unit
            --
            -- ChapterTask is uniquely identified by:
            --
            --     (task_id, chapter_id)
            --
            -- It must NOT be globally identified by chapter_id.
            -- =================================================

            CREATE TABLE IF NOT EXISTS chapters (
                task_id TEXT NOT NULL,

                chapter_id TEXT NOT NULL,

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

                PRIMARY KEY (
                    task_id,
                    chapter_id
                ),

                UNIQUE (
                    task_id,
                    chapter_index
                ),

                FOREIGN KEY (task_id)
                    REFERENCES tasks(task_id)
                    ON DELETE CASCADE
            );


            -- =================================================
            -- Execution attempts
            --
            -- One row represents one actual WorkerPool attempt.
            -- =================================================

            CREATE TABLE IF NOT EXISTS task_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                task_id TEXT NOT NULL,

                chapter_id TEXT NOT NULL,

                attempt INTEGER NOT NULL,

                worker_id TEXT,

                status TEXT NOT NULL,

                error TEXT,

                started_at TEXT NOT NULL,

                finished_at TEXT,

                FOREIGN KEY (
                    task_id,
                    chapter_id
                )
                    REFERENCES chapters(
                        task_id,
                        chapter_id
                    )
                    ON DELETE CASCADE
            );


            -- =================================================
            -- Parent task indexes
            -- =================================================

            CREATE INDEX IF NOT EXISTS idx_tasks_status
                ON tasks(status);


            -- =================================================
            -- Chapter indexes
            -- =================================================

            CREATE INDEX IF NOT EXISTS idx_chapters_task_id
                ON chapters(task_id);


            CREATE INDEX IF NOT EXISTS idx_chapters_status
                ON chapters(status);


            CREATE INDEX IF NOT EXISTS idx_chapters_task_status
                ON chapters(task_id, status);


            -- =================================================
            -- Attempt indexes
            -- =================================================

            CREATE INDEX IF NOT EXISTS idx_attempts_task_id
                ON task_attempts(task_id);


            CREATE INDEX IF NOT EXISTS idx_attempts_chapter
                ON task_attempts(
                    task_id,
                    chapter_id
                );


            CREATE INDEX IF NOT EXISTS idx_attempts_status
                ON task_attempts(status);
            """
        )