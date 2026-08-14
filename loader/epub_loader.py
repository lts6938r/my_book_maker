import json
import os
import pickle
import string
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import copy
from pathlib import Path
from threading import Event, Lock

from bs4 import BeautifulSoup as bs
from bs4 import Tag
from bs4.element import NavigableString
from ebooklib import ITEM_DOCUMENT, epub
from rich import print
from tqdm import tqdm

from .base_loader import BaseBookLoader
from .helper import EPUBBookLoaderHelper, is_text_link
from .utils import num_tokens_from_text, prompt_config_to_kwargs


class EPUBBookLoader(BaseBookLoader):
    def __init__(
        self,
        epub_name,
        model,
        key,
        resume,
        language,
        model_api_base=None,
        is_test=False,
        test_num=5,
        prompt_config=None,
        single_translate=False,
        context_flag=True,
        context_paragraph_limit=3,
        temperature=1.0,
        source_lang="auto",
    ):
        self.epub_name = epub_name
        self.new_epub = epub.EpubBook()

        if callable(model):
            self.translate_model = model(
                key,
                language,
                api_base=model_api_base,
                context_flag=context_flag,
                context_paragraph_limit=context_paragraph_limit,
                temperature=temperature,
                source_lang=source_lang,
                **prompt_config_to_kwargs(prompt_config),
            )
        else:
            self.translate_model = model

        self.is_test = is_test
        self.test_num = test_num

        self.translate_tags = "p"
        self.exclude_translate_tags = "sup"
        self.allow_navigable_strings = False

        self.accumulated_num = 1
        self.translation_style = ""

        self.context_flag = context_flag
        self.context_paragraph_limit = context_paragraph_limit

        self.single_translate = single_translate

        self.exclude_filelist = ""
        self.only_filelist = ""

        self._progress_lock = Lock()
        self._stop_event = Event()

        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
        )

        self.p_to_save = []
        self.resume = resume

        self.bin_path = (
            f"{Path(epub_name).parent}/.{Path(epub_name).stem}.temp.bin"
        )

        self._patch_ebooklib()

        try:
            self.origin_book = epub.read_epub(self.epub_name)
        except Exception as e:
            print(f"[Warn] epub.read_epub failed: {e}")
            traceback.print_exc()

            self._patch_epub_reader()

            self.origin_book = epub.read_epub(self.epub_name)

        if self.resume:
            self.load_state()

    # ------------------------------------------------------------------
    # ebooklib compatibility patches
    # ------------------------------------------------------------------

    @staticmethod
    def _patch_ebooklib():
        """
        Compatibility patches for ebooklib.

        These patches are kept here because they are required by some
        EPUB files / ebooklib versions used by the project.
        """

        def _write_items_patch(obj):
            for item in obj.book.get_items():
                if isinstance(item, epub.EpubNcx):
                    obj.out.writestr(
                        f"{obj.book.FOLDER_NAME}/{item.file_name}",
                        obj._get_ncx(),
                    )
                elif isinstance(item, epub.EpubNav):
                    obj.out.writestr(
                        f"{obj.book.FOLDER_NAME}/{item.file_name}",
                        obj._get_nav(item),
                    )
                elif item.manifest:
                    obj.out.writestr(
                        f"{obj.book.FOLDER_NAME}/{item.file_name}",
                        item.content,
                    )
                else:
                    obj.out.writestr(
                        item.file_name,
                        item.content,
                    )

        def _check_deprecated(obj):
            pass

        epub.EpubWriter._write_items = _write_items_patch
        epub.EpubReader._check_deprecated = _check_deprecated

    @staticmethod
    def _patch_epub_reader():
        """
        Fallback patch for malformed / unusual EPUB spine metadata.
        """

        def _load_spine(obj):
            spine = obj.container.find(
                "{{{}}}{}".format(
                    epub.NAMESPACES["OPF"],
                    "spine",
                )
            )

            obj.book.spine = [
                (
                    item.get("idref"),
                    item.get("linear", "yes"),
                )
                for item in spine
            ]

            obj.book.set_direction(
                spine.get("page-progression-direction", None)
            )

        epub.EpubReader._load_spine = _load_spine

    # ------------------------------------------------------------------
    # Text helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _is_special_text(text):
        return (
            text.isdigit()
            or text.isspace()
            or is_text_link(text)
            or all(char in string.punctuation for char in text)
        )

    def _extract_paragraph(self, paragraph):
        """
        Remove excluded child tags from a paragraph before translation.
        """

        if isinstance(paragraph, NavigableString):
            return paragraph

        for tag_name in self.exclude_translate_tags.split(","):
            for tag in paragraph.find_all(tag_name):
                tag.extract()

        return paragraph

    def has_nest_child(self, element, trans_taglist):
        """
        Check whether an element contains another translatable tag.

        This prevents nested <p> / configured translation tags from being
        translated twice.
        """

        if not isinstance(element, Tag):
            return False

        for child in element.children:
            if getattr(child, "name", None) in trans_taglist:
                return True

            if self.has_nest_child(child, trans_taglist):
                return True

        return False

    def filter_nest_list(self, p_list, trans_taglist):
        return [
            p
            for p in p_list
            if not self.has_nest_child(p, trans_taglist)
        ]

    def _get_translatable_paragraphs(self, soup):
        """
        Extract paragraphs/text nodes that should be translated.
        """

        trans_taglist = self.translate_tags.split(",")

        p_list = soup.find_all(trans_taglist)
        p_list = self.filter_nest_list(
            p_list,
            trans_taglist,
        )

        if self.allow_navigable_strings:
            p_list.extend(soup.find_all(string=True))

        return p_list

    def _is_translatable(self, paragraph):
        text = (
            str(paragraph)
            if isinstance(paragraph, NavigableString)
            else paragraph.get_text()
        )

        text = text.strip()

        return bool(text) and not self._is_special_text(text)

    # ------------------------------------------------------------------
    # EPUB metadata / TOC
    # ------------------------------------------------------------------

    def _make_new_book(self, book):
        """
        Create a clean EPUB book while preserving metadata, spine and TOC.
        """

        new_book = epub.EpubBook()

        allowed_ns = (
            set(epub.NAMESPACES.keys())
            | set(epub.NAMESPACES.values())
        )

        for namespace, metas in book.metadata.items():
            if namespace not in allowed_ns:
                continue

            if isinstance(metas, dict):
                entries = []

                for name, values in metas.items():
                    for value in values:
                        if isinstance(value, tuple):
                            entries.append((name, *value))
                        else:
                            entries.append((name, value, None))
            else:
                entries = metas

            for entry in entries:
                if not isinstance(entry, tuple):
                    continue

                if len(entry) == 3:
                    name, value, others = entry
                elif len(entry) == 2:
                    name, value = entry
                    others = None
                else:
                    continue

                if others:
                    new_book.add_metadata(
                        namespace,
                        name,
                        value,
                        others,
                    )
                else:
                    new_book.add_metadata(
                        namespace,
                        name,
                        value,
                    )

        new_book.spine = book.spine
        new_book.toc = self._fix_toc_uids(book.toc)

        return new_book

    def _fix_toc_uids(self, toc, counter=None):
        """
        ebooklib may fail when TOC entries have uid=None.
        Give those entries deterministic UIDs.
        """

        if counter is None:
            counter = [0]

        fixed_toc = []

        for item in toc:
            if isinstance(item, tuple):
                section, sub_items = item

                if hasattr(section, "uid") and section.uid is None:
                    section.uid = f"navpoint-{counter[0]}"
                    counter[0] += 1

                fixed_toc.append(
                    (
                        section,
                        self._fix_toc_uids(
                            sub_items,
                            counter,
                        ),
                    )
                )

            elif hasattr(item, "uid"):
                if item.uid is None:
                    item.uid = f"navpoint-{counter[0]}"
                    counter[0] += 1

                fixed_toc.append(item)

            else:
                fixed_toc.append(item)

        return fixed_toc

    # ------------------------------------------------------------------
    # Normal EPUB translation
    # ------------------------------------------------------------------

    def process_item(
        self,
        item,
        index,
        p_to_save_len,
        pbar,
        new_book,
        trans_taglist,
    ):
        """
        Translate one EPUB document.
        """

        if (
            self.only_filelist
            and item.file_name not in self.only_filelist.split(",")
        ):
            return index

        if (
            not self.only_filelist
            and item.file_name in self.exclude_filelist.split(",")
        ):
            new_book.add_item(item)
            return index

        soup = bs(item.content, "html.parser")

        p_list = soup.find_all(trans_taglist)
        p_list = self.filter_nest_list(
            p_list,
            trans_taglist,
        )

        if self.allow_navigable_strings:
            p_list.extend(soup.find_all(string=True))

        valid_ps = []
        valid_new_ps = []

        for p in p_list:
            if not self._is_translatable(p):
                continue

            # Restore translated content when resuming.
            if self.resume and index < p_to_save_len:
                saved_text = self.p_to_save[index]

                if isinstance(p, NavigableString):
                    p.replace_with(saved_text)
                else:
                    p.string = saved_text

                index += 1
                pbar.update(1)

                if self.is_test and index >= self.test_num:
                    break

                continue

            new_p = self._extract_paragraph(copy(p))

            valid_ps.append(p)
            valid_new_ps.append(new_p)

            if (
                self.is_test
                and index + len(valid_ps) >= self.test_num
            ):
                break

        if valid_ps:
            translations = self._translate_paragraphs(
                valid_new_ps
            )

            for p, new_p, translated_text in zip(
                valid_ps,
                valid_new_ps,
                translations,
            ):
                translated_text = str(translated_text or "")

                if isinstance(p, NavigableString):
                    p.replace_with(translated_text)
                    saved_text = translated_text
                else:
                    new_p.string = translated_text
                    saved_text = new_p.text

                self.p_to_save.append(saved_text)

                self.helper.insert_trans(
                    p,
                    saved_text,
                    self.translation_style,
                    self.single_translate,
                )

                index += 1
                pbar.update(1)

                if index % 20 == 0:
                    self._save_progress()

        item.content = soup.encode()
        new_book.add_item(item)

        return index

    def _translate_paragraphs(self, paragraphs):
        """
        Translate a list of BeautifulSoup paragraph objects.

        Prefer model.translate_list() when available.
        """

        try:
            if hasattr(self.translate_model, "translate_list"):
                return self.translate_model.translate_list(paragraphs)

            return [
                self.translate_model.translate(
                    paragraph.get_text()
                )
                for paragraph in paragraphs
            ]

        except Exception as e:
            print(
                f"[Error] Batch translation failed: {e}. "
                "Falling back to sequential translation."
            )
            traceback.print_exc()

            translations = []

            for paragraph in paragraphs:
                try:
                    translations.append(
                        self.translate_model.translate(
                            paragraph.get_text()
                        )
                    )
                except Exception as error:
                    print(
                        f"[Error] Translation failed: {error}"
                    )
                    translations.append("")

            return translations

    def make_bilingual_book(self):
        """
        Translate the EPUB directly and generate a bilingual EPUB.
        """

        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
        )

        new_book = self._make_new_book(
            self.origin_book
        )

        all_items = list(
            self.origin_book.get_items()
        )

        trans_taglist = self.translate_tags.split(",")

        all_p_length = 0

        for item in all_items:
            if item.get_type() != ITEM_DOCUMENT:
                continue

            if (
                item.file_name
                in self.exclude_filelist.split(",")
            ):
                continue

            if (
                self.only_filelist
                and item.file_name
                not in self.only_filelist.split(",")
            ):
                continue

            soup = bs(
                item.content,
                "html.parser",
            )

            p_list = soup.find_all(trans_taglist)
            p_list = self.filter_nest_list(
                p_list,
                trans_taglist,
            )

            if self.allow_navigable_strings:
                p_list.extend(
                    soup.find_all(string=True)
                )

            all_p_length += sum(
                1
                for p in p_list
                if self._is_translatable(p)
            )

        total = (
            self.test_num
            if self.is_test
            else all_p_length
        )

        pbar = tqdm(total=total)

        index = 0
        p_to_save_len = len(self.p_to_save)

        try:
            # Non-document resources.
            for item in self.origin_book.get_items():
                if item.get_type() != ITEM_DOCUMENT:
                    new_book.add_item(item)

            # HTML/XHTML documents.
            for item in self.origin_book.get_items_of_type(
                ITEM_DOCUMENT
            ):
                index = self.process_item(
                    item,
                    index,
                    p_to_save_len,
                    pbar,
                    new_book,
                    trans_taglist,
                )

                if (
                    self.is_test
                    and index >= self.test_num
                ):
                    break

            name, _ = os.path.splitext(
                self.epub_name
            )

            output_path = (
                f"{name}_bilingual.epub"
            )

            epub.write_epub(
                output_path,
                new_book,
                {},
            )

            print(
                f"Saved bilingual EPUB: {output_path}"
            )

        except KeyboardInterrupt:
            print(
                "\n[Info] Translation interrupted. "
                "Progress has been saved."
            )

            self._save_progress()

            sys.exit(0)

        except Exception:
            traceback.print_exc()
            sys.exit(1)

        finally:
            pbar.close()

    # ------------------------------------------------------------------
    # Resume
    # ------------------------------------------------------------------

    def load_state(self):
        try:
            with open(
                self.bin_path,
                "rb",
            ) as f:
                self.p_to_save = pickle.load(f)
        except Exception as e:
            raise Exception(
                f"Cannot load resume file: {e}"
            )

    def _save_progress(self):
        try:
            with open(
                self.bin_path,
                "wb",
            ) as f:
                pickle.dump(
                    self.p_to_save,
                    f,
                )
        except Exception as e:
            raise Exception(
                f"Cannot save progress: {e}"
            )

    # ------------------------------------------------------------------
    # JSON export
    # ------------------------------------------------------------------

    def export_to_json_dir(self, output_dir):
        """
        Export each EPUB document to an independent JSON file.

        Structure:

            output_dir/
                chapter1.xhtml.json
                chapter2.xhtml.json
                ...

        Each entry contains:

            id
            order
            original
            translated
            navigable
            meta
        """

        os.makedirs(
            output_dir,
            exist_ok=True,
        )

        for item in self.origin_book.get_items_of_type(
            ITEM_DOCUMENT
        ):
            if (
                self.only_filelist
                and item.file_name
                not in self.only_filelist.split(",")
            ):
                continue

            if (
                item.file_name
                in self.exclude_filelist.split(",")
            ):
                continue

            soup = bs(
                item.content,
                "html.parser",
            )

            p_list = self._get_translatable_paragraphs(
                soup
            )

            items = []

            for idx, paragraph in enumerate(
                p_list
            ):
                if not self._is_translatable(
                    paragraph
                ):
                    continue

                if isinstance(
                    paragraph,
                    NavigableString,
                ):
                    text = str(paragraph).strip()
                    navigable = True
                else:
                    text = paragraph.get_text().strip()
                    navigable = False

                items.append(
                    {
                        "id": f"{item.file_name}#{idx}",
                        "order": idx,
                        "original": text,
                        "translated": None,
                        "navigable": navigable,
                        "meta": {
                            "tokens": num_tokens_from_text(
                                text
                            )
                        },
                    }
                )

            if not items:
                continue

            json_file = os.path.join(
                output_dir,
                f"{item.file_name}.json",
            )

            parent = os.path.dirname(
                json_file
            )

            if parent:
                os.makedirs(
                    parent,
                    exist_ok=True,
                )

            with open(
                json_file,
                "w",
                encoding="utf-8",
            ) as f:
                json.dump(
                    items,
                    f,
                    ensure_ascii=False,
                    indent=2,
                )

            print(
                f"Exported {len(items)} items "
                f"to {json_file}"
            )

        return output_dir

    # ------------------------------------------------------------------
    # JSON translation
    # ------------------------------------------------------------------

    def translate_json_dir(self, json_dir):
        """
        Translate all JSON files in parallel.

        Each JSON file gets its own translator context.
        """

        json_files = []

        for root, _, files in os.walk(
            json_dir
        ):
            for filename in files:
                if filename.endswith(".json"):
                    json_files.append(
                        os.path.join(
                            root,
                            filename,
                        )
                    )

        if not json_files:
            print(
                f"No JSON files found in {json_dir}"
            )
            return

        json_files.sort()

        print(
            f"Found {len(json_files)} JSON files."
        )

        stop_event = self._stop_event
        stop_event.clear()

        def translate_one_json(json_path):
            if stop_event.is_set():
                return

            translator = copy(
                self.translate_model
            )

            # Independent context for this chapter.
            translator.context_list = []
            translator.context_translated_list = []

            translator.context_flag = (
                self.context_flag
            )

            translator.context_paragraph_limit = (
                self.context_paragraph_limit
            )

            translator._api_lock = Lock()

            # Keep one client for the entire chapter.
            try:
                translator._single_client = (
                    self.translate_model.client_pool.get_client()
                )
            except Exception:
                translator._single_client = None

            with open(
                json_path,
                encoding="utf-8",
            ) as f:
                items = json.load(f)

            if not isinstance(items, list):
                print(
                    f"[Warn] Invalid JSON root: "
                    f"{json_path}"
                )
                return

            items = [
                item
                for item in items
                if isinstance(item, dict)
            ]

            untranslated = [
                item
                for item in items
                if item.get("translated")
                in (None, "")
            ]

            if not untranslated:
                print(
                    f"[Skip] "
                    f"{os.path.basename(json_path)} "
                    "already translated."
                )
                return

            pbar = tqdm(
                total=len(untranslated),
                desc=os.path.basename(json_path),
                unit="para",
            )

            save_batch = 10

            try:
                for count, item in enumerate(
                    untranslated,
                    start=1,
                ):
                    if stop_event.is_set():
                        break

                    try:
                        translated = (
                            translator.translate(
                                item["original"],
                                False,
                            )
                        )

                        if translated is None:
                            item["translated"] = None
                        else:
                            item["translated"] = str(
                                translated
                            )

                    except Exception as e:
                        print(
                            f"[Error] Translation failed: "
                            f"{e}"
                        )
                        item["translated"] = None

                    pbar.update(1)

                    if count % save_batch == 0:
                        self._save_json(
                            json_path,
                            items,
                        )

            finally:
                self._save_json(
                    json_path,
                    items,
                )

                pbar.close()

        max_workers = min(
            len(json_files),
            len(
                getattr(
                    getattr(
                        self.translate_model,
                        "client_pool",
                        None,
                    ),
                    "clients",
                    [],
                )
            )
            or 1,
        )

        pbar = tqdm(
            total=len(json_files),
            desc="Translating JSON files",
            unit="file",
        )

        try:
            with ThreadPoolExecutor(
                max_workers=max_workers
            ) as executor:
                futures = {
                    executor.submit(
                        translate_one_json,
                        json_file,
                    ): json_file
                    for json_file in json_files
                }

                for future in as_completed(
                    futures
                ):
                    json_file = futures[future]

                    try:
                        future.result()
                    except Exception as e:
                        if not stop_event.is_set():
                            print(
                                f"[Error] Worker failed "
                                f"for {json_file}: {e}"
                            )
                            traceback.print_exc()

                    pbar.update(1)

        except KeyboardInterrupt:
            print(
                "\n[Info] KeyboardInterrupt received."
            )

            stop_event.set()

            for future in futures:
                future.cancel()

        finally:
            pbar.close()

        print(
            f"All JSON files translated in {json_dir}"
        )

    @staticmethod
    def _save_json(json_path, items):
        tmp_path = f"{json_path}.tmp"

        try:
            with open(
                tmp_path,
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
                tmp_path,
                json_path,
            )

        except Exception as e:
            print(
                f"[Warn] Failed to save "
                f"{json_path}: {e}"
            )

    # ------------------------------------------------------------------
    # Rebuild EPUB from JSON
    # ------------------------------------------------------------------

    def rebuild_from_json_dir(
        self,
        json_dir,
        out_epub_path=None,
    ):
        """
        Rebuild EPUB using translations stored in JSON files.
        """

        new_book = self._make_new_book(
            self.origin_book
        )

        for item in self.origin_book.get_items():
            if item.get_type() != ITEM_DOCUMENT:
                new_book.add_item(item)
                continue

            json_path = os.path.join(
                json_dir,
                f"{item.file_name}.json",
            )

            if not os.path.exists(
                json_path
            ):
                new_book.add_item(item)
                continue

            try:
                with open(
                    json_path,
                    encoding="utf-8",
                ) as f:
                    translations = json.load(f)

            except Exception as e:
                print(
                    f"[Warn] Failed to read "
                    f"{json_path}: {e}"
                )
                new_book.add_item(item)
                continue

            if not isinstance(
                translations,
                list,
            ):
                print(
                    f"[Warn] Invalid JSON root: "
                    f"{json_path}"
                )
                new_book.add_item(item)
                continue

            translations = [
                entry
                for entry in translations
                if isinstance(entry, dict)
            ]

            soup = bs(
                item.content,
                "html.parser",
            )

            p_list = self._get_translatable_paragraphs(
                soup
            )

            translation_index = 0

            for paragraph in p_list:
                if not self._is_translatable(
                    paragraph
                ):
                    continue

                if (
                    translation_index
                    >= len(translations)
                ):
                    break

                entry = translations[
                    translation_index
                ]

                translated = entry.get(
                    "translated"
                )

                if translated:
                    translated = (
                        self._normalize_translation(
                            translated
                        )
                    )

                    try:
                        self.helper.insert_trans(
                            paragraph,
                            translated,
                            self.translation_style,
                            self.single_translate,
                        )
                    except Exception as e:
                        print(
                            f"[Error] Failed to apply "
                            f"translation for "
                            f"{item.file_name}: {e}"
                        )

                translation_index += 1

            item.content = soup.encode()

            new_book.add_item(item)

        if out_epub_path is None:
            name, _ = os.path.splitext(
                self.epub_name
            )

            out_epub_path = (
                f"{name}_bilingual.epub"
            )

        epub.write_epub(
            out_epub_path,
            new_book,
            {},
        )

        print(
            f"Rebuilt EPUB: {out_epub_path}"
        )

        return out_epub_path

    @staticmethod
    def _normalize_translation(text):
        """
        Normalize escaped newlines from JSON/API output
        into HTML line breaks.
        """

        if not isinstance(text, str):
            return str(text)

        text = (
            text
            .replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace("\\r", "\n")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )

        text = (
            text
            .replace(
                "\n\n",
                "<br/><br/>",
            )
            .replace(
                "\n",
                "<br/>",
            )
        )

        return text