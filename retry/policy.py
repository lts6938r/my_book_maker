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
    ):
        if max_retries < 0:
            raise ValueError(
                "max_retries must be >= 0"
            )

        self.max_retries = max_retries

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

        _ = retry_count
        return 0.0
