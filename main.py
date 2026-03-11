import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor

from loader import BOOK_LOADER_DICT
from translator import MODEL_DICT
from utils import LANGUAGES, TO_LANGUAGE_CODE


def parse_prompt_arg(prompt_arg):
    prompt = None
    if prompt_arg is None:
        return prompt

    # Check if it's a path to a markdown file (PromptDown format)
    if prompt_arg.endswith(".md") and os.path.exists(prompt_arg):
        try:
            from promptdown import StructuredPrompt

            structured_prompt = StructuredPrompt.from_promptdown_file(prompt_arg)

            # Initialize our prompt structure
            prompt = {}

            # Handle developer_message or system_message
            # Developer message takes precedence if both are present
            if (
                hasattr(structured_prompt, "developer_message")
                and structured_prompt.developer_message
            ):
                prompt["system"] = structured_prompt.developer_message
            elif (
                hasattr(structured_prompt, "system_message")
                and structured_prompt.system_message
            ):
                prompt["system"] = structured_prompt.system_message

            # Extract user message from conversation
            if (
                hasattr(structured_prompt, "conversation")
                and structured_prompt.conversation
            ):
                for message in structured_prompt.conversation:
                    if message.role.lower() == "user":
                        prompt["user"] = message.content
                        break

            # Ensure we found a user message
            if "user" not in prompt or not prompt["user"]:
                raise ValueError(
                    "PromptDown file must contain at least one user message"
                )

            print(f"Successfully loaded PromptDown file: {prompt_arg}")

            # Validate required placeholders
            if any(c not in prompt["user"] for c in ["{text}"]):
                raise ValueError(
                    "User message in PromptDown must contain `{text}` placeholder"
                )

            return prompt
        except Exception as e:
            print(f"Error parsing PromptDown file: {e}")
            # Fall through to other parsing methods

    # Existing parsing logic for JSON strings and other formats
    if not any(prompt_arg.endswith(ext) for ext in [".json", ".txt", ".md"]):
        try:
            # user can define prompt by passing a json string
            # eg: --prompt '{"system": "You are a professional translator who translates computer technology books", "user": "Translate \`{text}\` to {language}"}'
            prompt = json.loads(prompt_arg)
        except json.JSONDecodeError:
            # if not a json string, treat it as a template string
            prompt = {"user": prompt_arg}

    elif os.path.exists(prompt_arg):
        if prompt_arg.endswith(".txt"):
            # if it's a txt file, treat it as a template string
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = {"user": f.read()}
        elif prompt_arg.endswith(".json"):
            # if it's a json file, treat it as a json object
            # eg: --prompt prompt_template_sample.json
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = json.load(f)
    else:
        raise FileNotFoundError(f"{prompt_arg} not found")

    # if prompt is None or any(c not in prompt["user"] for c in ["{text}", "{language}"]):
    if prompt is None or any(c not in prompt["user"] for c in ["{text}"]):
        raise ValueError("prompt must contain `{text}`")

    if "user" not in prompt:
        raise ValueError("prompt must contain the key of `user`")

    if (prompt.keys() - {"user", "system"}) != set():
        raise ValueError("prompt can only contain the keys of `user` and `system`")

    print("prompt config:", prompt)
    return prompt


def process_chapter(loader, item, index, p_to_save_len, pbar, trans_taglist):
    """
    Process a single chapter in parallel.
    """
    try:
        loader.process_item(item, index, p_to_save_len, pbar, trans_taglist)
    except Exception as e:
        print(f"[Error] Failed to process chapter: {item.file_name}. Error: {e}")

def load_clients_config():
    with open("clients_config.json", encoding="utf-8") as f:
        clients_config = json.load(f)
    return clients_config

def main():
    parser = argparse.ArgumentParser(description="Translate EPUB books using multiple translation APIs")
    
    # Core arguments
    parser.add_argument(
        "--book_name",
        dest="book_name",
        type=str,
        required=True,
        help="Path of the EPUB file to be translated",
    )
    parser.add_argument(
        "--language",
        type=str,
        choices=sorted(LANGUAGES.keys()) + sorted([k.title() for k in TO_LANGUAGE_CODE]),
        default="zh-hans",
        metavar="LANGUAGE",
        help="Target language for translation, available: %(choices)s",
    )
    
    # JSON workflow (only) - require exactly one of these
    json_group = parser.add_mutually_exclusive_group(required=True)
    json_group.add_argument(
        "--export_json_dir",
        dest="export_json_dir",
        type=str,
        default="",
        help="Export each HTML chapter to a separate JSON file in this directory",
    )
    json_group.add_argument(
        "--translate_json_dir",
        dest="translate_json_dir",
        type=str,
        default="",
        help="Translate all JSON files in this directory (each client handles one JSON with context)",
    )
    json_group.add_argument(
        "--rebuild_from_json_dir",
        dest="rebuild_from_json_dir",
        type=str,
        default="",
        help="Rebuild EPUB from translated JSON files in this directory",
    )
    
    # Translation settings
    parser.add_argument(
        "--use_context",
        dest="context_flag",
        action="store_true",
        default=True,
        help="Enable context for better narrative consistency (default: enabled)",
    )
    parser.add_argument(
        "--context_paragraph_limit",
        dest="context_paragraph_limit",
        type=int,
        default=3,
        help="Number of previous paragraphs to include as context (default: 3)",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=1.0,
        help="Temperature parameter for translation models (default: 1.0)",
    )
    parser.add_argument(
        "--single_translate",
        action="store_true",
        help="Output translated book only, no bilingual",
    )
    
    # Advanced options
    parser.add_argument(
        "--translate-tags",
        dest="translate_tags",
        type=str,
        default="p",
        help="HTML tags to translate (default: p)",
    )
    parser.add_argument(
        "--exclude_translate-tags",
        dest="exclude_translate_tags",
        type=str,
        default="sup,a",
        help="HTML tags to exclude from translation (default: sup,a)",
    )
    parser.add_argument(
        "--prompt",
        dest="prompt_arg",
        type=str,
        metavar="PROMPT_ARG",
        help="Customize the prompt template (string or path to .json/.txt/.md file)",
    )
    parser.add_argument(
        "--test",
        dest="test",
        action="store_true",
        help="Test mode: only translate first 10 paragraphs",
    )
    parser.add_argument(
        "--test_num",
        dest="test_num",
        type=int,
        default=10,
        help="Number of paragraphs to translate in test mode (default: 10)",
    )

    options = parser.parse_args()

    # Validate book existence
    if not os.path.isfile(options.book_name):
        print(f"Error: the book {options.book_name!r} does not exist.")
        exit(1)

    book_type = options.book_name.split(".")[-1]
    if book_type not in BOOK_LOADER_DICT:
        print(f"Error: only support {','.join(BOOK_LOADER_DICT.keys())} formats")
        exit(1)

    # Prepare language
    language = LANGUAGES.get(options.language, options.language)

    
    # Configure translation clients (hardcoded for simplicity)
    clients_config = load_clients_config()

    # Parse prompt once and reuse
    prompt_config = parse_prompt_arg(options.prompt_arg)

    # Initialize translator (will be used for --translate_json_dir)
    translate_model = MODEL_DICT["openai"](
        clients_config=clients_config,
        language=language,
        prompt_template=prompt_config.get("user") if prompt_config else None,
        prompt_sys_msg=prompt_config.get("system") if prompt_config else None,
        temperature=options.temperature,
        context_flag=options.context_flag,
        context_paragraph_limit=options.context_paragraph_limit,
    )

    # Initialize book loader
    book_loader = BOOK_LOADER_DICT[book_type]
    loader = book_loader(
        options.book_name,
        translate_model,
        "",  # API_KEY not needed when using client pool
        resume=False,
        language=language,
        is_test=options.test,
        test_num=options.test_num,
        prompt_config=prompt_config,
        single_translate=options.single_translate,
        context_flag=options.context_flag,
        context_paragraph_limit=options.context_paragraph_limit,
    )

    # Apply tag settings
    if options.translate_tags:
        loader.translate_tags = options.translate_tags
    if options.exclude_translate_tags:
        loader.exclude_translate_tags = options.exclude_translate_tags

    # JSON workflow: export -> translate -> rebuild
    if options.export_json_dir:
        print(f"Exporting each chapter to {options.export_json_dir}")
        loader.export_to_json_dir(options.export_json_dir)
        print("Export complete. Run with --translate_json_dir to translate.")
        return

    if options.translate_json_dir:
        print(f"Translating JSON files in {options.translate_json_dir}")
        loader.translate_json_dir(options.translate_json_dir)
        print("Translation complete. Run with --rebuild_from_json_dir to rebuild EPUB.")
        return

    if options.rebuild_from_json_dir:
        print(f"Rebuilding EPUB from {options.rebuild_from_json_dir}")
        out_path = loader.rebuild_from_json_dir(options.rebuild_from_json_dir)
        print(f"Rebuilt: {out_path}")
        return

    # JSON-workflow only: argparse enforces one of the JSON options.
    # No legacy direct-translation path is supported anymore.
    print("JSON workflow executed. For direct translation, use the JSON workflow instead.")


if __name__ == "__main__":
    main()
