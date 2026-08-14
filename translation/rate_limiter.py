from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager


class RateLimiter:
    """
    Thread-safe API rate limiter.

    Controls:

    1. requests_per_second
    Maximum request-start rate.

    2. max_concurrent
    Optional maximum number of in-flight requests.

    Important:
        Rate limiting and concurrency limiting are independent.

    Backward compatibility:

        RateLimiter(20)
        RateLimiter(rate=20)

    both mean:

        limit request rate to 20 requests/sec

    without imposing a concurrency limit.
    """

    def __init__(
        self,
        rate: float | None = None,
        *,
        max_concurrent: int | None = None,
        requests_per_second: float | None = None,
    ):
        # --------------------------------------------------
        # Resolve rate alias
        # --------------------------------------------------

        if (
            rate is not None
            and requests_per_second is not None
        ):
            raise ValueError(
                "Specify only one of "
                "'rate' or 'requests_per_second'"
            )

        if requests_per_second is None:
            requests_per_second = rate

        # --------------------------------------------------
        # Validate rate
        # --------------------------------------------------

        if (
            requests_per_second is not None
            and requests_per_second <= 0
        ):
            raise ValueError(
                "rate must be greater than 0"
            )

        # --------------------------------------------------
        # Validate concurrency
        # --------------------------------------------------

        if (
            max_concurrent is not None
            and max_concurrent <= 0
        ):
            raise ValueError(
                "max_concurrent must be greater than 0"
            )

        self.rate = requests_per_second

        self.requests_per_second = (
            requests_per_second
        )

        self.max_concurrent = (
            max_concurrent
        )

        # --------------------------------------------------
        # Optional concurrency semaphore
        # --------------------------------------------------

        self._semaphore = None

        if max_concurrent is not None:
            self._semaphore = (
                threading.BoundedSemaphore(
                    max_concurrent
                )
            )

        # --------------------------------------------------
        # Rate state
        # --------------------------------------------------

        self._lock = threading.Lock()

        self._last_request_at = 0.0

        self._interval = (
            1.0 / requests_per_second
            if requests_per_second is not None
            else 0.0
        )

    # ======================================================
    # Acquire
    # ======================================================

    def acquire(
        self,
        timeout: float | None = None,
    ) -> bool:
        """
        Acquire permission for one request.

        If max_concurrent is None, only rate limiting
        is applied.

        If timeout expires, TimeoutError is raised.
        """

        semaphore_acquired = False

        # --------------------------------------------------
        # Optional concurrency control
        # --------------------------------------------------

        if self._semaphore is not None:

            if timeout is None:
                acquired = (
                    self._semaphore.acquire()
                )

            else:
                acquired = (
                    self._semaphore.acquire(
                        timeout=max(
                            0.0,
                            timeout,
                        )
                    )
                )

            if not acquired:
                raise TimeoutError(
                    "RateLimiter acquire timed out"
                )

            semaphore_acquired = True

        # --------------------------------------------------
        # Rate control
        # --------------------------------------------------

        try:
            self._wait_for_rate_limit(
                timeout=timeout,
            )

            return True

        except Exception:

            if semaphore_acquired:
                self._semaphore.release()

            raise

    # ======================================================
    # Release
    # ======================================================

    def release(self) -> None:
        """
        Release a concurrency slot.

        If max_concurrent is not configured,
        this is a no-op.
        """

        if self._semaphore is not None:
            self._semaphore.release()

    # ======================================================
    # Rate waiting
    # ======================================================

    def _wait_for_rate_limit(
        self,
        timeout: float | None = None,
    ) -> None:

        # No rate limit configured.
        if self._interval <= 0:
            with self._lock:
                self._last_request_at = (
                    time.monotonic()
                )

            return

        wait_started = time.monotonic()

        while True:

            with self._lock:

                now = time.monotonic()

                elapsed = (
                    now
                    - self._last_request_at
                )

                remaining = (
                    self._interval
                    - elapsed
                )

                if remaining <= 0:

                    self._last_request_at = now

                    return

            # ------------------------------------------------
            # Timeout
            # ------------------------------------------------

            if timeout is not None:

                waited = (
                    time.monotonic()
                    - wait_started
                )

                remaining_timeout = (
                    timeout
                    - waited
                )

                if remaining_timeout <= 0:
                    raise TimeoutError(
                        "RateLimiter rate wait timed out"
                    )

                sleep_for = min(
                    remaining,
                    remaining_timeout,
                )

            else:
                sleep_for = remaining

            time.sleep(
                max(
                    0.0,
                    sleep_for,
                )
            )

    # ======================================================
    # Context manager
    # ======================================================

    @contextmanager
    def limit(
        self,
        timeout: float | None = None,
    ) -> Iterator[None]:

        self.acquire(
            timeout=timeout,
        )

        try:
            yield

        finally:
            self.release()