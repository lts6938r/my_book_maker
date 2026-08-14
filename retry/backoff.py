from __future__ import annotations

import random


class ExponentialBackoff:
    """
    Exponential backoff with optional jitter.

    delay(n) = base_delay * 2^n

    capped by max_delay.

    Example:

        base = 1

        retry 0 -> 1s
        retry 1 -> 2s
        retry 2 -> 4s
        retry 3 -> 8s
    """

    def __init__(
        self,
        *,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        jitter: bool = True,
        jitter_ratio: float = 0.25,
    ):
        if base_delay < 0:
            raise ValueError(
                "base_delay must be >= 0"
            )

        if max_delay < base_delay:
            raise ValueError(
                "max_delay must be >= base_delay"
            )

        if not 0 <= jitter_ratio <= 1:
            raise ValueError(
                "jitter_ratio must be between 0 and 1"
            )

        self.base_delay = base_delay
        self.max_delay = max_delay
        self.jitter = jitter
        self.jitter_ratio = jitter_ratio

    def delay(
        self,
        retry_count: int,
    ) -> float:
        retry_count = max(
            0,
            int(retry_count),
        )

        base = (
            self.base_delay
            * (2 ** retry_count)
        )

        base = min(
            base,
            self.max_delay,
        )

        if not self.jitter:
            return base

        jitter = random.uniform(
            0,
            base * self.jitter_ratio,
        )

        return min(
            self.max_delay,
            base + jitter,
        )