"""A single SQLite library. A draft never replaces the active edition until it is complete."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .quality import chapter_title_key, clean_text, fingerprint, issues, mark_rare_glyphs

SCHEMA = """
CREATE TABLE IF NOT EXISTS books(
 book_id TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL,
 total INTEGER NOT NULL, signature TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bodies(
 sha TEXT PRIMARY KEY, digest TEXT NOT NULL, chars INTEGER NOT NULL,
 body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog(
 book_id TEXT NOT NULL REFERENCES books(book_id), id TEXT NOT NULL,
 pos INTEGER NOT NULL CHECK(pos>0), title TEXT NOT NULL, version TEXT NOT NULL,
 sha TEXT NOT NULL REFERENCES bodies(sha), PRIMARY KEY(book_id,id)
);
CREATE INDEX IF NOT EXISTS sequence ON catalog(book_id,pos);
CREATE INDEX IF NOT EXISTS active_body ON catalog(sha);
CREATE TABLE IF NOT EXISTS drafts(
 book_id TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
 version TEXT NOT NULL, sha TEXT NOT NULL REFERENCES bodies(sha),
 PRIMARY KEY(book_id,id)
);
CREATE INDEX IF NOT EXISTS draft_body ON drafts(sha);
"""

RECHECK_SCHEMA = """
CREATE TABLE IF NOT EXISTS recent_checks(
 book_id TEXT NOT NULL, id TEXT NOT NULL, sha TEXT NOT NULL, checked_at INTEGER NOT NULL,
 PRIMARY KEY(book_id,id)
);
PRAGMA user_version=2;
"""


def checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(data):
    def field(d, k):
        v = d.get(k) if isinstance(d, dict) else None
        if not isinstance(v, str) or not v.strip() or any(ord(c) < 32 for c in v):
            raise ValueError(f"目录字段 {k} 缺失或包含控制字符")
        return v.strip()

    book = {k: field(data, k) for k in ("book_id", "title", "author")}
    if not isinstance(data.get("chapters"), list) or not data["chapters"]:
        raise ValueError("目录为空")
    seen, entries = set(), []
    for c in data["chapters"]:
        key = field(c, "id")
        if key in seen:
            raise ValueError(f"目录出现重复章节 ID {key}")
        seen.add(key)
        entries.append(dict(id=key, title=field(c, "title"), version=str(c.get("version") or "")))
    book["chapters"] = entries
    return book


def signature(book):
    return checksum(json.dumps(book, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def intervals(indices, size=240):
    """Turn selected 1-based ordinals into disjoint, bounded, inclusive ranges."""
    if size < 1:
        raise ValueError("分段上限必须为正数")
    result = []
    for i in sorted(set(indices)):
        if result and i == result[-1][1] + 1 and i - result[-1][0] < size:
            result[-1] = (result[-1][0], i)
        else:
            result.append((i, i))
    return result


@dataclass
class Plan:
    book: dict
    old: dict
    chosen: dict
    fetch: dict
    stats: dict

    @property
    def ranges(self):
        return intervals(self.fetch.values())


class ValidationError(ValueError):
    def __init__(self, problems):
        self.problems = problems
        super().__init__("；".join(f"{p['id']} {p['message']}" for p in problems[:4]))


def problem(key, code, msg, severity="error"):
    return dict(id=key, code=code, message=msg, severity=severity)


def check_row(key, row):
    if row["body"] is None:
        return [problem(key, "missing", "缺少正文")]
    text = row["body"]
    result = [problem(key, c, m, s) for s, c, m in issues(text)]
    if (
        checksum(text) != row["sha"]
        or fingerprint(text) != row["digest"]
        or len("".join(text.split())) != row["chars"]
    ):
        result.append(problem(key, "digest", "正文与校验记录不符"))
    return result


class Library:
    def __init__(self, file):
        path = Path(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            self.db.close()
            raise ValueError(f"未支持的数据库版本 {version}")
        if not version:
            self.db.executescript(SCHEMA)
        if version < 2:
            self.db.executescript(RECHECK_SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def books(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM books ORDER BY updated DESC,book_id")]

    def has_cache(self, bid):
        return (
            self.db.execute(
                "SELECT 1 FROM books WHERE book_id=? UNION ALL "
                "SELECT 1 FROM drafts WHERE book_id=? LIMIT 1",
                (bid, bid),
            ).fetchone()
            is not None
        )

    def _cached(self, table, bid):
        if table not in ("catalog", "drafts"):
            raise ValueError(table)
        sql = (
            f"SELECT c.*,b.body,b.digest,b.chars FROM {table} c "
            "LEFT JOIN bodies b ON c.sha=b.sha WHERE c.book_id=?"
        )
        for row in self.db.execute(sql, (bid,)):
            yield row

    def plan(self, data, *, recent=0, force=False):
        if recent is not None and recent < 0:
            raise ValueError("复核条数不能为负")
        book = normalize(data)
        bid, entries = book["book_id"], book["chapters"]
        # None selects the automatic policy. Explicit --recent N always rechecks N.
        checked = {}
        auto = recent is None
        if recent is None:
            recent = 3
            now = int(time.time())
            checked = dict(
                self.db.execute(
                    "SELECT id,sha FROM recent_checks WHERE book_id=? AND checked_at>? AND checked_at<=?",
                    (bid, now - 86400, now),
                )
            )
        previous = self.db.execute("SELECT author FROM books WHERE book_id=?", (bid,)).fetchone()
        if previous and previous[0] != book["author"]:
            raise ValueError("作者与原书不一致，已保留当前版本")
        old, draft, chosen, fetch = {}, {}, {}, {}
        for table, target in (("catalog", old), ("drafts", draft)):
            for r in self._cached(table, bid):
                # Retain metadata only. Detect post-import edits and damaged disk caches.
                valid = (
                    r["body"] is not None
                    and checksum(r["body"]) == r["sha"]
                    and fingerprint(r["body"]) == r["digest"]
                    and len("".join(r["body"].split())) == r["chars"]
                )
                target[r["id"]] = (
                    r["title"],
                    r["version"],
                    r["sha"] if valid else None,
                    r["pos"] if table == "catalog" else None,
                )
        stats = dict(
            total=len(entries),
            new=0,
            renamed=0,
            revised=0,
            damaged=0,
            moved=0,
            removed=0,
            resumed=0,
            reused=0,
            inspected=0,
        )
        stats["removed"] = len(old.keys() - {c["id"] for c in entries})
        for pos, c in enumerate(entries, 1):
            key, meta = c["id"], (c["title"], c["version"])
            live, saved = old.get(key), draft.get(key)
            if live:
                stats["moved"] += live[3] != pos
                stats["renamed"] += live[0] != meta[0]
                stats["revised"] += live[1] != meta[1]
                stats["damaged"] += live[2] is None
            else:
                stats["new"] += 1
            if (
                not force
                and saved
                and saved[:2] == meta
                and saved[2]
                and (auto or pos <= len(entries) - recent)
            ):
                chosen[key] = saved[2]
                stats["resumed"] += 1
            elif (
                not force
                and live
                and live[:2] == meta
                and live[2]
                and (pos <= len(entries) - recent or checked.get(key) == live[2])
            ):
                chosen[key] = live[2]
                stats["reused"] += 1
            else:
                fetch[key] = pos
                stats["inspected"] += bool(live and live[:2] == meta and live[2])
        stats["requested"] = len(fetch)
        return Plan(book, old, chosen, fetch, stats)

    def _stage(self, bid, batch):
        # Commit periodically, independent of the later publication transaction.
        with self.db:
            self.db.executemany(
                """
                INSERT INTO bodies(sha,digest,chars,body) VALUES(?,?,?,?)
                ON CONFLICT(sha) DO UPDATE SET body=excluded.body,digest=excluded.digest,
                chars=excluded.chars WHERE body<>excluded.body OR digest<>excluded.digest
                OR chars<>excluded.chars""",
                (item[0] for item in batch),
            )
            self.db.executemany(
                """
                INSERT INTO drafts(book_id,id,title,version,sha) VALUES(?,?,?,?,?)
                ON CONFLICT(book_id,id) DO UPDATE SET title=excluded.title,
                version=excluded.version,sha=excluded.sha""",
                ((bid, r["id"], r["title"], r["version"], payload[0]) for payload, r in batch),
            )

    def sync(
        self, plan, provider, *, accept_removed=False, batch_size=32, mark_private=False, online=False
    ):
        """Provider accepts a list of ranges, yields {id,title,content} records in any order."""
        bid, entries = plan.book["book_id"], plan.book["chapters"]
        if plan.stats["removed"] and not accept_removed:
            raise ValueError(
                f"新目录少了 {plan.stats['removed']} 个旧 ID，当前书库未改动。"
                "核实目录后可加 --accept-removed"
            )
        selected = dict(plan.chosen)
        batch, errors, seen = [], [], set()
        source = iter(provider(plan.ranges)) if plan.fetch else iter(())
        try:
            for item in source:
                key = str(item["id"])
                if key not in plan.fetch or key in seen:
                    raise ValueError(f"下载返回重复或非预期 ID {key}")
                seen.add(key)
                entry = entries[plan.fetch[key] - 1]
                title = item.get("title")
                if not isinstance(title, str) or chapter_title_key(title) != chapter_title_key(entry["title"]):
                    errors.append(problem(key, "title", "下载时标题发生变化，请刷新目录"))
                    continue
                raw = item.get("content")
                body = clean_text(raw) if isinstance(raw, str) else ""
                if mark_private:
                    body = mark_rare_glyphs(body)
                bad = [problem(key, code, msg) for level, code, msg in issues(body) if level == "error"]
                if bad:
                    errors.extend(bad)
                    continue
                sha = checksum(body)
                selected[key] = sha
                batch.append(((sha, fingerprint(body), len("".join(body.split())), body), entry))
                if len(batch) >= batch_size:
                    self._stage(bid, batch)
                    batch.clear()
        finally:
            if hasattr(source, "close"):
                source.close()
            if batch:
                self._stage(bid, batch)
        errors.extend(problem(k, "missing", "未收到正文") for k in plan.fetch if k not in seen)
        if errors:
            raise ValidationError(errors)
        try:
            return self._publish(plan, selected, online)
        except ValidationError as exc:
            # A bad pair must not get chosen from the failed draft indefinitely.
            retry = {key for item in exc.problems for key in (item["id"], item.get("other_id")) if key}
            with self.db:
                self.db.executemany(
                    "DELETE FROM drafts WHERE book_id=? AND id=?", ((bid, key) for key in retry)
                )
            raise

    def _publish(self, plan, selected, online):
        book, stats = plan.book, plan.stats.copy()
        bid = book["book_id"]
        stats["body_changes"] = sum(
            k in plan.old and plan.old[k][2] != sha for k, sha in selected.items()
        )
        stamp = signature(book)
        rows = [
            (bid, c["id"], pos, c["title"], c["version"], selected[c["id"]])
            for pos, c in enumerate(book["chapters"], 1)
        ]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.db.execute("SELECT signature FROM books WHERE book_id=?", (bid,)).fetchone()
            changed = (
                not current
                or current[0] != stamp
                or any(
                    stats[key]
                    for key in ("body_changes", "new", "removed", "moved", "renamed", "revised")
                )
            )
            stats["changed"] = bool(changed)
            if changed:
                self.db.execute(
                    """
                    INSERT INTO books VALUES(?,?,?,?,?,datetime('now'))
                    ON CONFLICT(book_id) DO UPDATE SET title=excluded.title,
                    author=excluded.author,total=excluded.total,signature=excluded.signature,
                    updated=excluded.updated""",
                    (bid, book["title"], book["author"], len(rows), stamp),
                )
                self.db.executemany(
                    "DELETE FROM catalog WHERE book_id=? AND id=?",
                    ((bid, k) for k in plan.old.keys() - selected.keys()),
                )
                self.db.executemany(
                    """
                    INSERT INTO catalog VALUES(?,?,?,?,?,?)
                    ON CONFLICT(book_id,id) DO UPDATE SET pos=excluded.pos,title=excluded.title,
                    version=excluded.version,sha=excluded.sha WHERE pos<>excluded.pos OR
                    title<>excluded.title OR version<>excluded.version OR sha<>excluded.sha""",
                    rows,
                )
            audit = self.audit(bid)
            errors = [x for x in audit["problems"] if x["severity"] == "error"]
            if errors:
                raise ValidationError(errors)
            self.db.execute("DELETE FROM drafts WHERE book_id=?", (bid,))
            if online and plan.fetch:
                # Update these timestamps only on successful, verified online results.
                now = int(time.time())
                self.db.execute(
                    "DELETE FROM recent_checks WHERE book_id=? AND checked_at<=?", (bid, now - 86400)
                )
                self.db.executemany(
                    """
                    INSERT OR REPLACE INTO recent_checks VALUES(?,?,?,?)""",
                    (
                        (bid, c["id"], selected[c["id"]], now)
                        for c in book["chapters"][-3:]
                        if c["id"] in plan.fetch
                    ),
                )
            if changed:
                self.db.execute(
                    """DELETE FROM bodies WHERE
                    NOT EXISTS(SELECT 1 FROM catalog c WHERE c.sha=bodies.sha) AND
                    NOT EXISTS(SELECT 1 FROM drafts d WHERE d.sha=bodies.sha)"""
                )
        return dict(stats=stats, audit=audit)

    def rows(self, bid):
        return self.db.execute(
            """SELECT c.*,b.body,b.digest,b.chars FROM catalog c
              LEFT JOIN bodies b ON b.sha=c.sha WHERE c.book_id=? ORDER BY c.pos""",
            (bid,),
        )

    def audit(self, bid):
        book = self.db.execute("SELECT * FROM books WHERE book_id=?", (bid,)).fetchone()
        if not book:
            raise ValueError(f"书库中没有 {bid}")
        findings, toc, distinct, total_chars = [], [], {}, 0
        for pos, row in enumerate(self.rows(bid), 1):
            key = row["id"]
            toc.append({k: row[k] for k in ("id", "title", "version")})
            if row["pos"] != pos:
                findings.append(problem(key, "order", "目录位置不连续"))
            findings.extend(check_row(key, row))
            digest = row["digest"]
            if digest and digest in distinct:
                findings.append(
                    dict(
                        problem(key, "duplicate", f"正文与章节 {distinct[digest]} 一致"),
                        other_id=distinct[digest],
                    )
                )
            distinct[digest] = key
            total_chars += row["chars"] or 0
        public = dict(book_id=bid, title=book["title"], author=book["author"], chapters=toc)
        if len(toc) != book["total"] or signature(public) != book["signature"]:
            findings.append(problem(bid, "catalog", "目录数量、顺序或元数据与上次入库记录不符"))
        return dict(
            book_id=bid,
            title=book["title"],
            author=book["author"],
            total=len(toc),
            characters=total_chars,
            problems=findings,
            ok=not any(p["severity"] == "error" for p in findings),
        )
