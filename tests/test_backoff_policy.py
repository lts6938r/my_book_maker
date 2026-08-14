from __future__ import annotations

import random

from retry.backoff import (
    ExponentialBackoff,
)


def test_exponential_backoff_without_jitter():
    backoff = ExponentialBackoff(
        base_delay=1.0,
        max_delay=60.0,
        jitter=False,
    )

    assert backoff.delay(0) == 1.0
    assert backoff.delay(1) == 2.0
    assert backoff.delay(2) == 4.0
    assert backoff.delay(3) == 8.0


def test_exponential_backoff_is_capped():
    backoff = ExponentialBackoff(
        base_delay=1.0,
        max_delay=5.0,
        jitter=False,
    )

    assert backoff.delay(0) == 1.0
    assert backoff.delay(1) == 2.0
    assert backoff.delay(2) == 4.0
    assert backoff.delay(3) == 5.0
    assert backoff.delay(10) == 5.0


def test_exponential_backoff_never_negative():
    backoff = ExponentialBackoff(
        base_delay=1.0,
        max_delay=60.0,
        jitter=False,
    )

    assert backoff.delay(-10) == 1.0


def test_jitter_stays_within_range(monkeypatch):
    monkeypatch.setattr(
        random,
        "uniform",
        lambda a, b: b,
    )

    backoff = ExponentialBackoff(
        base_delay=1.0,
        max_delay=60.0,
        jitter=True,
        jitter_ratio=0.25,
    )

    value = backoff.delay(2)

    # Base = 4
    # Jitter upper bound = 1
    assert value == 5.0


def test_jitter_does_not_exceed_max_delay():
    backoff = ExponentialBackoff(
        base_delay=10.0,
        max_delay=10.0,
        jitter=True,
    )

    for retry_count in range(10):
        assert (
            backoff.delay(retry_count)
            <= 10.0
        )