"""Import uploaded TXT bytes into the reader's separate, local-only book tables."""

from __future__ import annotations

import codecs
import hashlib
import re
import sqlite3
from contextlib import closing
from itertools import chain, islice
from pathlib import Path, PureWindowsPath


MAX_BYTES = 64 * 1024 * 1024
_MAX_PARAGRAPH = 600
_PAGE = 10_000
_BAD = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
_NUMBER = r"[\d零〇○一二三四五六七八九十百千万萬两兩廿卅壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]+"
_HEADING = re.compile(
    rf"(?:第\s*{_NUMBER}\s*[章回卷节節篇部集幕]|卷\s*{_NUMBER}|"
    rf"番外(?:篇)?(?:\s*{_NUMBER})?|序章|序言|前言|楔子|引子|序幕|序|"
    rf"终章|終章|尾声|尾聲|后记|後記|结语|結語|完结感言|"
    rf"chapter\s*(?:\d+|[ivxlcdm]+)\b|prologue\b|epilogue\b)",
    re.IGNORECASE,
)
_TITLE = re.compile(r"(?:书名|書名)\s*[:：]\s*(.{1,160})")
_BY = re.compile(r"作者(?:\s*[:：]\s*|\s+)(.{1,100})")
_COVER = re.compile(r"《([^》]{1,160})》(?:\s*" + _BY.pattern + r")?")


def _decode(data: bytes) -> str:
    try:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            text = data.decode("utf-16")
        elif data.startswith(codecs.BOM_UTF8):
            text = data.decode("utf-8-sig")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("gb18030")
    except UnicodeDecodeError as exc:
        raise ValueError("无法识别文本编码，请另存为 UTF-8 后导入。") from exc
    if _BAD.search(text) or data.startswith((b"%PDF-", b"PK\x03\x04", b"GIF87a", b"GIF89a")):
        raise ValueError("文件包含二进制数据，请选择纯文本 TXT。")
    return text


def _lines(text):
    # Iterating avoids allocating millions of strings at once for files with short lines.
    for match in re.finditer(r"[^\r\n\f\u2028\u2029]+", text):
        line = match[0].strip()
        if line:
            yield line


def _metadata(filename, lines):
    # The browser-provided filename is only a label. It never becomes a filesystem path.
    label = PureWindowsPath(filename).stem
    title = " ".join(_BAD.sub(" ", label).split())[:160] or "未命名"
    author = "佚名"
    head = list(islice(lines, 2))
    if head:
        if m := _COVER.fullmatch(head[0]):
            title = m[1].strip() or title
            author = m[2] or author
            head.pop(0)
        elif m := _TITLE.fullmatch(head[0]):
            title = m[1].strip().removeprefix("《").removesuffix("》") or title
            head.pop(0)
    if head and (m := _BY.fullmatch(head[0])):
        author = m[1]
        head.pop(0)
    return title, author.strip(), chain(head, lines)


def _heading(line: str) -> bool:
    if len(line) > 128:
        return False
    match = _HEADING.match(line)
    if not match:
        return False
    rest = line[match.end() :]
    if not rest or rest[0].isspace() or rest[0] in "：:-—、.．｜|（(【[":
        return True
    # Compact headings such as 第一章初见 are common. Ordinary sentences starting
    # with 第一部分 or 第一节课 should stay in the prose.
    return match[0][-1] in "章回卷" and not re.search(r"[，。；、,.;！？!?”」]", rest)


def _paragraphs(line):
    start = 0
    while len(line) - start > _MAX_PARAGRAPH:
        stop = start + _MAX_PARAGRAPH
        lower = start + _MAX_PARAGRAPH // 2
        cut = max(line.rfind(c, lower, stop) for c in "。！？；.!?;”」』，, ")
        end = cut + 1 if cut >= lower else stop
        paragraph = line[start:end].strip()
        if paragraph:
            yield paragraph
        start = end
    if last := line[start:].strip():
        yield last


def _chapters(lines):
    title = ""
    body = []
    length = part = 0
    for line in lines:
        if _heading(line):
            if body:
                heading = title or ("前言" if not part else "正文")
                yield _part_name(heading, part), "\n".join(body)
            elif title:
                # A volume title immediately followed by a chapter is navigation
                # information. Keep both labels without creating an empty chapter.
                if not part and len(title) + len(line) < 128:
                    title += " · " + line
                    continue
                yield "正文", title
            title, body, length, part = line, [], 0, 0
            continue
        for paragraph in _paragraphs(line):
            if length and length + len(paragraph) > _PAGE:
                yield _part_name(title or "正文", part), "\n".join(body)
                part += 1
                body, length = [], 0
            body.append(paragraph)
            length += len(paragraph)
    if body:
        yield _part_name(title or "正文", part), "\n".join(body)
    elif title:
        # Do not silently discard a final standalone heading or a one-line story.
        yield "正文", title


def _part_name(title, part):
    return f"{title}（续 {part}）" if part else title


def import_txt(home: Path, filename: str, data: bytes) -> dict:
    """Create one complete book, or return the original record on a repeated upload."""
    if not isinstance(filename, str) or not filename.lower().endswith(".txt"):
        raise ValueError("请选择扩展名为 .txt 的文件。")
    if not isinstance(data, bytes) or not data:
        raise ValueError("文件为空。")
    if len(data) > MAX_BYTES:
        raise ValueError("TXT 文件不能超过 64 MiB。")

    key = "txt-" + hashlib.sha256(data).hexdigest()
    title, author, lines = _metadata(filename, _lines(_decode(data)))
    with closing(sqlite3.connect(Path(home) / "reading.sqlite3", timeout=15)) as db, db:
        # Serialize concurrent imports of the same file. ReaderStore initializes the schema.
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT title,author,total FROM local_books WHERE id=?", (key,)).fetchone()
        if old:
            return dict(id=key, title=old[0], author=old[1], total=old[2], existing=True)
        db.execute(
            "INSERT INTO local_books(id,title,author,total) VALUES(?,?,?,?)", (key, title, author, 1)
        )
        total = 0
        for total, (chapter_title, body) in enumerate(_chapters(lines), 1):
            chars = len("".join(body.split()))
            db.execute(
                "INSERT INTO local_chapters(book_id,id,pos,title,body,chars) VALUES(?,?,?,?,?,?)",
                (key, str(total), total, chapter_title, body, chars),
            )
        if not total:
            raise ValueError("文件里没有可阅读的正文。")
        db.execute("UPDATE local_books SET total=? WHERE id=?", (total, key))
    return dict(id=key, title=title, author=author, total=total, existing=False)
