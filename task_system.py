from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import ClassVar

from retry.policy import RetryPolicy

# ============================================================================
# Status
# ============================================================================


class TaskStatus(str, Enum):
    """
    Parent Task status.

    IMPORTANT:
        Parent Task is an aggregate object only.
        It is NOT a runtime execution unit and must never enter TaskQueue.
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


class ChapterTaskStatus(str, Enum):
    """
    ChapterTask is the only runtime execution unit.
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


# ============================================================================
# State machines
# ============================================================================


class TaskStateMachine:
    _valid_transitions: ClassVar[dict[TaskStatus, set[TaskStatus]]] = {
        TaskStatus.PENDING: {
            TaskStatus.RUNNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.RUNNING: {
            TaskStatus.SUCCESS,
            TaskStatus.FAILED,
            TaskStatus.RETRYING,
            TaskStatus.PAUSED,
            TaskStatus.CANCELLED,
        },
        TaskStatus.RETRYING: {
            TaskStatus.RUNNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.SUCCESS: set(),
        TaskStatus.FAILED: {
            TaskStatus.RETRYING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.PAUSED: {
            TaskStatus.RUNNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.CANCELLED: set(),
    }

    @classmethod
    def can_transition(
        cls,
        from_status: TaskStatus,
        to_status: TaskStatus,
    ) -> bool:
        return to_status in cls._valid_transitions.get(from_status, set())


class ChapterTaskStateMachine:
    _valid_transitions: ClassVar[
        dict[ChapterTaskStatus, set[ChapterTaskStatus]]
    ] = {
        ChapterTaskStatus.PENDING: {
            ChapterTaskStatus.RUNNING,
            ChapterTaskStatus.CANCELLED,
        },
        ChapterTaskStatus.RUNNING: {
            ChapterTaskStatus.SUCCESS,
            ChapterTaskStatus.FAILED,
            ChapterTaskStatus.RETRYING,
            ChapterTaskStatus.PAUSED,
            ChapterTaskStatus.CANCELLED,
        },
        ChapterTaskStatus.RETRYING: {
            ChapterTaskStatus.RUNNING,
            ChapterTaskStatus.CANCELLED,
        },
        ChapterTaskStatus.SUCCESS: set(),
        ChapterTaskStatus.FAILED: {
            ChapterTaskStatus.RETRYING,
            ChapterTaskStatus.CANCELLED,
        },
        ChapterTaskStatus.PAUSED: {
            ChapterTaskStatus.RUNNING,
            ChapterTaskStatus.CANCELLED,
        },
        ChapterTaskStatus.CANCELLED: set(),
    }

    @classmethod
    def can_transition(
        cls,
        from_status: ChapterTaskStatus,
        to_status: ChapterTaskStatus,
    ) -> bool:
        return to_status in cls._valid_transitions.get(from_status, set())


# ============================================================================
# Parent Task
# ============================================================================


@dataclass
class Task:
    """
    Parent Task / aggregate task.

    This object describes an entire book translation task.

    It MUST NOT be submitted to TaskQueue or WorkerPool.

    Parent status is eventually derived from persisted ChapterTask states by
    TaskRepository.refresh_task_progress().
    """

    task_id: str
    book_id: str
    total_chapters: int = 0

    status: TaskStatus = TaskStatus.PENDING

    completed_chapters: int = 0
    failed_chapters: int = 0

    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None

    error: str | None = None

    @classmethod
    def create_translation_task(
        cls,
        task_id: str,
        book_id: str,
        total_chapters: int,
    ) -> Task:
        return cls(
            task_id=task_id,
            book_id=book_id,
            total_chapters=total_chapters,
        )

    def transition_to(self, new_status: TaskStatus) -> None:
        if self.status == new_status:
            return

        if not TaskStateMachine.can_transition(
            self.status,
            new_status,
        ):
            raise ValueError(
                f"Invalid task state transition: "
                f"{self.status.value} -> {new_status.value}"
            )

        now = datetime.now(UTC)

        self.status = new_status
        self.updated_at = now

        if new_status == TaskStatus.RUNNING and self.started_at is None:
            self.started_at = now

        if new_status in {
            TaskStatus.SUCCESS,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }:
            self.finished_at = now

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "book_id": self.book_id,
            "total_chapters": self.total_chapters,
            "status": self.status.value,
            "completed_chapters": self.completed_chapters,
            "failed_chapters": self.failed_chapters,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "started_at": (
                self.started_at.isoformat()
                if self.started_at
                else None
            ),
            "finished_at": (
                self.finished_at.isoformat()
                if self.finished_at
                else None
            ),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> Task:
        task = cls(
            task_id=str(payload["task_id"]),
            book_id=str(payload["book_id"]),
            total_chapters=int(
                payload.get("total_chapters", 0)
            ),
            status=TaskStatus(
                str(
                    payload.get(
                        "status",
                        TaskStatus.PENDING.value,
                    )
                )
            ),
            completed_chapters=int(
                payload.get("completed_chapters", 0)
            ),
            failed_chapters=int(
                payload.get("failed_chapters", 0)
            ),
            error=(
                str(payload["error"])
                if payload.get("error") is not None
                else None
            ),
        )

        created_at = payload.get("created_at")
        if created_at:
            task.created_at = datetime.fromisoformat(
                str(created_at)
            )

        updated_at = payload.get("updated_at")
        if updated_at:
            task.updated_at = datetime.fromisoformat(
                str(updated_at)
            )

        started_at = payload.get("started_at")
        if started_at:
            task.started_at = datetime.fromisoformat(
                str(started_at)
            )

        finished_at = payload.get("finished_at")
        if finished_at:
            task.finished_at = datetime.fromisoformat(
                str(finished_at)
            )

        return task


# ============================================================================
# ChapterTask
# ============================================================================


@dataclass
class ChapterTask:
    """
    The ONLY runtime execution unit.

    Lifecycle:

        PENDING
            ↓
        RUNNING
            ├── SUCCESS
            ├── FAILED
            └── RETRYING → RUNNING
    """

    chapter_id: str
    task_id: str

    status: ChapterTaskStatus = ChapterTaskStatus.PENDING

    retry_count: int = 0

    created_at: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )
    updated_at: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )

    started_at: datetime | None = None
    finished_at: datetime | None = None

    error: str | None = None
    result_path: str | None = None

    @property
    def execution_id(self) -> str:
        return f"{self.task_id}:{self.chapter_id}"

    def transition_to(
        self,
        new_status: ChapterTaskStatus,
    ) -> None:
        if self.status == new_status:
            return

        if not ChapterTaskStateMachine.can_transition(
            self.status,
            new_status,
        ):
            raise ValueError(
                f"Invalid chapter state transition: "
                f"{self.status.value} -> {new_status.value}"
            )

        now = datetime.now(UTC)

        self.status = new_status
        self.updated_at = now

        if (
            new_status == ChapterTaskStatus.RUNNING
            and self.started_at is None
        ):
            self.started_at = now

        if new_status in {
            ChapterTaskStatus.SUCCESS,
            ChapterTaskStatus.FAILED,
            ChapterTaskStatus.CANCELLED,
        }:
            self.finished_at = now

    def mark_running(self) -> None:
        self.transition_to(
            ChapterTaskStatus.RUNNING
        )

    def mark_retrying(
        self,
        error: str | None = None,
    ) -> None:
        self.error = error
        self.retry_count += 1
        self.transition_to(
            ChapterTaskStatus.RETRYING
        )

    def mark_success(
        self,
        result_path: str | None = None,
    ) -> None:
        self.result_path = result_path
        self.error = None
        self.transition_to(
            ChapterTaskStatus.SUCCESS
        )

    def mark_failed(
        self,
        error: str,
    ) -> None:
        self.error = error
        self.transition_to(
            ChapterTaskStatus.FAILED
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "chapter_id": self.chapter_id,
            "task_id": self.task_id,
            "status": self.status.value,
            "retry_count": self.retry_count,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "started_at": (
                self.started_at.isoformat()
                if self.started_at
                else None
            ),
            "finished_at": (
                self.finished_at.isoformat()
                if self.finished_at
                else None
            ),
            "error": self.error,
            "result_path": self.result_path,
        }

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, object],
    ) -> ChapterTask:
        chapter_task = cls(
            chapter_id=str(payload["chapter_id"]),
            task_id=str(payload["task_id"]),
            status=ChapterTaskStatus(
                str(
                    payload.get(
                        "status",
                        ChapterTaskStatus.PENDING.value,
                    )
                )
            ),
            retry_count=int(
                payload.get("retry_count", 0)
            ),
            error=(
                str(payload["error"])
                if payload.get("error") is not None
                else None
            ),
            result_path=(
                str(payload["result_path"])
                if payload.get("result_path") is not None
                else None
            ),
        )

        created_at = payload.get("created_at")
        if created_at:
            chapter_task.created_at = datetime.fromisoformat(
                str(created_at)
            )

        updated_at = payload.get("updated_at")
        if updated_at:
            chapter_task.updated_at = datetime.fromisoformat(
                str(updated_at)
            )

        started_at = payload.get("started_at")
        if started_at:
            chapter_task.started_at = datetime.fromisoformat(
                str(started_at)
            )

        finished_at = payload.get("finished_at")
        if finished_at:
            chapter_task.finished_at = datetime.fromisoformat(
                str(finished_at)
            )

        return chapter_task


# ============================================================================
# Execution result
# ============================================================================


class TaskExecutionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    RETRY = "RETRY"


@dataclass(frozen=True)
class TaskExecutionResult:
    """
    Result returned by WorkerPool.handler.

    The handler does NOT perform retry.

    WorkerPool decides whether RETRY is actually allowed according to the
    single RetryPolicy configured for the WorkerPool.
    """

    status: TaskExecutionStatus
    error: str | None = None
    result_path: str | None = None

    @classmethod
    def success_result(
        cls,
        result_path: str | None = None,
    ) -> TaskExecutionResult:
        return cls(
            status=TaskExecutionStatus.SUCCESS,
            result_path=result_path,
        )

    @classmethod
    def retry_result(
        cls,
        error: str,
    ) -> TaskExecutionResult:
        return cls(
            status=TaskExecutionStatus.RETRY,
            error=error,
        )

    @classmethod
    def failure_result(
        cls,
        error: str,
    ) -> TaskExecutionResult:
        return cls(
            status=TaskExecutionStatus.FAILURE,
            error=error,
        )


# ============================================================================
# Handler contract
# ============================================================================


TaskHandler = Callable[
    [ChapterTask, "WorkerPool", str],
    TaskExecutionResult,
]


# ============================================================================
# TaskQueue
# ============================================================================


class TaskQueue:
    """
    Queue exclusively for ChapterTask.

    Contract:

        enqueue(ChapterTask)
            ↓
        dequeue()
            ↓
        handler()
            ↓
        task_done()

    Retry:

        current item
            ↓
        task_done()
            ↓
        requeue ChapterTask

    Therefore every dequeue() has exactly one corresponding task_done().
    """

    _WAKE_SENTINEL = object()

    def __init__(self) -> None:
        from queue import Queue

        self._queue: Queue[ChapterTask | object] = Queue()

        self._lock = threading.Lock()
        self._accepting = True

    def enqueue(
        self,
        chapter_task: ChapterTask,
    ) -> None:
        if not isinstance(chapter_task, ChapterTask):
            raise TypeError(
                "TaskQueue accepts ChapterTask only"
            )

        with self._lock:
            if not self._accepting:
                raise RuntimeError(
                    "TaskQueue is shut down and no longer accepts tasks"
                )

            self._queue.put(chapter_task)

    def requeue(
        self,
        chapter_task: ChapterTask,
    ) -> None:
        """
        Internal retry/recovery scheduling.

        Requeue is intentionally separate from enqueue so callers can make
        the distinction between new work and retry work explicit.
        """

        if not isinstance(chapter_task, ChapterTask):
            raise TypeError(
                "TaskQueue accepts ChapterTask only"
            )

        with self._lock:
            self._queue.put(chapter_task)

    def dequeue(
        self,
        timeout: float = 0.5,
    ) -> ChapterTask | None:
        try:
            item = self._queue.get(timeout=timeout)
        except Exception as exc:
            from queue import Empty

            if isinstance(exc, Empty):
                return None
            raise

        if item is self._WAKE_SENTINEL:
            self._queue.task_done()
            return None

        if not isinstance(item, ChapterTask):
            self._queue.task_done()
            raise TypeError(
                "TaskQueue contains a non-ChapterTask item"
            )

        return item

    def task_done(self) -> None:
        self._queue.task_done()

    def wake_workers(
        self,
        count: int,
    ) -> None:
        for _ in range(max(0, int(count))):
            self._queue.put(
                self._WAKE_SENTINEL
            )

    def shutdown(self) -> None:
        """
        Stop accepting new tasks.

        This method does NOT modify database state.
        """
        with self._lock:
            self._accepting = False

    def is_shutdown(self) -> bool:
        with self._lock:
            return not self._accepting

    def join(
        self,
        timeout: float | None = None,
    ) -> bool:
        if timeout is None:
            self._queue.join()
            return True

        deadline = (
            time.monotonic()
            + max(0.0, timeout)
        )

        while self._queue.unfinished_tasks > 0:
            remaining = (
                deadline - time.monotonic()
            )

            if remaining <= 0:
                return False

            time.sleep(
                min(0.05, remaining)
            )

        return True

    def size(self) -> int:
        return self._queue.qsize()

    def is_empty(self) -> bool:
        return self._queue.empty()


# ============================================================================
# WorkerPool
# ============================================================================


class WorkerPool:
    """
    Runtime execution engine.

    ONLY ChapterTask enters this pool.

    Contract:

        ChapterTask
            ↓
        TaskQueue
            ↓
        WorkerPool
            ↓
        handler(
            chapter_task,
            worker_pool,
            worker_id,
        )
            ↓
        TaskExecutionResult

    RetryPolicy belongs here.

    TranslationService does NOT retry.
    TaskEngine does NOT maintain a second retry policy.
    """

    def __init__(
        self,
        *,
        queue: TaskQueue,
        handler: TaskHandler,
        worker_count: int = 4,
        retry_policy: RetryPolicy | None = None,
        on_task_started: Callable[
            [ChapterTask, str],
            None,
        ]
        | None = None,
        on_task_retry: Callable[
            [ChapterTask, str, str],
            None,
        ]
        | None = None,
        on_task_success: Callable[
            [ChapterTask, str],
            None,
        ]
        | None = None,
        on_task_failed: Callable[
            [ChapterTask, str, str],
            None,
        ]
        | None = None,
    ) -> None:
        if worker_count <= 0:
            raise ValueError(
                "worker_count must be > 0"
            )

        self.queue = queue
        self.handler = handler
        self.worker_count = int(worker_count)

        self.retry_policy = (
            retry_policy
            if retry_policy is not None
            else RetryPolicy()
        )

        self.on_task_started = (
            on_task_started
        )
        self.on_task_retry = (
            on_task_retry
        )
        self.on_task_success = (
            on_task_success
        )
        self.on_task_failed = (
            on_task_failed
        )

        self._workers: list[
            threading.Thread
        ] = []

        self._stop_event = (
            threading.Event()
        )

        self._started = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return

        self._stop_event.clear()
        self._started = True
        self._workers = []

        for index in range(
            self.worker_count
        ):
            worker_id = (
                f"worker-{index}"
            )

            worker = threading.Thread(
                target=self.worker_loop,
                args=(worker_id,),
                name=worker_id,
                daemon=True,
            )

            self._workers.append(worker)
            worker.start()

    def shutdown(
        self,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> None:
        """
        Stop workers.

        No database status is changed here.

        The current ChapterTask is allowed to finish if its handler is already
        running. Workers do not take another queued task after stop is set.
        """

        if not self._started:
            return

        self._stop_event.set()

        self.queue.shutdown()

        self.queue.wake_workers(
            len(self._workers)
        )

        if wait:
            deadline = None

            if timeout is not None:
                deadline = (
                    time.monotonic()
                    + max(0.0, timeout)
                )

            for worker in self._workers:
                if deadline is None:
                    worker.join()
                    continue

                remaining = (
                    deadline
                    - time.monotonic()
                )

                if remaining <= 0:
                    break

                worker.join(
                    timeout=remaining
                )

        self._workers.clear()
        self._started = False

    def is_running(self) -> bool:
        return self._started

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------

    def worker_loop(
        self,
        worker_id: str,
    ) -> None:
        while True:
            if self._stop_event.is_set():
                return

            chapter_task = (
                self.queue.dequeue()
            )

            if chapter_task is None:
                continue

            try:
                self._notify_task_started(
                    chapter_task,
                    worker_id,
                )

                # A queued chapter may be new work or a retry.  Establish
                # the execution state immediately before invoking the
                # handler so both PENDING and RETRYING chapters can legally
                # complete with SUCCESS/FAILURE.
                if chapter_task.status in {
                    ChapterTaskStatus.PENDING,
                    ChapterTaskStatus.RETRYING,
                }:
                    chapter_task.mark_running()

                result = self.handler(
                    chapter_task,
                    self,
                    worker_id,
                )

                if not isinstance(
                    result,
                    TaskExecutionResult,
                ):
                    raise TypeError(
                        "Task handler must return "
                        "TaskExecutionResult"
                    )

                self._handle_result(
                    chapter_task,
                    result,
                    worker_id,
                )

            except Exception as exc:
                self._handle_unexpected_exception(
                    chapter_task,
                    exc,
                    worker_id,
                )

            finally:
                self.queue.task_done()

    # ------------------------------------------------------------------
    # Result handling
    # ------------------------------------------------------------------

    def _handle_result(
        self,
        chapter_task: ChapterTask,
        result: TaskExecutionResult,
        worker_id: str,
    ) -> None:
        if result.status == (
            TaskExecutionStatus.SUCCESS
        ):
            chapter_task.mark_success(
                result.result_path
            )

            self._notify_task_success(
                chapter_task,
                worker_id,
            )
            return

        if result.status == (
            TaskExecutionStatus.FAILURE
        ):
            error = (
                result.error
                or "Chapter task failed"
            )

            chapter_task.mark_failed(
                error
            )

            self._notify_task_failed(
                chapter_task,
                error,
                worker_id,
            )
            return

        if result.status == (
            TaskExecutionStatus.RETRY
        ):
            error = (
                result.error
                or "Chapter task requested retry"
            )

            self._handle_retry(
                chapter_task,
                error,
                worker_id,
            )
            return

        raise ValueError(
            f"Unknown TaskExecutionStatus: "
            f"{result.status}"
        )

    def _handle_retry(
        self,
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:
        attempt = (
            chapter_task.retry_count + 1
        )

        if self._should_retry(
            error=error,
            attempt=attempt,
        ):
            delay = self._retry_delay(
                retry_count=chapter_task.retry_count
            )

            chapter_task.mark_retrying(
                error
            )

            self._notify_task_retry(
                chapter_task,
                error,
                worker_id,
            )

            if delay > 0:
                time.sleep(delay)

            if self._stop_event.is_set():
                return

            self.queue.requeue(
                chapter_task
            )
            return

        chapter_task.mark_failed(
            error
        )

        self._notify_task_failed(
            chapter_task,
            error,
            worker_id,
        )

    def _should_retry(
        self,
        *,
        error: str,
        attempt: int,
    ) -> bool:
        return bool(
            self.retry_policy.should_retry(
                error,
                attempt=attempt,
            )
        )

    def _retry_delay(
        self,
        *,
        retry_count: int,
    ) -> float:
        return max(
            0.0,
            float(
                self.retry_policy.next_delay(
                    retry_count=retry_count
                )
            ),
        )

    # ------------------------------------------------------------------
    # Unexpected exceptions
    # ------------------------------------------------------------------

    def _handle_unexpected_exception(
        self,
        chapter_task: ChapterTask,
        exc: Exception,
        worker_id: str,
    ) -> None:
        """
        Unexpected handler exceptions are NOT automatically retried.

        Retryable execution failures should be represented by the handler as:

            TaskExecutionResult.retry_result(...)

        This keeps the retry boundary explicit and prevents WorkerPool from
        guessing whether an arbitrary Python exception is transient.
        """

        error = str(exc)

        try:
            chapter_task.mark_failed(
                error
            )
        except ValueError:
            chapter_task.error = error

        self._notify_task_failed(
            chapter_task,
            error,
            worker_id,
        )

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------

    def _notify_task_started(
        self,
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:
        if self.on_task_started is None:
            return

        try:
            self.on_task_started(
                chapter_task,
                worker_id,
            )
        except Exception:
            pass

    def _notify_task_retry(
        self,
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:
        if self.on_task_retry is None:
            return

        try:
            self.on_task_retry(
                chapter_task,
                error,
                worker_id,
            )
        except Exception:
            pass

    def _notify_task_success(
        self,
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:
        if self.on_task_success is None:
            return

        try:
            self.on_task_success(
                chapter_task,
                worker_id,
            )
        except Exception:
            pass

    def _notify_task_failed(
        self,
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:
        if self.on_task_failed is None:
            return

        try:
            self.on_task_failed(
                chapter_task,
                error,
                worker_id,
            )
        except Exception:
            pass


# ============================================================================
# TaskEngine
# ============================================================================


class TaskEngine:
    """
    Application-level lifecycle coordinator.

    TaskEngine does NOT execute Task.

    TaskEngine creates and owns WorkerPool.
    WorkerPool executes ChapterTask.

    There is exactly one execution handler contract:

        handler(
            chapter_task,
            worker_pool,
            worker_id,
        ) -> TaskExecutionResult
    """

    def __init__(
        self,
        queue: TaskQueue,
        *,
        handler: TaskHandler,
        logger: StructuredLogger | None = None,
        worker_count: int = 1,
        retry_policy: RetryPolicy | None = None,
        stop_event_timeout_seconds: float = 5.0,
    ) -> None:
        self.queue = queue
        self.handler = handler
        self.logger = (
            logger
            or StructuredLogger()
        )

        self.worker_count = max(
            1,
            int(worker_count),
        )

        self.retry_policy = (
            retry_policy
            if retry_policy is not None
            else RetryPolicy()
        )

        self.stop_event_timeout_seconds = max(
            0.0,
            float(
                stop_event_timeout_seconds
            ),
        )

        self._worker_pool: (
            WorkerPool | None
        ) = None

        self._started = False
        self._stopped = False

        self._stop_event = (
            threading.Event()
        )

        self._signal_handlers: list[
            tuple[int, object]
        ] = []

    @property
    def worker_pool(
        self,
    ) -> WorkerPool | None:
        return self._worker_pool

    @property
    def is_stopped(self) -> bool:
        return self._stopped

    def start(self) -> bool:
        if self._started:
            return True

        self._stopped = False
        self._stop_event.clear()

        self._worker_pool = WorkerPool(
            queue=self.queue,
            handler=self.handler,
            worker_count=self.worker_count,
            retry_policy=self.retry_policy,
            on_task_started=(
                self._on_task_started
            ),
            on_task_retry=(
                self._on_task_retry
            ),
            on_task_success=(
                self._on_task_success
            ),
            on_task_failed=(
                self._on_task_failed
            ),
        )

        self._worker_pool.start()

        self._started = True

        self.logger.log(
            level="INFO",
            event="engine_started",
            worker_id="engine",
        )

        self._register_signal_handlers()

        return True

    def submit(
        self,
        chapter_task: ChapterTask,
    ) -> None:
        """
        Submit a ChapterTask.

        Parent Task is deliberately rejected by TaskQueue.
        """
        self.queue.enqueue(
            chapter_task
        )

    def request_shutdown(self) -> bool:
        self._stop_event.set()

        self.logger.log(
            level="INFO",
            event="shutdown_requested",
            worker_id="engine",
        )

        return True

    def shutdown(
        self,
        *,
        wait: bool = True,
        cancel_pending: bool = False,
    ) -> bool:
        _ = cancel_pending

        if not self._started:
            return True

        self.request_shutdown()

        if self._worker_pool is not None:
            self._worker_pool.shutdown(
                wait=wait,
                timeout=(
                    self.stop_event_timeout_seconds
                    if wait
                    else None
                ),
            )

        self._stopped = True
        self._started = False

        self.logger.log(
            level="INFO",
            event="shutdown_complete",
            worker_id="engine",
        )

        self._restore_signal_handlers()

        return True

    # ------------------------------------------------------------------
    # Lifecycle callbacks
    # ------------------------------------------------------------------

    def _on_task_started(
        self,
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:
        self.logger.log(
            level="INFO",
            event="chapter_task_started",
            task_id=chapter_task.task_id,
            chapter_id=chapter_task.chapter_id,
            worker_id=worker_id,
            attempt=(
                chapter_task.retry_count + 1
            ),
        )

    def _on_task_retry(
        self,
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:
        self.logger.log(
            level="WARNING",
            event="chapter_task_retry",
            task_id=chapter_task.task_id,
            chapter_id=chapter_task.chapter_id,
            worker_id=worker_id,
            attempt=chapter_task.retry_count,
            error=error,
        )

    def _on_task_success(
        self,
        chapter_task: ChapterTask,
        worker_id: str,
    ) -> None:
        self.logger.log(
            level="INFO",
            event="chapter_task_success",
            task_id=chapter_task.task_id,
            chapter_id=chapter_task.chapter_id,
            worker_id=worker_id,
            attempt=(
                chapter_task.retry_count + 1
            ),
        )

    def _on_task_failed(
        self,
        chapter_task: ChapterTask,
        error: str,
        worker_id: str,
    ) -> None:
        self.logger.log(
            level="ERROR",
            event="chapter_task_failed",
            task_id=chapter_task.task_id,
            chapter_id=chapter_task.chapter_id,
            worker_id=worker_id,
            attempt=(
                chapter_task.retry_count + 1
            ),
            error=error,
        )

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------

    def _register_signal_handlers(self) -> None:
        for sig in (
            getattr(signal, "SIGINT", None),
            getattr(signal, "SIGTERM", None),
        ):
            if sig is None:
                continue

            try:
                previous = signal.getsignal(
                    sig
                )
            except (
                AttributeError,
                ValueError,
            ):
                continue

            self._signal_handlers.append(
                (sig, previous)
            )

            try:
                signal.signal(
                    sig,
                    self._handle_signal,
                )
            except (
                AttributeError,
                ValueError,
            ):
                continue

    def _restore_signal_handlers(self) -> None:
        for sig, handler in (
            self._signal_handlers
        ):
            try:
                signal.signal(
                    sig,
                    handler,
                )
            except (
                AttributeError,
                ValueError,
            ):
                continue

        self._signal_handlers.clear()

    def _handle_signal(
        self,
        signum: int,
        frame: object,
    ) -> None:
        _ = signum, frame
        self.request_shutdown()


# ============================================================================
# Observability
# ============================================================================


class StructuredLogger:
    """Minimal thread-safe structured logger."""

    def __init__(self) -> None:
        self.records: list[
            dict[str, object]
        ] = []

        self._lock = (
            threading.Lock()
        )

    def log(
        self,
        *,
        level: str,
        event: str,
        task_id: str | None = None,
        chapter_id: str | None = None,
        worker_id: str | None = None,
        key_id: str | None = None,
        attempt: int | None = None,
        duration: float | None = None,
        error: str | None = None,
        **extra: object,
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "timestamp": datetime.now(
                UTC
            ).isoformat(),
            "level": level,
            "event": event,
            "task_id": task_id,
            "chapter_id": chapter_id,
            "worker_id": worker_id,
            "key_id": key_id,
            "attempt": attempt,
            "duration": duration,
            "error": error,
            **extra,
        }

        with self._lock:
            self.records.append(
                record
            )

        return record


# ============================================================================
# Progress model
# ============================================================================


class TaskProgressTracker:
    """
    In-memory progress helper.

    This is NOT the source of truth for Parent Task status.

    The authoritative Parent Task status must eventually come from:

        ChapterRepository
            ↓
        TaskRepository.refresh_task_progress()
            ↓
        Task
    """

    def __init__(
        self,
        total_chapters: int = 0,
    ) -> None:
        self.total_chapters = max(
            0,
            int(total_chapters),
        )

        self.completed_chapters = 0
        self.failed_chapters = 0

        self._completed_ids: set[str] = set()
        self._failed_ids: set[str] = set()

        self._lock = (
            threading.Lock()
        )

    def record_success(
        self,
        chapter_id: str | None = None,
    ) -> dict[str, object]:
        with self._lock:
            if (
                chapter_id is not None
                and chapter_id
                in self._completed_ids
            ):
                return self._snapshot_unlocked()

            if chapter_id is not None:
                self._completed_ids.add(
                    chapter_id
                )

            self.completed_chapters += 1

            return self._snapshot_unlocked()

    def record_failure(
        self,
        chapter_id: str | None = None,
        error: str | None = None,
    ) -> dict[str, object]:
        _ = error

        with self._lock:
            if (
                chapter_id is not None
                and chapter_id
                in self._failed_ids
            ):
                return self._snapshot_unlocked()

            if chapter_id is not None:
                self._failed_ids.add(
                    chapter_id
                )

            self.failed_chapters += 1

            return self._snapshot_unlocked()

    def snapshot(
        self,
    ) -> dict[str, object]:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(
        self,
    ) -> dict[str, object]:
        total = self.total_chapters

        progress = (
            0.0
            if total <= 0
            else min(
                1.0,
                self.completed_chapters
                / total,
            )
        )

        return {
            "total_chapters": total,
            "completed_chapters": (
                self.completed_chapters
            ),
            "failed_chapters": (
                self.failed_chapters
            ),
            "progress": progress,
        }


# ============================================================================
# Error classification
# ============================================================================


class ErrorClassification(str, Enum):
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"





__all__ = [
    "ChapterTask",
    "ChapterTaskStateMachine",
    "ChapterTaskStatus",
    "ErrorClassification",
    "RetryPolicy",
    "StructuredLogger",
    "Task",
    "TaskEngine",
    "TaskExecutionResult",
    "TaskExecutionStatus",
    "TaskHandler",
    "TaskProgressTracker",
    "TaskQueue",
    "TaskStateMachine",
    "TaskStatus",
    "WorkerPool",
]


class APIKeyStatus(str, Enum):
    """
    Runtime state of an API key.
    """

    ACTIVE = "ACTIVE"

    COOLDOWN = "COOLDOWN"

    FAILED = "FAILED"

    DISABLED = "DISABLED"


@dataclass
class APIKey:
    """
    Runtime API key state.

    This object represents one configured external
    translation API key.

    It does not perform API requests.

    APIKeyPool owns lifecycle management such as:
        - selection
        - cooldown
        - disable
        - success/failure statistics
    """

    key_id: str

    api_key: str

    status: APIKeyStatus = (
        APIKeyStatus.ACTIVE
    )

    request_count: int = 0

    success_count: int = 0

    failure_count: int = 0

    last_used_at: datetime | None = None

    cooldown_until: datetime | None = None
