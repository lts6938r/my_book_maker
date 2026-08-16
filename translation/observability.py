from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

task_id_var: ContextVar[str | None] = ContextVar(
    "task_id",
    default=None,
)

chapter_id_var: ContextVar[str | None] = ContextVar(
    "chapter_id",
    default=None,
)

worker_id_var: ContextVar[str | None] = ContextVar(
    "worker_id",
    default=None,
)

api_key_id_var: ContextVar[str | None] = ContextVar(
    "api_key_id",
    default=None,
)

request_id_var: ContextVar[str | None] = ContextVar(
    "request_id",
    default=None,
)


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class LogContext:
    task_id: str | None = None
    chapter_id: str | None = None
    worker_id: str | None = None
    api_key_id: str | None = None
    request_id: str | None = None

def current_log_context() -> LogContext:
    return LogContext(
        task_id=task_id_var.get(),
        chapter_id=chapter_id_var.get(),
        worker_id=worker_id_var.get(),
        api_key_id=api_key_id_var.get(),
        request_id=request_id_var.get(),
    )
    
@contextmanager
def log_context(
    *,
    task_id: str | None = None,
    chapter_id: str | None = None,
    worker_id: str | None = None,
    api_key_id: str | None = None,
    request_id: str | None = None,
) -> Iterator[None]:
    tokens = []

    if task_id is not None:
        tokens.append(
            (
                task_id_var,
                task_id_var.set(task_id),
            )
        )

    if chapter_id is not None:
        tokens.append(
            (
                chapter_id_var,
                chapter_id_var.set(chapter_id),
            )
        )

    if worker_id is not None:
        tokens.append(
            (
                worker_id_var,
                worker_id_var.set(worker_id),
            )
        )

    if api_key_id is not None:
        tokens.append(
            (
                api_key_id_var,
                api_key_id_var.set(api_key_id),
            )
        )

    if request_id is not None:
        tokens.append(
            (
                request_id_var,
                request_id_var.set(request_id),
            )
        )

    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


class ContextFilter(logging.Filter):
    """
    Inject task/chapter/worker/key/request information
    into every log record.
    """

    def filter(
        self,
        record: logging.LogRecord,
    ) -> bool:
        record.task_id = task_id_var.get()
        record.chapter_id = chapter_id_var.get()
        record.worker_id = worker_id_var.get()
        record.api_key_id = api_key_id_var.get()
        record.request_id = request_id_var.get()

        record.thread_name = threading.current_thread().name

        return True


def configure_logging(
    level: int = logging.INFO,
) -> None:
    """
    Configure application-wide structured-ish logging.

    This is intentionally based on stdlib logging.
    No extra logging dependency is required.
    """

    root = logging.getLogger()

    if not root.handlers:
        handler = logging.StreamHandler()

        handler.setFormatter(
            logging.Formatter(
                fmt=(
                    "%(asctime)s "
                    "%(levelname)s "
                    "[thread=%(thread_name)s] "
                    "[task=%(task_id)s] "
                    "[chapter=%(chapter_id)s] "
                    "[worker=%(worker_id)s] "
                    "[key=%(api_key_id)s] "
                    "[request=%(request_id)s] "
                    "%(name)s: "
                    "%(message)s"
                ),
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )

        handler.addFilter(ContextFilter())

        root.addHandler(handler)

    # Set the level even when handlers already exist (e.g. pytest's
    # capture handler), otherwise INFO records are dropped at the
    # logger level and request-level logs stay invisible.
    root.setLevel(level)


def get_logger(
    name: str,
) -> logging.Logger:
    return logging.getLogger(name)