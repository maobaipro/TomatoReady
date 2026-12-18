"""Desktop-only operations, using disposable databases and no external services."""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from desktop import DesktopServer
from library_plus import backups, diagnostics, preferences
from library_plus.reader_txt import import_txt
from library_plus.store import Library


class SuiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.home = self.base/"书库"
        self.app = DesktopServer(self.home)
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.jobs.wait, 5)
        self.addCleanup(self.app.jobs.stop)
        self.item = import_txt(self.home, "试读.txt", "第一章 清晨\n钟声\n第二章 晚风\n星星".encode())
        self.book = self.item["id"]
        self.post = self.app.post

    def complete(self, route, obj, state="done"):
        self.post(route, obj)
        self.assertTrue(self.app.jobs.wait(8))
        result = self.post("job", {})
        self.assertNotIn("logs", result)
        self.assertEqual(result["state"],state,result)
        return result

    def test_snapshot_restore_paused_and_local_data_with_rollback_copy(self):
        with Library(self.home/"library.sqlite3") as db:
            entry = dict(book_id="123",title="测试",author="在本机",
                         chapters=[dict(id="1",title="章名")])
            db.sync(db.plan(entry),lambda _: iter([dict(entry["chapters"][0],content="书房"*82)]))
        self.post("pause", dict(book="123",paused=True))
        anchor = dict(book=self.book,chapter="2",paragraph=0,fraction=0.4)
        self.post("mark", dict(**anchor,enabled=True))
        self.post("progress", dict(**anchor,client="reader",seq=1))
        self.post("settings",{"theme":"dark"})
        with patch("library_plus.desktop_window.choose_path",return_value=self.base):
            self.complete("backup",{})
        path = next(self.base.glob("*.zip"))
        self.post("remove-import",{"book":self.book})
        with patch("library_plus.desktop_window.choose_path",return_value=path):
            summary=self.post("restore-preview",{})
        self.assertEqual((summary["books"],summary["chapters"],summary["marks"]),(2,3,1))
        with self.assertRaises(ValueError):
            self.post("restore",{"token":"not-previewed"})
        self.complete("restore",{"token":summary["token"]})
        self.assertEqual(self.app.jobs.paused(),{"123"})
        self.assertEqual(self.app.library.marks(self.book)[0]["chapter"],"2")
        shelf = self.post("shelf",{})
        self.assertEqual(shelf["settings"]["theme"],"dark")
        self.assertEqual(shelf["books"][0]["progress"]["fraction"],0.4)
        old=self.app.jobs.output_dir/"reading.sqlite3"
        with closing(sqlite3.connect(old)) as db:
            self.assertEqual(db.execute("select count(*) from local_books").fetchone(),(0,))

    def test_corrupt_payload_is_never_installed(self):
        src=backups.backup(self.home,self.base,self.app.jobs)
        dest=self.base/"损坏.zip"
        with zipfile.ZipFile(src) as z, zipfile.ZipFile(dest,"w") as out:
            out.writestr("manifest.json",z.read("manifest.json"))
            out.writestr("reading.sqlite3",b"bad")
        with self.assertRaises(ValueError):
            backups.restore(self.home,dest,backups.preview(dest)["token"],self.app.jobs)
        self.assertEqual(self.app.library.books()[0]["id"],self.book)
        self.assertFalse((self.home/"恢复前备份").exists())

    def test_no_archive_paths_or_user_input_as_destinations(self):
        with self.assertRaises(ValueError):
            self.post("preferences", {"directory":str(self.base)})
        with self.assertRaises(ValueError):
            self.post("run",dict(action="backup",destination=str(self.base)))
        bad=self.base/"other.zip"
        with zipfile.ZipFile(bad,"w") as out:
            out.writestr("manifest.json",json.dumps(dict(version=1,files={"reading.sqlite3":"x"},
                          created="today",chapters=1,books=1,marks=0)))
            out.writestr("reading.sqlite3","")
            out.writestr("../test.txt","")
        with self.assertRaises(ValueError):
            backups.preview(bad)

    def test_local_paths_preferences_and_open_actions(self):
        dest=self.base/"输出"
        dest.mkdir()
        with patch("library_plus.desktop_window.choose_path",return_value=dest):
            self.post("directory",{})
        self.post("preferences",dict(after="file",images=True,commentLimit=7))
        self.assertEqual(preferences.load(self.home)["commentLimit"],7)
        for invalid in (dict(rate=True),dict(imageLimit=0),dict(appearance="invalid"),dict(volume=101)):
            with self.assertRaises(ValueError):
                self.post("preferences",invalid)
        with patch("os.startfile",create=True) as launch:
            self.complete("run",dict(action="publish",book=self.book,formats=["txt"],name="新书名",
                                      directory=str(self.base)))
            path=next(dest.glob("*.txt"))
            self.assertIn("星星",path.read_text("utf-8-sig"))
            launch.assert_called_once_with(str(path))
        self.assertEqual(self.app.library.books()[0]["title"],self.item["title"])

    def test_no_unconfirmed_online_audio(self):
        with patch("library_plus.exports.generate") as generate:
            state=self.complete("run",dict(action="publish",book=self.book,formats=["mp3"],name="书"),"failed")
        generate.assert_not_called()
        self.assertIn("确认",state["results"][0]["message"])

    def test_connection_check_is_explicit_and_does_not_expose_errors(self):
        with patch.object(diagnostics,"_network",side_effect=OSError("private path")) as network, \
             patch.object(diagnostics.catalog,"fetch_catalog",return_value={"chapters":[1]}), \
             patch.object(diagnostics,"_engine",return_value=True):
            self.post("shelf",{})
            network.assert_not_called()
            reports=self.post("diagnose",{})
            self.assertEqual([r["ok"] for r in reports],[False,True,True])
            self.assertNotIn("private",str(reports))

    def test_media_never_accepts_a_local_import_or_arbitrary_path(self):
        with self.assertRaises(ValueError):
            self.post("detail",dict(book=self.book,refresh=True))
        for path in ("media/../../desktop.py","media/123/1/../cover","media/123/2/test.png"):
            self.assertIsNone(self.app.asset(path))
