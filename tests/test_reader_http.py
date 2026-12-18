"""Loopback-only reader tests with a fresh disposable library per test."""

import http.client
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from library_plus import reader


class ReaderHTTPTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.server = reader.ReaderServer(self.home)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, *, body=None, headers=None, absolute=False):
        target = path if absolute else self.server.prefix + path
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        with closing(conn):
            conn.request("GET" if body is None else "POST", target, body, headers or {})
            response = conn.getresponse()
            payload = response.read()
            self.assertEqual(int(response.getheader("Content-Length")), len(payload))
            if response.headers.get_content_type() == "application/json":
                payload = json.loads(payload)
            return response.status, response.headers, payload

    def api(self, route, obj=None, *, expected=200):
        data = json.dumps(obj, ensure_ascii=False).encode() if obj is not None else None
        headers = {"Origin": self.server.origin, "Content-Type": "application/json"}
        status, _, payload = self.request("api/" + route, body=data, headers=headers)
        self.assertEqual(status, expected, payload)
        if expected >= 400:
            self.assertTrue(payload.get("error"))
        return payload

    def local_book(self):
        # Use explicit IDs distinct from directory positions and duplicate chapter numbers.
        with closing(sqlite3.connect(self.home / "reading.sqlite3")) as db, db:
            db.execute(
                "INSERT INTO local_books(id,title,author,total) VALUES ('txt-test','测试书','测试作者',2)"
            )
            for pos, key in enumerate(("8001", "307"), 1):
                body = f"第一段\n灯火 {pos} 号\n末段"
                db.execute(
                    "INSERT INTO local_chapters(book_id,id,pos,title,body,chars) VALUES (?,?,?,?,?,?)",
                    ("txt-test", key, pos, f"第1章 片段{pos}", body, len("".join(body.split()))),
                )
        return dict(book="txt-test", chapter="307", paragraph=1, fraction=0.375)

    def test_empty_library_and_private_address(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertGreater(self.server.server_port, 0)
        self.assertGreater(len(self.server.prefix), 20)
        for path in ("/", "/api/start", "/another/api/start"):
            self.assertEqual(self.request(path, absolute=True)[0], 403)
        info = self.api("start")
        self.assertEqual(info["books"], [])
        self.assertEqual(info["settings"], reader.DEFAULTS)
        self.assertFalse((self.home / "library.sqlite3").exists())

    def test_only_known_assets_are_served(self):
        assets = self.home / "assets"
        assets.mkdir()
        (assets / "index.html").write_bytes(b"<main>Reader</main>")
        with patch.object(reader, "ASSETS", assets):
            status, headers, payload = self.request("")
            self.assertEqual((status, payload), (200, b"<main>Reader</main>"))
            self.assertEqual(headers.get_content_type(), "text/html")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Frame-Options"], "DENY")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
            for path in ("../reading.sqlite3", "%2e%2e/reading.sqlite3", "reading.sqlite3", "reader.py"):
                with self.subTest(path=path):
                    self.assertIn(self.request(path)[0], (403, 404))

    def test_wrong_host_origin_or_site_is_not_allowed(self):
        for headers in (
            {"Host": "other.invalid"},
            {"Origin": "https://other.invalid"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("api/start", headers=headers)[0], 403)
        for source in (None, "https://other.invalid"):
            headers = {"Content-Type": "application/json"}
            if source is not None:
                headers["Origin"] = source
            self.assertEqual(self.request("api/settings", body=b'{"size":32}', headers=headers)[0], 403)
        self.assertEqual(self.api("start")["settings"], reader.DEFAULTS)

    def test_payload_validation(self):
        headers = {"Origin": self.server.origin, "Content-Type": "application/json"}
        for body in (b"{", b"null", b"[]", b"\xff"):
            with self.subTest(body=body):
                self.assertEqual(self.request("api/settings", body=body, headers=headers)[0], 400)
        self.assertEqual(self.request("api/import", body=b"{}", headers=headers)[0], 415)
        self.assertEqual(
            self.request("api/settings", body=b"{}", headers={"Origin": self.server.origin})[0],
            415,
        )
        self.assertEqual(self.request("api/settings", body=b"x" * 16385, headers=headers)[0], 413)
        self.api("start?" + urlencode({str(i): i for i in range(7)}), expected=400)
        self.api("chapter?book=123", expected=400)
        self.api("catalog?book=123", expected=404)
        self.api("ping", {"client": ""}, expected=400)

    def test_settings_are_persisted_and_reject_invalid_values(self):
        settings = dict(reader.DEFAULTS, theme="dark", font="kai", size=28, line=2.1)
        self.assertEqual(self.api("settings", settings), settings)
        for bad in ({"font": "absent"}, {"size": 99}, {"size": True}, {"spacing": -1}, {"extra": 1}):
            self.api("settings", bad, expected=400)
        self.assertEqual(self.api("start")["settings"], settings)
        self.assertEqual(reader.ReaderStore(self.home).settings(), settings)

    def test_catalog_and_chapter_preserve_real_ids(self):
        self.local_book()
        catalog = self.api("catalog?book=txt-test")
        self.assertEqual([chapter["id"] for chapter in catalog], ["8001", "307"])
        chapter = self.api("chapter?book=txt-test&chapter=307")
        self.assertEqual((chapter["id"], chapter["pos"], chapter["total"]), ("307", 2, 2))
        self.assertEqual(chapter["body"].split("\n")[1], "灯火 2 号")
        self.api("chapter?book=txt-test&chapter=2", expected=404)

    def test_shelf_last_chapter_and_removing_only_imported_copies(self):
        pos = self.local_book()
        self.api("mark", dict(pos, enabled=True))
        self.api("progress", dict(pos, client="reader", seq=1))
        self.assertEqual(self.api("start")["books"][0]["lastTitle"], "第1章 片段2")
        self.api("remove-import", {"book": "1234"}, expected=400)
        self.assertEqual(len(self.api("start")["books"]), 1)
        self.api("remove-import", {"book": pos["book"]})
        self.api("remove-import", {"book": pos["book"]}, expected=404)
        self.assertEqual(self.api("start")["books"], [])
        self.local_book()
        self.assertEqual(self.api("marks?book=txt-test"), [])
        self.assertIsNone(self.api("start")["books"][0]["progress"])
        self.assertFalse((self.home / "library.sqlite3").exists())

    def test_late_scroll_does_not_replace_newer_progress(self):
        pos = dict(self.local_book(), client="tab-A", seq=8)
        saved = self.api("progress", pos)
        for stale in (7, 8):
            ignored = self.api("progress", dict(pos, chapter="8001", seq=stale))
            self.assertTrue(ignored["ignored"])
        self.assertEqual(self.api("start")["books"][0]["progress"], saved)
        newer = self.api("progress", dict(pos, chapter="8001", client="tab-B", seq=1))
        self.assertEqual(newer["chapter"], "8001")
        self.assertEqual(self.api("start")["books"][0]["progress"], newer)

    def test_bad_positions_leave_progress_untouched(self):
        pos = dict(self.local_book(), client="tab", seq=2)
        for bad in (
            {"paragraph": -1},
            {"paragraph": 3},
            {"paragraph": False},
            {"fraction": 1.1},
            {"fraction": "0"},
            {"seq": -1},
            {"seq": True},
            {"client": ""},
            {"chapter": 307},
        ):
            with self.subTest(bad=bad):
                self.api("progress", dict(pos, **bad), expected=400)
        self.api("progress", dict(pos, chapter="absent"), expected=404)
        self.assertIsNone(self.api("start")["books"][0]["progress"])
        self.assertEqual(self.api("progress", pos)["paragraph"], 1)

    def test_bookmark_add_list_remove_by_paragraph(self):
        pos = self.local_book()
        self.api("mark", dict(pos, enabled="yes"), expected=400)
        result = self.api("mark", dict(pos, enabled=True))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["excerpt"], "灯火 2 号")
        self.assertEqual(self.api("mark", dict(pos, enabled=True, fraction=0.9)), result)
        self.api("mark", dict(pos, paragraph=2, enabled=True))
        self.assertEqual(len(self.api("marks?book=txt-test")), 2)
        remaining = self.api("mark", dict(pos, enabled=False))
        self.assertEqual([m["paragraph"] for m in remaining], [2])
        self.assertEqual(self.api("marks?book=txt-test"), remaining)

    def test_search_in_chapter_order(self):
        self.local_book()
        res = self.api("search", dict(book="txt-test", query="灯火"))
        self.assertEqual([(r["chapter"], r["paragraph"]) for r in res], [("8001", 1), ("307", 1)])
        self.assertEqual(self.api("search", dict(book="txt-test", query="%")), [])
        for q in (" ", "长" * 101, None):
            self.api("search", dict(book="txt-test", query=q), expected=400)

    def test_import_through_binary_endpoint_and_reopen(self):
        route = "api/import?" + urlencode({"name": "测试 甲.txt"})
        headers = {"Origin": self.server.origin, "Content-Type": "application/octet-stream"}
        data = "第1章 出发\n第一段正文。\n第2章 归来\n第二段正文。".encode("utf-8-sig")
        with patch.object(reader, "UPLOAD_LIMIT", len(data) - 1):
            self.assertEqual(self.request(route, body=data, headers=headers)[0], 413)
        self.assertEqual(self.request(route, body=b"", headers=headers)[0], 400)
        status, _, result = self.request(route, body=data, headers=headers)
        self.assertEqual(status, 200, result)
        self.assertFalse(result["existing"])
        self.assertEqual(result["total"], 2)
        self.assertTrue(self.request(route, body=data, headers=headers)[2]["existing"])
        self.assertEqual([b["id"] for b in self.api("start")["books"]], [result["id"]])
        chapter = self.api("catalog?book=" + result["id"])[-1]["id"]
        where = urlencode({"book": result["id"], "chapter": chapter})
        self.assertIn("第二段正文", self.api("chapter?" + where)["body"])
        self.assertFalse((self.home / "library.sqlite3").exists())

    def test_closing_a_tab_preserves_other_readers(self):
        for key in ("one", "two"):
            self.assertTrue(self.api("ping", {"client": key})["ok"])
        self.api("close", {"client": "one"})
        self.assertEqual(set(self.server.clients), {"two"})
        active_deadline = self.server.deadline
        self.api("close", {"client": "two"})
        self.assertFalse(self.server.clients)
        self.assertLess(self.server.deadline, active_deadline)
        self.assertGreater(self.server.deadline, time.monotonic())
        self.api("ping", {"client": "new-tab"})
        self.assertGreater(self.server.deadline - time.monotonic(), 60)
