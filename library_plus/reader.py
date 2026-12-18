"""Private offline reader. Only an ephemeral loopback origin serves the bundled assets."""

from __future__ import annotations

import json
import math
import secrets
import sqlite3
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Timer
from urllib.parse import parse_qs, urlsplit

from .reader_store import ReaderStore
from .reader_txt import MAX_BYTES, import_txt


ASSETS = Path(__file__).with_name("reader_ui")
TYPES = {
    "index.html": "text/html",
    "reader.css": "text/css",
    "reader.js": "text/javascript",
    "icon.svg": "image/svg+xml",
}
DEFAULTS = dict(theme="paper", font="song", size=21, line=1.95, width=760, spacing=0.72)
CHOICES = dict(theme={"paper", "white", "leaf", "dark"}, font={"song", "sans", "kai"})
BOUNDS = dict(size=(14, 36), line=(1.4, 2.8), width=(540, 1080), spacing=(0, 1.8))
UPLOAD_LIMIT = MAX_BYTES


def preferences(values):
    result = DEFAULTS.copy()
    for key, value in values.items():
        if key in CHOICES and isinstance(value, str) and value in CHOICES[key]:
            result[key] = value
        elif (
            key in BOUNDS and type(value) in (float, int) and BOUNDS[key][0] <= value <= BOUNDS[key][1]
        ):
            result[key] = value
        else:
            raise ValueError("不支持的阅读设置")
    return result


def identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("缺少有效的图书或章节 ID")
    return value


class ReaderServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, home, book=None):
        self.library = ReaderStore(Path(home))
        self.initial = book
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.clients = {}
        self.revisions = {}
        self.guard = Lock()
        self.deadline = time.monotonic() + 120
        super().__init__(("127.0.0.1", 0), RequestHandler)
        self.timeout = 1
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.url = self.origin + self.prefix

    def ping(self, client, close=False):
        if not isinstance(client, str) or not (1 <= len(client) <= 96):
            raise ValueError("无效页面")
        with self.guard:
            now = time.monotonic()
            self.clients = {k: v for k, v in self.clients.items() if now - v < 300}
            if close:
                self.clients.pop(client, None)
            else:
                self.clients[client] = now
            self.deadline = max(self.clients.values()) + 300 if self.clients else now + 18

    def asset(self, route):
        if route in TYPES:
            return (ASSETS / route).read_bytes(), TYPES[route]
        return None

    def post(self, route, obj):
        storage = self.library
        if route in ("ping", "close"):
            self.ping(obj["client"], route == "close")
            return {"ok": True}
        if route == "settings":
            return storage.save_settings(preferences(obj))
        book = identifier(obj["book"])
        if route == "remove-import":
            with self.guard:
                storage.remove_import(book)
            return {"ok": True}
        if route == "search":
            query = obj["query"]
            if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100:
                raise ValueError("请输入 1 至 100 个字符")
            return storage.search(book, query.strip())
        chapter = identifier(obj["chapter"])
        index = obj["paragraph"]
        ratio = obj["fraction"]
        if (
            type(index) is not int
            or not 0 <= index <= 10000000
            or type(ratio) not in (int, float)
            or not 0 <= ratio <= 1
            or not math.isfinite(ratio)
        ):
            raise ValueError("阅读位置无效")
        if route == "mark":
            if type(obj["enabled"]) is not bool:
                raise ValueError("书签设置无效")
            with self.guard:
                return storage.mark(book, chapter, index, ratio, obj["enabled"])
        if route == "progress":
            # A late scroll request must not overwrite a newer pagehide beacon.
            client = identifier(obj["client"])
            seq = obj["seq"]
            if type(seq) is not int or seq < 0:
                raise ValueError("位置序号无效")
            with self.guard:
                if self.revisions.get(client, -1) >= seq:
                    return {"ignored": True}
                saved = storage.progress(book, chapter, index, ratio, obj.get("portion"))
                self.revisions[client] = seq
                return saved
        raise LookupError("未知操作")


class RequestHandler(BaseHTTPRequestHandler):
    server: ReaderServer
    server_version = "LocalReader"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        # Do not log capability URLs, titles, searches or book contents.
        pass

    def reply(self, payload, code=200, kind="application/json"):
        if not isinstance(payload, bytes):
            payload = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def serve_request(self):
        server = self.server
        url = urlsplit(self.path)
        if (
            self.headers.get("Host") != server.origin[7:]
            or url.netloc
            or url.scheme
            or not url.path.startswith(server.prefix)
            or self.headers.get("Origin", server.origin) != server.origin
            or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")
        ):
            return self.reply({"error": "无法访问此地址"}, 403)
        route = url.path[len(server.prefix) :] or "index.html"
        query = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=6).items()}
        library = server.library
        if self.command == "GET":
            asset = server.asset(route)
            if asset:
                return self.reply(asset[0], kind=asset[1])
            if route == "api/start":
                return self.reply(
                    dict(
                        books=library.books(),
                        settings=preferences(library.settings()),
                        initial=server.initial,
                    )
                )
            if route == "api/catalog":
                return self.reply(library.catalog(identifier(query["book"])))
            if route == "api/chapter":
                return self.reply(
                    library.chapter(identifier(query["book"]), identifier(query["chapter"]))
                )
            if route == "api/marks":
                return self.reply(library.marks(identifier(query["book"])))
            return self.reply({"error": "未找到资源"}, 404)
        if self.headers.get("Origin") != server.origin:
            return self.reply({"error": "操作来源无效"}, 403)
        size = int(self.headers.get("Content-Length", "-1"))
        upload = route == "api/import"
        if not 0 <= size <= (UPLOAD_LIMIT if upload else 16384):
            return self.reply({"error": "文件过大或缺少长度，TXT 上限为 64 MiB"}, 413)
        if self.headers.get_content_type() != (
            "application/octet-stream" if upload else "application/json"
        ):
            return self.reply({"error": "不支持的数据类型"}, 415)
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("未收到完整数据")
        if upload:
            return self.reply(import_txt(library.home, query.get("name", "本地图书.txt"), data))
        if not route.startswith("api/"):
            return self.reply({"error": "未知操作"}, 404)
        obj = json.loads(data.decode("utf8"))
        if not isinstance(obj, dict):
            raise ValueError("请求格式无效")
        return self.reply(server.post(route[4:], obj))

    def do_GET(self):
        try:
            self.serve_request()
        except (ConnectionError, TimeoutError):
            return
        except (KeyError, TypeError, UnicodeError, OverflowError):
            self.reply({"error": "请求缺少信息或格式有误"}, 400)
        except ValueError as exc:
            self.reply({"error": str(exc)}, 400)
        except LookupError as exc:
            self.reply({"error": str(exc)}, 404)
        except (sqlite3.Error, OSError, RuntimeError):
            self.reply({"error": "无法读取本地书库，请检查文件及访问权限后重试"}, 500)

    do_POST = do_GET


def launch(home, book=None, *, no_browser=False):
    with ReaderServer(home, book) as server:
        print(f"本地阅读器已启动。按 Ctrl+C 退出。\n{server.url}", flush=True)
        if no_browser:
            server.serve_forever()
        else:

            def open_window():
                webbrowser.open(server.url, new=2)

            Timer(0.1, open_window).start()
            while time.monotonic() < server.deadline:
                server.handle_request()
    return 0
