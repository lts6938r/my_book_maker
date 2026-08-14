from __future__ import annotations

from dataclasses import dataclass

from .errors import (
    ErrorCategory,
    ErrorDecision,
    classify_error,
)


@dataclass(frozen=True)
class RetryDecision:
    retry: bool
    category: ErrorCategory
    reason: str
    retry_count: int
    max_retries: int


class RetryPolicy:
    """
    Decide whether an error should be retried.

    retry_count means:

        number of retries already performed

    Therefore:

        retry_count = 0
            initial execution failed

        retry_count = 1
            first retry already happened

    max_retries = 3 means:

        initial attempt
        + retry #1
        + retry #2
        + retry #3
    """

    def __init__(
        self,
        *,
        max_retries: int = 3,
        base_delay: float = 0.0,
        max_delay: float = 60.0,
    ):
        if max_retries < 0:
            raise ValueError(
                "max_retries must be >= 0"
            )

        if base_delay < 0:
            raise ValueError(
                "base_delay must be >= 0"
            )

        if max_delay < base_delay:
            raise ValueError(
                "max_delay must be >= base_delay"
            )

        self.max_retries = max_retries
        self.base_delay = float(base_delay)
        self.max_delay = float(max_delay)

    def classify(
        self,
        error: BaseException,
    ) -> ErrorDecision:
        return classify_error(error)

    def should_retry(
        self,
        error: BaseException | str,
        *,
        attempt: int,
    ) -> bool:
        """Return whether the requested retry is within the retry budget.

        The handler has already classified the execution outcome by
        returning ``TaskExecutionResult.RETRY``.  The policy therefore owns
        only the retry budget here; it must not reject an explicit retry just
        because the error is represented as a plain string.
        """

        _ = error
        return int(attempt) <= self.max_retries

    def next_delay(
        self,
        *,
        retry_count: int,
    ) -> float:
        """Return the delay before the next retry.

        The default policy is immediate retry.  WorkerPool owns applying the
        returned delay, keeping timing and execution orchestration in one
        place.
        """

        retry_count = max(0, int(retry_count))
        return min(
            self.max_delay,
            self.base_delay * (2**retry_count),
        )
