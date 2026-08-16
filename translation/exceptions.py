from __future__ import annotations


class TranslationError(Exception):
    """Base exception for translation failures."""


class TranslationTimeoutError(TranslationError):
    """External translation API timeout."""


class TranslationConnectionError(TranslationError):
    """External translation API connection failure."""


class TranslationRateLimitError(TranslationError):
    """
    External API rate limit.

    retry_after:
        Server-provided retry delay in seconds, if available.
    """

    def __init__(
        self,
        message: str = "Translation API rate limited",
        *,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.retry_after = retry_after


class TranslationAuthenticationError(TranslationError):
    """
    API key authentication/authorization failure.

    Usually means this key should be disabled or cooled down.
    """


class TranslationServerError(TranslationError):
    """External translation API 5xx failure."""


class TranslationEmptyResponseError(TranslationError):
    """
    API answered successfully but produced no translatable content.

    Typical for reasoning models that spend the whole response on
    reasoning.  The key/model combination is misbehaving, so the
    gateway should cool the key down and retry (usually on another
    key) instead of escalating to a chapter retry.
    """


class TranslationAPIStatusError(TranslationError):
    """
    External API returned an unmapped HTTP status error (e.g. 404, 400).

    Some providers return these transiently (routing/gateway issues), so
    the gateway treats them like server errors: cool down the key and
    retry, which usually fails over to another key.

    status_code:
        HTTP status code reported by the API, if available.
    """

    def __init__(
        self,
        message: str = "Translation API status error",
        *,
        status_code: int | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code