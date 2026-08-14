"""
Task CLI integration.

Runtime execution unit:
    ChapterTask

Runtime flow:
    ChapterTask
        -> TaskQueue
        -> WorkerPool
        -> JSONFileTaskExecutor
        -> TranslationService / TranslationGateway

Persistence flow:
    Task / ChapterTask
        -> TaskRepository / ChapterRepository
        -> SQLite

The parent Task is never submitted to WorkerPool.
Retry policy is owned by WorkerPool/TaskEngine.
"""

from __future__ import annotations

import os
from pathlib import Path

from persistence.database import SQLiteDatabase
from persistence.repository import ChapterRepository, TaskRepository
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


def cmd_translate(
    self,
    loader,
    translate_model,
    language,
    args,
):
    json_dir = args.translate_json_dir

    print(
        f"[Task CLI] Translating JSON files in "
        f"{json_dir} using WorkerPool"
    )

    # =========================================================
    # 1. SQLite persistence
    # =========================================================

    database = SQLiteDatabase("tasks.db")
    database.initialize()

    repository = TaskRepository(database)
    chapter_repository = ChapterRepository(database)

    # =========================================================
    # 2. Discover JSON chapters
    # =========================================================

    json_dir_path = Path(json_dir)

    if not json_dir_path.exists():
        print(f"[Task CLI] JSON directory not found: {json_dir}")
        return

    json_files = sorted(
        
            str(path)
            for path in json_dir_path.rglob("*.json")
            if path.is_file()
        
    )

    if not json_files:
        print(f"[Task CLI] No JSON files found in {json_dir}")
        return

    print(
        f"[Task CLI] Found {len(json_files)} JSON files."
    )

    # =========================================================
    # 3. Create / resume top-level task
    # =========================================================

    book_path = Path(args.book_name)

    book_id = book_path.stem
    task_id = f"{book_id}:{language}"

    existing_task = repository.get(task_id)

    if existing_task is None:
        task = Task(
            task_id=task_id,
            book_id=book_id,
            total_chapters=len(json_files),
            status=TaskStatus.PENDING,
        )

        created = repository.save_task(task)

        if not created:
            print(
                f"[Task CLI] Failed to create task: "
                f"{task_id}"
            )
            return

        print(
            f"[Task CLI] Created task: {task_id}"
        )

    else:
        existing_status = str(
            existing_task["status"]
        )

        if existing_status == TaskStatus.SUCCESS.value:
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

        # Keep the aggregate total synchronized with the actual
        # chapter set discovered from the JSON directory.
        if task.total_chapters != len(json_files):
            task.total_chapters = len(json_files)
            repository.save_task(task)

    # =========================================================
    # 4. Register / synchronize chapter records
    # =========================================================

    executors = {}

    for chapter_index, json_file in enumerate(json_files):

        relative_path = Path(json_file).relative_to(
            json_dir_path
        )

        chapter_id = str(
            relative_path.with_suffix("")
        ).replace(
            os.sep,
            "/",
        )

        executor = JSONFileTaskExecutor(
            json_path=json_file,
            translator=translate_model,
            language=language,
            task_id=task_id,
            chapter_id=chapter_id,
            chapter_index=chapter_index,
            retry_policy=RetryPolicy(
                max_retries=args.retry_count,
                base_delay=1.0,
                max_delay=30.0,
            ),
            repository=repository,
            chapter_repository=chapter_repository,
        )

        executors[chapter_id] = executor

        # -----------------------------------------------------
        # Load / inspect chapter JSON
        # -----------------------------------------------------

        num_tasks = executor.load_tasks()

        # -----------------------------------------------------
        # Existing chapter
        # -----------------------------------------------------

        existing_chapter = chapter_repository.get(
            chapter_id
        )

        if existing_chapter is not None:
            print(
                f"[Task CLI] Existing chapter: "
                f"{chapter_id} "
                f"status={existing_chapter['status']}"
            )
            continue

        # -----------------------------------------------------
        # New chapter
        # -----------------------------------------------------

        chapter_task = ChapterTask(
            task_id=task_id,
            chapter_id=chapter_id,
            status=ChapterTaskStatus.PENDING,
        )

        created = chapter_repository.create(
            chapter_task,
            chapter_index=chapter_index,
            result_path=json_file,
        )

        if created:
            print(
                f"[Task CLI] Registered chapter: "
                f"{chapter_id} "
                f"({num_tasks} paragraphs)"
            )


    # =========================================================
    # 5. Recover persisted state and load runnable chapters
    # =========================================================

    queue = TaskQueue()

    startup = TaskStartup(
        repository=repository,
        chapter_repository=chapter_repository,
        queue=queue,
    )

    queued_count = startup.recover()

    print(
        f"[Task CLI] Recovered and queued "
        f"{queued_count} chapters."
    )
    # =========================================================
    # 7. Unified WorkerPool handler contract
    #
    # handler(
    #     chapter_task,
    #     worker_pool,
    #     worker_id,
    # ) -> TaskExecutionResult
    #
    # Retry policy is NOT implemented here.
    # JSONFileTaskExecutor performs one chapter execution.
    # WorkerPool owns retry scheduling/policy.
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
            return TaskExecutionResult.failure_result(
                "Executor not found for chapter: "
                f"{chapter_task.chapter_id}"
            )

        try:
            return executor.execute_chapter(
                chapter_task=chapter_task,
                worker_id=worker_id,
            )

        except Exception as exc:
            error = str(exc) or exc.__class__.__name__

            chapter_task.error = error

            # The executor only reports the actual execution
            # failure. WorkerPool owns the retry decision.
            return TaskExecutionResult.failure_result(
                error
            )

    # =========================================================
    # 8. Persistence callbacks
    #
    # Worker callbacks persist ChapterTask state.
    # Parent Task status is always derived from chapter state
    # through refresh_task_progress().
    # =========================================================

    def on_task_started(
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:
        if not isinstance(chapter_task, ChapterTask):
            return

        chapter_repository.update_status(
            chapter_task.chapter_id,
            ChapterTaskStatus.RUNNING,
        )

        attempt_id = chapter_repository.create_attempt(
            task_id=chapter_task.task_id,
            chapter_id=chapter_task.chapter_id,
            attempt=chapter_task.retry_count + 1,
            worker_id=worker_id,
            status="RUNNING",
        )

        # Runtime-only metadata.
        chapter_task._attempt_id = attempt_id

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
        if not isinstance(chapter_task, ChapterTask):
            return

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

        # retry_count is maintained by the runtime ChapterTask.
        # Persist the resulting retry state once.
        chapter_repository.increment_retry(
            chapter_task.chapter_id,
            error,
        )

        chapter_repository.update_status(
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
        if not isinstance(chapter_task, ChapterTask):
            return

        chapter_repository.update_status(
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

        # Parent Task is derived from persisted ChapterTask state.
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
        if not isinstance(chapter_task, ChapterTask):
            return

        chapter_repository.update_status(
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

        # Parent Task status is never directly modified here.
        repository.refresh_task_progress(
            chapter_task.task_id
        )

        print(
            f"[Task] FAILED "
            f"{chapter_task.chapter_id}: "
            f"{error}"
        )

    # =========================================================
    # 9. WorkerPool
    #
    # WorkerPool is the only runtime scheduler.
    # It receives ChapterTask exclusively.
    # =========================================================

    pool = WorkerPool(
        queue=queue,
        handler=task_handler,
        worker_count=args.worker_count,
        on_task_started=on_task_started,
        on_task_retry=on_task_retry,
        on_task_success=on_task_success,
        on_task_failed=on_task_failed,
    )

    # =========================================================
    # 10. Start / wait / shutdown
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
            timeout=timeout,
        )

        if not completed:
            print(
                "[Task CLI] Timeout waiting "
                "for all ChapterTasks."
            )

            pool.shutdown(
                wait=True,
                cancel_pending=True,
            )

        else:
            pool.shutdown(
                wait=True,
            )

    except KeyboardInterrupt:
        print(
            "\n[Task CLI] KeyboardInterrupt received."
        )

        try:
            pool.shutdown(
                wait=True,
                cancel_pending=True,
            )
        except Exception as exc:
            print(
                f"[Task CLI] Worker shutdown error: {exc}"
            )

    except Exception as exc:
        print(
            f"[Task CLI] WorkerPool error: {exc}"
        )

        try:
            pool.shutdown(
                wait=True,
                cancel_pending=True,
            )
        except Exception:
            pass

        raise

    finally:
        try:
            if pool.is_running():
                pool.shutdown(
                    wait=True,
                )
        except Exception:
            pass

    # =========================================================
    # 11. Final parent-task aggregation
    #
    # TaskRepository derives parent state from ChapterTasks.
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
            f"[Task CLI] Task not found: {task_id}"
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