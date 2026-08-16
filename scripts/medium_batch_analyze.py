"""
Medium-batch result analyzer (reliability verification step 5).

Reads the medium-batch log file and tasks.db, then reports:

    - volume / wall time / throughput
    - API request count, 429 count and ratio
    - gateway retries by category, key disable events
    - chapter retries, failed chapters, failure rate
    - key distribution (hashed)
    - chapter concurrency (overlapping execution windows)

Run from the project root after scripts/medium_batch_run.py:

    python scripts/medium_batch_analyze.py [log_path]
"""

from __future__ import annotations

import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

LOG_PATH = (
    Path(sys.argv[1])
    if len(sys.argv) > 1
    else Path(
        "test_data/medium_batch.log"
    )
)

TASK_ID = "medium_batch:zh-hans"

TS_FORMAT = "%Y-%m-%d %H:%M:%S"


def main() -> None:
    text = LOG_PATH.read_text(
        encoding="utf-8",
        errors="replace",
    )

    lines = text.splitlines()

    # =====================================================
    # Log-derived metrics
    # =====================================================

    timestamped = []

    for line in lines:
        match = re.match(
            r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})",
            line,
        )

        if match:
            timestamped.append(
                (
                    datetime.strptime(
                        match.group(1),
                        TS_FORMAT,
                    ),
                    line,
                )
            )

    api_requests = sum(
        1
        for line in lines
        if "translation API request started"
        in line
    )

    http_429 = sum(
        1
        for line in lines
        if "429 Too Many Requests" in line
    )

    http_5xx = sum(
        1
        for line in lines
        if re.search(
            r"HTTP/1\.1 5\d\d ",
            line,
        )
    )

    rate_limited = sum(
        1
        for line in lines
        if "gateway_key_rate_limited" in line
    )

    key_disabled = sum(
        1
        for line in lines
        if "gateway_key_disabled" in line
    )

    gateway_retries = Counter()

    for line in lines:
        match = re.search(
            r"gateway_retry type=(\S+)",
            line,
        )

        if match:
            gateway_retries[match.group(1)] += 1

    successes = [
        line
        for line in lines
        if "translation_success" in line
    ]

    key_usage = Counter()

    for line in successes:
        match = re.search(
            r"key_id=(-?\d+)",
            line,
        )

        if match:
            key_usage[match.group(1)] += 1

    chapter_success_errors = sum(
        1
        for line in lines
        if "chapter_execution_failed" in line
    )

    # =====================================================
    # Database metrics
    # =====================================================

    connection = sqlite3.connect("tasks.db")
    connection.row_factory = sqlite3.Row

    task = connection.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (TASK_ID,),
    ).fetchone()

    chapters = connection.execute(
        "SELECT * FROM chapters "
        "WHERE task_id = ? "
        "ORDER BY chapter_index",
        (TASK_ID,),
    ).fetchall()

    attempts = connection.execute(
        "SELECT * FROM task_attempts "
        "WHERE task_id = ?",
        (TASK_ID,),
    ).fetchall()

    connection.close()

    chapter_status = Counter(
        chapter["status"] for chapter in chapters
    )

    chapter_retries = sum(
        chapter["retry_count"]
        for chapter in chapters
    )

    # Overlap analysis across chapter execution windows.
    intervals = sorted(
        (
            datetime.fromisoformat(
                chapter["started_at"]
            ),
            datetime.fromisoformat(
                chapter["finished_at"]
            ),
        )
        for chapter in chapters
        if chapter["started_at"]
        and chapter["finished_at"]
    )

    max_concurrent = 0

    for i, first in enumerate(intervals):
        overlapping = 1

        for second in intervals:
            if second is first:
                continue

            if (
                second[0] < first[1]
                and first[0] < second[1]
            ):
                overlapping += 1

        max_concurrent = max(
            max_concurrent,
            overlapping,
        )

    durations = [
        (
            datetime.fromisoformat(
                chapter["finished_at"]
            )
            - datetime.fromisoformat(
                chapter["started_at"]
            )
        ).total_seconds()
        for chapter in chapters
        if chapter["started_at"]
        and chapter["finished_at"]
    ]

    # =====================================================
    # Report
    # =====================================================

    log_span = None

    if timestamped:
        log_span = (
            timestamped[-1][0]
            - timestamped[0][0]
        ).total_seconds()

    total_paragraphs = task[
        "total_chapters"
    ] and sum(
        1 for _ in chapters
    )

    print("=" * 60)
    print("MEDIUM BATCH REPORT")
    print("=" * 60)

    print(
        f"\nchapters: {len(chapters)} "
        f"({dict(chapter_status)})"
    )
    print(
        f"attempts: {len(attempts)} "
        f"(chapter retries: {chapter_retries})"
    )
    print(
        f"task: {task['status']} "
        f"completed={task['completed_chapters']} "
        f"failed={task['failed_chapters']}"
    )
    print(
        f"paragraphs translated: {len(successes)}"
    )
    print(
        f"chapter execution errors: "
        f"{chapter_success_errors}"
    )

    print(f"\nlog span: {log_span}s")

    if durations:
        print(
            f"chapter duration: "
            f"min={min(durations):.1f}s "
            f"max={max(durations):.1f}s "
            f"avg={sum(durations) / len(durations):.1f}s"
        )

    print(
        f"max concurrent chapters: "
        f"{max_concurrent}"
    )

    if log_span and successes:
        print(
            f"throughput: "
            f"{len(successes) / log_span * 60:.1f} "
            f"paragraphs/min"
        )

    print(f"\nAPI requests: {api_requests}")
    print(f"HTTP 429: {http_429}")
    print(f"HTTP 5xx: {http_5xx}")

    if api_requests:
        print(
            f"429 ratio: "
            f"{http_429 / api_requests * 100:.1f}%"
        )

    print(
        f"\ngateway 429 cooldowns: {rate_limited}"
    )
    print(
        f"gateway other retries: "
        f"{dict(gateway_retries)}"
    )
    print(f"gateway key disables: {key_disabled}")

    print(
        f"\nkey distribution: "
        f"{dict(key_usage)}"
    )

    failed = [
        chapter
        for chapter in chapters
        if chapter["status"] == "FAILED"
    ]

    for chapter in failed:
        print(
            f"\nFAILED {chapter['chapter_id']}: "
            f"{chapter['error']}"
        )


if __name__ == "__main__":
    main()
