"""Offline checks of the catalog parser and network boundary."""

import json
import unittest
from contextlib import closing
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from library_plus import catalog


BOOK = "9000000000000000001"


def render(**changes):
    page = {
        "bookId": BOOK,
        "bookName": "目录测试",
        "author": "测试作者",
        "hasFetchDirectory": True,
        "chapterTotal": 4,
        "chapterListWithVolume": [
            [
                {"itemId": "911", "title": "第3章 同名", "firstPassTime": "1710387544"},
                {"itemId": "912", "title": "第3章 同名"},
            ],
            [{"itemId": "913", "title": "第0章 特别篇"}, {"itemId": 914, "title": "后记"}],
        ],
        "itemIds": ["914", "913", "912", "911"],
    }
    page.update(changes)
    return "<script>window.__INITIAL_STATE__ = " + json.dumps({"page": page}) + ";extra()</script>"


class CatalogTests(unittest.TestCase):
    def test_preserve_order_and_duplicate_labels(self):
        book = catalog.parse_catalog(render(), BOOK)
        rows = book["chapters"]
        self.assertEqual(book["book_id"], BOOK)
        self.assertEqual(book["title"], "目录测试")
        self.assertEqual([row["id"] for row in rows], ["911", "912", "913", "914"])
        self.assertEqual(
            [row["title"] for row in rows], ["第3章 同名", "第3章 同名", "第0章 特别篇", "后记"]
        )
        self.assertEqual([row["version"] for row in rows], [""] * 4)

    def test_secondary_author_and_numeric_book_id(self):
        result = catalog.parse_catalog(
            render(bookId=int(BOOK), author="", authorName="原作者", chapterTotal="4"), BOOK
        )
        self.assertEqual(result["author"], "原作者")

    def test_reject_unsafe_or_malformed_pages(self):
        for response in [
            "请完成验证",
            "window.__INITIAL_STATE__={",
            "window.__INITIAL_STATE__=[]",
            render(bookId="913"),
            render(bookName=" "),
            render(author="\n"),
            render(chapterTotal=5),
            render(hasFetchDirectory=False),
            render(chapterListWithVolume=[]),
            render(chapterListWithVolume=[None]),
            render(itemIds=["911", "911", "913", "914"]),
            render(itemIds=["911", "912", "913", "915"]),
            render(itemIds="911,912,913,914"),
        ]:
            with self.subTest(response=response[:65]), self.assertRaises(ValueError):
                catalog.parse_catalog(response, BOOK)

    def test_bad_chapter_entries(self):
        for row in [
            None,
            {"itemId": "11", "title": "同 ID"},
            {"itemId": 1.02, "title": "浮点数"},
            {"itemId": "22", "title": "\ufffd"},
            {"itemId": "22", "title": "章\n名"},
            {"itemId": "22", "title": " "},
            {"title": "没有 ID"},
        ]:
            body = render(
                chapterTotal=2,
                itemIds=None,
                chapterListWithVolume=[[{"itemId": "11", "title": "第一章"}], [row]],
            )
            with self.subTest(row=row), self.assertRaises(ValueError):
                catalog.parse_catalog(body, BOOK)

    @patch.object(catalog.urllib.request, "build_opener")
    def test_only_fetch_public_catalog(self, build):
        opener = build.return_value
        response = BytesIO(render().encode())
        response.headers = Message()
        response.headers.add_header("Content-Type", "text/html; charset=UTF-8")
        response.status = 200
        response.url = "https://fanqienovel.com/page/" + BOOK
        opener.open.return_value = response
        self.assertEqual(len(catalog.fetch_catalog(BOOK)["chapters"]), 4)
        opener.open.assert_called_once()
        self.assertEqual(opener.open.call_args.args[0].full_url, response.url)
        self.assertTrue(response.closed)

    @patch.object(catalog.urllib.request, "build_opener")
    def test_invalid_book_never_requested(self, build):
        for book in ("../foo", "0", "123?x=y", "12/34", "987 ", "１２３"):
            with self.subTest(book=book), self.assertRaises(ValueError):
                catalog.fetch_catalog(book)
        build.assert_not_called()

    @patch.object(catalog.urllib.request, "build_opener")
    def test_http_error_no_follow_or_retry(self, build):
        for status in (302, 403, 429):
            with self.subTest(status=status), closing(BytesIO()) as source:
                opener = build.return_value
                opener.open.reset_mock()
                opener.open.side_effect = HTTPError("https://example.org", status, "", {}, source)
                with self.assertRaisesRegex(OSError, str(status)):
                    catalog.fetch_catalog(BOOK)
                opener.open.assert_called_once()
                self.assertTrue(source.closed)


if __name__ == "__main__":
    unittest.main()
