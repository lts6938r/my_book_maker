"""
API failure / 429 fault-injection tests (reliability verification step 2).

Runs the real full chain

    task_cli.cmd_translate
        -> SQLite / TaskStartup / TaskQueue
        -> WorkerPool
        -> JSONFileTaskExecutor
        -> REAL TranslationGateway
        -> scripted fault-injecting translator (fake API boundary)

so that the reliability layers can be observed together:

    - Gateway key cooldown + multi-key failover on 429
    - Gateway retry/backoff exhaustion handing over to
      WorkerPool chapter retry (no double retry)
    - Permanent failure consuming exactly the configured retry
      budget, then converging to FAILED with correct aggregation

Only the outermost API boundary (translator.translate) is faked;
the real TranslationGateway, repositories, queue, WorkerPool and
executor all run for real.
"""

from __future__ import annotations

import json
import sqlite3
import time
from argparse import Namespace
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

import task_cli
from task_cli import cmd_translate
from translation.api_key_pool import APIKeyPool
from translation.exceptions import (
    TranslationRateLimitError,
    TranslationServerError,
)
from translation.key_rate_limiter import KeyRateLimiter
from translation.rate_limiter import RateLimiter
from translation.translation_gateway import TranslationGateway

PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parents[2]
)

CLIENT_CONFIG = str(
    PROJECT_ROOT / "client_config.json"
)

KEY_BAD = "bad-key-value"
KEY_GOOD = "good-key-value"


# ============================================================
# Scripted translators (fake API boundary)
# ============================================================


class RateLimitOnBadKeyTranslator:
    """
    Simulate a provider that answers 429 for one key.

    Every call through KEY_BAD raises TranslationRateLimitError.
    Calls through KEY_GOOD succeed.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        self.calls.append(
            {
                "api_key": api_key,
                "chapter_id": kwargs.get(
                    "chapter_id"
                ),
            }
        )

        if api_key == KEY_BAD:
            raise TranslationRateLimitError(
                "Error code: 429"
            )

        return f"[{language}] {text}"


class ChapterScopedServerErrorsTranslator:
    """
    Simulate transient 5xx errors scoped to one chapter.

    The first ``fail_budget`` calls for the target chapter raise
    TranslationServerError; everything afterwards succeeds.  With a
    gateway retry budget smaller than ``fail_budget`` this forces one
    paragraph call to fail through the gateway, so the chapter must be
    retried by WorkerPool and succeed on the next chapter attempt.
    """

    def __init__(
        self,
        target_chapter_id: str,
        fail_budget: int,
    ) -> None:
        self.target_chapter_id = target_chapter_id
        self.fail_budget = fail_budget
        self.target_calls = 0
        self.calls: list[dict[str, Any]] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        chapter_id = kwargs.get("chapter_id")

        self.calls.append(
            {
                "api_key": api_key,
                "chapter_id": chapter_id,
            }
        )

        if chapter_id == self.target_chapter_id:
            self.target_calls += 1

            if self.target_calls <= self.fail_budget:
                raise TranslationServerError(
                    "simulated server error"
                )

        return f"[{language}] {text}"


class PermanentChapterFailureTranslator:
    """
    Simulate a chapter whose paragraphs always fail with 5xx.
    """

    def __init__(
        self,
        target_chapter_id: str,
    ) -> None:
        self.target_chapter_id = target_chapter_id
        self.target_calls = 0
        self.calls: list[dict[str, Any]] = []

    def translate(
        self,
        text: str,
        language: str,
        *,
        api_key: str,
        **kwargs: Any,
    ) -> str:
        chapter_id = kwargs.get("chapter_id")

        self.calls.append(
            {
                "api_key": api_key,
                "chapter_id": chapter_id,
            }
        )

        if chapter_id == self.target_chapter_id:
            self.target_calls += 1

            raise TranslationServerError(
                "simulated permanent server error"
            )

        return f"[{language}] {text}"


# ============================================================
# Test harness
# ============================================================


def write_chapters(
    root: Path,
    chapters: dict[str, list[str]],
) -> Path:
    json_dir = root / "fault_json"
    json_dir.mkdir(parents=True, exist_ok=True)

    for chapter_id, paragraphs in chapters.items():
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


def run_translate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    book_name: str,
    json_dir: Path,
    translator: Any,
    worker_count: int,
    retry_count: int,
    gateway_retries: int,
    cooldown_seconds: float,
) -> APIKeyPool:
    """
    Run cmd_translate with the real TranslationGateway wrapped
    around ``translator`` and return the key pool for inspection.
    """

    captured: dict[str, APIKeyPool] = {}

    def fake_build_gateway(**kwargs: Any):
        pool = APIKeyPool(
            configs=[
                {
                    "key_id": "key-bad",
                    "api_key": KEY_BAD,
                },
                {
                    "key_id": "key-good",
                    "api_key": KEY_GOOD,
                },
            ]
        )

        captured["pool"] = pool

        return TranslationGateway(
            translator=translator,
            api_key_pool=pool,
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
            max_retries=gateway_retries,
            backoff_base=0.01,
            backoff_max=0.02,
            cooldown_seconds=cooldown_seconds,
        )

    monkeypatch.setattr(
        task_cli,
        "build_translation_gateway",
        fake_build_gateway,
    )

    monkeypatch.chdir(tmp_path)

    args = Namespace(
        book_name=book_name,
        language="zh-hans",
        translate_json_dir=str(json_dir),
        client_config=CLIENT_CONFIG,
        worker_count=worker_count,
        retry_count=retry_count,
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

    return captured["pool"]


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


def read_chapter(
    json_dir: Path,
    chapter_id: str,
) -> list[dict[str, Any]]:
    return json.loads(
        (
            json_dir / f"{chapter_id}.json"
        ).read_text(encoding="utf-8")
    )


CHAPTERS = {
    "chapter_a": [
        "Alpha paragraph one.",
        "Alpha paragraph two.",
    ],
    "chapter_b": [
        "Beta paragraph one.",
        "Beta paragraph two.",
    ],
}


# ============================================================
# Scenario A: 429 -> key cooldown -> failover, no chapter retry
# ============================================================


def test_429_cools_down_key_and_fails_over(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    A 429 on one key must:
        - cool that key down
        - route all work to the other key
        - finish every chapter on the first chapter attempt
    """

    translator = RateLimitOnBadKeyTranslator()

    json_dir = write_chapters(tmp_path, CHAPTERS)

    started = time.monotonic()

    pool = run_translate(
        monkeypatch,
        tmp_path,
        book_name="fault_429.epub",
        json_dir=json_dir,
        translator=translator,
        worker_count=2,
        retry_count=2,
        gateway_retries=3,
        cooldown_seconds=30.0,
    )

    elapsed = time.monotonic() - started

    # A healthy key is available for every paragraph, so the run
    # must fail over quickly instead of sleeping through the 30s
    # cooldown window per retry.
    assert elapsed < 20.0, (
        f"429 failover took {elapsed:.1f}s; "
        "the gateway appears to sleep for the key cooldown "
        "instead of failing over to the healthy key"
    )

    # ----------------------------------------------------
    # Outcome: everything translated via the good key
    # ----------------------------------------------------

    task = fetch_rows(
        tmp_path,
        "SELECT * FROM tasks",
    )[0]

    assert task["status"] == "SUCCESS"
    assert task["completed_chapters"] == 2
    assert task["failed_chapters"] == 0

    for chapter_id in CHAPTERS:
        records = read_chapter(json_dir, chapter_id)

        assert all(
            record["translated"].strip()
            for record in records
        )

    key_by_api = {
        key.api_key: key
        for key in pool.list_keys()
    }

    assert (
        key_by_api[KEY_BAD].status.value
        == "COOLDOWN"
    )

    # ----------------------------------------------------
    # Call routing: at most the two initial racing calls hit
    # the bad key; all real work went through the good key
    # ----------------------------------------------------

    per_key = Counter(
        call["api_key"]
        for call in translator.calls
    )

    assert per_key[KEY_GOOD] == 4
    assert per_key[KEY_BAD] in (1, 2)

    # ----------------------------------------------------
    # No chapter retry was needed
    # ----------------------------------------------------

    attempts = fetch_rows(
        tmp_path,
        "SELECT * FROM task_attempts",
    )

    assert len(attempts) == 2
    assert all(
        attempt["status"] == "SUCCESS"
        for attempt in attempts
    )

    chapters = fetch_rows(
        tmp_path,
        "SELECT * FROM chapters",
    )

    assert all(
        chapter["retry_count"] == 0
        for chapter in chapters
    )


# ============================================================
# Scenario B: gateway exhaustion -> WorkerPool chapter retry
# ============================================================


def test_gateway_exhaustion_triggers_single_chapter_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    When the gateway exhausts its own retry budget on transient
    5xx errors, the executor must hand the failure to WorkerPool
    as a retry request, and the chapter must succeed on its
    second attempt.
    """

    # Gateway retries = 2 => 3 tries per paragraph call.
    # Failing the first 3 target calls exhausts attempt #1
    # exactly; attempt #2 then succeeds.
    translator = ChapterScopedServerErrorsTranslator(
        target_chapter_id="chapter_b",
        fail_budget=3,
    )

    json_dir = write_chapters(tmp_path, CHAPTERS)

    run_translate(
        monkeypatch,
        tmp_path,
        book_name="fault_chapter_retry.epub",
        json_dir=json_dir,
        translator=translator,
        worker_count=1,
        retry_count=2,
        gateway_retries=2,
        cooldown_seconds=0.05,
    )

    chapters = {
        row["chapter_id"]: row
        for row in fetch_rows(
            tmp_path,
            "SELECT * FROM chapters",
        )
    }

    assert (
        chapters["chapter_b"]["status"]
        == "SUCCESS"
    )
    assert (
        chapters["chapter_b"]["retry_count"] == 1
    )
    assert (
        chapters["chapter_a"]["retry_count"] == 0
    )

    attempts = fetch_rows(
        tmp_path,
        "SELECT * FROM task_attempts "
        "ORDER BY id",
    )

    by_chapter: dict[str, list[str]] = {}

    for attempt in attempts:
        by_chapter.setdefault(
            attempt["chapter_id"],
            [],
        ).append(attempt["status"])

    assert by_chapter["chapter_a"] == ["SUCCESS"]
    assert by_chapter["chapter_b"] == [
        "RETRYING",
        "SUCCESS",
    ]

    task = fetch_rows(
        tmp_path,
        "SELECT * FROM tasks",
    )[0]

    assert task["status"] == "SUCCESS"
    assert task["completed_chapters"] == 2
    assert task["failed_chapters"] == 0

    for chapter_id in CHAPTERS:
        records = read_chapter(json_dir, chapter_id)

        assert all(
            record["translated"].strip()
            for record in records
        )

    # 3 failed gateway tries on attempt #1, then 2 successful
    # paragraph calls on attempt #2.  Exactly one chapter retry
    # happened - neither more (double retry) nor fewer.
    assert translator.target_calls == 5


# ============================================================
# Scenario C: permanent failure consumes exactly the budget
# ============================================================


def test_permanent_failure_converges_to_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    A permanently failing chapter must:
        - consume exactly retry_count chapter retries
        - end FAILED with the error preserved
        - not prevent other chapters from succeeding
        - aggregate to a FAILED parent task
    """

    translator = PermanentChapterFailureTranslator(
        target_chapter_id="chapter_b",
    )

    json_dir = write_chapters(tmp_path, CHAPTERS)

    run_translate(
        monkeypatch,
        tmp_path,
        book_name="fault_permanent.epub",
        json_dir=json_dir,
        translator=translator,
        worker_count=2,
        retry_count=2,
        gateway_retries=1,
        cooldown_seconds=0.05,
    )

    chapters = {
        row["chapter_id"]: row
        for row in fetch_rows(
            tmp_path,
            "SELECT * FROM chapters",
        )
    }

    assert (
        chapters["chapter_b"]["status"] == "FAILED"
    )
    assert (
        chapters["chapter_b"]["retry_count"] == 2
    )
    assert (
        "simulated permanent server error"
        in chapters["chapter_b"]["error"]
    )
    assert (
        chapters["chapter_a"]["status"]
        == "SUCCESS"
    )

    attempts = fetch_rows(
        tmp_path,
        "SELECT * FROM task_attempts "
        "ORDER BY id",
    )

    by_chapter: dict[str, list[str]] = {}

    for attempt in attempts:
        by_chapter.setdefault(
            attempt["chapter_id"],
            [],
        ).append(attempt["status"])

    # Initial attempt + 2 retries.
    assert by_chapter["chapter_b"] == [
        "RETRYING",
        "RETRYING",
        "FAILED",
    ]
    assert by_chapter["chapter_a"] == ["SUCCESS"]

    task = fetch_rows(
        tmp_path,
        "SELECT * FROM tasks",
    )[0]

    assert task["status"] == "FAILED"
    assert task["completed_chapters"] == 1
    assert task["failed_chapters"] == 1

    # chapter_a translated; chapter_b untouched (JSON is only
    # persisted on chapter success).
    records_a = read_chapter(json_dir, "chapter_a")
    assert all(
        record["translated"].strip()
        for record in records_a
    )

    records_b = read_chapter(json_dir, "chapter_b")
    assert all(
        not record["translated"].strip()
        for record in records_b
    )

    # Layering check: 3 chapter attempts x (1 initial + 1
    # gateway retry) = 6 API calls.  Any hidden retry loop at
    # either layer would show up here.
    assert translator.target_calls == 6
