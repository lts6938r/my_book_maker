from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Self


class ApiKeyStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    COOLDOWN = "COOLDOWN"
    DISABLED = "DISABLED"


@dataclass
class ApiKeyState:
    key: str

    status: ApiKeyStatus = ApiKeyStatus.AVAILABLE

    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0

    active_requests: int = 0

    last_used_at: float | None = None
    cooldown_until: float | None = None

    consecutive_failures: int = 0

    lock: threading.Lock = field(
        default_factory=threading.Lock,
        repr=False,
    )


class ApiKeyLease:
    """
    A leased API key.

    The caller MUST release the lease.

    Prefer:

        with pool.acquire() as lease:
            key = lease.key
    """

    def __init__(
        self,
        pool: ApiKeyPool,
        state: ApiKeyState,
    ):
        self.pool = pool
        self.state = state
        self.key = state.key
        self._released = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type,
        exc,
        tb,
    ) -> None:
        self.release()

    def release(self) -> None:
        if self._released:
            return

        self._released = True
        self.pool.release(self.state.key)


class ApiKeyPool:
    """
    Thread-safe API key resource pool.

    Responsibilities:
    - key selection
    - per-key concurrency control
    - cooldown
    - failure tracking
    - key disabling
    - failover
    """

    def __init__(
        self,
        keys: list[str],
        *,
        max_concurrency_per_key: int = 1,
        cooldown_seconds: float = 30.0,
        acquire_timeout: float = 30.0,
    ):
        if not keys:
            raise ValueError("API key pool cannot be empty")

        if max_concurrency_per_key <= 0:
            raise ValueError(
                "max_concurrency_per_key must be > 0"
            )

        self.max_concurrency_per_key = (
            max_concurrency_per_key
        )

        self.cooldown_seconds = cooldown_seconds
        self.acquire_timeout = acquire_timeout

        self._condition = threading.Condition()

        self._keys: dict[str, ApiKeyState] = {
            key: ApiKeyState(key=key)
            for key in dict.fromkeys(keys)
        }

        self._cursor = 0

    # =========================================================
    # Acquire
    # =========================================================

    def acquire(
        self,
        timeout: float | None = None,
    ) -> ApiKeyLease:
        """
        Acquire one available API key.

        Selection strategy:
            round-robin among eligible keys.

        Eligibility:
            - not disabled
            - cooldown expired
            - active_requests < max_concurrency_per_key
        """

        timeout = (
            self.acquire_timeout
            if timeout is None
            else timeout
        )

        deadline = time.monotonic() + timeout

        with self._condition:
            while True:
                self._refresh_cooldowns()

                state = self._select_available_key()

                if state is not None:
                    state.active_requests += 1
                    state.total_requests += 1
                    state.last_used_at = time.time()

                    return ApiKeyLease(
                        self,
                        state,
                    )

                remaining = deadline - time.monotonic()

                if remaining <= 0:
                    raise TimeoutError(
                        "No API key available"
                    )

                self._condition.wait(
                    timeout=min(
                        remaining,
                        0.5,
                    )
                )

    def _select_available_key(
        self,
    ) -> ApiKeyState | None:
        states = list(self._keys.values())

        if not states:
            return None

        count = len(states)

        for offset in range(count):
            index = (
                self._cursor + offset
            ) % count

            state = states[index]

            if (
                state.status
                != ApiKeyStatus.AVAILABLE
            ):
                continue

            if (
                state.active_requests
                >= self.max_concurrency_per_key
            ):
                continue

            self._cursor = (
                index + 1
            ) % count

            return state

        return None

    # =========================================================
    # Release
    # =========================================================

    def release(
        self,
        key: str,
    ) -> None:
        with self._condition:
            state = self._require_key(key)

            if state.active_requests > 0:
                state.active_requests -= 1

            self._condition.notify_all()

    # =========================================================
    # Success
    # =========================================================

    def report_success(
        self,
        key: str,
    ) -> None:
        with self._condition:
            state = self._require_key(key)

            state.successful_requests += 1
            state.consecutive_failures = 0

            self._condition.notify_all()

    # =========================================================
    # Failure
    # =========================================================

    def report_failure(
        self,
        key: str,
        *,
        cooldown: float | None = None,
        disable: bool = False,
    ) -> None:
        with self._condition:
            state = self._require_key(key)

            state.failed_requests += 1
            state.consecutive_failures += 1

            if disable:
                state.status = (
                    ApiKeyStatus.DISABLED
                )
                state.cooldown_until = None

            elif cooldown is not None:
                state.status = (
                    ApiKeyStatus.COOLDOWN
                )

                state.cooldown_until = (
                    time.monotonic()
                    + max(0.0, cooldown)
                )

            self._condition.notify_all()

    # =========================================================
    # Cooldown
    # =========================================================

    def _refresh_cooldowns(self) -> None:
        now = time.monotonic()

        for state in self._keys.values():
            if (
                state.status
                != ApiKeyStatus.COOLDOWN
            ):
                continue

            if (
                state.cooldown_until is None
                or state.cooldown_until <= now
            ):
                state.status = (
                    ApiKeyStatus.AVAILABLE
                )
                state.cooldown_until = None

    # =========================================================
    # Disable / Enable
    # =========================================================

    def disable(
        self,
        key: str,
    ) -> None:
        with self._condition:
            state = self._require_key(key)

            state.status = (
                ApiKeyStatus.DISABLED
            )

            state.cooldown_until = None

            self._condition.notify_all()

    def enable(
        self,
        key: str,
    ) -> None:
        with self._condition:
            state = self._require_key(key)

            state.status = (
                ApiKeyStatus.AVAILABLE
            )

            state.cooldown_until = None
            state.consecutive_failures = 0

            self._condition.notify_all()

    # =========================================================
    # Inspection
    # =========================================================

    def snapshot(self) -> list[dict[str, Any]]:
        with self._condition:
            self._refresh_cooldowns()

            return [
                {
                    "key": state.key,
                    "status": state.status.value,
                    "total_requests": (
                        state.total_requests
                    ),
                    "successful_requests": (
                        state.successful_requests
                    ),
                    "failed_requests": (
                        state.failed_requests
                    ),
                    "active_requests": (
                        state.active_requests
                    ),
                    "last_used_at": (
                        state.last_used_at
                    ),
                    "cooldown_until": (
                        state.cooldown_until
                    ),
                    "consecutive_failures": (
                        state.consecutive_failures
                    ),
                }
                for state in self._keys.values()
            ]

    def available_count(self) -> int:
        with self._condition:
            self._refresh_cooldowns()

            return sum(
                1
                for state in self._keys.values()
                if (
                    state.status
                    == ApiKeyStatus.AVAILABLE
                )
                and (
                    state.active_requests
                    < self.max_concurrency_per_key
                )
            )

    def _require_key(
        self,
        key: str,
    ) -> ApiKeyState:
        try:
            return self._keys[key]
        except KeyError:
            raise KeyError(
                f"Unknown API key: {key}"
            ) from None