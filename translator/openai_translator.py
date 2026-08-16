from __future__ import annotations

import os
import re
import threading
import traceback
from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

from translation.exceptions import (
    TranslationAPIStatusError,
    TranslationAuthenticationError,
    TranslationConnectionError,
    TranslationEmptyResponseError,
    TranslationRateLimitError,
    TranslationServerError,
    TranslationTimeoutError,
)
from translation.observability import (
    get_logger,
    log_context,
    new_request_id,
)

from .base_translator import Base

logger = get_logger(__name__)


config = {
    "translator": {
        "chatgptapi": {
            "context_paragraph_limit": 3,
        }
    },
}


CHATGPT_CONFIG = config["translator"]["chatgptapi"]


PROMPT_ENV_MAP = {
    "user": "BBM_CHATGPTAPI_USER_MSG_TEMPLATE",
    "system": "BBM_CHATGPTAPI_SYS_MSG",
}


# BCP-47 style codes are resolved by strong cloud models but NOT by
# small local translation models: asked for "zh-hans" they may pick
# the wrong target language entirely (observed: Japanese).  The
# prompt must therefore carry a human-readable language name,
# ideally with the name in its native script.
LANGUAGE_NAMES = {
    "zh-hans": "Simplified Chinese (简体中文)",
    "zh-hant": "Traditional Chinese (繁體中文)",
    "zh-cn": "Simplified Chinese (简体中文)",
    "zh-tw": "Traditional Chinese (繁體中文)",
    "zh": "Chinese (中文)",
    "ja": "Japanese (日本語)",
    "ko": "Korean (한국어)",
    "en": "English",
    "fr": "French (français)",
    "de": "German (Deutsch)",
    "es": "Spanish (español)",
    "pt": "Portuguese (português)",
    "it": "Italian (italiano)",
    "ru": "Russian (русский)",
    "ar": "Arabic (العربية)",
}


def language_display_name(language: str) -> str:
    """
    Resolve a language code to a prompt-friendly display name.

    Unknown values pass through unchanged so custom language
    strings keep working.
    """
    if not isinstance(language, str):
        return str(language)

    return LANGUAGE_NAMES.get(
        language.strip().lower(),
        language,
    )


class OpenaiAPI(Base):
    DEFAULT_PROMPT = (
        "Please help me to translate the following text "
        "to {language}. Return only the translated content "
        "without including the origin text. "
        "Keep proper nouns such as personal names, place names "
        "and organization names in their original written form; "
        "do not translate or transliterate them.{name_clause} "
        "Text: {text}"
    )

    DEFAULT_SYS_MSG = (
        "You are a professional translator. "
        "Keep proper nouns such as personal names, place names "
        "and organization names in their original written form; "
        "do not translate or transliterate them into the target "
        "language. For example, \"Napoleon\" stays \"Napoleon\", "
        "\"London\" stays \"London\". "
        "Output only the translation."
    )

    # Only relevant for Japanese/Korean targets.  Mentioning
    # Japanese inside the prompt for OTHER targets acts as a
    # distractor for small local translation models, which then
    # translate into Japanese (observed with Hy-MT2: 4/5 runs).
    JP_KR_NAME_CLAUSE = (
        " When translating into Japanese or Korean, "
        "such names may be kept in Chinese characters "
        "instead."
    )

    JP_KR_LANGUAGES = {
        "ja",
        "japanese",
        "jp",
        "ko",
        "korean",
        "kr",
    }

    def _name_clause(self) -> str:
        """
        JP/KR name rule, only when the target language needs it.
        """
        language = str(
            self.language or ""
        ).strip().lower()

        if language in self.JP_KR_LANGUAGES:
            return self.JP_KR_NAME_CLAUSE

        return ""

    def __init__(
        self,
        clients_config: list[dict[str, Any]],
        language: str,
        prompt_template: str | None = None,
        prompt_sys_msg: str | None = None,
        temperature: float = 1.0,
        context_flag: bool = True,
        context_paragraph_limit: int = 3,
        **kwargs: Any,
    ) -> None:

        super().__init__(
            None,
            language,
        )

        if not clients_config:
            raise ValueError("clients_config must not be empty")

        self.language = language

        self.temperature = temperature

        self.context_flag = context_flag

        self.context_paragraph_limit = (
            context_paragraph_limit or CHATGPT_CONFIG["context_paragraph_limit"]
        )

        self.prompt_template = (
            prompt_template
            or os.environ.get(PROMPT_ENV_MAP["user"])
            or self.DEFAULT_PROMPT
        )

        self.prompt_sys_msg = (
            prompt_sys_msg
            or os.environ.get("OPENAI_API_SYS_MSG")
            or os.environ.get(PROMPT_ENV_MAP["system"])
            or ""
        )

        self.system_content = os.environ.get("OPENAI_API_SYS_MSG") or ""

        # -----------------------------------------------------
        # Client configuration
        #
        # APIKeyPool chooses api_key.
        #
        # This mapping only resolves:
        #
        # api_key -> base_url / model / client
        # -----------------------------------------------------

        self.client_configs: dict[
            str,
            dict[str, Any],
        ] = {}

        self.clients: dict[
            str,
            OpenAI,
        ] = {}

        for index, item in enumerate(clients_config):
            api_key = item.get("api_key")

            base_url = item.get("base_url")

            model = item.get("model")

            if not api_key:
                raise ValueError(f"Client config #{index} missing api_key")

            if not base_url:
                raise ValueError(f"Client config #{index} missing base_url")

            if not model:
                raise ValueError(f"Client config #{index} missing model")

            api_key = str(api_key)

            self.client_configs[api_key] = {
                "base_url": str(base_url),
                "model": str(model),
                "key_id": str(item.get("key_id") or api_key),
            }

        # -----------------------------------------------------
        # Context
        #
        # Context is isolated by chapter.
        # -----------------------------------------------------

        self._context_lock = threading.Lock()

        self._context: dict[
            str,
            tuple[
                list[str],
                list[str],
            ],
        ] = {}

    # =========================================================
    # Client
    # =========================================================

    def _get_client(
        self,
        api_key: str,
    ) -> tuple[
        OpenAI,
        str,
    ]:

        if api_key not in self.client_configs:
            raise ValueError(
                "API key supplied by "
                "TranslationGateway is not "
                "present in client_config.json"
            )

        client_config = self.client_configs[api_key]

        base_url = client_config["base_url"]

        model = client_config["model"]

        if api_key not in self.clients:
            self.clients[api_key] = OpenAI(
                api_key=api_key,
                base_url=base_url,
                # API-level retry belongs to TranslationGateway.  Keeping
                # the SDK at one attempt prevents nested backoff and duplicate
                # 429 handling.
                max_retries=0,
                # The SDK default (600s) lets one slow or hung
                # provider request stall a worker - and via the
                # per-key limiter, every worker sharing that key -
                # for ten minutes.  Fail earlier so the gateway
                # can cool the key down and fail over.
                timeout=120.0,
            )

        return (
            self.clients[api_key],
            model,
        )

    # =========================================================
    # Prompt
    # =========================================================

    def create_messages(
        self,
        text: str,
        intermediate_messages=None,
    ):
        content = self.prompt_template.format(
            text=text,
            language=language_display_name(
                self.language
            ),
            name_clause=self._name_clause(),
            crlf="\n",
        )

        if self.system_content:
            sys_content = self.system_content

        else:
            sys_content = self.prompt_sys_msg.format(crlf="\n")

        if not sys_content.strip():
            sys_content = (
                self.DEFAULT_SYS_MSG
                + self._name_clause()
            )

        messages = [
            {
                "role": "system",
                "content": sys_content,
            }
        ]

        if intermediate_messages:
            messages.extend(intermediate_messages)

        messages.append(
            {
                "role": "user",
                "content": content,
            }
        )

        return messages

    # =========================================================
    # Context
    # =========================================================

    def create_context_messages(
        self,
        chapter_id: str | None = None,
    ):
        if not self.context_flag:
            return []

        if not chapter_id:
            return []

        with self._context_lock:
            context = self._context.get(chapter_id)

            if context is None:
                return []

            context_list, translated_list = context

            if not context_list:
                return []

            return [
                {
                    "role": "user",
                    "content": "\n".join(context_list),
                },
                {
                    "role": "assistant",
                    "content": "\n".join(translated_list),
                },
            ]

    def save_context(
        self,
        text: str,
        translated_text: str,
        chapter_id: str | None = None,
    ) -> None:

        if not self.context_flag or self.context_paragraph_limit <= 0 or not chapter_id:
            return

        with self._context_lock:
            if chapter_id not in self._context:
                self._context[chapter_id] = (
                    [],
                    [],
                )

            context_list, translated_list = self._context[chapter_id]

            context_list.append(text)

            translated_list.append(str(translated_text))

            while len(context_list) > self.context_paragraph_limit:
                context_list.pop(0)
                translated_list.pop(0)

    # =========================================================
    # API exception mapping
    # =========================================================

    @staticmethod
    def _raise_translation_error(
        exc: Exception,
    ) -> None:

        if isinstance(
            exc,
            RateLimitError,
        ):
            retry_after = None

            response = getattr(
                exc,
                "response",
                None,
            )

            if response is not None:
                headers = getattr(
                    response,
                    "headers",
                    None,
                )

                if headers:
                    value = headers.get("retry-after")

                    if value:
                        try:
                            retry_after = float(value)
                        except (
                            TypeError,
                            ValueError,
                        ):
                            retry_after = None

            raise TranslationRateLimitError(
                str(exc),
                retry_after=retry_after,
            ) from exc

        if isinstance(
            exc,
            AuthenticationError,
        ):
            raise TranslationAuthenticationError(str(exc)) from exc

        if isinstance(
            exc,
            APITimeoutError,
        ):
            raise TranslationTimeoutError(str(exc)) from exc

        if isinstance(
            exc,
            APIConnectionError,
        ):
            raise TranslationConnectionError(str(exc)) from exc

        if isinstance(
            exc,
            InternalServerError,
        ):
            raise TranslationServerError(str(exc)) from exc

        # Unmapped HTTP status errors (404, 400, 422, ...) must not
        # escape as raw SDK exceptions: the gateway would then be
        # unable to cool down the key or fail over to another key.
        if isinstance(
            exc,
            APIStatusError,
        ):
            raise TranslationAPIStatusError(
                str(exc),
                status_code=getattr(
                    exc,
                    "status_code",
                    None,
                ),
            ) from exc

        raise exc

    # =========================================================
    # API request
    # =========================================================

    def create_chat_completion(
        self,
        text: str,
        *,
        api_key: str,
        key_id: str | None = None,
        chapter_id: str | None = None,
    ):

        client, model = self._get_client(api_key)

        messages = self.create_messages(
            text,
            self.create_context_messages(chapter_id),
        )

        key_id = key_id or self.client_configs[api_key]["key_id"]

        request_id = new_request_id()

        with log_context(
            # Masked: the raw api_key must never reach log output.
            api_key_id=self._safe_key_id(key_id),
            request_id=request_id,
        ):
            logger.info("translation API request started")

            try:
                completion = self._request_completion(
                    client=client,
                    model=model,
                    messages=messages,
                )

            except Exception as exc:
                self._raise_translation_error(exc)

                raise

            logger.info("translation API request succeeded")

            return completion

    def _request_completion(
        self,
        *,
        client: OpenAI,
        model: str,
        messages: list[dict[str, str]],
    ) -> Any:
        """Perform exactly one SDK request.

        Retry, cooldown, key failover and backoff are intentionally handled
        by TranslationGateway.  This method is the single OpenAI request
        entry point so no lower layer can accidentally add another retry loop.
        """

        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=self.temperature,
        )

    # =========================================================
    # Response
    # =========================================================

    def get_translation(
        self,
        text: str,
        *,
        api_key: str,
        key_id: str | None = None,
        chapter_id: str | None = None,
    ) -> str:

        completion = self.create_chat_completion(
            text,
            api_key=api_key,
            key_id=key_id,
            chapter_id=chapter_id,
        )

        if not completion:
            raise RuntimeError("Translation API returned None")

        content = None

        try:
            choices = getattr(
                completion,
                "choices",
                None,
            )

            if not choices and isinstance(
                completion,
                dict,
            ):
                choices = completion.get("choices")

            if choices:
                first = choices[0]

                message = getattr(
                    first,
                    "message",
                    None,
                )

                if message is None and isinstance(
                    first,
                    dict,
                ):
                    message = first.get("message")

                if isinstance(
                    message,
                    dict,
                ):
                    content = message.get("content")

                else:
                    content = getattr(
                        message,
                        "content",
                        None,
                    )

        except Exception:
            traceback.print_exc()

        if content is None:
            raise TranslationEmptyResponseError(
                "Translation API returned empty content"
            )

        translated_text = str(content)

        if not translated_text.strip():
            raise TranslationEmptyResponseError(
                "Translation API returned empty content"
            )

        self.save_context(
            text,
            translated_text,
            chapter_id=chapter_id,
        )

        return translated_text

    # =========================================================
    # Translation
    # =========================================================

    def translate(
        self,
        text: str,
        language: str | None = None,
        *,
        api_key: str,
        key_id: str | None = None,
        chapter_id: str | None = None,
        needprint: bool = False,
        **kwargs: Any,
    ) -> str:

        # Gateway provides the actual language.
        if language:
            self.language = language

        if needprint:
            print(
                re.sub(
                    r"\n{3,}",
                    "\n\n",
                    text,
                )
            )

        try:
            translated_text = self.get_translation(
                text,
                api_key=api_key,
                key_id=key_id,
                chapter_id=chapter_id,
            )

        except Exception:
            raise

        if needprint:
            print("[Translation]")

            print(
                re.sub(
                    r"\n{3,}",
                    "\n\n",
                    translated_text,
                )
            )

        return translated_text

    # =========================================================
    # Safe key logging
    # =========================================================

    @staticmethod
    def _safe_key_id(
        api_key: str,
    ) -> str:

        if not api_key:
            return "unknown-key"

        if len(api_key) <= 8:
            return "key-****"

        return api_key[:4] + "..." + api_key[-4:]
