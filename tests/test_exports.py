import base64
import importlib.util
import json
import os
import sqlite3
import unittest
import wave
from concurrent.futures import CancelledError
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

from library_plus import audio, preferences
from library_plus.exports import generate
from library_plus.reader_store import ReaderStore
from library_plus.reader_txt import import_txt
from library_plus.store import Library, ValidationError

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class Events:
    def __init__(self, stop=None):
        self.steps = []
        self.stop = stop

    def checkpoint(self):
        if self.stop is not None and self.steps and self.steps[-1][0] >= self.stop:
            raise CancelledError()

    def progress(self, current, total):
        self.steps.append((current, total))


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.out = self.home / "成品"
        self.reader = ReaderStore(self.home)
        data = "《样书》\n作者：测试\n第1章 相遇\n一段文字&符号 <本地>\n另一段\n第1章 相遇\n再次相遇。"
        self.book = import_txt(self.home, "样书.txt", data.encode())["id"]

    def export(self, formats, events=None, **kw):
        return generate(self.home, self.book, self.out, "我的样书", formats, events or Events(), **kw)

    def test_local_text_order_duplicate_numbers_and_no_overwrite(self):
        events = Events()
        text, folder = self.export(["txt", "chapters"], events, start=2, end=2)
        contents = text.read_text(encoding="utf-8-sig")
        self.assertTrue(contents.startswith("《我的样书》"))
        self.assertEqual(contents.count("第1章 相遇"), 2)
        self.assertLess(contents.index("一段文字"), contents.index("再次相遇"))
        self.assertEqual([f.name[:4] for f in sorted(folder.glob("*.txt"))], ["0001", "0002"])
        self.assertEqual(events.steps, [(n, 4) for n in range(5)])
        text.write_text("不要替换", encoding="utf-8")
        second, other = self.export(["txt", "chapters"])
        self.assertNotEqual(second, text)
        self.assertNotEqual(folder, other)
        self.assertEqual(text.read_text(encoding="utf-8"), "不要替换")
        self.assertEqual(self.reader.books()[0]["title"], "样书")

    def test_refuse_damaged_local_and_downloaded_books(self):
        with closing(sqlite3.connect(self.home / "reading.sqlite3")) as db:
            db.execute("UPDATE local_chapters SET chars=1")
            db.commit()
        with self.assertRaises(ValueError):
            self.export(["txt"])
        self.assertFalse(self.out.exists())
        self.book = "345"
        book = dict(
            book_id=self.book,
            title="同步作品",
            author="甲",
            chapters=[dict(id="2", title="第二章"), dict(id="1", title="第一章")],
        )
        with Library(self.home / "library.sqlite3") as lib:
            lib.sync(
                lib.plan(book),
                lambda ranges: [dict(**c, content=c["title"] * 40) for c in reversed(book["chapters"])],
            )
        (path,) = self.export(["txt"])
        contents = path.read_text(encoding="utf-8-sig")
        self.assertLess(contents.index("第二章"), contents.index("第一章"))
        with Library(self.home / "library.sqlite3") as lib:
            lib.db.execute("UPDATE bodies SET body='破损'")
            lib.db.commit()
        with self.assertRaises(ValidationError):
            self.export(["txt"])

    def test_staging_cancelled_and_names_sanitized(self):
        with self.assertRaises(CancelledError):
            self.export(["chapters"], Events(stop=1))
        self.assertEqual(list(self.out.iterdir()), [])
        for name in ("../危险路径", "A:B", "CON", " AUX. ", "a" * 300):
            (path,) = generate(self.home, self.book, self.out, name, ["txt"], Events())
            self.assertEqual(path.parent, self.out)
            self.assertTrue(path.is_file())

    def test_epub_packaging_toc_escaping_local_media_and_comments(self):
        with patch("library_plus.book_formats.media") as media:
            media.cover.return_value = (PNG, "image/png")
            media.images.return_value = [dict(paragraph=0, filename="a.png")]
            media.image.return_value = (PNG, "image/png")
            media.cached_comments.return_value = {
                0: [dict(author="甲", likes=0, text="低赞"), dict(author="乙", likes=5, text="高赞<&")]
            }
            (path,) = self.export(["epub"], comments=True, comment_limit=1)
            self.assertTrue(all(c.kwargs == {"refresh": False} for c in media.images.call_args_list))
        with ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.infolist()[0].filename, "mimetype")
            self.assertEqual(archive.infolist()[0].compress_type, ZIP_STORED)
            self.assertEqual(archive.read("mimetype"), b"application/epub+zip")
            for name in archive.namelist():
                if name.endswith((".xml", ".opf", ".xhtml")):
                    ElementTree.fromstring(archive.read(name))
            self.assertIn('properties="cover-image"', archive.read("OEBPS/content.opf").decode())
            self.assertEqual(archive.read("OEBPS/nav.xhtml").count(b"<li>"), 2)
            body = archive.read("OEBPS/c00001.xhtml").decode()
            self.assertIn("<img", body)
            self.assertIn("高赞&lt;&amp;", body)
            self.assertNotIn("低赞", body)
            self.assertIn("&lt;本地&gt;", body)
        with patch("library_plus.book_formats.media") as media:
            media.cover.return_value = None
            self.export(["epub"], pictures=False)
            media.images.assert_not_called()
            media.cached_comments.assert_not_called()

    def test_cached_images_and_reviews_do_not_trigger_downloads(self):
        self.book = "345"
        book = dict(
            book_id=self.book, title="测试图文", author="甲", chapters=[dict(id="22", title="第一章")]
        )
        with Library(self.home / "library.sqlite3") as lib:
            lib.sync(
                lib.plan(book),
                lambda ranges: [dict(id="22", title="第一章", content="一段测试文字。" * 30)],
            )
        preferences.save(self.home, {"images": True, "commentImages": True, "avatars": True})
        root = self.home / "媒体" / self.book
        folder = root / "22"
        folder.mkdir(parents=True)
        filename = "0" * 32 + ".png"
        (root / filename).write_bytes(PNG)
        (folder / filename).write_bytes(PNG)
        (root / "details.json").write_text(json.dumps(dict(filename=filename)), encoding="utf8")
        (folder / "images.json").write_text(
            json.dumps(dict(items=[dict(paragraph=0, filename=filename)])), encoding="utf8"
        )
        review = dict(author="甲", text="已缓存", likes=1, image=filename, avatar=filename)
        (folder / "comments.json").write_text(json.dumps(dict(items={"0": [review]})), encoding="utf8")
        with patch("socket.socket.connect", side_effect=AssertionError("不应联网")):
            (file,) = self.export(["epub"], comments=True)
        with ZipFile(file) as archive:
            chapter = archive.read("OEBPS/c00001.xhtml").decode()
            self.assertIn("已缓存", chapter)
            self.assertIn("头像", chapter)
            self.assertIn("评论配图", chapter)
            self.assertIn("插图", chapter)
            self.assertEqual(len([name for name in archive.namelist() if name.endswith(".png")]), 1)

    @unittest.skipUnless(
        os.name == "nt" and importlib.util.find_spec("reportlab"), "需要 Windows 中文字体及 reportlab"
    )
    def test_pdf_embeds_chinese_and_illustrations(self):
        with patch("library_plus.book_formats.media") as media:
            media.cover.return_value = (PNG, "image/png")
            media.images.return_value = [dict(paragraph=1, filename="pic.png")]
            media.image.return_value = (PNG, "image/png")
            (path,) = self.export(["pdf"])
        content = path.read_bytes()
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertTrue(content.rstrip().endswith(b"%%EOF"))
        for tag in (b"/FontFile2", b"/Image", b"/Outlines", b"/ToUnicode"):
            self.assertIn(tag, content)

    def test_audio_range_restart_changed_settings_and_corruption(self):
        async def fake(text, target, *args):
            target.write_bytes(b"mock audio")

        with patch("library_plus.audio._mp3", side_effect=fake) as online:
            with self.assertRaises(CancelledError):
                self.export(["mp3"], Events(stop=1))
            (tracks,) = self.export(["mp3"])
            self.assertEqual(online.call_count, 2)
            self.assertEqual(len(list(tracks.glob("*.mp3"))), 2)
            first, second = sorted(tracks.glob("*.mp3"))
            first.write_bytes(b"")
            self.export(["mp3"], start=2, end=2)
            self.assertEqual(online.call_count, 2)
            self.export(["mp3"], start=1, end=1)
            self.assertEqual(online.call_count, 3)
            self.assertEqual(first.stat().st_size, 0)
            self.assertTrue(second.stat().st_size)
            (other,) = self.export(["mp3"], start=2, end=2, volume=50, rate=15)
            self.assertNotEqual(other, tracks)
            self.assertEqual(online.call_count, 4)
            self.assertTrue(next(other.glob("*.mp3")).name.startswith("0002"))
            with self.assertRaises(ValueError):
                self.export(["mp3"], start=0)
            with self.assertRaises(ValueError):
                self.export(["mp3"], volume=101)
            self.assertEqual(online.call_count, 4)

    @unittest.skipUnless(importlib.util.find_spec("edge_tts"), "需要 edge-tts")
    def test_mp3_timeout_proposes_local_fallback_and_no_broken_file(self):
        async def interrupted():
            yield {"type": "audio", "data": b"partial"}
            raise TimeoutError()

        with patch("edge_tts.Communicate") as service:
            service.return_value.stream.return_value = interrupted()
            with self.assertRaisesRegex(ValueError, "离线 WAV"):
                self.export(["mp3"])
        self.assertEqual(list(self.out.rglob("*.mp3")), [])

    @unittest.skipUnless(os.name == "nt" and importlib.util.find_spec("clr"), "需要 Windows 语音组件")
    def test_local_wav_without_network(self):
        if not audio.voices():
            self.skipTest("未安装本机语音包")
        with patch("library_plus.audio._mp3") as online:
            (directory,) = self.export(["wav"], start=2, end=2)
            online.assert_not_called()
        (path,) = list(directory.glob("*.wav"))
        self.assertTrue(path.name.startswith("0002"))
        with wave.open(str(path), "rb") as wav:
            self.assertGreater(wav.getnframes(), 0)
