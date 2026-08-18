"""
Multi-key, multi-worker, multi-chapter benchmark.

Tests the system with 6 API keys and 6 concurrent workers
against 18 chapters (81 paragraphs) of Animal Farm.

Usage:
    python scripts/multi_key_benchmark.py [--resume]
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
TASK_ID = "multi_key_bench:zh-hans"


def reset_state() -> None:
    """Regenerate untranslated chapters and clear stale task rows."""
    source_dir = Path("test_data/animal_farm_json")
    files = sorted(source_dir.glob("*.json"))
    assert files, "animal_farm_json export missing"

    if JSON_DIR.exists():
        for stale in JSON_DIR.glob("*.json"):
            stale.unlink()

    JSON_DIR.mkdir(parents=True, exist_ok=True)

    total = 0
    for source in files:
        records = json.loads(source.read_text(encoding="utf-8"))
        capped = []
        for record in records[:6]:
            entry = dict(record)
            entry["translated"] = ""
            capped.append(entry)
        if not capped:
            continue
        total += len(capped)
        (JSON_DIR / source.name).write_text(
            json.dumps(capped, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    db = Path("tasks.db")
    if db.exists():
        connection = sqlite3.connect(db)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            # Check if tasks table exists before trying to delete
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
            ).fetchone()
            if tables:
                connection.execute("DELETE FROM tasks WHERE task_id = ?", (TASK_ID,))
                connection.commit()
        finally:
            connection.close()

    print(f"[multi-key-bench] prepared {len(files)} chapters / {total} paragraphs")


def main() -> None:
    if "--resume" not in sys.argv:
        reset_state()
    else:
        print("[multi-key-bench] resume mode: existing JSON/task state preserved")

    # Verify client_config has 6 keys
    config_path = Path("client_config.json")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    print(f"[multi-key-bench] client_config loaded: {len(config)} API key(s) configured")

    worker_count = min(6, len(config))
    print(f"[multi-key-bench] worker_count = {worker_count}")

    args = Namespace(
        book_name="test_data/multi_key_bench.epub",
        language="zh-hans",
        translate_json_dir=str(JSON_DIR),
        client_config="client_config.json",
        worker_count=worker_count,
        retry_count=2,
        task_timeout=3600,
        temperature=0.2,
        context_flag=True,
        context_paragraph_limit=3,
        prompt_arg=None,
    )

    started = time.monotonic()
    print(f"[multi-key-bench] starting translation at {time.strftime('%H:%M:%S')}")
    print(f"[multi-key-bench] {'='*60}")

    cmd_translate(None, None, None, "zh-hans", args)

    elapsed = time.monotonic() - started

    print(f"\n[multi-key-bench] {'='*60}")
    print(f"[multi-key-bench] wall time: {elapsed:.1f}s ({elapsed/60:.1f} min)")

    # Show task summary from DB
    db = Path("tasks.db")
    if db.exists():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT status, total_chapters, completed_chapters, failed_chapters "
                "FROM tasks WHERE task_id = ?", (TASK_ID,)
            ).fetchone()
            if row:
                print(f"[multi-key-bench] task status: {row['status']}")
                print(f"[multi-key-bench] chapters: {row['completed_chapters']}/{row['total_chapters']} completed, {row['failed_chapters']} failed")
        finally:
            conn.close()


if __name__ == "__main__":
    main()