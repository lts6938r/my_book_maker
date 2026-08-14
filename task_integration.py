"""
Task integration layer: bridges task_system.py with business logic.

This module provides:
- Stateless translation functions
- Task builders for JSON files
- Result processors for idempotent writes
- Progress tracking compatible with tqdm
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from persistence.repository import ChapterRepository, TaskRepository
from retry.policy import RetryPolicy
from task_system import (
    ChapterTask,
    TaskExecutionResult,
)
from translation.observability import (
    get_logger,
)

logger = get_logger(__name__)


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


@dataclass(frozen=True)
class ParagraphTranslationResult:
    translated_text: str
    worker_id: str | None = None
    key_id: str | None = None


def translate_paragraph(
    original_text: str,
    translator: Any,
    language: str,
    *,
    task_id: str | None = None,
    chapter_id: str | None = None,
    worker_id: str | None = None,
) -> ParagraphTranslationResult:
    """
    Execute one translation request.

    Observability metadata is attached to the result.
    """

    if not original_text or not original_text.strip():
        return ParagraphTranslationResult(
            translated_text=original_text,
            worker_id=worker_id,
        )

    try:
        result = translator.translate(original_text)

        key_id = None

        # New translator API:
        #
        # (
        #     translated_text,
        #     key_id,
        # )
        if isinstance(result, tuple):
            translated_text = result[0]

            if len(result) > 1:
                key_id = result[1]

        else:
            # Backward compatibility with existing
            # translators.
            translated_text = result

        if isinstance(
            translated_text,
            bytes,
        ):
            translated_text = translated_text.decode(
                "utf-8",
                errors="replace",
            )

        if translated_text is None:
            raise RuntimeError("Translator returned None")

        translated_text = str(translated_text)

        if not translated_text.strip():
            raise RuntimeError("Translator returned empty result")

        return ParagraphTranslationResult(
            translated_text=translated_text,
            worker_id=worker_id,
            key_id=key_id,
        )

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

        self.chapter_id = chapter_id or Path(json_path).stem

        self.chapter_index = chapter_index

        self.retry_policy = retry_policy or RetryPolicy()

        self.repository = repository
        self.chapter_repository = chapter_repository

        self.items: list = []

        self.tasks = []

        self.task_by_id: dict = {}

        self._persist_lock = threading.Lock()

    # =========================================================
    # Load
    # =========================================================
    def _log_translation(
        self,
        *,
        para: TranslationParagraph,
        worker_id: str | None,
        key_id: str | None,
    ) -> None:
        logger.info(
            "translation_success "
            "task_id=%s "
            "chapter_id=%s "
            "chapter_index=%s "
            "paragraph_index=%s "
            "worker_id=%s "
            "key_id=%s",
            self.task_id,
            self.chapter_id,
            self.chapter_index,
            para.item_index,
            worker_id,
            key_id,
        )

    def load_tasks(self) -> int:
        """
        Load JSON translation items.

        This does not create ChapterTask objects.
        ChapterTask is created by TaskManager / CLI.
        """
        self.tasks, self.items = JSONTaskBuilder.build_translation_tasks_from_json(
            self.json_path,
            self.chapter_id,
        )

        self.task_by_id = {task.item_index: task for task in self.tasks}

        return len(self.tasks)

    # =========================================================
    # Chapter handler
    # =========================================================

    def create_chapter_handler(
        self,
    ) -> Callable:
        """
        Create WorkerPool handler.

        worker_id belongs to the concrete Worker,
        not the WorkerPool.
        """

        def handler(
            chapter_task: ChapterTask,
            worker_pool,
            worker_id: str | None = None,
        ):
            try:
                return self.execute_chapter(
                    chapter_task=chapter_task,
                    worker_id=worker_id,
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

                should_retry = self.retry_policy.should_retry(
                    error,
                    retry_count,
                )

                if should_retry:
                    return TaskExecutionResult.retry_result(error)

                return TaskExecutionResult.failure_result(error)

        return handler

    # =========================================================
    # Chapter execution
    # =========================================================

    def execute_chapter(
        self,
        chapter_task: ChapterTask,
        worker_id: str | None = None,
    ) -> TaskExecutionResult:
        """
        Translate all unfinished paragraphs.

        Observability context:

            task_id
            chapter_id
            worker_id
            key_id
        """

        if not self.tasks:
            self.load_tasks()

        if not self.tasks:
            self.persist_results()

            return TaskExecutionResult.success_result()

        for para in self.tasks:
            if self._paragraph_already_translated(para):
                continue

            result = translate_paragraph(
                para.original_text,
                self.translator,
                self.language,
                task_id=self.task_id,
                chapter_id=self.chapter_id,
                worker_id=worker_id,
            )

            ResultProcessor.apply_translation_to_json_item(
                para,
                result.translated_text,
            )

            self._log_translation(
                para=para,
                worker_id=worker_id,
                key_id=result.key_id,
            )

        self.persist_results()

        return TaskExecutionResult.success_result()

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
