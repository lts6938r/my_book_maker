import threading

import pytest

from translation.api_key_pool import (
    ApiKeyPool,
    ApiKeyStatus,
)


def test_acquire_and_release():
    pool = ApiKeyPool(
        ["key-a"],
        max_concurrency_per_key=1,
    )

    lease = pool.acquire()

    assert lease.key == "key-a"

    snapshot = pool.snapshot()

    assert snapshot[0]["active_requests"] == 1

    lease.release()

    snapshot = pool.snapshot()

    assert snapshot[0]["active_requests"] == 0


def test_per_key_concurrency_limit():
    pool = ApiKeyPool(
        ["key-a"],
        max_concurrency_per_key=1,
        acquire_timeout=0.1,
    )

    lease = pool.acquire()

    with pytest.raises(TimeoutError):
        pool.acquire(timeout=0.05)

    lease.release()


def test_round_robin():
    pool = ApiKeyPool(
        ["key-a", "key-b"],
        max_concurrency_per_key=1,
    )

    lease1 = pool.acquire()
    lease1.release()

    lease2 = pool.acquire()
    lease2.release()

    assert lease1.key != lease2.key


def test_failed_key_enters_cooldown():
    pool = ApiKeyPool(
        ["key-a", "key-b"],
        cooldown_seconds=10,
    )

    lease = pool.acquire()

    key = lease.key

    pool.report_failure(
        key,
        cooldown=10,
    )

    lease.release()

    snapshot = {
        item["key"]: item
        for item in pool.snapshot()
    }

    assert (
        snapshot[key]["status"]
        == ApiKeyStatus.COOLDOWN.value
    )


def test_disabled_key_is_not_selected():
    pool = ApiKeyPool(
        ["key-a", "key-b"],
    )

    pool.disable("key-a")

    lease = pool.acquire()

    assert lease.key == "key-b"

    lease.release()


def test_success_resets_consecutive_failures():
    pool = ApiKeyPool(
        ["key-a"],
    )

    lease = pool.acquire()

    pool.report_failure(
        "key-a",
        cooldown=0,
    )

    pool.report_success("key-a")

    lease.release()

    state = pool.snapshot()[0]

    assert state["consecutive_failures"] == 0
    assert state["successful_requests"] == 1


def test_all_keys_disabled_causes_timeout():
    pool = ApiKeyPool(
        ["key-a", "key-b"],
        acquire_timeout=0.05,
    )

    pool.disable("key-a")
    pool.disable("key-b")

    with pytest.raises(TimeoutError):
        pool.acquire(timeout=0.05)


def test_concurrent_acquire_respects_limit():
    pool = ApiKeyPool(
        ["key-a", "key-b"],
        max_concurrency_per_key=1,
    )

    leases = []

    def worker():
        lease = pool.acquire()
        leases.append(lease)

    threads = [
        threading.Thread(
            target=worker
        )
        for _ in range(2)
    ]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert len(leases) == 2

    assert len(
        {lease.key for lease in leases}
    ) == 2

    for lease in leases:
        lease.release()