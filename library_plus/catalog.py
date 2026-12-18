"""Read the ordered catalog from a public Fanqie book page, without fetching any reader pages."""

import json
import re
import urllib.error
import urllib.request
from http.client import HTTPException

_MAX_BYTES = 24 * 1024 * 1024
_STATE = re.compile(r"\bwindow\.__INITIAL_STATE__\s*=\s*")


def _identifier(value, label: str) -> str:
    # IDs often exceed JavaScript's safe integer range. Never round-trip via floats.
    if not isinstance(value, (str, int)) or not re.fullmatch(r"[1-9][0-9]{0,23}", str(value)):
        raise ValueError(f"{label}无效")
    return str(value)


def _text(value, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or re.search(r"[\x00-\x1f\x7f\ud800-\udfff\ufffd]", value)
    ):
        raise ValueError(f"{label}为空或包含非法字符")
    return value.strip()


def parse_catalog(html: str, book_id: str) -> dict:
    """Validate a server-rendered catalog. Chapter labels need not be numeric or unique."""
    book_id = _identifier(book_id, "书号")
    marker = _STATE.search(html)
    if not marker:
        raise ValueError("未找到公开目录数据，可能是验证页或页面结构已更新")
    try:
        # Decode only the inert JSON object, never execute the surrounding JavaScript.
        state, _ = json.JSONDecoder().raw_decode(html, marker.end())
        page = state["page"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("公开目录数据损坏或不完整") from exc
    if not isinstance(page, dict) or _identifier(page.get("bookId"), "目录书号") != book_id:
        raise ValueError("目录书号与请求不符")
    title = _text(page.get("bookName"), "书名")
    author = _text(page.get("author") or page.get("authorName"), "作者")
    volumes = page.get("chapterListWithVolume")
    if page.get("hasFetchDirectory") is False or not isinstance(volumes, list) or not volumes:
        raise ValueError("未加载完整分卷目录")

    chapters, seen = [], set()
    for volume in volumes:
        if not isinstance(volume, list):
            raise ValueError("分卷目录结构异常")
        for row in volume:
            if not isinstance(row, dict):
                raise ValueError("章节数据结构异常")
            cid = _identifier(row.get("itemId"), "章节 ID")
            if cid in seen:
                raise ValueError(f"目录中出现重复章节 ID {cid}")
            seen.add(cid)
            # firstPassTime is initial publication, not a reliable edit timestamp.
            chapters.append({"id": cid, "title": _text(row.get("title"), "章名"), "version": ""})

    total = page.get("chapterTotal")
    if not chapters or str(total) != str(len(chapters)):
        raise ValueError(f"目录不完整，声明 {total} 项，实际 {len(chapters)} 项")
    # The site also lists IDs in reverse order. Use that list only for a membership check.
    ids = page.get("itemIds")
    if ids is not None and (
        not isinstance(ids, list)
        or len(ids) != len(chapters)
        or {_identifier(cid, "索引 ID") for cid in ids} != seen
    ):
        raise ValueError("章节索引与分卷目录不一致")
    return {"book_id": book_id, "title": title, "author": author, "chapters": chapters}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_catalog(book_id: str) -> dict:
    """Fetch only the public catalog. A bad response must never replace a good local catalog."""
    book_id = _identifier(book_id, "书号")
    url = f"https://fanqienovel.com/page/{book_id}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "TomatoLibraryPlus/1.0", "Accept": "text/html"}
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
            if (
                response.status != 200
                or response.url != url
                or response.headers.get_content_type() != "text/html"
            ):
                raise ValueError("目录响应异常，已停止更新")
            data = response.read(_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise OSError(f"目录请求未成功，HTTP {exc.code}") from exc
    except (OSError, HTTPException) as exc:
        raise OSError(f"目录请求失败，{exc}") from exc
    if len(data) > _MAX_BYTES:
        raise ValueError("目录页面超过 24 MiB，已停止更新")
    return parse_catalog(data.decode("utf-8-sig"), book_id)
