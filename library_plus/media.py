"""Optional media beside the SQLite library. Ordinary reading never starts the engine."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import re
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing, contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit

from . import catalog, discovery, engine, preferences, quality
from .files import write_json

_MAX_BYTES = 10 * 1024 * 1024
_PICTURE = re.compile(r"[0-9a-f]{32}\.(?:jpg|png|webp|gif)")
_CDN = re.compile(
    r"(?:[a-z0-9-]+\.)+(?:byteimg\.com|fqnovelpic\.com|bytecdn\.cn|toutiaoimg\.com|pstatp\.com)"
)
_LOCKS = [threading.RLock() for _ in range(32)]
_SKIP = re.compile(r"^(?:picture|(?:volume|section|catalog|chapter)-?title)$", re.I)


def _folder(home, bid, cid=None):
    root = Path(home).resolve()
    folder = root / "媒体" / discovery._number(bid)
    if cid is not None:
        folder /= discovery._number(cid)
    if folder.resolve() != folder:
        raise ValueError("媒体目录不能是外部链接")
    return folder


def _lock(folder):
    return _LOCKS[hash(folder) % len(_LOCKS)]


def _read(path):
    try:
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            return {}
        data = json.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _address(url):
    if not isinstance(url, str) or len(url) > 4096:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not _CDN.fullmatch(parts.netloc.lower()):
        return ""
    return parts._replace(scheme="https", fragment="").geturl()


def _mime(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _load(folder, filename):
    if not isinstance(filename, str) or not _PICTURE.fullmatch(filename):
        return None
    path = folder / filename
    try:
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            return None
        data = path.read_bytes()
        mime = _mime(data)
        return (data, mime) if mime else None
    except OSError:
        return None


def _save_picture(folder, data, width):
    if not _mime(data) or len(data) > _MAX_BYTES:
        return ""
    try:
        from PIL import Image
    except ImportError:
        extension = {
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
            "image/gif": "gif",
        }[_mime(data)]
    else:
        try:
            with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as im:
                if im.width * im.height > 24_000_000:
                    return ""
                im.thumbnail((width, 4096))
                out = io.BytesIO()
                if "A" in im.getbands() or "transparency" in im.info:
                    extension = "png"
                    im.convert("RGBA").save(out, "PNG")
                else:
                    extension = "jpg"
                    im.convert("RGB").save(out, "JPEG", quality=88)
                data = out.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError):
            return ""
    if len(data) > _MAX_BYTES:
        return ""
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(data).hexdigest()[:32] + "." + extension
    path = folder / name
    if not path.exists() and not path.is_symlink():
        with path.open("xb") as stream:
            stream.write(data)
    return name


def _download(folder, url, width):
    safe = _address(url)
    if not safe:
        return ""
    try:
        opener = urllib.request.build_opener(catalog._NoRedirect())
        request = discovery._request(safe, "image/jpeg,image/png,image/webp,image/gif")
        with opener.open(request, timeout=12) as response:
            if response.url != safe:
                return ""
            data = response.read(_MAX_BYTES + 1)
        return _save_picture(folder, data, width)
    except urllib.error.HTTPError as exc:
        exc.close()
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return ""


def details(home, bid, refresh=False):
    if isinstance(bid, str) and bid.startswith("txt-"):
        return {}
    folder = _folder(home, bid)
    path = folder / "details.json"
    cached = _read(path)
    if refresh:
        with _lock(folder):
            info = discovery.preview(bid)
            filename = _download(folder, info["cover"], 640)
            key = info.pop("coverKey", "")
            if not filename and re.fullmatch("[0-9a-f]{40}", key):
                root = (
                    Path(tempfile.gettempdir()) / "tomato-novel-downloader" / "webui_preview_cover"
                )
                for ext in (".jpeg", ".jpg"):
                    src = root / (key + ext)
                    if src.is_file() and src.resolve() == src and src.stat().st_size <= _MAX_BYTES:
                        filename = _save_picture(folder, src.read_bytes(), 640)
                        break
            filename = filename or cached.get("filename", "")
            cached = dict(info, filename=filename)
            write_json(path, cached)
    return cached


def cover(home, bid):
    if isinstance(bid, str) and bid.startswith("txt-"):
        return None
    folder = _folder(home, bid)
    return _load(folder, _read(folder / "details.json").get("filename"))


def image(home, bid, cid, filename):
    return _load(_folder(home, bid, cid), filename)


class _Anchors(quality._BodyParser):
    """Track image tags and Tomato comment indices through the normal text cleanup."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.parts.append("\x01")
            self.urls.append(_address(dict(attrs).get("src")))
        super().handle_starttag(tag, attrs)
        if tag == "p":
            classes = (dict(attrs).get("class") or "").split()
            if not any(_SKIP.fullmatch(name) for name in classes):
                self.parts.append("\x02")


def _anchors(raw, body=None):
    raw = quality.without_epub_heading(raw.lstrip("\ufeff"))
    parser = _Anchors()
    parser.feed(raw.replace("\x01", "").replace("\x02", ""))
    parser.close()
    if parser.invalid:
        return [], {}
    pictures, positions = [], {}
    index = paragraph = 0
    urls = iter(parser.urls)
    for line in "".join(parser.parts).splitlines():
        present = bool(
            line.replace("\x01", "").replace("\x02", "").strip(" \t\u3000\xa0\ufeff\u200b")
        )
        for _ in range(line.count("\x01")):
            url = next(urls, "")
            if url:
                pictures.append(dict(paragraph=paragraph, url=url))
        for _ in range(line.count("\x02")):
            if present:
                positions[index] = paragraph
            index += 1
        paragraph += int(present)
    if body is not None:
        # EPUB can contain a heading and illustration-only lines absent from an
        # earlier TXT download. Never put a comment on an unrelated paragraph.
        source = quality.mark_rare_glyphs(quality.clean_text(raw)).split("\n")
        target = body.split("\n")
        if source != target:
            matches = SequenceMatcher(None, source, target, autojunk=False).get_matching_blocks()
            aligned = {a + n: b + n for a, b, size in matches for n in range(size)}
            if not aligned:
                raise ValueError("本地正文与远端内容不同，请先更新此章")
            positions = {i: aligned[p] for i, p in positions.items() if p in aligned}
            for item in pictures:
                p = item["paragraph"]
                nearest = max((k for k in aligned if k <= p), default=min(aligned))
                item["paragraph"] = aligned[nearest]
    return pictures, positions


def _chapter(home, bid, cid):
    db_path = Path(home).resolve() / "library.sqlite3"
    if db_path.is_file():
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT pos,title,body FROM catalog JOIN bodies USING(sha) WHERE book_id=? AND id=?",
                (bid, cid),
            ).fetchone()
            if row:
                return row
    raise LookupError("未在本机下载书库找到这一章")


@contextmanager
def _native_slot(checkpoint):
    while not discovery._NATIVE.acquire(timeout=.2):
        if checkpoint:
            checkpoint()
    try:
        if checkpoint:
            checkpoint()
        yield
    finally:
        discovery._NATIVE.release()


def _enable_reviews(api, prefs, workers=1):
    settings = dict(
        enable_segment_comments=True,
        segment_comments_workers=workers,
        segment_comments_top_n=prefs["commentLimit"],
        download_comment_images=False,
        download_comment_avatars=False,
    )
    if not api("config/full", {**api("config/full"), **settings}).get("ok"):
        raise RuntimeError("原版引擎未能启用段评")


def _fetch(bid, cid, pos, title, prefs, *, reviews=False, checkpoint=None):
    """Ask v2.5.2 for one checked chapter, never an unbounded or stale range."""
    with _native_slot(checkpoint), engine._workspace(checkpoint, interrupt_waits=reviews) as (root, api):
        path = root / "media"
        engine._configure(api, path, illustrated=prefs)
        if checkpoint:
            checkpoint()
        preview = api("preview/" + bid, timeout=90)
        if checkpoint:
            checkpoint()
        if preview.get("book_id") != bid or not 1 <= pos <= discovery._integer(
            preview.get("chapter_count")
        ):
            raise ValueError("远端目录已变化，请先更新此书")
        if reviews:
            _enable_reviews(api, prefs)
        cache = path / bid / "segment_comments" / (cid + ".json")
        def complete():
            doc = _read(cache)
            return (doc.get("chapter_id")==cid and doc.get("book_id")==bid
                    and isinstance(doc.get("paras"),dict))
        rows = list(engine._run_range(api, path, bid, pos, pos, {cid: title}, lambda _: None,
                                      checkpoint=checkpoint, cache_ready=complete if reviews else None,
                                      idle_limit=1800 if reviews else None))
        if len(rows) != 1 or rows[0]["id"] != cid:
            raise ValueError("远端章节已变化，请先更新此书")
        comments = _read(cache) if reviews else {}
        if reviews and (comments.get("chapter_id") != cid or comments.get("book_id") != bid):
            raise RuntimeError("暂时无法获取段评，请稍后重试")
        return rows[0]["content"], comments


def _save_images(folder, pictures, prefs, *, download):
    for entry in pictures[: prefs["imageLimit"]]:
        if download and not _load(folder, entry.get("filename")):
            entry["filename"] = _download(folder, entry["url"], prefs["imageWidth"])
    write_json(folder / "images.json", dict(items=pictures))


def capture(home, bid, cid, raw, prefs):
    """Retain links even when downloading images is turned off."""
    folder = _folder(home, bid, cid)
    if "<img" not in raw.lower():
        return
    pictures, _ = _anchors(raw)
    if pictures:
        with _lock(folder):
            _save_images(folder, pictures, prefs, download=prefs["images"])


def images(home, bid, cid, refresh=False):
    if isinstance(bid, str) and bid.startswith("txt-"):
        return []
    folder = _folder(home, bid, cid)
    prefs = preferences.load(home)
    items = _read(folder / "images.json").get("items", [])
    if refresh:
        with _lock(folder):
            pos, title, body = _chapter(home, bid, cid)
            if items:
                _save_images(folder, items, prefs, download=True)
            if not items or any(not item.get("filename") for item in items[: prefs["imageLimit"]]):
                raw, _ = _fetch(bid, cid, pos, title, prefs)
                pictures, _ = _anchors(raw, body)
                if pictures:
                    _save_images(folder, pictures, prefs, download=True)
                    items = pictures
    return [
        dict(paragraph=item["paragraph"], filename=item["filename"])
        for item in items[: prefs["imageLimit"]]
        if item.get("filename") and _load(folder, item["filename"])
    ]


def _extract(reviews, positions):
    result = {}
    for index, para in reviews.get("paras", {}).items():
        key = positions.get(int(index)) if str(index).isdigit() else None
        if key is None:
            continue
        rows = []
        detail = para.get("detail") or {}
        for review in detail.get("reviews", []):
            user = review.get("user") or {}
            urls = [img.get("url") for img in review.get("images") or [] if isinstance(img, dict)]
            text = discovery._text(review.get("text"))
            if text or urls:
                rows.append(
                    dict(
                        author=discovery._text(user.get("name")) or "读者",
                        text=text or "图片评论",
                        likes=discovery._integer(review.get("digg_count")),
                        avatarUrl=_address(user.get("avatar")),
                        imageUrl=_address(urls[0]) if urls else "",
                    )
                )
        if rows:
            result[str(key)] = sorted(rows, key=lambda row: -row["likes"])
        elif para.get("count"):
            result[str(key)] = None
    return result


def _review_media(prefs):
    if prefs.get("commentImages"):
        yield "image", prefs["imageWidth"]
    if prefs.get("avatars"):
        yield "avatar", 96


def _shown(rows, prefs):
    result = []
    if not isinstance(rows, list):
        return result
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("text"), str)
                or not row["text"].strip() or not isinstance(row.get("author"), str)
                or type(row.get("likes")) is not int):
            continue
        shown = {key: row[key] for key in ("author", "text", "likes")}
        shown.update({k: row[k] for k, _ in _review_media(prefs) if row.get(k)})
        result.append(shown)
        if len(result) >= prefs["commentLimit"]:
            break
    return result


def cached_comments(home, bid, cid):
    if isinstance(bid, str) and bid.startswith("txt-"):
        return {}
    folder = _folder(home, bid, cid)
    prefs = preferences.load(home)
    data = _read(folder / "comments.json").get("items", {})
    return {int(k): _shown(rows, prefs) for k, rows in data.items() if rows}


def review_ready(data, digest, limit):
    """Complete text lasts until the local body or the requested limit changes."""
    items = data.get("items")
    if (data.get("digest") != digest or not isinstance(items, dict)
            or data.get("complete", True) is not True
            or type(data.get("limit")) is not int or data["limit"] < limit
            or type(data.get("updated")) not in (float, int)):
        return False
    # A temporary stats error can also produce a formally valid but empty chapter.
    if not items:
        return not data.get("counts") and 0 <= time.time() - data["updated"] < 600
    return all(
        key.isdecimal() and isinstance(rows, list) and rows
        and all(isinstance(row, dict) and isinstance(row.get("text"), str)
                and row["text"] and isinstance(row.get("author"), str)
                and type(row.get("likes")) is int for row in rows)
        for key, rows in items.items()
    )


def review_snapshot(home, bid, cid, body, prefs):
    """Read atomically published text without waiting on remote images or updates."""
    path = _folder(home, bid, cid) / "comments.json"
    data = _read(path)
    digest = hashlib.sha256(body.encode("utf8")).hexdigest()
    if data.get("digest", digest) != digest or not isinstance(data.get("items"),dict):
        return None, False
    fresh = review_ready(data, digest, prefs["commentLimit"])
    # Keep partial results available to the reader without immediately retrying
    # every click. They still count as missing for a bulk repair.
    if (not fresh and type(data.get("updated")) in (float, int)
            and type(data.get("limit")) is int and data["limit"] >= prefs["commentLimit"]
            and 0 <= time.time() - data["updated"] < 600):
        fresh = True
    return data, fresh


def _review_data(raw, reviews, body, prefs):
    pictures, positions = _anchors(raw, body)
    items = _extract(reviews, positions)
    complete = True
    for index, para in reviews["paras"].items():
        count = discovery._integer(para.get("count"))
        if not count:
            continue
        paragraph = positions.get(int(index)) if str(index).isdigit() else None
        if paragraph is None:
            complete = False
            continue
        key = str(paragraph)
        if not items.get(key):
            complete = False
    if any(not rows for rows in items.values()):
        complete = False
    result = dict(
        items=items, updated=time.time(), limit=prefs["commentLimit"], complete=complete,
        digest=hashlib.sha256(body.encode("utf8")).hexdigest(),
    )
    return pictures, result


def prepare_reviews(home, bid, cid, checkpoint=None):
    """Load text for one chapter. Prefetch never fetches avatars or comment images."""
    folder = _folder(home, bid, cid)
    pos, title, body = _chapter(home, bid, cid)
    path = folder / "comments.json"
    prefs = preferences.load(home)
    data, fresh = review_snapshot(home,bid,cid,body,prefs)
    if fresh:
        return data
    if checkpoint:
        checkpoint()
    raw, reviews = _fetch(bid, cid, pos, title, prefs, reviews=True, checkpoint=checkpoint)
    if checkpoint:
        checkpoint()
    pictures, result = _review_data(raw, reviews, body, prefs)
    if data and data["items"] and (not result["items"] or (
            not result["complete"] and data.get("complete", True))):
        return data
    with _lock(folder):
        if checkpoint:
            checkpoint()
        if _chapter(home,bid,cid)[2] != body:
            raise ValueError("本章正文有更新，请重新打开章节")
        if pictures and not (folder / "images.json").exists():
            _save_images(folder, pictures, prefs, download=False)
        write_json(path, result)
    return result


def review_text(data, paragraph, prefs):
    rows = data["items"].get(str(paragraph), [])
    if rows is None:
        raise ValueError("原站只返回了评论数量，暂时没有段评正文")
    return _shown(rows,prefs)


def review_pictures(home, bid, cid, paragraph, prefs):
    folder = _folder(home,bid,cid)
    path = folder / "comments.json"
    limit = prefs["commentLimit"]
    with _lock(folder):
        data = _read(path)
        if not data.get("items"):
            return []
        rows = data["items"].get(str(paragraph), [])
        if rows is None:
            raise RuntimeError("原站只返回了评论数量，暂时没有段评正文")
        if rows and (prefs.get("commentImages") or prefs.get("avatars")):
            remaining = prefs["imageLimit"]
            for row in rows[:limit]:
                for kind, width in _review_media(prefs):
                    url = row.get(kind + "Url")
                    if remaining and url and not row.get(kind):
                        row[kind] = _download(folder, url, width)
                        remaining -= 1
            write_json(path, data)
        return _shown(rows, prefs)


def comments(home, bid, cid, paragraph):
    if type(paragraph) is not int or paragraph < 0:
        raise ValueError("段落序号无效")
    if paragraph > _chapter(home,bid,cid)[2].count("\n"):
        raise ValueError("段落超出本章范围")
    prepare_reviews(home,bid,cid)
    return review_pictures(home,bid,cid,paragraph,preferences.load(home))
