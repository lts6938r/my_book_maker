from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .rate_limiter import RateLimiter


class KeyRateLimiter:
    """
    Per-API-key concurrency limiter.

    Each API key gets its own RateLimiter.

    This prevents a single key from receiving too many
    concurrent requests even when the global pool allows more.
    """

    def __init__(
        self,
        *,
        max_concurrent_per_key: int = 1,
        requests_per_second_per_key: float | None = None,
    ):
        self.max_concurrent_per_key = (
            max_concurrent_per_key
        )

        self.requests_per_second_per_key = (
            requests_per_second_per_key
        )

        self._lock = threading.Lock()

        self._limiters: dict[
            str,
            RateLimiter,
        ] = {}

    def _get_limiter(
        self,
        key_id: str,
    ) -> RateLimiter:
        with self._lock:
            limiter = self._limiters.get(key_id)

            if limiter is None:
                limiter = RateLimiter(
                    max_concurrent=(
                        self.max_concurrent_per_key
                    ),
                    requests_per_second=(
                        self.requests_per_second_per_key
                    ),
                )

                self._limiters[key_id] = limiter

            return limiter

    @contextmanager
    def limit(
        self,
        key_id: str,
    ) -> Iterator[None]:
        limiter = self._get_limiter(key_id)

        with limiter.limit():
            yield