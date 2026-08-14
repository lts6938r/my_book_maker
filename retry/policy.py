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
        error: BaseException,
        retry_count: int,
    ) -> RetryDecision:
        decision = self.classify(error)

        if not decision.retryable:
            return RetryDecision(
                retry=False,
                category=decision.category,
                reason=str(error),
                retry_count=retry_count,
                max_retries=self.max_retries,
            )

        if retry_count >= self.max_retries:
            return RetryDecision(
                retry=False,
                category=decision.category,
                reason=(
                    "retry budget exhausted: "
                    f"{retry_count}/"
                    f"{self.max_retries}"
                ),
                retry_count=retry_count,
                max_retries=self.max_retries,
            )

        return RetryDecision(
            retry=True,
            category=decision.category,
            reason=str(error),
            retry_count=retry_count,
            max_retries=self.max_retries,
        )