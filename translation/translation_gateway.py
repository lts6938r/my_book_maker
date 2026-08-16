from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from translation.api_key_pool import APIKeyPool
from translation.observability import get_logger

from .backoff import exponential_backoff
from .exceptions import (
    TranslationAPIStatusError,
    TranslationAuthenticationError,
    TranslationConnectionError,
    TranslationEmptyResponseError,
    TranslationRateLimitError,
    TranslationServerError,
    TranslationTimeoutError,
)
from .key_rate_limiter import KeyRateLimiter, RateLimiter

logger = get_logger(__name__)


@dataclass(frozen=True)
class TranslationGatewayResult:
    """Successful translation plus the key used for the request."""

    translated_text: str
    key_id: str


class TranslationGateway:
    """
    Reliability boundary around external translation API.

    Responsibilities:
        - API key acquisition
        - global concurrency limiting
        - per-key concurrency limiting
        - key cooldown
        - key disable/failover
        - API-level retry/backoff

    Does NOT own:
        - chapter retry policy
        - SQLite
        - WorkerPool
        - prompt construction
        - context management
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
    ) -> str:
        """
        Execute one reliable translation request.

        One call may internally retry at API level.

        WorkerPool is NOT involved here.
        """

        return self.translate_with_metadata(
            text,
            language,
            **kwargs,
        ).translated_text

    def translate_with_metadata(
        self,
        text: str,
        language: str,
        **kwargs: Any,
    ) -> TranslationGatewayResult:
        """Translate with API-level reliability and return key metadata."""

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
                                    key_id=key_id,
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

                            logger.warning(
                                "gateway_key_rate_limited "
                                "key=%s cooldown=%.1fs "
                                "retry=%d/%d",
                                hash(key_id),
                                retry_after,
                                retry_count + 1,
                                self.max_retries,
                            )

                            last_error = exc

                            if retry_count >= self.max_retries:
                                raise

                            # The limited key is already cooling down
                            # in the pool, so the next acquire fails
                            # over to a healthy key immediately.  Only
                            # regular backoff is needed here; sleeping
                            # for retry_after would stall every worker
                            # and every other key for the whole
                            # cooldown window.  When no healthy key
                            # exists, acquire() itself waits for the
                            # cooldown to expire.
                            self._sleep_before_retry(
                                retry_count
                            )

                            continue

                        except TranslationAuthenticationError as exc:

                            self.api_key_pool.report_failure(
                                key_id,
                                disable=True,
                            )

                            logger.warning(
                                "gateway_key_disabled "
                                "key=%s retry=%d/%d",
                                hash(key_id),
                                retry_count + 1,
                                self.max_retries,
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
                            TranslationAPIStatusError,
                            TranslationEmptyResponseError,
                        ) as exc:

                            self.api_key_pool.report_failure(
                                key_id,
                                cooldown=self.cooldown_seconds,
                            )

                            logger.warning(
                                "gateway_retry "
                                "type=%s key=%s "
                                "cooldown=%.1fs "
                                "retry=%d/%d error=%s",
                                type(exc).__name__,
                                hash(key_id),
                                self.cooldown_seconds,
                                retry_count + 1,
                                self.max_retries,
                                exc,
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
                                key_id
                            )

                            return TranslationGatewayResult(
                                translated_text=str(result),
                                key_id=key_id,
                            )

            except (
                TranslationRateLimitError,
                TranslationAuthenticationError,
                TranslationTimeoutError,
                TranslationConnectionError,
                TranslationServerError,
                TranslationAPIStatusError,
                TranslationEmptyResponseError,
            ) as exc:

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
        key_id: str | None = None,
        **kwargs: Any,
    ) -> str:

        return self.translator.translate(
            text,
            language,
            api_key=api_key,
            key_id=key_id,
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
