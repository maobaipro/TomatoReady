"""Stream verified 1-based chapter ranges from an isolated Tomato 2.5.2 process.

The caller owns persistence. Close the iterator if leaving the loop early so
the current job, private HTTP server and its temporary files are released.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress


_EXE = Path(__file__).resolve().parents[1] / "TomatoNovelDownloader-Win64-v2.5.2.exe"
_SHA256 = "0bfbbcfee5e30e0c18f221b3c007fe18e98e037a39b9123dab3f930d394fda31"
_IDLE_LIMIT = 180


class _Client:
    def __init__(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.addr = f"127.0.0.1:{self.port}"
        self.password = secrets.token_urlsafe(32)

    def __call__(self, route, data=None, *, timeout=10):
        # Direct loopback only. Never send the password through a proxy or redirect.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            headers = {
                "X-Tomato-Password": self.password,
                "Origin": "http://" + self.addr,
                "Content-Type": "application/json",
            }
            body = None if data is None else json.dumps(data).encode()
            conn.request("GET" if data is None else "POST", "/api/" + route, body, headers)
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"下载器 {route} 返回 HTTP {response.status}")
            result = json.load(response)
            if not isinstance(result, dict):
                raise RuntimeError(f"下载器 {route} 返回的格式异常")
            return result
        finally:
            conn.close()


@contextmanager
def _server(root: Path, checkpoint=None, *, interrupt_waits=False):
    if os.name != "nt":
        raise RuntimeError("在线下载需要 Windows 版 Tomato 2.5.2")
    binary = _EXE.read_bytes()
    if hashlib.sha256(binary).hexdigest() != _SHA256:
        raise RuntimeError("Tomato 2.5.2 的 SHA-256 校验失败，未运行")
    # Run a disposable copy so the upstream hotfix check cannot alter the original.
    exe = root / _EXE.name
    exe.write_bytes(binary)
    del binary
    api = _Client()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TOMATO_WEB_")}
    env.update(TOMATO_WEB_ADDR=api.addr, TOMATO_WEB_PASSWORD=api.password, TND_DISABLE_ACCEL="1")
    proc = subprocess.Popen(
        [str(exe), "--server", "--data-dir", str(root)],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # A superseded review request can still be inside the upstream preview call
    # (90 s timeout). Only its private disposable engine may be interrupted here.
    stopped = threading.Event()
    def watch():
        while not stopped.wait(.25):
            try:
                checkpoint()
            except CancelledError:
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.terminate()
                return
    watcher = None
    try:
        if interrupt_waits and checkpoint:
            watcher = threading.Thread(target=watch, daemon=True, name="review-cancellation")
            watcher.start()
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if checkpoint:
                checkpoint()
            if proc.poll() is not None:
                raise RuntimeError(f"下载器启动失败，退出码 {proc.returncode}")
            try:
                status = api("status", timeout=3)
            except ConnectionRefusedError:
                time.sleep(0.3)
                continue
            if (
                status.get("bind_addrs") != [api.addr]
                or not status.get("locked")
                or status.get("version") != "2.5.2"
            ):
                raise RuntimeError("本机下载器监听地址、密码保护或版本不符")
            if not status.get("prewarm_in_progress"):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("等待下载器启动超时")
        yield api
    finally:
        stopped.set()
        if watcher and watcher.is_alive():
            watcher.join()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _configure(api, path: Path, *, workers=1, illustrated=None):
    path.mkdir()
    settings = dict(
        save_path=str(path),
        max_workers=workers,
        use_official_api=True,
        novel_format="txt",
        bulk_files=False,
        auto_clear_dump=False,
        enable_audiobook=False,
        auto_open_downloaded_files=False,
        enable_segment_comments=False,
        preferred_book_name_field="book_name",
        ask_format_after_download=False,
        allow_overwrite_files=False,
    )
    if illustrated:
        # The TXT endpoint can omit inline illustrations entirely.
        settings.update(
            novel_format="epub",
            media_limit_per_chapter=illustrated["imageLimit"],
            media_max_dimension_px=illustrated["imageWidth"],
        )
    if not api("config/full", {**api("config/full"), **settings}).get("ok"):
        raise RuntimeError("无法设置下载器的独立工作目录")
    current = api("config/full")
    if not settings.items() <= current.items():
        raise RuntimeError("下载器设置校验失败")


@contextmanager
def _workspace(checkpoint=None, *, interrupt_waits=False):
    with tempfile.TemporaryDirectory(prefix="tomato-") as work:
        root = Path(work).resolve()
        with _server(root, checkpoint=checkpoint, interrupt_waits=interrupt_waits) as api:
            yield root, api


@contextmanager
def prepare_cold(book_id, lookup, *, checkpoint=None):
    """Overlap public catalog I/O and native startup, without concurrent book jobs."""
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="catalog") as pool:
        future = pool.submit(lookup, book_id)
        with _workspace(checkpoint) as runtime:
            yield future.result(), runtime


def _read_journal(file: Path, offset: int, final: bool) -> tuple[int, list]:
    if not offset and not file.exists():
        return 0, []
    rows = []
    with file.open("rb") as handle:
        if handle.seek(0, os.SEEK_END) < offset:
            raise RuntimeError("章节记录被意外截断")
        handle.seek(offset)
        for line in handle:
            # A write may stop between bytes of a UTF-8 character.
            if not line.endswith(b"\n"):
                if final:
                    raise RuntimeError("章节记录末尾不完整")
                break
            rows.append(json.loads(line))
            offset += len(line)
    return offset, rows


def _title(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def _run_range(api, path, book_id, start, end, expected, log, *, whole=False, checkpoint=None,
               cache_ready=None, on_poll=None, idle_limit=None):
    idle_limit = _IDLE_LIMIT if idle_limit is None else idle_limit
    if checkpoint:
        checkpoint()
    payload = {"book_id": book_id}
    if not whole:
        payload.update(range_start=start, range_end=end)
    job = api("jobs", payload)
    job_id = job.get("id")
    if type(job_id) is not int or job.get("book_id") != book_id:
        raise RuntimeError("下载器返回的任务与所选书籍不符")
    journal = path / book_id / "downloaded_chapters.jsonl"
    offset = 0
    seen = set()
    last_change = last_log = time.monotonic()
    previous = None
    active = True
    try:
        while True:
            if checkpoint:
                checkpoint()
            jobs = api(f"jobs?id={job_id}")["items"]
            if len(jobs) != 1 or jobs[0].get("id") != job_id or jobs[0].get("book_id") != book_id:
                raise RuntimeError("下载任务丢失或书号不符")
            item = jobs[0]
            state = item["state"]
            if state not in ("queued", "running", "done", "failed", "canceled"):
                raise RuntimeError("下载器返回未知任务状态")
            active = state in ("queued", "running")
            if item.get("book_name_options") or item.get("format_options"):
                raise RuntimeError("下载器正在等待交互选择")
            progress = item.get("progress") or {}
            if progress.get("chapter_total") not in (None, len(expected)):
                raise RuntimeError("下载器选中范围与目录不符，请刷新目录")
            offset, rows = _read_journal(journal, offset, not active)
            for row in rows:
                key = row.get("id")
                if key not in expected or key in seen:
                    raise RuntimeError(f"下载器返回越界或重复的章节 ID {key}")
                if not isinstance(row.get("title"), str) or _title(row["title"]) != _title(
                    expected[key]
                ):
                    raise RuntimeError(f"章节 {key} 的标题与目录不符，请刷新目录")
                if not isinstance(row.get("content"), str) or not row["content"].strip():
                    raise RuntimeError(f"章节 {key} 正文为空")
                seen.add(key)
                yield {"id": key, "title": expected[key], "content": row["content"]}
            # The native job can report unchanged progress while comment files
            # arrive one at a time. Poll only after validating the journal rows.
            extra = on_poll() if on_poll else None
            now = time.monotonic()
            marker = (state, progress, offset, extra)
            if marker != previous:
                last_change, previous = now, marker
            elif now - last_change > idle_limit:
                raise RuntimeError(f"下载任务连续 {idle_limit} 秒无进展，已停止")
            # A private media probe only needs the verified journal and atomic
            # review cache. Stop its disposable job before unrelated EPUB assembly.
            if active and cache_ready and seen == expected.keys() and cache_ready():
                return
            if not active:
                if state != "done":
                    reason = "已取消" if state == "canceled" else "失败"
                    raise RuntimeError(f"下载任务{reason}，已读取 {len(seen)}/{len(expected)} 项")
                if seen != expected.keys():
                    raise RuntimeError(f"下载器报告完成，仍缺少 {len(expected) - len(seen)} 项")
                if whole:
                    history = api("history?limit=1").get("items", [])
                    if not history or history[0].get("book_id") != book_id:
                        raise RuntimeError("未找到当前图书的完成记录")
                    summary = history[0]
                    if (
                        summary.get("success_chapters") != len(expected)
                        or summary.get("failed_chapters") != 0
                    ):
                        raise RuntimeError("引擎统计与全书目录不一致")
                return
            if now - last_log >= 8:
                log(f"目录第 {start}–{end} 项，已收到 {len(seen)}/{len(expected)} 项")
                last_log = now
            time.sleep(0.5)
    finally:
        if active:
            with suppress(Exception):
                api(f"jobs/{job_id}/cancel", {}, timeout=3)


def _validate(book_id, catalog, ranges):
    if not isinstance(book_id, str) or not re.fullmatch(r"[1-9][0-9]{0,23}", book_id):
        raise RuntimeError("需要数字书号")
    keys = set()
    for row in catalog:
        key = row.get("id")
        if not isinstance(key, str) or not key or key in keys:
            raise RuntimeError("目录包含缺失或重复的 ID")
        if not isinstance(row.get("title"), str) or not row["title"].strip():
            raise RuntimeError("目录标题为空")
        keys.add(key)
    selected = set()
    for start, end in ranges:
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(catalog):
            raise RuntimeError(f"目录范围越界 {start}–{end}")
        indexes = range(start, end + 1)
        if not selected.isdisjoint(indexes):
            raise RuntimeError("下载范围重叠")
        selected.update(indexes)


def fetch_ranges(
    book_id: str,
    catalog: list[dict],
    ranges: list[tuple[int, int]],
    *,
    log=print,
    workers=1,
    runtime=None,
    checkpoint=None,
    home=None,
) -> Iterator[dict]:
    """Use one native job for the entire book. Keep partial requests bounded and serial."""
    if not ranges:
        return
    try:
        _validate(book_id, catalog, ranges)
        if type(workers) is not int or workers not in (1, 2):
            raise RuntimeError("下载线程数仅支持 1 或 2")
        # Ranges are disjoint and in bounds after validation, so equality proves coverage.
        whole = sum(end - start + 1 for start, end in ranges) == len(catalog)
        if whole:
            ranges = [(1, len(catalog))]
        actual_workers = workers if whole and len(catalog) >= 60 else 1
        prefs = None
        if home is not None:
            from . import media, preferences

            prefs = preferences.load(home)
        with _workspace(checkpoint) if runtime is None else nullcontext(runtime) as (root, api):
            for i, (start, end) in enumerate(ranges):
                if checkpoint:
                    checkpoint()
                path = root / f"part-{i}"
                _configure(
                    api, path, workers=actual_workers,
                    illustrated=prefs if prefs and prefs["images"] else None,
                )
                if i == 0 and not whole:
                    # v2.5.2 silently treats an out-of-bounds end as the entire book.
                    info = api(f"preview/{book_id}", timeout=90)
                    if info.get("book_id") != book_id or info.get("chapter_count") != len(catalog):
                        raise RuntimeError("下载器与公开目录条目数或书号不符，请刷新目录")
                expected = {r["id"]: r["title"] for r in catalog[start - 1 : end]}
                log(
                    f"读取目录第 {start}–{end} 项，共 {len(expected)} 项，使用 {actual_workers} 个下载线程"
                )
                source = _run_range(
                    api, path, book_id, start, end, expected, log, whole=whole, checkpoint=checkpoint
                )
                try:
                    for row in source:
                        if prefs and "<img" in row["content"].lower():
                            try:
                                media.capture(home, book_id, row["id"], row["content"], prefs)
                            except (OSError, ValueError, AssertionError):
                                log("插图暂未保存，可在阅读时重新加载。")
                        yield row
                finally:
                    source.close()
    except (
        OSError,
        http.client.HTTPException,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
        AttributeError,
        TypeError,
    ) as exc:
        raise RuntimeError(f"下载器执行失败，{exc}") from exc
