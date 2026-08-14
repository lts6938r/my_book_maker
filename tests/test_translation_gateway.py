import pytest

from translation.api_key_pool import ApiKeyPool
from translation.exceptions import (
    TranslationAuthenticationError,
    TranslationConnectionError,
    TranslationRateLimitError,
    TranslationServerError,
    TranslationTimeoutError,
)
from translation.rate_limiter import RateLimiter
from translation.translation_gateway import (
    TranslationGateway,
)


class FakeTranslator:
    def __init__(self):
        self.calls = []

        self.behavior = []

    def translate(
        self,
        text,
        language,
        *,
        api_key,
        **kwargs,
    ):
        self.calls.append(api_key)

        action = (
            self.behavior.pop(0)
            if self.behavior
            else "success"
        )

        if isinstance(
            action,
            Exception,
        ):
            raise action

        return f"{text}:{api_key}"


def create_gateway(
    translator,
    *,
    keys=("key-a", "key-b"),
    max_retries=2,
):
    pool = ApiKeyPool(
        list(keys),
        max_concurrency_per_key=1,
        cooldown_seconds=0,
    )

    limiter = RateLimiter(
        rate=1000,
    )

    gateway = TranslationGateway(
        translator=translator,
        api_key_pool=pool,
        rate_limiter=limiter,
        max_retries=max_retries,
        backoff_base=0,
        backoff_max=0,
        cooldown_seconds=0,
    )

    return gateway, pool


def test_successful_translation():
    translator = FakeTranslator()

    gateway, pool = create_gateway(
        translator,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "hello:key-a"

    snapshot = pool.snapshot()

    assert snapshot[0]["total_requests"] == 1
    assert snapshot[0]["successful_requests"] == 1


def test_429_fails_over_to_another_key():
    translator = FakeTranslator()

    translator.behavior = [
        TranslationRateLimitError(
            retry_after=0,
        ),
        "success",
    ]

    gateway, pool = create_gateway(
        translator,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "hello:key-b"

    assert translator.calls == [
        "key-a",
        "key-b",
    ]


def test_authentication_failure_disables_key():
    translator = FakeTranslator()

    translator.behavior = [
        TranslationAuthenticationError(
            "invalid key"
        ),
        "success",
    ]

    gateway, pool = create_gateway(
        translator,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "hello:key-b"

    snapshot = {
        item["key"]: item
        for item in pool.snapshot()
    }

    assert (
        snapshot["key-a"]["status"]
        == "DISABLED"
    )


@pytest.mark.parametrize(
    "error",
    [
        TranslationTimeoutError(),
        TranslationConnectionError(),
        TranslationServerError(),
    ],
)
def test_transient_errors_are_retried(error):
    translator = FakeTranslator()

    translator.behavior = [
        error,
        "success",
    ]

    gateway, pool = create_gateway(
        translator,
    )

    result = gateway.translate(
        "hello",
        "zh",
    )

    assert result == "hello:key-b"

    assert len(translator.calls) == 2


def test_retry_exhaustion():
    translator = FakeTranslator()

    translator.behavior = [
        TranslationServerError(),
        TranslationServerError(),
        TranslationServerError(),
    ]

    gateway, pool = create_gateway(
        translator,
        max_retries=2,
    )

    with pytest.raises(
        TranslationServerError
    ):
        gateway.translate(
            "hello",
            "zh",
        )

    assert len(
        translator.calls
    ) == 3