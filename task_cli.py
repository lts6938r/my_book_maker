from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from persistence.database import SQLiteDatabase
from persistence.repository import (
    ChapterRepository,
    TaskRepository,
)
from persistence.startup import TaskStartup
from retry.policy import RetryPolicy
from task_integration import JSONFileTaskExecutor
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    Task,
    TaskExecutionResult,
    TaskQueue,
    TaskStatus,
    WorkerPool,
)
from translation.api_key_pool import APIKeyPool
from translation.key_rate_limiter import KeyRateLimiter
from translation.observability import configure_logging
from translation.rate_limiter import RateLimiter
from translation.translation_gateway import TranslationGateway
from translator.openai_translator import OpenaiAPI

# =========================================================
# Client config
# =========================================================


def load_clients_config(
    config_path: str,
) -> list[dict[str, Any]]:

    path = Path(
        config_path
    )

    if not path.exists():
        raise FileNotFoundError(
            f"Client config not found: {path}"
        )

    with path.open(
        "r",
        encoding="utf-8",
    ) as file:

        config = json.load(file)

    if not isinstance(
        config,
        list,
    ):
        raise ValueError(
            "client_config.json must contain "
            "a JSON array"
        )

    if not config:
        raise ValueError(
            "client_config.json contains "
            "no clients"
        )

    for index, item in enumerate(
        config
    ):

        if not isinstance(
            item,
            dict,
        ):
            raise ValueError(
                f"Client config #{index} "
                "must be an object"
            )

        for field in (
            "api_key",
            "base_url",
            "model",
        ):

            if not item.get(field):

                raise ValueError(
                    f"Client config #{index} "
                    f"missing '{field}'"
                )

    return config


# =========================================================
# Prompt
# =========================================================


def load_prompt(
    prompt_arg: str | None,
) -> tuple[
    str | None,
    str | None,
]:

    if not prompt_arg:
        return None, None

    path = Path(
        prompt_arg
    )

    if path.exists():

        if path.suffix == ".txt":

            return (
                path.read_text(
                    encoding="utf-8"
                ),
                None,
            )

        if path.suffix == ".json":

            with path.open(
                "r",
                encoding="utf-8",
            ) as file:

                data = json.load(file)

            if not isinstance(
                data,
                dict,
            ):
                raise ValueError(
                    "Prompt JSON must be an object"
                )

            return (
                data.get("user"),
                data.get("system"),
            )

        if path.suffix == ".md":

            try:

                from promptdown import (
                    StructuredPrompt,
                )

                structured = (
                    StructuredPrompt
                    .from_promptdown_file(
                        str(path)
                    )
                )

                system = None
                user = None

                if getattr(
                    structured,
                    "developer_message",
                    None,
                ):
                    system = (
                        structured
                        .developer_message
                    )

                elif getattr(
                    structured,
                    "system_message",
                    None,
                ):
                    system = (
                        structured
                        .system_message
                    )

                conversation = getattr(
                    structured,
                    "conversation",
                    None,
                )

                if conversation:

                    for message in conversation:

                        if (
                            message.role.lower()
                            == "user"
                        ):
                            user = (
                                message.content
                            )
                            break

                if not user:
                    raise ValueError(
                        "PromptDown file must contain "
                        "a user message"
                    )

                return (
                    user,
                    system,
                )

            except ImportError:
                raise RuntimeError(
                    "promptdown is required "
                    "for .md prompt files"
                )

    # Otherwise treat it as a raw prompt.
    try:

        data = json.loads(
            prompt_arg
        )

        if isinstance(
            data,
            dict,
        ):

            return (
                data.get("user"),
                data.get("system"),
            )

    except json.JSONDecodeError:
        pass

    return (
        prompt_arg,
        None,
    )


# =========================================================
# Translation stack
# =========================================================


def build_translation_gateway(
    *,
    clients_config: list[dict[str, Any]],
    language: str,
    prompt_template: str | None,
    prompt_sys_msg: str | None,
    temperature: float,
    context_flag: bool,
    context_paragraph_limit: int,
    worker_count: int = 2,
) -> TranslationGateway:

    translator = OpenaiAPI(
        clients_config=clients_config,
        language=language,
        prompt_template=prompt_template,
        prompt_sys_msg=prompt_sys_msg,
        temperature=temperature,
        context_flag=context_flag,
        context_paragraph_limit=(
            context_paragraph_limit
        ),
    )

    api_key_pool = APIKeyPool(
        clients_config
    )

    # Use sensible defaults based on the number of clients and workers.
    # WorkerPool is the primary concurrency driver; the rate limiters are
    # safety nets to prevent overwhelming API endpoints.
    client_count = len(clients_config)
    target_concurrency = min(worker_count, client_count * 2)

    rate_limiter = RateLimiter(
        max_concurrent=max(target_concurrency, 2),
    )

    key_rate_limiter = KeyRateLimiter(
        max_concurrent_per_key=2,
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=api_key_pool,
        rate_limiter=rate_limiter,
        key_rate_limiter=key_rate_limiter,
        max_retries=3,
        backoff_base=1.0,
        backoff_max=30.0,
        cooldown_seconds=30.0,
    )

    return gateway


# =========================================================
# Translation command
# =========================================================


def cmd_translate(
    self,
    loader,
    translate_model,
    language,
    args,
):

    json_dir = args.translate_json_dir

    configure_logging()

    # When stdout is redirected to a file (background runs), Python
    # block-buffers it, so [Task] progress lines only appear after the
    # process exits.  Line buffering keeps the log file live.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(
            stream,
            "reconfigure",
            None,
        )

        if reconfigure is not None:
            try:
                reconfigure(line_buffering=True)
            except Exception:
                pass

    print(
        f"[Task CLI] Translating JSON files in "
        f"{json_dir}"
    )

    # =========================================================
    # 1. SQLite
    # =========================================================

    database = SQLiteDatabase(
        "tasks.db"
    )

    database.initialize()

    repository = TaskRepository(
        database
    )

    chapter_repository = ChapterRepository(
        database
    )

    # =========================================================
    # 2. Client configuration
    # =========================================================

    client_config_path = getattr(
        args,
        "client_config",
        "client_config.json",
    )

    clients_config = (
        load_clients_config(
            client_config_path
        )
    )

    print(
        f"[Task CLI] Loaded "
        f"{len(clients_config)} clients."
    )

    # =========================================================
    # 3. Prompt
    # =========================================================

    prompt_arg = getattr(
        args,
        "prompt_arg",
        None,
    )

    prompt_template, prompt_sys_msg = (
        load_prompt(
            prompt_arg
        )
    )

    # =========================================================
    # 4. Translation Gateway
    # =========================================================

    translation_gateway = (
        build_translation_gateway(
            clients_config=clients_config,
            language=language,
            prompt_template=prompt_template,
            prompt_sys_msg=prompt_sys_msg,
            temperature=getattr(
                args,
                "temperature",
                1.0,
            ),
            context_flag=getattr(
                args,
                "context_flag",
                True,
            ),
            context_paragraph_limit=getattr(
                args,
                "context_paragraph_limit",
                3,
            ),
            worker_count=getattr(
                args,
                "worker_count",
                2,
            ),
        )
    )

    print(
        "[Task CLI] TranslationGateway ready."
    )

    # =========================================================
    # 5. Discover JSON
    # =========================================================

    json_dir_path = Path(
        json_dir
    )

    if not json_dir_path.exists():

        print(
            f"[Task CLI] JSON directory not found: "
            f"{json_dir}"
        )

        return

    json_files = sorted(
        str(path)
        for path in json_dir_path.rglob(
            "*.json"
        )
        if path.is_file()
    )

    if not json_files:

        print(
            f"[Task CLI] No JSON files found in "
            f"{json_dir}"
        )

        return

    print(
        f"[Task CLI] Found "
        f"{len(json_files)} JSON files."
    )

    # =========================================================
    # 6. Parent Task
    # =========================================================

    book_path = Path(
        args.book_name
    )

    book_id = book_path.stem

    task_id = (
        f"{book_id}:{language}"
    )

    existing_task = (
        repository.get(
            task_id
        )
    )

    if existing_task is None:

        task = Task(
            task_id=task_id,
            book_id=book_id,
            total_chapters=len(
                json_files
            ),
            status=TaskStatus.PENDING,
        )

        created = (
            repository.save_task(
                task
            )
        )

        if not created:

            print(
                f"[Task CLI] Failed to create task: "
                f"{task_id}"
            )

            return

        print(
            f"[Task CLI] Created task: "
            f"{task_id}"
        )

    else:

        existing_status = str(
            existing_task["status"]
        )

        if (
            existing_status
            == TaskStatus.SUCCESS.value
        ):

            print(
                f"[Task CLI] Task already completed: "
                f"{task_id}"
            )

            return

        print(
            f"[Task CLI] Resuming task: "
            f"{task_id} "
            f"(status={existing_status})"
        )

    # =========================================================
    # 7. Chapter executors
    # =========================================================

    executors = {}

    for chapter_index, json_file in enumerate(
        json_files
    ):

        relative_path = (
            Path(json_file)
            .relative_to(
                json_dir_path
            )
        )

        chapter_id = str(
            relative_path.with_suffix("")
        ).replace(
            os.sep,
            "/",
        )

        executor = JSONFileTaskExecutor(
            json_path=json_file,

            # Legacy parameter.
            #
            # Translation now goes through Gateway.
            translator=None,

            language=language,

            task_id=task_id,

            chapter_id=chapter_id,

            chapter_index=chapter_index,

            translation_gateway=(
                translation_gateway
            ),
        )

        executors[
            chapter_id
        ] = executor

        num_tasks = (
            executor.load_tasks()
        )

        existing_chapter = (
            chapter_repository.get(
                task_id,
                chapter_id,
            )
        )

        if existing_chapter is not None:

            print(
                f"[Task CLI] Existing chapter: "
                f"{chapter_id} "
                f"status="
                f"{existing_chapter['status']}"
            )

            continue

        chapter_task = ChapterTask(
            task_id=task_id,
            chapter_id=chapter_id,
            status=ChapterTaskStatus.PENDING,
        )

        created = (
            chapter_repository.create(
                chapter_task,
                chapter_index=chapter_index,
                result_path=json_file,
            )
        )

        if created:

            print(
                f"[Task CLI] Registered chapter: "
                f"{chapter_id} "
                f"({num_tasks} paragraphs)"
            )

    # =========================================================
    # 8. Recovery
    # =========================================================

    queue = TaskQueue()

    startup = TaskStartup(
        repository=repository,
        chapter_repository=(
            chapter_repository
        ),
        queue=queue,
    )

    queued_count = (
        startup.recover()
    )

    print(
        f"[Task CLI] Recovered and queued "
        f"{queued_count} chapters."
    )

    # =========================================================
    # 9. Worker handler
    # =========================================================

    def task_handler(
        chapter_task: ChapterTask,
        worker_pool: WorkerPool,
        worker_id: str,
    ) -> TaskExecutionResult:

        executor = executors.get(
            chapter_task.chapter_id
        )

        if executor is None:

            return (
                TaskExecutionResult
                .failure_result(
                    "Executor not found for chapter: "
                    f"{chapter_task.chapter_id}"
                )
            )

        return executor.execute_chapter(
            chapter_task=chapter_task,
            worker_id=worker_id,
        )

    # =========================================================
    # 10. Persistence callbacks
    # =========================================================

    def on_task_started(
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:

        chapter_repository.update_status(
            chapter_task.task_id,
            chapter_task.chapter_id,
            ChapterTaskStatus.RUNNING,
        )

        attempt_id = (
            chapter_repository.create_attempt(
                task_id=chapter_task.task_id,
                chapter_id=chapter_task.chapter_id,
                attempt=(
                    chapter_task.retry_count
                    + 1
                ),
                worker_id=worker_id,
                status="RUNNING",
            )
        )

        chapter_task._attempt_id = (
            attempt_id
        )

        print(
            f"[Task] START "
            f"{chapter_task.chapter_id} "
            f"(worker={worker_id})"
        )

    def on_task_retry(
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:

        attempt_id = getattr(
            chapter_task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:

            chapter_repository.finish_attempt(
                attempt_id,
                status="RETRYING",
                error=error,
            )

        chapter_repository.increment_retry(
            chapter_task.task_id,
            chapter_task.chapter_id,
            error,
        )

        chapter_repository.update_status(
            chapter_task.task_id,
            chapter_task.chapter_id,
            ChapterTaskStatus.RETRYING,
            error=error,
        )

        print(
            f"[Task] RETRY "
            f"{chapter_task.chapter_id}: "
            f"{error}"
        )

    def on_task_success(
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:

        chapter_repository.update_status(
            chapter_task.task_id,
            chapter_task.chapter_id,
            ChapterTaskStatus.SUCCESS,
        )

        attempt_id = getattr(
            chapter_task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:

            chapter_repository.finish_attempt(
                attempt_id,
                status="SUCCESS",
            )

        repository.refresh_task_progress(
            chapter_task.task_id
        )

        print(
            f"[Task] SUCCESS "
            f"{chapter_task.chapter_id}"
        )

    def on_task_failed(
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:

        chapter_repository.update_status(
            chapter_task.task_id,
            chapter_task.chapter_id,
            ChapterTaskStatus.FAILED,
            error=error,
        )

        attempt_id = getattr(
            chapter_task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:

            chapter_repository.finish_attempt(
                attempt_id,
                status="FAILED",
                error=error,
            )

        repository.refresh_task_progress(
            chapter_task.task_id
        )

        print(
            f"[Task] FAILED "
            f"{chapter_task.chapter_id}: "
            f"{error}"
        )

    # =========================================================
    # 11. WorkerPool
    # =========================================================

    retry_policy = RetryPolicy(
        max_retries=args.retry_count,
        base_delay=1.0,
        max_delay=30.0,
    )

    pool = WorkerPool(
        queue=queue,
        handler=task_handler,
        worker_count=args.worker_count,
        retry_policy=retry_policy,
        on_task_started=on_task_started,
        on_task_retry=on_task_retry,
        on_task_success=on_task_success,
        on_task_failed=on_task_failed,
    )

    # =========================================================
    # 12. Run
    # =========================================================

    timeout = getattr(
        args,
        "task_timeout",
        300,
    )

    try:

        pool.start()

        print(
            f"[Task CLI] WorkerPool started "
            f"with {args.worker_count} workers."
        )

        completed = queue.join(
            timeout=timeout
        )

        if not completed:

            print(
                "[Task CLI] Timeout waiting "
                "for all ChapterTasks."
            )

            # shutdown() stops workers from taking new chapters and
            # lets in-flight chapters finish.  Not-yet-started
            # chapters stay PENDING in SQLite and are re-enqueued by
            # recovery on the next run.
            pool.shutdown(
                wait=True,
            )

        else:

            pool.shutdown(
                wait=True
            )

    except KeyboardInterrupt:

        print(
            "\n[Task CLI] KeyboardInterrupt received."
        )

        pool.shutdown(
            wait=True,
        )

    except Exception:

        try:

            pool.shutdown(
                wait=True,
            )

        except Exception:
            pass

        raise

    finally:

        try:

            if pool.is_running():

                pool.shutdown(
                    wait=True
                )

        except Exception:
            pass

    # =========================================================
    # 13. Final status
    # =========================================================

    repository.refresh_task_progress(
        task_id
    )

    task_record = repository.get(
        task_id
    )

    print(
        "\n[Task CLI] Translation finished."
    )

    if task_record is None:

        print(
            f"[Task CLI] Task not found: "
            f"{task_id}"
        )

        return

    print(
        f"[Task CLI] Task: "
        f"{task_record['task_id']}"
    )

    print(
        f"[Task CLI] Status: "
        f"{task_record['status']}"
    )

    print(
        "[Task CLI] Progress: "
        f"{task_record['completed_chapters']}/"
        f"{task_record['total_chapters']}"
    )

    print(
        f"[Task CLI] Failed: "
        f"{task_record['failed_chapters']}"
    )