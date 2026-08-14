from __future__ import annotations

import random


def exponential_backoff(
    retry_count: int,
    *,
    base: float = 1.0,
    maximum: float = 60.0,
    jitter: float = 0.25,
) -> float:
    """
    Exponential backoff with jitter.

    retry_count:
        0 -> base
        1 -> base * 2
        2 -> base * 4
        ...
    """

    delay = min(
        maximum,
        base * (2 ** retry_count),
    )

    if jitter > 0:
        delay += random.uniform(
            0,
            delay * jitter,
        )

    return min(
        maximum,
        delay,
    )