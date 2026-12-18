"""Exercise the desktop worker with temporary databases and offline providers."""

import json
from concurrent.futures import CancelledError
from contextlib import nullcontext
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import tomato
from desktop import DesktopServer
from library_plus import engine
from library_plus.desktop_jobs import Jobs
from library_plus.reader_store import ReaderStore


def catalog(bid):
    return dict(
        book_id=bid,
        title="示例" + bid,
        author="本地测试",
        chapters=[dict(id=f"{bid}{n}", title=f"第{n}章") for n in range(1, 5)],
    )


def records(bid, entries, ranges, **kwargs):
    for first, last in ranges:
        for row in entries[first - 1 : last]:
            yield dict(row, content="测试内容" * 50 + row["id"])


class DesktopJobsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "本地书库 #1"
        self.jobs = Jobs(self.home)
        self.lookup = self.enter_patch("fetch_catalog", catalog)
        self.provider = self.enter_patch("fetch_ranges", records)
        self.cold = self.enter_patch(
            "prepare_cold", lambda bid, lookup, **kw: nullcontext((lookup(bid), None))
        )
        console = patch.object(tomato, "print", side_effect=AssertionError("无控制台"), create=True)
        console.start()
        self.addCleanup(console.stop)
        self.addCleanup(self.jobs.wait, 5)
        self.addCleanup(self.jobs.stop)

    def enter_patch(self, name, func):
        handle = patch.object(tomato, name, side_effect=func)
        self.addCleanup(handle.stop)
        return handle.start()

    def complete(self, action, expected="done", **options):
        started = self.jobs.start(dict(action=action, **options))
        self.assertTrue(started["busy"])
        self.assertEqual(started["state"], "running")
        self.assertTrue(self.jobs.wait(10))
        state = self.jobs.status()
        self.assertFalse(state["busy"])
        self.assertEqual(state["state"], expected, state)
        self.assertEqual(state["action"], action)
        self.assertGreater(state["started"], 0)
        self.assertGreaterEqual(state["elapsed"], 0)
        self.assertEqual(json.loads(json.dumps(state)), state)
        return state

    def test_idle_and_validation_have_no_filesystem_side_effects(self):
        self.assertEqual(self.jobs.status()["state"], "idle")
        self.assertTrue(self.jobs.wait(0))
        self.assertEqual(self.jobs.stop()["state"], "idle")
        self.assertEqual(self.jobs.pending(), [])
        for invalid in (
            None,
            {},
            dict(action="read"),
            dict(action="import", folder=""),
            dict(action="verify", ids=[123]),
            dict(action="update", ids=[]),
            dict(action="verify", ids=["../123"]),
            dict(action="verify", ids=["2"], all=True),
            dict(action="plan", all=True, recent=-1),
            dict(action="plan", all=True, recent=True),
            dict(action="update", all=True, workers=3),
            dict(action="update", all=True, workers=True),
            dict(action="update", all=True, acceptRemoved="false"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.jobs.start(invalid)
        self.assertFalse(self.home.exists())

    def test_plan_incremental_update_all_verify_and_export_without_console(self):
        state = self.complete("plan", ids=["123"])
        self.assertEqual((state["book"], state["current"], state["total"]), ("123", 0, 4))
        self.provider.assert_not_called()
        state = self.complete("update", ids=["123", "123", "456"], workers=1)
        self.assertEqual((state["book"], state["current"], state["total"]), ("456", 4, 4))
        self.assertEqual(self.cold.call_count, 2)
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(self.provider.call_args.kwargs["workers"], 1)
        self.assertTrue(any("已导出" in message for message in state["logs"]))
        self.assertEqual(len(list((self.home / "TXT").glob("*.txt"))), 2)
        self.assertEqual(self.complete("update", all=True)["total"], 0)
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(self.complete("update", ids=["123"], recent=1)["current"], 1)
        self.assertEqual(self.complete("update", ids=["123"], full=True)["current"], 4)
        self.lookup.reset_mock()
        self.complete("verify", all=True, txt=True)
        self.complete("export", ids=["123"])
        self.lookup.assert_not_called()
        self.assertEqual(self.jobs.pending(), [])

    def test_import_legacy_cache_and_missing_catalog(self):
        folder = self.home.parent
        toc = folder / "目录.json"
        self.complete("import", "failed", folder=str(folder), catalog=str(toc))
        book = catalog("789")
        toc.write_text(json.dumps(book), encoding="utf8")
        (folder / "downloaded_chapters.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in records("789", book["chapters"], [(1, 4)])),
            encoding="utf8",
        )
        state = self.complete("import", folder=str(folder), catalog=str(toc))
        self.assertEqual((state["current"], state["total"]), (4, 4))
        self.complete("verify", ids=["789"], txt=True)
        self.provider.assert_not_called()
        self.lookup.assert_not_called()

    def test_public_task_summary_handles_updates_and_hides_diagnostics(self):
        with DesktopServer(self.home) as desktop:

            def run(action, **options):
                started = desktop.post("run", dict(action=action, ids=["123"], **options))
                self.assertNotIn("logs", started)
                self.assertTrue(desktop.jobs.wait(8))
                task = desktop.post("job", {})
                self.assertEqual(task, desktop.post("shelf", {})["job"])
                self.assertNotIn("logs", task)
                self.assertNotIn("elapsed", task)
                self.assertNotIn("file", json.dumps(task))
                self.assertEqual(task["results"][0]["title"], "示例123")
                return task["results"][0]["message"]

            self.assertIn("下载完成", run("update"))
            self.assertEqual(run("update", recent=0), "已是最新")
            self.assertEqual(run("update", full=True), "已是最新")
            self.assertEqual(run("plan"), "目录已是最新")
            self.assertEqual(run("verify", txt=True), "校验通过")
            self.assertEqual(run("export"), "TXT 已是最新")
            changed = catalog("123")
            changed["chapters"].append(dict(id="1235", title="第5章"))
            self.lookup.side_effect = lambda _: changed
            self.assertEqual(run("plan"), "有 1 章可更新")
            self.assertEqual(run("update"), "已更新 1 章")
            report = json.loads((self.home / "报告" / "123-update.json").read_text(encoding="utf8"))
            self.assertEqual(report["stats"]["new"], 1)
            self.assertIn("file", report["export"])

    def test_missing_export_suggests_remedy_without_disclosing_paths(self):
        self.complete("update", ids=["123"])
        self.lookup.reset_mock()
        next((self.home / "TXT").glob("*.txt")).unlink()
        result = self.complete("verify", "failed", ids=["123"], txt=True)["results"][0]
        self.assertEqual(result["state"], "failed")
        self.assertIn("请先导出", result["message"])
        self.assertNotIn(str(self.home), result["message"])
        self.lookup.assert_not_called()

    def test_cancel_retains_drafts_and_clicking_retry_resumes(self):
        paused, release, closed = threading.Event(), threading.Event(), threading.Event()

        def blocking(bid, entries, ranges, **kw):
            try:
                yield next(records(bid, entries, ranges))
                paused.set()
                release.wait(5)
                kw["checkpoint"]()
            finally:
                closed.set()

        self.provider.side_effect = blocking
        self.jobs.start(dict(action="update", ids=["123", "456"]))
        try:
            self.assertTrue(paused.wait(5))
            self.assertFalse(self.jobs.wait(0))
            snapshot = self.jobs.status()
            self.assertEqual((snapshot["current"], snapshot["total"]), (1, 4))
            snapshot["logs"].clear()
            self.assertTrue(self.jobs.status()["logs"])
            with self.assertRaises(RuntimeError):
                self.jobs.start(dict(action="verify", all=True))
            self.assertEqual(self.jobs.stop()["state"], "stopping")
            self.assertEqual(self.jobs.stop()["state"], "stopping")
        finally:
            release.set()
        self.assertTrue(self.jobs.wait(5))
        self.assertEqual(self.jobs.stop()["state"], "cancelled")
        self.assertTrue(closed.is_set())
        self.assertEqual(self.jobs.pending(), [dict(id="123", count=1)])
        self.assertEqual(ReaderStore(self.home).books(), [])
        self.lookup.assert_called_once_with("123")
        self.provider.side_effect = records
        resumed = self.complete("update", ids=["123"])
        self.assertEqual((resumed["current"], resumed["total"]), (3, 3))
        self.assertEqual(self.jobs.pending(), [])
        self.assertEqual(ReaderStore(self.home).books()[0]["total"], 4)

    def test_failure_still_processes_other_selected_books_and_allows_retry(self):
        self.lookup.side_effect = [OSError("测试目录失效"), catalog("456")]
        failed = self.complete("update", "failed", ids=["123", "456"])
        self.assertEqual([r["state"] for r in failed["results"]], ["failed", "done"])
        self.assertNotIn("测试目录失效", failed["results"][0]["message"])
        self.assertTrue(any("测试目录失效" in s for s in failed["logs"]))
        self.assertEqual(ReaderStore(self.home).books()[0]["id"], "456")
        self.lookup.side_effect = catalog
        self.complete("update", ids=["123"])
        self.assertEqual(len(ReaderStore(self.home).books()), 2)

    def test_exclusive_lock_failure_is_visible(self):
        with tomato.exclusive(self.home):
            state = self.complete("update", "failed", ids=["123"])
        self.assertTrue(any("书库正在使用" in s for s in state["logs"]))
        self.lookup.assert_not_called()

    def test_stopped_polling_cancels_active_native_job_before_leaving(self):
        calls = []

        def api(route, data=None, **kwargs):
            calls.append(route)
            if route == "jobs":
                return dict(id=99, book_id="123")
            if route == "jobs?id=99":
                return dict(items=[dict(id=99, book_id="123", state="running")])
            return dict(ok=True)

        def checkpoint():
            if "jobs?id=99" in calls:
                raise CancelledError()

        with patch.object(engine.time, "sleep"), self.assertRaises(CancelledError):
            list(
                engine._run_range(
                    api,
                    self.home,
                    "123",
                    1,
                    1,
                    {"1": "第一章"},
                    self.jobs.log,
                    checkpoint=checkpoint,
                )
            )
        self.assertEqual(calls, ["jobs", "jobs?id=99", "jobs/99/cancel"])
