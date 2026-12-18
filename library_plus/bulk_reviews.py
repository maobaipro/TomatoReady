"""Fetch text-only Tomato reviews into the same offline files used by the reader."""

from __future__ import annotations

import hashlib
import http.client
import math
import sqlite3
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import discovery, engine, media, preferences
from .files import write_json


_BATCH = 4
_FAILURES = (OSError, RuntimeError, ValueError, http.client.HTTPException, KeyError, TypeError)


@dataclass(frozen=True)
class _Chapter:
    id: str
    pos: int
    title: str
    digest: str
    paragraphs: int


def _selection(home, bid, start, end):
    discovery._number(bid)
    file = Path(home).resolve() / "library.sqlite3"
    if not file.is_file():
        raise ValueError("请先下载这本书")
    uri = file.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        book = db.execute("SELECT total FROM books WHERE book_id=?", (bid,)).fetchone()
        if not book:
            raise ValueError("请先下载这本书")
        if end is None:
            end = book[0]
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= book[0]:
            raise ValueError("请选择有效的目录起止序号")
        rows = db.execute(
            """SELECT c.id,c.pos,c.title,c.sha,b.body FROM catalog c JOIN bodies b USING(sha)
               WHERE c.book_id=? AND c.pos BETWEEN ? AND ? ORDER BY c.pos""",
            (bid, start, end),
        )
        chapters = []
        for cid, pos, title, digest, body in rows:
            if (
                pos != start + len(chapters)
                or hashlib.sha256(body.encode("utf8")).hexdigest() != digest
            ):
                raise ValueError("本地目录或正文已变化，请先校验此书")
            chapters.append(
                _Chapter(discovery._number(cid), pos, title, digest, body.count("\n") + 1)
            )
        if len(chapters) != end - start + 1:
            raise ValueError("本地目录不完整，请先更新此书")
    return chapters


def _cached(folder, chapter, limit, since=None):
    directory = folder / chapter.id
    if not directory.is_dir() or directory.resolve() != directory:
        return False
    data = media._read(directory / "comments.json")
    return (
        media.review_ready(data, chapter.digest, limit)
        and (since is None or data["updated"] >= since)
        and all(len(key) <= 10 and int(key) < chapter.paragraphs for key in data["items"])
    )


def coverage(home: Path, bid: str, *, start=1, end=None) -> dict:
    chapters = _selection(home, bid, start, end)
    folder = media._folder(home, bid)
    limit = preferences.load(home)["commentLimit"]
    return dict(total=len(chapters), ready=sum(_cached(folder, ch, limit) for ch in chapters))


def _save(home, bid, chapter, raw, reviews, prefs, events):
    """Only publish an atomic file after matching the cache, journal and local edition."""
    if (
        reviews.get("book_id") != bid
        or reviews.get("chapter_id") != chapter.id
        or not isinstance(reviews.get("paras"), dict)
        or type(reviews.get("top_n")) is not int
        or reviews["top_n"] < prefs["commentLimit"]
    ):
        raise ValueError("段评与所选章节或数量不符")
    folder = media._folder(home, bid, chapter.id)
    path = folder / "comments.json"
    pos, title, body = media._chapter(home, bid, chapter.id)
    if pos != chapter.pos or title != chapter.title:
        raise ValueError("目录已变化，请重新检查此书")
    _, result = media._review_data(raw, reviews, body, prefs)
    if result["digest"] != chapter.digest:
        raise ValueError("本地正文已更新")
    with media._lock(folder):
        events.checkpoint()
        previous = media._read(path)
        old = previous.get("digest") == chapter.digest and previous.get("items")
        if old and (not result["complete"] or not result["items"]):
            raise ValueError("本次返回不完整，已保留原有段评")
        if result["items"] or result["complete"]:
            write_json(path, result)
    if not result["complete"]:
        raise ValueError("部分段评没有返回正文")
    return "saved" if result["items"] else "empty"


def _batch(home, bid, events, batch, prefs, root, api, record):
    """Poll native atomic files independently of native EPUB finalization."""
    start, end = batch[0].pos, batch[-1].pos
    path = root / f"reviews-{start}"
    engine._configure(api, path, illustrated=prefs)
    media._enable_reviews(api, prefs, workers=min(2, len(batch)))
    expected = {ch.id: ch.title for ch in batch}
    bodies = {}
    finished = set()

    def publish():
        for chapter in batch:
            cid = chapter.id
            if cid in finished or cid not in bodies:
                continue
            cache = path / bid / "segment_comments" / (cid + ".json")
            if not cache.is_file():
                continue
            events.checkpoint()
            try:
                outcome = _save(home, bid, chapter, bodies[cid], media._read(cache), prefs, events)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                outcome = "failed"
            finished.add(cid)
            record(chapter, outcome)
        return len(finished)

    # A busy 200-paragraph chapter may not change any engine counters for many minutes.
    idle_limit = max(900, min(3600, 8 * max(ch.paragraphs for ch in batch)))
    stream = engine._run_range(
        api,
        path,
        bid,
        start,
        end,
        expected,
        lambda _: None,
        checkpoint=events.checkpoint,
        on_poll=publish,
        idle_limit=idle_limit,
        cache_ready=lambda: len(finished) == len(batch),
    )
    with closing(stream):
        for row in stream:
            bodies[row["id"]] = row["content"]
    publish()


def download(home: Path, bid: str, events, *, start=1, end=None, refresh=False, since=None) -> dict:
    """Resume by chapter fingerprint. A retry may reuse writes made since its original start."""
    if type(refresh) is not bool or (
        since is not None
        and (type(since) not in (int, float) or not math.isfinite(since) or since < 0)
    ):
        raise ValueError("段评刷新选项无效")
    events.checkpoint()
    chapters = _selection(home, bid, start, end)
    folder = media._folder(home, bid)
    prefs = preferences.load(home)
    total = len(chapters)
    result = dict(total=total, saved=0, reused=0, failed=0, empty=0)
    done = set()
    log = getattr(events, "log", lambda _: None)

    def record(ch, outcome):
        if ch.id in done:
            return
        done.add(ch.id)
        if outcome == "empty":
            result["empty"] += 1
            outcome = "saved"
        result[outcome] += 1
        events.progress(len(done), total)

    def reusable(ch):
        return (not refresh or since is not None) and _cached(
            folder, ch, prefs["commentLimit"], since if refresh else None
        )

    pending = []
    for ch in chapters:
        events.checkpoint()
        if reusable(ch):
            done.add(ch.id)
        else:
            pending.append(ch)
    result["reused"] = len(done)
    events.progress(len(done), total)
    if not pending:
        return result

    # A private engine persists across small contiguous ranges. Give already active
    # reader requests priority, without holding their semaphore for a whole batch.
    failures = 0
    index = 0
    try:
        with engine._workspace(events.checkpoint, interrupt_waits=True) as (root, api):
            while index < len(pending):
                events.checkpoint()
                with media._native_slot(events.checkpoint):
                    batch = []
                    while index < len(pending) and len(batch) < _BATCH:
                        ch = pending[index]
                        if batch and ch.pos != batch[-1].pos + 1:
                            break
                        index += 1
                        if reusable(ch):
                            record(ch, "reused")
                            break
                        batch.append(ch)
                if not batch:
                    continue
                # Upstream treats an end past its current catalog as a whole-book
                # request. Never submit an out-of-bounds range.
                info = api("preview/" + bid, timeout=90)
                if (
                    info.get("book_id") != bid
                    or discovery._integer(info.get("chapter_count")) < batch[-1].pos
                ):
                    raise ValueError("远端目录与本地不符，请先更新此书")
                before = result["saved"]
                try:
                    log(f"正在获取目录第 {batch[0].pos} 至 {batch[-1].pos} 项的段评。")
                    # Do not hold thousands of temporary chapter bodies and
                    # native media files until a long book is entirely finished.
                    with tempfile.TemporaryDirectory(
                        dir=root, prefix="review-", ignore_cleanup_errors=True
                    ) as scratch:
                        _batch(home, bid, events, batch, prefs, Path(scratch), api, record)
                except _FAILURES as exc:
                    events.checkpoint()
                    log(f"目录第 {batch[0].pos} 至 {batch[-1].pos} 项获取段评时中断。{exc}")
                for ch in batch:
                    if ch.id not in done:
                        record(ch, "failed")
                if result["saved"] > before:
                    failures = 0
                else:
                    failures += 1
                    if failures >= 2:
                        log("连续两批段评未能获取，已停止请求。可以稍后重试。")
                        break
                    if index < len(pending):
                        for _ in range(8):
                            events.checkpoint()
                            time.sleep(0.25)
    except _FAILURES as exc:
        events.checkpoint()
        log(f"本次未能继续获取段评。{exc}")
    events.checkpoint()
    result["failed"] += total - len(done)
    return result
