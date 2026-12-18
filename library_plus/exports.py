"""Export a verified, immutable snapshot without changing the source book or edition."""

from __future__ import annotations

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import audio
from .quality import clean_text
from .reader_store import _connect
from .store import Library, ValidationError

_FORMATS = {"txt", "chapters", "epub", "pdf", "wav", "mp3"}
_AUDIO = {"wav", "mp3"}
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICE = re.compile(r"^(?:CON|PRN|AUX|NUL|(?:LPT|COM)[0-9¹²³])(?:\.|$)", re.I)


def _filename(text, limit=48):
    name = _BAD.sub("_", text).strip(" .")[:limit].rstrip(" .") or "未命名"
    return "_" + name if _DEVICE.match(name) else name


def _publish(draft, folder, name, suffix=""):
    """Publish on the same volume. A concurrent or repeat export must not overwrite anything."""
    for attempt in range(1, 10001):
        extra = "" if attempt == 1 else f" ({attempt})"
        target = folder / f"{name}{extra}{suffix}"
        if target.exists() or target.is_symlink():
            continue
        try:
            if os.name == "nt" or draft.is_dir():
                draft.rename(target)
            else:
                os.link(draft, target)
                draft.unlink()
            return target
        except FileExistsError:
            continue
    raise FileExistsError("同名文件过多，请选择其他书名。")


def _snapshot(home, book, checkpoint):
    # Finish the snapshot before rendering. Long audio jobs must not pin the SQLite WAL.
    if book.startswith("txt-"):
        database = home / "reading.sqlite3"
        if not database.is_file():
            raise ValueError("本地书库不存在。")
        with _connect(database) as db:
            meta = db.execute("SELECT * FROM local_books WHERE id=?", (book,)).fetchone()
            if not meta:
                raise ValueError("找不到本地导入的书籍。")
            chapters = []
            query = "SELECT * FROM local_chapters WHERE book_id=? ORDER BY pos"
            for pos, row in enumerate(db.execute(query, (book,)), 1):
                checkpoint()
                if (
                    row["pos"] != pos
                    or not row["title"].strip()
                    or not row["body"].strip()
                    or len("".join(row["body"].split())) != row["chars"]
                ):
                    raise ValueError(f"本地目录第 {pos} 项校验失败。")
                chapters.append(dict(row))
            if not chapters or len(chapters) != meta["total"]:
                raise ValueError("本地书籍的章节数量不符。")
    else:
        database = home / "library.sqlite3"
        if not database.is_file():
            raise ValueError("下载书库不存在。")
        with Library(database) as library:
            library.db.execute("BEGIN")
            meta = library.audit(book)
            if not meta["ok"]:
                raise ValidationError(meta["problems"])
            chapters = []
            for row in library.rows(book):
                checkpoint()
                chapters.append(dict(row, title=clean_text(row["title"])))
        return clean_text(meta["title"]), clean_text(meta["author"]), chapters
    return meta["title"], meta["author"], chapters


def _text(chapter):
    return chapter["title"] + "\n\n　　" + chapter["body"].replace("\n", "\n　　")


def _chapter_name(row, width):
    return f"{row['pos']:0{width}}_{_filename(row['title'], 46)}"


def generate(
    home: Path,
    book: str,
    folder: Path,
    name: str,
    formats: list[str],
    events,
    *,
    start=1,
    end=None,
    voice="",
    rate=0,
    volume=100,
    comments=False,
    comment_limit=5,
    pictures=True,
) -> list[Path]:
    """Write one file or directory per format. Only audio respects the 1-based range."""
    if not isinstance(formats, list) or not formats or any(f not in _FORMATS for f in formats):
        raise ValueError("请选择支持的导出格式。")
    if not isinstance(name, str) or any(ord(ch) < 32 for ch in name):
        raise ValueError("导出书名含有控制字符。")
    if comments and (type(comment_limit) is not int or not 1 <= comment_limit <= 100):
        raise ValueError("每段评论数应在 1 到 100 之间。")
    events.checkpoint()
    home = Path(home).resolve()
    formats = list(dict.fromkeys(formats))
    original, author, chapters = _snapshot(home, book, events.checkpoint)
    name = name.strip() or original
    stem = _filename(name)
    count = len(chapters)
    end = count if end is None else end
    if _AUDIO.intersection(formats):
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= count:
            raise ValueError(f"有声书范围须为目录第 1 到 {count} 项，起点不能超过终点。")
        audio._settings(rate, volume)
    width = max(4, len(str(count)))
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    total = sum(end - start + 1 if f in _AUDIO else count for f in formats)
    current = 0
    events.progress(0, total)

    def rows(kind):
        nonlocal current
        selected = chapters[start - 1 : end] if kind in _AUDIO else chapters
        for row in selected:
            events.checkpoint()
            yield row
            current += 1
            events.progress(current, total)

    outputs = []
    for kind in formats:
        events.checkpoint()
        if kind in _AUDIO:
            with audio.audiobook(
                folder, stem, book, kind, voice, rate, volume, events.checkpoint, _publish
            ) as (path, write):
                for row in rows(kind):
                    write(row, _chapter_name(row, width))
            outputs.append(path)
            continue
        with TemporaryDirectory(dir=folder) as stage:
            draft = Path(stage) / "book"
            if kind == "chapters":
                draft.mkdir()
                for row in rows(kind):
                    target = draft / (_chapter_name(row, width) + ".txt")
                    target.write_text(_text(row) + "\n", encoding="utf-8-sig", newline="\r\n")
            elif kind == "txt":
                with draft.open("w", encoding="utf-8-sig", newline="\r\n") as out:
                    out.write(f"《{name}》\n作者　{author}")
                    for row in rows(kind):
                        out.write("\n\n\n" + _text(row))
                    out.write("\n")
            else:
                from .book_formats import epub, pdf

                render = epub if kind == "epub" else pdf
                render(
                    draft,
                    home,
                    book,
                    name,
                    author,
                    rows(kind),
                    pictures,
                    comment_limit if comments and kind == "epub" else 0,
                )
            events.checkpoint()
            if kind == "chapters":
                outputs.append(_publish(draft, folder, stem + "·分章"))
            else:
                outputs.append(_publish(draft, folder, stem, "." + kind))
    return outputs
