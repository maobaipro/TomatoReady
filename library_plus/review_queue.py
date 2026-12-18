"""A reader window has one serial review worker and a two-chapter lookahead window."""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import CancelledError, Future
from contextlib import closing

from . import media, preferences


class ReviewQueue:
    def __init__(self, home, delay=1.2):
        self.home = home
        self.delay = delay
        self.condition = threading.Condition()
        self.pending = {}
        self.revision = -1
        self.focused = None
        self.due = 0
        self.worker = None
        self.closed = False

    def _start(self):
        if self.pending and not self.worker:
            self.worker = threading.Thread(target=self._run, name="chapter-reviews", daemon=True)
            self.worker.start()
        self.condition.notify_all()

    def focus(self, revision, book=None, chapter=None):
        """Replace the window, keeping the next chapter's task when it becomes current."""
        if type(revision) is not int or revision < 0:
            raise ValueError("阅读位置无效")
        keys = []
        if book and chapter and preferences.load(self.home)["preloadReviews"]:
            uri = (self.home / "library.sqlite3").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                rows = db.execute("""
                    SELECT b.id FROM catalog a JOIN catalog b
                    ON b.book_id=a.book_id AND b.pos BETWEEN a.pos AND a.pos+1
                    WHERE a.book_id=? AND a.id=? ORDER BY b.pos LIMIT 2
                """, (book, chapter)).fetchall()
            if not rows or rows[0][0] != chapter:
                raise ValueError("本章已更新，请重新打开目录")
            keys = [(book,row[0]) for row in rows]
        with self.condition:
            if revision <= self.revision or self.closed:
                return
            self.revision = revision
            self.focused = (book,chapter) if book and chapter else None
            old = self.pending
            self.pending = {key: old.get(key) or Future() for key in keys}
            for key, future in old.items():
                if key not in self.pending:
                    future.cancel()
            self.due = time.monotonic() + self.delay
            self._start()

    def _request(self, key, revision):
        """Visible clicks skip the reading delay and join any existing fetch."""
        with self.condition:
            if self.closed or (revision is not None and
                               (revision != self.revision or self.focused != key)):
                raise CancelledError
            future = self.pending.get(key) or Future()
            self.pending = {key:future, **self.pending}
            self.due = 0
            self._start()
            return future

    def read(self, book, chapter, body, paragraph, revision=None):
        prefs = preferences.load(self.home)
        data, fresh = media.review_snapshot(self.home, book, chapter, body, prefs)
        cached = data and data["items"].get(str(paragraph))
        if not fresh and (not cached or prefs["preloadReviews"]):
            request = self._request((book,chapter),revision)
            # An older complete entry is still useful while refreshing or offline.
            if not cached:
                data = request.result()
        return media.review_text(data,paragraph,prefs)

    def counts(self, book, chapter, body, revision, *, load=False):
        """Count only locally readable comments, never the site's reported totals."""
        key = (book, chapter)
        with self.condition:
            if self.closed or revision != self.revision or key != self.focused:
                return {"obsolete": True}
            if load:
                self._request(key, revision)
            # Check before reading. A fetch finishing during the read needs at most
            # one extra poll, never a final response from an outdated snapshot.
            pending = key in self.pending
        prefs = preferences.load(self.home)
        data, fresh = media.review_snapshot(self.home, book, chapter, body, prefs)
        totals = {}
        if data:
            for i in range(body.count("\n") + 1):
                rows = media._shown(data["items"].get(str(i)), prefs)
                if rows:
                    totals[str(i)] = len(rows)
        return dict(counts=totals, pending=pending, cached=bool(data), fresh=fresh)

    def _run(self):
        while True:
            with self.condition:
                if self.closed or not self.pending:
                    self.worker = None
                    self.condition.notify_all()
                    return
                wait = self.due - time.monotonic()
                if wait > 0:
                    self.condition.wait(wait)
                    continue
                key, future = next(iter(self.pending.items()))

            def checkpoint():
                if future.cancelled():
                    raise CancelledError

            try:
                checkpoint()
                value = media.prepare_reviews(self.home,*key,checkpoint=checkpoint)
            except Exception as exc:
                result, error = None, exc
            else:
                result, error = value, None
            with self.condition:
                if self.pending.get(key) is future:
                    del self.pending[key]
                    if error:
                        future.set_exception(error)
                    else:
                        future.set_result(result)

    def clear(self, *, close=False):
        with self.condition:
            self.closed |= close
            self.focused = None
            for future in self.pending.values():
                future.cancel()
            self.pending.clear()
            self.condition.notify_all()
            thread = self.worker
        if close and thread:
            thread.join()
