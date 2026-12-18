"""Offline chapter normalization and content checks. Call issues() before publishing."""

from functools import lru_cache
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from zipfile import ZipFile
import re
import unicodedata


_CHAPTER_PREFIX = re.compile(r"^第\s*([0-9０-９]{1,5}|[零一二三四五六七八九十百千万]+)\s*章\s*")


def _ordinal(number: int) -> str:
    """Spell out a chapter number (0–99999), without interpreting free-form text."""
    digits = "零一二三四五六七八九"
    value = str(number)
    parts = []
    for i, digit in enumerate(value):
        place = len(value) - i - 1
        if digit == "0":
            continue
        if i and value[i - 1] == "0":
            parts.append("零")
        if not (i == 0 and digit == "1" and place == 1):
            parts.append(digits[int(digit)])
        parts.append(("", "十", "百", "千", "万")[place])
    return "".join(parts) or "零"


def chapter_title_key(text: str) -> str:
    """Compare only the leading ordinal across notations. Keep the actual name intact."""
    title = " ".join(unicodedata.normalize("NFC", text).split())
    match = _CHAPTER_PREFIX.match(title)
    if not match:
        return title
    number = match[1]
    if number.isdecimal():
        number = _ordinal(int(number))
    return "第" + number + "章" + title[match.end():]


# The general dictionary misinterprets these names and the verb “覆盖”.
_PROTECTED = re.compile(r"((?<=[聞闻]道)乾|(?<=莫)乾|乾(?=[綱纲])|(?<=裹)覆|(?<![答回反])覆(?=[上住]))")
_PARAGRAPHS = re.compile(r"\s*(?:<p>[^<]*</p>\s*)+")
_MARKUP = re.compile(r"</?[a-z][\w:-]*(?:\s[^<>]*|/?)>|<!", re.I)
_BLOCKS = {
    "p",
    "br",
    "div",
    "li",
    "ul",
    "ol",
    "article",
    "section",
    "blockquote",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}
_INLINE = {"a", "span", "strong", "em", "b", "i", "u", "s", "font", "small", "sup", "sub", "blk"}
_EPUB_TITLE = re.compile(
    r"""^\s*<h1\b[^>]*\bclass=["']chapterTitle\d*["'][^>]*>.*?</h1\s*>""", re.I | re.S
)
_REJECT = {
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "svg",
    "form",
    "html",
    "body",
    "link",
    "head",
    "meta",
    "input",
    "button",
    "noscript",
}
_INVALID = "【无法安全提取网页正文】"


@lru_cache(maxsize=1)
def _tables():
    """Read the two bundled OpenCC dictionaries. The archive includes their license."""
    with ZipFile(Path(__file__).with_name("opencc.zip")) as archive:

        def read_table(name):
            lines = archive.read(name).decode("utf-8-sig").splitlines()
            pairs = {}
            for line in lines:
                if line and not line.startswith("#"):
                    key, value, *_ = line.split()
                    pairs[key] = value
            return pairs

        phrases = read_table("TSPhrases.txt")
        chars = str.maketrans(read_table("TSCharacters.txt"))
    terms = sorted(phrases, key=len, reverse=True)
    return re.compile("|".join(map(re.escape, terms))), phrases, chars


def _simplify(text):
    """Match longer phrases first, then convert individual characters in the gaps."""
    pattern, phrases, chars = _tables()
    pieces, offset = [], 0
    for match in pattern.finditer(text):
        pieces.extend((text[offset : match.start()].translate(chars), phrases[match[0]]))
        offset = match.end()
    pieces.append(text[offset:].translate(chars))
    return "".join(pieces)


class _BodyParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.invalid = False

    def handle_starttag(self, tag, attrs):
        if tag in _REJECT:
            self.invalid = True
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "img":
            self.parts.append("【插图】" + (dict(attrs).get("alt") or ""))
        elif tag not in _INLINE:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag in _BLOCKS:
            self.parts.append("\n")
        elif tag != "img" and tag not in _INLINE:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(data)

    def handle_decl(self, decl):
        self.invalid = True


def without_epub_heading(raw):
    """Tomato's EPUB body repeats the title already provided by the catalogue."""
    return _EPUB_TITLE.sub("", raw, count=1)


def clean_text(raw: str) -> str:
    """Return NFC, LF-separated paragraphs. Dangerous page content fails closed in issues()."""
    text = without_epub_heading(raw.lstrip("\ufeff")).replace("\r\n", "\n").replace("\r", "\n")
    if _PARAGRAPHS.fullmatch(text):
        # The downloader writes one <p> per line. This avoids tokenizing every paragraph.
        text = unescape(text.replace("<p>", "").replace("</p>", "\n"))
    elif _MARKUP.search(text):
        parser = _BodyParser()
        try:
            parser.feed(text)
            parser.close()
        except (ValueError, AssertionError):
            return _INVALID
        if parser.invalid:
            return _INVALID
        text = "".join(parser.parts)
    text = re.sub(r"[\ud800-\udfff]", "\ufffd", text.replace("\u200b", ""))
    text = re.sub(r"[\r\u2028\u2029]", "\n", text)
    paragraphs = (line.strip(" \t\u3000\xa0\ufeff") for line in text.split("\n"))
    text = unicodedata.normalize("NFC", "\n".join(filter(None, paragraphs)))
    pieces = _PROTECTED.split(text) if "乾" in text or "覆" in text else [text]
    return "".join(part if i % 2 else _simplify(part) for i, part in enumerate(pieces))


def fingerprint(text: str) -> str:
    """Ignore indentation and CRLF/LF differences when comparing chapter bodies."""
    return sha256("".join(text.split()).encode("utf-8")).hexdigest()


_CORRUPT = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]|锟斤拷")
_PRIVATE = re.compile(r"[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]")
_MARKED = re.compile(r"【原文缺字 U\+[0-9A-F]{4,6}】")


def mark_rare_glyphs(text: str) -> str:
    """Opt-in only. Never pass a whole custom-font or scrambled page as readable text."""
    n = len(_PRIVATE.findall(text))
    if not n or n > 2 or n * 500 > len("".join(text.split())):
        return text
    return _PRIVATE.sub(lambda m: f"【原文缺字 U+{ord(m[0]):04X}】", text)


_RESIDUE = re.compile(
    r"</[a-z][\w:-]*\s*>|"
    r"<(?:script|div|br|img|html|body|form|iframe|style|p)\b(?:\s|/?>|$)|"
    r"<!DOCTYPE\b|javascript:\s*\w+\(",
    re.I,
)
_BLOCKED = re.compile(
    r"试[读看](?:已?结束|到此|完毕|内容|部分)|(?:本章|本页|正文)(?:内容|正文)?(?:正在审核|暂不可用|被锁定)|"
    r"(?:章节|本章)(?:内容)?(?:下载失败|加载失败|不存在|已被屏蔽)|请下载番茄小说APP|"
    r"(?:登录|订阅|开通会员|付费|购买本章|解锁|(?:下载|打开).{0,12}(?:APP|客户端))"
    r".{0,12}(?:阅读全文|阅读完整|查看全文|继续阅读|阅读全[本文])|"
    r"访问过于频繁|请完成.{0,6}验证|(?:^|\n)(?:403 Forbidden|Access Denied|502 Bad Gateway)\b",
    re.I,
)
_PARTIAL = re.compile(
    r"(?:本章未完|未完待续)[^。！？!?]{0,20}(?:下一页|下页|翻页|继续阅读)|"
    r"本章未完[，。…!！.]*$|请点击下一页继续"
)
_PAGE = re.compile(
    r"(?m)^[（(【\[]?\s*第\s*(\d{1,4})\s*页?\s*[/，,]\s*共?\s*(\d{1,4})\s*页\s*[】\]）)]?$"
)


def issues(text: str) -> list[tuple[str, str, str]]:
    """Errors block publication. Short notices and chapter artwork call for review."""
    findings = []
    if _CORRUPT.search(text):
        findings.append(("error", "encoding", "含乱码、替换字符或异常控制符。"))
    if _PRIVATE.search(text):
        findings.append(("error", "private_use", "含依赖特殊字体的私用区字符。"))
    if marks := _MARKED.findall(text):
        findings.append(
            ("warning", "marked_glyph", f"保留缺字标记 {len(marks)} 处，首次为 {marks[0]}。")
        )
    if _INVALID in text or _RESIDUE.search(text):
        findings.append(("error", "html", "正文含网页标记、脚本或无法解析的内容。"))
    compact = "".join(text.split())
    if not compact:
        findings.append(("error", "empty", "正文为空。"))
    if _BLOCKED.search(text) or _BLOCKED.search(compact):
        findings.append(("error", "blocked", "可能是试读、访问限制或加载失败提示。"))
    pages = _PAGE.findall(text)
    if _PARTIAL.search(compact) or any(
        int(total) != len(pages) or int(num) != i for i, (num, total) in enumerate(pages, 1)
    ):
        findings.append(("error", "incomplete", "有未读完或翻页提示，可能缺少后续分页。"))
    if "【插图】" in text:
        findings.append(("warning", "image", "正文包含插图，纯文本仅保留占位与说明。"))
    if not findings and len(compact) < 100:
        findings.append(("warning", "short", f"正文仅 {len(compact)} 个非空白字符，请核对短章。"))
    return findings
