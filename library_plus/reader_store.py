"""Offline reader storage. The downloader database is only ever opened read-only."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS local_books(
    id TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL, total INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS local_chapters(
    book_id TEXT NOT NULL, id TEXT NOT NULL, pos INTEGER NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, chars INTEGER NOT NULL, PRIMARY KEY(book_id,id)
);
CREATE INDEX IF NOT EXISTS local_sequence ON local_chapters(book_id,pos);
CREATE TABLE IF NOT EXISTS reading_progress(
    book_id TEXT PRIMARY KEY, chapter TEXT NOT NULL, paragraph INTEGER NOT NULL,
    fraction REAL NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chapter_portion(
    book_id TEXT PRIMARY KEY, updated INTEGER NOT NULL, portion REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bookmarks(
    book_id TEXT NOT NULL, chapter TEXT NOT NULL, paragraph INTEGER NOT NULL,
    fraction REAL NOT NULL, excerpt TEXT NOT NULL, updated INTEGER NOT NULL,
    PRIMARY KEY(book_id,chapter,paragraph)
);
CREATE TABLE IF NOT EXISTS reader_settings(
    id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL
);
"""


@contextmanager
def _connect(path, *, write=False):
    # No connection crosses a request/thread boundary. Short snapshots make updates visible.
    mode = "rwc" if write else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        with db:
            if not write:
                db.execute("BEGIN")
            yield db


def _key(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("书号和章节 ID 必须是非空字符串")
    return value


def _snippet(text, start=0, size=0):
    width = max(76, size + 18)
    left = max(0, min(start - (width - size) // 2, len(text) - width))
    right = left + width
    return ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")


class ReaderStore:
    """Order by catalog position, but key reading state by stable, opaque IDs."""

    def __init__(self, home: Path):
        self.home = Path(home).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / "reading.sqlite3"
        self.library = self.home / "library.sqlite3"
        with _connect(self.path, write=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)

    @contextmanager
    def _source(self, book):
        local = _key(book).startswith("txt-")
        path = self.path if local else self.library
        if not path.is_file():
            raise LookupError("书库中没有这本书")
        with _connect(path) as db:
            sql = (
                "SELECT total FROM local_books WHERE id=?"
                if local
                else "SELECT total FROM books WHERE book_id=?"
            )
            row = db.execute(sql, (book,)).fetchone()
            if row is None:
                raise LookupError("书库中没有这本书")
            yield db, local, row["total"]

    def books(self) -> list[dict]:
        with _connect(self.path) as db:
            recent = {
                r["book_id"]: r
                for r in db.execute(
                    "SELECT * FROM reading_progress LEFT JOIN chapter_portion USING(book_id,updated)"
                )
            }
        result = []
        for path, sql, check in (
            (
                self.library,
                """SELECT b.book_id AS id,b.title,b.author,b.total,
                (SELECT sum(t.chars) FROM catalog c JOIN bodies t USING(sha)
                 WHERE c.book_id=b.book_id) AS chars FROM books b""",
                "SELECT title,body,pos FROM catalog JOIN bodies USING(sha) WHERE book_id=? AND id=?",
            ),
            (
                self.path,
                """SELECT b.id,b.title,b.author,b.total,
                (SELECT sum(c.chars) FROM local_chapters c WHERE c.book_id=b.id) AS chars
                FROM local_books b""",
                "SELECT title,body,pos FROM local_chapters WHERE book_id=? AND id=?",
            ),
        ):
            if not path.is_file():
                continue
            with _connect(path) as db:
                for row in db.execute(sql):
                    item = dict(row, progress=None)
                    pos = recent.get(row["id"])
                    if pos is not None:
                        current = db.execute(check, (row["id"], pos["chapter"])).fetchone()
                        # A refresh may have withdrawn or shortened the old chapter.
                        if current is not None:
                            item["lastTitle"] = current["title"]
                            item["lastPos"] = current["pos"]
                            item["lastLines"] = current["body"].count("\n") + 1
                            item["portion"] = pos["portion"]
                            item["progress"] = dict(
                                chapter=pos["chapter"],
                                paragraph=min(pos["paragraph"], current["body"].count("\n")),
                                fraction=pos["fraction"],
                                updated=pos["updated"],
                            )
                    result.append(item)
        result.sort(key=lambda r: (-(r["progress"] or {}).get("updated", 0), r["title"], r["id"]))
        return result

    def remove_import(self, book: str):
        """Remove an imported copy only. The original file path is never stored."""
        if not _key(book).startswith("txt-"):
            raise ValueError("只能移除从 TXT 导入的副本")
        with _connect(self.path, write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("DELETE FROM local_books WHERE id=?", (book,)).rowcount:
                raise LookupError("这本书已不在书架中")
            db.execute("DELETE FROM local_chapters WHERE book_id=?", (book,))
            db.execute("DELETE FROM bookmarks WHERE book_id=?", (book,))
            db.execute("DELETE FROM reading_progress WHERE book_id=?", (book,))
            db.execute("DELETE FROM chapter_portion WHERE book_id=?", (book,))

    def catalog(self, book: str) -> list[dict]:
        with self._source(book) as (db, local, _):
            table = "local_chapters" if local else "catalog"
            return [
                dict(row)
                for row in db.execute(
                    f"SELECT id,title,pos FROM {table} WHERE book_id=? ORDER BY pos", (book,)
                )
            ]

    def chapter(self, book: str, chapter: str) -> dict:
        with self._source(book) as (db, local, total):
            table = "local_chapters" if local else "catalog JOIN bodies USING(sha)"
            row = db.execute(
                f"SELECT id,title,pos,body,chars FROM {table} WHERE book_id=? AND id=?",
                (book, _key(chapter)),
            ).fetchone()
            if row is None:
                raise LookupError("章节已不存在，请重新打开目录")
            return dict(row, total=total)

    def _anchor(self, book, chapter, paragraph, fraction, *, removing=False):
        if type(paragraph) is not int or not 0 <= paragraph < 2**63:
            raise ValueError("段落序号无效")
        if type(fraction) not in (int, float) or not 0 <= fraction <= 1 or not math.isfinite(fraction):
            raise ValueError("段内进度无效")
        lines = self.chapter(book, chapter)["body"].split("\n")
        if paragraph >= len(lines):
            # A revised chapter may be shorter. Keep the original bookmark and
            # excerpt until the reader explicitly removes it.
            if removing:
                with _connect(self.path) as db:
                    if db.execute(
                        "SELECT 1 FROM bookmarks WHERE book_id=? AND chapter=? AND paragraph=?",
                        (book, chapter, paragraph),
                    ).fetchone():
                        return ""
            raise ValueError("段落超出章节范围")
        return lines[paragraph]

    def progress(self, book: str, chapter: str, paragraph: int, fraction: float, portion=None) -> dict:
        self._anchor(book, chapter, paragraph, fraction)
        if portion is not None and (type(portion) not in (float, int) or not 0 <= portion <= 1):
            raise ValueError("章内进度无效")
        with _connect(self.path, write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT coalesce(max(updated),0) FROM reading_progress").fetchone()[0]
            stamp = max(time.time_ns() // 1_000_000, previous + 1)
            db.execute(
                """INSERT INTO reading_progress VALUES (?,?,?,?,?)
                ON CONFLICT(book_id) DO UPDATE SET chapter=excluded.chapter,
                paragraph=excluded.paragraph,fraction=excluded.fraction,updated=excluded.updated""",
                (book, chapter, paragraph, fraction, stamp),
            )
            if portion is not None:
                db.execute(
                    "INSERT OR REPLACE INTO chapter_portion VALUES(?,?,?)", (book, stamp, portion)
                )
        return dict(chapter=chapter, paragraph=paragraph, fraction=float(fraction), updated=stamp)

    def marks(self, book: str) -> list[dict]:
        positions = {c["id"]: c for c in self.catalog(book)}
        with _connect(self.path) as db:
            rows = db.execute(
                "SELECT chapter,paragraph,fraction,excerpt,updated FROM bookmarks WHERE book_id=?",
                (book,),
            )
            result = []
            for row in rows:
                current = positions.get(row["chapter"])
                if current is not None:
                    result.append(dict(row, title=current["title"], pos=current["pos"]))
        return sorted(result, key=lambda mark: (mark["pos"], mark["paragraph"]))

    def mark(
        self, book: str, chapter: str, paragraph: int, fraction: float, enabled: bool
    ) -> list[dict]:
        if type(enabled) is not bool:
            raise ValueError("书签状态无效")
        line = self._anchor(book, chapter, paragraph, fraction, removing=not enabled)
        with _connect(self.path, write=True) as db:
            if enabled:
                db.execute(
                    """INSERT INTO bookmarks VALUES(?,?,?,?,?,?)
                           ON CONFLICT(book_id,chapter,paragraph) DO NOTHING""",
                    (book, chapter, paragraph, fraction, _snippet(line), time.time_ns() // 1_000_000),
                )
            else:
                db.execute(
                    "DELETE FROM bookmarks WHERE book_id=? AND chapter=? AND paragraph=?",
                    (book, chapter, paragraph),
                )
        return self.marks(book)

    def settings(self) -> dict:
        with _connect(self.path) as db:
            row = db.execute("SELECT data FROM reader_settings WHERE id=1").fetchone()
            return json.loads(row[0]) if row else {}

    def save_settings(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise ValueError("阅读设置必须为对象")
        try:
            serialized = json.dumps(data, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise ValueError("阅读设置必须为有效 JSON") from exc
        with _connect(self.path, write=True) as db:
            db.execute("INSERT OR REPLACE INTO reader_settings(id,data) VALUES(1,?)", (serialized,))
        return json.loads(serialized)

    def search(self, book: str, query: str, limit: int = 80) -> list[dict]:
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 256:
            raise ValueError("请输入 1 到 256 字的搜索内容")
        if type(limit) is not int or limit <= 0:
            raise ValueError("结果上限无效")
        needle = query.strip().casefold()
        found = []
        with self._source(book) as (db, local, _):
            table = "local_chapters" if local else "catalog JOIN bodies USING(sha)"
            for row in db.execute(
                f"SELECT id,title,pos,body FROM {table} WHERE book_id=? ORDER BY pos", (book,)
            ):
                body = row["body"]
                if needle not in body.casefold():
                    continue
                for index, line in enumerate(body.split("\n")):
                    start = line.casefold().find(needle)
                    if start >= 0:
                        found.append(
                            dict(
                                chapter=row["id"],
                                title=row["title"],
                                pos=row["pos"],
                                paragraph=index,
                                excerpt=_snippet(line, start, len(needle)),
                            )
                        )
                        if len(found) >= min(80, limit):
                            return found
        return found
