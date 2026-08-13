import os
from pathlib import Path

from persistence.database import SQLiteDatabase
from persistence.repository import TaskRepository
from task_integration import JSONFileTaskExecutor
from persistence.startup import TaskStartup
from task_system import (
    ChapterTask,
    ChapterTaskStatus,
    RetryPolicy,
    TaskQueue,
    WorkerPool,
)


def cmd_translate(
    self,
    loader,
    translate_model,
    language,
    args,
):
    """
    Translate JSON files with persistent task state.

    Each JSON file gets:
        - independent TaskQueue
        - independent WorkerPool
        - independent executor
        - persistent ChapterTask records

    SQLite survives process restart.
    """

    json_dir = args.translate_json_dir

    if not os.path.isdir(json_dir):
        raise FileNotFoundError(
            f"JSON directory does not exist: "
            f"{json_dir}"
        )

    # =========================================================
    # Database
    # =========================================================

    database = SQLiteDatabase(
        "tasks.db"
    )

    database.initialize()

    repository = TaskRepository(
        database
    )

    # =========================================================
    # Find JSON files
    # =========================================================

    json_files: list[str] = []

    for root, _, files in os.walk(
        json_dir
    ):
        for filename in files:
            if filename.lower().endswith(
                ".json"
            ):
                json_files.append(
                    os.path.join(
                        root,
                        filename,
                    )
                )

    json_files.sort()

    if not json_files:
        print(
            f"[Task CLI] No JSON files found "
            f"in {json_dir}"
        )
        return

    print(
        f"[Task CLI] Found "
        f"{len(json_files)} JSON files."
    )

    # =========================================================
    # Process each JSON file
    # =========================================================

    for json_file in json_files:

        chapter_id = str(
            Path(json_file)
            .relative_to(
                Path(json_dir)
            )
            .with_suffix("")
        ).replace(
            os.sep,
            "/",
        )

        print(
            f"\n[Task CLI] Processing: "
            f"{chapter_id}"
        )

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

        num_tasks = executor.load_tasks()

        if num_tasks == 0:
            print(
                f"[Task CLI] {chapter_id}: "
                f"nothing to translate."
            )
            continue

        # =====================================================
        # Build expected task IDs
        # =====================================================

        task_ids = [
            f"{chapter_id}_{task_para.item_index}"
            for task_para in executor.tasks
        ]

        # =====================================================
        # Queue
        # =====================================================

        queue = TaskQueue()

        # =====================================================
        # Recover interrupted tasks
        #
        # Only recover THIS JSON file.
        # =====================================================

        startup = TaskStartup(
            repository=repository,
            queue=queue,
        )

        recovered_count = (
            startup.recover(
                task_ids=task_ids
            )
        )

        if recovered_count:
            print(
                f"[Task CLI] {chapter_id}: "
                f"recovered "
                f"{recovered_count} tasks"
            )

        # =====================================================
        # Load existing DB state
        # =====================================================

        persisted_tasks = (
            repository.get_chapter_tasks(
                task_ids
            )
        )

        persisted_by_id = {
            task.task_id: task
            for task in persisted_tasks
        }

        # =====================================================
        # Create missing tasks
        #
        # Existing SUCCESS tasks are preserved.
        # =====================================================

        for task_para in executor.tasks:

            task_id = (
                f"{chapter_id}_"
                f"{task_para.item_index}"
            )

            existing = (
                persisted_by_id.get(
                    task_id
                )
            )

            if existing is None:

                chapter_task = ChapterTask(
                    task_id=task_id,
                    chapter_id=chapter_id,
                    status=(
                        ChapterTaskStatus.PENDING
                    ),
                )

                repository.save_chapter_task(
                    chapter_task
                )

                persisted_by_id[
                    task_id
                ] = chapter_task

        # =====================================================
        # Reload runnable tasks
        #
        # This includes:
        #   PENDING
        #   RETRYING
        #
        # It excludes:
        #   SUCCESS
        #   FAILED
        #   CANCELLED
        # =====================================================

        runnable_tasks = (
            repository
            .get_runnable_chapter_tasks(
                task_ids
            )
        )

        if not runnable_tasks:

            print(
                f"[Task CLI] {chapter_id}: "
                f"no runnable tasks."
            )

            continue

        # =====================================================
        # IMPORTANT:
        #
        # Do not call startup.recover() again here.
        #
        # It has already recovered RUNNING -> RETRYING.
        # =====================================================

        for task in runnable_tasks:
            queue.enqueue(task)

        print(
            f"[Task CLI] {chapter_id}: "
            f"{len(runnable_tasks)} tasks queued"
        )

        # =====================================================
        # Persistence callback
        # =====================================================

        def persist_task(
            task,
            repo=repository,
        ):
            repo.update_chapter_task(
                task
            )

        # =====================================================
        # Handler
        # =====================================================

        task_handler = (
            executor.create_task_handler()
        )

        # =====================================================
        # WorkerPool
        # =====================================================

        pool = WorkerPool(
            queue=queue,
            worker_count=args.worker_count,
            task_handler=task_handler,
            max_retries=args.retry_count,
            logger=self.logger,
            retry_policy=retry_policy,
            on_task_update=persist_task,
        )

        try:

            pool.start()

            completed = queue.join(
                timeout=300
            )

            if not completed:

                print(
                    f"[Task CLI] {chapter_id}: "
                    f"timeout"
                )

                pool.shutdown(
                    wait=True,
                    cancel_pending=True,
                )

            else:

                pool.shutdown(
                    wait=True
                )

        except KeyboardInterrupt:

            print(
                f"\n[Task CLI] {chapter_id}: "
                f"interrupted."
            )

            pool.shutdown(
                wait=True,
                cancel_pending=True,
            )

            raise

        finally:

            if pool._started:
                pool.shutdown(
                    wait=True
                )

        # =====================================================
        # Persist JSON
        # =====================================================

        executor.persist_results()

        # =====================================================
        # Reload final state from SQLite
        # =====================================================

        final_tasks = (
            repository.get_chapter_tasks(
                task_ids
            )
        )

        success_count = sum(
            1
            for task in final_tasks
            if task.status
            == ChapterTaskStatus.SUCCESS
        )

        failed_count = sum(
            1
            for task in final_tasks
            if task.status
            == ChapterTaskStatus.FAILED
        )

        retry_count = sum(
            task.retry_count
            for task in final_tasks
        )

        print(
            f"[Task CLI] {chapter_id}: "
            f"{success_count} succeeded, "
            f"{failed_count} failed, "
            f"{retry_count} retries"
        )

        if failed_count:

            print(
                f"[Task CLI] {chapter_id}: "
                f"failed tasks:"
            )

            for task in final_tasks:

                if (
                    task.status
                    == ChapterTaskStatus.FAILED
                ):
                    print(
                        f"    {task.task_id}: "
                        f"{task.error}"
                    )

        print(
            f"[Task CLI] {chapter_id}: "
            f"results saved."
        )

    print(
        "\n[Task CLI] All translations complete."
    )

    print(
        "[Task CLI] Run with "
        "--rebuild_from_json_dir "
        "to rebuild EPUB."
    )