"""Isolated SQLite editions and a local fake engine. No books or network needed."""

from concurrent.futures import CancelledError
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from library_plus import bulk_reviews, discovery, engine, media, preferences
from library_plus.files import write_json
from library_plus.store import Library


class Events:
    def __init__(self):
        self.progresses = []
        self.cancel_at = None
        self.logs = []

    def checkpoint(self):
        if self.progresses and self.progresses[-1][0] == self.cancel_at:
            raise CancelledError()

    def progress(self, current, total):
        self.progresses.append((current, total))
        self.checkpoint()

    def log(self, message):
        self.logs.append(message)


def article(cid):
    return f"<p>春风{cid}</p><p>山林{cid}</p>"


def reviews(cid, limit):
    row = dict(text="短评" + cid, user=dict(name="读者"), digg_count=7)
    return dict(
        book_id="42",
        chapter_id=cid,
        top_n=limit,
        paras={"1": dict(count=78, detail=dict(reviews=[row]))},
    )


class NativeStub:
    """Emit the journal first, followed by one atomic comment file per poll."""

    def __init__(self):
        self.config = {}
        self.batches = []
        self.starts = 0
        self.published = []
        self.comments = reviews
        self.remote = 12
        self.cancelled = 0
        self.raise_after = None
        self.change_title = False
        self.fault = False

    @contextmanager
    def workspace(self, *args, **kwargs):
        self.starts += 1
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp), self

    def __call__(self, route, data=None, **kwargs):
        if route == "config/full":
            if data is None:
                return self.config.copy()
            self.config = data
            return dict(ok=True)
        if route == "preview/42":
            return dict(book_id="42", chapter_count=self.remote)
        if route == "jobs":
            lo, hi = data["range_start"], data["range_end"]
            self.batches.append((lo, hi))
            if self.fault:
                raise RuntimeError("模拟暂不可用")
            self.job = len(self.batches)
            self.path = Path(self.config["save_path"]) / "42"
            self.path.mkdir()
            self.waiting = [str(100 + n) for n in range(lo, hi + 1)]
            lines = [
                dict(
                    id=cid,
                    title="已修改" if self.change_title else "目录" + cid,
                    content=article(cid),
                )
                for cid in self.waiting
            ]
            (self.path / "downloaded_chapters.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in lines), encoding="utf8"
            )
            return dict(book_id="42", id=self.job)
        if route == f"jobs?id={self.job}":
            if len(self.published) == self.raise_after:
                raise OSError("连接中断")
            if not self.waiting:
                raise AssertionError("段评已齐，不应等待 EPUB 生成")
            cid = self.waiting.pop()
            self.published.append(cid)
            write_json(
                self.path / "segment_comments" / (cid + ".json"),
                self.comments(cid, self.config["segment_comments_top_n"]),
            )
            return dict(items=[dict(id=self.job, book_id="42", state="running")])
        if route == f"jobs/{self.job}/cancel":
            self.cancelled += 1
            return dict(ok=True)
        raise AssertionError(route)


class BulkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "书库 #1"
        self.events = Events()
        self.server = NativeStub()
        self.chapters = [dict(id=str(i), title="目录" + str(i)) for i in range(101, 113)]
        self.update()
        for item in (
            patch.object(engine, "_workspace", self.server.workspace),
            patch.object(engine.time, "sleep"),
            patch.object(media, "_download", side_effect=AssertionError("不应批量加载图片")),
        ):
            item.start()
            self.addCleanup(item.stop)

    def update(self, changed=None):
        with Library(self.home / "library.sqlite3") as lib:
            plan = lib.plan(
                dict(book_id="42", title="示例", author="甲", chapters=self.chapters), force=True
            )
            lib.sync(
                plan,
                lambda _: [
                    dict(c, content=article(c["id"]) + ("更新" if c["id"] == changed else ""))
                    for c in self.chapters
                ],
            )

    def run_task(self, **opts):
        return bulk_reviews.download(self.home, "42", self.events, **opts)

    def coverage(self, **opts):
        return bulk_reviews.coverage(self.home, "42", **opts)

    def path(self, num):
        return self.home / "媒体" / "42" / str(100 + num) / "comments.json"

    def test_contiguous_batches_one_engine_incremental_saving_and_no_images(self):
        preferences.save(self.home, dict(avatars=True, commentImages=True, images=True))
        self.assertEqual(self.coverage(), dict(total=12, ready=0))
        self.assertFalse((self.home / "媒体").exists())
        result = self.run_task(start=2, end=10)
        self.assertEqual(result, dict(total=9, saved=9, reused=0, failed=0, empty=0))
        self.assertEqual(self.server.starts, 1)
        self.assertEqual(self.server.batches, [(2, 5), (6, 9), (10, 10)])
        self.assertEqual(self.events.progresses, [(i, 9) for i in range(10)])
        self.assertFalse(self.server.config["download_comment_images"])
        self.assertFalse(self.server.config["download_comment_avatars"])
        self.assertEqual(self.coverage(), dict(total=12, ready=9))
        self.assertEqual(media.cached_comments(self.home, "42", "102")[1][0]["text"], "短评102")
        self.assertEqual(len(media._read(self.path(2))["items"]["1"]), 1)
        self.assertEqual(self.run_task(start=2, end=10)["reused"], 9)
        self.assertEqual(self.server.starts, 1)
        self.assertEqual(self.run_task()["saved"], 3)
        self.assertEqual(self.server.batches[-2:], [(1, 1), (11, 12)])

    def test_reader_and_bulk_use_matching_fingerprints_beyond_24_hours(self):
        with patch.object(media, "_fetch", return_value=(article("101"), reviews("101", 5))):
            media.prepare_reviews(self.home, "42", "101")
        first = media._read(self.path(1))
        self.assertEqual(len(first["items"]["1"]), 1)
        first["updated"] = 1
        write_json(self.path(1), first)
        self.assertEqual(self.run_task(end=1)["reused"], 1)
        self.assertEqual(self.server.starts, 0)
        with patch.object(media, "_fetch", side_effect=AssertionError("已有离线缓存")):
            self.assertEqual(media.prepare_reviews(self.home, "42", "101"), first)
        preferences.save(self.home, dict(commentLimit=8))
        self.assertEqual(self.coverage()["ready"], 0)
        self.assertEqual(self.run_task(end=1)["saved"], 1)
        self.update(changed="101")
        self.assertEqual(self.coverage()["ready"], 0)

    def test_cancel_keeps_completed_files_and_continues_exact_missing_ranges(self):
        self.events.cancel_at = 1
        with self.assertRaises(CancelledError):
            self.run_task(end=4)
        self.assertTrue(self.path(4).exists())
        self.assertEqual(self.coverage()["ready"], 1)
        self.assertEqual(self.server.cancelled, 1)
        self.events.cancel_at = None
        self.assertEqual(self.run_task(end=4)["reused"], 1)
        self.assertEqual(self.server.batches, [(1, 4), (1, 3)])

    def test_refresh_retry_skips_only_successes_from_the_original_attempt(self):
        self.run_task(end=3)
        before = self.path(2).read_bytes()
        since = time.time()
        self.server.comments = lambda cid, n: (
            dict(reviews(cid, n), paras={}) if cid == "102" else reviews(cid, n)
        )
        result = self.run_task(end=3, refresh=True, since=since)
        self.assertEqual((result["saved"], result["failed"]), (2, 1))
        self.assertEqual(self.path(2).read_bytes(), before)
        self.server.comments = reviews
        retried = self.run_task(end=3, refresh=True, since=since)
        self.assertEqual((retried["saved"], retried["reused"]), (1, 2))
        self.assertEqual(self.server.batches[-1], (2, 2))

    def test_empty_is_only_short_term_and_missing_details_can_be_repaired(self):
        def incomplete(cid, limit):
            doc = reviews(cid, limit)
            if cid == "101":
                doc["paras"] = {}
            if cid == "102":
                doc["paras"]["1"]["detail"] = None
            return doc

        self.server.comments = incomplete
        self.assertEqual(self.run_task(end=3), dict(total=3, saved=2, failed=1, empty=1, reused=0))
        self.assertEqual(self.coverage()["ready"], 2)
        empty = media._read(self.path(1))
        write_json(self.path(1), dict(empty, updated=1))
        self.assertEqual(self.coverage()["ready"], 1)
        self.server.comments = reviews
        self.assertEqual(self.run_task(end=3)["saved"], 2)
        self.assertEqual(self.server.batches[-1], (1, 2))

    def test_cached_rows_map_to_local_paragraphs_independently_of_reported_counts(self):
        raw = '<h2>标题</h2><p class="picture">插画</p><p>春风</p><p>山林</p><p>安静</p>'
        doc = reviews("101", 5)
        row = doc["paras"]["1"]["detail"]["reviews"][0]
        doc["paras"]["0"] = dict(count=1, detail=dict(reviews=[row, row]))
        doc["paras"]["2"] = dict(count=0, detail=None)
        _, data = media._review_data(raw, doc, "春风\n山林\n安静", preferences.load(self.home))
        self.assertEqual({k:len(rows) for k,rows in data["items"].items()}, {"0":2, "1":1})
        self.assertNotIn("2", data["items"])

    def test_bulk_does_not_hold_the_foreground_engine_slot_during_remote_work(self):
        def probe(cid, limit):
            self.assertTrue(discovery._NATIVE.acquire(blocking=False))
            discovery._NATIVE.release()
            return reviews(cid, limit)

        self.server.comments = probe
        self.assertEqual(self.run_task(end=2)["saved"], 2)

    def test_never_trust_a_wrong_remote_book_or_changed_title(self):
        self.server.remote = 1
        self.assertEqual(self.run_task(end=4)["failed"], 4)
        self.assertEqual(self.server.batches, [])
        self.server.remote = 12
        self.server.change_title = True
        self.assertEqual(self.run_task(end=4)["failed"], 4)
        self.server.change_title = False
        self.server.comments = lambda cid, n: dict(reviews(cid, n), book_id="999")
        self.assertEqual(self.run_task(end=2)["failed"], 2)
        self.assertEqual(self.coverage()["ready"], 0)

    def test_interrupted_batch_preserves_journal_and_atomic_cache_pairs(self):
        self.server.raise_after = 1
        self.assertEqual(self.run_task(end=4)["saved"], 1)
        self.assertTrue(self.path(4).exists())
        self.assertFalse(self.path(3).exists())
        self.server.raise_after = None
        self.assertEqual(self.run_task(end=4)["reused"], 1)

    def test_consecutive_failed_batches_stop_with_remainder_unavailable(self):
        self.server.fault = True
        self.assertEqual(self.run_task()["failed"], 12)
        self.assertEqual(len(self.server.batches), 2)
        self.assertTrue(self.events.logs)

    def test_validation_precedes_network(self):
        for opts in (
            dict(start=0),
            dict(start=True),
            dict(end=1.0),
            dict(end=13),
            dict(start=2, end=1),
            dict(refresh="false"),
            dict(since=float("nan")),
        ):
            with self.assertRaises(ValueError):
                self.run_task(**opts)
        self.assertEqual(self.server.starts, 0)
