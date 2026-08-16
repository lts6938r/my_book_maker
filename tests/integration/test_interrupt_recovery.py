"""
Process interruption and recovery test (reliability verification step 3).

Simulates a hard crash (os._exit, no cleanup) in a real subprocess
mid-translation, then performs recovery in a fresh run and verifies:

    - chapters completed before the crash are NOT retranslated
      (zero new API calls, JSON byte-identical)
    - the interrupted chapter resumes and completes
    - pending chapters are executed
    - chapter and parent task states converge correctly
    - attempt history reflects reality (the crashed attempt stays
      open, the recovery attempt succeeds)

Book layout (worker_count=1 makes the crash point deterministic):

    chapter_001  3 paragraphs  -> completes + persists, then crash
    chapter_002  5 paragraphs  -> 1 paragraph done in memory, lost
    chapter_003  2 paragraphs  -> never started
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

import task_cli
from task_cli import cmd_translate
from translation.api_key_pool import APIKeyPool
from translation.key_rate_limiter import KeyRateLimiter
from translation.rate_limiter import RateLimiter
from translation.translation_gateway import TranslationGateway

PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parents[2]
)

CRASH_SCRIPT = (
    PROJECT_ROOT
    / "tests"
    / "scripts"
    / "crash_run.py"
)

CLIENT_CONFIG = str(
    PROJECT_ROOT / "client_config.json"
)

CHAPTERS = {
    "chapter_001": [
        "First paragraph of chapter one.",
        "Second paragraph of chapter one.",
        "Third paragraph of chapter one.",
    ],
    "chapter_002": [
        "First paragraph of chapter two.",
        "Second paragraph of chapter two.",
        "Third paragraph of chapter two.",
        "Fourth paragraph of chapter two.",
        "Fifth paragraph of chapter two.",
    ],
    "chapter_003": [
        "First paragraph of chapter three.",
        "Second paragraph of chapter three.",
    ],
}

CRASH_AT = 5  # exit before serving call 5 (chapter_002 paragraph 2)


# ============================================================
# Helpers
# ============================================================


def write_chapters(
    tmp_path: Path,
) -> Path:
    json_dir = tmp_path / "interrupt_json"
    json_dir.mkdir(parents=True, exist_ok=True)

    for chapter_id, paragraphs in CHAPTERS.items():
        path = json_dir / f"{chapter_id}.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "original": text,
                        "translated": "",
                    }
                    for text in paragraphs
                ],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return json_dir


def read_call_log(
    path: Path,
) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    return [
        json.loads(line)
        for line in path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def fetch_rows(
    tmp_path: Path,
    sql: str,
    params: tuple = (),
) -> list[dict[str, Any]]:
    connection = sqlite3.connect(
        tmp_path / "tasks.db"
    )
    connection.row_factory = sqlite3.Row

    try:
        return [
            dict(row)
            for row in connection.execute(
                sql,
                params,
            )
        ]
    finally:
        connection.close()


def read_chapter_text(
    json_dir: Path,
    chapter_id: str,
) -> str:
    return (
        json_dir / f"{chapter_id}.json"
    ).read_text(encoding="utf-8")


# ============================================================
# Recovery run (in-process, healthy fake API)
# ============================================================


class RecordingTranslator:
    """Healthy fake API that records every call to a log file."""

    def __init__(self, call_log: Path) -> None:
        self.call_log = call_log

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        with self.call_log.open(
            "a",
            encoding="utf-8",
        ) as file:
            file.write(
                json.dumps(
                    {
                        "chapter_id": kwargs.get(
                            "chapter_id"
                        ),
                        "worker_id": kwargs.get(
                            "worker_id"
                        ),
                        "text": text[:40],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

        return f"[{language}] {text}"


# ============================================================
# Test
# ============================================================


def test_crash_and_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    json_dir = write_chapters(tmp_path)

    crash_log = tmp_path / "crash_calls.jsonl"
    recovery_log = tmp_path / "recovery_calls.jsonl"

    # =====================================================
    # 1. Crash run (real subprocess, os._exit mid-run)
    # =====================================================

    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    result = subprocess.run(
        [
            sys.executable,
            str(CRASH_SCRIPT),
            str(json_dir),
            str(crash_log),
            str(CRASH_AT),
            "1",  # worker_count=1 -> deterministic call order
            CLIENT_CONFIG,
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 70, (
        "crash subprocess should die with the simulated crash "
        f"exit code, got {result.returncode}\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )

    # =====================================================
    # 2. State right after the crash
    # =====================================================

    crash_calls = read_call_log(crash_log)

    assert len(crash_calls) == CRASH_AT - 1

    crash_per_chapter = Counter(
        call["chapter_id"] for call in crash_calls
    )

    assert crash_per_chapter == {
        "chapter_001": 3,
        "chapter_002": 1,
    }

    chapters_after_crash = {
        row["chapter_id"]: row
        for row in fetch_rows(
            tmp_path,
            "SELECT * FROM chapters",
        )
    }

    assert (
        chapters_after_crash["chapter_001"][
            "status"
        ]
        == "SUCCESS"
    )
    assert (
        chapters_after_crash["chapter_002"][
            "status"
        ]
        == "RUNNING"
    )
    assert (
        chapters_after_crash["chapter_003"][
            "status"
        ]
        == "PENDING"
    )

    task_after_crash = fetch_rows(
        tmp_path,
        "SELECT * FROM tasks",
    )[0]

    assert task_after_crash["status"] == "RUNNING"
    assert (
        task_after_crash["completed_chapters"] == 1
    )

    # chapter_001 fully translated on disk; the interrupted
    # chapter has nothing persisted.
    chapter_001_snapshot = read_chapter_text(
        json_dir,
        "chapter_001",
    )

    records_001 = json.loads(chapter_001_snapshot)
    assert all(
        record["translated"].strip()
        for record in records_001
    )

    records_002 = json.loads(
        read_chapter_text(json_dir, "chapter_002")
    )
    assert all(
        not record["translated"].strip()
        for record in records_002
    )

    # =====================================================
    # 3. Recovery run (fresh process state, healthy API)
    # =====================================================

    def fake_build_gateway(**kwargs: Any):
        return TranslationGateway(
            translator=RecordingTranslator(
                recovery_log
            ),
            api_key_pool=APIKeyPool(
                configs=[
                    {
                        "key_id": "key-1",
                        "api_key": "key-1-value",
                    },
                ]
            ),
            rate_limiter=RateLimiter(
                max_concurrent=2,
                max_requests=1000,
                per_seconds=1.0,
            ),
            key_rate_limiter=KeyRateLimiter(
                max_concurrent_per_key=2,
                max_requests_per_key=1000,
                per_seconds_per_key=1.0,
            ),
            max_retries=0,
            backoff_base=0.01,
            backoff_max=0.02,
            cooldown_seconds=0.05,
        )

    monkeypatch.setattr(
        task_cli,
        "build_translation_gateway",
        fake_build_gateway,
    )

    monkeypatch.chdir(tmp_path)

    args = Namespace(
        book_name="interrupt_book.epub",
        language="zh-hans",
        translate_json_dir=str(json_dir),
        client_config=CLIENT_CONFIG,
        worker_count=2,
        retry_count=2,
        task_timeout=120,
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

    # =====================================================
    # 4. Recovery invariants
    # =====================================================

    recovery_calls = read_call_log(recovery_log)

    recovery_per_chapter = Counter(
        call["chapter_id"]
        for call in recovery_calls
    )

    # Persisted chapters are never retranslated; the interrupted
    # chapter restarts from its persisted state (all 5 paragraphs,
    # by design - persistence is chapter-granular); the pending
    # chapter runs for the first time.
    assert recovery_per_chapter == {
        "chapter_002": 5,
        "chapter_003": 2,
    }

    # The completed chapter's JSON is byte-identical.
    assert (
        read_chapter_text(json_dir, "chapter_001")
        == chapter_001_snapshot
    )

    # Everything translated now.
    for chapter_id in CHAPTERS:
        records = json.loads(
            read_chapter_text(json_dir, chapter_id)
        )

        assert all(
            record["translated"].strip()
            for record in records
        )

    # =====================================================
    # 5. Final persisted state
    # =====================================================

    chapters_final = {
        row["chapter_id"]: row
        for row in fetch_rows(
            tmp_path,
            "SELECT * FROM chapters",
        )
    }

    for chapter_id in CHAPTERS:
        assert (
            chapters_final[chapter_id]["status"]
            == "SUCCESS"
        ), chapter_id

    task_final = fetch_rows(
        tmp_path,
        "SELECT * FROM tasks",
    )[0]

    assert task_final["status"] == "SUCCESS"
    assert task_final["completed_chapters"] == 3
    assert task_final["failed_chapters"] == 0

    attempts = fetch_rows(
        tmp_path,
        "SELECT * FROM task_attempts "
        "ORDER BY id",
    )

    by_chapter: dict[str, list[dict[str, Any]]] = {}

    for attempt in attempts:
        by_chapter.setdefault(
            attempt["chapter_id"],
            [],
        ).append(attempt)

    # chapter_001: single attempt, succeeded before the crash.
    assert len(by_chapter["chapter_001"]) == 1
    assert (
        by_chapter["chapter_001"][0]["status"]
        == "SUCCESS"
    )

    # chapter_002: the crashed attempt is closed as INTERRUPTED by
    # startup recovery (no fabricated success/failure), and the
    # recovery attempt succeeds.
    chapter_002_attempts = by_chapter["chapter_002"]

    assert len(chapter_002_attempts) == 2
    assert (
        chapter_002_attempts[0]["status"]
        == "INTERRUPTED"
    )
    assert (
        chapter_002_attempts[0]["finished_at"]
        is not None
    )
    assert (
        chapter_002_attempts[1]["status"]
        == "SUCCESS"
    )

    # chapter_003: single attempt in the recovery run.
    assert len(by_chapter["chapter_003"]) == 1
    assert (
        by_chapter["chapter_003"][0]["status"]
        == "SUCCESS"
    )
