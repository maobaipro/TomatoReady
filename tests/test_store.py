import copy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from library_plus.files import export, from_cache
from library_plus.store import intervals, Library, ValidationError


def catalog(ids="1234", bid="101"):
    items = [dict(id=k, title="第" + ("1" if k == "2" else k) + "章　篇" + k, version="") for k in ids]
    return dict(book_id=bid, title="小样", author="甲", chapters=items)


def provider(book, changed=None):
    changed = changed or {}

    def generate(ranges):
        # Deliberately deliver out of order, as happens after deferred retries.
        for lo, hi in reversed(ranges):
            for row in reversed(book["chapters"][lo - 1 : hi]):
                k = row["id"]
                body = changed.get(k, "<p>这一节的正文内容</p>" + "<p>" + k * 110 + "</p>")
                yield dict(id=k, title=row["title"], content=body)

    return generate


class LibraryTests(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.lib = Library(self.root / "test.sqlite3")
        self.addCleanup(self.lib.db.close)
        self.book = catalog()

    def load(self, book=None, changed=None, **options):
        book = book or self.book
        return self.lib.sync(self.lib.plan(book, **options), provider(book, changed))

    def test_cached_chapter_number_spelling_preserves_the_directory(self):
        original = catalog("1")
        cached = copy.deepcopy(original)
        cached["chapters"][0]["title"] = "第一章 篇1"
        self.lib.sync(self.lib.plan(original), provider(cached))
        self.assertEqual(next(iter(self.lib.rows("101")))["title"], original["chapters"][0]["title"])
        cached["chapters"][0]["title"] = "第一章 篇一"
        with self.assertRaises(ValidationError):
            self.lib.sync(self.lib.plan(original, force=True), provider(cached))
        self.assertTrue(self.lib.audit("101")["ok"])

    def test_no_op_and_duplicate_chapter_numbers(self):
        self.load()
        calls = []
        out = self.lib.sync(self.lib.plan(self.book), lambda ranges: calls.append(ranges))
        self.assertEqual(calls, [])
        self.assertFalse(out["stats"]["changed"])
        self.assertEqual([r["id"] for r in self.lib.rows("101")], list("1234"))
        self.assertEqual(out["audit"]["total"], 4)

    def test_add_two_and_reorder(self):
        self.load()
        book = catalog("412356")
        plan = self.lib.plan(book)
        self.assertEqual(plan.ranges, [(5, 6)])
        self.assertEqual(plan.stats["reused"], 4)
        self.lib.sync(plan, provider(book))
        self.assertEqual([r["id"] for r in self.lib.rows("101")], list("412356"))
        next_book = catalog("654321")
        self.assertEqual(self.lib.plan(next_book).ranges, [])
        self.load(next_book)
        self.assertEqual([r["id"] for r in self.lib.rows("101")], list("654321"))

    def test_metadata_changes_and_silent_edits(self):
        self.load()
        change = copy.deepcopy(self.book)
        change["chapters"][0]["version"] = "revision 2"
        change["chapters"][2]["title"] = "新标题"
        plan = self.lib.plan(change)
        self.assertEqual(plan.ranges, [(1, 1), (3, 3)])
        self.lib.sync(plan, provider(change))
        result = self.load(change, {"4": "改稿" * 115}, recent=1)
        self.assertEqual(result["stats"]["body_changes"], 1)
        self.assertEqual(self.lib.plan(change, force=True).ranges, [(1, 4)])
        self.assertEqual(self.lib.plan(change, recent=3).ranges, [(2, 4)])

    def test_shrink_and_same_size_replacement(self):
        self.load()
        book = catalog("1245")
        p = self.lib.plan(book)
        self.assertEqual((p.stats["removed"], p.stats["new"]), (1, 1))
        with self.assertRaises(ValueError):
            self.lib.sync(p, provider(book))
        self.assertEqual(self.lib.plan(self.book).ranges, [])
        self.lib.sync(p, provider(book), accept_removed=True)
        self.assertEqual([r["id"] for r in self.lib.rows("101")], list("1245"))

    def test_invalid_catalog(self):
        for book in (catalog(""), catalog("122")):
            with self.assertRaises(ValueError):
                self.lib.plan(book)
        self.load()
        with self.assertRaises(ValueError):
            self.lib.plan(dict(self.book, author="乙"))

    def test_resume_valid_items_after_crash(self):
        def crash(_):
            yield next(provider(self.book)([(2, 2)]))
            raise ConnectionError("test")

        with self.assertRaises(ConnectionError):
            self.lib.sync(self.lib.plan(self.book), crash)
        self.assertEqual(self.lib.books(), [])
        with Library(self.root / "test.sqlite3") as db:
            p = db.plan(self.book)
            self.assertEqual(p.ranges, [(1, 1), (3, 4)])
            self.assertEqual(p.stats["resumed"], 1)
            self.assertTrue(db.sync(p, provider(self.book))["audit"]["ok"])

    def test_empty_and_lost_chapter_preserve_live_edition(self):
        self.load()
        old = export(self.lib, "101", self.root)
        bigger = catalog("1234567")
        with self.assertRaises(ValidationError) as ctx:
            self.lib.sync(self.lib.plan(bigger), lambda _: provider(bigger, {"5": ""})([(5, 6)]))
        self.assertEqual({p["code"] for p in ctx.exception.problems}, {"missing", "empty"})
        self.assertEqual(self.lib.plan(bigger).ranges, [(5, 5), (7, 7)])
        self.assertEqual(old["sha256"], export(self.lib, "101", self.root, check_only=True)["sha256"])
        self.load(bigger)
        self.assertNotEqual(old["sha256"], export(self.lib, "101", self.root)["sha256"])
        self.assertTrue(Path(old["file"]).is_file())

    def test_duplicate_body_rejected_but_recoverable(self):
        with self.assertRaises(ValidationError) as ctx:
            self.load(changed={"1": "相同 正文", "3": "相同\n正文"})
        self.assertIn("duplicate", [p["code"] for p in ctx.exception.problems])
        self.assertEqual(self.lib.plan(self.book).ranges, [(1, 1), (3, 3)])
        self.assertTrue(self.load()["audit"]["ok"])

    def test_fail_on_foreign_extra_or_mismatched_title(self):
        for row in (
            dict(id="99", title="异常", content="正文"),
            dict(id="1", title="异常", content="正文"),
        ):
            with self.assertRaises(ValueError):
                self.lib.sync(self.lib.plan(self.book), lambda _: [row])
        self.assertFalse(self.lib.books())

    def test_corrupt_cached_body_is_repaired(self):
        self.load()
        with self.lib.db:
            self.lib.db.execute(
                "UPDATE bodies SET body='损坏' WHERE sha=(SELECT sha FROM catalog WHERE id='2')"
            )
        self.assertFalse(self.lib.audit("101")["ok"])
        self.assertEqual(self.lib.plan(self.book).ranges, [(2, 2)])
        self.assertTrue(self.load()["audit"]["ok"])

    def test_cross_book_isolation_and_gc(self):
        self.load()
        second = catalog("1234", bid="102")
        self.load(second)
        self.load(second, {"1": "改稿" * 100}, force=True)
        self.assertTrue(self.lib.audit("101")["ok"])
        self.assertEqual(len(self.lib.books()), 2)
        self.assertNotEqual(next(self.lib.rows("101"))["sha"], next(self.lib.rows("102"))["sha"])

    def test_export_roundtrip_and_existing_file_tamper(self):
        self.load()
        item = export(self.lib, "101", self.root)
        p = Path(item["file"])
        self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", p.read_bytes())
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), item["sha256"])
        self.assertFalse(export(self.lib, "101", self.root)["written"])
        p.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            export(self.lib, "101", self.root)
        self.assertEqual(p.read_bytes(), b"changed")

    def test_pua_explicit_marker_only(self):
        bad = provider(self.book, {"2": "正常" * 310 + "\ue485"})
        with self.assertRaises(ValidationError):
            self.lib.sync(self.lib.plan(self.book), bad)
        plan = self.lib.plan(self.book)
        self.assertEqual(plan.ranges, [(2, 2)])
        result = self.lib.sync(plan, bad, mark_private=True)
        self.assertIn("marked_glyph", [e["code"] for e in result["audit"]["problems"]])
        with self.assertRaises(ValidationError):
            self.lib.sync(
                self.lib.plan(self.book, force=True),
                provider(self.book, {"1": "乱码\ue485" * 100}),
                mark_private=True,
            )

    def test_import_partial_tail(self):
        entries = list(provider(self.book)([(1, 4)]))
        (self.root / "status.json").write_text("{", encoding="utf8")
        content = "".join(json.dumps(e) + "\n" for e in entries)
        (self.root / "downloaded_chapters.jsonl").write_bytes(content.encode() + b"{")
        result = self.lib.sync(self.lib.plan(self.book), from_cache(self.root, self.book))
        self.assertEqual(result["audit"]["total"], 4)

    def test_intervals(self):
        self.assertEqual(intervals([1, 2, 3, 5, 6], 2), [(1, 2), (3, 3), (5, 6)])
        self.assertEqual(intervals(range(1, 242)), [(1, 240), (241, 241)])
        self.assertEqual(intervals([]), [])

    def test_automatic_recheck_cooldown(self):
        self.load()
        first = self.lib.plan(self.book, recent=None)
        self.assertEqual(first.ranges, [(2, 4)])
        self.lib.sync(first, provider(self.book), online=True)
        self.assertEqual(self.lib.plan(self.book, recent=None).ranges, [])
        self.assertEqual(self.lib.plan(catalog("123456"), recent=None).ranges, [(5, 6)])
        self.assertEqual(self.lib.plan(self.book, recent=2).ranges, [(3, 4)])
        with self.lib.db:
            self.lib.db.execute("UPDATE recent_checks SET checked_at=checked_at-86400")
        self.assertEqual(self.lib.plan(self.book, recent=None).ranges, [(2, 4)])

    def test_original_engine_placeholder_is_not_a_short_notice(self):
        with self.assertRaises(ValidationError):
            self.load(changed={"4": "[本章下载失败]"})
