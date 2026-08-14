from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .rate_limiter import RateLimiter


class KeyRateLimiter:
    """
    Per-API-key rate limiter.

    Each API key gets its own independent RateLimiter.

    Example:

        key-1
            max_concurrent = 2
            max_requests   = 10 / second

        key-2
            max_concurrent = 2
            max_requests   = 10 / second

    Therefore key-1 and key-2 have independent limits.

    Responsibilities:
        - maintain one limiter per API key
        - enforce per-key concurrency
        - enforce per-key request rate

    Does NOT own:
        - API key selection
        - API key cooldown
        - API key disabling
        - retry policy
        - translation requests
    """

    def __init__(
        self,
        *,
        max_concurrent_per_key: int = 1,
        max_requests_per_key: int = 10,
        per_seconds_per_key: float = 1.0,
    ) -> None:
        if max_concurrent_per_key <= 0:
            raise ValueError(
                "max_concurrent_per_key must be > 0"
            )

        if max_requests_per_key <= 0:
            raise ValueError(
                "max_requests_per_key must be > 0"
            )

        if per_seconds_per_key <= 0:
            raise ValueError(
                "per_seconds_per_key must be > 0"
            )

        self.max_concurrent_per_key = (
            max_concurrent_per_key
        )

        self.max_requests_per_key = (
            max_requests_per_key
        )

        self.per_seconds_per_key = (
            per_seconds_per_key
        )

        self._lock = threading.Lock()

        self._limiters: dict[
            str,
            RateLimiter,
        ] = {}

    # ========================================================
    # Limiter lookup
    # ========================================================

    def _get_limiter(
        self,
        key_id: str,
    ) -> RateLimiter:
        if not key_id:
            raise ValueError(
                "key_id must not be empty"
            )

        with self._lock:
            limiter = self._limiters.get(
                key_id
            )

            if limiter is None:
                limiter = RateLimiter(
                    max_concurrent=(
                        self.max_concurrent_per_key
                    ),
                    max_requests=(
                        self.max_requests_per_key
                    ),
                    per_seconds=(
                        self.per_seconds_per_key
                    ),
                )

                self._limiters[key_id] = (
                    limiter
                )

            return limiter

    # ========================================================
    # Public API
    # ========================================================

    @contextmanager
    def limit(
        self,
        key_id: str,
    ) -> Iterator[None]:
        """
        Acquire the rate/concurrency slot for one API key.

        Usage:

            with key_rate_limiter.limit(key_id):
                gateway_request()
        """

        limiter = self._get_limiter(
            key_id
        )

        with limiter.limit():
            yield

    # ========================================================
    # Inspection
    # ========================================================

    def retry_after_seconds(
        self,
        key_id: str,
    ) -> float:
        """
        Return the estimated rate-limit delay
        for a specific API key.
        """

        limiter = self._get_limiter(
            key_id
        )

        return limiter.retry_after_seconds()

    def remove(
        self,
        key_id: str,
    ) -> bool:
        """
        Remove a limiter for an API key.

        Useful when API keys are dynamically reloaded.

        Existing requests using the old limiter are not
        interrupted.
        """

        with self._lock:
            return (
                self._limiters.pop(
                    key_id,
                    None,
                )
                is not None
            )

    def clear(self) -> None:
        """
        Remove all per-key limiters.

        Intended for configuration reload or shutdown.
        """

        with self._lock:
            self._limiters.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(
                self._limiters
            )