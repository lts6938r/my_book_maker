import re
import threading
import time
import os
from os import environ
from threading import Lock
import traceback
from .client_pool import ClientPool
from openai import RateLimitError
from rich import print
from .base_translator import Base
from concurrent.futures import ThreadPoolExecutor, as_completed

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
        "Please help me to translate the following text to {language}. Return only the translated content without including the origin text. Text: {text}"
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
        **kwargs,
    ) -> None:
        super().__init__(None, language)

        # Initialize the client pool
        self.client_pool = ClientPool(clients_config)

        # default model can be overridden by environment or by callers
        self.model = kwargs.get("model") or os.environ.get("OPENAI_API_MODEL") or "openai"
        self.prompt_template = (
            prompt_template
            or environ.get(PROMPT_ENV_MAP["user"])
            or self.DEFAULT_PROMPT
        )
        self.prompt_sys_msg = (
            prompt_sys_msg
            or environ.get("OPENAI_API_SYS_MSG")
            or environ.get(PROMPT_ENV_MAP["system"])
            or ""
        )
        self.system_content = environ.get("OPENAI_API_SYS_MSG") or ""
        self.temperature = temperature
        self.context_flag = context_flag
        self.context_paragraph_limit = context_paragraph_limit or CHATGPT_CONFIG["context_paragraph_limit"]
        self._api_lock = Lock()

    def create_messages(self, text, intermediate_messages=None):
        content = self.prompt_template.format(
            text=text, language=self.language, crlf="\n"
        )

        sys_content = self.system_content or self.prompt_sys_msg.format(crlf="\n")
        messages = []
        if sys_content.strip():
            messages.append({"role": "system", "content": sys_content})
        else:
            messages.append({"role": "system", "content": "You are a professional translator."})

        if intermediate_messages:
            messages.extend(intermediate_messages)

        messages.append({"role": "user", "content": content})
        return messages

    def create_context_messages(self):
        messages = []
        if self.context_flag:
            messages.append({"role": "user", "content": "\n".join(self.context_list)})
            messages.append(
                {
                    "role": "assistant",
                    "content": "\n".join(self.context_translated_list),
                }
            )
        return messages

    def create_chat_completion(self, text):
        """
        Create a chat completion using the next available client in the pool.
        """
        attempt_count = 0
        max_attempts = len(self.client_pool.clients)  # Try all clients in the pool
        single = getattr(self, "_single_client", None)
        if single:
            client = single.get("client") if isinstance(single, dict) else single["client"]
            model = single.get("model") if isinstance(single, dict) else single["model"]
            try:
                messages = self.create_messages(text, self.create_context_messages())
                completion = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=self.temperature,
                )
                return completion
            except Exception as e:
                print(f"[Error] Bound client failed to create completion: {e}")
                traceback.print_exc()
                raise

        # Try each client in the pool once; if a client fails or returns an unexpected
        # response, move on to the next client instead of raising immediately.
        last_exception = None
        while attempt_count < max_attempts:
            try:
                client_info = self.client_pool.get_client()  # Get the next client and its model from the pool
                client = client_info["client"]
                model = client_info["model"]  # Get the model associated with this client
                messages = self.create_messages(text, self.create_context_messages())
                
                completion = client.chat.completions.create(
                    model=model,  # Use the model specified for this client
                    messages=messages,
                    temperature=self.temperature,
                )
                
                return completion
            except RateLimitError as e:
                print(f"[RateLimitError] {e}. Trying next client...")
                attempt_count += 1
                time.sleep(2)  # Wait before retrying
            except Exception as e:
                print(f"[Error] Failed to create chat completion: {e}")
                traceback.print_exc()
                raise e
        raise Exception("All clients in the pool failed to process the request.")

    def get_translation(self, text):
        """
        Get the translation for the given text using the client pool.
        """
        completion = None
        try:
            completion = self.create_chat_completion(text)
        except Exception as e:
            print(f"[Error] create_chat_completion raised: {e}")
            traceback.print_exc()
            return None

        # Defensive: ensure completion and choices exist
        if not completion:
            print("[Warn] create_chat_completion returned None")
            return None

        # Safely extract content from completion. Support both object and dict shapes.
        content = None
        try:
            choices = getattr(completion, "choices", None)
            if not choices:
                # maybe dict-like
                if isinstance(completion, dict):
                    choices = completion.get("choices")

            if choices and len(choices) > 0:
                first = choices[0]
                # try attribute access
                msg = getattr(first, "message", None)
                if msg is None and isinstance(first, dict):
                    msg = first.get("message")

                if isinstance(msg, dict):
                    content = msg.get("content")
                else:
                    content = getattr(msg, "content", None)
        except Exception:
            traceback.print_exc()

        if content is None:
            t_text = None
        else:
            try:
                if isinstance(content, (bytes, bytearray)):
                    t_text = content.decode("utf-8", errors="replace")
                else:
                    t_text = str(content)
            except Exception:
                traceback.print_exc()
                t_text = None

        if self.context_flag:
            # save_context will normalize None -> "" to keep joins safe
            self.save_context(text, t_text)

        return t_text

    def save_context(self, text, t_text):
        if self.context_paragraph_limit > 0:
            # Ensure we only store strings in translated list (join expects strings)
            self.context_list.append(text)
            self.context_translated_list.append("") if t_text is None else self.context_translated_list.append(str(t_text))
            if len(self.context_list) > self.context_paragraph_limit:
                self.context_list.pop(0)
                self.context_translated_list.pop(0)

    def translate(self, text, needprint=True):
        start_time = time.time()
        if needprint:
            print(re.sub("\n{3,}", "\n\n", text))

        attempt_count = 0
        max_attempts = 3
        t_text = ""

        while attempt_count < max_attempts:
            try:
                t_text = self.get_translation(text)
                break
            except RateLimitError as e:
                sleep_time = 10  # Fixed sleep time for rate limit errors
                print(e, f"will sleep {sleep_time} seconds")
                time.sleep(sleep_time)
                attempt_count += 1
                if attempt_count == max_attempts:
                    print(f"Get {attempt_count} consecutive exceptions")
                    raise
            except Exception as e:
                # If the exception indicates the content was blocked/inspected,
                # return None so loader writes JSON null and continues.
                msg = str(e)
                print(msg)
                traceback.print_exc()
                return None
        if needprint:
            print("[bold green]" + re.sub("\n{3,}", "\n\n", t_text) + "[/bold green]")

        return t_text


    def translate_list(self, plist):
        """
        Translate a list of paragraphs concurrently.
        """
        input_texts = [p.get_text().strip() for p in plist]
        if not input_texts:
            return []

        results = [None] * len(input_texts)

        def translate_task(index, text):
            if not text:  # Skip empty or invalid text
                return index, None
            try:
                translated_text = self.translate(text, needprint=False)
                return index, translated_text
            except Exception as e:
                msg = str(e)
                print(f"[Error] Failed to translate text: {text}. Error: {msg}")
                traceback.print_exc()
                return index, None

        with ThreadPoolExecutor(max_workers=2) as executor:  # Use 3 threads for 3 clients
            future_to_index = {
                executor.submit(translate_task, i, text): i for i, text in enumerate(input_texts)
            }
            for future in as_completed(future_to_index):
                index, translated_text = future.result()
                results[index] = translated_text

        return results
