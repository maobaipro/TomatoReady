"""Desktop review phases with real temporary SQLite commits and offline providers."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import tomato
from library_plus import bulk_reviews
from library_plus.desktop_jobs import Jobs
from library_plus.reader_store import ReaderStore


def catalog(book):
    return dict(
        book_id=book,
        title="样书" + book,
        author="甲",
        chapters=[dict(id=f"{book}{i}", title=f"第{i}章") for i in range(1, 4)],
    )


def result(total=3, failed=0, reused=0, empty=0):
    return dict(
        total=total, saved=total - failed - reused, failed=failed, reused=reused, empty=empty
    )


class ReviewJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "段评测试"
        self.jobs = Jobs(self.home)
        self.calls = []
        self.catalog = self.stub(tomato, "fetch_catalog", catalog)
        self.stub(tomato, "fetch_ranges", self.bodies)
        self.stub(tomato, "prepare_cold", AssertionError("禁止启动原版引擎"))
        self.reviews = self.stub(bulk_reviews, "download", self.download)
        self.addCleanup(self.jobs.wait, 8)
        self.addCleanup(self.jobs.stop)

    def stub(self, module, name, effect):
        handle = patch.object(module, name, side_effect=effect)
        self.addCleanup(handle.stop)
        return handle.start()

    def bodies(self, book, chapters, ranges, **kwargs):
        self.calls.append(("update", book))
        for first, last in ranges:
            for entry in chapters[first - 1 : last]:
                yield dict(entry, content="离线测试正文。" * 30 + entry["id"])

    def download(self, home, book, events, **opts):
        self.calls.append(("reviews", book))
        events.progress(3, 3)
        return result()

    def finish(self, expected="done"):
        self.assertTrue(self.jobs.wait(8))
        status = self.jobs.status()
        self.assertEqual(status["state"], expected, status)
        self.assertFalse(status["busy"])
        self.assertEqual(status["queue"], [])
        return status

    def seed(self, *ids):
        self.jobs.start(dict(action="update", ids=list(ids)))
        self.finish()
        self.calls.clear()
        self.catalog.reset_mock()

    def test_default_and_explicit_false_skip_reviews(self):
        self.seed("12")
        self.jobs.start(dict(action="update", ids=["12"], full=True, withReviews=False))
        status = self.finish()
        self.assertEqual(self.calls, [("update", "12")])
        self.reviews.assert_not_called()
        self.assertFalse(status["results"][0].get("reviewResult"))

    def test_both_editions_committed_before_first_review_and_one_result_per_book(self):
        snapshots = []

        def inspect(home, book, events, **opts):
            snapshots.append(
                (
                    events.status()["phase"],
                    {b["id"] for b in ReaderStore(home).books()},
                    len(list((home / "TXT").glob("*.txt"))),
                )
            )
            return self.download(home, book, events, **opts)

        self.reviews.side_effect = inspect
        self.jobs.start(dict(action="update", ids=["12", "34", "12"], withReviews=True))
        status = self.finish()
        self.assertEqual(
            self.calls, [("update", "12"), ("update", "34"), ("reviews", "12"), ("reviews", "34")]
        )
        self.assertEqual(snapshots, [("reviews", {"12", "34"}, 2)] * 2)
        self.assertEqual([r["book"] for r in status["results"]], ["12", "34"])
        for row in status["results"]:
            self.assertTrue(row["reviewResult"])
            self.assertIn("下载完成", row["message"])
            self.assertIn("段评", row["message"])
        self.assertFalse(status["retryable"])

    def test_partial_failure_retries_only_reviews_for_the_failed_book(self):
        self.reviews.side_effect = [result(failed=1), result(), result(reused=2)]
        self.jobs.start(dict(action="update", ids=["12", "34"], withReviews=True))
        status = self.finish("failed")
        self.assertTrue(status["retryable"])
        self.assertEqual([r["state"] for r in status["results"]], ["failed", "done"])
        self.assertIn("正文仍可阅读", status["results"][0]["message"])
        self.catalog.reset_mock()
        self.calls.clear()
        retry = self.jobs.queue(dict(op="retry"))
        self.assertEqual(
            (retry["action"], retry["phase"], retry["book"]), ("reviews", "reviews", "12")
        )
        self.assertFalse(self.finish()["retryable"])
        self.catalog.assert_not_called()
        self.assertEqual(self.calls, [])
        self.assertEqual([c.args[1] for c in self.reviews.call_args_list], ["12", "34", "12"])

    def test_refresh_preserves_range_and_original_start_time_on_retry(self):
        self.seed("12")
        self.reviews.side_effect = [result(2, failed=1), result(2, reused=1, empty=1)]
        with patch("library_plus.desktop_jobs.time.time", return_value=500.75):
            self.jobs.start(dict(action="reviews", ids=["12"], start=2, end=3, refresh=True))
            self.finish("failed")
        with patch("library_plus.desktop_jobs.time.time", return_value=900.25):
            self.jobs.queue(dict(op="retry"))
            row = self.finish()["results"][0]
        expected = dict(start=2, end=3, refresh=True, since=500.75)
        self.assertEqual([c.kwargs for c in self.reviews.call_args_list], [expected, expected])
        self.assertIn("暂无段评", row["message"])
        self.catalog.assert_not_called()

    def test_exception_is_sanitized_other_books_continue_and_cached_retry_succeeds(self):
        self.seed("12", "34")
        self.reviews.side_effect = [OSError("private-error-path"), result(), result(reused=3)]
        self.jobs.start(dict(action="reviews", ids=["12", "34"]))
        status = self.finish("failed")
        self.assertEqual([r["state"] for r in status["results"]], ["failed", "done"])
        self.assertNotIn("private-error-path", str(status["results"]))
        self.assertTrue(any("private-error-path" in s for s in status["logs"]))
        self.jobs.queue(dict(op="retry"))
        self.assertIn("已缓存", self.finish()["results"][0]["message"])
        self.catalog.assert_not_called()

    def test_stopping_reviews_keeps_committed_books_and_retries_remaining_phases(self):
        started, release = threading.Event(), threading.Event()

        def block(home, book, events, **opts):
            events.progress(1, 3)
            started.set()
            release.wait(5)
            events.checkpoint()
            return result()

        self.reviews.side_effect = block
        self.jobs.start(dict(action="update", ids=["12", "34"], withReviews=True))
        try:
            self.assertTrue(started.wait(5))
            current = self.jobs.status()
            self.assertEqual(
                (current["phase"], current["current"], current["total"]), ("reviews", 1, 3)
            )
            self.assertEqual(
                [(t["book"], t["phase"]) for t in current["queue"]], [("34", "reviews")]
            )
            self.assertEqual(self.jobs.stop()["state"], "stopping")
        finally:
            release.set()
        stopped = self.finish("cancelled")
        self.assertTrue(stopped["retryable"])
        self.assertEqual(stopped["results"][0]["state"], "cancelled")
        self.assertEqual(len(ReaderStore(self.home).books()), 2)
        self.catalog.reset_mock()
        self.calls.clear()
        self.reviews.side_effect = self.download
        self.jobs.queue(dict(op="retry"))
        self.finish()
        self.assertEqual(self.calls, [("reviews", "12"), ("reviews", "34")])
        self.catalog.assert_not_called()

    def test_failed_body_does_not_schedule_reviews_until_successful_retry(self):
        self.catalog.side_effect = [OSError("模拟断网"), catalog("34")]
        self.jobs.start(dict(action="update", ids=["12", "34"], withReviews=True))
        self.finish("failed")
        self.assertEqual(self.calls, [("update", "34"), ("reviews", "34")])
        self.catalog.side_effect = catalog
        self.calls.clear()
        self.jobs.queue(dict(op="retry"))
        self.finish()
        self.assertEqual(self.calls, [("update", "12"), ("reviews", "12")])

    def test_reject_invalid_review_jobs_before_work_starts(self):
        self.seed("12", "34")
        for task in (
            dict(action="update", ids=["12"], withReviews=1),
            dict(action="plan", ids=["12"], withReviews=True),
            dict(action="reviews", ids=["12"], withReviews=True),
            dict(action="reviews", ids=["12"], refresh="false"),
            dict(action="reviews", ids=["12"], start=0),
            dict(action="reviews", ids=["12"], start=True),
            dict(action="reviews", ids=["12"], end=3.5),
            dict(action="reviews", ids=["12"], start=3, end=2),
            dict(action="reviews", ids=["12", "34"], end=1),
            dict(action="reviews", all=True, start=2),
            dict(action="reviews", ids=["txt-55"]),
            dict(action="reviews", ids=["999"]),
        ):
            with self.subTest(task=task), self.assertRaises(ValueError):
                self.jobs.start(task)
        self.assertFalse(self.jobs.status()["busy"])
        self.catalog.assert_not_called()
        self.reviews.assert_not_called()
