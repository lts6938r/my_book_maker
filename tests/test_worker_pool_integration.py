import threading
import time

from task_system import (
    Task,
    TaskExecutionResult,
    TaskQueue,
    TaskStatus,
    WorkerPool,
)


def make_task(task_id: str) -> Task:
    return Task(
        task_id=task_id,
        book_id=f"book-{task_id}",
        total_chapters=1,
    )


def test_worker_pool_processes_multiple_tasks_with_multiple_workers():
    queue = TaskQueue()

    processed = []
    lock = threading.Lock()

    def handler(task, pool):
        time.sleep(0.02)

        with lock:
            processed.append(task.task_id)

        return TaskExecutionResult.success_result()

    tasks = [
        make_task(f"task-{i}")
        for i in range(10)
    ]

    for task in tasks:
        queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=4,
        task_handler=handler,
        max_retries=3,
    )

    pool.start()

    assert queue.join(timeout=3.0) is True

    pool.shutdown(wait=True)

    assert len(processed) == 10
    assert set(processed) == {
        task.task_id for task in tasks
    }

    assert all(
        task.status == TaskStatus.SUCCESS
        for task in tasks
    )

    assert pool.success_count == 10
    assert pool.failed_count == 0
    assert pool.retry_count == 0


def test_worker_pool_retry_requeue_does_not_break_queue_join():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        if task.retry_count < 2:
            return TaskExecutionResult.retry_result(
                f"temporary failure #{task.retry_count}"
            )

        return TaskExecutionResult.success_result()

    task = make_task("retry-join")

    queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=2,
        task_handler=handler,
        max_retries=3,
    )

    pool.start()

    assert queue.join(timeout=3.0) is True

    pool.shutdown(wait=True)

    assert attempts == [0, 1, 2]
    assert task.status == TaskStatus.SUCCESS
    assert task.retry_count == 2

    assert pool.retry_count == 2
    assert pool.success_count == 1
    assert pool.failed_count == 0


def test_worker_pool_handler_exception_retries_until_success():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        if len(attempts) < 3:
            raise RuntimeError("temporary worker failure")

        return TaskExecutionResult.success_result()

    task = make_task("exception-retry")

    queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=2,
        task_handler=handler,
        max_retries=3,
    )

    pool.start()

    assert queue.join(timeout=3.0) is True

    pool.shutdown(wait=True)

    assert task.status == TaskStatus.SUCCESS
    assert task.retry_count == 2
    assert attempts == [0, 1, 2]

    assert pool.retry_count == 2
    assert pool.success_count == 1
    assert pool.failed_count == 0


def test_worker_pool_handler_exception_exhausts_retry_budget():
    queue = TaskQueue()

    attempts = []

    def handler(task, pool):
        attempts.append(task.retry_count)

        raise RuntimeError("persistent worker failure")

    task = make_task("exception-exhausted")

    queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=3,
        task_handler=handler,
        max_retries=2,
    )

    pool.start()

    assert queue.join(timeout=3.0) is True

    pool.shutdown(wait=True)

    assert task.status == TaskStatus.FAILED
    assert task.retry_count == 2

    assert attempts == [0, 1, 2]

    assert pool.retry_count == 2
    assert pool.failed_count == 1
    assert pool.success_count == 0


def test_worker_pool_shutdown_allows_running_task_to_finish():
    queue = TaskQueue()

    started = threading.Event()
    release = threading.Event()

    def handler(task, pool):
        started.set()

        assert release.wait(timeout=2.0)

        return TaskExecutionResult.success_result()

    task = make_task("shutdown-running")

    queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
    )

    pool.start()

    assert started.wait(timeout=1.0)

    shutdown_thread = threading.Thread(
        target=pool.shutdown,
        kwargs={
            "wait": True,
        },
    )

    shutdown_thread.start()

    # Give shutdown a chance to request worker termination.
    time.sleep(0.05)

    # The running task should still be allowed to finish.
    assert task.status == TaskStatus.RUNNING

    release.set()

    shutdown_thread.join(timeout=2.0)

    assert not shutdown_thread.is_alive()
    assert task.status == TaskStatus.SUCCESS


def test_worker_pool_cancel_pending_marks_queued_tasks_cancelled():
    queue = TaskQueue()

    first_started = threading.Event()
    release_first = threading.Event()

    def handler(task, pool):
        first_started.set()

        assert release_first.wait(timeout=2.0)

        return TaskExecutionResult.success_result()

    running_task = make_task("running")
    pending_task_1 = make_task("pending-1")
    pending_task_2 = make_task("pending-2")

    queue.enqueue(running_task)
    queue.enqueue(pending_task_1)
    queue.enqueue(pending_task_2)

    pool = WorkerPool(
        queue=queue,
        worker_count=1,
        task_handler=handler,
    )

    pool.start()

    assert first_started.wait(timeout=1.0)

    shutdown_thread = threading.Thread(
        target=pool.shutdown,
        kwargs={
            "wait": True,
            "cancel_pending": True,
        },
    )

    shutdown_thread.start()

    time.sleep(0.05)

    release_first.set()

    shutdown_thread.join(timeout=2.0)

    assert not shutdown_thread.is_alive()

    assert running_task.status == TaskStatus.SUCCESS

    assert pending_task_1.status == TaskStatus.CANCELLED
    assert pending_task_2.status == TaskStatus.CANCELLED

    assert queue.join(timeout=0.5) is True

def test_worker_pool_shutdown_does_not_lose_pending_tasks():
    queue = TaskQueue()

    processed = []

    def handler(task, pool):
        processed.append(task.task_id)
        return TaskExecutionResult.success_result()

    tasks = [
        make_task(f"pending-{i}")
        for i in range(20)
    ]

    for task in tasks:
        queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=2,
        task_handler=handler,
    )

    pool.start()

    # Immediately request shutdown without queue.join().
    pool.shutdown(wait=True)

    processed_ids = set(processed)

    # This assertion intentionally describes the desired
    # graceful-shutdown semantics.
    assert processed_ids == {
        task.task_id for task in tasks
    }

def test_worker_pool_actually_runs_tasks_concurrently():
    queue = TaskQueue()

    active_workers = 0
    max_active_workers = 0

    lock = threading.Lock()

    started = threading.Barrier(5)
    release = threading.Event()

    def handler(task, pool):
        nonlocal active_workers
        nonlocal max_active_workers

        with lock:
            active_workers += 1
            max_active_workers = max(
                max_active_workers,
                active_workers,
            )

        started.wait(timeout=2.0)

        assert release.wait(timeout=2.0)

        with lock:
            active_workers -= 1

        return TaskExecutionResult.success_result()

    tasks = [
        make_task(f"concurrent-{i}")
        for i in range(4)
    ]

    for task in tasks:
        queue.enqueue(task)

    pool = WorkerPool(
        queue=queue,
        worker_count=4,
        task_handler=handler,
    )

    pool.start()

    # Wait until all four workers have entered the handler.
    started.wait(timeout=2.0)

    assert max_active_workers >= 2

    release.set()

    assert queue.join(timeout=3.0) is True

    pool.shutdown(wait=True)

    assert max_active_workers >= 2