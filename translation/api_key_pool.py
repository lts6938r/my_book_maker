from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from task_system import APIKey, APIKeyStatus


class APIKeyPool:
    """
    Thread-safe API key pool.

    Responsibilities:
        - API key selection
        - cooldown handling
        - authentication failure disabling
        - request success/failure statistics
        - concurrent access protection

    APIKey objects are owned by task_system.

    This class only manages their runtime lifecycle.
    """

    def __init__(
        self,
        configs: list[dict[str, str]] | None = None,
    ) -> None:
        self._keys: dict[str, APIKey] = {}
        self._lock = threading.RLock()
        self._cursor = 0

        for config in configs or []:
            key_id = (
                config.get("key_id")
                or config.get("api_key")
            )

            api_key = config.get(
                "api_key",
                "",
            )

            if not key_id or not api_key:
                continue

            self._keys[key_id] = APIKey(
                key_id=key_id,
                api_key=api_key,
                status=APIKeyStatus.ACTIVE,
            )

    # ========================================================
    # Lookup
    # ========================================================

    def get_key(
        self,
        key_id: str,
    ) -> APIKey | None:
        """
        Return a key by ID.

        The returned APIKey object is the actual managed object.
        """
        with self._lock:
            return self._keys.get(key_id)

    # ========================================================
    # Acquire
    # ========================================================

    @contextmanager
    def acquire(
        self,
    ) -> Iterator[object]:
        """
        Acquire one currently usable API key.

        Blocks until a usable key becomes available.

        Usage:

            with pool.acquire() as lease:
                response = client.translate(
                    api_key=lease.key
                )

        The lease contains:

            lease.key
            lease.key_id
        """

        while True:
            key = self._try_acquire()

            if key is not None:
                lease = APIKeyLease(
                    key=key.api_key,
                    key_id=key.key_id,
                )

                try:
                    yield lease

                finally:
                    self._release(key)

                return

            time.sleep(0.1)

    def _try_acquire(
        self,
    ) -> APIKey | None:
        """
        Find one currently usable key.

        Selection uses a round-robin cursor: each grant
        advances the scan start position, so requests are
        distributed evenly across healthy keys instead of
        piling onto the first key in config order.  Keys in
        cooldown or disabled are skipped without advancing
        past their position twice.

        The selection is protected by the pool lock.
        """

        with self._lock:
            now = datetime.now(UTC)

            keys = list(self._keys.values())

            if not keys:
                return None

            selected: APIKey | None = None

            for offset in range(
                len(keys),
            ):
                index = (
                    self._cursor
                    + offset
                ) % len(keys)

                key = keys[index]

                # ------------------------------------------------
                # Disabled
                # ------------------------------------------------

                if key.status == APIKeyStatus.DISABLED:
                    continue

                # ------------------------------------------------
                # Failed
                #
                # If task_system defines FAILED as a terminal
                # key state, do not select it.
                # ------------------------------------------------

                if key.status == APIKeyStatus.FAILED:
                    continue

                # ------------------------------------------------
                # Cooldown
                # ------------------------------------------------

                if key.status == APIKeyStatus.COOLDOWN:

                    cooldown_until = (
                        key.cooldown_until
                    )

                    if (
                        cooldown_until is not None
                        and cooldown_until > now
                    ):
                        continue

                    # Cooldown expired.
                    key.status = APIKeyStatus.ACTIVE
                    key.cooldown_until = None

                # ------------------------------------------------
                # Acquire
                # ------------------------------------------------

                selected = key

                # Next scan starts after the granted key so
                # concurrent workers spread across the pool.
                self._cursor = (
                    index + 1
                ) % len(keys)

                break

            if selected is None:
                return None

            selected.request_count += 1
            selected.last_used_at = now

            return selected

    def _release(
        self,
        key: APIKey,
    ) -> None:
        """
        Release an acquired key.

        The current implementation does not maintain an
        in-flight counter.

        A key remains ACTIVE unless report_failure()
        changed its state during the request.
        """
        return

    # ========================================================
    # Success
    # ========================================================

    def report_success(
        self,
        key_id: str,
    ) -> None:
        """
        Report a successful API request.
        """

        with self._lock:
            key = self._keys.get(key_id)

            if key is None:
                return

            key.success_count += 1

            # Reset cooldown if it has already expired.
            if key.status == APIKeyStatus.COOLDOWN:
                now = datetime.now(UTC)

                cooldown_until = (
                    key.cooldown_until
                )

                if (
                    cooldown_until is None
                    or cooldown_until <= now
                ):
                    key.status = APIKeyStatus.ACTIVE
                    key.cooldown_until = None

    # ========================================================
    # Failure
    # ========================================================

    def report_failure(
        self,
        key_id: str,
        *,
        cooldown: float | None = None,
        disable: bool = False,
    ) -> None:
        """
        Report a failed API request.

        Parameters:
            cooldown:
                Number of seconds for temporary cooldown.

            disable:
                Permanently disable this key for the
                lifetime of the current APIKeyPool.
        """

        with self._lock:
            key = self._keys.get(key_id)

            if key is None:
                return

            key.failure_count += 1

            # ------------------------------------------------
            # Permanent disable
            # ------------------------------------------------

            if disable:
                key.status = APIKeyStatus.DISABLED
                key.cooldown_until = None
                return

            # ------------------------------------------------
            # Temporary cooldown
            # ------------------------------------------------

            cooldown_seconds = (
                30.0
                if cooldown is None
                else max(0.0, cooldown)
            )

            key.status = APIKeyStatus.COOLDOWN

            key.cooldown_until = (
                datetime.now(UTC)
                + timedelta(
                    seconds=cooldown_seconds,
                )
            )

    # ========================================================
    # Inspection
    # ========================================================

    def list_keys(
        self,
    ) -> list[APIKey]:
        """
        Return a snapshot of all configured API keys.

        The APIKey objects themselves are shared runtime
        objects, but the container is copied.
        """

        with self._lock:
            return list(self._keys.values())

    def available_count(self) -> int:
        """
        Return the number of currently usable API keys.
        """

        with self._lock:
            now = datetime.now(UTC)

            count = 0

            for key in self._keys.values():

                if key.status == APIKeyStatus.DISABLED:
                    continue

                if key.status == APIKeyStatus.FAILED:
                    continue

                if key.status == APIKeyStatus.COOLDOWN and (
                    key.cooldown_until is not None
                    and key.cooldown_until > now
                ):
                    continue

                count += 1

            return count

    def has_available_key(self) -> bool:
        """
        Return True if at least one API key is currently usable.
        """

        return self.available_count() > 0


class APIKeyLease:
    """
    Runtime lease returned by APIKeyPool.acquire().

    Attributes:
        key:
            Actual API key string.

        key_id:
            Stable identifier of the configured key.
    """

    __slots__ = (
        "key",
        "key_id",
    )

    def __init__(
        self,
        *,
        key: str,
        key_id: str,
    ) -> None:
        self.key = key
        self.key_id = key_id