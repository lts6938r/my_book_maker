from __future__ import annotations

import threading
import time


class RateLimiter:
    """
    Thread-safe process-local rate limiter.

    Responsibilities:
        - limit concurrent requests
        - limit request frequency within a time window

    This class does not know anything about:
        - API keys
        - translation
        - workers
        - retries

    Usage:

        limiter = RateLimiter(
            max_concurrent=2,
            max_requests=10,
            per_seconds=1.0,
        )

        with limiter.limit():
            make_request()
    """

    def __init__(
        self,
        *,
        max_concurrent: int = 1,
        max_requests: int = 10,
        per_seconds: float = 1.0,
    ) -> None:
        if max_concurrent <= 0:
            raise ValueError(
                "max_concurrent must be > 0"
            )

        if max_requests <= 0:
            raise ValueError(
                "max_requests must be > 0"
            )

        if per_seconds <= 0:
            raise ValueError(
                "per_seconds must be > 0"
            )

        self.max_concurrent = max_concurrent
        self.max_requests = max_requests
        self.per_seconds = per_seconds

        self._condition = threading.Condition()

        self._active_requests = 0

        self._window_start = time.monotonic()
        self._requests = 0

    # ========================================================
    # Public API
    # ========================================================

    def acquire(self) -> None:
        """
        Acquire one request slot.

        Blocks until both conditions are satisfied:

            1. concurrent request limit is not exceeded
            2. current rate window has capacity
        """

        with self._condition:
            while True:
                now = time.monotonic()

                # ------------------------------------------------
                # Reset rate window
                # ------------------------------------------------

                elapsed = (
                    now - self._window_start
                )

                if elapsed >= self.per_seconds:
                    self._window_start = now
                    self._requests = 0

                # ------------------------------------------------
                # Check concurrency
                # ------------------------------------------------

                concurrency_available = (
                    self._active_requests
                    < self.max_concurrent
                )

                # ------------------------------------------------
                # Check request rate
                # ------------------------------------------------

                rate_available = (
                    self._requests
                    < self.max_requests
                )

                if (
                    concurrency_available
                    and rate_available
                ):
                    self._active_requests += 1
                    self._requests += 1
                    return

                # ------------------------------------------------
                # Calculate next wake-up time
                # ------------------------------------------------

                wait_seconds = self.per_seconds - (
                    now - self._window_start
                )

                if wait_seconds <= 0:
                    wait_seconds = 0.001

                self._condition.wait(
                    timeout=wait_seconds
                )

    def release(self) -> None:
        """
        Release one concurrent request slot.

        Must be called exactly once after a successful acquire().
        """

        with self._condition:
            if self._active_requests <= 0:
                raise RuntimeError(
                    "RateLimiter.release() called "
                    "without a matching acquire()"
                )

            self._active_requests -= 1

            self._condition.notify_all()

    def retry_after_seconds(self) -> float:
        """
        Return an estimated delay before the rate window
        can accept another request.

        This does not account for concurrent capacity.
        """

        with self._condition:
            now = time.monotonic()

            elapsed = (
                now - self._window_start
            )

            if elapsed >= self.per_seconds:
                return 0.0

            if self._requests < self.max_requests:
                return 0.0

            return max(
                0.0,
                self.per_seconds - elapsed,
            )

    # ========================================================
    # Context manager
    # ========================================================

    def limit(self):
        """
        Context manager for one limited request.

        Usage:

            with limiter.limit():
                make_request()
        """

        return _RateLimitContext(self)


class _RateLimitContext:
    """
    Internal context manager used by RateLimiter.limit().
    """

    def __init__(
        self,
        limiter: RateLimiter,
    ) -> None:
        self._limiter = limiter

    def __enter__(self):
        self._limiter.acquire()
        return self

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ):
        self._limiter.release()
        return False