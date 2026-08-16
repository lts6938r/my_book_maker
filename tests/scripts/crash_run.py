"""
Subprocess runner that simulates a hard process crash mid-translation.

Invoked by tests/integration/test_interrupt_recovery.py as:

    python crash_run.py <json_dir> <call_log> <crash_at> \
        <worker_count> <client_config>

The translator counts API calls.  Before serving call number
``crash_at`` it terminates the process with os._exit(), which skips
every finally block, thread join, and SQLite teardown - the same
observable effect as kill -9 or a power loss.

Everything already committed to SQLite and to the chapter JSON files
at that moment is the state the recovery run has to work with.
"""

from __future__ import annotations

import json
import os
import sys
from argparse import Namespace
from pathlib import Path


def build_crashing_translator(
    call_log: Path,
    crash_at: int,
):
    state = {"count": 0}

    class CrashingTranslator:
        def translate(
            self,
            text: str,
            language: str,
            *,
            api_key: str,
            **kwargs,
        ) -> str:
            state["count"] += 1

            if state["count"] >= crash_at:
                sys.stdout.flush()
                sys.stderr.flush()

                # Hard crash: no cleanup, no finally, no shutdown.
                os._exit(70)

            with call_log.open(
                "a",
                encoding="utf-8",
            ) as file:
                file.write(
                    json.dumps(
                        {
                            "n": state["count"],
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

    return CrashingTranslator()


def main() -> None:
    (
        json_dir,
        call_log_path,
        crash_at,
        worker_count,
        client_config,
    ) = sys.argv[1:6]

    import task_cli
    from translation.api_key_pool import APIKeyPool
    from translation.key_rate_limiter import (
        KeyRateLimiter,
    )
    from translation.rate_limiter import RateLimiter
    from translation.translation_gateway import (
        TranslationGateway,
    )

    translator = build_crashing_translator(
        Path(call_log_path),
        int(crash_at),
    )

    def fake_build_gateway(**kwargs):
        pool = APIKeyPool(
            configs=[
                {
                    "key_id": "key-1",
                    "api_key": "key-1-value",
                },
                {
                    "key_id": "key-2",
                    "api_key": "key-2-value",
                },
            ]
        )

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
            max_retries=0,
            backoff_base=0.01,
            backoff_max=0.02,
            cooldown_seconds=0.05,
        )

    task_cli.build_translation_gateway = (
        fake_build_gateway
    )

    args = Namespace(
        book_name="interrupt_book.epub",
        language="zh-hans",
        translate_json_dir=json_dir,
        client_config=client_config,
        worker_count=int(worker_count),
        retry_count=2,
        task_timeout=120,
        temperature=0.2,
        context_flag=False,
        context_paragraph_limit=3,
        prompt_arg=None,
    )

    task_cli.cmd_translate(
        None,
        None,
        None,
        "zh-hans",
        args,
    )


if __name__ == "__main__":
    main()
