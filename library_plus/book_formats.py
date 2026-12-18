"""Offline EPUB 3 and A5 PDF renderers. Read cached illustrations only."""

from __future__ import annotations

import hashlib
import io
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from functools import cache
from html import escape
from itertools import groupby
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from . import media

_IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
_XML = '<?xml version="1.0" encoding="utf-8"?>'
_CSS = """
body{line-height:1.75;margin:5%}
p{text-indent:2em;margin:.5em 0}
h1{font-size:1.35em;margin-bottom:1.6em}
img{display:block;max-width:100%;max-height:90vh;margin:1em auto}
aside{font-size:.9em;border-top:1px solid #999;padding:.65em}
aside p{text-indent:0}sup{font-size:.72em}
.avatar{display:inline-block;width:1.6em;vertical-align:middle;margin:0 .5em 0 0}
"""


def _pictures(home, bid, cid, enabled):
    by_paragraph = defaultdict(list)
    if enabled:
        for record in media.images(home, bid, cid, refresh=False):
            image = media.image(home, bid, cid, record["filename"])
            if image and image[1] in _IMAGE_TYPES:
                by_paragraph[record["paragraph"]].append(image)
    return by_paragraph


def _xml(value):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(value)))


def _page(title, body):
    return (
        _XML + '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        'xml:lang="zh-CN" lang="zh-CN"><head><title>'
        + _xml(title)
        + '</title><link href="book.css" rel="stylesheet" type="text/css"/></head><body>'
        + body
        + "</body></html>"
    )


def _epub_chapter(home, bid, row, pictures, limit, add_image):
    cid = row["id"]
    images = _pictures(home, bid, cid, pictures)
    reviews = media.cached_comments(home, bid, cid) if limit else {}
    body = [f'<h1>{_xml(row["title"])}</h1>']
    notes = []
    for n, text in enumerate(row["body"].split("\n")):
        line = "<p>" + _xml(text)
        items = sorted(reviews.get(n, []), key=lambda x: x["likes"], reverse=True)[:limit]
        if items:
            line += f'<sup><a id="r{n}" href="#n{n}" epub:type="noteref">段评 {len(items)}</a></sup>'
            notes.append(f'<aside epub:type="footnote" id="n{n}">')
            for item in items:
                pictures_html = {}
                if pictures:
                    for kind, alt in (("avatar", "头像"), ("image", "评论配图")):
                        if item.get(kind):
                            cached = media.image(home, bid, cid, item[kind])
                            if cached and cached[1] in _IMAGE_TYPES:
                                pictures_html[kind] = (
                                    f'<img class="{kind}" src="{add_image(cached)}" alt="{alt}"/>'
                                )
                notes.append(
                    f'<p>{pictures_html.get("avatar", "")}<b>{_xml(item["author"])}</b>'
                    f' · {_xml(item["likes"])} 赞<br/>{_xml(item["text"])}</p>'
                )
                notes.append(pictures_html.get("image", ""))
            notes.append(f'<a href="#r{n}">返回正文</a></aside>')
        body.append(line + "</p>")
        for content in images.get(n, []):
            body.append(f'<img src="{add_image(content)}" alt="插图"/>')
    return _page(row["title"], "".join(body + notes))


def epub(target, home, bid, title, author, rows, pictures, comment_limit):
    manifest, spine, toc = [], [], []
    images = {}
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            _XML + '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )

        def add(key, path, data, mime="application/xhtml+xml", props=""):
            extra = f' properties="{props}"' if props else ""
            manifest.append(f'<item id="{key}" href="{path}" media-type="{mime}"{extra}/>')
            archive.writestr("OEBPS/" + path, data)

        def add_image(content, cover=False):
            data, mime = content
            digest = hashlib.sha256(data).digest()
            if digest not in images:
                key = f"img{len(images)}"
                images[digest] = f"images/{key}.{_IMAGE_TYPES[mime]}"
                add(key, images[digest], data, mime, "cover-image" if cover else "")
            return images[digest]

        add("style", "book.css", _CSS, "text/css")
        cover = media.cover(home, bid)
        if cover and cover[1] in _IMAGE_TYPES:
            src = add_image(cover, cover=True)
            add("cover", "cover.xhtml", _page(title, f'<img src="{src}" alt="封面"/>'))
            spine.append('<itemref idref="cover"/>')
        spine.append('<itemref idref="toc"/>')
        for row in rows:
            key = f"c{row['pos']:05d}"
            path = key + ".xhtml"
            add(key, path, _epub_chapter(home, bid, row, pictures, comment_limit, add_image))
            spine.append(f'<itemref idref="{key}"/>')
            toc.append(f'<li><a href="{path}">{_xml(row["title"])}</a></li>')
        contents = f'<h1>{_xml(title)}</h1><p>作者　{_xml(author)}</p><nav epub:type="toc">'
        contents += "<h2>目录</h2><ol>" + "".join(toc) + "</ol></nav>"
        add("toc", "nav.xhtml", _page("目录", contents), props="nav")
        modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        package = (
            _XML
            + '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="bid">tomato:{_xml(bid)}</dc:identifier><dc:title>{_xml(title)}</dc:title>'
            f"<dc:creator>{_xml(author)}</dc:creator><dc:language>zh-CN</dc:language>"
            f'<meta property="dcterms:modified">{modified}</meta></metadata>'
            "<manifest>"
            + "".join(manifest)
            + "</manifest><spine>"
            + "".join(spine)
            + "</spine></package>"
        )
        archive.writestr("OEBPS/content.opf", package)


@cache
def _font(key="BookshelfCJK", options=("simsun.ttc", "msyh.ttc", "simfang.ttf", "simhei.ttf")):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if key not in pdfmetrics.getRegisteredFontNames():
        folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in options:
            path = folder / filename
            if path.is_file():
                pdfmetrics.registerFont(TTFont(key, str(path), subfontIndex=0, shapable=False))
                break
        else:
            if key != "BookshelfCJK":
                return None
            raise ValueError("未找到可嵌入的中文字体，请安装 Windows 中文语言包后重试。")
    return pdfmetrics.getFont(key)


def _lines(text, size, width, font):
    """Wrap by glyph advance, moving closing punctuation with its preceding character."""
    advances = font.face.charWidths
    limit = width * 1000 / size
    start = 0
    while start < len(text):
        end, used = start, 0
        while end < len(text):
            used += advances.get(ord(text[end]), 1000)
            if used > limit and end > start:
                break
            end += 1
        if end < len(text) and end - start > 1:
            if text[end] in "，。？！、；：）》】”’…" or text[end - 1] in "（《【“‘":
                end -= 1
        yield text[start:end]
        start = end


def pdf(target, home, bid, title, author, rows, pictures, comment_limit=0):
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    font = _font()
    width, height = A5
    margin = 38
    inner = width - 2 * margin
    page = Canvas(str(target), pagesize=A5, pageCompression=1)
    page.setTitle(title)
    page.setAuthor(author)
    y = height - margin

    @cache
    def face(ch):
        code = ord(ch)
        if code not in font.face.charWidths:
            # Windows installs CJK extension planes separately from the standard Song font.
            candidates = (
                ("simsunb.ttf", "SimsunExtG.ttf")
                if code >= 0x20000
                else ("seguisym.ttf", "seguiemj.ttf", "msyh.ttc")
            )
            for name in candidates:
                fallback = _font("Book" + Path(name).stem, (name,))
                if fallback and code in fallback.face.charWidths:
                    return fallback.fontName
        return font.fontName

    def finish():
        nonlocal y
        page.setFont(font.fontName, 8)
        page.drawCentredString(width / 2, 20, str(page.getPageNumber()))
        page.showPage()
        y = height - margin

    def paragraph(text, size, leading):
        nonlocal y
        for line in _lines(text, size, inner, font):
            if y - leading < margin:
                finish()
            if any(ord(ch) not in font.face.charWidths for ch in line):
                # Preserve supplementary Unicode in text extraction across font runs.
                page.addLiteral(f'/Span << /ActualText <FEFF{line.encode("utf-16-be").hex()}> >> BDC')
                cursor = page.beginText(margin, y - size)
                for family, run in groupby(line, face):
                    cursor.setFont(family, size)
                    cursor.textOut("".join(run))
                page.drawText(cursor)
                page.addLiteral("EMC")
            else:
                page.setFont(font.fontName, size)
                page.drawString(margin, y - size, line)
            y -= leading
        y -= 5

    def place(content, max_height):
        nonlocal y
        image = ImageReader(io.BytesIO(content[0]))
        w, h = image.getSize()
        ratio = min(inner / w, max_height / h)
        if y - h * ratio < margin:
            finish()
        y -= h * ratio
        page.drawImage(image, (width - w * ratio) / 2, y, w * ratio, h * ratio, mask="auto")
        y -= 12

    cover = media.cover(home, bid)
    if cover:
        place(cover, height * 0.59)
    else:
        y -= height * 0.2
    paragraph(title, 20, 29)
    paragraph("作者　" + author, 12, 20)
    finish()
    for row in rows:
        key = f"c{row['pos']}"
        page.bookmarkPage(key)
        page.addOutlineEntry(row["title"], key)
        paragraph(row["title"], 16, 25)
        images = _pictures(home, bid, row["id"], pictures)
        for n, text in enumerate(row["body"].split("\n")):
            paragraph("　　" + text, 11, 18)
            for image in images.get(n, []):
                place(image, height - 2 * margin)
        finish()
    page.save()
