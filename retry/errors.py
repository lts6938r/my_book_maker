from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class ErrorCategory(str, Enum):
    TIMEOUT = "TIMEOUT"
    CONNECTION_ERROR = "CONNECTION_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    SERVER_ERROR = "SERVER_ERROR"
    AUTH_ERROR = "AUTH_ERROR"
    CLIENT_ERROR = "CLIENT_ERROR"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ErrorDecision:
    category: ErrorCategory
    retryable: bool
    status_code: int | None = None


_HTTP_STATUS_PATTERN = re.compile(
    r"\bHTTP[\s:/-]*(\d{3})\b",
    re.IGNORECASE,
)


def _extract_status_code(
    error: BaseException,
) -> int | None:
    status_code = getattr(
        error,
        "status_code",
        None,
    )

    if status_code is not None:
        try:
            return int(status_code)
        except (TypeError, ValueError):
            pass

    response = getattr(
        error,
        "response",
        None,
    )

    if response is not None:
        status_code = getattr(
            response,
            "status_code",
            None,
        )

        if status_code is not None:
            try:
                return int(status_code)
            except (
                TypeError,
                ValueError,
            ):
                pass

    match = _HTTP_STATUS_PATTERN.search(
        str(error)
    )

    if match:
        return int(match.group(1))

    return None


def classify_error(
    error: BaseException,
) -> ErrorDecision:
    if isinstance(
        error,
        (
            TimeoutError,
            TimeoutError,
        ),
    ):
        return ErrorDecision(
            category=ErrorCategory.TIMEOUT,
            retryable=True,
        )

    if isinstance(
        error,
        (
            ConnectionError,
        ),
    ):
        return ErrorDecision(
            category=(
                ErrorCategory.CONNECTION_ERROR
            ),
            retryable=True,
        )

    status_code = _extract_status_code(
        error
    )

    if status_code is not None:
        if status_code == 429:
            return ErrorDecision(
                category=(
                    ErrorCategory.RATE_LIMITED
                ),
                retryable=True,
                status_code=status_code,
            )

        if status_code in {
            401,
            403,
        }:
            return ErrorDecision(
                category=(
                    ErrorCategory.AUTH_ERROR
                ),
                retryable=False,
                status_code=status_code,
            )

        if 500 <= status_code <= 599:
            return ErrorDecision(
                category=(
                    ErrorCategory.SERVER_ERROR
                ),
                retryable=True,
                status_code=status_code,
            )

        if 400 <= status_code <= 499:
            return ErrorDecision(
                category=(
                    ErrorCategory.CLIENT_ERROR
                ),
                retryable=False,
                status_code=status_code,
            )

    return ErrorDecision(
        category=ErrorCategory.UNKNOWN,
        retryable=False,
    )