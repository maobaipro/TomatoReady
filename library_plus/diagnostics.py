"""On-demand probes only. No book contents, local paths or raw logs in results."""
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor

from . import catalog, engine


def _network():
    with socket.create_connection(("fanqienovel.com", 443), timeout=6) as sock:
        with ssl.create_default_context().wrap_socket(sock, server_hostname="fanqienovel.com"):
            return True


def _engine():
    deadline = time.monotonic() + 30
    def checkpoint():
        if time.monotonic() > deadline:
            raise TimeoutError
    with engine._workspace(checkpoint) as (_, api):
        return api("status").get("version") == "2.5.2"


def check():
    # A public edition of 三国演义. Never send a user's library to run diagnostics.
    probes = [
        ("网络连接", _network, "已连接番茄小说", "请检查网络、系统时间或代理设置"),
        ("公开目录", lambda: catalog.fetch_catalog("6838936284967209991")["chapters"],
         "可读取示例作品目录", "示例目录暂不可用，请稍后重试或另选一本书"),
        ("下载引擎", _engine, "本机引擎运行正常", "请重新打开程序，并检查磁盘空间和安全软件提示"),
    ]
    def test(args):
        name, probe, success, failure = args
        try:
            ok = bool(probe())
        except Exception:
            ok = False
        return dict(name=name, ok=ok, message=success if ok else failure)
    with ThreadPoolExecutor(3) as pool:
        return list(pool.map(test, probes))
