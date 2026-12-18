"""Offline tests for the Windows range bridge. Never launch the EXE here."""

import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from library_plus import engine
from library_plus.job_summary import explain_failure


CATALOG = [{"id": str(i), "title": f"第{i}章 样本", "version": ""} for i in range(1, 6)]


def record(index):
    c = CATALOG[index - 1]
    return {"id": c["id"], "title": c["title"], "content": f"<p>内容 {index}</p>"}


def line(row):
    return json.dumps(row, ensure_ascii=False).encode("utf8") + b"\n"


class FakeServer:
    def __init__(self):
        self.config = {"api_endpoints": []}
        self.book_id = "123"
        self.count = len(CATALOG)
        self.requests = []
        self.cancelled = False
        self.paths = []
        self.state = "done"
        self.rows = None
        self.progress = None
        self.previews = 0
        self.failures = 0

    def __call__(self, route, data=None, **kwargs):
        if route == "config/full":
            if data is None:
                return dict(self.config)
            self.config = data
            self.paths.append(Path(data["save_path"]))
            return {"ok": True}
        if route == "preview/123":
            self.previews += 1
            return {"book_id": self.book_id, "chapter_count": self.count}
        if route == "history?limit=1":
            return {
                "items": [
                    dict(
                        book_id=self.book_id,
                        success_chapters=self.size - self.failures,
                        failed_chapters=self.failures,
                    )
                ]
            }
        if route == "jobs":
            self.payload = data
            start, end = data.get("range_start", 1), data.get("range_end", self.count)
            self.requests.append((start, end))
            self.size = end - start + 1
            self.id = len(self.requests)
            folder = self.paths[-1] / data["book_id"]
            folder.mkdir()
            rows = self.rows if self.rows is not None else [record(i) for i in range(start, end + 1)]
            (folder / "downloaded_chapters.jsonl").write_bytes(b"".join(map(line, rows)))
            return {"book_id": data["book_id"], "id": self.id}
        if route == f"jobs?id={self.id}":
            return {
                "items": [
                    {
                        "id": self.id,
                        "book_id": self.book_id,
                        "state": self.state,
                        "progress": {"chapter_total": self.progress or self.size},
                    }
                ]
            }
        if route == f"jobs/{self.id}/cancel":
            self.cancelled = True
            return {"ok": True}
        raise AssertionError(route)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeServer()
        guard = patch.object(engine, "_server", return_value=nullcontext(self.api))
        self.server = guard.start()
        self.addCleanup(guard.stop)
        wait = patch.object(engine.time, "sleep")
        wait.start()
        self.addCleanup(wait.stop)

    @staticmethod
    def fetch(ranges, catalog=CATALOG, book_id="123"):
        return engine.fetch_ranges(book_id, catalog, ranges, log=lambda _: None)

    def test_equal_ordinals_preserve_the_catalog_title(self):
        for number, chinese in [
            (0, "零"), (1, "一"), (10, "十"), (11, "十一"), (20, "二十"),
            (101, "一百零一"), (110, "一百一十"), (1001, "一千零一"),
            (1010, "一千零一十"), (1183, "一千一百八十三"), (10001, "一万零一"),
        ]:
            with self.subTest(number=number):
                entry = dict(CATALOG[0], title=f"第{chinese}章　归途")
                self.api.rows = [dict(record(1), title=f"第{number}章 归途")]
                result = list(self.fetch([(1, 1)], [entry, *CATALOG[1:]]))
                self.assertEqual(result, [dict(record(1), title=entry["title"])])

    def test_number_alias_does_not_hide_another_chapter_or_change_in_name(self):
        for title in ("第二章 样本", "第一章 改名", "第一章 样本2", "第一回 样本", "第十十章 样本", None):
            self.api.rows = [dict(record(1), title=title)]
            with self.subTest(title=title), self.assertRaisesRegex(RuntimeError, "标题") as raised:
                list(self.fetch([(1, 1)]))
            message = explain_failure("update", raised.exception)
            self.assertIn("标题", message)
            self.assertNotIn("网络", message)

    def test_empty_or_invalid_ranges_do_not_launch(self):
        self.assertEqual(list(self.fetch([])), [])
        for ranges in [[(2, 1)], [(0, 1)], [(1, 6)], [(1, 2), (2, 5)], [(True, 2)]]:
            with self.subTest(ranges=ranges), self.assertRaises(RuntimeError):
                list(self.fetch(ranges))
        with self.assertRaises(RuntimeError):
            list(self.fetch([(1, 1)], book_id="../123"))
        with self.assertRaises(RuntimeError):
            list(self.fetch([(1, 1)], catalog=[CATALOG[0]] * 2))
        self.server.assert_not_called()

    def test_isolated_disjoint_requests(self):
        ranges = [(1, 2), (4, 4)]
        self.assertEqual(list(self.fetch(ranges)), [record(1), record(2), record(4)])
        self.assertEqual(self.api.requests, ranges)
        self.assertEqual(self.api.config["max_workers"], 1)
        self.assertEqual(len(set(self.api.paths)), 2)
        self.assertFalse(any(path.exists() for path in self.api.paths))
        self.assertEqual(self.api.previews, 1)

    def test_complete_book_single_submission_works_out_of_order(self):
        entries = [dict(id=str(i), title=f"第{i}章") for i in range(1, 2003)]
        self.api.count = len(entries)
        self.api.rows = [dict(c, content=f"第 {c['id']} 项正文") for c in reversed(entries)]
        ranges = [(i, min(i + 239, len(entries))) for i in range(1, len(entries) + 1, 240)]
        self.assertEqual(
            list(engine.fetch_ranges("123", entries, ranges, workers=2, log=lambda _: None)),
            self.api.rows,
        )
        self.assertEqual(self.api.payload, {"book_id": "123"})
        self.assertEqual(self.api.requests, [(1, 2002)])
        self.assertEqual(self.api.previews, 0)
        self.assertEqual(self.api.config["max_workers"], 2)

    def test_single_worker_allowed(self):
        self.api.count = 70
        entries = [dict(id=str(i), title=f"章节{i}") for i in range(70)]
        self.api.rows = [dict(c, content="样本") for c in entries]
        self.assertEqual(
            len(list(engine.fetch_ranges("123", entries, [(1, 70)], workers=1, log=lambda s: None))), 70
        )
        self.assertEqual(self.api.config["max_workers"], 1)
        with self.assertRaises(RuntimeError):
            list(engine.fetch_ranges("123", entries, [(1, 70)], workers=8))

    def test_prepared_server_reused_and_released(self):
        with engine.prepare_cold("123", lambda bid: CATALOG) as (catalog, runtime):
            root, _ = runtime
            result = list(
                engine.fetch_ranges("123", catalog, [(1, 5)], runtime=runtime, log=lambda _: None)
            )
            self.assertEqual(len(result), 5)
            self.server.assert_called_once()
        self.assertFalse(root.exists())

    def test_initialization_cleanup_on_catalog_error(self):
        def bad_lookup(_):
            raise ValueError("bad catalog")

        with self.assertRaisesRegex(ValueError, "bad catalog"):
            with engine.prepare_cold("123", bad_lookup):
                self.fail("failed lookup must not start a download")
        self.assertFalse(self.server.call_args.args[0].exists())

    def test_small_complete_uses_one_worker_and_checks_history(self):
        self.api.failures = 1
        with self.assertRaisesRegex(RuntimeError, "统计"):
            list(self.fetch([(1, 5)]))
        self.assertEqual(self.api.config["max_workers"], 1)
        self.assertEqual(self.api.previews, 0)

    def test_full_catalog_changed_before_job(self):
        self.api.state = "running"
        self.api.progress = 6
        with self.assertRaisesRegex(RuntimeError, "选中范围"):
            list(self.fetch([(1, 5)]))
        self.assertTrue(self.api.cancelled)

    def test_stale_catalog_stops_before_submission(self):
        self.api.count -= 1
        with self.assertRaisesRegex(RuntimeError, "刷新目录"):
            list(self.fetch([(4, 5)]))
        self.assertEqual(self.api.requests, [])

    def test_wrong_range_cancels_active_job(self):
        self.api.state, self.api.progress = "running", 5
        with self.assertRaisesRegex(RuntimeError, "选中范围"):
            list(self.fetch([(1, 1)]))
        self.assertTrue(self.api.cancelled)

    def test_bad_records(self):
        for rows in [
            [record(3)],
            [record(1)] * 2,
            [dict(record(1), title="错误标题")],
            [dict(record(1), content="  ")],
        ]:
            self.api.rows = rows
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                list(self.fetch([(1, 2)]))

    def test_partial_results_survive_failure_and_false_success(self):
        for state in ("failed", "canceled", "done"):
            self.api.rows = [record(1)]
            self.api.state = state
            stream = self.fetch([(1, 2), (4, 5)])
            self.assertEqual(next(stream), record(1))
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                next(stream)
        self.assertEqual(self.api.requests, [(1, 2)] * 3)

    def test_early_close_cancels_and_cleans_up(self):
        self.api.state = "running"
        stream = self.fetch([(1, 2)])
        self.assertEqual(next(stream), record(1))
        stream.close()
        self.assertTrue(self.api.cancelled)
        self.assertFalse(self.api.paths[0].exists())

    def test_stalled_job_cancels(self):
        self.api.state, self.api.rows = "running", []
        with patch.object(engine, "_IDLE_LIMIT", -1), self.assertRaisesRegex(RuntimeError, "无进展"):
            list(self.fetch([(1, 2)]))
        self.assertTrue(self.api.cancelled)

    def test_partial_utf8_line_and_truncated_file(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "rows"
            first, second = line(record(1)), line(record(2))
            cut = second.index("第".encode()) + 1
            path.write_bytes(first + second[:cut])
            offset, rows = engine._read_journal(path, 0, False)
            self.assertEqual((offset, rows), (len(first), [record(1)]))
            with self.assertRaisesRegex(RuntimeError, "末尾不完整"):
                engine._read_journal(path, offset, True)
            path.write_bytes(first + second)
            self.assertEqual(engine._read_journal(path, offset, True)[1], [record(2)])
            path.write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "意外截断"):
                engine._read_journal(path, offset, False)


if __name__ == "__main__":
    unittest.main()
