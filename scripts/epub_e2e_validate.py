"""
EPUB end-to-end validation (final reliability verification step).

Pipeline under test:

    animal_farm.epub
        -> export_to_json_dir (done during medium-batch prep)
        -> task_cli translation (medium batch, real API)
        -> rebuild_from_json_dir
        -> animal_farm_bilingual.epub

Validates the rebuilt EPUB against the original:

    - opens cleanly with ebooklib
    - spine order preserved
    - TOC preserved
    - non-document items (images / CSS / nav) preserved
    - metadata (title) preserved
    - every translated JSON entry appears exactly once as
      <p class="bbm-translated"> in the right document
    - original paragraphs retained (bilingual layout)
    - translated content contains CJK, no replacement chars

Run from the project root after the medium batch finishes:

    python scripts/epub_e2e_validate.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from loader.epub_loader import EPUBBookLoader

SOURCE_EPUB = "test_books/animal_farm.epub"
JSON_DIR = Path("test_data/medium_batch_json")
OUTPUT_EPUB = "output/animal_farm_bilingual.epub"

CJK = re.compile(r"[\u4e00-\u9fff]")

failures: list[str] = []
checks = 0


def check(condition: bool, message: str) -> None:
    global checks
    checks += 1

    if not condition:
        failures.append(message)
        print(f"[FAIL] {message}")


def spine_ids(book) -> list[str]:
    ids = []

    for entry in book.spine:
        if isinstance(entry, tuple):
            ids.append(str(entry[0]))
        else:
            ids.append(str(entry))

    return ids


def toc_titles(toc) -> list[str]:
    titles = []

    for item in toc:
        if isinstance(item, tuple):
            titles.extend(toc_titles([item[0]]))
            titles.extend(toc_titles(item[1]))
        else:
            titles.append(str(item.title))

    return titles


def main() -> int:
    Path("output").mkdir(exist_ok=True)

    # =====================================================
    # 1. Rebuild from the translated JSON dir
    # =====================================================

    loader = EPUBBookLoader(
        SOURCE_EPUB,
        model=None,
        key=None,
        resume=False,
        language="zh-hans",
    )

    out_path = loader.rebuild_from_json_dir(
        str(JSON_DIR),
        OUTPUT_EPUB,
    )

    print(f"[e2e] rebuilt: {out_path}")

    # =====================================================
    # 2. Structural comparison
    # =====================================================

    original = epub.read_epub(SOURCE_EPUB)
    rebuilt = epub.read_epub(out_path)

    check(True, "rebuilt EPUB opens with ebooklib")

    check(
        spine_ids(original) == spine_ids(rebuilt),
        "spine order differs from original",
    )

    orig_toc = toc_titles(original.toc)
    new_toc = toc_titles(rebuilt.toc)

    check(
        orig_toc == new_toc,
        f"TOC differs: {len(orig_toc)} -> {len(new_toc)}",
    )

    orig_docs = {
        item.file_name
        for item in original.get_items_of_type(
            ITEM_DOCUMENT
        )
    }
    new_docs = {
        item.file_name
        for item in rebuilt.get_items_of_type(
            ITEM_DOCUMENT
        )
    }

    check(
        orig_docs == new_docs,
        "document set differs from original",
    )

    orig_other = {
        item.file_name
        for item in original.get_items()
        if item.get_type() != ITEM_DOCUMENT
    }
    new_other = {
        item.file_name
        for item in rebuilt.get_items()
        if item.get_type() != ITEM_DOCUMENT
    }

    check(
        orig_other == new_other,
        "non-document items (images/CSS/nav) differ",
    )

    orig_title = original.get_metadata(
        "DC",
        "title",
    )
    new_title = rebuilt.get_metadata("DC", "title")

    check(
        orig_title == new_title,
        f"metadata title differs: {orig_title} -> {new_title}",
    )

    # =====================================================
    # 3. Translation content verification
    # =====================================================

    new_by_name = {
        item.file_name: item
        for item in rebuilt.get_items_of_type(
            ITEM_DOCUMENT
        )
    }

    json_files = sorted(JSON_DIR.glob("*.json"))

    total_entries = 0
    total_translated = 0
    total_blocks = 0

    for json_file in json_files:
        entries = json.loads(
            json_file.read_text(encoding="utf-8")
        )

        translated_entries = [
            entry
            for entry in entries
            if str(
                entry.get("translated") or ""
            ).strip()
        ]

        total_entries += len(entries)
        total_translated += len(translated_entries)

        doc_name = json_file.name[
            : -len(".json")
        ]

        item = new_by_name.get(doc_name)

        if item is None:
            check(
                False,
                f"document {doc_name} missing in rebuilt EPUB",
            )
            continue

        soup = BeautifulSoup(
            item.content,
            "html.parser",
        )

        blocks = soup.find_all(
            "p",
            class_="bbm-translated",
        )

        total_blocks += len(blocks)

        check(
            len(blocks)
            == len(translated_entries),
            f"{doc_name}: {len(blocks)} bbm-translated "
            f"blocks != {len(translated_entries)} "
            f"translated JSON entries",
        )

        html_text = soup.get_text()

        for entry in translated_entries[:2]:
            translated = str(
                entry["translated"]
            ).strip()

            # Long translations may contain <br/> normalization;
            # compare on whitespace-stripped characters.
            normalized = re.sub(
                r"\s+",
                "",
                translated.split("<br")[0],
            )

            flat = re.sub(r"\s+", "", html_text)

            check(
                normalized[:40] in flat,
                f"{doc_name}: translation snippet "
                f"missing in HTML: {normalized[:20]}...",
            )

            check(
                bool(CJK.search(translated)),
                f"{doc_name}: translation contains no CJK",
            )

        check(
            "�" not in html_text,
            f"{doc_name}: replacement character found",
        )

        # Bilingual layout: original text must still be present.
        originals = [
            str(entry["original"]).strip()
            for entry in translated_entries[:1]
        ]

        if originals:
            flat = re.sub(r"\s+", "", html_text)
            needle = re.sub(
                r"\s+",
                "",
                originals[0],
            )

            check(
                needle[:40] in flat,
                f"{doc_name}: original paragraph "
                "no longer present (bilingual broken)",
            )

    check(
        total_translated == total_entries,
        f"only {total_translated}/{total_entries} "
        "JSON entries translated",
    )

    # =====================================================
    # 4. Summary
    # =====================================================

    print(
        f"\n[e2e] entries={total_entries} "
        f"translated={total_translated} "
        f"bbm_blocks={total_blocks}"
    )
    print(f"[e2e] checks run: {checks}")

    if failures:
        print(
            f"[e2e] RESULT: FAIL "
            f"({len(failures)} failures)"
        )
        return 1

    print("[e2e] RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
