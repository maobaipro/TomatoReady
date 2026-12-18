"""Basic host, packaging boundaries, and reader/desktop interoperability."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop import DesktopServer, STATIC
from library_plus.reader import ReaderServer
from library_plus.reader_txt import import_txt


class DesktopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.server = DesktopServer(self.home)
        self.addCleanup(self.server.server_close)

    def test_desktop_assets_are_only_available_in_the_desktop(self):
        html = self.server.asset("index.html")[0].decode()
        self.assertIn('id="desk"', html)
        self.assertIn('id="app" hidden', html)
        self.assertLess(html.index('src="reader.js"'), html.index('src="desk.js"'))
        with ReaderServer(self.home) as simple:
            self.assertNotIn(b"data-desktop", simple.asset("index.html")[0])
            for asset in STATIC:
                self.assertIsNone(simple.asset(asset))
                self.assertTrue(self.server.asset(asset)[0])
        self.assertIsNone(self.server.asset("../desktop.py"))
        self.assertIsNone(self.server.asset("reading.sqlite3"))

    def test_snapshot_updates_book_progress_and_keeps_detailed_anchor(self):
        book = import_txt(
            self.home, "测试.txt", "第一章 开始\n片段\n片段二\n第二章 结束\n尾声。".encode()
        )
        last = self.server.library.catalog(book["id"])[-1]
        msg = dict(
            book=book["id"], chapter=last["id"], client="gui", seq=2, paragraph=0, fraction=0, portion=1
        )
        self.server.save_snapshot({"progress": msg, "settings": {"font": "kai"}})
        self.assertTrue(self.server.post("progress", dict(msg, seq=1, portion=0))["ignored"])
        state = self.server.post("shelf", {})
        current = state["books"][0]
        self.assertEqual(current["lastPos"], book["total"])
        self.assertEqual(current["portion"], 1)
        self.assertEqual(current["progress"]["fraction"], 0)
        self.assertEqual(state["settings"]["font"], "kai")
        with self.assertRaises(ValueError):
            self.server.post("progress", dict(msg, seq=3, portion=1.1))

    def test_filesystem_operations_are_limited_to_fixed_targets_and_native_dialog(self):
        with self.assertRaises(ValueError):
            self.server.post("run", dict(action="import", folder=".", catalog="anything.json"))
        with patch("library_plus.desktop_window.choose_cache", return_value=None):
            self.assertTrue(self.server.post("cache", {})["dismissed"])
        with patch("desktop.os.startfile", create=True) as launch:
            with self.assertRaises(ValueError):
                self.server.post("reveal", dict(location="../"))
            launch.assert_not_called()
            self.server.post("reveal", dict(location="txt"))
            launch.assert_called_once_with(str(self.home / "TXT"))

    def test_close_interlock(self):
        self.assertTrue(self.server.can_close())
        with self.assertRaises(ValueError):
            self.server.post("run", dict(action="export", all=True))
