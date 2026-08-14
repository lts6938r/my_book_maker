from __future__ import annotations

from retry.errors import (
    ErrorCategory,
    classify_error,
)
from retry.policy import (
    RetryPolicy,
)

# ============================================================
# Error classification
# ============================================================


def test_timeout_is_retryable():
    decision = classify_error(
        TimeoutError("request timeout")
    )

    assert decision.category == (
        ErrorCategory.TIMEOUT
    )

    assert decision.retryable is True


def test_connection_error_is_retryable():
    decision = classify_error(
        ConnectionError("connection reset")
    )

    assert decision.category == (
        ErrorCategory.CONNECTION_ERROR
    )

    assert decision.retryable is True


def test_http_429_is_retryable():
    decision = classify_error(
        RuntimeError("HTTP 429 Too Many Requests")
    )

    assert decision.category == (
        ErrorCategory.RATE_LIMITED
    )

    assert decision.retryable is True


def test_http_500_is_retryable():
    decision = classify_error(
        RuntimeError("HTTP 500 Internal Server Error")
    )

    assert decision.category == (
        ErrorCategory.SERVER_ERROR
    )

    assert decision.retryable is True


def test_http_503_is_retryable():
    decision = classify_error(
        RuntimeError("HTTP 503 Service Unavailable")
    )

    assert decision.category == (
        ErrorCategory.SERVER_ERROR
    )

    assert decision.retryable is True


def test_auth_error_is_not_retryable():
    decision = classify_error(
        RuntimeError("HTTP 401 Unauthorized")
    )

    assert decision.category == (
        ErrorCategory.AUTH_ERROR
    )

    assert decision.retryable is False


def test_bad_request_is_not_retryable():
    decision = classify_error(
        RuntimeError("HTTP 400 Bad Request")
    )

    assert decision.category == (
        ErrorCategory.CLIENT_ERROR
    )

    assert decision.retryable is False


def test_unknown_error_defaults_to_non_retryable():
    decision = classify_error(
        RuntimeError("invalid response payload")
    )

    assert decision.category == (
        ErrorCategory.UNKNOWN
    )

    assert decision.retryable is False


# ============================================================
# Retry policy
# ============================================================


def test_retry_policy_retries_timeout():
    policy = RetryPolicy(
        max_retries=3
    )

    decision = policy.should_retry(
        TimeoutError("timeout"),
        retry_count=0,
    )

    assert decision.retry is True


def test_retry_policy_retries_until_budget_exhausted():
    policy = RetryPolicy(
        max_retries=3
    )

    assert policy.should_retry(
        TimeoutError("timeout"),
        retry_count=0,
    ).retry

    assert policy.should_retry(
        TimeoutError("timeout"),
        retry_count=1,
    ).retry

    assert policy.should_retry(
        TimeoutError("timeout"),
        retry_count=2,
    ).retry

    assert policy.should_retry(
        TimeoutError("timeout"),
        retry_count=3,
    ).retry is False


def test_retry_policy_does_not_retry_auth_error():
    policy = RetryPolicy(
        max_retries=10
    )

    decision = policy.should_retry(
        RuntimeError("HTTP 401 Unauthorized"),
        retry_count=0,
    )

    assert decision.retry is False


def test_retry_policy_does_not_retry_400():
    policy = RetryPolicy(
        max_retries=10
    )

    decision = policy.should_retry(
        RuntimeError("HTTP 400 Bad Request"),
        retry_count=0,
    )

    assert decision.retry is False


def test_retry_policy_handles_429():
    policy = RetryPolicy(
        max_retries=3
    )

    decision = policy.should_retry(
        RuntimeError(
            "HTTP 429 Too Many Requests"
        ),
        retry_count=0,
    )

    assert decision.retry is True

    assert decision.category == (
        ErrorCategory.RATE_LIMITED
    )