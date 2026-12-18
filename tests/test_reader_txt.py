"""No reader test opens an existing book or writes into the user's library."""

from __future__ import annotations

import codecs
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from library_plus.reader_store import ReaderStore
from library_plus.reader_txt import import_txt


class TxtImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = ReaderStore(self.home)

    def load(self, text, filename="故事.txt"):
        item = import_txt(self.home, filename, text.encode("utf-8"))
        key = item["id"]
        chapters = [self.store.chapter(key, c["id"]) for c in self.store.catalog(key)]
        self.assertEqual(item["total"], len(chapters))
        for i, row in enumerate(chapters, 1):
            self.assertEqual(i, row["pos"])
            self.assertEqual(row["chars"], len("".join(row["body"].split())))
        return item, chapters

    def test_existing_export_format_duplicate_numbers_and_zero(self):
        item, rows = self.load(
            "\ufeff《短篇》\r\n作者　小甲\r\n\r\n\r\n"
            "第1章 初见\r\n\r\n　　你好\r\n　　夜 里\r\n\r\n\r\n"
            "第1章 重逢\r\n　　再见\r\n\r\n第0章 感谢单章\r\n谢谢\r\n",
            "短篇（简体·截至第1章）.TXT",
        )
        self.assertEqual((item["title"], item["author"]), ("短篇", "小甲"))
        self.assertEqual([r["title"] for r in rows], ["第1章 初见", "第1章 重逢", "第0章 感谢单章"])
        self.assertEqual([r["body"] for r in rows], ["你好\n夜 里", "再见", "谢谢"])
        self.assertEqual(len({r["id"] for r in rows}), 3)
        self.assertFalse((self.home / "library.sqlite3").exists())

    def test_encodings(self):
        text = "书名：测试书\n作者：李明\n楔子\n昨晚\nChapter 2: More\n秋天"
        samples = (
            text.encode("utf-8-sig"),
            text.encode("gb18030"),
            codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
            codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
        )
        for data in samples:
            with self.subTest(prefix=data[:4]):
                item = import_txt(self.home, "项目.txt", data)
                self.assertEqual(item["id"], "txt-" + sha256(data).hexdigest())
                self.assertEqual((item["title"], item["author"], item["total"]), ("测试书", "李明", 2))
                self.assertEqual(self.store.chapter(item["id"], "2")["body"], "秋天")

    def test_preface_volumes_and_finale(self):
        item, rows = self.load(
            "《甲》 作者：乙\n写在前面\n还有一段\n第一卷 东海\n第一章初见\n这是一场梦。\n"
            "卷二 西山\n第一节课我们都在。\n第一部分又完结。\n序章\n开始\n"
            "尾声\n已经结束\nChapter IV\nBye"
        )
        self.assertEqual(item["author"], "乙")
        self.assertEqual(
            [r["title"] for r in rows],
            ["前言", "第一卷 东海 · 第一章初见", "卷二 西山", "序章", "尾声", "Chapter IV"],
        )
        self.assertEqual(rows[0]["body"], "写在前面\n还有一段")
        self.assertEqual(rows[2]["body"], "第一节课我们都在。\n第一部分又完结。")

    def test_long_unstructured_text_is_preserved(self):
        raw = ("山川。" * 1600 + "远方" * 3300) * 3
        item, rows = self.load(raw)
        self.assertGreater(item["total"], 2)
        self.assertEqual("".join(r["body"].replace("\n", "") for r in rows), raw)
        self.assertTrue(all(0 < len(p) <= 600 for r in rows for p in r["body"].splitlines()))
        self.assertTrue(all(r["chars"] <= 10_000 for r in rows))

    def test_untrusted_path_is_only_a_label(self):
        item, rows = self.load("一段话\n　 第二段   \n", r"C:\other\..\我的随笔.txt")
        self.assertEqual(item["title"], "我的随笔")
        self.assertEqual(rows[0]["body"], "一段话\n第二段")
        self.assertTrue(all(f.name.startswith("reading.sqlite3") for f in self.home.iterdir()))

    def test_repeated_upload_keeps_progress_and_original_title(self):
        data = b"one\ntwo\nthree"
        first = import_txt(self.home, "A.txt", data)
        self.store.progress(first["id"], "1", 1, 0.2)
        again = import_txt(self.home, "B.txt", data)
        self.assertEqual(again, dict(first, existing=True))
        self.assertEqual(len(self.store.books()), 1)
        self.assertEqual(self.store.books()[0]["progress"]["paragraph"], 1)

    def test_concurrent_upload_is_idempotent(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: import_txt(self.home, "A.txt", b"same"), range(4)))
        self.assertEqual(sum(not r["existing"] for r in results), 1)
        self.assertEqual(len(self.store.books()), 1)

    def test_invalid_files_not_published(self):
        for name, data in [
            ("wrong.png", b"normal text"),
            ("zero.txt", b""),
            ("empty.txt", b"\r\n   \t"),
            ("metadata.txt", "《甲》\n作者：乙".encode()),
            ("binary.txt", b"MZ\0abcd"),
            ("pdf.txt", b"%PDF-1.2"),
            ("bom.txt", b"\xff\xfe\x12"),
            ("bad.txt", b"\xff\xff\xff"),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                import_txt(self.home, name, data)
        with patch("library_plus.reader_txt.MAX_BYTES", 8), self.assertRaises(ValueError):
            import_txt(self.home, "limit.txt", b"x" * 9)
        self.assertEqual(self.store.books(), [])

    def test_database_failure_rolls_back_all_rows(self):
        path = self.home / "reading.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                """CREATE TRIGGER simulate_failure BEFORE INSERT ON local_chapters
                          WHEN NEW.pos=2 BEGIN SELECT RAISE(ABORT,'test'); END"""
            )
            with self.assertRaises(sqlite3.IntegrityError):
                self.load("第1章\n春\n第2章\n秋")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM local_chapters").fetchone()[0], 0)
            self.assertEqual(self.store.books(), [])
