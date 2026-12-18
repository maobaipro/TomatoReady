"""Windows launcher and CLI for the enhanced Tomato library."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import re
import sqlite3
import sys
from time import perf_counter

from library_plus.catalog import fetch_catalog
from library_plus.engine import fetch_ranges, prepare_cold
from library_plus.files import export, from_cache, read_json, write_json
from library_plus.job_summary import explain_failure, summary
from library_plus.store import Library, ValidationError

HOME = Path(__file__).resolve().parent / "书库"


def number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,23}", value):
        raise ValueError("需要数字书号")
    return value


@contextmanager
def exclusive(root):
    """One updater per library. The OS releases the lock even after a crash."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("书库正在使用，请等待另一个增强版任务完成") from None
        yield


def parser():
    p = argparse.ArgumentParser(description="番茄本地书库增强版 · SQLite、增量追更、逐章校验")
    p.add_argument("--home", type=Path, default=HOME, help="独立书库位置")
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="列出已入库和待续传的书籍")
    reader = actions.add_parser("read", help="本地阅读器，默认继续上次阅读")
    reader.add_argument("book", nargs="?", help="可选书号或导入 TXT 的本地 ID")
    reader.add_argument("--no-browser", action="store_true", help="只打印本机阅读地址，按 Ctrl+C 退出")
    names = dict(
        update="联网更新并导出",
        plan="仅联网对比目录，不获取正文",
        verify="离线检查书库",
        export="离线校验并导出 TXT",
    )
    for action, label in names.items():
        sub = actions.add_parser(action, help=label)
        sub.add_argument("--verbose", action="store_true", help="显示技术细节和报告路径")
        sub.add_argument("ids", nargs="*", help="数字书号，多个用空格分隔")
        sub.add_argument("--all", action="store_true", help="处理所有已入库书籍")
        if action in ("update", "plan"):
            sub.add_argument(
                "--recent",
                type=int,
                default=None,
                metavar="N",
                help="强制复核末尾 N 项，设 0 仅补变化项。省略时末尾 3 项每 24 小时复核一次",
            )
            sub.add_argument("--full", action="store_true", help="强制重新获取全部正文用于核对")
        if action == "update":
            sub.add_argument(
                "--workers",
                type=int,
                choices=(1, 2),
                default=2,
                help="全书下载线程数，默认 2。增量和不足 60 项的小书始终使用 1",
            )
            sub.add_argument(
                "--mark-private",
                action="store_true",
                help="将个别无法显示的私用区字形标记为缺字并在报告中警告",
            )
            sub.add_argument(
                "--accept-removed", action="store_true", help="接受目录移除旧 ID，保留原先导出的 TXT"
            )
        if action == "verify":
            sub.add_argument("--txt", action="store_true", help="同时核验已导出的 TXT")
    imp = actions.add_parser("import", help="用 v2.5.2 缓存和有序目录离线入库")
    imp.add_argument("--verbose", action="store_true", help="显示技术细节和报告路径")
    imp.add_argument("folder", type=Path, help="含 status.json 或 downloaded_chapters.jsonl 的文件夹")
    imp.add_argument("--catalog", type=Path, required=True, help="有序目录 JSON 文件")
    return p


def summarize(info, log=print):
    log(
        f"目录 {info['total']} 项，新增 {info['new']}，改名 {info['renamed']}，"
        f"版本变化 {info['revised']}，移位 {info['moved']}，移除 {info['removed']}，"
        f"损坏 {info['damaged']}，复用 {info['reused']}，断点恢复 {info['resumed']}，"
        f"本次需读 {info['requested']}（含复核 {info['inspected']}）"
    )


def session(db, home, args, bid, cached=None, *, events=None):
    start = perf_counter()
    action = args.action
    report = dict(book_id=bid, action=action)
    dest = home / "报告" / f"{bid}-{action}.json"
    verbose = getattr(args, "verbose", False)
    log = events.log if events else print if verbose else lambda *_: None
    old = db.db.execute("SELECT title FROM books WHERE book_id=?", (bid,)).fetchone()
    title = old[0] if old else ""
    error = None
    engine_options = {}
    if events:
        events.begin_book(bid, title)
        engine_options["checkpoint"] = events.checkpoint
    log(f"\n书号 {bid}")
    lifetime = ExitStack()
    try:
        if action in ("update", "plan", "import"):
            runtime = None
            if action == "update" and args.workers == 1 and not db.has_cache(bid):
                book, runtime = lifetime.enter_context(
                    prepare_cold(bid, fetch_catalog, **engine_options)
                )
            else:
                book = cached if cached is not None else fetch_catalog(bid)
            if number(book["book_id"]) != bid:
                raise ValueError("目录书号不一致")
            title = book["title"]
            if events:
                events.describe(title)
                events.checkpoint()
            log(f"《{book['title']}》　{book['author']}")
            plan = db.plan(book, recent=getattr(args, "recent", 0), force=getattr(args, "full", False))
            summarize(plan.stats, log)
            if events:
                events.progress(0, len(plan.fetch))
            report.update(stats=plan.stats, ranges=plan.ranges)
            if action == "update":
                whole = len(plan.fetch) == len(book["chapters"])
                report["engine_jobs"] = 1 if whole else len(plan.ranges)
                report["workers"] = (
                    args.workers if whole and len(plan.fetch) >= 60 else int(bool(plan.fetch))
                )
                report["parallel_startup"] = runtime is not None
            if action == "plan":
                report["ok"] = True
                return
            if cached is not None:
                provider = from_cache(args.folder, book)
            else:

                def provider(ranges):
                    if not events and not verbose:
                        print(f"{title}　正在下载 {len(plan.fetch):,} 章…", flush=True)
                    return fetch_ranges(
                        bid,
                        book["chapters"],
                        ranges,
                        workers=args.workers,
                        home=home,
                        runtime=runtime,
                        log=log if events or not verbose else lambda msg: print(msg, flush=True),
                        **engine_options,
                    )

            report.update(
                db.sync(
                    plan,
                    events.track(provider, len(plan.fetch)) if events else provider,
                    accept_removed=getattr(args, "accept_removed", False),
                    mark_private=getattr(args, "mark_private", False),
                    online=action == "update",
                )
            )
            log(f"已有条目中正文变化或修复 {report['stats']['body_changes']} 项。")
        else:
            if db.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("SQLite 文件检查未通过")
            report["audit"] = db.audit(bid)
        audit = report["audit"]
        if not audit["ok"]:
            raise ValidationError(audit["problems"])
        warnings = len(audit["problems"])
        log(
            f"《{audit['title']}》校验通过。共 {audit['total']} 项，"
            f"正文 {audit['characters']:,} 个非空白字符，{warnings} 条提醒。"
        )
        if warnings:
            log(f"请在报告中查看需复核条目。{dest}")
        if action != "verify" or args.txt:
            if events:
                events.checkpoint()
            result = export(db, bid, home / "TXT", audit=audit, check_only=action == "verify")
            report["export"] = result
            log(("已导出 " if result["written"] else "文件一致 ") + result["file"])
        report["ok"] = True
    except Exception as exc:
        error = exc
        report.update(ok=False, error=str(exc))
        if isinstance(exc, ValidationError):
            report["problems"] = exc.problems
        raise
    finally:
        lifetime.close()
        report["elapsed"] = round(perf_counter() - start, 3)
        write_json(dest, report)
        log(f"耗时 {report['elapsed']:.2f} 秒。报告见 {dest}")
        if report.get("ok") or error is not None:
            result = summary(report, title, old is not None, error)
            if events:
                events.finish_book(result)
            elif not verbose and not error:
                print(f"{title}　{result['message']}")


def show(db):
    books = db.books()
    for entry in books:
        print(f"{entry['book_id']}　《{entry['title']}》　{entry['author']}　{entry['total']} 项")
    pending = db.db.execute("SELECT book_id, COUNT(*) FROM drafts GROUP BY book_id").fetchall()
    for row in pending:
        print(f"{row[0]}　未发布，已缓存 {row[1]} 项，可重新更新以续传。")
    if not books and not pending:
        print("当前书库为空。")
    return books


def execute(args, *, events=None):
    root = args.home.expanduser().resolve()
    if args.action == "read":
        # Readers use separate state and must not hold the downloader's exclusive lock.
        from library_plus.reader import launch

        return launch(root, args.book, no_browser=args.no_browser)
    with exclusive(root), Library(root / "library.sqlite3") as db:
        if args.action == "list":
            show(db)
            return 0
        if args.action == "import":
            data = json.loads(read_json(args.catalog))
            if isinstance(data, list):
                meta = json.loads(read_json(args.folder / "status.json"))
                data = dict(
                    book_id=str(meta["book_id"]),
                    title=meta["book_name"],
                    author=meta["author"],
                    chapters=data,
                )
            session(db, root, args, number(data["book_id"]), data, events=events)
            return 0
        if bool(args.ids) == args.all:
            raise ValueError("请提供一个或多个书号，或单独使用 --all")
        ids = (
            [b["book_id"] for b in db.books()]
            if args.all
            else list(dict.fromkeys(map(number, args.ids)))
        )
        if not ids:
            raise ValueError("当前书库还没有正式版本")
        failed = 0
        for bid in ids:
            try:
                session(db, root, args, bid, events=events)
            except (RuntimeError, ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
                if events:
                    events.log(f"任务未完成。{exc}")
                    events.checkpoint()
                else:
                    reason = (
                        str(exc)
                        if getattr(args, "verbose", False)
                        else explain_failure(args.action, exc)
                    )
                    print(f"任务未完成。{reason}", file=sys.stderr)
                failed += 1
        return int(bool(failed))


def interactive():
    with exclusive(HOME), Library(HOME / "library.sqlite3") as lib:
        show(lib)
    print("\n1  查看本地书架")
    print("2  输入书号下载或更新，长篇整本用双线程，可选多本")
    print("3  仅检查目录变化")
    print("4  本地校验全部书籍及 TXT")
    print("5  离线导出全部书籍")
    print("6  追更书库全部书籍")
    print("7  单线程下载或续传，适合双线程频繁重试时使用")
    print("8  本地阅读器 · 继续阅读、查看书架或导入 TXT")
    print("0  退出")
    n = input("\n选择操作 > ").strip()
    if n in ("", "0"):
        return None
    if n in ("2", "3", "7"):
        keys = input("请输入书号，多个用空格隔开 > ").replace("，", " ").replace(",", " ").split()
        command = ["plan"] if n == "3" else ["update"]
        if n == "7":
            command.extend(["--workers", "1"])
        return [*command, *[number(k) for k in keys]]
    commands = {
        "1": ["list"],
        "4": ["verify", "--all", "--txt"],
        "5": ["export", "--all"],
        "6": ["update", "--all"],
        "8": ["read"],
    }
    if n not in commands:
        raise ValueError("请输入菜单中的数字")
    return commands[n]


def main(argv):
    try:
        if not argv:
            argv = interactive()
            if not argv:
                return 0
        return execute(parser().parse_args(argv))
    except (KeyboardInterrupt, EOFError):
        print("\n已停止。再次更新会检查已入库的断点。", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, sqlite3.Error, TypeError, KeyError) as exc:
        print(f"任务未完成。{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
