"""One-window Windows client for the existing library, jobs and offline reader."""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread, RLock

from library_plus.desktop_jobs import Jobs
from library_plus.reader import ASSETS, ReaderServer, RequestHandler, preferences
from library_plus import preferences as prefs
from library_plus.narration import Narrator
from library_plus.review_queue import ReviewQueue

RESOURCES = Path(__file__).resolve().parent
PROGRAM = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else RESOURCES
STATIC = {
    "desk.js": "text/javascript",
    "desk.css": "text/css",
    "suite.css": "text/css",
    "suite.js": "text/javascript",
    "listening.js": "text/javascript",
    "queue.js": "text/javascript",
    "queue.css": "text/css",
    "mountains.svg": "image/svg+xml",
    "brand.svg": "image/svg+xml",
}


def default_home():
    """Keep a portable library beside the real executable, never in the extraction folder."""
    root = PROGRAM / "书库"
    if root.exists():
        return root
    try:
        root.mkdir(exist_ok=True)
    except PermissionError:
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "番茄书房" / "书库"
    return root


class DesktopRequests(RequestHandler):
    def serve_request(self):
        # Serialize database access during a restore, including GET, progress and file uploads.
        route = self.path[len(self.server.prefix):].partition("?")[0]
        if route in {"api/start","api/shelf","api/import","api/remove-import","api/catalog",
                     "api/chapter","api/marks","api/mark","api/progress","api/settings",
                     "api/search","api/pause","api/narrate"}:
            with self.server.storage_lock:
                return super().serve_request()
        return super().serve_request()


class DesktopServer(ReaderServer):
    def __init__(self, home):
        super().__init__(home)
        self.jobs = Jobs(self.library.home)
        self.RequestHandlerClass = DesktopRequests
        self.storage_lock = RLock()
        self.jobs.restore_guard = lambda: self.storage_lock
        self.jobs.output_dir = None
        self.narrator = Narrator()
        self.reviews = ReviewQueue(self.library.home)
        self.restore_selection = None
        self.probe_lock = Lock()
        self.closing = False
        self.window_lock = Lock()
        self.dialog_lock = Lock()

    @staticmethod
    def task_view(state):
        # Diagnostics stay in the local worker and per-book reports.
        return {
            key: state[key]
            for key in ("busy", "state", "action", "current", "total", "title", "results",
                        "queue", "retryable", "phase") if key in state
        }

    def asset(self, route):
        if route == "index.html":
            page = (ASSETS / route).read_text(encoding="utf8")
            main = (ASSETS / "desk.html").read_text(encoding="utf8")
            extra = "".join(f'<link rel="stylesheet" href="{name}.css">' for name in ("desk","queue","suite"))
            extra += "".join(f'<script defer src="{name}.js"></script>'
                             for name in ("queue","suite","listening","desk"))
            page = page.replace("</head>", extra + "</head>")
            page = page.replace(
                '<body>\n<div id="app">', "<body data-desktop>\n" + main + '\n<div id="app" hidden>'
            )
            return page.encode("utf8"), "text/html"
        if route in STATIC:
            return (ASSETS / route).read_bytes(), STATIC[route]
        if route.startswith("media/"):
            from library_plus import media
            match = re.fullmatch(r"media/([1-9][0-9]{0,23})/cover",route)
            if match:
                return media.cover(self.library.home, match[1])
            match = re.fullmatch(r"media/([1-9][0-9]{0,23})/([1-9][0-9]{0,23})/([0-9a-f]{32}\.(?:jpg|png|webp|gif))",route)
            if match:
                return media.image(self.library.home,*match.groups())
        return super().asset(route)

    def shelf_state(self):
        from library_plus import media
        books = self.library.books()
        paused = self.jobs.paused()
        with closing(
            sqlite3.connect(self.library.path.as_uri() + "?mode=ro", uri=True, timeout=8)
        ) as db:
            counts = dict(db.execute("SELECT book_id,count(*) FROM bookmarks GROUP BY book_id"))
        for item in books:
            item["marks"] = counts.get(item["id"], 0)
            item["paused"] = item["id"] in paused
            if item["id"].isdigit():
                data = media.details(self.library.home, item["id"])
                item["hasCover"] = bool(data.get("filename"))
                item["status"] = data.get("status","")
        return dict(
            books=books,
            settings=preferences(self.library.settings()),
            pending=self.jobs.pending(),
            home=str(self.library.home),
            preferences=prefs.load(self.library.home),
            job=self.task_view(self.jobs.status()),
        )

    def start_job(self, obj):
        with self.window_lock:
            if self.closing:
                raise ValueError("窗口正在关闭")
            try:
                return self.task_view(self.jobs.start(obj))
            except RuntimeError as exc:
                raise ValueError(str(exc)) from exc

    def choose(self, kind):
        from library_plus.desktop_window import choose_path
        from library_plus.backups import preview
        if not self.dialog_lock.acquire(blocking=False):
            raise ValueError("请先完成已打开的文件选择")
        try:
            selection = choose_path(kind)
            if not selection:
                return {"dismissed":True}
            if kind=="backup":
                return self.start_job(dict(action="backup", destination=selection))
            if kind=="restore":
                info = preview(selection)
                self.restore_selection = (selection, info["token"])
                return info
            return prefs.save(self.library.home, {"directory":str(selection)}, native=True)
        finally:
            self.dialog_lock.release()

    def online(self, route, obj):
        from library_plus import discovery, media
        home = self.library.home
        if route in ("resolve","lookup"):
            text = obj.get("text")
            if not isinstance(text,str) or not 1 <= len(text.strip()) <= (3000 if route=="resolve" else 80):
                raise ValueError("请先输入书名、书号或分享内容")
            text = text.strip()
        else:
            bid = obj.get("book")
            if not isinstance(bid,str) or not re.fullmatch("[1-9][0-9]{0,23}",bid):
                raise ValueError("请选择番茄小说作品")
        try:
            if route=="resolve":
                return discovery.resolve(text)
            if route=="lookup":
                return discovery.search(text)
            if route=="detail":
                return media.details(home,bid,refresh=obj.get("refresh") is True)
            cid = obj["chapter"]
            if not isinstance(cid,str) or not re.fullmatch("[1-9][0-9]{0,23}",cid):
                raise ValueError("章节信息不完整")
            if route=="review-focus":
                with self.storage_lock:
                    self.reviews.focus(obj["revision"],bid,cid)
                return {"ok":True}
            with self.storage_lock:
                entry = self.library.chapter(bid,cid)
            if route=="review-counts":
                return self.reviews.counts(bid, cid, entry["body"], obj["revision"],
                                           load=obj.get("load") is True)
            if route=="pictures":
                return media.images(home,bid,cid,refresh=obj.get("refresh") is True)
            paragraph = obj["paragraph"]
            if type(paragraph) is not int or not 0<=paragraph<=entry["body"].count("\n"):
                raise ValueError("请选择正文段落")
            if route=="review-pictures":
                return media.review_pictures(home,bid,cid,paragraph,prefs.load(home))
            return self.reviews.read(bid,cid,entry["body"],paragraph,obj.get("revision"))
        except (ValueError,LookupError):
            raise
        except Exception as exc:
            raise ValueError("服务暂不可用，请稍后重试，或在高级设置中检查连接") from exc

    def post(self, route, obj):
        home = self.library.home
        if route=="review-focus" and not obj.get("book"):
            self.reviews.focus(obj["revision"])
            return {"ok":True}
        if route in ("lookup","resolve","detail","pictures","comments","review-focus","review-pictures","review-counts"):
            return self.online(route, obj)
        if route=="narrate":
            return self.narrator.control(self.library, obj)
        if route=="voices":
            from library_plus.audio import voices
            try:
                return voices("mp3" if obj.get("kind")=="mp3" else "wav")
            except Exception as exc:
                raise ValueError("未能加载语音，请检查 Windows 语音包") from exc
        if route=="preferences":
            updated = prefs.save(home,obj)
            if obj.get("preloadReviews") is False:
                self.reviews.clear()
            return updated
        if route=="titlebar":
            from library_plus.desktop_window import set_titlebar
            set_titlebar(obj.get("dark") is True)
            return {"ok":True}
        if route=="diagnose":
            from library_plus.diagnostics import check
            if not self.probe_lock.acquire(blocking=False):
                raise ValueError("正在检查连接")
            try:
                return check()
            finally:
                self.probe_lock.release()
        if route=="pause":
            return self.jobs.pause(obj["book"],obj["paused"])
        if route=="queue":
            with self.window_lock:
                if self.closing:
                    raise ValueError("窗口正在关闭")
                try:
                    return self.task_view(self.jobs.queue(obj))
                except RuntimeError as exc:
                    raise ValueError(str(exc)) from exc
        if route in ("directory","backup","restore-preview"):
            if route=="directory" and obj.get("reset") is True:
                return prefs.save(home,{"directory":""},native=True)
            return self.choose("restore" if route=="restore-preview" else route)
        if route=="restore":
            choice = self.restore_selection
            if not choice or choice[1] != obj.get("token"):
                raise ValueError("请重新选择备份并确认恢复")
            self.narrator.stop()
            self.reviews.clear()
            state = self.start_job(dict(action="restore",source=choice[0],token=choice[1]))
            self.restore_selection = None
            return state
        if route == "shelf":
            return self.shelf_state()
        if route == "job":
            return self.task_view(self.jobs.status())
        if route == "run":
            if obj.get("action") not in ("update", "plan", "verify", "export","publish","reviews"):
                raise ValueError("请选择有效的书库操作")
            return self.start_job(obj)
        if route=="review-coverage":
            from library_plus import bulk_reviews
            bid = obj.get("book")
            if not isinstance(bid,str) or not re.fullmatch("[1-9][0-9]{0,23}",bid):
                raise ValueError("请先选择下载作品")
            start, end = obj.get("start",1), obj.get("end")
            if type(start) is not int or start < 1 or (
                end is not None and (type(end) is not int or end < start)
            ):
                raise ValueError("请选择有效的章节范围")
            return bulk_reviews.coverage(home, bid, start=start, end=end)
        if route == "stop":
            return self.task_view(self.jobs.stop())
        if route == "cache":
            # Paths are provided by the native dialog, never by web content.
            from library_plus.desktop_window import choose_cache

            if not self.dialog_lock.acquire(blocking=False):
                raise ValueError("请先完成已打开的文件选择")
            try:
                selected = choose_cache()
                if not selected:
                    return {"dismissed": True}
                folder, catalog = selected
                return self.start_job(dict(action="import", folder=str(folder), catalog=str(catalog)))
            finally:
                self.dialog_lock.release()
        if route == "reveal":
            locations = {
                "home": self.library.home,
                "txt": self.library.home / "TXT",
                "reports": self.library.home / "报告",
            }
            selected = obj.get("location")
            if selected == "output" and self.jobs.output_dir and self.jobs.output_dir.is_dir():
                dest = self.jobs.output_dir
            elif selected in locations:
                dest = locations[selected]
                dest.mkdir(exist_ok=True)
            else:
                raise ValueError("未知位置")
            os.startfile(str(dest))
            return {"ok": True}
        if route == "guide":
            name = "LICENSE-Tomato.txt" if obj.get("license") else "docs/guide.md"
            text = (RESOURCES / name).read_text(encoding="utf-8-sig")
            notices = RESOURCES / "notices.txt"
            if obj.get("license") and getattr(sys, "frozen", False):
                text += "\n\n" + notices.read_text(encoding="utf8")
            return {"text": text}
        return super().post(route, obj)

    def server_close(self):
        if hasattr(self,"reviews"):
            self.reviews.clear(close=True)
        super().server_close()

    def can_close(self):
        with self.window_lock:
            if not self.jobs.status()["busy"] and not self.dialog_lock.locked():
                self.closing = True
                self.reviews.clear()
                self.narrator.stop()
                return True
        message("请先完成文件选择，或到下载管理中停止任务。已下载的章节会保留，方便下次续传。")
        return False

    def save_snapshot(self, data):
        try:
            if data.get("progress"):
                self.post("progress", data["progress"])
            if data.get("settings"):
                self.post("settings", data["settings"])
        except (KeyError, TypeError, ValueError, LookupError, sqlite3.Error, OSError) as exc:
            message(f"关闭时最后一次保存未完成。\n{exc}")


def message(text):
    ctypes.windll.user32.MessageBoxW(None, str(text), "番茄书房", 0x00010040)


def run(home):
    from library_plus.desktop_window import run as run_window

    with DesktopServer(home) as server:
        thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            run_window(server.url, server.can_close, server.save_snapshot)
        finally:
            server.narrator.stop()
            server.shutdown()
            thread.join()
            if server.jobs.status()["busy"]:
                server.jobs.stop()
                server.jobs.wait()


def main():
    parser = argparse.ArgumentParser(description="番茄书房")
    parser.add_argument("--home", type=Path, help="自定义书库路径")
    args = parser.parse_args()
    try:
        run(args.home or default_home())
    except Exception as exc:
        if os.name != "nt" or not getattr(sys, "frozen", False):
            raise
        message(
            f"无法启动番茄书房。\n{exc}\n\n请确认书库目录可写，且已安装 Microsoft Edge WebView2 运行时。"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
