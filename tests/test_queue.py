"""Offline coverage of the desktop batch queue. Every test uses an isolated library."""

import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import tomato
from library_plus.desktop_jobs import Jobs
from library_plus.reader_store import ReaderStore
from library_plus.reader_txt import import_txt


def make_catalog(book):
    return dict(
        book_id=book,
        title="样书" + book,
        author="测试作者",
        chapters=[dict(id=book + str(i), title=f"第{i}章") for i in range(1, 4)],
    )


def chapters(book, entries, ranges, **kwargs):
    for first, last in ranges:
        for row in entries[first - 1 : last]:
            yield dict(row, content="离线生成的测试段落。" * 30 + row["id"])


class QueueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "临时库 #1"
        self.jobs = Jobs(self.home)
        self.lookup = Mock(side_effect=make_catalog)
        self.provider = Mock(side_effect=chapters)
        mock = patch.multiple(
            tomato,
            fetch_catalog=self.lookup,
            fetch_ranges=self.provider,
            prepare_cold=Mock(side_effect=AssertionError("must not launch the downloader")),
        )
        mock.start()
        self.addCleanup(mock.stop)
        self.addCleanup(self.jobs.wait, 8)
        self.addCleanup(self.jobs.stop)

    def finish(self, expected="done"):
        self.assertTrue(self.jobs.wait(8))
        state = self.jobs.status()
        self.assertEqual(state["state"], expected, state)
        self.assertFalse(state["busy"])
        self.assertEqual(state["queue"], [])
        return state

    def start(self, action, **payload):
        return self.jobs.start(dict(action=action, **payload))

    def seed(self, *books):
        self.start("update", ids=list(books))
        self.finish()
        self.lookup.reset_mock()
        self.provider.reset_mock()

    def block(self, book):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def held(key):
            if key == book:
                entered.set()
                if not release.wait(6):
                    raise AssertionError("timed out waiting for the test to release the worker")
            return make_catalog(key)

        self.lookup.side_effect = held
        return entered, release

    def ordered_calls(self):
        return [call.args[0] for call in self.lookup.call_args_list]

    def test_pause_survives_restart_and_applies_only_to_automatic_operations(self):
        self.seed("100", "200")
        ReaderStore(self.home)
        txt = import_txt(self.home, "第三本.txt", "第1章 试读\n离线测试内容。".encode())
        for book, value in ((txt["id"], True), ("400", True), ("100", 1), (None, True)):
            with self.assertRaises(ValueError):
                self.jobs.pause(book, value)
        self.assertEqual(self.jobs.pause("100", True), {"paused": True})
        self.assertEqual(Jobs(self.home).paused(), {"100"})
        for action in ("update", "plan"):
            self.start(action, all=True, recent=0)
            self.assertEqual([r["book"] for r in self.finish()["results"]], ["200"])
        self.assertEqual(self.ordered_calls(), ["200", "200"])
        self.provider.assert_not_called()
        self.start("verify", all=True, txt=True)
        self.assertEqual(len(self.finish()["results"]), 2)
        self.start("update", ids=["100"])
        self.finish()
        self.assertEqual(self.ordered_calls()[-1], "100")
        self.jobs.pause("200", True)
        with self.assertRaises(ValueError):
            self.start("plan", all=True)
        self.jobs.pause("100", False)
        self.assertEqual(self.jobs.paused(), {"200"})

    def test_catalog_diff_exposes_only_eligible_rows_and_downloads_no_bodies(self):
        self.seed("100", "200", "300", "400", "500")

        def revised(bid):
            book = make_catalog(bid)
            rows = book["chapters"]
            if bid == "100":
                rows.append(dict(id="1004", title="第4章"))
            elif bid == "200":
                rows[1]["title"] = "修订第二章"
            elif bid == "300":
                rows.pop()
            elif bid == "400":
                rows.reverse()
            return book

        self.lookup.side_effect = revised
        self.start("plan", all=True, recent=0)
        result = {r["book"]: r for r in self.finish()["results"]}
        self.provider.assert_not_called()
        self.assertEqual(
            {key for key, r in result.items() if r["selectable"]}, {"100", "200", "400"}
        )
        self.assertIn("请核对", result["300"]["message"])
        self.assertIn("最新", result["500"]["message"])
        self.start("update", ids=["100"], recent=0)
        self.finish()
        self.assertEqual(self.provider.call_count, 1)
        self.assertEqual(self.provider.call_args.args[2], [(4, 4)])
        self.assertEqual(self.provider.call_args.kwargs["home"], self.home)
        with closing(sqlite3.connect(self.home / "library.sqlite3")) as db:
            totals = dict(db.execute("SELECT book_id,total FROM books"))
        self.assertEqual(totals, {"100": 4, "200": 3, "300": 3, "400": 3, "500": 3})

    def test_queue_is_serial_editable_and_deduplicated_while_running(self):
        entered, release = self.block("100")
        started = self.start("update", ids=["100", "200", "300", "200"])
        self.assertTrue(entered.wait(3))
        self.assertEqual([t["book"] for t in started["queue"]], ["200", "300"])
        started["queue"].clear()
        with self.assertRaises(RuntimeError):
            with tomato.exclusive(self.home):
                self.fail("A second writer unexpectedly acquired the library lock")
        for bad in (
            {"op": "up", "book": "200"},
            {"op": "down", "book": "300"},
            {"op": "remove", "book": "100"},
            {"op": "retry"},
            {"op": "append", "task": dict(action="plan", ids=["400"])},
            {"op": "append", "task": dict(action="update", all=True)},
            {"op": "append", "task": dict(action="update", ids=["100", "200"])},
            {"op": "append", "task": dict(action="update", ids=["txt-test"])},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.jobs.queue(bad)
        self.jobs.queue(dict(op="up", book="300"))
        self.jobs.queue(dict(op="remove", book="200"))
        self.jobs.queue(dict(op="append", task=dict(action="update", ids=["300", "400"], recent=2)))
        status = self.jobs.queue(dict(op="down", book="300"))
        self.assertEqual([t["book"] for t in status["queue"]], ["400", "300"])
        self.assertEqual(self.ordered_calls(), ["100"])
        release.set()
        self.finish()
        self.assertEqual(self.ordered_calls(), ["100", "400", "300"])
        with self.assertRaises(ValueError):
            self.jobs.queue(dict(op="remove", book="300"))

    def test_retry_uses_failed_books_only_and_keeps_each_append_options(self):
        self.seed("100", "200", "300")
        entered, release = self.block("100")
        held = self.lookup.side_effect

        def unstable(bid):
            if bid != "100":
                raise OSError("sensitive-diagnostic")
            return held(bid)

        self.lookup.side_effect = unstable
        self.start("update", ids=["100", "200"], recent=1)
        self.assertTrue(entered.wait(3))
        self.jobs.queue(dict(op="append", task=dict(action="update", ids=["300"], full=True)))
        release.set()
        failed = self.finish("failed")
        self.assertTrue(failed["retryable"])
        self.assertNotIn("sensitive-diagnostic", json.dumps(failed["results"]))
        self.lookup.reset_mock()
        self.provider.reset_mock()
        self.lookup.side_effect = make_catalog
        self.jobs.queue(dict(op="retry"))
        self.assertFalse(self.finish()["retryable"])
        self.assertEqual(self.ordered_calls(), ["200", "300"])
        self.assertEqual([c.args[2] for c in self.provider.call_args_list], [[(3, 3)], [(1, 3)]])
        with self.assertRaises(ValueError):
            self.jobs.queue(dict(op="retry"))

    def test_stop_and_resume_skips_completed_books(self):
        entered, release = self.block("200")
        self.start("plan", ids=["100", "200", "300"])
        self.assertTrue(entered.wait(3))
        self.jobs.stop()
        with self.assertRaises(ValueError):
            self.jobs.queue(dict(op="append", task=dict(action="plan", ids=["500"])))
        release.set()
        self.assertTrue(self.finish("cancelled")["retryable"])
        self.lookup.side_effect = make_catalog
        self.lookup.reset_mock()
        self.jobs.queue(dict(op="retry"))
        self.finish()
        self.assertEqual(self.ordered_calls(), ["200", "300"])
        self.provider.assert_not_called()

    def test_pause_drops_only_waiting_automatic_items(self):
        self.seed("100", "200", "300")
        first = next(iter(self.jobs._books()))
        entered, release = self.block(first)
        started = self.start("plan", all=True)
        self.assertTrue(entered.wait(3))
        pending = [row["book"] for row in started["queue"]]
        self.jobs.pause(pending[0], True)
        self.assertEqual([row["book"] for row in self.jobs.status()["queue"]], pending[1:])
        release.set()
        self.finish()
        self.assertEqual(self.ordered_calls(), [first, pending[1]])

    def test_native_tools_share_the_worker_and_surface_only_safe_messages(self):
        execute = Mock()
        with patch.dict(
            sys.modules, {"library_plus.tool_jobs": SimpleNamespace(execute_tool=execute)}
        ):
            for action in ("publish", "backup", "restore"):
                self.start(action, format="test")
                self.finish()
                args, events = execute.call_args.args
                self.assertEqual(args.payload, {"action": action, "format": "test"})
                self.assertIs(events, self.jobs)
            execute.side_effect = ValueError("请选择备份文件")
            self.start("restore")
            self.assertEqual(self.finish("failed")["results"][0]["message"], "请选择备份文件")
            execute.side_effect = OSError("sensitive-diagnostic")
            self.start("backup")
            self.assertNotIn("sensitive-diagnostic", json.dumps(self.finish("failed")["results"]))
