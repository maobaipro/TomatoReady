"""One background library operation per desktop window, sharing the CLI workflow."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import CancelledError
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import tomato
from .job_summary import explain_failure


_TOOLS = ("publish", "backup", "restore")
_BATCH = ("update", "plan", "verify", "export", "reviews")
_ONLINE = ("update", "plan")


def _options(home, obj):
    """Translate the desktop's JSON options without invoking argparse or sys.exit."""
    if not isinstance(obj, dict) or obj.get("action") not in (*_BATCH, "import", *_TOOLS):
        raise ValueError("未知的书库操作")
    if obj["action"] in _TOOLS:
        return SimpleNamespace(home=home, action=obj["action"], payload=obj)
    args = SimpleNamespace(home=home, action=obj["action"])
    if args.action == "import":
        for key in ("folder", "catalog"):
            path = obj.get(key)
            if not isinstance(path, str) or not path.strip() or "\x00" in path:
                raise ValueError("请选择原版缓存目录和有序目录 JSON 文件")
            setattr(args, key, Path(path))
        return args

    for key, field in (
        ("all", "all"),
        ("full", "full"),
        ("txt", "txt"),
        ("markPrivate", "mark_private"),
        ("acceptRemoved", "accept_removed"),
        ("withReviews", "with_reviews"),
    ):
        value = obj.get(key, False)
        if type(value) is not bool:
            raise ValueError(f"{key} 必须为布尔值")
        setattr(args, field, value)
    ids = obj.get("ids", [])
    if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
        raise ValueError("请以字符串列表提供书号")
    if bool(ids) == args.all:
        raise ValueError("请选择书籍或单独选择全部书籍")
    args.ids = [tomato.number(item) for item in ids]
    if args.with_reviews and args.action != "update":
        raise ValueError("只有下载和追更时可以同时下载段评")
    if args.action == "reviews":
        args.start, args.end = obj.get("start", 1), obj.get("end")
        args.refresh = obj.get("refresh", False)
        args.since = time.time() if args.refresh else None
        if type(args.refresh) is not bool or type(args.start) is not int or args.start < 1:
            raise ValueError("请选择有效的段评下载范围")
        if args.end is not None and (type(args.end) is not int or args.end < args.start):
            raise ValueError("结束章不能早于起始章")
        if (args.all or len(args.ids) != 1) and (args.start != 1 or args.end is not None):
            raise ValueError("请选择单本作品后再指定章节范围")
    args.workers = obj.get("workers", 2)
    args.recent = obj.get("recent")
    if type(args.workers) is not int or args.workers not in (1, 2):
        raise ValueError("下载线程数仅支持 1 或 2")
    if args.recent is not None and (type(args.recent) is not int or args.recent < 0):
        raise ValueError("复核条数应为非负整数或留空")
    return args


class Jobs:
    """Own the worker thread. SQLite connections stay in the thread that opened them."""

    def __init__(self, home: Path):
        self.home = Path(home).resolve()
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._state = "idle"
        self._logs = deque(maxlen=300)
        self._action = self._book = ""
        self._started = self._clock = self._elapsed = 0.0
        self._current = self._total = 0
        self._results = []
        self._title = ""
        self._active = None
        self._waiting = []
        self._retry = []
        self._seen = set()
        self._phase = ""

    def status(self) -> dict:
        with self._lock:
            busy = self._state in ("running", "stopping")
            return dict(
                busy=busy,
                state=self._state,
                action=self._action,
                phase=self._phase,
                book=self._book,
                logs=list(self._logs),
                current=self._current,
                total=self._total,
                started=self._started,
                elapsed=round(time.monotonic() - self._clock if busy else self._elapsed, 3),
                results=[row.copy() for row in self._results],
                title=self._title,
                queue=[dict(book=t.book, title=t.title, phase=t.options.action) for t in self._waiting],
                retryable=bool(self._retry) and not busy,
            )

    def _books(self):
        path = self.home / "library.sqlite3"
        if not path.is_file():
            return {}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return dict(
                db.execute("SELECT book_id,title FROM books ORDER BY updated DESC, book_id")
            )

    def paused(self) -> set[str]:
        path = self.home / "reading.sqlite3"
        if not path.is_file():
            return set()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paused_updates'"
            ).fetchone():
                return set()
            return {row[0] for row in db.execute("SELECT book_id FROM paused_updates")}

    def pause(self, book, paused):
        if not isinstance(book, str) or type(paused) is not bool:
            raise ValueError("请指定书籍和追更状态")
        with self._lock:
            if self._state in ("running", "stopping") and self._action in _TOOLS:
                raise ValueError("请等待当前书库操作结束")
            if tomato.number(book) not in self._books():
                raise ValueError("请选择书架上的下载作品")
            with closing(sqlite3.connect(self.home / "reading.sqlite3")) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS paused_updates(book_id TEXT PRIMARY KEY)")
                if paused:
                    db.execute("INSERT OR IGNORE INTO paused_updates VALUES(?)", (book,))
                else:
                    db.execute("DELETE FROM paused_updates WHERE book_id=?", (book,))
            if paused:
                # Never abort a write in progress or discard a user's explicit single-book choice.
                for item in self._waiting:
                    if item.book == book and item.automatic:
                        self._waiting.remove(item)
                        self._seen.discard(book)
                        break
            return dict(paused=paused)

    def _entries(self, args):
        books = self._books()
        automatic = args.all and args.action in _ONLINE
        skip = self.paused() if automatic else set()
        ids = books if args.all else dict.fromkeys(args.ids)
        if args.action == "reviews" and any(b not in books for b in ids):
            raise ValueError("只能为已下载的番茄小说补下载段评")
        entries = [
            SimpleNamespace(book=key, title=books.get(key, ""), automatic=automatic, options=args)
            for key in ids
            if key not in skip
        ]
        if not entries:
            raise ValueError("所有下载作品均已暂停追更" if books else "书架中还没有下载作品")
        return entries

    def start(self, obj: dict) -> dict:
        args = _options(self.home, obj)
        with self._lock:
            if self._state in ("running", "stopping"):
                raise RuntimeError("已有任务在运行，请等待任务结束")
            entries = self._entries(args) if args.action in _BATCH else []
            return self._launch(args, entries)

    def _launch(self, args, entries):
        # Caller holds _lock. Reserve the first item before returning a queue snapshot.
        self._logs.clear()
        self._results.clear()
        self._retry.clear()
        self._seen = {item.book for item in entries}
        self._waiting = entries[1:]
        self._select(entries[0] if entries else None)
        self._cancel.clear()
        # A retry can contain both failed downloads and review-only continuations.
        self._action = "update" if any(t.options.action == "update" for t in entries) else args.action
        self._phase = self._active.options.action if self._active else args.action
        self._state = "running"
        self._started, self._clock = time.time(), time.monotonic()
        self._thread = threading.Thread(
            target=self._run, args=(args,), name="desktop-library", daemon=False
        )
        try:
            self._thread.start()
        except RuntimeError as exc:
            self._thread = None
            self._state, self._elapsed = "failed", 0.0
            self._retry = entries
            self._active = None
            self._waiting.clear()
            self.log(f"无法启动后台任务。{exc}")
            self._fail("无法启动任务，请重新打开番茄书房")
        return self.status()

    def _select(self, item):
        self._active = item
        self._phase = item.options.action if item else ""
        self._book = item.book if item else ""
        self._title = item.title if item else ""
        self._current = self._total = 0

    def queue(self, obj):
        """Mutate only unstarted entries. Address books by id, never by a stale list index."""
        if not isinstance(obj, dict):
            raise ValueError("无效的队列操作")
        op = obj.get("op")
        with self._lock:
            if op == "retry":
                if self._state not in ("failed", "cancelled") or not self._retry:
                    raise ValueError("暂无可重试的任务")
                paused = self.paused()
                items = [t for t in self._retry if not t.automatic or t.book not in paused]
                if not items:
                    raise ValueError("待重试的作品已暂停追更")
                return self._launch(items[0].options, items)
            if self._state != "running" or self._active is None:
                raise ValueError("队列已结束，请重新开始任务")
            if op == "append":
                args = _options(self.home, obj.get("task"))
                if args.action != self._action or args.action not in _ONLINE or args.all:
                    raise ValueError("请追加同类任务并指定作品")
                extra = [item for item in self._entries(args) if item.book not in self._seen]
                if not extra:
                    raise ValueError("这些作品已在本次任务中")
                first_review = next((i for i, item in enumerate(self._waiting)
                                     if item.options.action == "reviews"), len(self._waiting))
                self._waiting[first_review:first_review] = extra
                self._seen.update(t.book for t in extra)
            elif op in ("up", "down", "remove"):
                key = obj.get("book")
                q = self._waiting
                index = next((i for i, t in enumerate(q) if t.book == key), None)
                if index is None:
                    raise ValueError("这本书已不在等待队列中")
                if op == "remove":
                    self._seen.remove(q.pop(index).book)
                else:
                    dest = index + (-1 if op == "up" else 1)
                    if not 0 <= dest < len(q):
                        raise ValueError("已到队列边界")
                    q[index], q[dest] = q[dest], q[index]
            else:
                raise ValueError("无效的队列操作")
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            if self._state == "running":
                self._state = "stopping"
                self._cancel.set()
                self.log("正在停止，请等待当前请求或写入结束。")
            return self.status()

    def wait(self, timeout=None) -> bool:
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def pending(self) -> list[dict]:
        path = self.home / "library.sqlite3"
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drafts'"
            ).fetchone():
                return []
            return [
                dict(id=bid, count=count)
                for bid, count in db.execute(
                    "SELECT book_id, count(*) FROM drafts GROUP BY book_id ORDER BY book_id"
                )
            ]

    def _run(self, args):
        state = "failed"
        try:
            self.checkpoint()
            if args.action in _TOOLS:
                from .tool_jobs import execute_tool

                execute_tool(args, self)
                state = "done"
            elif args.action in _BATCH:
                state = self._run_books()
            elif not tomato.execute(args, events=self):
                state = "done"
        except CancelledError:
            state = "cancelled"
            self.log("已停止。再次更新可复用已缓存的章节。")
        except Exception as exc:
            # GUI builds have no stderr. Keep failures visible after the thread exits.
            self.log(f"任务未完成。{str(exc) or type(exc).__name__}")
            with self._lock:
                safe = args.action in _TOOLS and isinstance(exc, ValueError)
                self._fail(str(exc) if safe else explain_failure(args.action, exc))
        finally:
            with self._lock:
                if self._active is not None:
                    self._retry.extend([self._active, *self._waiting])
                    self._active = None
                    self._waiting.clear()
                if state == "failed" and not any(r["state"] == "failed" for r in self._results):
                    self._fail("任务未完成，请稍后重试")
                self._elapsed = time.monotonic() - self._clock
                self._state = state

    def _run_books(self):
        # Keep the CLI's filesystem lock and a single writer for the entire dynamic batch.
        with tomato.exclusive(self.home), tomato.Library(self.home / "library.sqlite3") as db:
            while self._active is not None:
                self.checkpoint()
                item = self._active
                try:
                    if item.options.action == "reviews":
                        self._run_reviews(item)
                    else:
                        tomato.session(db, self.home, item.options, item.book, events=self)
                        if item.options.with_reviews:
                            # The verified edition is committed and immediately readable.
                            # Queue only the comments so a stop/retry never repeats this sync.
                            with self._lock:
                                self._waiting.append(SimpleNamespace(
                                    book=item.book, title=self._title, automatic=item.automatic,
                                    options=_options(self.home, dict(action="reviews",ids=[item.book])),
                                ))
                except CancelledError:
                    raise
                except (
                    RuntimeError,
                    ValueError,
                    OSError,
                    sqlite3.Error,
                    KeyError,
                    TypeError,
                ) as exc:
                    self.log(f"任务未完成。{exc}")
                    with self._lock:
                        self._fail(explain_failure(self._action, exc))
                        self._retry.append(item)
                with self._lock:
                    if self._waiting:
                        self._select(self._waiting.pop(0))
                    else:
                        self._active = None
        return "failed" if self._retry else "done"

    def _review_result(self, item, state, message):
        """Keep the original text outcome visible even if reviews are interrupted."""
        with self._lock:
            row = next((r for r in self._results if r["book"] == item.book), None)
            if row:
                row["message"] += "。"+message
                if state != "done":
                    row["state"] = state
                row["reviewResult"] = True
            else:
                self._results.append(dict(book=item.book, title=item.title, state=state,
                                          message=message, reviewResult=True))

    def _run_reviews(self, item):
        from . import bulk_reviews
        opts = item.options
        try:
            options = dict(start=opts.start, end=opts.end, refresh=opts.refresh)
            if opts.refresh:
                options["since"] = opts.since
            counts = bulk_reviews.download(self.home, item.book, self, **options)
        except CancelledError:
            self._review_result(item, "cancelled", "已停止下载段评，下次可继续")
            raise
        except Exception as exc:
            self.log(f"段评获取失败。{exc}")
            self._review_result(item, "failed", "段评未下载完，可稍后重试。正文仍可阅读")
            with self._lock:
                self._retry.append(item)
            return
        failed = counts["failed"]
        if failed:
            message = f"还有 {failed:,} 章段评待补，正文仍可阅读"
            self._review_result(item, "failed", message)
            with self._lock:
                self._retry.append(item)
        else:
            saved = counts["saved"]
            if not saved:
                message = "所选章节的段评已缓存"
            else:
                message = f"段评已处理 {counts['total']:,} 章"
                if counts["empty"]:
                    message += f"，其中 {counts['empty']:,} 章暂无段评"
            self._review_result(item, "done", message)

    def _fail(self, message):
        if not self._results or self._results[-1]["book"] != self._book:
            self._results.append(
                dict(book=self._book, title=self._title, state="failed", message=message)
            )

    # CLI event callbacks. Only background operations use these, never process-wide streams.
    def log(self, message):
        with self._lock:
            self._logs.append(str(message).strip())

    def checkpoint(self):
        if self._cancel.is_set():
            raise CancelledError("用户停止任务")

    def begin_book(self, bid, title=""):
        self.checkpoint()
        with self._lock:
            self._book = bid
            self._title = title
            self._current = self._total = 0

    def describe(self, title):
        with self._lock:
            self._title = title

    def finish_book(self, result):
        with self._lock:
            self._results.append(result)

    def progress(self, current, total):
        with self._lock:
            self._current, self._total = current, total
        self.checkpoint()

    def track(self, provider, total):
        def stream(ranges):
            self.checkpoint()
            source = provider(ranges)
            try:
                for count, item in enumerate(source, 1):
                    yield item
                    # Library.sync has already processed this chapter. If interrupted,
                    # its finally block saves the valid remainder of the draft batch.
                    self.progress(count, total)
                self.checkpoint()
            finally:
                if hasattr(source, "close"):
                    source.close()

        return stream
