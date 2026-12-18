"""Public catalog metadata, book-share URLs and native Tomato search."""

from __future__ import annotations

import html
import http.client
import json
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from . import catalog, engine


_HOSTS = {"fanqienovel.com", "fqnovel.com", "changdunovel.com"}
_HOSTS |= {"www." + host for host in _HOSTS}
_LINK = re.compile(r"https?://[^\s\u4e00-\u9fff，、；。！？【】「」《》“”<>'\"(),;]+", re.I)
_ID = re.compile(r"[1-9][0-9]{0,23}")
_MENTION = re.compile(
    r"(?:书号|書號|book_?id|作品(?:编号|ID))\s*[:：=]?\s*([1-9][0-9]{0,23})(?!\d)"
    r"|(?<![\w/.-])([1-9][0-9]{17,19})(?![a-zA-Z0-9_])",
    re.I,
)
_NATIVE = threading.BoundedSemaphore(1)


def _number(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("请输入有效的数字书号或章节 ID")
    return value


def _request(url, accept):
    return urllib.request.Request(
        url, headers={"User-Agent": "TomatoLibraryPlus/1.0", "Accept": accept}
    )


def _share(url):
    """Resolve only known Tomato short links. Validate every hop before sending it."""
    opener = urllib.request.build_opener(catalog._NoRedirect())
    for _ in range(10):
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or parts.netloc.lower() not in _HOSTS:
            raise ValueError("请使用番茄小说的作品页或分享链接")
        for key, value in parse_qsl(parts.query):
            if key.lower() in ("book_id", "bookid"):
                return _number(value)
        page = re.fullmatch(r"/page/([0-9]+)/?", parts.path)
        if page:
            return _number(page[1])
        if not re.fullmatch(r"/t/[A-Za-z0-9_-]+/?", parts.path):
            break
        try:
            with opener.open(_request(url, "text/html"), timeout=10):
                break
        except urllib.error.HTTPError as exc:
            with exc:
                location = exc.headers.get("Location")
                if exc.code not in (301, 302, 303, 307, 308) or not location:
                    raise ValueError("分享链接已失效，请尝试作品页链接") from exc
                url = urljoin(url, location)
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError("暂时无法解析分享链接，请检查网络") from exc
    raise ValueError("未在分享链接中找到书号，请使用作品页链接")


def resolve(text: str) -> list[str]:
    if not isinstance(text, str) or not text.strip() or len(text) > 32768:
        raise ValueError("请输入书号或作品分享链接")
    text = html.unescape(text)
    ids = {}
    links = {}
    offset = 0

    def collect(piece):
        words = [word for word in re.split(r"[\s,，、;；]+", piece) if word]
        if all(_ID.fullmatch(word) for word in words):
            ids.update(dict.fromkeys(words))
        else:
            for match in _MENTION.finditer(piece):
                if not re.search(
                    r"(?:(?:章节|章|段落)\s*(?:id|编号)?|item_?id|chapter_?id)\s*[:：=]?\s*$",
                    piece[: match.start()],
                    re.I,
                ):
                    ids[match[1] or match[2]] = None

    for match in _LINK.finditer(text):
        collect(text[offset : match.start()])
        link = match[0].rstrip(".）】")
        if link not in links:
            links[link] = _share(link)
        ids[links[link]] = None
        offset = match.end()
    collect(text[offset:])
    if not ids:
        raise ValueError("请输入书号或作品分享链接")
    return list(ids)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _integer(value):
    return int(value) if re.fullmatch("[0-9]{1,16}", str(value)) else 0


def _metadata(bid, fields):
    def get(*names):
        return next((fields[n] for n in names if fields.get(n) not in (None, "")), "")

    title = _text(get("title", "bookName", "book_name"))
    if not title:
        raise ValueError("作品信息缺少书名")
    finished = fields.get("finished")
    if type(finished) is bool:
        status = "已完结" if finished else "连载中"
    else:
        status = {"0": "已完结", "1": "连载中"}.get(
            str(get("creation_status", "creationStatus")), ""
        )
    cover = _text(get("thumbUrl", "thumb_url", "detail_page_thumb_url", "cover_url"))
    return dict(
        id=bid,
        title=title,
        author=_text(get("author", "authorName")),
        summary=_text(get("abstract", "description")),
        status=status,
        count=_integer(get("chapterTotal", "chapter_count", "serial_count")),
        latest=_text(get("lastChapterTitle", "last_chapter_title")),
        cover=cover if cover.startswith("https://") else "",
        words=_integer(get("wordNumber", "word_number", "word_count")),
        category=_text(get("category", "pure_category_tags")),
        original=_text(get("original_book_name")),
    )


def search(query: str) -> list[dict]:
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 128:
        raise ValueError("请输入 1 至 128 字的小说名或作者名")
    try:
        with _NATIVE, engine._workspace() as (_, api):
            result = api("search?q=" + quote(query.strip(), safe=""), timeout=40)
    except (OSError, http.client.HTTPException, RuntimeError) as exc:
        raise RuntimeError("暂时无法搜索作品，请检查网络或稍后重试") from exc
    items = result.get("items")
    if not isinstance(items, list):
        raise RuntimeError("当前下载器未提供作品搜索")
    books = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        bid = str(item.get("book_id"))
        if not _ID.fullmatch(bid) or bid in books:
            continue
        raw = item.get("raw")
        try:
            books[bid] = _metadata(bid, {**(raw if isinstance(raw, dict) else {}), **item})
        except ValueError:
            continue
    return list(books.values())


def _public_preview(bid):
    url = "https://fanqienovel.com/page/" + bid
    opener = urllib.request.build_opener(catalog._NoRedirect())
    with opener.open(_request(url, "text/html"), timeout=20) as response:
        if response.url != url or response.headers.get_content_type() != "text/html":
            raise ValueError("作品页响应格式异常")
        data = response.read(catalog._MAX_BYTES + 1)
    if len(data) > catalog._MAX_BYTES:
        raise ValueError("作品页过大")
    source = data.decode("utf-8-sig")
    match = catalog._STATE.search(source)
    if not match:
        raise ValueError("作品页缺少公开信息")
    state, _ = json.JSONDecoder().raw_decode(source, match.end())
    page = state.get("page") if isinstance(state, dict) else None
    if not isinstance(page, dict) or str(page.get("bookId")) != bid:
        raise ValueError("作品页书号不符")
    return _metadata(bid, page)


def preview(bid: str) -> dict:
    _number(bid)
    try:
        return _public_preview(bid)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
    # Some published books have a native listing but no public web page.
    with _NATIVE, engine._workspace() as (_, api):
        info = api("preview/" + bid, timeout=90)
    if str(info.get("book_id")) != bid:
        raise ValueError("预览作品与书号不符")
    data = _metadata(bid, info)
    # v2.5.2 returns a loopback URL. Its origin disappears with the process.
    key = re.fullmatch(r"/api/preview-cover/([0-9a-f]{40})", _text(info.get("cover_url")))
    if key:
        data["coverKey"] = key[1]
    return data
