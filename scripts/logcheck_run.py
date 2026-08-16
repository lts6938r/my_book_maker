"""
One-paragraph real run to verify log context fields and
live stdout flushing.  Run from the project root:

    python scripts/logcheck_run.py > test_data/logcheck.log 2>&1
"""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from task_cli import cmd_translate


def main() -> None:
    args = Namespace(
        book_name="test_data/logcheck.epub",
        language="zh-hans",
        translate_json_dir="test_data/logcheck_json",
        client_config="client_config.json",
        worker_count=1,
        retry_count=2,
        task_timeout=300,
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


if __name__ == "__main__":
    main()
