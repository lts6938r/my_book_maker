from __future__ import annotations

import time
from typing import Any

from .api_key_pool import ApiKeyPool
from .backoff import exponential_backoff
from .exceptions import (
    TranslationAuthenticationError,
    TranslationConnectionError,
    TranslationRateLimitError,
    TranslationServerError,
    TranslationTimeoutError,
)
from .rate_limiter import RateLimiter


class TranslationGateway:
    """
    Reliability boundary around external translation API.

    Responsibilities:
        - global rate limiting
        - API key acquisition
        - per-key concurrency
        - key cooldown
        - key failover
        - retry/backoff
    """

    def __init__(
        self,
        translator: Any,
        api_key_pool: ApiKeyPool,
        rate_limiter: RateLimiter,
        *,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        cooldown_seconds: float = 30.0,
    ):
        self.translator = translator
        self.api_key_pool = api_key_pool
        self.rate_limiter = rate_limiter

        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.cooldown_seconds = (
            cooldown_seconds
        )

    def translate(
        self,
        text: str,
        language: str,
        **kwargs: Any,
    ) -> Any:
        """
        Execute one reliable translation request.

        Retry policy:
            timeout       -> retry
            connection    -> retry
            429           -> cooldown key + retry
            5xx           -> retry
            authentication -> disable key + retry
        """

        last_error: Exception | None = None

        for retry_count in range(
            self.max_retries + 1
        ):
            try:
                self.rate_limiter.acquire()

                with self.api_key_pool.acquire() as lease:
                    key = lease.key

                    try:
                        result = self._call_translator(
                            text=text,
                            language=language,
                            api_key=key,
                            **kwargs,
                        )

                    except TranslationRateLimitError as exc:
                        retry_after = (
                            exc.retry_after
                            if exc.retry_after is not None
                            else self.cooldown_seconds
                        )

                        self.api_key_pool.report_failure(
                            key,
                            cooldown=retry_after,
                        )

                        last_error = exc

                        if retry_count >= self.max_retries:
                            raise

                        self._sleep_before_retry(
                            retry_count,
                            retry_after=retry_after,
                        )

                        continue

                    except TranslationAuthenticationError as exc:
                        self.api_key_pool.report_failure(
                            key,
                            disable=True,
                        )

                        last_error = exc

                        if retry_count >= self.max_retries:
                            raise

                        self._sleep_before_retry(
                            retry_count
                        )

                        continue

                    except (
                        TranslationTimeoutError,
                        TranslationConnectionError,
                        TranslationServerError,
                    ) as exc:
                        self.api_key_pool.report_failure(
                            key,
                            cooldown=self.cooldown_seconds,
                        )

                        last_error = exc

                        if retry_count >= self.max_retries:
                            raise

                        self._sleep_before_retry(
                            retry_count
                        )

                        continue

                    else:
                        self.api_key_pool.report_success(
                            key
                        )

                        return result

            except TimeoutError:
                last_error = TimeoutError(
                    "No API key available"
                )

                if retry_count >= self.max_retries:
                    raise

                self._sleep_before_retry(
                    retry_count
                )

        if last_error is not None:
            raise last_error

        raise RuntimeError(
            "Translation failed without error"
        )

    def _call_translator(
        self,
        *,
        text: str,
        language: str,
        api_key: str,
        **kwargs: Any,
    ) -> Any:
        """
        Adapter around the existing translator.

        The existing translator is expected to support:

            translate(
                text,
                language,
                api_key=...
            )

        If your current translator has a different signature,
        ONLY this method needs to change.
        """

        return self.translator.translate(
            text,
            language,
            api_key=api_key,
            **kwargs,
        )

    def _sleep_before_retry(
        self,
        retry_count: int,
        *,
        retry_after: float | None = None,
    ) -> None:
        if retry_after is not None:
            delay = retry_after
        else:
            delay = exponential_backoff(
                retry_count,
                base=self.backoff_base,
                maximum=self.backoff_max,
            )

        time.sleep(delay)