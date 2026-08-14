import time

import pytest

from translation.rate_limiter import RateLimiter


def test_invalid_rate():
    with pytest.raises(ValueError):
        RateLimiter(0)

    with pytest.raises(ValueError):
        RateLimiter(-1)


def test_rate_limiter_spaces_requests():
    limiter = RateLimiter(
        rate=20,
    )

    start = time.monotonic()

    limiter.acquire()
    limiter.acquire()
    limiter.acquire()

    elapsed = (
        time.monotonic() - start
    )

    assert elapsed >= 0.08


def test_rate_limiter_timeout():
    limiter = RateLimiter(
        rate=1,
    )

    limiter.acquire()

    with pytest.raises(TimeoutError):
        limiter.acquire(
            timeout=0.01
        )