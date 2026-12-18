"""Read the v2.5.2 cache; publish a checked TXT without overwriting prior versions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .quality import clean_text, fingerprint
from .store import ValidationError


def read_json(path):
    return Path(path).read_text(encoding="utf-8-sig")


def from_cache(directory, book):
    """status.json is a snapshot, not a reliable source of ordering. Use a separate TOC."""
    root = Path(directory)
    status, journal = root / "status.json", root / "downloaded_chapters.jsonl"
    records = {}
    if status.exists():
        try:
            data = json.loads(read_json(status))
        except json.JSONDecodeError:
            if not journal.exists():
                raise
        else:
            if str(data.get("book_id")) != book["book_id"]:
                raise ValueError("缓存书号与目录不符")
            for key, pair in data["downloaded"].items():
                if isinstance(pair, list) and len(pair) == 2 and pair[1]:
                    records[key] = tuple(pair)
    if journal.exists():
        with journal.open("rb") as source:
            for n, raw in enumerate(source, 1):
                # After a power outage ignore only a truncated last line.
                try:
                    row = json.loads(raw)
                except (ValueError, UnicodeError):
                    if not raw.endswith(b"\n"):
                        break
                    raise ValueError(f"原版缓存第 {n} 行损坏") from None
                records[str(row["id"])] = (row["title"], row["content"])
    if not records:
        raise ValueError("缓存目录中没有可导入的正文")

    def provider(ranges):
        for first, last in ranges:
            for entry in book["chapters"][first - 1 : last]:
                key = entry["id"]
                if key in records:
                    title, body = records[key]
                    yield dict(id=key, title=title, content=body)

    return provider


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        tmp.write(buf)
    try:
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def _render(lib, bid, audit):
    yield f"《{clean_text(audit['title'])}》\n作者　{clean_text(audit['author'])}"
    for row in lib.rows(bid):
        yield clean_text(row["title"]) + "\n\n　　" + row["body"].replace("\n", "\n　　")


def export(lib, bid, directory, *, audit=None, check_only=False):
    root = Path(directory)
    audit = audit or lib.audit(bid)
    if not audit["ok"]:
        raise ValidationError(audit["problems"])
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean_text(audit["title"])).strip(" .")[:64]
    prefix = f"{title or '书籍'}（{bid}）"
    stamp = hashlib.sha256()

    # One consistent render for both writing and independent on-disk verification.
    def blocks():
        for i, section in enumerate(_render(lib, bid, audit)):
            part = ("\ufeff" if i == 0 else "\n\n\n") + section
            yield part.replace("\n", "\r\n").encode("utf-8")
        yield b"\r\n"

    for chunk in blocks():
        stamp.update(chunk)
    filename = f"{prefix}·简体·{audit['total']}项·{stamp.hexdigest()[:12]}.txt"
    target = root / filename
    result = dict(file=str(target), sha256=stamp.hexdigest(), written=False)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() == stamp.hexdigest():
            return result
        raise ValueError(f"已有 TXT 字节校验失败，请先将该文件移走再导出。{target}")
    if check_only:
        raise ValueError(f"尚未导出当前版本。{target}")
    root.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as file:
            tmp = Path(file.name)
            for block in blocks():
                file.write(block)
            file.flush()
            os.fsync(file.fileno())
        data = tmp.read_bytes()
        if hashlib.sha256(data).hexdigest() != result["sha256"]:
            raise ValueError("临时文件写入校验失败")
        sections = data.decode("utf-8-sig").replace("\r\n", "\n").rstrip("\n").split("\n\n\n")
        if len(sections) != audit["total"] + 1:
            raise ValueError("TXT 条目数不一致")
        for row, section in zip(lib.rows(bid), sections[1:], strict=True):
            heading, sep, body = section.partition("\n\n")
            if not sep or heading != clean_text(row["title"]) or fingerprint(body) != row["digest"]:
                raise ValueError(f"回读校验失败，章节 {row['id']}")
        tmp.replace(target)
        result["written"] = True
        return result
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
