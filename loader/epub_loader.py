import os
import pickle
import string
import sys
from copy import copy
from pathlib import Path
import traceback
from threading import Lock, Event
from concurrent.futures import ThreadPoolExecutor, as_completed

from bs4 import BeautifulSoup as bs
from bs4 import Tag
from bs4.element import NavigableString
from ebooklib import ITEM_DOCUMENT, epub
from rich import print
from tqdm import tqdm

from .utils import num_tokens_from_text, prompt_config_to_kwargs

from .base_loader import BaseBookLoader
from .helper import EPUBBookLoaderHelper, is_text_link
import json

# Fallback text when a paragraph cannot be translated due to content inspection
TRANSLATION_FAILED_TEXT = "当前段落内容翻译失败"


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
        # `model` may be either a callable (factory/class) or an already
        # constructed translator instance. Accept both forms for
        # backward/forward compatibility with how callers construct models.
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
            # Already an instance: use directly.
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
        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
        )
        self.exclude_filelist = ""
        self.only_filelist = ""
        self.single_translate = single_translate
        self._progress_lock = Lock()
        # Event to signal termination (e.g., Ctrl+C)
        self._stop_event = Event()
        # monkey patch for # 173
        def _write_items_patch(obj):
            for item in obj.book.get_items():
                if isinstance(item, epub.EpubNcx):
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name), obj._get_ncx()
                    )
                elif isinstance(item, epub.EpubNav):
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name),
                        obj._get_nav(item),
                    )
                elif item.manifest:
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name), item.content
                    )
                else:
                    obj.out.writestr("%s" % item.file_name, item.content)

        def _check_deprecated(obj):
            pass

        epub.EpubWriter._write_items = _write_items_patch
        epub.EpubReader._check_deprecated = _check_deprecated

        try:
            self.origin_book = epub.read_epub(self.epub_name)
        except Exception as e:
            # tricky monkey patch for #71 if you don't know why please check the issue and ignore this
            # when upstream change will TODO fix this
            print(f"[Warn] epub.read_epub failed: {e}")
            traceback.print_exc()
            def _load_spine(obj):
                spine = obj.container.find("{%s}%s" % (epub.NAMESPACES["OPF"], "spine"))

                obj.book.spine = [
                    (t.get("idref"), t.get("linear", "yes")) for t in spine
                ]
                obj.book.set_direction(spine.get("page-progression-direction", None))

            epub.EpubReader._load_spine = _load_spine
            self.origin_book = epub.read_epub(self.epub_name)

        self.p_to_save = []
        self.resume = resume
        self.bin_path = f"{Path(epub_name).parent}/.{Path(epub_name).stem}.temp.bin"
        if self.resume:
            self.load_state()

    @staticmethod
    def _is_special_text(text):
        return (
            text.isdigit()
            or text.isspace()
            or is_text_link(text)
            or all(char in string.punctuation for char in text)
        )

    def group_paragraphs_by_tokens(self, p_list, max_tokens):
        """
        Group paragraphs into batches based on token limits.
        """
        batches = []
        current_batch = []
        current_tokens = 0

        for p in p_list:
            text = p.get_text().strip()
            token_count = num_tokens_from_text(text)

            # If adding this paragraph exceeds the token limit, finalize the current batch
            if current_tokens + token_count > max_tokens and current_batch:
                batches.append(current_batch)
                current_batch = []
                current_tokens = 0

            current_batch.append(p)
            current_tokens += token_count

        # Add the last batch
        if current_batch:
            batches.append(current_batch)

        return batches
    def _make_new_book(self, book):
        new_book = epub.EpubBook()
        allowed_ns = set(epub.NAMESPACES.keys()) | set(epub.NAMESPACES.values())

        for namespace, metas in book.metadata.items():
            # Only keep namespaces recognized by ebooklib
            if namespace not in allowed_ns:
                continue

            if isinstance(metas, dict):
                entries = (
                    (name, value, others)
                    for name, values in metas.items()
                    for value, others in (
                        (item if isinstance(item, tuple) else (item, None))
                        for item in values
                    )
                )
            else:
                entries = metas

            for entry in entries:
                if not entry:
                    continue

                if isinstance(entry, tuple):
                    if len(entry) == 3:
                        name, value, others = entry
                    elif len(entry) == 2:
                        name, value = entry
                        others = None
                    else:
                        continue
                else:
                    # Unexpected metadata format; skip gracefully
                    continue

                # `others` can be {} or None
                if others:
                    new_book.add_metadata(namespace, name, value, others)
                else:
                    new_book.add_metadata(namespace, name, value)

        new_book.spine = book.spine
        new_book.toc = self._fix_toc_uids(book.toc)
        return new_book

    def _fix_toc_uids(self, toc, counter=None):
        """Fix TOC items that have uid=None to prevent TypeError when writing NCX."""
        if counter is None:
            counter = [0]  # Use list to allow mutation in nested calls

        fixed_toc = []
        for item in toc:
            if isinstance(item, tuple):
                # Section with sub-items: (Section, [sub-items])
                section, sub_items = item
                if hasattr(section, "uid") and section.uid is None:
                    section.uid = f"navpoint-{counter[0]}"
                    counter[0] += 1
                fixed_sub_items = self._fix_toc_uids(sub_items, counter)
                fixed_toc.append((section, fixed_sub_items))
            elif hasattr(item, "uid"):
                # Link or EpubHtml item
                if item.uid is None:
                    item.uid = f"navpoint-{counter[0]}"
                    counter[0] += 1
                fixed_toc.append(item)
            else:
                fixed_toc.append(item)

        return fixed_toc

    def _extract_paragraph(self, p):
        for p_exclude in self.exclude_translate_tags.split(","):
            # for issue #280
            if type(p) is NavigableString:
                continue
            for pt in p.find_all(p_exclude):
                pt.extract()
        return p

    def _process_paragraph(self, p, new_p, index, p_to_save_len, thread_safe=False):
        """
        Process a single paragraph for translation.
        """
        if self.resume and index < p_to_save_len:
            p.string = self.p_to_save[index]
        else:
            t_text = self.translate_model.translate(new_p.text)

        if type(p) is NavigableString:
            new_p = t_text
            self.p_to_save.append(new_p)
        else:
            new_p.string = t_text
            self.p_to_save.append(new_p.text)

        self.helper.insert_trans(
            p, new_p.string, self.translation_style, self.single_translate
        )
        index += 1

        if thread_safe:
            with self._progress_lock:
                if index % 20 == 0:
                    self._save_progress()
        else:
            if index % 20 == 0:
                self._save_progress()
        return index

    def _process_combined_paragraph(
        self, p_block, index, p_to_save_len, thread_safe=False
    ):
        text = []

        for p in p_block:
            if self.resume and index < p_to_save_len:
                p.string = self.p_to_save[index]
            else:
                p_text = p.text.rstrip()
                text.append(p_text)

            if self.is_test and index >= self.test_num:
                break

            index += 1

        if len(text) > 0:
            translated_text = self.translate_model.translate("\n".join(text))
            translated_text = translated_text.split("\n")
            text_len = len(translated_text)

            for i in range(text_len):
                t = translated_text[i]

                if i >= len(p_block):
                    p = p_block[-1]
                else:
                    p = p_block[i]

                if type(p) is NavigableString:
                    p = t
                else:
                    p.string = t

                self.helper.insert_trans(
                    p, p.string, self.translation_style, self.single_translate
                )

        if thread_safe:
            with self._progress_lock:
                self._save_progress()
        else:
            self._save_progress()
        return index



    def translate_paragraphs_batch_smart(self, p_list, index, p_to_save_len, pbar=None):
        pass  # Remove this method

    def translate_paragraphs_acc(self, p_list, send_num):
        pass  # Remove this method

    def get_item(self, book, name):
        for item in book.get_items():
            if item.file_name == name:
                return item

    def find_items_containing_string(self, book, search_string):
        matching_items = []

        for item in book.get_items_of_type(ITEM_DOCUMENT):
            content = item.get_content()
            soup = bs(content, "html.parser")
            if search_string in soup.get_text():
                matching_items.append(item)

        return matching_items

    def has_nest_child(self, element, trans_taglist):
        if isinstance(element, Tag):
            for child in element.children:
                if child.name in trans_taglist:
                    return True
                if self.has_nest_child(child, trans_taglist):
                    return True
        return False

    def filter_nest_list(self, p_list, trans_taglist):
        filtered_list = [p for p in p_list if not self.has_nest_child(p, trans_taglist)]
        return filtered_list

    def process_item(
        self,
        item,
        index,
        p_to_save_len,
        pbar,
        new_book,
        trans_taglist,
    ):
        if self.only_filelist != "" and item.file_name not in self.only_filelist.split(","):
            return index
        elif self.only_filelist == "" and item.file_name in self.exclude_filelist.split(","):
            new_book.add_item(item)
            return index

        if not os.path.exists("log"):
            os.makedirs("log")

        content = item.content
        soup = bs(content, "html.parser")
        p_list = soup.findAll(trans_taglist)
        p_list = self.filter_nest_list(p_list, trans_taglist)

        if self.allow_navigable_strings:
            p_list.extend(soup.findAll(text=True))

        # Batch / concurrent translation logic
        valid_ps = []
        valid_new_ps = []
        # Build list of paragraphs that need translation (respect resume/test)
        for p in p_list:
            if not p.text or self._is_special_text(p.text):
                pbar.update(1)
                continue

            # If resuming and this paragraph already translated, restore and skip
            if self.resume and index < p_to_save_len:
                try:
                    if type(p) is NavigableString:
                        p.replace_with(self.p_to_save[index])
                    else:
                        p.string = self.p_to_save[index]
                except Exception as e:
                    print(f"[Warn] failed to restore saved paragraph at index {index}: {e}")
                    traceback.print_exc()
                index += 1
                pbar.update(1)
                if self.is_test and index >= self.test_num:
                    break
                continue

            new_p = self._extract_paragraph(copy(p))
            valid_ps.append(p)
            valid_new_ps.append(new_p)

            if self.is_test and index + len(valid_ps) >= self.test_num:
                break

        # If there are paragraphs to translate, try batch translate using model's translate_list
        if valid_ps:
            translations = None
            try:
                if hasattr(self.translate_model, "translate_list"):
                    translations = self.translate_model.translate_list(valid_new_ps)
                else:
                    # Fallback to sequential translation
                    translations = [self.translate_model.translate(n.get_text()) for n in valid_new_ps]
            except Exception as e:
                print(f"[Error] Batch translation failed: {e}. Falling back to sequential.")
                traceback.print_exc()
                translations = []
                for n in valid_new_ps:
                    try:
                        translations.append(self.translate_model.translate(n.get_text()))
                    except Exception as se:
                        msg = str(se)
                        print(f"[Error] translate failed: {msg}")
                        traceback.print_exc()
                        # preserve None for failed translations instead of placeholder string
                        translations.append(None)
                        

            # Apply translations back to original paragraphs
            for i, t_text in enumerate(translations):
                p = valid_ps[i]
                new_p = valid_new_ps[i]

                try:
                    # Sanitize translation result
                    if t_text is None:
                        t_text = ""
                    if isinstance(t_text, bytes):
                        try:
                            t_text = t_text.decode("utf-8")
                        except Exception:
                            t_text = t_text.decode("utf-8", errors="replace")

                    # Ensure string type for BeautifulSoup insertion
                    t_text = str(t_text)

                    if type(p) is NavigableString:
                        # NavigableString replacement
                        p.replace_with(t_text)
                        self.p_to_save.append(t_text)
                        saved_text = t_text
                    else:
                        new_p.string = t_text
                        self.p_to_save.append(new_p.text)
                        saved_text = str(new_p.string)

                    self.helper.insert_trans(p, saved_text, self.translation_style, self.single_translate)
                except Exception as e:
                    print(f"[Error] Failed to insert translation for paragraph. Error: {e}")
                    traceback.print_exc()

                index += 1
                pbar.update(1)

                if index % 20 == 0:
                    self._save_progress()

        new_book.add_item(item)

        return index

    def make_bilingual_book(self):
        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
        )
        new_book = self._make_new_book(self.origin_book)
        all_items = list(self.origin_book.get_items())
        trans_taglist = self.translate_tags.split(",")
        all_p_length = sum(
            (
                0
                if (
                    (i.get_type() != ITEM_DOCUMENT)
                    or (i.file_name in self.exclude_filelist.split(","))
                    or (
                        self.only_filelist
                        and i.file_name not in self.only_filelist.split(",")
                    )
                )
                else len(bs(i.content, "html.parser").findAll(trans_taglist))
            )
            for i in all_items
        )
        if self.allow_navigable_strings:
            all_p_length += sum(
                (
                    0
                    if (
                        (i.get_type() != ITEM_DOCUMENT)
                        or (i.file_name in self.exclude_filelist.split(","))
                        or (
                            self.only_filelist
                            and i.file_name not in self.only_filelist.split(",")
                        )
                    )
                    else len(bs(i.content, "html.parser").findAll(text=True))
                )
                for i in all_items
            )
        pbar = tqdm(total=self.test_num) if self.is_test else tqdm(total=all_p_length)
        print()
        index = 0
        p_to_save_len = len(self.p_to_save)
        try:
            for item in self.origin_book.get_items():
                if item.get_type() != ITEM_DOCUMENT:
                    new_book.add_item(item)

            document_items = list(self.origin_book.get_items_of_type(ITEM_DOCUMENT))

            for item in document_items:
                index = self.process_item(
                    item, index, p_to_save_len, pbar, new_book, trans_taglist
                )

            name, _ = os.path.splitext(self.epub_name)
            epub.write_epub(f"{name}_bilingual.epub", new_book, {})
            if self.accumulated_num == 1:
                pbar.close()
        except KeyboardInterrupt as e:
            print(e)
            if self.accumulated_num == 1:
                print("You can resume it next time.")
                self._save_progress()
                self._save_temp_book()
            sys.exit(0)
        except Exception:
            traceback.print_exc()
            sys.exit(0)

    def load_state(self):
        try:
            with open(self.bin_path, "rb") as f:
                self.p_to_save = pickle.load(f)
        except Exception:
            raise Exception("can not load resume file")

    def _save_temp_book(self):
        # TODO refactor this logic
        origin_book_temp = epub.read_epub(self.epub_name)
        new_temp_book = self._make_new_book(origin_book_temp)
        p_to_save_len = len(self.p_to_save)
        trans_taglist = self.translate_tags.split(",")
        index = 0
        try:
            for item in origin_book_temp.get_items():
                if item.get_type() == ITEM_DOCUMENT:
                    content = item.content
                    soup = bs(content, "html.parser")
                    p_list = soup.findAll(trans_taglist)
                    if self.allow_navigable_strings:
                        p_list.extend(soup.findAll(text=True))
                    for p in p_list:
                        if not p.text or self._is_special_text(p.text):
                            continue
                        # TODO banch of p to translate then combine
                        # PR welcome here
                        if index < p_to_save_len:
                            new_p = copy(p)
                            if type(p) is NavigableString:
                                new_p = self.p_to_save[index]
                            else:
                                new_p.string = self.p_to_save[index]
                            self.helper.insert_trans(
                                p,
                                new_p.string,
                                self.translation_style,
                                self.single_translate,
                            )
                            index += 1
                        else:
                            break
                    # for save temp book
                    if soup:
                        item.content = soup.encode()
                new_temp_book.add_item(item)
            name, _ = os.path.splitext(self.epub_name)
            epub.write_epub(f"{name}_bilingual_temp.epub", new_temp_book, {})
        except Exception as e:
            # TODO handle it
            print(f"[Error] _save_temp_book failed: {e}")
            traceback.print_exc()

    def _save_progress(self):
        try:
            with open(self.bin_path, "wb") as f:
                pickle.dump(self.p_to_save, f)
        except Exception:
            raise Exception("can not save resume file")

    def export_to_json_dir(self, output_dir):
        """Export each HTML document to a separate JSON file in output_dir.
        Each JSON contains: [{id, order, original, translated, meta}, ...].
        This allows per-chapter parallel translation with independent context.
        """
        os.makedirs(output_dir, exist_ok=True)
        trans_taglist = self.translate_tags.split(",")
        
        for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
            if self.only_filelist and item.file_name not in self.only_filelist.split(","):
                continue
            if item.file_name in self.exclude_filelist.split(","):
                continue

            soup = bs(item.content, "html.parser")
            p_list = soup.findAll(trans_taglist)
            p_list = self.filter_nest_list(p_list, trans_taglist)
            if self.allow_navigable_strings:
                p_list.extend(soup.findAll(text=True))

            items = []
            for idx, p in enumerate(p_list):
                text = p.get_text() if not isinstance(p, NavigableString) else str(p)
                text = text.strip()
                if not text or self._is_special_text(text):
                    continue

                entry = {
                    "id": f"{item.file_name}#{idx}",
                    "order": idx,
                    "original": text,
                    "translated": None,
                    "navigable": isinstance(p, NavigableString),
                    "meta": {"tokens": num_tokens_from_text(text)},
                }
                items.append(entry)

            # Write one JSON per HTML file. Create parent directories if needed.
            if items:
                json_rel = f"{item.file_name}.json"
                json_file = os.path.join(output_dir, json_rel)
                parent = os.path.dirname(json_file)
                if parent and not os.path.exists(parent):
                    os.makedirs(parent, exist_ok=True)
                with open(json_file, "w", encoding="utf-8") as jf:
                    json.dump(items, jf, ensure_ascii=False, indent=2)
                print(f"Exported {len(items)} items to {json_file}")

        return output_dir

    def translate_json_dir(self, json_dir):
        """Translate all JSON files in json_dir in parallel.
        Each worker (thread) processes one JSON file with its own translator context.
        """
        # Find json files recursively
        json_files = []
        for root, _, files in os.walk(json_dir):
            for f in files:
                if f.endswith(".json"):
                    json_files.append(os.path.join(root, f))

        if not json_files:
            print(f"No JSON files found in {json_dir}")
            return

        json_files.sort()
        print(f"Found {len(json_files)} JSON files to translate.")

        # Reset stop event and expose to workers
        stop_event = self._stop_event
        stop_event.clear()

        # Each thread gets its own translator instance with independent context
        def _translate_one_json(json_path):
            if stop_event.is_set():
                return
            # Create a per-thread translator copy
            from copy import copy as shallow_copy
            translator_copy = shallow_copy(self.translate_model)
            # Initialize independent context state
            translator_copy.context_list = []
            translator_copy.context_translated_list = []
            translator_copy.context_flag = self.context_flag
            translator_copy.context_paragraph_limit = self.context_paragraph_limit
            translator_copy._api_lock = Lock()

            # Reserve a single client from the shared pool for this worker so all
            # requests for this JSON file use the same client (avoids round-robin alternation).
            try:
                client_info = self.translate_model.client_pool.get_client()
                translator_copy._single_client = client_info
            except Exception:
                translator_copy._single_client = None

            # Load JSON
            with open(json_path, encoding="utf-8") as f:
                items = json.load(f)
                # Defensive: remove any null / non-dict entries produced by corrupt JSON
                if not isinstance(items, list):
                    print(f"[Warn] JSON root is not a list in {json_path}; skipping.")
                    return
                orig_len = len(items)
                items = [it for it in items if isinstance(it, dict)]
                if len(items) != orig_len:
                    print(f"[Warn] Removed {orig_len - len(items)} invalid entries from {json_path}")

            untranslated = [it for it in items if it.get("translated") in (None, "")]
            if not untranslated:
                print(f"[Skip] {os.path.basename(json_path)} already translated.")
                return

            total_untranslated = len(untranslated)
            print(f"[Start] {os.path.basename(json_path)}: {total_untranslated} items")

            # Batch-save size and paragraph-level progress bar
            save_batch = 10
            from tqdm import tqdm as _tqdm
            pbar_para = _tqdm(total=total_untranslated, desc=os.path.basename(json_path), unit="para")

            # Translate sequentially within this JSON to maintain context order
            for idx, it in enumerate(untranslated, start=1):
                if stop_event.is_set():
                    print(f"[Info] Worker for {os.path.basename(json_path)} received stop signal.")
                    break
                try:
                    # Run each translation with a timeout to avoid hanging worker threads
                    translate_timeout = getattr(self, "translate_timeout", 60)
                    from concurrent.futures import ThreadPoolExecutor as _TPE, TimeoutError as _TimeoutError

                    with _TPE(max_workers=1) as _exec:
                        fut = _exec.submit(translator_copy.translate, it["original"], False)
                        try:
                            t_text = fut.result(timeout=translate_timeout)
                        except _TimeoutError:
                            print(f"[Warn] Translation timeout for item in {os.path.basename(json_path)} after {translate_timeout}s")
                            t_text = None
                        except Exception as e:
                            msg = str(e)
                            print(f"[Error] Translation exception: {msg}")
                            t_text = None

                    # For JSON outputs: preserve `null` for failed translations.
                    if t_text is None:
                        it["translated"] = None
                    else:
                        if isinstance(t_text, bytes):
                            t_text = t_text.decode("utf-8", errors="replace")
                        it["translated"] = str(t_text)
                except Exception as e:
                    print(f"[Error] Translation failed: {e}")
                    it["translated"] = None

                # Update paragraph progress
                pbar_para.update(1)

                if stop_event.is_set():
                    print(f"[Info] Stopping early for {os.path.basename(json_path)} due to stop signal.")
                    break

                # Persist progress every `save_batch` paragraphs
                if idx % save_batch == 0:
                    try:
                        tmp_path = json_path + ".tmp"
                        with open(tmp_path, "w", encoding="utf-8") as f:
                            json.dump(items, f, ensure_ascii=False, indent=2)
                        os.replace(tmp_path, json_path)
                    except Exception as e:
                        print(f"[Warn] Failed to save progress for {os.path.basename(json_path)}: {e}")

            # Final persist for any remaining paragraphs
            try:
                tmp_path = json_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(items, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, json_path)
            except Exception as e:
                print(f"[Warn] Failed to save final progress for {os.path.basename(json_path)}: {e}")

            pbar_para.close()
            print(f"[Done] {os.path.basename(json_path)}")

        # Parallel processing with a tqdm showing per-file progress
        max_workers = min(len(json_files), len(self.translate_model.client_pool.clients) or 1)
        from tqdm import tqdm as _tqdm

        pbar = _tqdm(total=len(json_files), desc="Translating JSON files", unit="file")
        try:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {executor.submit(_translate_one_json, jf): jf for jf in json_files}
                try:
                    for fut in as_completed(futures):
                        jf = futures.get(fut)
                        try:
                            fut.result()
                        except Exception as e:
                            if stop_event.is_set():
                                # If stopping, ignore errors from cancelled/aborted workers
                                pass
                            else:
                                print(f"[Error] Worker failed for {os.path.basename(jf)}: {e}")
                                traceback.print_exc()
                        finally:
                            pbar.set_description(f"Translated: {os.path.basename(jf)}")
                            pbar.update(1)
                except KeyboardInterrupt:
                    print("\n[Info] KeyboardInterrupt received, cancelling workers...")
                    stop_event.set()
                    # Attempt to cancel pending futures
                    for fut in futures:
                        try:
                            fut.cancel()
                        except Exception as e:
                            print(f"[Warn] failed to cancel future: {e}")
                            traceback.print_exc()
                    try:
                        executor.shutdown(wait=False)
                    except Exception:
                        traceback.print_exc()
        finally:
            pbar.close()

        print(f"All JSON files translated in {json_dir}")

    def rebuild_from_json_dir(self, json_dir, out_epub_path=None):
        """Rebuild EPUB from multiple JSON files in json_dir."""
        new_book = self._make_new_book(self.origin_book)

        for item in self.origin_book.get_items():
            if item.get_type() != ITEM_DOCUMENT:
                new_book.add_item(item)
                continue

            # Load corresponding JSON if exists
            json_path = os.path.join(json_dir, f"{item.file_name}.json")
            if not os.path.exists(json_path):
                new_book.add_item(item)
                continue

            with open(json_path, encoding="utf-8") as f:
                translations = json.load(f)
                if not isinstance(translations, list):
                    print(f"[Warn] JSON root is not a list in {json_path}; skipping translations for {item.file_name}")
                    translations = []
                else:
                    orig_len = len(translations)
                    translations = [t for t in translations if isinstance(t, dict)]
                    if len(translations) != orig_len:
                        print(f"[Warn] Removed {orig_len - len(translations)} invalid entries from {json_path}")

            soup = bs(item.content, "html.parser")
            trans_taglist = self.translate_tags.split(",")
            p_list = soup.findAll(trans_taglist)
            p_list = self.filter_nest_list(p_list, trans_taglist)
            if self.allow_navigable_strings:
                p_list.extend(soup.findAll(text=True))

            # Apply translations
            t_idx = 0
            for p in p_list:
                text = p.get_text() if not isinstance(p, NavigableString) else str(p)
                text = text.strip()
                if not text or self._is_special_text(text):
                    continue

                if t_idx >= len(translations):
                    break

                entry = translations[t_idx]
                if entry.get("translated"):
                    try:
                        t_text = entry["translated"]
                        # Normalize escaped newline sequences (e.g. "\\n") to actual newlines
                        if isinstance(t_text, str):
                            t_text = t_text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
                            # Normalize CRLF to LF
                            t_text = t_text.replace("\r\n", "\n").replace("\r", "\n")
                            # Convert newlines into HTML line breaks so they render in EPUB HTML
                            t_text = t_text.replace("\n\n", "<br/><br/>").replace("\n", "<br/>")

                        self.helper.insert_trans(
                            p, t_text, self.translation_style, self.single_translate
                        )
                    except Exception as e:
                        print(f"[Error] Failed to apply translation: {e}")

                t_idx += 1

            if soup:
                item.content = soup.encode()

            new_book.add_item(item)

        if out_epub_path is None:
            name, _ = os.path.splitext(self.epub_name)
            out_epub_path = f"{name}_bilingual.epub"

        epub.write_epub(out_epub_path, new_book, {})
        print(f"Rebuilt EPUB: {out_epub_path}")
        return out_epub_path

    def export_translatable_to_json(self, json_path):
        """
        Extract all translatable pieces into a JSON file.
        Each entry contains: id, file_name, order, original, translated (null), navigable, meta.
        """
        trans_taglist = self.translate_tags.split(",")
        items = []
        order = 0

        for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
            if self.only_filelist and item.file_name not in self.only_filelist.split(","):
                continue
            if item.file_name in self.exclude_filelist.split(","):
                continue

            soup = bs(item.content, "html.parser")
            p_list = soup.findAll(trans_taglist)
            p_list = self.filter_nest_list(p_list, trans_taglist)
            if self.allow_navigable_strings:
                p_list.extend(soup.findAll(text=True))

            for idx, p in enumerate(p_list):
                text = p.get_text() if not isinstance(p, NavigableString) else str(p)
                text = text.strip()
                if not text or self._is_special_text(text):
                    continue

                entry = {
                    "id": f"{item.file_name}#{order}",
                    "file_name": item.file_name,
                    "order": order,
                    "tag_index": idx,
                    "original": text,
                    "translated": None,
                    "navigable": isinstance(p, NavigableString),
                    "meta": {"tokens": num_tokens_from_text(text)},
                }
                items.append(entry)
                order += 1

        # write json
        with open(json_path, "w", encoding="utf-8") as jf:
            json.dump(items, jf, ensure_ascii=False, indent=2)

        return json_path

    def translate_json_file(self, json_path, batch_size=16):
        """
        Translate entries in a JSON file in-place (fills `translated`).
        Uses `translate_list` if available for batch concurrency, otherwise falls back to threaded translate calls.
        """
        with open(json_path, encoding="utf-8") as f:
            items = json.load(f)
            if not isinstance(items, list):
                print(f"[Warn] JSON root is not a list in {json_path}; skipping.")
                return json_path
            orig_len = len(items)
            items = [it for it in items if isinstance(it, dict)]
            if len(items) != orig_len:
                print(f"[Warn] Removed {orig_len - len(items)} invalid entries from {json_path}")

        # helper wrapper for translate_list
        class _Para:
            def __init__(self, text):
                self._t = text

            def get_text(self):
                return self._t

        total_items_to_translate = sum(1 for it in items if it.get("translated") in (None, ""))
        if total_items_to_translate == 0:
            print("No untranslated items found in JSON.")
            return json_path

        pbar = tqdm(total=total_items_to_translate)

        total = len(items)
        i = 0
        while i < total:
            batch = [it for it in items[i : i + batch_size] if it.get("translated") in (None, "")]
            if not batch:
                i += batch_size
                continue

            texts = [b["original"] for b in batch]
            translations = []
            try:
                if hasattr(self.translate_model, "translate_list"):
                    paras = [_Para(t) for t in texts]
                    translations = self.translate_model.translate_list(paras)
                else:
                    # threaded fallback
                    from concurrent.futures import ThreadPoolExecutor, as_completed

                    def _t(t):
                        return self.translate_model.translate(t)

                    with ThreadPoolExecutor(max_workers=4) as ex:
                        futures = [ex.submit(_t, t) for t in texts]
                        for fut in as_completed(futures):
                            translations.append(fut.result())
                    # reorder translations to input order (as_completed unordered)
                    # above we appended in completion order; safer to call sequentially if ordering matters
                    if len(translations) != len(texts):
                        translations = [self.translate_model.translate(t) for t in texts]
            except Exception as e:
                print(f"[Error] translate_json_file batch failed: {e}. Falling back to sequential.")
                translations = [self.translate_model.translate(t) for t in texts]

            # apply translations back to items
            for j, b in enumerate(batch):
                t = translations[j] if j < len(translations) else None
                # Preserve null for failed translations
                if t is None:
                    b["translated"] = None
                    continue
                if isinstance(t, bytes):
                    try:
                        t = t.decode("utf-8")
                    except Exception:
                        t = t.decode("utf-8", errors="replace")
                b["translated"] = str(t)

            # persist after each batch
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            # advance progress bar by number actually processed
            pbar.update(len(batch))

            i += batch_size

        pbar.close()

        return json_path

    def rebuild_epub_from_json(self, json_path, out_epub_path=None):
        """
        Rebuild an EPUB using translations present in `json_path`.
        """
        with open(json_path, encoding="utf-8") as f:
            items = json.load(f)
            # Defensive: ensure we have a list of dicts
            if not isinstance(items, list):
                print(f"[Warn] JSON root is not a list in {json_path}; skipping.")
                return out_epub_path if out_epub_path else json_path
            orig_len = len(items)
            items = [it for it in items if isinstance(it, dict)]
            if len(items) != orig_len:
                print(f"[Warn] Removed {orig_len - len(items)} invalid entries from {json_path}")
            # If entries miss `file_name`, try to infer from `id` like 'path/file.html#num'
            for it in items:
                if "file_name" not in it and isinstance(it.get("id"), str):
                    it["file_name"] = it["id"].split("#")[0]

        # group translations by file_name preserving order
        by_file = {}
        for it in sorted(items, key=lambda x: x["order"]):
            by_file.setdefault(it["file_name"], []).append(it)

        new_book = self._make_new_book(self.origin_book)

        for item in self.origin_book.get_items():
            if item.get_type() != ITEM_DOCUMENT:
                new_book.add_item(item)
                continue

            if item.file_name not in by_file:
                new_book.add_item(item)
                continue

            soup = bs(item.content, "html.parser")
            trans_taglist = self.translate_tags.split(",")
            p_list = soup.findAll(trans_taglist)
            p_list = self.filter_nest_list(p_list, trans_taglist)
            if self.allow_navigable_strings:
                p_list.extend(soup.findAll(text=True))

            # apply translations in order
            tlist = by_file.get(item.file_name, [])
            t_idx = 0
            for p in p_list:
                if t_idx >= len(tlist):
                    break
                entry = tlist[t_idx]
                # only replace if original matches (simple sanity) or translated present
                if entry.get("translated"):
                    try:
                        t_text = entry.get("translated")
                        if isinstance(t_text, str):
                            t_text = t_text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
                            t_text = t_text.replace("\r\n", "\n").replace("\r", "\n")
                            t_text = t_text.replace("\n\n", "<br/><br/>").replace("\n", "<br/>")

                        # Preserve original text; insert translation block afterwards.
                        # `insert_trans` will locate the nearest block-level parent when needed.
                        self.helper.insert_trans(p, t_text, self.translation_style, self.single_translate)
                    except Exception as e:
                        print(f"[Error] Failed to apply translation for {item.file_name}: {e}")

                t_idx += 1

            if soup:
                item.content = soup.encode()

            new_book.add_item(item)

        if out_epub_path is None:
            name, _ = os.path.splitext(self.epub_name)
            out_epub_path = f"{name}_from_json.epub"

        epub.write_epub(out_epub_path, new_book, {})
        return out_epub_path
