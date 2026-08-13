"""
Task integration layer: bridges task_system.py with business logic.

This module provides:
- Stateless translation functions
- Task builders for JSON files
- Result processors for idempotent writes
- Progress tracking compatible with tqdm
"""

import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from persistence.repository import ChapterRepository, TaskRepository
from task_system import (
    ChapterTask,
    RetryPolicy,
    TaskExecutionResult,
)


class TranslationParagraph:
    """Wrapper for a single paragraph translation request."""

    def __init__(self, original_text: str, item_dict: dict, item_index: int):
        """
        Args:
            original_text: The text to translate
            item_dict: Reference to the JSON item dict (to store result in-place)
            item_index: Index in the JSON array (for progress tracking)
        """
        self.original_text = original_text
        self.item_dict = item_dict
        self.item_index = item_index
        self.translated_text: str | None = None
        self.error: str | None = None


def translate_paragraph(
    original_text: str,
    translator: Any,
    language: str,
) -> str:
    """
    Execute one translation request.

    The translator instance may own model/client state,
    but this function does not maintain task-level state itself.
    """

    if not original_text or not original_text.strip():
        return original_text

    try:
        result = translator.translate(original_text)

        if isinstance(result, bytes):
            result = result.decode(
                "utf-8",
                errors="replace",
            )

        if result is None:
            raise RuntimeError("Translator returned None")

        result = str(result)

        if not result.strip():
            raise RuntimeError("Translator returned empty result")

        return result

    except Exception as exc:
        raise RuntimeError(f"Translation error: {exc}") from exc


class JSONTaskBuilder:
    """Build ChapterTask objects from JSON files."""

    @staticmethod
    def build_translation_tasks_from_json(
        json_path: str,
        chapter_id: str,
    ) -> tuple[list[TranslationParagraph], list[dict[str, Any]]]:
        """
        Load JSON file and build translation tasks.

        Invalid entries are preserved in the original list instead of being
        silently removed.
        """
        if not os.path.exists(json_path):
            raise FileNotFoundError(f"JSON file not found: {json_path}")

        with open(json_path, encoding="utf-8") as f:
            items = json.load(f)

        if not isinstance(items, list):
            raise ValueError(
                f"Expected JSON root to be list, got {type(items).__name__}"
            )

        tasks: list[TranslationParagraph] = []

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                print(f"[Warn] {json_path}: item {idx} is not an object; skipping")
                continue

            if item.get("translated") not in (None, ""):
                continue

            original = item.get("original", "")

            if not isinstance(original, str):
                print(
                    f"[Warn] {json_path}: item {idx} has non-string original; skipping"
                )
                continue

            if not original.strip():
                continue

            tasks.append(
                TranslationParagraph(
                    original_text=original,
                    item_dict=item,
                    item_index=idx,
                )
            )

        return tasks, items


class ResultProcessor:
    """Process and persist translation results."""

    @staticmethod
    def apply_translation_to_json_item(
        para: TranslationParagraph,
        translation_result: str,
    ) -> None:
        """
        Apply translation result to JSON item dict (idempotent write).

        Args:
            para: TranslationParagraph with item_dict reference
            translation_result: Translated text
        """
        # Idempotent: check if already set
        if para.item_dict.get("translated") not in (None, ""):
            return  # Already has a translation

        # Store translation
        if isinstance(translation_result, bytes):
            translation_result = translation_result.decode("utf-8", errors="replace")

        para.item_dict["translated"] = (
            str(translation_result) if translation_result else None
        )

    @staticmethod
    def save_json_file_atomically(
        json_path: str,
        items: list,
    ) -> None:
        """
        Save JSON file with atomic write (write to temp, then rename).

        Args:
            json_path: Path to JSON file
            items: Full list of items to save
        """
        parent = os.path.dirname(os.path.abspath(json_path))

        fd, temp_path = tempfile.mkstemp(
            prefix=".translation-",
            suffix=".tmp",
            dir=parent,
        )

        try:
            with os.fdopen(
                fd,
                "w",
                encoding="utf-8",
            ) as f:
                json.dump(
                    items,
                    f,
                    ensure_ascii=False,
                    indent=2,
                )

            os.replace(
                temp_path,
                json_path,
            )

        except Exception as exc:
            try:
                os.remove(temp_path)
            except OSError:
                pass

            raise RuntimeError(f"Failed to save JSON: {exc}") from exc
        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            # Atomic rename
            os.replace(temp_path, json_path)
        except Exception as e:
            # Clean up temp file
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            raise RuntimeError(f"Failed to save JSON: {e}") from e


class JSONFileTaskExecutor:
    """
    Execute translation work for one JSON chapter.

    One JSON file corresponds to one ChapterTask.

    The ChapterTask is the persisted/recoverable unit.

    Paragraphs remain an internal implementation detail and
    are translated sequentially inside the chapter executor.
    """

    def __init__(
        self,
        json_path: str,
        translator: Any,
        language: str,
        task_id: str,
        chapter_id: str | None = None,
        chapter_index: int = 0,
        retry_policy: RetryPolicy | None = None,
        repository: TaskRepository | None = None,
        chapter_repository: ChapterRepository | None = None,
    ):
        self.json_path = json_path
        self.translator = translator
        self.language = language

        self.task_id = task_id

        self.chapter_id = (
            chapter_id
            or Path(json_path).stem
        )

        self.chapter_index = chapter_index

        self.retry_policy = (
            retry_policy
            or RetryPolicy()
        )

        self.repository = repository
        self.chapter_repository = chapter_repository

        self.items: list = []

        self.tasks = []

        self.task_by_id: dict = {}

        self._persist_lock = threading.Lock()

    # =========================================================
    # Load
    # =========================================================

    def load_tasks(self) -> int:
        """
        Load JSON translation items.

        This does not create ChapterTask objects.
        ChapterTask is created by TaskManager / CLI.
        """
        self.tasks, self.items = (
            JSONTaskBuilder.build_translation_tasks_from_json(
                self.json_path,
                self.chapter_id,
            )
        )

        self.task_by_id = {
            task.item_index: task
            for task in self.tasks
        }

        return len(self.tasks)

    # =========================================================
    # Chapter handler
    # =========================================================

    def create_chapter_handler(
        self,
    ) -> Callable:
        """
        Create WorkerPool handler.

        WorkerPool processes one ChapterTask.

        The executor handles all paragraphs belonging
        to that chapter.
        """

        def handler(
            chapter_task: ChapterTask,
            worker_pool,
        ):
            try:
                return self.execute_chapter(
                    chapter_task
                )

            except Exception as exc:
                error = str(exc)

                chapter_task.error = error

                retry_count = int(
                    getattr(
                        chapter_task,
                        "retry_count",
                        0,
                    )
                )

                should_retry = (
                    self.retry_policy.should_retry(
                        error,
                        retry_count,
                    )
                )

                if should_retry:
                    return (
                        TaskExecutionResult.retry_result(
                            error
                        )
                    )

                return (
                    TaskExecutionResult.failure_result(
                        error
                    )
                )

        return handler

    # =========================================================
    # Chapter execution
    # =========================================================

    def execute_chapter(
        self,
        chapter_task: ChapterTask,
    ) -> TaskExecutionResult:
        """
        Translate all unfinished paragraphs in this chapter.
        """

        # -----------------------------------------------------
        # Important:
        # if all paragraphs are already translated, this is
        # an idempotent SUCCESS.
        # -----------------------------------------------------

        if not self.tasks:
            self.load_tasks()

        if not self.tasks:
            self.persist_results()

            return (
                TaskExecutionResult.success_result()
            )

        for para in self.tasks:

            # -------------------------------------------------
            # Idempotency:
            #
            # If JSON already contains a translation result,
            # do not call the external API again.
            #
            # Adjust this condition to match the actual
            # TranslationParagraph fields in your project.
            # -------------------------------------------------

            if self._paragraph_already_translated(
                para
            ):
                continue

            result = translate_paragraph(
                para.original_text,
                self.translator,
                self.language,
            )

            ResultProcessor.apply_translation_to_json_item(
                para,
                result,
            )

        # -----------------------------------------------------
        # Persist JSON BEFORE marking ChapterTask SUCCESS.
        #
        # This ordering is important.
        #
        # JSON save succeeds
        #       ↓
        # Chapter SUCCESS
        #
        # If JSON save fails, the chapter remains retryable.
        # -----------------------------------------------------

        self.persist_results()

        return (
            TaskExecutionResult.success_result()
        )

    # =========================================================
    # Idempotency
    # =========================================================

    @staticmethod
    def _paragraph_already_translated(
        para: Any,
    ) -> bool:
        """
        Detect whether a paragraph already contains a
        persisted translation.

        This method intentionally supports several common
        field names because the existing JSON model may differ.
        """

        for attr in (
            "translated",
            "translation",
            "translated_text",
        ):
            value = getattr(
                para,
                attr,
                None,
            )

            if isinstance(value, bool):
                if value:
                    return True

            elif isinstance(value, str) and value.strip():
                return True

        return False

    # =========================================================
    # Persistence
    # =========================================================

    def persist_results(self) -> None:
        """
        Atomically persist chapter JSON.
        """
        with self._persist_lock:
            ResultProcessor.save_json_file_atomically(
                self.json_path,
                self.items,
            )