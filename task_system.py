from __future__ import annotations

import json
import random
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


class ChapterTaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


class TaskStateMachine:
    _valid_transitions: ClassVar = {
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
        TaskStatus.RETRYING: {TaskStatus.RUNNING, TaskStatus.CANCELLED},
        TaskStatus.SUCCESS: set(),
        TaskStatus.FAILED: {TaskStatus.RETRYING, TaskStatus.CANCELLED},
        TaskStatus.PAUSED: {TaskStatus.RUNNING, TaskStatus.CANCELLED},
        TaskStatus.CANCELLED: set(),
    }

    @classmethod
    def can_transition(cls, from_status: TaskStatus, to_status: TaskStatus) -> bool:
        return to_status in cls._valid_transitions.get(from_status, set())


@dataclass
class Task:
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
    retry_count: int = 0
    chapter_ids: list[str] = field(default_factory=list)

    def create_translation_task(
        task_id: str,
        book_id: str,
        total_chapters: int,
    ):
        task = Task(
            task_id=task_id,
            book_id=book_id,
            total_chapters=total_chapters,
            status=TaskStatus.PENDING,
        )

        return task

    def transition_to(self, new_status: TaskStatus) -> None:
        if not TaskStateMachine.can_transition(self.status, new_status):
            raise ValueError(
                f"Invalid state transition: {self.status.value} -> {new_status.value}"
            )
        self.status = new_status

        if new_status == TaskStatus.RUNNING and self.started_at is None:
            self.started_at = datetime.now(UTC)
        if new_status in {TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            self.finished_at = datetime.now(UTC)
        self.updated_at = datetime.now(UTC)

    def mark_chapter_completed(self, chapter_id: str) -> None:
        if chapter_id in self.chapter_ids:
            return

        self.chapter_ids.append(chapter_id)
        self.completed_chapters += 1

        if self.total_chapters > 0 and self.completed_chapters >= self.total_chapters:
            if self.status != TaskStatus.SUCCESS:
                self.transition_to(TaskStatus.SUCCESS)

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "book_id": self.book_id,
            "status": self.status.value,
            "total_chapters": self.total_chapters,
            "completed_chapters": self.completed_chapters,
            "failed_chapters": self.failed_chapters,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "error": self.error,
            "retry_count": self.retry_count,
            "chapter_ids": self.chapter_ids,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> Task:
        obj = cls(
            task_id=str(payload["task_id"]),
            book_id=str(payload["book_id"]),
            total_chapters=int(payload.get("total_chapters", 0)),
            status=TaskStatus(str(payload.get("status", TaskStatus.PENDING.value))),
            completed_chapters=int(payload.get("completed_chapters", 0)),
            failed_chapters=int(payload.get("failed_chapters", 0)),
            error=payload.get("error"),
            retry_count=int(payload.get("retry_count", 0)),
            chapter_ids=list(payload.get("chapter_ids", [])),
        )

        created_at = payload.get("created_at")
        if created_at:
            obj.created_at = datetime.fromisoformat(str(created_at))

        updated_at = payload.get("updated_at")
        if updated_at:
            obj.updated_at = datetime.fromisoformat(str(updated_at))
        started_at = payload.get("started_at")
        if started_at:
            obj.started_at = datetime.fromisoformat(str(started_at))

        finished_at = payload.get("finished_at")
        if finished_at:
            obj.finished_at = datetime.fromisoformat(str(finished_at))

        return obj


@dataclass
class ChapterTask:
    chapter_id: str
    task_id: str
    status: ChapterTaskStatus = ChapterTaskStatus.PENDING
    retry_count: int = 0

    started_at: datetime | None = None
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None

    error: str | None = None
    result_path: str | None = None

    def transition_to(
        self,
        new_status: ChapterTaskStatus,
    ) -> None:
        valid = {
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

        if new_status not in valid.get(
            self.status,
            set(),
        ):
            raise ValueError(
                f"Invalid chapter state transition: "
                f"{self.status.value} -> {new_status.value}"
            )

        now = datetime.now(UTC)

        self.status = new_status
        self.updated_at = now

        if new_status == ChapterTaskStatus.RUNNING and self.started_at is None:
            self.started_at = now

        if new_status in {
            ChapterTaskStatus.SUCCESS,
            ChapterTaskStatus.FAILED,
            ChapterTaskStatus.CANCELLED,
        }:
            self.finished_at = now

    def to_dict(self) -> dict[str, object]:
        return {
            "chapter_id": self.chapter_id,
            "task_id": self.task_id,
            "status": self.status.value,
            "retry_count": self.retry_count,
            "started_at": (self.started_at.isoformat() if self.started_at else None),
            "finished_at": (self.finished_at.isoformat() if self.finished_at else None),
            "error": self.error,
            "result_path": self.result_path,
            "updated_at": (self.updated_at.isoformat() if self.updated_at else None),
        }

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, object],
    ) -> ChapterTask:
        obj = cls(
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
                payload.get(
                    "retry_count",
                    0,
                )
            ),
            error=payload.get("error"),
            result_path=payload.get("result_path"),
        )

        started_at = payload.get("started_at")

        if started_at:
            obj.started_at = datetime.fromisoformat(str(started_at))

        finished_at = payload.get("finished_at")

        if finished_at:
            obj.finished_at = datetime.fromisoformat(str(finished_at))

        updated_at = payload.get("updated_at")

        if updated_at:
            obj.updated_at = datetime.fromisoformat(str(updated_at))

        return obj


class JsonTaskRepository:
    """A lightweight repository for the first refactor stage.

    It keeps the current JSON-based output model, but centralizes task persistence
    behind a repository interface so the rest of the system can evolve without
    reading JSON files directly.
    """

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.file_path.exists():
            self._write_state({"tasks": {}, "chapters": {}})

    def _load_state(self) -> dict[str, dict[str, dict[str, object]]]:
        try:
            with self.file_path.open("r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            payload = {"tasks": {}, "chapters": {}}
        if not isinstance(payload, dict):
            payload = {"tasks": {}, "chapters": {}}
        payload.setdefault("tasks", {})
        payload.setdefault("chapters", {})
        return payload

    def _write_state(self, payload: dict[str, dict[str, dict[str, object]]]) -> None:
        with self.file_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)

    def save_task(self, task: Task) -> None:
        state = self._load_state()
        state["tasks"][task.task_id] = task.to_dict()
        self._write_state(state)

    def save_chapter_task(self, chapter_task: ChapterTask) -> None:
        state = self._load_state()
        key = f"{chapter_task.task_id}:{chapter_task.chapter_id}"
        state["chapters"][key] = chapter_task.to_dict()
        self._write_state(state)

    def get_task(self, task_id: str) -> Task | None:
        state = self._load_state()
        payload = state["tasks"].get(task_id)
        if not payload:
            return None
        return Task.from_dict(payload)

    def get_chapter_task(self, task_id: str, chapter_id: str) -> ChapterTask | None:
        state = self._load_state()
        payload = state["chapters"].get(f"{task_id}:{chapter_id}")
        if not payload:
            return None
        return ChapterTask.from_dict(payload)

    def list_tasks(self) -> list[Task]:
        state = self._load_state()
        return [Task.from_dict(task) for task in state["tasks"].values()]


class ErrorClassification(str, Enum):
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"


class RetryPolicy:
    """Centralized retry and backoff policy."""

    def __init__(
        self,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        max_retries: int = 3,
        jitter_ratio: float = 0.2,
    ) -> None:
        self.base_delay = max(0.0, float(base_delay))
        self.max_delay = max(self.base_delay, float(max_delay))
        self.max_retries = max(0, int(max_retries))
        self.jitter_ratio = max(0.0, float(jitter_ratio))

    def classify_error(self, error_message: str) -> ErrorClassification:
        text = (error_message or "").lower()

        # Permanent errors must be checked first.
        permanent_markers = {
            "400",
            "bad request",
            "malformed",
            "invalid request",
            "401",
            "unauthorized",
            "invalid api key",
            "authentication",
            "403",
            "forbidden",
            "404",
            "not found",
        }

        if any(marker in text for marker in permanent_markers):
            return ErrorClassification.PERMANENT

        transient_markers = {
            "timeout",
            "timed out",
            "rate limit",
            "429",
            "too many requests",
            "connection error",
            "connection reset",
            "connection refused",
            "temporary",
            "502",
            "503",
            "504",
            "service unavailable",
            "network",
        }

        if any(marker in text for marker in transient_markers):
            return ErrorClassification.TRANSIENT

        # Unknown errors are NOT automatically retryable.
        return ErrorClassification.PERMANENT

    def should_retry(
        self,
        error_message: str,
        retry_count: int | None = None,
        *,
        attempt: int | None = None,
    ) -> bool:
        """
        Determine whether a failed request should be retried.

        retry_count:
            Number of retries that have already happened.

        attempt:
            1-based request attempt number.

        Examples with max_retries=3:

            retry_count=0 -> retry
            retry_count=1 -> retry
            retry_count=2 -> retry
            retry_count=3 -> stop

            attempt=1 -> retry
            attempt=2 -> retry
            attempt=3 -> retry
            attempt=4 -> stop
        """

        if retry_count is None:
            if attempt is None:
                raise TypeError("should_retry() requires either retry_count or attempt")

            retry_count = max(0, attempt - 1)

        if retry_count >= self.max_retries:
            return False

        return self.classify_error(error_message) == ErrorClassification.TRANSIENT

    def next_delay(
        self,
        retry_count: int | None = None,
        retry_after: float | None = None,
        *,
        attempt: int | None = None,
    ) -> float:
        """
        Calculate the delay before the next retry.

        retry_count:
            Number of retries already scheduled.

        attempt:
            Backward-compatible alias for retry_count.
        """

        if retry_count is None:
            retry_count = attempt if attempt is not None else 0

        if retry_after is not None:
            return max(0.0, float(retry_after))

        exponent = max(0, int(retry_count))

        raw_delay = min(
            self.base_delay * (2**exponent),
            self.max_delay,
        )

        jitter = raw_delay * self.jitter_ratio * random.uniform(0.0, 1.0)

        return min(
            self.max_delay,
            raw_delay + jitter,
        )


class RateLimiter:
    """A simple per-window limiter used to control request throughput."""

    def __init__(self, max_requests: int = 10, per_seconds: float = 1.0) -> None:
        self.max_requests = max_requests
        self.per_seconds = per_seconds
        self._window_start = time.monotonic()
        self._requests = 0
        self._lock = threading.Lock()

    def acquire(self) -> bool:

        with self._lock:
            now = time.monotonic()
            if now - self._window_start >= self.per_seconds:
                self._window_start = now
                self._requests = 0

            if self._requests >= self.max_requests:
                return False

            self._requests += 1
            return True

    def retry_after_seconds(self) -> float:
        with self._lock:
            elapsed = time.monotonic() - self._window_start
            remaining = max(0.0, self.per_seconds - elapsed)
            if remaining <= 0:
                return 0.0
            return remaining


class TranslationClient:
    """Thin client boundary for upstream translation requests.

    The real project still uses a richer HTTP client in the loader/translator layer,
    but this minimal version keeps the refactor stage testable and keeps the
    service layer responsible for retries and key selection.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key
        self.model = model

    def translate(
        self,
        text: str,
        *,
        api_key: str | None = None,
        model: str | None = None,
        task_id: str | None = None,
        chapter_id: str | None = None,
        **kwargs: object,
    ) -> str:
        _ = task_id, chapter_id, kwargs
        if api_key is None:
            api_key = self.api_key
        if not text:
            return text
        if model is None:
            model = self.model
        if api_key is None:
            raise RuntimeError("Translation API key is required")
        return str(text)


class TranslationService:
    """Service layer that owns retry, throttling, and key selection."""

    def __init__(
        self,
        client: TranslationClient,
        key_pool: APIKeyPool,
        retry_policy: RetryPolicy,
        rate_limiter: RateLimiter,
    ) -> None:
        self.client = client
        self.key_pool = key_pool
        self.retry_policy = retry_policy
        self.rate_limiter = rate_limiter
        self.retry_attempts = 0

    def translate(
        self,
        text: str,
        *,
        task_id: str | None = None,
        chapter_id: str | None = None,
        **kwargs: object,
    ) -> str:
        self.retry_attempts = 0

        while True:
            if not self.rate_limiter.acquire():
                time.sleep(self.rate_limiter.retry_after_seconds())
                continue

            key = self.key_pool.acquire_key()

            if key is None:
                raise RuntimeError("No active API keys available for translation")

            try:
                self.retry_attempts += 1

                return self.client.translate(
                    text,
                    api_key=key.api_key,
                    task_id=task_id,
                    chapter_id=chapter_id,
                    **kwargs,
                )

            except Exception as exc:
                error_message = str(exc)

                self.key_pool.handle_error(
                    key.key_id,
                    error_message,
                )

                if self.retry_policy.should_retry(
                    error_message,
                    attempt=self.retry_attempts,
                ):
                    delay = self.retry_policy.next_delay(
                        retry_count=self.retry_attempts - 1
                    )
                    time.sleep(delay)
                    continue

                raise


class APIKeyStatus(str, Enum):
    ACTIVE = "ACTIVE"
    COOLDOWN = "COOLDOWN"
    FAILED = "FAILED"
    DISABLED = "DISABLED"


@dataclass
class APIKey:
    key_id: str
    api_key: str
    status: APIKeyStatus = APIKeyStatus.ACTIVE
    request_count: int = 0
    failure_count: int = 0
    last_used_at: datetime | None = None
    cooldown_until: datetime | None = None
    concurrency_limit: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "key_id": self.key_id,
            "api_key": self.api_key,
            "status": self.status.value,
            "request_count": self.request_count,
            "failure_count": self.failure_count,
            "last_used_at": self.last_used_at.isoformat()
            if self.last_used_at
            else None,
            "cooldown_until": self.cooldown_until.isoformat()
            if self.cooldown_until
            else None,
            "concurrency_limit": self.concurrency_limit,
        }


class APIKeyPool:
    """Single-process key pool with cooldown and failure tracking."""

    def __init__(self, configs: list[dict[str, str]] | None = None) -> None:
        self._keys: dict[str, APIKey] = {}
        self._lock = threading.Lock()
        configs = configs or []
        for config in configs:
            key_id = config.get("key_id") or config.get("api_key")
            if not key_id:
                continue
            self._keys[key_id] = APIKey(
                key_id=key_id,
                api_key=config.get("api_key", ""),
                status=APIKeyStatus.ACTIVE,
            )

    def get_key(self, key_id: str) -> APIKey | None:
        with self._lock:
            return self._keys.get(key_id)

    def acquire_key(self) -> APIKey | None:
        with self._lock:
            now = datetime.now(UTC)
            for key in self._keys.values():
                if key.status == APIKeyStatus.DISABLED:
                    continue
                if key.status == APIKeyStatus.FAILED:
                    continue
                if (
                    key.status == APIKeyStatus.COOLDOWN
                    and key.cooldown_until
                    and key.cooldown_until > now
                ):
                    continue
                if (
                    key.status == APIKeyStatus.COOLDOWN
                    and key.cooldown_until
                    and key.cooldown_until <= now
                ):
                    key.status = APIKeyStatus.ACTIVE
                key.request_count += 1
                key.last_used_at = now
                return key
        return None

    def handle_error(self, key_id: str, error_message: str) -> None:
        with self._lock:
            key = self._keys.get(key_id)
            if key is None:
                return
            key.failure_count += 1
            if (
                "429" in (error_message or "")
                or "too many requests" in (error_message or "").lower()
            ):
                key.status = APIKeyStatus.COOLDOWN
                key.cooldown_until = datetime.now(UTC) + timedelta(seconds=60)
                return
            if (
                "401" in (error_message or "")
                or "unauthorized" in (error_message or "").lower()
            ):
                key.status = APIKeyStatus.FAILED
                return
            key.status = APIKeyStatus.COOLDOWN
            key.cooldown_until = datetime.now(UTC) + timedelta(seconds=15)

    def list_keys(self) -> list[APIKey]:
        with self._lock:
            return list(self._keys.values())


class IdempotentResultStore:
    """Chapter-scoped result storage with first-write-wins semantics.

    This provides the minimal at-least-once + idempotent result storage rule for
    the refactor: repeated writes for the same task/chapter pair are ignored after
    the first successful persistence.
    """

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        if not self.file_path.exists():
            self._write_state({})

    def _load_state(self) -> dict[str, dict[str, object]]:
        try:
            with self.file_path.open("r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return payload

    def _write_state(self, payload: dict[str, dict[str, object]]) -> None:
        with self.file_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)

    def write_if_absent(
        self, task_id: str, chapter_id: str, payload: dict[str, object]
    ) -> bool:
        key = f"{task_id}:{chapter_id}"
        with self._lock:
            state = self._load_state()
            if key in state:
                return False
            state[key] = payload
            self._write_state(state)
            return True

    def get_result(self, task_id: str, chapter_id: str) -> dict[str, object] | None:
        state = self._load_state()
        return state.get(f"{task_id}:{chapter_id}")


from queue import Empty, Queue
from typing import TypeVar

T = TypeVar("T")


class TaskQueue[T]:
    """
    Thread-safe blocking FIFO queue.

    The queue contains runtime execution units.

    In the current architecture:
        T = ChapterTask
    """

    _WAKE_SENTINEL = object()

    def __init__(self) -> None:
        self._queue: Queue[T | object] = Queue()

    def enqueue(self, task: T) -> None:
        """
        Add a real runtime task.
        """
        self._queue.put(task)

    def dequeue(
        self,
        timeout: float = 0.5,
    ) -> T | None:
        """
        Get a real task.

        Shutdown sentinels are consumed internally and
        returned as None.
        """
        try:
            item = self._queue.get(timeout=timeout)

        except Empty:
            return None

        if item is self._WAKE_SENTINEL:
            self._queue.task_done()
            return None

        return item  # type: ignore[return-value]

    def wake_workers(
        self,
        count: int = 1,
    ) -> None:
        """
        Wake blocked workers without enqueueing real work.
        """
        count = max(0, int(count))

        for _ in range(count):
            self._queue.put(self._WAKE_SENTINEL)

    def task_done(self) -> None:
        """
        Mark one real task as completed.
        """
        self._queue.task_done()

    def join(
        self,
        timeout: float | None = None,
    ) -> bool:
        """
        Wait until all queued items have been marked done.
        """
        if timeout is None:
            self._queue.join()
            return True

        deadline = time.monotonic() + max(
            0.0,
            timeout,
        )

        while self._queue.unfinished_tasks > 0:
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                return False

            time.sleep(
                min(
                    0.05,
                    remaining,
                )
            )

        return True

    def size(self) -> int:
        """
        Number of currently queued items.

        Sentinel values are only inserted during shutdown.
        """
        return self._queue.qsize()

    def is_empty(self) -> bool:
        return self._queue.empty()


@dataclass(frozen=True)
class TaskExecutionResult:
    """
    Result returned by a task handler.

    The handler decides the semantic outcome.
    WorkerPool decides whether retry budget remains.
    """

    success: bool
    retry: bool = False
    error: str | None = None

    @classmethod
    def success_result(cls) -> TaskExecutionResult:
        return cls(
            success=True,
            retry=False,
            error=None,
        )

    @classmethod
    def retry_result(
        cls,
        error: str | None = None,
    ) -> TaskExecutionResult:
        return cls(
            success=False,
            retry=True,
            error=error,
        )

    @classmethod
    def failure_result(
        cls,
        error: str | None = None,
    ) -> TaskExecutionResult:
        return cls(
            success=False,
            retry=False,
            error=error,
        )


class WorkerPool:
    """
    Fixed-size worker pool.

    Responsibilities:

    - consume tasks from TaskQueue
    - transition task state
    - execute task handler
    - handle success / retry / permanent failure
    - maintain worker lifecycle
    - support graceful shutdown

    TaskExecutionResult is the preferred mechanism for explicitly
    distinguishing success, retry, and permanent failure.

    For backward compatibility, unexpected handler exceptions are
    retried within the configured retry budget.
    """

    def __init__(
        self,
        queue: TaskQueue,
        worker_count: int = 1,
        task_handler: Callable[..., TaskExecutionResult] | None = None,
        max_retries: int = 3,
        logger: StructuredLogger | None = None,
        retry_policy: RetryPolicy | None = None,
        on_task_started: Callable[[object], None] | None = None,
        on_task_retry: Callable[[object, str | None], None] | None = None,
        on_task_success: Callable[[object], None] | None = None,
        on_task_failed: Callable[[object, str | None], None] | None = None,
    ):
        self.queue = queue
        self.worker_count = max(1, int(worker_count))
        self.max_retries = max(0, int(max_retries))

        self.task_handler = task_handler or self._default_task_handler

        self.logger = logger

        self.retry_policy = retry_policy or RetryPolicy(max_retries=self.max_retries)

        self.on_task_started = on_task_started
        self.on_task_retry = on_task_retry
        self.on_task_success = on_task_success
        self.on_task_failed = on_task_failed

        self._threads = []
        self._stop_event = threading.Event()

        self._started = False
        self._stopped = False

        self._lock = threading.Lock()

        self._processed_count = 0
        self._success_count = 0
        self._failed_count = 0
        self._retry_count = 0

    def _notify_task_update(
        self,
        task: object,
    ) -> None:
        """
        Notify the persistence layer that task state changed.

        WorkerPool does not know anything about SQLite.
        """

        if self.on_task_update is None:
            return

        try:
            self.on_task_update(task)

        except Exception as exc:
            self._log(
                level="ERROR",
                event="task_persistence_error",
                task=task,
                error=str(exc),
            )

            # Persistence failure should not silently disappear.
            #
            # However, we do not raise here because raising would turn a
            # successful translation into a retryable worker exception.

    # ---------------------------------------------------------
    # Default handler
    # ---------------------------------------------------------

    @staticmethod
    def _default_task_handler(
        task: Task,
        pool: WorkerPool,
    ) -> TaskExecutionResult:
        return TaskExecutionResult.success_result()

    def _log(
        self,
        *,
        level: str,
        event: str,
        task: object | None = None,
        error: str | None = None,
        **extra: object,
    ) -> None:
        if self.logger is None:
            return

        task_id = getattr(task, "task_id", None)
        chapter_id = getattr(task, "chapter_id", None)
        retry_count = getattr(task, "retry_count", None)

        self.logger.log(
            level=level,
            event=event,
            task_id=task_id,
            chapter_id=chapter_id,
            worker_id=threading.current_thread().name,
            attempt=retry_count,
            error=error,
            **extra,
        )

    # ---------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started:
                return

            self._started = True
            self._stopped = False
            self._stop_event.clear()

            self._threads = []

            for index in range(self.worker_count):
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"WorkerPool-{index}",
                    daemon=True,
                )

                self._threads.append(thread)
                thread.start()

    def shutdown(
        self,
        wait: bool = True,
        cancel_pending: bool = False,
    ) -> None:
        """
        Stop workers gracefully.

        Existing running tasks are allowed to finish.

        cancel_pending=True removes queued tasks that have not started.
        """

        self._stop_event.set()

        if cancel_pending:
            self._cancel_pending_tasks()

        # Wake blocked workers.
        self.queue.wake_workers(self.worker_count)

        if wait:
            for thread in self._threads:
                thread.join()

        with self._lock:
            self._stopped = True
            self._started = False

    def _cancel_pending_tasks(self) -> None:
        while True:
            task = self.queue.dequeue(timeout=0.0)

            if task is None:
                return

            try:
                if hasattr(task, "transition_to"):
                    if task.status not in {
                        TaskStatus.SUCCESS,
                        TaskStatus.FAILED,
                        TaskStatus.CANCELLED,
                    }:
                        task.transition_to(TaskStatus.CANCELLED)
            except ValueError:
                pass

            self.queue.task_done()

    # ---------------------------------------------------------
    # Counters
    # ---------------------------------------------------------

    @property
    def processed_count(self) -> int:
        with self._lock:
            return self._processed_count

    @property
    def success_count(self) -> int:
        with self._lock:
            return self._success_count

    @property
    def failed_count(self) -> int:
        with self._lock:
            return self._failed_count

    @property
    def retry_count(self) -> int:
        with self._lock:
            return self._retry_count

    # ---------------------------------------------------------
    # Task state handling
    # ---------------------------------------------------------

    def _transition_to_running(
        self,
        task: object,
    ) -> None:
        status = getattr(
            task,
            "status",
            None,
        )

        if status is None:
            raise RuntimeError("Task has no status field")

        if status.value in {
            "PENDING",
            "RETRYING",
        }:
            task.transition_to(type(status).RUNNING)

            self._notify_task_update(task)

        elif status.value == "RUNNING":
            return

        else:
            raise RuntimeError(f"Cannot execute task in state: {status.value}")

    def _mark_success(
        self,
        task: object,
    ) -> None:
        status = getattr(
            task,
            "status",
            None,
        )

        if status is None:
            raise RuntimeError("Task has no status field")

        if status.value != "SUCCESS":
            task.transition_to(type(status).SUCCESS)

        self._notify_task_update(task)

        with self._lock:
            self._processed_count += 1
            self._success_count += 1

    def _mark_failed(
        self,
        task: object,
        error: str | None = None,
    ) -> None:
        if error is not None:
            task.error = error

        status = getattr(
            task,
            "status",
            None,
        )

        if status is None:
            raise RuntimeError("Task has no status field")

        if status.value not in {
            "FAILED",
            "SUCCESS",
            "CANCELLED",
        }:
            try:
                task.transition_to(type(status).FAILED)
            except ValueError:
                pass

        self._notify_task_update(task)

        with self._lock:
            self._processed_count += 1
            self._failed_count += 1

    def _prepare_retry(
        self,
        task: object,
        error: str | None = None,
    ) -> bool:
        """
        Prepare a task for retry.

        retry_count means:
            number of retries already scheduled.
        """

        retry_count = int(
            getattr(
                task,
                "retry_count",
                0,
            )
        )

        if retry_count >= self.max_retries:
            return False

        task.retry_count = retry_count + 1

        if error is not None:
            task.error = error

        status = getattr(
            task,
            "status",
            None,
        )

        if status is None:
            return False

        try:
            if status.value == "RUNNING" or status.value == "FAILED":
                task.transition_to(type(status).RETRYING)

            elif status.value == "RETRYING":
                pass

            else:
                return False

        except ValueError:
            return False

        self._notify_task_update(task)

        with self._lock:
            self._retry_count += 1

        self._log(
            level="WARNING",
            event="task_retry",
            task=task,
            error=error,
        )

        return True

    # ---------------------------------------------------------
    # Handler
    # ---------------------------------------------------------

    def _invoke_handler(
        self,
        task: object,
    ) -> TaskExecutionResult:
        result = self.task_handler(task, self)

        # New API
        if isinstance(result, TaskExecutionResult):
            return result

        # Backward-compatible boolean API.
        if isinstance(result, bool):
            if result:
                return TaskExecutionResult.success_result()

            return TaskExecutionResult.failure_result("Task handler returned False")

        raise TypeError(
            "Task handler must return TaskExecutionResult or bool, "
            f"got {type(result).__name__}"
        )

    # ---------------------------------------------------------
    # Worker loop
    # ---------------------------------------------------------

    def _worker_loop(self) -> None:

        while True:
            task = self.queue.dequeue(timeout=0.5)

            if task is None:
                if self._stop_event.is_set():
                    return

                continue

            started = time.monotonic()

            try:
                # =================================================
                # RUNNING
                # =================================================

                self._transition_to_running(task)
                if self.on_task_started is not None:
                    self.on_task_started(task)
                self._log(
                    level="INFO",
                    event="task_started",
                    task=task,
                )

                # =================================================
                # Execute
                # =================================================

                result = self._invoke_handler(task)

                if not isinstance(
                    result,
                    TaskExecutionResult,
                ):
                    raise TypeError(
                        "Task handler must return "
                        "TaskExecutionResult or bool, "
                        f"got {type(result).__name__}"
                    )

                # =================================================
                # SUCCESS
                # =================================================

                if result.success:
                    self._mark_success(task)
                    if self.on_task_success is not None:
                        self.on_task_success(task)
                    self._log(
                        level="INFO",
                        event="task_success",
                        task=task,
                        duration=(time.monotonic() - started),
                    )

                    continue

                # =================================================
                # RETRY
                # =================================================

                if result.retry:
                    error = result.error or "Task requested retry"

                    if self._prepare_retry(
                        task,
                        error=error,
                    ):
                        if self.on_task_retry is not None:
                            self.on_task_retry(
                                task,
                                error,
                            )

                        self.queue.enqueue(task)

                        self._log(
                            level="WARNING",
                            event="task_requeued",
                            task=task,
                            error=error,
                        )

                        continue

                    # Retry exhausted.

                    self._mark_failed(
                        task,
                        error,
                    )
                    if self.on_task_failed is not None:
                        self.on_task_failed(
                            task,
                            error,
                        )
                    self._log(
                        level="ERROR",
                        event="task_failed_retry_exhausted",
                        task=task,
                        error=error,
                    )

                    continue

                # =================================================
                # PERMANENT FAILURE
                # =================================================

                self._mark_failed(
                    task,
                    result.error,
                )
                if self.on_task_failed is not None:
                    self.on_task_failed(
                        task,
                        error,
                    )
                self._log(
                    level="ERROR",
                    event="task_failed",
                    task=task,
                    error=result.error,
                )

            except Exception as exc:
                error_message = str(exc)

                # =================================================
                # Worker exception -> retry
                # =================================================

                if self._prepare_retry(
                    task,
                    error=error_message,
                ):
                    if self.on_task_retry is not None:
                        self.on_task_retry(
                            task,
                            error,
                        )
                    self.queue.enqueue(task)

                    self._log(
                        level="WARNING",
                        event="worker_exception_retry",
                        task=task,
                        error=error_message,
                    )

                    continue

                # =================================================
                # Retry exhausted
                # =================================================

                self._mark_failed(
                    task,
                    error_message,
                )
                if self.on_task_failed is not None:
                    self.on_task_failed(
                        task,
                        error,
                    )
                self._log(
                    level="ERROR",
                    event="worker_exception",
                    task=task,
                    error=error_message,
                )

            finally:
                # Every successful dequeue must have exactly one
                # matching task_done().
                self.queue.task_done()


class StructuredLogger:
    """Minimal structured logger for task lifecycle observability."""

    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []
        self._lock = threading.Lock()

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
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": level,
            "task_id": task_id,
            "chapter_id": chapter_id,
            "worker_id": worker_id,
            "key_id": key_id,
            "event": event,
            "attempt": attempt,
            "duration": duration,
            "error": error,
            **extra,
        }
        with self._lock:
            self.records.append(record)
        return record


class TaskEngine:
    """Minimal engine that coordinates graceful shutdown and structured logs."""

    def __init__(
        self,
        queue: TaskQueue,
        logger: StructuredLogger | None = None,
        worker_count: int = 1,
        task_handler: Callable[..., TaskExecutionResult] | None = None,
        max_retries: int = 3,
        retry_policy: RetryPolicy | None = None,
        stop_event_timeout_seconds: float = 5.0,
    ):
        self.queue = queue
        self.logger = logger or StructuredLogger()
        self.worker_count = max(1, int(worker_count))
        self.task_handler = task_handler
        self.max_retries = max(0, int(max_retries))
        self.retry_policy = retry_policy or RetryPolicy(max_retries=self.max_retries)

        self.stop_event_timeout_seconds = max(
            0.0,
            float(stop_event_timeout_seconds),
        )

        self._worker_pool: WorkerPool | None = None
        self._started = False
        self._stopped = False
        self._stop_event = threading.Event()
        self._signal_handlers: list[tuple[int, object]] = []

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
            worker_count=self.worker_count,
            task_handler=self.task_handler,
            max_retries=self.max_retries,
            logger=self.logger,
            retry_policy=self.retry_policy,
        )
        self._worker_pool.start()
        self._started = True
        self.logger.log(level="INFO", event="engine_started", worker_id="engine")
        self._register_signal_handlers()
        return True

    def request_shutdown(self) -> bool:
        self._stop_event.set()
        self.logger.log(level="INFO", event="shutdown_requested", worker_id="engine")
        return True

    def shutdown(
        self,
        wait: bool = True,
        cancel_pending: bool = False,
    ) -> bool:
        if not self._started:
            return True

        self.request_shutdown()

        if self._worker_pool is not None:
            self._worker_pool.shutdown(
                wait=wait,
                cancel_pending=cancel_pending,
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

    def _register_signal_handlers(self) -> None:
        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
            if sig is None:
                continue
            try:
                previous = signal.getsignal(sig)
            except (AttributeError, ValueError):
                continue
            if previous is not None:
                self._signal_handlers.append((sig, previous))
            signal.signal(sig, self._handle_signal)

    def _restore_signal_handlers(self) -> None:
        for sig, handler in self._signal_handlers:
            try:
                signal.signal(sig, handler)
            except (AttributeError, ValueError):
                continue
        self._signal_handlers.clear()

    def _handle_signal(self, signum: int, frame: object) -> None:
        _ = signum, frame
        self.request_shutdown()


class TaskProgressTracker:
    """Simple chapter-level progress accounting used to summarize work and failures."""

    def __init__(self, total_chapters: int = 0) -> None:
        self.total_chapters = max(0, int(total_chapters))
        self.completed_chapters = 0
        self.failed_chapters = 0
        self._lock = threading.Lock()

    def record_success(self, chapter_id: str | None = None) -> dict[str, object]:
        _ = chapter_id

        with self._lock:
            self.completed_chapters += 1
            return self._snapshot_unlocked()

    def record_failure(
        self,
        chapter_id: str | None = None,
        error: str | None = None,
    ) -> dict[str, object]:
        _ = chapter_id, error

        with self._lock:
            self.failed_chapters += 1
            return self._snapshot_unlocked()

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> dict[str, object]:
        completed = self.completed_chapters
        total = self.total_chapters
        progress = 0.0 if total == 0 else completed / total

        return {
            "total_chapters": total,
            "completed_chapters": completed,
            "failed_chapters": self.failed_chapters,
            "progress": progress,
        }


class TaskOutputStore:
    """Separate output persistence layer for chapter payloads.

    This intentionally decouples JSON output from task-state storage so the task
    ledger and result payloads can evolve independently.
    """

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        if not self.file_path.exists():
            self._write_state({})

    def _load_state(self) -> dict[str, dict[str, object]]:
        try:
            with self.file_path.open("r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return payload

    def _write_state(self, payload: dict[str, dict[str, object]]) -> None:
        with self.file_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)

    def save_output(
        self, task_id: str, chapter_id: str, payload: dict[str, object]
    ) -> dict[str, object]:
        key = f"{task_id}:{chapter_id}"
        with self._lock:
            state = self._load_state()
            state[key] = payload
            self._write_state(state)
            return payload

    def get_output(self, task_id: str, chapter_id: str) -> dict[str, object] | None:
        state = self._load_state()
        return state.get(f"{task_id}:{chapter_id}")


class TaskRecoveryService:
    """Recover restartable tasks from persisted state.

    Rules for this stage:
    - PENDING tasks are requeued.
    - RETRYING tasks are requeued.
    - RUNNING tasks are treated as stale only after a timeout.
    - stale RUNNING tasks are requeued and marked RETRYING.
    """

    def __init__(
        self,
        repo: JsonTaskRepository,
        queue: TaskQueue,
        stale_running_timeout_seconds: int = 300,
    ) -> None:
        self.repo = repo
        self.queue = queue
        self.stale_running_timeout_seconds = stale_running_timeout_seconds

    def recover_pending_tasks(self) -> list[str]:
        recovered: list[str] = []
        for task in self.repo.list_tasks():
            if task.status == TaskStatus.PENDING:
                self.repo.save_task(task)
                self.queue.enqueue(task)
                recovered.append(task.task_id)
                continue

            if task.status == TaskStatus.RETRYING:
                self.repo.save_task(task)
                self.queue.enqueue(task)
                recovered.append(task.task_id)
                continue

            if task.status == TaskStatus.RUNNING:
                if task.started_at is None:
                    task.transition_to(TaskStatus.RETRYING)
                    self.repo.save_task(task)
                    self.queue.enqueue(task)
                    recovered.append(task.task_id)
                    continue

                cutoff = datetime.now(UTC) - timedelta(
                    seconds=self.stale_running_timeout_seconds
                )

                if task.started_at < cutoff:
                    task.transition_to(TaskStatus.RETRYING)
                    self.repo.save_task(task)
                    self.queue.enqueue(task)
                    recovered.append(task.task_id)

        return recovered


__all__ = [
    "APIKey",
    "APIKeyPool",
    "APIKeyStatus",
    "ChapterTask",
    "ChapterTaskStatus",
    "ErrorClassification",
    "IdempotentResultStore",
    "JsonTaskRepository",
    "RateLimiter",
    "RetryPolicy",
    "StructuredLogger",
    "Task",
    "TaskEngine",
    "TaskOutputStore",
    "TaskProgressTracker",
    "TaskQueue",
    "TaskRecoveryService",
    "TaskStateMachine",
    "TaskStatus",
    "TranslationClient",
    "TranslationService",
    "WorkerPool",
]


class ExistingTranslatorClient(TranslationClient):
    def __init__(self, translator: Any):
        super().__init__()
        self.translator = translator

    def translate(
        self,
        text: str,
        *,
        api_key: str | None = None,
        model: str | None = None,
        task_id: str | None = None,
        chapter_id: str | None = None,
        **kwargs: object,
    ) -> str:
        _ = api_key, model, task_id, chapter_id, kwargs

        result = self.translator.translate(text)

        if isinstance(result, bytes):
            result = result.decode("utf-8", errors="replace")

        if result is None:
            raise RuntimeError("Translator returned None")

        result = str(result)

        if not result.strip():
            raise RuntimeError("Translator returned empty text")

        return result
