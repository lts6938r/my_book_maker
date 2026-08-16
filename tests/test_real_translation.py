import json
import re
import sqlite3
from argparse import Namespace
from pathlib import Path

from task_cli import cmd_translate

TASK_ID = "small_book:zh-hans"

# Simplified Chinese output must contain CJK ideographs and must
# not contain kana.  A wrong target language (observed with small
# local models fed a bare "zh-hans" language code) fails here.
CJK = re.compile(r"[\u4e00-\u9fff]")
KANA = re.compile(r"[\u3040-\u30ff]")


def _reset_state() -> None:
    """Make the test a genuine API run: clear translations and task rows."""

    json_dir = Path(
        "test_data/small_book_json"
    )

    for path in sorted(
        json_dir.glob("chapter_*.json")
    ):
        records = json.loads(
            path.read_text(encoding="utf-8")
        )

        for record in records:
            record["translated"] = ""

        path.write_text(
            json.dumps(
                records,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    db_path = Path("tasks.db")

    if db_path.exists():
        connection = sqlite3.connect(db_path)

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


args = Namespace(
    book_name="test_data/small_book.epub",

    language="zh-hans",

    translate_json_dir=(
        "test_data/small_book_json"
    ),

    client_config=(
        "client_config.json"
    ),

    worker_count=1,

    retry_count=0,

    task_timeout=150,

    temperature=0.7,

    context_flag=False,

    context_paragraph_limit=3,

    prompt_arg=None,
)


def test_real_translation_small_batch():
    """Run the small real-translation batch and verify its JSON output."""

    _reset_state()

    cmd_translate(
        None,
        None,
        None,
        "zh-hans",
        args,
    )

    output_dir = Path(args.translate_json_dir)

    for output_path in sorted(
        output_dir.glob("chapter_*.json")
    ):
        records = json.loads(
            output_path.read_text(encoding="utf-8")
        )

        assert all(
            record.get("translated")
            for record in records
        )
        assert all(
            record["translated"] != record["original"]
            for record in records
        )

        for record in records:
            translated = record["translated"]

            assert CJK.search(
                translated
            ), (
                f"{output_path.name}: no CJK ideographs "
                f"in: {translated[:50]}"
            )

            assert not KANA.search(
                translated
            ), (
                f"{output_path.name}: kana found in "
                f"zh-hans output (wrong target "
                f"language?): {translated[:50]}"
            )
