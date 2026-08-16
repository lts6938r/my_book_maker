"""
Medium-batch real-API benchmark runner (reliability verification step 5).

Translates test_data/medium_batch_json (18 Animal Farm chapters, first
6 paragraphs each) through the real task chain with worker_count=2.

Run from the project root:

    python scripts/medium_batch_run.py > test_data/medium_batch.log 2>&1

Observability comes from:
    - stdout/stderr log file (request/retry/cooldown lines)
    - tasks.db (chapters, attempts, timing)
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from argparse import Namespace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from task_cli import cmd_translate

JSON_DIR = Path("test_data/medium_batch_json")
TASK_ID = "medium_batch:zh-hans"


def reset_state() -> None:
    """Regenerate untranslated capped chapters and clear stale task rows."""

    source_dir = Path("test_data/animal_farm_json")

    files = sorted(source_dir.glob("*.json"))

    assert files, "animal_farm_json export missing"

    if JSON_DIR.exists():
        for stale in JSON_DIR.glob("*.json"):
            stale.unlink()

    JSON_DIR.mkdir(parents=True, exist_ok=True)

    total = 0

    for source in files:
        records = json.loads(
            source.read_text(encoding="utf-8")
        )

        capped = []

        for record in records[:6]:
            entry = dict(record)
            entry["translated"] = ""
            capped.append(entry)

        if not capped:
            continue

        total += len(capped)

        (
            JSON_DIR / source.name
        ).write_text(
            json.dumps(
                capped,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    db = Path("tasks.db")

    if db.exists():
        connection = sqlite3.connect(db)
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

    print(
        f"[medium-batch] prepared {len(files)} "
        f"chapters / {total} paragraphs"
    )


def main() -> None:
    if "--resume" not in sys.argv:
        reset_state()
    else:
        print(
            "[medium-batch] resume mode: "
            "existing JSON/task state preserved"
        )

    args = Namespace(
        book_name="test_data/medium_batch.epub",
        language="zh-hans",
        translate_json_dir=str(JSON_DIR),
        client_config="client_config.json",
        worker_count=2,
        retry_count=2,
        task_timeout=1800,
        temperature=0.2,
        context_flag=False,
        context_paragraph_limit=3,
        prompt_arg=None,
    )

    started = time.monotonic()

    cmd_translate(
        None,
        None,
        None,
        "zh-hans",
        args,
    )

    elapsed = time.monotonic() - started

    print(
        f"\n[medium-batch] wall time: "
        f"{elapsed:.1f}s"
    )


if __name__ == "__main__":
    main()
