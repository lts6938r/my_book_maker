"""
Multi-chapter real-API translation test (reliability verification step 1).

Runs the full task_cli chain against real OpenAI-compatible APIs:

    task_cli -> SQLite -> TaskStartup -> TaskQueue -> WorkerPool(2)
        -> ChapterTask -> JSONFileTaskExecutor -> TranslationGateway
        -> OpenaiAPI

Verifies:
- All chapters fully translated with worker_count=2.
- SQLite state consistency: chapters SUCCESS, attempts recorded.
- Parent Task aggregation: SUCCESS with progress 3/3 and failed 0.
- Chapter-level concurrency: at least 2 distinct workers, with
  overlapping chapter execution windows in task_attempts.
"""

from __future__ import annotations

import json
import sqlite3
from argparse import Namespace
from collections import Counter
from datetime import datetime
from pathlib import Path

from task_cli import cmd_translate
from translation.observability import configure_logging

BOOK_NAME = "test_data/multi_chapter.epub"
JSON_DIR = Path("test_data/multi_chapter_json")
DB_PATH = Path("tasks.db")
TASK_ID = "multi_chapter:zh-hans"

EXPECTED_PARAGRAPHS = {
    "chapter_001": 3,
    "chapter_002": 5,
    "chapter_003": 2,
}


def _reset_state() -> None:
    """
    Make the test repeatable.

    The chapter JSON files are regenerated untranslated, and any stale
    task rows for this task_id are deleted (FK cascade removes chapters
    and attempts).
    """
    for chapter_id, count in EXPECTED_PARAGRAPHS.items():
        source = JSON_DIR / f"{chapter_id}.json"
        records = json.loads(
            source.read_text(encoding="utf-8")
        )

        assert len(records) == count, (
            f"{chapter_id}: expected {count} records, "
            f"found {len(records)}"
        )

        for record in records:
            record["translated"] = ""

        source.write_text(
            json.dumps(
                records,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    if DB_PATH.exists():
        connection = sqlite3.connect(DB_PATH)
        try:
            connection.execute(
                "PRAGMA foreign_keys = ON"
            )
            connection.execute(
                "DELETE FROM tasks "
                "WHERE task_id = ?",
                (TASK_ID,),
            )
            connection.commit()
        finally:
            connection.close()


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp)


def test_real_multi_chapter_concurrency():
    """Run 3 chapters / 10 paragraphs with 2 workers against real APIs."""

    _reset_state()

    configure_logging()

    args = Namespace(
        book_name=BOOK_NAME,
        language="zh-hans",
        translate_json_dir=str(JSON_DIR),
        client_config="client_config.json",
        worker_count=2,
        retry_count=2,
        task_timeout=600,
        temperature=0.2,
        context_flag=False,
        context_paragraph_limit=3,
        prompt_arg=None,
    )

    cmd_translate(
        None,
        None,
        None,
        "zh-hans",
        args,
    )

    # =========================================================
    # 1. JSON output: every paragraph translated
    # =========================================================

    total_paragraphs = 0

    for chapter_id, count in EXPECTED_PARAGRAPHS.items():
        path = JSON_DIR / f"{chapter_id}.json"
        records = json.loads(
            path.read_text(encoding="utf-8")
        )

        assert len(records) == count

        for record in records:
            translated = record.get("translated")

            assert isinstance(translated, str) and translated.strip(), (
                f"{chapter_id} paragraph not translated: "
                f"{record.get('original', '')[:40]}"
            )

            assert translated != record["original"]

        total_paragraphs += count

    assert total_paragraphs == 10

    # =========================================================
    # 2. SQLite: parent task aggregation
    # =========================================================

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    try:
        task = connection.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (TASK_ID,),
        ).fetchone()

        assert task is not None, "parent task row missing"

        assert task["status"] == "SUCCESS", (
            f"task status = {task['status']}"
        )

        assert task["total_chapters"] == 3
        assert task["completed_chapters"] == 3
        assert task["failed_chapters"] == 0

        # =====================================================
        # 3. SQLite: chapter state consistency
        # =====================================================

        chapters = connection.execute(
            "SELECT * FROM chapters "
            "WHERE task_id = ? "
            "ORDER BY chapter_index",
            (TASK_ID,),
        ).fetchall()

        assert len(chapters) == 3

        chapter_ids = set()

        for chapter in chapters:
            assert chapter["status"] == "SUCCESS", (
                f"{chapter['chapter_id']} status = "
                f"{chapter['status']}, error = "
                f"{chapter['error']}"
            )

            assert chapter["started_at"] is not None
            assert chapter["finished_at"] is not None

            chapter_ids.add(chapter["chapter_id"])

        assert chapter_ids == set(EXPECTED_PARAGRAPHS)

        # =====================================================
        # 4. Attempts + concurrency evidence
        # =====================================================

        attempts = connection.execute(
            "SELECT * FROM task_attempts "
            "WHERE task_id = ? "
            "ORDER BY started_at",
            (TASK_ID,),
        ).fetchall()

        assert len(attempts) >= 3, "missing attempt rows"

        for attempt in attempts:
            assert attempt["worker_id"], "attempt missing worker_id"
            assert attempt["status"] == "SUCCESS", (
                f"attempt {attempt['id']} status = "
                f"{attempt['status']}, error = "
                f"{attempt['error']}"
            )

        workers = Counter(
            attempt["worker_id"] for attempt in attempts
        )

        print(
            "\n[multi-chapter] worker distribution: "
            f"{dict(workers)}"
        )

        assert len(workers) >= 2, (
            "expected chapters spread across at least 2 workers, "
            f"got {dict(workers)}"
        )

        intervals = sorted(
            (
                _parse(attempt["started_at"]),
                _parse(attempt["finished_at"]),
                attempt["chapter_id"],
                attempt["worker_id"],
            )
            for attempt in attempts
            if attempt["finished_at"] is not None
        )

        overlapping_pairs = []

        for i, first in enumerate(intervals):
            for second in intervals[i + 1:]:
                if second[0] >= first[1]:
                    break

                if first[2] != second[2]:
                    overlapping_pairs.append(
                        (first[2], second[2])
                    )

        for start, finish, chapter_id, worker_id in intervals:
            duration = (finish - start).total_seconds()
            print(
                f"[multi-chapter] {chapter_id} "
                f"(worker={worker_id}) "
                f"took {duration:.2f}s"
            )

        print(
            "[multi-chapter] overlapping chapter pairs: "
            f"{overlapping_pairs}"
        )

        assert overlapping_pairs, (
            "no overlapping chapter execution windows found; "
            "chapters appear to have run sequentially"
        )
    finally:
        connection.close()
