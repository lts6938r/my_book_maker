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