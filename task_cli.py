import os
import threading
from pathlib import Path

from persistence.database import SQLiteDatabase
from persistence.repository import ChapterRepository, TaskRepository
from persistence.startup import TaskStartup
from task_integration import JSONFileTaskExecutor
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    RetryPolicy,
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

    print(f"[Task CLI] Translating JSON files in {json_dir} using WorkerPool")

    # =========================================================
    # 1. Initialize SQLite
    # =========================================================

    database = SQLiteDatabase("tasks.db")

    database.initialize()

    repository = TaskRepository(database)

    chapter_repository = ChapterRepository(database)

    # =========================================================
    # 2. Find chapters
    # =========================================================

    json_files = []

    for root, _, files in os.walk(json_dir):
        for filename in files:
            if filename.endswith(".json"):
                json_files.append(
                    os.path.join(
                        root,
                        filename,
                    )
                )

    if not json_files:
        print(f"[Task CLI] No JSON files found in {json_dir}")
        return

    json_files.sort()

    print(f"[Task CLI] Found {len(json_files)} JSON files.")

    # =========================================================
    # 3. Top-level TranslationTask
    # =========================================================

    book_path = Path(args.book_name)

    task_id = f"{book_path.stem}:{language}"

    book_id = book_path.stem

    # ---------------------------------------------------------
    # Create top-level Task if it does not exist.
    # ---------------------------------------------------------

    existing = repository.get(task_id)

    if existing is None:
        task = Task(
            task_id=task_id,
            book_id=book_id,
            total_chapters=len(json_files),
            status=TaskStatus.PENDING,
        )

        repository.save_task(task)

    else:
        print(f"[Task CLI] Resuming existing task: {task_id}")

    # =========================================================
    # 4. Recover persisted state
    # =========================================================

    queue = TaskQueue()

    startup = TaskStartup(
        repository=repository,
        chapter_repository=chapter_repository,
        queue=queue,
    )

    recovered = startup.recover()

    print(f"[Task CLI] Recovered {recovered} persisted tasks.")

    # =========================================================
    # 5. Register chapters
    # =========================================================

    executors = {}

    for chapter_index, json_file in enumerate(json_files):
        chapter_id = str(
            Path(json_file).relative_to(Path(json_dir)).with_suffix("")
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

        num_tasks = executor.load_tasks()

        executors[chapter_id] = executor

        # -----------------------------------------------------
        # Check persisted chapter
        # -----------------------------------------------------

        existing_chapter = chapter_repository.get(chapter_id)

        if existing_chapter is not None:
            print(
                f"[Task CLI] {chapter_id}: "
                f"persisted status="
                f"{existing_chapter['status']}"
            )

            continue

        # -----------------------------------------------------
        # Empty / already translated chapter
        # -----------------------------------------------------

        chapter_task = ChapterTask(
            task_id=task_id,
            chapter_id=chapter_id,
            status=ChapterTaskStatus.PENDING,
        )

        chapter_repository.create(
            chapter_task,
            chapter_index=chapter_index,
            result_path=json_file,
        )

        print(f"[Task CLI] Registered chapter: {chapter_id} ({num_tasks} paragraphs)")

    # =========================================================
    # 6. Load runnable chapters
    # =========================================================

    runnable_records = chapter_repository.get_runnable()

    for record in runnable_records:
        chapter_id = str(record["chapter_id"])

        chapter_task = ChapterTask(
            task_id=str(record["task_id"]),
            chapter_id=chapter_id,
            status=ChapterTaskStatus(str(record["status"])),
            retry_count=int(record["retry_count"] or 0),
            error=record["error"],
            result_path=record["result_path"],
        )

        queue.enqueue(chapter_task)

    print(f"[Task CLI] Queued {len(runnable_records)} chapters.")

    # =========================================================
    # 7. Handler
    # =========================================================

    def task_handler(
        chapter_task,
        worker_pool,
    ):
        executor = executors.get(chapter_task.chapter_id)

        if executor is None:
            return TaskExecutionResult.failure_result(
                f"Executor not found for chapter: {chapter_task.chapter_id}"
            )

        return executor.create_chapter_handler()(
            chapter_task,
            worker_pool,
        )

    # =========================================================
    # 8. Persistence hooks
    # =========================================================

    def on_task_started(
        task,
    ):
        if not isinstance(
            task,
            ChapterTask,
        ):
            return

        chapter_repository.update_status(
            task.chapter_id,
            ChapterTaskStatus.RUNNING,
        )

        attempt_id = chapter_repository.create_attempt(
            task_id=task.task_id,
            chapter_id=task.chapter_id,
            attempt=task.retry_count + 1,
            worker_id=threading.current_thread().name,
            status="RUNNING",
        )

        task._attempt_id = attempt_id

    def on_task_retry(
        task,
        error,
    ):
        if not isinstance(
            task,
            ChapterTask,
        ):
            return

        chapter_repository.increment_retry(
            task.chapter_id,
            error,
        )

        attempt_id = getattr(
            task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:
            chapter_repository.finish_attempt(
                attempt_id,
                status="RETRYING",
                error=error,
            )

        chapter_repository.update_status(
            task.chapter_id,
            ChapterTaskStatus.RETRYING,
            error=error,
        )

    def on_task_success(
        task,
    ):
        if not isinstance(
            task,
            ChapterTask,
        ):
            return

        chapter_repository.update_status(
            task.chapter_id,
            ChapterTaskStatus.SUCCESS,
        )

        attempt_id = getattr(
            task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:
            chapter_repository.finish_attempt(
                attempt_id,
                status="SUCCESS",
            )

        repository.refresh_task_progress(task.task_id)

    def on_task_failed(
        task,
        error,
    ):
        if not isinstance(
            task,
            ChapterTask,
        ):
            return

        chapter_repository.update_status(
            task.chapter_id,
            ChapterTaskStatus.FAILED,
            error=error,
        )

        attempt_id = getattr(
            task,
            "_attempt_id",
            None,
        )

        if attempt_id is not None:
            chapter_repository.finish_attempt(
                attempt_id,
                status="FAILED",
                error=error,
            )

        repository.refresh_task_progress(task.task_id)

    # =========================================================
    # 9. WorkerPool
    # =========================================================

    pool = WorkerPool(
        queue=queue,
        worker_count=args.worker_count,
        task_handler=task_handler,
        max_retries=args.retry_count,
        logger=self.logger,
        on_task_started=on_task_started,
        on_task_retry=on_task_retry,
        on_task_success=on_task_success,
        on_task_failed=on_task_failed,
    )

    try:
        pool.start()

        completed = queue.join(timeout=300)

        if not completed:
            print("[Task CLI] Timeout waiting for all chapters.")

            pool.shutdown(
                wait=True,
                cancel_pending=True,
            )

        else:
            pool.shutdown(wait=True)

    finally:
        if pool._started:
            pool.shutdown(wait=True)

    # =========================================================
    # 10. Final progress
    # =========================================================

    repository.refresh_task_progress(task_id)

    task_record = repository.get(task_id)

    print("\n[Task CLI] Translation finished.")

    if task_record:
        print(f"[Task CLI] Task: {task_record['task_id']}")

        print(f"[Task CLI] Status: {task_record['status']}")

        print(
            f"[Task CLI] Progress: "
            f"{task_record['completed_chapters']}/"
            f"{task_record['total_chapters']}"
        )

        print(f"[Task CLI] Failed: {task_record['failed_chapters']}")
