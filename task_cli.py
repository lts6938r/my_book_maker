"""
Task-based CLI for EPUB translation using TaskEngine.

This is the new entry point that uses the refactored task_system.py
for reliable, observable translation processing.

Usage:
    # Step 1: Export EPUB to JSON
    python task_cli.py --book_name test_books/example.epub --language zh-hans --export_json_dir output/example_json

    # Step 2: Translate using TaskEngine
    python task_cli.py --book_name test_books/example.epub --language zh-hans --translate_json_dir output/example_json --worker-count 4 --retry-count 3

    # Step 3: Rebuild EPUB from JSON
    python task_cli.py --book_name test_books/example.epub --language zh-hans --rebuild_from_json_dir output/example_json
"""

import argparse
import json
import os
import sys
from pathlib import Path

from loader import BOOK_LOADER_DICT
from task_integration import JSONFileTaskExecutor
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    RetryPolicy,
    StructuredLogger,
    TaskEngine,
    TaskQueue,
    WorkerPool,
)
from translator import MODEL_DICT
from utils import LANGUAGES, TO_LANGUAGE_CODE


def load_clients_config():
    """Load client configuration from client_config.json."""
    with open("client_config.json", encoding="utf-8") as f:
        return json.load(f)


def parse_prompt_arg(prompt_arg):
    """Parse prompt argument (copied from main.py for compatibility)."""
    prompt = None
    if prompt_arg is None:
        return prompt

    # Check if it's a path to a markdown file (PromptDown format)
    if prompt_arg.endswith(".md") and os.path.exists(prompt_arg):
        try:
            from promptdown import StructuredPrompt

            structured_prompt = StructuredPrompt.from_promptdown_file(prompt_arg)
            prompt = {}

            if (
                hasattr(structured_prompt, "developer_message")
                and structured_prompt.developer_message
            ):
                prompt["system"] = structured_prompt.developer_message
            elif (
                hasattr(structured_prompt, "system_message")
                and structured_prompt.system_message
            ):
                prompt["system"] = structured_prompt.system_message

            if (
                hasattr(structured_prompt, "conversation")
                and structured_prompt.conversation
            ):
                for message in structured_prompt.conversation:
                    if message.role.lower() == "user":
                        prompt["user"] = message.content
                        break

            if "user" not in prompt or not prompt["user"]:
                raise ValueError(
                    "PromptDown file must contain at least one user message"
                )

            print(f"Successfully loaded PromptDown file: {prompt_arg}")

            if any(c not in prompt["user"] for c in ["{text}"]):
                raise ValueError(
                    "User message in PromptDown must contain `{text}` placeholder"
                )

            return prompt
        except Exception as e:
            raise ValueError(
                f"Failed to parse PromptDown file {prompt_arg!r}: {e}"
            ) from e

    # JSON / txt / direct string
    if not any(prompt_arg.endswith(ext) for ext in [".json", ".txt", ".md"]):
        try:
            prompt = json.loads(prompt_arg)
        except json.JSONDecodeError:
            prompt = {"user": prompt_arg}

    elif os.path.exists(prompt_arg):
        if prompt_arg.endswith(".txt"):
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = {"user": f.read()}
        elif prompt_arg.endswith(".json"):
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = json.load(f)
    else:
        raise FileNotFoundError(f"{prompt_arg} not found")

    if not isinstance(prompt, dict):
        raise ValueError("prompt must be a JSON object")

    if "user" not in prompt:
        raise ValueError("prompt must contain the key `user`")

    if not isinstance(prompt["user"], str):
        raise ValueError("prompt['user'] must be a string")

    if "{text}" not in prompt["user"]:
        raise ValueError("prompt must contain `{text}`")

    if "system" in prompt and not isinstance(prompt["system"], str):
        raise ValueError("prompt['system'] must be a string")

    extra_keys = set(prompt) - {"user", "system"}
    if extra_keys:
        raise ValueError(
            "prompt can only contain the keys "
            "`user` and `system`; "
            f"got: {sorted(extra_keys)}"
        )

    if (prompt.keys() - {"user", "system"}) != set():
        raise ValueError("prompt can only contain the keys of `user` and `system`")

    return prompt


class TaskCLI:
    """Main CLI handler for task-based EPUB translation."""

    def __init__(self):
        self.engine: TaskEngine | None = None
        self.logger = StructuredLogger()

    def parse_args(self):
        """Parse command-line arguments."""
        parser = argparse.ArgumentParser(
            description="Translate EPUB books using task-based system (TaskEngine)"
        )

        # Core arguments
        parser.add_argument(
            "--book_name",
            dest="book_name",
            type=str,
            required=True,
            help="Path of the EPUB file to be translated",
        )
        parser.add_argument(
            "--language",
            type=str,
            choices=sorted(LANGUAGES.keys())
            + sorted([k.title() for k in TO_LANGUAGE_CODE]),
            default="zh-hans",
            metavar="LANGUAGE",
            help="Target language for translation",
        )

        # JSON workflow (mutually exclusive)
        json_group = parser.add_mutually_exclusive_group(required=True)
        json_group.add_argument(
            "--export_json_dir",
            dest="export_json_dir",
            type=str,
            default="",
            help="Export EPUB chapters to JSON files in this directory",
        )
        json_group.add_argument(
            "--translate_json_dir",
            dest="translate_json_dir",
            type=str,
            default="",
            help="Translate JSON files in this directory using TaskEngine",
        )
        json_group.add_argument(
            "--rebuild_from_json_dir",
            dest="rebuild_from_json_dir",
            type=str,
            default="",
            help="Rebuild EPUB from translated JSON files in this directory",
        )

        # Translation settings
        parser.add_argument(
            "--use_context",
            dest="context_flag",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="Enable/disable context for better consistency (default: enabled)",
        )
        parser.add_argument(
            "--context_paragraph_limit",
            dest="context_paragraph_limit",
            type=int,
            default=3,
            help="Number of previous paragraphs as context (default: 3)",
        )
        parser.add_argument(
            "--temperature",
            type=float,
            default=1.0,
            help="Temperature for translation models (default: 1.0)",
        )
        parser.add_argument(
            "--single_translate",
            action="store_true",
            help="Output translated book only (no bilingual)",
        )

        # Task system settings
        parser.add_argument(
            "--worker-count",
            dest="worker_count",
            type=int,
            default=4,
            help="Number of worker threads for task processing (default: 4)",
        )
        parser.add_argument(
            "--retry-count",
            dest="retry_count",
            type=int,
            default=3,
            help=("Maximum number of retries after the initial attempt (default: 3)"),
        )

        parser.add_argument(
            "--rate-limit",
            dest="rate_limit",
            type=float,
            default=30.0,
            help="Rate limit (requests per second) for API calls (default: 30.0)",
        )

        # Advanced options
        parser.add_argument(
            "--translate-tags",
            dest="translate_tags",
            type=str,
            default="p",
            help="HTML tags to translate (default: p)",
        )
        parser.add_argument(
            "--exclude_translate-tags",
            dest="exclude_translate_tags",
            type=str,
            default="sup,a",
            help="HTML tags to exclude from translation (default: sup,a)",
        )
        parser.add_argument(
            "--prompt",
            dest="prompt_arg",
            type=str,
            metavar="PROMPT_ARG",
            help="Customize the prompt template (string or path to .json/.txt/.md file)",
        )
        parser.add_argument(
            "--test",
            dest="test",
            action="store_true",
            help="Test mode: only translate first 10 paragraphs",
        )
        parser.add_argument(
            "--test_num",
            dest="test_num",
            type=int,
            default=10,
            help="Number of paragraphs to translate in test mode (default: 10)",
        )

        return parser.parse_args()

    def validate_and_prepare(self, args):
        """Validate arguments and prepare resources."""
        # Check book exists
        if not os.path.isfile(args.book_name):
            print(f"Error: book {args.book_name!r} does not exist.")
            sys.exit(1)

        # Check book type
        book_type = Path(args.book_name).suffix.lower().lstrip(".")

        if book_type not in BOOK_LOADER_DICT:
            print(
                f"Error: only support "
                f"{','.join(sorted(BOOK_LOADER_DICT.keys()))} formats"
            )
            sys.exit(1)

        # Prepare language
        language = LANGUAGES.get(args.language, args.language)

        # Load clients config
        clients_config = load_clients_config()

        # Parse prompt
        prompt_config = parse_prompt_arg(args.prompt_arg)

        # Initialize translator
        translate_model = MODEL_DICT["openai"](
            clients_config=clients_config,
            language=language,
            prompt_template=prompt_config.get("user") if prompt_config else None,
            prompt_sys_msg=prompt_config.get("system") if prompt_config else None,
            temperature=args.temperature,
            context_flag=args.context_flag,
            context_paragraph_limit=args.context_paragraph_limit,
        )

        # Initialize loader
        book_loader = BOOK_LOADER_DICT[book_type]
        loader = book_loader(
            args.book_name,
            translate_model,
            "",  # API_KEY not needed with client pool
            resume=False,
            language=language,
            is_test=args.test,
            test_num=args.test_num,
            prompt_config=prompt_config,
            single_translate=args.single_translate,
            context_flag=args.context_flag,
            context_paragraph_limit=args.context_paragraph_limit,
        )

        # Apply tag settings
        if args.translate_tags:
            loader.translate_tags = args.translate_tags
        if args.exclude_translate_tags:
            loader.exclude_translate_tags = args.exclude_translate_tags

        return language, loader, translate_model

    def cmd_export(self, loader, args):
        """Export EPUB to JSON files."""
        json_dir = args.export_json_dir
        print(f"[Task CLI] Exporting EPUB to {json_dir}")
        loader.export_to_json_dir(json_dir)
        print("[Task CLI] Export complete. Run with --translate_json_dir to translate.")

    def cmd_rebuild(self, loader, args):
        """Rebuild EPUB from JSON files."""
        json_dir = args.rebuild_from_json_dir
        print(f"[Task CLI] Rebuilding EPUB from {json_dir}")
        out_path = loader.rebuild_from_json_dir(json_dir)
        print(f"[Task CLI] Rebuilt: {out_path}")

    def cmd_translate(self, loader, translate_model, language, args):
        """
        Translate JSON files using WorkerPool (new implementation).

        This replaces the old ThreadPoolExecutor approach with:
        - WorkerPool for controlled concurrency
        - ChapterTask state machine
        - Per-JSON-file task isolation (for context management)
        """
        json_dir = args.translate_json_dir
        print(f"[Task CLI] Translating JSON files in {json_dir} using WorkerPool")

        # Find JSON files
        json_files = []
        for root, _, files in os.walk(json_dir):
            for f in files:
                if f.endswith(".json"):
                    json_files.append(os.path.join(root, f))

        if not json_files:
            print(f"[Task CLI] No JSON files found in {json_dir}")
            return

        json_files.sort()
        print(f"[Task CLI] Found {len(json_files)} JSON files to translate.")

        # For each JSON file, run a separate WorkerPool
        # (Keeps context isolation as in original code)
        for json_file in json_files:
            chapter_id = str(
                Path(json_file).relative_to(Path(json_dir)).with_suffix("")
            ).replace(os.sep, "/")
            print(f"\n[Task CLI] Processing: {chapter_id}")

            # Initialize task executor for this JSON file
            retry_policy = RetryPolicy(
                max_retries=args.retry_count,
                base_delay=1.0,
                max_delay=30.0,
            )

            executor = JSONFileTaskExecutor(
                json_path=json_file,
                translator=translate_model,
                language=language,
                chapter_id=chapter_id,
                retry_policy=retry_policy,
            )

            # Load tasks from JSON
            num_tasks = executor.load_tasks()
            if num_tasks == 0:
                print(
                    f"[Task CLI] {chapter_id}: all items already translated, skipping."
                )
                continue

            print(f"[Task CLI] {chapter_id}: {num_tasks} items to translate")

            # Create queue and WorkerPool for this JSON file
            queue = TaskQueue()
            task_handler = executor.create_task_handler()

            chapter_tasks = []

            for task_para in executor.tasks:
                task_id = f"{chapter_id}_{task_para.item_index}"

                chapter_task = ChapterTask(
                    task_id=task_id,
                    chapter_id=chapter_id,
                    status=ChapterTaskStatus.PENDING,
                )

                chapter_tasks.append(chapter_task)
                queue.enqueue(chapter_task)

            pool = WorkerPool(
                queue=queue,
                worker_count=args.worker_count,
                task_handler=task_handler,
                max_retries=args.retry_count,
                logger=self.logger,
            )

            try:
                pool.start()

                completed = queue.join(timeout=300)

                if not completed:
                    print(
                        f"[Task CLI] {chapter_id}: "
                        "timeout waiting for all tasks to complete"
                    )
                    pool.shutdown(
                        wait=True,
                        cancel_pending=True,
                    )
                else:
                    pool.shutdown(wait=True)

                success_count = sum(
                    1
                    for task in chapter_tasks
                    if task.status == ChapterTaskStatus.SUCCESS
                )

                failed_count = sum(
                    1
                    for task in chapter_tasks
                    if task.status == ChapterTaskStatus.FAILED
                )

                retry_count = sum(task.retry_count for task in chapter_tasks)

                print(
                    f"[Task CLI] {chapter_id}: "
                    f"{success_count} succeeded, "
                    f"{failed_count} failed, "
                    f"{retry_count} retries"
                )

            finally:
                if pool._started:
                    pool.shutdown(wait=True)

            # Persist results back to JSON
            executor.persist_results()
            print(f"[Task CLI] {chapter_id}: results saved")

        print(
            "\n[Task CLI] All translations complete. Run with --rebuild_from_json_dir to rebuild EPUB."
        )


def main():
    """Main entry point."""
    cli = TaskCLI()

    try:
        args = cli.parse_args()
        language, loader, translate_model = cli.validate_and_prepare(args)

        if args.export_json_dir:
            cli.cmd_export(loader, args)
        elif args.translate_json_dir:
            cli.cmd_translate(loader, translate_model, language, args)
        elif args.rebuild_from_json_dir:
            cli.cmd_rebuild(loader, args)

    except KeyboardInterrupt:
        print("\n[Task CLI] Interrupted by user.")
        sys.exit(1)
    except Exception as e:
        print(f"[Task CLI] Error: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
