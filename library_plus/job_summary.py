"""User-facing task results. Never include raw exceptions, paths or engine logs."""

from concurrent.futures import CancelledError
import sqlite3

from .store import ValidationError


def explain_failure(action, error):
    text = str(error)
    if isinstance(error, CancelledError):
        return "任务已停止"
    if "书库正在使用" in text:
        return "书库正在更新，请稍后再试"
    if "书库还没有正式版本" in text or "书库中没有" in text:
        return "请先下载这本书"
    if "尚未导出当前版本" in text:
        return "还没有当前版本的 TXT，请先导出"
    if "已有 TXT 字节校验失败" in text:
        return "TXT 和书库内容不一致，请移走旧文件后重新导出"
    if isinstance(error, PermissionError):
        return "无法访问文件，请检查文件是否被占用或目录是否可写"
    if getattr(error, "errno", None) == 28 or getattr(error, "winerror", None) == 112:
        return "磁盘空间不足，请清理后重试"
    if isinstance(error, sqlite3.Error) or "SQLite" in text:
        return "无法读写书库，请关闭其他书库窗口后重试"
    if isinstance(error, ValidationError):
        return "正文校验未通过，请查看报告后重新下载"
    if "新目录少了" in text:
        return "有章节从目录中移除，已保留原版。请先核对目录"
    if "作者与原书不一致" in text:
        return "作者与原书不符，已保留原版"
    if action == "import":
        return "导入失败，请检查缓存和目录文件是否匹配"
    if "标题与目录不符" in text:
        return "章节标题与目录不一致，已停止下载。请刷新目录后重试"
    if "目录" in text or action == "plan":
        return "无法获取完整目录，请检查书号和网络后重试"
    if action == "verify":
        return "未能完成校验，请检查书库文件后重试"
    if action == "export" or "写入" in text or "导出" in text:
        return "导出失败，请检查保存目录后重试"
    return "下载未完成，请稍后重试"


def outcome(report, *, existing):
    """Use the committed result, never the number of chapters queued for a recheck."""
    action = report["action"]
    stats = report.get("stats", {})
    new = stats.get("new", 0)
    if action == "plan":
        if not existing:
            return f"共 {stats['total']:,} 章，可下载"
        if stats.get("removed"):
            return f"目录中少了 {stats['removed']:,} 章，请核对"
        if new:
            return f"有 {new:,} 章可更新"
        if stats.get("damaged"):
            return "部分章节需要重新下载"
        if any(stats.get(k) for k in ("moved", "renamed", "revised")):
            return "目录有变化，可更新"
        return "目录已是最新"
    if action == "verify":
        return "校验通过"
    if action == "export":
        return "已导出 TXT" if report["export"]["written"] else "TXT 已是最新"
    if action == "import":
        return "已导入书架"
    if not existing:
        return f"下载完成，共 {stats['total']:,} 章"
    if new:
        return f"已更新 {new:,} 章"
    if stats.get("body_changes"):
        return f"已修订 {stats['body_changes']:,} 章"
    if stats.get("changed"):
        return "已更新书籍信息"
    return "已是最新"


def summary(report, title, existing, error=None):
    if error is not None:
        state = "cancelled" if isinstance(error, CancelledError) else "failed"
        message = explain_failure(report["action"], error)
    else:
        state = "done"
        message = outcome(report, existing=existing)
    warnings = sum(
        p.get("severity") == "warning" for p in report.get("audit", {}).get("problems", [])
    )
    if warnings and state == "done":
        message += f"，有 {warnings} 处需要检查"
        state = "warning"
    row = dict(book=report.get("book_id", ""), title=title, state=state, message=message)
    if report["action"] == "plan" and state == "done":
        # An automatic tail check alone does not mean that the catalog changed.
        stats = report["stats"]
        row["selectable"] = not stats.get("removed") and (
            not existing
            or any(stats.get(k) for k in ("new", "damaged", "moved", "renamed", "revised"))
        )
    return row
