from __future__ import annotations

import os
import re
import time
import traceback
from typing import Any

from openai import RateLimitError

from translation.key_rate_limiter import KeyRateLimiter
from translation.observability import (
    get_logger,
    log_context,
    new_request_id,
)
from translation.rate_limiter import RateLimiter
from translation.result import TranslationResponse

from .base_translator import Base
from .client_pool import ClientPool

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


class OpenaiAPI(Base):
    DEFAULT_PROMPT = (
        "Please help me to translate the following text "
        "to {language}. Return only the translated content "
        "without including the origin text. Text: {text}"
    )

    def __init__(
        self,
        clients_config,
        language,
        prompt_template=None,
        prompt_sys_msg=None,
        temperature=1.0,
        context_flag=True,
        context_paragraph_limit=3,
        *,
        rate_limiter: RateLimiter | None = None,
        key_rate_limiter: KeyRateLimiter | None = None,
        **kwargs,
    ) -> None:
        super().__init__(None, language)

        self.client_pool = ClientPool(clients_config)

        self.model = (
            kwargs.get("model") or os.environ.get("OPENAI_API_MODEL") or "openai"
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

        self.temperature = temperature

        self.context_flag = context_flag

        self.context_paragraph_limit = (
            context_paragraph_limit or CHATGPT_CONFIG["context_paragraph_limit"]
        )

        self.rate_limiter = rate_limiter or RateLimiter(
            max_concurrent=2,
        )

        self.key_rate_limiter = key_rate_limiter or KeyRateLimiter(
            max_concurrent_per_key=1,
        )

    # =========================================================
    # Prompt
    # =========================================================

    def create_messages(
        self,
        text,
        intermediate_messages=None,
    ):
        content = self.prompt_template.format(
            text=text,
            language=self.language,
            crlf="\n",
        )

        sys_content = self.system_content or self.prompt_sys_msg.format(crlf="\n")

        messages = []

        if sys_content.strip():
            messages.append(
                {
                    "role": "system",
                    "content": sys_content,
                }
            )
        else:
            messages.append(
                {
                    "role": "system",
                    "content": ("You are a professional translator."),
                }
            )

        if intermediate_messages:
            messages.extend(intermediate_messages)

        messages.append(
            {
                "role": "user",
                "content": content,
            }
        )

        return messages

    def create_context_messages(self):
        messages = []

        if self.context_flag:
            messages.append(
                {
                    "role": "user",
                    "content": "\n".join(self.context_list),
                }
            )

            messages.append(
                {
                    "role": "assistant",
                    "content": "\n".join(self.context_translated_list),
                }
            )

        return messages

    # =========================================================
    # Client identity
    # =========================================================

    @staticmethod
    def _client_key_id(
        client_info: dict[str, Any],
    ) -> str:
        """
        Resolve a safe identifier for logging.

        Never log the real API key.
        """

        key_id = (
            client_info.get("key_id")
            or client_info.get("id")
            or client_info.get("name")
        )

        if key_id:
            return str(key_id)

        return "unknown-key"

    # =========================================================
    # API request
    # =========================================================

    def _request_completion(
        self,
        client_info: dict[str, Any],
        text: str,
    ):
        client = client_info["client"]
        model = client_info["model"]

        key_id = self._client_key_id(client_info)

        request_id = new_request_id()

        with log_context(
            api_key_id=key_id,
            request_id=request_id,
        ):
            logger.info("translation API request started")

            messages = self.create_messages(
                text,
                self.create_context_messages(),
            )

            with self.rate_limiter.limit(), self.key_rate_limiter.limit(key_id):
                completion = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=self.temperature,
                )

            logger.info("translation API request succeeded")

            return completion

    # =========================================================
    # Completion
    # =========================================================

    def create_chat_completion(
        self,
        text: str,
    ) -> TranslationResponse:
        """
        Create a chat completion.

        Returns both:
            - API completion
            - key_id used for this request
        """

        attempt_count = 0

        max_attempts = max(
            1,
            len(self.client_pool.clients),
        )

        single = getattr(
            self,
            "_single_client",
            None,
        )

        if single:
            key_id = single["key_id"]
            client = single["client"]
            model = single["model"]

            messages = self.create_messages(
                text,
                self.create_context_messages(),
            )

            completion = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=self.temperature,
            )

            return TranslationResponse(
                completion=completion,
                key_id=key_id,
            )

        while attempt_count < max_attempts:
            client_info = self.client_pool.get_client()

            key_id = client_info["key_id"]
            client = client_info["client"]
            model = client_info["model"]

            try:
                messages = self.create_messages(
                    text,
                    self.create_context_messages(),
                )

                completion = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=self.temperature,
                )

                return TranslationResponse(
                    completion=completion,
                    key_id=key_id,
                )

            except RateLimitError as exc:
                attempt_count += 1

                print(
                    f"[RateLimitError] "
                    f"key_id={key_id} "
                    f"attempt={attempt_count}/{max_attempts}: "
                    f"{exc}"
                )

                time.sleep(2)

            except Exception as exc:
                print(f"[TranslationError] key_id={key_id}: {exc}")

                traceback.print_exc()

                raise

        raise RuntimeError("All clients in the pool failed to process the request.")

    # =========================================================
    # Response parsing
    # =========================================================

    def get_translation(
        self,
        text: str,
    ) -> tuple[str | None, str]:
        """
        Return:

            translated_text,
            key_id
        """

        try:
            response = self.create_chat_completion(text)

        except Exception as exc:
            print(f"[Error] create_chat_completion raised: {exc}")
            traceback.print_exc()

            raise

        completion = response.completion
        key_id = response.key_id

        if not completion:
            raise RuntimeError("create_chat_completion returned None")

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

                msg = getattr(
                    first,
                    "message",
                    None,
                )

                if msg is None and isinstance(
                    first,
                    dict,
                ):
                    msg = first.get("message")

                if isinstance(msg, dict):
                    content = msg.get("content")
                else:
                    content = getattr(
                        msg,
                        "content",
                        None,
                    )

        except Exception:
            traceback.print_exc()

        if content is None:
            raise RuntimeError("Translation API returned empty content")

        if isinstance(
            content,
            (bytes, bytearray),
        ):
            translated_text = content.decode(
                "utf-8",
                errors="replace",
            )
        else:
            translated_text = str(content)

        if not translated_text.strip():
            raise RuntimeError("Translation API returned empty content")

        if self.context_flag:
            self.save_context(
                text,
                translated_text,
            )

        return translated_text, key_id

    # =========================================================
    # Translation
    # =========================================================

    def translate(
        self,
        text,
        needprint=True,
    ) -> tuple[str, str]:
        """
        Return:

            translated_text,
            key_id
        """

        if needprint:
            print(
                re.sub(
                    "\n{3,}",
                    "\n\n",
                    text,
                )
            )

        max_attempts = 3

        for attempt in range(
            1,
            max_attempts + 1,
        ):
            try:
                translated_text, key_id = self.get_translation(text)

                if needprint:
                    print(
                        "[bold green]"
                        + re.sub(
                            "\n{3,}",
                            "\n\n",
                            translated_text,
                        )
                        + "[/bold green]"
                    )

                return translated_text, key_id

            except RateLimitError as exc:
                if attempt >= max_attempts:
                    raise

                sleep_time = 2 ** (attempt - 1)

                print(
                    f"[RateLimitError] "
                    f"attempt={attempt}/"
                    f"{max_attempts}, "
                    f"sleep={sleep_time}s: "
                    f"{exc}"
                )

                time.sleep(sleep_time)

        raise RuntimeError("Translation failed unexpectedly")

    # =========================================================
    # Context
    # =========================================================

    def save_context(
        self,
        text,
        translated_text,
    ):
        if self.context_paragraph_limit <= 0:
            return

        self.context_list.append(text)

        self.context_translated_list.append(str(translated_text))

        if len(self.context_list) > self.context_paragraph_limit:
            self.context_list.pop(0)
            self.context_translated_list.pop(0)
