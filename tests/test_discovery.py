"""Offline contract tests for the native search bridge and the reader's media cache."""

from contextlib import nullcontext
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from library_plus import discovery, engine, media, preferences, quality
from library_plus.store import Library

URL = "https://p6-novel-sign.byteimg.com/novel-pic/sample?lk=1&key=2"
RAW = (
    '<h2>开篇</h2><p>春天</p><p class="picture"><img src="'
    + URL.replace("&", "&amp;")
    + '"/></p><p>远山</p>'
)


class DiscoveryTests(unittest.TestCase):
    def test_mixed_share_text_respects_book_id_and_order(self):
        bid = "9000000000000000001"
        self.assertEqual(discovery.resolve(f"书号 {bid} 《山间来信》请来看"), [bid])
        self.assertEqual(discovery.resolve(f"来读我的小说：{bid}，试试吧"), [bid])
        self.assertEqual(discovery.resolve("书号：123，Book_ID=456"), ["123", "456"])
        self.assertEqual(
            discovery.resolve(
                "123，https://fanqienovel.com/page/456?foo=123\n"
                "https://changdunovel.com/ug/pages/book-share?share_type=11&aid=1967&book_id=789；123"
            ),
            ["123", "456", "789"],
        )
        for text in (
            "",
            "123abc",
            "https://example.org/page/123",
            f"章节ID：{bid}",
            f"https://fanqienovel.com/reader/{bid}",
            "https://127.0.0.1/t/XYZ/",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                discovery.resolve(text)

    def test_short_links_validate_every_redirect(self):
        url = "https://changdunovel.com/t/E_a-Z9/"
        for location, valid in (
            ("https://www.fqnovel.com/share?bookId=123", True),
            ("https://fanqienovel.com@localhost/page/123", False),
            ("https://127.0.0.1:8888/page/123", False),
        ):
            with patch.object(discovery.urllib.request, "build_opener") as build:
                request = build.return_value.open
                request.side_effect = HTTPError(
                    url, 302, "redirect", {"Location": location}, io.BytesIO()
                )
                if valid:
                    self.assertEqual(discovery.resolve(f"请看 {url} {url}"), ["123"])
                else:
                    with self.assertRaises(ValueError):
                        discovery.resolve(url)
                request.assert_called_once()

    def test_search_preserves_ids_and_normalizes_metadata(self):
        item = dict(
            book_id="9000000000000000001",
            title="原野",
            author="甲",
            raw=dict(
                abstract="简介",
                thumb_url=URL,
                serial_count="12",
                creation_status="0",
                last_chapter_title="终章",
                word_number="34567",
            ),
        )
        api = Mock(return_value=dict(items=[item, item, {}, None]))
        with patch.object(engine, "_workspace", return_value=nullcontext((None, api))):
            (book,) = discovery.search("原野 & 春天")
            self.assertEqual(book["id"], item["book_id"])
            self.assertEqual(
                (book["status"], book["count"], book["latest"]), ("已完结", 12, "终章")
            )
            self.assertEqual((book["summary"], book["cover"]), ("简介", URL))
            self.assertIn("%26", api.call_args.args[0])
            with self.assertRaises(ValueError):
                discovery.search(" ")

    def test_public_preview_and_native_fallback(self):
        page = dict(
            bookId="123",
            bookName="春天",
            author="乙",
            creationStatus=1,
            chapterTotal=8,
            lastChapterTitle="归来",
            thumbUrl=URL,
        )
        with patch.object(discovery.urllib.request, "build_opener") as build:
            response = build.return_value.open.return_value.__enter__.return_value
            response.url = "https://fanqienovel.com/page/123"
            response.headers.get_content_type.return_value = "text/html"
            response.read.return_value = (
                "window.__INITIAL_STATE__ = " + json.dumps({"page": page})
            ).encode()
            info = discovery.preview("123")
            self.assertEqual((info["status"], info["cover"], info["count"]), ("连载中", URL, 8))
            response.read.return_value = b"missing"
            api = Mock(
                return_value=dict(book_id="123", book_name="春天", chapter_count=9, finished=True)
            )
            with patch.object(engine, "_workspace", return_value=nullcontext((None, api))):
                self.assertEqual(discovery.preview("123")["count"], 9)
                with self.assertRaises(ValueError):
                    discovery.preview("999")


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        with Library(self.home / "library.sqlite3") as lib:
            c = dict(id="56", title="开篇")
            plan = lib.plan(dict(book_id="12", title="本地样书", author="甲", chapters=[c]))
            lib.sync(plan, lambda _: [dict(c, content="春天\n远山")])

    def test_offline_misses_do_not_contact_network_or_create_files(self):
        with patch.object(engine, "_workspace", side_effect=AssertionError("未请求联网")):
            self.assertEqual(media.images(self.home, "12", "56"), [])
            self.assertEqual(media.cached_comments(self.home, "12", "56"), {})
            self.assertIsNone(media.cover(self.home, "12"))
            self.assertEqual(media.details(self.home, "12"), {})
            self.assertFalse((self.home / "媒体").exists())
            self.assertIsNone(media.image(self.home, "12", "56", "../../desktop.json"))
            with self.assertRaises(ValueError):
                media.comments(self.home, "12", "56", 2)
            with self.assertRaises(ValueError):
                media.images(self.home, "..", "56", True)
            with self.assertRaises(LookupError):
                media.comments(self.home, "12", "57", 0)

    def test_capture_and_refresh_reuse_signed_links(self):
        self.assertEqual(quality.clean_text(RAW), "开篇\n春天\n【插图】\n远山")
        with patch.object(media, "_download", return_value="") as fetch:
            media.capture(self.home, "12", "56", RAW, preferences.load(self.home))
            fetch.assert_not_called()
        folder = self.home / "媒体" / "12" / "56"
        self.assertEqual(
            json.loads((folder / "images.json").read_text("utf8"))["items"][0]["url"], URL
        )
        self.assertEqual(media.images(self.home, "12", "56"), [])
        self.assertEqual(media._anchors(RAW, "春天\n远山")[1], {0: 0, 1: 1})
        self.assertEqual(media._anchors(RAW, "春天\n远山")[0][0]["paragraph"], 0)
        with self.assertRaises(ValueError):
            media._anchors(RAW, "另一篇文章")
        for url in ("https://evilbyteimg.com/test", "http://localhost/s", "file:///C:/Windows"):
            self.assertEqual(media._address(url), "")

    def test_native_epub_block_wrappers_and_title_do_not_shift_comments(self):
        raw = (
            '<h1 class="chapterTitle1" id="heading_id_2"><blk p_idx="10000">开篇</blk></h1>'
            '<p idx="0"><blk p_idx="0" e_idx="0" e_order="1">春天</blk></p>'
            '<p idx="1"><blk p_idx="1" e_idx="0" e_order="2">远山</blk></p>'
        )
        self.assertEqual(quality.clean_text(raw), "春天\n远山")
        self.assertEqual(media._anchors(raw, "春天\n远山"), ([], {0: 0, 1: 1}))

    def test_refresh_cover_and_illustration_offline_reuse_and_width(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("可选的 Pillow 缩图组件未安装")
        out = io.BytesIO()
        Image.new("RGB", (800, 200), "white").save(out, "PNG")
        preferences.save(self.home, dict(images=True, imageWidth=320, imageLimit=1))
        with (
            patch.object(media.urllib.request, "build_opener") as build,
            patch.object(discovery, "preview", return_value=dict(id="12", cover=URL, title="春天")),
            patch.object(media, "_fetch", return_value=(RAW, {})),
        ):
            result = build.return_value.open.return_value.__enter__.return_value
            result.url = URL
            result.read.return_value = out.getvalue()
            media.details(self.home, "12", True)
            (item,) = media.images(self.home, "12", "56", True)
            self.assertEqual(item["paragraph"], 0)
        self.assertEqual(media.details(self.home, "12")["title"], "春天")
        self.assertEqual(media.images(self.home, "12", "56"), [item])
        data, mime = media.image(self.home, "12", "56", item["filename"])
        self.assertEqual(mime, "image/jpeg")
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.size, (320, 80))
        self.assertEqual(media.cover(self.home, "12")[1], "image/jpeg")

    def test_comments_map_epub_paragraphs_and_do_not_refetch_per_paragraph(self):
        sample = dict(
            text="春风", digg_count=2, user=dict(name="甲", avatar=URL), images=[{"url": URL}]
        )
        paras = {
            "0": dict(
                count=2, detail=dict(reviews=[sample, dict(sample, text="秋风", digg_count=3)])
            ),
            "1": dict(count=1, detail=None),
        }
        prefs = preferences.load(self.home)
        with (
            patch.object(media, "_fetch", return_value=(RAW, dict(paras=paras))) as fetch,
            patch.object(media, "_download", return_value="a" * 32 + ".jpg") as picture,
            patch.object(preferences, "load", return_value=prefs),
        ):
            rows = media.comments(self.home, "12", "56", 0)
            self.assertEqual(rows[0], dict(author="甲", text="秋风", likes=3))
            self.assertEqual(media.cached_comments(self.home, "12", "56"), {0: rows})
            with self.assertRaisesRegex(RuntimeError, "数量"):
                media.comments(self.home, "12", "56", 1)
            prefs.update(images=True)
            media.comments(self.home, "12", "56", 0)
            picture.assert_not_called()
            prefs.update(avatars=True, commentLimit=1)
            (one,) = media.comments(self.home, "12", "56", 0)
            self.assertIn("avatar", one)
            self.assertNotIn("image", one)
            prefs.update(avatars=False, commentImages=True)
            (two,) = media.comments(self.home, "12", "56", 0)
            self.assertNotIn("avatar", two)
            self.assertIn("image", two)
            self.assertEqual(media.cached_comments(self.home, "12", "56"), {0: [two]})
            fetch.assert_called_once()
