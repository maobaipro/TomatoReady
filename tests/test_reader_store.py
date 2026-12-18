"""Tests build throwaway libraries only, including a concurrently updating WAL database."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from library_plus.reader_store import ReaderStore
from library_plus.store import Library


class ReaderStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "本地阅读 #1"
        self.reader = ReaderStore(self.home)

    def downloaded(self):
        with Library(self.home / "library.sqlite3") as db:
            book = dict(
                book_id="70000000000000001",
                title="示例",
                author="甲",
                chapters=[dict(id=i, title="第1章 " + i) for i in ("78", "3")],
            )

            def provider(_):
                for c in reversed(book["chapters"]):
                    yield dict(c, content=f"段落一 {c['id']}\n<span>读书</span> 100%_ABC\n结尾")

            db.sync(db.plan(book), provider)
        return book["book_id"]

    def imported(self):
        with closing(sqlite3.connect(self.reader.path)) as db, db:
            db.execute("INSERT INTO local_books VALUES ('txt-81','本地文本','乙',2)")
            db.executemany(
                "INSERT INTO local_chapters VALUES ('txt-81',?,?,?,?,?)",
                [
                    ("3", 2, "第2章", "重复\n" * 100 + "尾声", 202),
                    ("78", 1, "第1章", "读书\n" + "字" * 120 + "查找" + "字" * 120 + "\n结束", 246),
                ],
            )
        return "txt-81"

    def test_empty_home_does_not_create_downloader_database(self):
        self.assertEqual(self.reader.books(), [])
        for callback, args in (
            (self.reader.chapter, ("72", "81")),
            (self.reader.catalog, ("72",)),
            (self.reader.marks, ("txt-absent",)),
            (self.reader.search, ("txt-absent", "章节")),
        ):
            with self.subTest(method=callback.__name__), self.assertRaises(LookupError):
                callback(*args)
        self.assertFalse((self.home / "library.sqlite3").exists())

    def test_published_books_are_readonly_and_opaque_ids_are_preserved(self):
        bid = self.downloaded()
        path = self.home / "library.sqlite3"
        original = path.read_bytes()
        toc = self.reader.catalog(bid)
        self.assertEqual([r["id"] for r in toc], ["78", "3"])
        self.assertEqual(self.reader.books()[0]["id"], bid)
        self.assertEqual(
            self.reader.books()[0]["chars"],
            sum(self.reader.chapter(bid, c["id"])["chars"] for c in toc),
        )
        self.assertIn("100%_ABC", self.reader.chapter(bid, "3")["body"])
        self.reader.progress(bid, "3", 2, 0.25)
        self.reader.mark(bid, "3", 2, 0.25, True)
        self.assertEqual(original, path.read_bytes())

    def test_read_progress_survives_restart_and_orders_both_sources(self):
        first = self.imported()
        second = self.downloaded()
        saved = self.reader.progress(first, "78", 1, 0.875)
        self.reader.progress(second, "3", 0, 0)
        books = ReaderStore(self.home).books()
        self.assertEqual([r["id"] for r in books], [second, first])
        self.assertEqual(books[1]["progress"], saved)
        self.assertEqual(books[1]["progress"]["chapter"], "78")
        self.assertEqual(books[1]["progress"]["paragraph"], 1)
        self.assertGreater(books[0]["progress"]["updated"], saved["updated"])
        self.assertEqual(books[1]["chars"], 448)

    def test_unchanged_bookmark_is_idempotent_and_ordered(self):
        bid = self.downloaded()
        self.reader.mark(bid, "3", 0, 0.5, True)
        self.reader.mark(bid, "78", 2, 1, True)
        previous = self.reader.mark(bid, "78", 1, 0.33, True)
        now = self.reader.mark(bid, "78", 1, 0, True)
        self.assertEqual(now, previous)
        self.assertEqual(
            [(r["chapter"], r["paragraph"]) for r in now], [("78", 1), ("78", 2), ("3", 0)]
        )
        self.assertIn("读书", now[0]["excerpt"])
        self.assertEqual(self.reader.mark(bid, "78", 1, 0, False), now[1:])
        self.assertEqual(ReaderStore(self.home).marks(bid), now[1:])
        self.assertEqual(self.reader.marks(self.imported()), [])

    def test_bookmarks_and_progress_ignore_withdrawn_chapter(self):
        bid = self.downloaded()
        self.reader.progress(bid, "78", 1, 0)
        self.reader.mark(bid, "78", 1, 0, True)
        self.reader.mark(bid, "3", 1, 0, True)
        with closing(sqlite3.connect(self.reader.library)) as db, db:
            db.execute("DELETE FROM catalog WHERE id='78'")
            db.execute("UPDATE catalog SET pos=1,title='修订标题' WHERE id='3'")
            db.execute("UPDATE books SET total=1")
        self.assertIsNone(self.reader.books()[0]["progress"])
        (only,) = self.reader.marks(bid)
        self.assertEqual((only["title"], only["pos"]), ("修订标题", 1))
        with self.assertRaises(LookupError):
            self.reader.chapter(bid, "78")

    def test_shorter_revision_preserves_removable_bookmark_and_clamps_progress(self):
        bid = self.imported()
        self.reader.progress(bid, "78", 2, 0)
        previous = self.reader.mark(bid, "78", 2, 0, True)
        with closing(sqlite3.connect(self.reader.path)) as db, db:
            db.execute("UPDATE local_chapters SET body='修订' WHERE id='78'")
        self.assertEqual(self.reader.books()[0]["progress"]["paragraph"], 0)
        self.assertEqual(previous, self.reader.marks(bid))
        with self.assertRaises(ValueError):
            self.reader.mark(bid, "78", 2, 0, True)
        self.assertEqual(self.reader.mark(bid, "78", 2, 0, False), [])

    def test_readers_do_not_see_staged_changes(self):
        bid = self.downloaded()
        with closing(sqlite3.connect(self.reader.library)) as other:
            other.execute("UPDATE catalog SET title='正在修改' WHERE id='3'")
            self.assertEqual(self.reader.chapter(bid, "3")["title"], "第1章 3")
            self.reader.progress(bid, "3", 1, 0)
            other.commit()
            self.assertEqual(self.reader.chapter(bid, "3")["title"], "正在修改")
            self.assertEqual(self.reader.books()[0]["progress"]["paragraph"], 1)

    def test_literal_search_paragraph_index_snippet_and_bound(self):
        bid = self.downloaded()
        matches = self.reader.search(bid, "100%_abc")
        self.assertEqual([(r["chapter"], r["paragraph"]) for r in matches], [("78", 1), ("3", 1)])
        self.assertEqual(self.reader.search(bid, "100._abc"), [])
        self.assertEqual(self.reader.search(bid, "' OR 1=1 --"), [])
        txt = self.imported()
        (hit,) = self.reader.search(txt, "查找")
        self.assertEqual((hit["chapter"], hit["paragraph"]), ("78", 1))
        self.assertTrue(hit["excerpt"].startswith("…") and hit["excerpt"].endswith("…"))
        self.assertIn("查找", hit["excerpt"])
        self.assertEqual(len(self.reader.search(txt, "重复", 3)), 3)
        self.assertEqual(len(self.reader.search(txt, "重复", 100)), 80)

    def test_invalid_input_cannot_replace_state(self):
        bid = self.imported()
        self.assertEqual(self.reader.settings(), {})
        data = dict(theme="dark", fontSize=18, custom={"字体": "宋体"})
        self.assertEqual(self.reader.save_settings(data), data)
        for bad in (["bad"], {"size": float("nan")}):
            with self.assertRaises(ValueError):
                self.reader.save_settings(bad)
        self.assertEqual(ReaderStore(self.home).settings(), data)
        for i, f in ((-1, 0), (99, 0), (True, 0), (0, False), (0, 1.1), (0, float("nan"))):
            with self.subTest(i=i, f=f), self.assertRaises(ValueError):
                self.reader.progress(bid, "78", i, f)
        with self.assertRaises(ValueError):
            self.reader.search(bid, "  ")
        with self.assertRaises(ValueError):
            self.reader.mark(bid, "78", 0, 0, "false")
        self.assertIsNone(self.reader.books()[0]["progress"])

    def test_multithread_access_uses_per_call_connections(self):
        bid = self.imported()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: self.reader.mark(bid, "3", i, 0, True), range(12)))
            list(pool.map(lambda i: self.reader.progress(bid, "3", i, 0), range(12)))
        self.assertEqual([row["paragraph"] for row in self.reader.marks(bid)], list(range(12)))
        self.assertIn(self.reader.books()[0]["progress"]["paragraph"], range(12))
