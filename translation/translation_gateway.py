from __future__ import annotations

import time
from typing import Any

from translation.api_key_pool import APIKeyPool

from .backoff import exponential_backoff
from .exceptions import (
    TranslationAuthenticationError,
    TranslationConnectionError,
    TranslationRateLimitError,
    TranslationServerError,
    TranslationTimeoutError,
)
from .key_rate_limiter import KeyRateLimiter, RateLimiter
from .observability import (
    new_request_id,
)
from .result import TranslationResponse


class TranslationGateway:
    """
    Reliability boundary around external translation API.

    Responsibilities:
        - global rate limiting
        - API key acquisition
        - per-key rate limiting
        - per-key concurrency limiting
        - key cooldown
        - key failover
        - retry/backoff
        - request observability

    Does NOT own:
        - chapter retry policy
        - SQLite
        - WorkerPool
    """

    def __init__(
        self,
        translator: Any,
        api_key_pool: APIKeyPool,
        rate_limiter: RateLimiter,
        key_rate_limiter: KeyRateLimiter,
        *,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        cooldown_seconds: float = 30.0,
    ):
        self.translator = translator
        self.api_key_pool = api_key_pool
        self.rate_limiter = rate_limiter
        self.key_rate_limiter = key_rate_limiter

        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.cooldown_seconds = cooldown_seconds

    # =========================================================
    # Translation
    # =========================================================

    def translate(
    self,
    text: str,
    language: str,
    **kwargs: Any,
) -> Any:
        """
        Execute one reliable translation request.
        """

        last_error: Exception | None = None

        for retry_count in range(
            self.max_retries + 1
        ):
            try:
                with self.rate_limiter.limit():

                    with self.api_key_pool.acquire() as lease:

                        key = lease.key
                        key_id = lease.key_id

                        try:
                            with self.key_rate_limiter.limit(
                                key_id
                            ):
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
                                key_id,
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
                                key_id,
                                disable=True,
                            )

                            last_error = exc

                            if retry_count >= self.max_retries:
                                raise

                            self._sleep_before_retry(
                                retry_count,
                            )

                            continue

                        except (
                            TranslationTimeoutError,
                            TranslationConnectionError,
                            TranslationServerError,
                        ) as exc:
                            self.api_key_pool.report_failure(
                                key_id,
                                cooldown=self.cooldown_seconds,
                            )

                            last_error = exc

                            if retry_count >= self.max_retries:
                                raise

                            self._sleep_before_retry(
                                retry_count,
                            )

                            continue

                        else:
                            self.api_key_pool.report_success(
                                key_id
                            )

                            return result

            except Exception as exc:
                last_error = exc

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

    # =========================================================
    # Translator call
    # =========================================================

    def _call_translator(
        self,
        *,
        text: str,
        language: str,
        api_key: str,
        **kwargs: Any,
    ) -> Any:

        return self.translator.translate(
            text,
            language,
            api_key=api_key,
            **kwargs,
        )

    # =========================================================
    # Backoff
    # =========================================================

    def _sleep_before_retry(
        self,
        retry_count: int,
        *,
        retry_after: float | None = None,
    ) -> None:

        if retry_after is not None:
            delay = max(
                0.0,
                retry_after,
            )

        else:
            delay = exponential_backoff(
                retry_count,
                base=self.backoff_base,
                maximum=self.backoff_max,
            )

        time.sleep(delay)
