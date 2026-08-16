"""
Task integration layer.

Runtime execution unit:
    ChapterTask
        -> TaskQueue
        -> WorkerPool
        -> JSONFileTaskExecutor
        -> TranslationGateway
        -> chapter JSON result

Important architectural rules:
- ChapterTask is the only runtime execution unit.
- Task is never created/enqueued by this module.
- WorkerPool owns retry scheduling.
- JSONFileTaskExecutor performs exactly one chapter execution attempt.
- TranslationGateway performs one actual translation request.
- This module does not implement retry loops.
- JSON is result/output storage only; task state belongs to Repository.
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

from task_system import ChapterTask, TaskExecutionResult
from translation.observability import (
    get_logger,
    log_context,
)
from translation.translation_gateway import TranslationGateway

logger = get_logger(__name__)


# ============================================================================
# Paragraph model
# ============================================================================


class TranslationParagraph:
    """Internal representation of one untranslated JSON paragraph."""

    def __init__(
        self,
        original_text: str,
        item_dict: dict[str, Any],
        item_index: int,
    ) -> None:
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


# ============================================================================
# Translation boundary
# ============================================================================


def translate_paragraph(
    text: str,
    gateway: TranslationGateway,
    language: str,
    *,
    task_id: str | None = None,
    chapter_id: str | None = None,
    worker_id: str | None = None,
) -> ParagraphTranslationResult:

    translate_with_metadata = getattr(
        gateway,
        "translate_with_metadata",
        None,
    )

    if translate_with_metadata is not None:
        gateway_result = translate_with_metadata(
            text,
            language,
            task_id=task_id,
            chapter_id=chapter_id,
            worker_id=worker_id,
        )
        translated_text = gateway_result.translated_text
        key_id = gateway_result.key_id
    else:
        # Keep lightweight test doubles compatible with the string gateway
        # contract while production TranslationGateway supplies key metadata.
        translated_text = gateway.translate(
            text,
            language,
            task_id=task_id,
            chapter_id=chapter_id,
            worker_id=worker_id,
        )
        key_id = None

    if translated_text is None:
        raise RuntimeError("Translation gateway returned None")

    translated_text = str(translated_text)

    if not translated_text.strip():
        raise RuntimeError("Translation gateway returned empty text")

    return ParagraphTranslationResult(
        translated_text=translated_text,
        worker_id=worker_id,
        key_id=key_id,
    )


# ============================================================================
# JSON task builder
# ============================================================================


class JSONTaskBuilder:
    """
    Build internal paragraph work from a chapter JSON file.

    This class does NOT create ChapterTask objects.

    ChapterTask lifecycle is managed by the task system/repository layer.
    """

    @staticmethod
    def build_translation_tasks_from_json(
        json_path: str,
        chapter_id: str,
    ) -> tuple[list[TranslationParagraph], list[dict[str, Any]]]:
        """
        Load a chapter JSON file.

        Existing translations are skipped, but their original JSON entries
        remain untouched in the returned item list.
        """

        path = Path(json_path)

        if not path.exists():
            raise FileNotFoundError(f"JSON file not found: {json_path}")

        try:
            with path.open("r", encoding="utf-8") as file:
                items = json.load(file)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in chapter file: {json_path}") from exc

        if not isinstance(items, list):
            raise ValueError(
                f"Expected JSON root to be list, got {type(items).__name__}"
            )

        tasks: list[TranslationParagraph] = []

        for index, item in enumerate(items):
            if not isinstance(item, dict):
                logger.warning(
                    "invalid_json_item path=%s item_index=%s",
                    json_path,
                    index,
                )
                continue

            translated = item.get("translated")

            if translated not in (None, ""):
                continue

            original = item.get("original", "")

            if not isinstance(original, str):
                logger.warning(
                    "invalid_original_text path=%s chapter_id=%s item_index=%s",
                    json_path,
                    chapter_id,
                    index,
                )
                continue

            if not original.strip():
                continue

            tasks.append(
                TranslationParagraph(
                    original_text=original,
                    item_dict=item,
                    item_index=index,
                )
            )

        return tasks, items


# ============================================================================
# Result processor
# ============================================================================


class ResultProcessor:
    """Apply translation results to JSON data and persist them atomically."""

    @staticmethod
    def apply_translation_to_json_item(
        para: TranslationParagraph,
        translation_result: str,
    ) -> None:
        """
        Apply a translation exactly once.

        If another execution already populated the field, the existing
        translation wins.
        """

        existing = para.item_dict.get("translated")

        if existing not in (None, ""):
            return

        if isinstance(translation_result, bytes):
            translation_result = translation_result.decode(
                "utf-8",
                errors="replace",
            )

        value = str(translation_result).strip()

        if not value:
            raise ValueError(f"Empty translation for paragraph {para.item_index}")

        para.item_dict["translated"] = value
        para.translated_text = value

    @staticmethod
    def save_json_file_atomically(
        json_path: str,
        items: list[dict[str, Any]],
    ) -> None:
        """
        Atomically replace the chapter JSON.

        The write sequence is:

            temp file
                |
                v
            flush + fsync
                |
                v
            os.replace()

        Therefore readers never observe a partially written JSON document.
        """

        target = Path(json_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        fd: int | None = None
        temp_path: str | None = None

        try:
            fd, temp_path = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )

            with os.fdopen(
                fd,
                "w",
                encoding="utf-8",
            ) as file:
                fd = None

                json.dump(
                    items,
                    file,
                    ensure_ascii=False,
                    indent=2,
                )

                file.flush()
                os.fsync(file.fileno())

            os.replace(
                temp_path,
                target,
            )

            temp_path = None

        except Exception as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

            if temp_path is not None:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

            raise RuntimeError(f"Failed to atomically save JSON: {json_path}") from exc


# ============================================================================
# Chapter executor
# ============================================================================


class JSONFileTaskExecutor:
    """
    Execute exactly one ChapterTask attempt.

    This class intentionally does NOT:
    - create Task objects;
    - enqueue tasks;
    - retry;
    - modify Parent Task state;
    - own WorkerPool;
    - own API key selection;
    - own rate limiting.

    The execution chain is:

        WorkerPool
            |
            | ChapterTask
            v
        create_chapter_handler()
            |
            v
        execute_chapter()
            |
            v
        TranslationGateway
            |
            v
        chapter JSON output

    WorkerPool decides whether a failed execution should be retried.
    """

    def __init__(
        self,
        json_path: str,
        translator: Any | None,
        language: str,
        task_id: str,
        chapter_id: str | None = None,
        chapter_index: int = 0,
        *,
        translation_gateway: TranslationGateway | None = None,
    ) -> None:
        self.json_path = str(json_path)
        self.translator = translator
        self.language = language

        self.task_id = task_id
        self.chapter_id = chapter_id or Path(json_path).stem
        self.chapter_index = chapter_index

        self.translation_gateway = translation_gateway

        self.items: list[dict[str, Any]] = []
        self.tasks: list[TranslationParagraph] = []
        self.task_by_id: dict[int, TranslationParagraph] = {}

        # One executor instance represents one chapter.
        #
        # This lock prevents two threads sharing this executor instance
        # from loading/modifying/persisting the same in-memory JSON state
        # simultaneously.
        self._execution_lock = threading.Lock()

        self._loaded = False

    # ------------------------------------------------------------------
    # Gateway
    # ------------------------------------------------------------------

    def _get_gateway(self) -> TranslationGateway:
        """
        Return the configured translation gateway.

        The gateway is now the sole translation boundary.

        A legacy translator may still be supplied temporarily for callers
        that have not yet migrated, but this executor itself does not
        implement translator compatibility logic.
        """

        if self.translation_gateway is None:
            raise RuntimeError("JSONFileTaskExecutor requires a TranslationGateway")

        return self.translation_gateway

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Load
    # ------------------------------------------------------------------

    def load_tasks(self) -> int:
        """
        Load untranslated paragraphs from the chapter JSON.

        This method does not create or persist ChapterTask state.
        """

        (
            self.tasks,
            self.items,
        ) = JSONTaskBuilder.build_translation_tasks_from_json(
            self.json_path,
            self.chapter_id,
        )

        self.task_by_id = {paragraph.item_index: paragraph for paragraph in self.tasks}

        self._loaded = True

        return len(self.tasks)

    # ------------------------------------------------------------------
    # WorkerPool handler
    # ------------------------------------------------------------------

    def create_chapter_handler(
        self,
    ) -> Callable[
        [ChapterTask, Any, str],
        TaskExecutionResult,
    ]:
        """
        Create the canonical WorkerPool handler.

        Contract:

            handler(
                chapter_task,
                worker_pool,
                worker_id,
            ) -> TaskExecutionResult

        No retry policy is implemented here.
        """

        def handler(
            chapter_task: ChapterTask,
            worker_pool: Any,
            worker_id: str,
        ) -> TaskExecutionResult:
            _ = worker_pool

            return self.execute_chapter(
                chapter_task=chapter_task,
                worker_id=worker_id,
            )

        return handler

    # ------------------------------------------------------------------
    # Chapter execution
    # ------------------------------------------------------------------

    def execute_chapter(
        self,
        chapter_task: ChapterTask,
        worker_id: str | None = None,
    ) -> TaskExecutionResult:
        """
        Execute one ChapterTask.

        One invocation represents one execution attempt.

        A runtime exception becomes a RETRY request.  WorkerPool
        applies the configured RetryPolicy budget and decides
        whether the chapter is re-executed or marked FAILED.
        """

        if chapter_task.task_id != self.task_id:
            return TaskExecutionResult.failure_result(
                "ChapterTask task_id does not match executor task_id"
            )

        if chapter_task.chapter_id != self.chapter_id:
            return TaskExecutionResult.failure_result(
                "ChapterTask chapter_id does not match executor chapter_id"
            )

        # Populate [task=][chapter=][worker=] fields for every log
        # record emitted by this attempt - executor, gateway and
        # translator alike - so request lines can be correlated to
        # chapters without parsing message bodies.
        with log_context(
            task_id=self.task_id,
            chapter_id=self.chapter_id,
            worker_id=worker_id,
        ):
            return self._execute_chapter_locked(chapter_task, worker_id)

    def _execute_chapter_locked(
        self,
        chapter_task: ChapterTask,
        worker_id: str | None = None,
    ) -> TaskExecutionResult:
        """Body of execute_chapter; runs inside the caller's log context."""

        with self._execution_lock:
            try:
                if not self._loaded:
                    self.load_tasks()

                # Nothing remains to translate.
                #
                # This is a valid idempotent success. It can happen after
                # recovery when the previous attempt already persisted the
                # complete chapter before the process crashed.
                if not self.tasks:
                    return self._complete_empty_or_finished_chapter()

                gateway = self._get_gateway()

                for para in self.tasks:
                    if self._paragraph_already_translated(para):
                        continue

                    result = translate_paragraph(
                        para.original_text,
                        gateway,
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
                        key_id=hash(result.key_id),
                    )

                self.persist_results()

                return TaskExecutionResult.success_result()

            except Exception as exc:
                error = (
                    f"chapter execution failed "
                    f"task_id={self.task_id} "
                    f"chapter_id={self.chapter_id}: "
                    f"{exc}"
                )

                logger.exception(
                    "chapter_execution_failed task_id=%s chapter_id=%s worker_id=%s",
                    self.task_id,
                    self.chapter_id,
                    worker_id,
                )

                # A runtime failure is a retry request, not a verdict.
                # WorkerPool applies the configured RetryPolicy budget
                # and either requeues this chapter or marks it FAILED.
                return TaskExecutionResult.retry_result(
                    error
                )

    def _complete_empty_or_finished_chapter(
        self,
    ) -> TaskExecutionResult:
        """
        Handle a chapter that contains no remaining translation work.

        The JSON file is intentionally not rewritten when no changes are
        necessary.
        """

        return TaskExecutionResult.success_result()

    # ------------------------------------------------------------------
    # Idempotency
    # ------------------------------------------------------------------

    @staticmethod
    def _paragraph_already_translated(
        para: TranslationParagraph,
    ) -> bool:
        """
        Check the actual JSON item rather than attributes on the wrapper.

        TranslationParagraph stores the source JSON object in item_dict.
        """

        value = para.item_dict.get("translated")

        if isinstance(value, str):
            return bool(value.strip())

        return value is not None

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def persist_results(self) -> None:
        """
        Persist the complete chapter JSON atomically.

        Task/ChapterTask state is NOT stored here.
        """

        ResultProcessor.save_json_file_atomically(
            self.json_path,
            self.items,
        )


__all__ = [
    "JSONFileTaskExecutor",
    "JSONTaskBuilder",
    "ParagraphTranslationResult",
    "ResultProcessor",
    "TranslationParagraph",
    "translate_paragraph",
]
