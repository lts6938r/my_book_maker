import json
from argparse import Namespace
from pathlib import Path

from task_cli import cmd_translate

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

    task_timeout=300,

    temperature=0.2,

    context_flag=False,

    context_paragraph_limit=3,

    prompt_arg=None,
)


def test_real_translation_small_batch():
    """Run the small real-translation batch and verify its JSON output."""

    cmd_translate(
        None,
        None,
        None,
        "zh-hans",
        args,
    )

    output_path = Path(args.translate_json_dir) / "chapter_001.json"
    records = json.loads(output_path.read_text(encoding="utf-8"))

    assert [record["original"] for record in records] == [
        "The old library stood at the end of the street.",
        "Nobody had entered it for more than twenty years.",
    ]
    assert all(record.get("translated") for record in records)
    assert all(
        record["translated"] != record["original"]
        for record in records
    )
