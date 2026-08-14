from __future__ import annotations

from retry.policy import RetryPolicy


def test_retry_policy_returns_false_after_max_attempts():
    policy = RetryPolicy(
        max_retries=2,
    )

    assert policy.should_retry(
        "temporary",
        attempt=1,
    )

    assert policy.should_retry(
        "temporary",
        attempt=2,
    )

    assert not policy.should_retry(
        "temporary",
        attempt=3,
    )


def test_retry_policy_delay_is_non_negative():
    policy = RetryPolicy(
        max_retries=3,
    )

    delay = policy.next_delay(
        retry_count=0
    )

    assert delay >= 0