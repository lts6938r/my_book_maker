import re
import backoff
import logging
from copy import copy

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)
from bs4 import BeautifulSoup
class EPUBBookLoaderHelper:
    def __init__(
        self, translate_model, accumulated_num, translation_style, context_flag
    ):
        self.translate_model = translate_model
        self.accumulated_num = accumulated_num
        self.translation_style = translation_style
        self.context_flag = context_flag

    def insert_trans(self, origin_elem, t_text, translation_style=None, single_translate=False):
        """
        Insert translated text so original stays above and translation below.
        If a following sibling with class 'bbm-translated' exists, update it instead
        of inserting a new node (avoid duplicate translations).
        """
        from bs4 import Tag, NavigableString, BeautifulSoup

        # normalize text
        t_text = "" if t_text is None else str(t_text)

        # ensure we operate on a block-level element (so translation is always inserted after the whole paragraph)
        BLOCK_TAGS = {"p", "div", "li", "section", "article", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}
        origin_block = None
        if isinstance(origin_elem, Tag) and origin_elem.name in BLOCK_TAGS:
            origin_block = origin_elem
        else:
            parent = getattr(origin_elem, "parent", None)
            while parent is not None and (not isinstance(parent, Tag) or parent.name not in BLOCK_TAGS):
                parent = getattr(parent, "parent", None)
            origin_block = parent if parent is not None else (origin_elem if isinstance(origin_elem, Tag) else None)

        # fallback: if still None, try to use parent or abort silently
        if origin_block is None:
            origin_block = getattr(origin_elem, "parent", None)
            if origin_block is None:
                return

        # find next non-empty sibling of the block
        next_sib = getattr(origin_block, "next_sibling", None)
        while isinstance(next_sib, NavigableString) and str(next_sib).strip() == "":
            next_sib = next_sib.next_sibling

        # if next sibling is already our translated block, replace its content
        if isinstance(next_sib, Tag) and "bbm-translated" in next_sib.get("class", []):
            next_sib.clear()
            frag = BeautifulSoup(t_text, "html.parser")
            for child in frag.contents:
                next_sib.append(child)
            return

        # create a new translated block <p class="bbm-translated">...</p>
        soup = BeautifulSoup("", "html.parser")
        trans_tag = soup.new_tag("p")
        trans_tag["class"] = "bbm-translated"
        frag = BeautifulSoup(t_text, "html.parser")
        for child in frag.contents:
            trans_tag.append(child)

        # insert after the block-level origin element
        try:
            origin_block.insert_after(trans_tag)
        except Exception:
            parent = getattr(origin_block, "parent", None)
            if parent:
                for i, child in enumerate(list(parent.contents)):
                    if child is origin_block:
                        parent.insert(i + 1, trans_tag)
                        break

    @backoff.on_exception(
        backoff.expo,
        Exception,
        on_backoff=lambda details: logger.warning(f"retry backoff: {details}"),
        on_giveup=lambda details: logger.warning(f"retry abort: {details}"),
        jitter=None,
    )
    def translate_with_backoff(self, text, context_flag=False):
        return self.translate_model.translate(text, context_flag)

    def deal_new(self, p, wait_p_list, single_translate=False):
        self.deal_old(wait_p_list, single_translate, self.context_flag)
        self.insert_trans(
            p,
            shorter_result_link(self.translate_with_backoff(p.text, self.context_flag)),
            self.translation_style,
            single_translate,
        )

    def deal_old(self, wait_p_list, single_translate=False, context_flag=False):
        if not wait_p_list:
            return

        result_txt_list = self.translate_model.translate_list(wait_p_list)

        for i in range(len(wait_p_list)):
            if i < len(result_txt_list):
                p = wait_p_list[i]
                self.insert_trans(
                    p,
                    shorter_result_link(result_txt_list[i]),
                    self.translation_style,
                    single_translate,
                )

        wait_p_list.clear()


url_pattern = r"(http[s]?://|www\.)+(?:[a-zA-Z]|[0-9]|[$-_@.&+]|[!*\(\),]|(?:%[0-9a-fA-F][0-9a-fA-F]))+"


def is_text_link(text):
    return bool(re.compile(url_pattern).match(text.strip()))


def is_text_tail_link(text, num=80):
    text = text.strip()
    pattern = r".*" + url_pattern + r"$"
    return bool(re.compile(pattern).match(text)) and len(text) < num


def shorter_result_link(text, num=20):
    match = re.search(url_pattern, text)

    if not match or len(match.group()) < num:
        return text

    return re.compile(url_pattern).sub("...", text)


def is_text_source(text):
    return text.strip().startswith("Source: ")


def is_text_list(text, num=80):
    text = text.strip()
    return re.match(r"^Listing\s*\d+", text) and len(text) < num


def is_text_figure(text, num=80):
    text = text.strip()
    return re.match(r"^Figure\s*\d+", text) and len(text) < num


def is_text_digit_and_space(s):
    for c in s:
        if not c.isdigit() and not c.isspace():
            return False
    return True


def is_text_isbn(s):
    pattern = r"^[Ee]?ISBN\s*\d[\d\s]*$"
    return bool(re.match(pattern, s))


def not_trans(s):
    return any(
        [
            is_text_link(s),
            is_text_tail_link(s),
            is_text_source(s),
            is_text_list(s),
            is_text_figure(s),
            is_text_digit_and_space(s),
            is_text_isbn(s),
        ]
    )

# Create a dummy helper (translate_model not used here)
helper = EPUBBookLoaderHelper(None, 1, '', True)

# Original paragraph element
soup = BeautifulSoup('<p>原文段落</p>', 'html.parser')
orig_p = soup.p

# Translated text with double newlines
t_text = (
    "她的名字是卡罗琳·弗朗西斯·休伯特，她有三项广为人知的成就。\n\n"
    "首先，她是现存第三十七年长的人类。但卡罗琳自己对这一点毫不在意。在她看来，这不过是偶然的结果，别无他意。况且，她当了许多年第三十七年长的人类，久而久之，这已不再令人自豪，反而显得乏味无聊。\n\n"
    "其次，她曾感染过狂犬病。卡罗琳对此颇为自豪，尽管那已是很久以前的事了。有一类人对她的狂犬病经历极为钦佩，并非因为她是幸存者，恰恰相反，是因为她没有活下来。人工智能“首要智能”花了五十六个小时才意识到，它无法修复她神经系统所受的损伤，无法回溯时光，也无法像补全碎蛋壳那样将她重新拼合起来。在这五十六小时里，她彻底消失了——她确实死过。在赛博空间中数十亿灵魂里，她是唯一一个哪怕只是短暂死去过的人。"
)

# Apply the same normalization logic as in epub_loader
if isinstance(t_text, str):
    t_text = t_text.replace('\\r\\n', '\n').replace('\\n', '\n').replace('\\r', '\n')
    t_text = t_text.replace('\r\n', '\n').replace('\r', '\n')
    t_text = t_text.replace('\n\n', '<br/><br/>').replace('\n', '<br/>')

print('--- Normalized t_text (repr) ---')
print(repr(t_text))

# parse frag like insert_trans does to inspect contents
from bs4 import BeautifulSoup as _BS
frag = _BS(t_text, 'html.parser')
print('--- frag.contents ---')
for i, c in enumerate(frag.contents):
    print(i, type(c), repr(str(c))[:200])

# Insert using helper
# replicate insert_trans steps to inspect trans_tag before insertion
doc_soup = _BS('', 'html.parser')
trans_tag = doc_soup.new_tag('p')
trans_tag['class'] = 'bbm-translated'
frag2 = _BS(t_text, 'html.parser')
for child in frag2.contents:
    trans_tag.append(child)

print('\n--- trans_tag before insertion ---')
print(trans_tag.prettify())

helper.insert_trans(orig_p, t_text)

# Print resulting HTML
print('\n--- Resulting soup ---')
print(soup.prettify())
