from hashlib import sha256
import unittest

from library_plus.quality import clean_text, fingerprint, issues


class TestChapterQuality(unittest.TestCase):
    def assert_error(self, source, code):
        result = issues(clean_text(source))
        self.assertIn(("error", code), [(level, key) for level, key, _ in result])

    def test_paragraphs(self):
        raw = "\ufeff<p> A &amp; B </p>\r\n<p>  </p>\n<p>e\u0301&nbsp;</p>"
        self.assertEqual(clean_text(raw), "A & B\né")
        raw = '<div class="text"><p><strong>甲</strong>乙<br/>丙</p><p>丁</p></div>'
        self.assertEqual(clean_text(raw), "甲乙\n丙\n丁")

    def test_plain(self):
        self.assertEqual(clean_text("\ufeff 甲\r\n　乙\r丙\u2028丁"), "甲\n乙\n丙\n丁")
        self.assertEqual(clean_text("3<4 且 5>2\nx < y > z"), "3<4 且 5>2\nx < y > z")
        self.assertEqual(clean_text("<p>2 &lt; 3 &gt; 1</p>"), "2 < 3 > 1")
        self.assertEqual(clean_text("x<y>z"), "x<y>z")

    def test_conversion(self):
        original = "聞道乾反覆看著乾綱。莫乾把石頭裹覆住。國際新聞。乾杯！"
        expected = "闻道乾反复看著乾纲。莫乾把石头裹覆住。国际新闻。干杯！"
        self.assertEqual(clean_text(original), expected)
        self.assertEqual(clean_text(expected), expected)
        self.assertEqual(clean_text("雪花覆上地面。乾纲。"), "雪花覆上地面。乾纲。")

    def test_normal_and_short(self):
        self.assertEqual(issues("字" * 100), [])
        self.assertEqual(issues("他点开手机，选择下一页。未完待续。" * 12), [])
        self.assertEqual(issues("致谢。")[0][:2], ("warning", "short"))
        self.assert_error("<p> \t&nbsp; \u200b</p>", "empty")

    def test_html(self):
        for text in (
            "<script>alert(1)</script>",
            "<iframe />",
            "<!DOCTYPE html>",
            "<html><body>失败</body></html>",
            "&lt;script&gt;alert(1)&lt;/script&gt;",
        ):
            with self.subTest(text=text):
                self.assert_error(f"<p>{text}</p>", "html")
        artwork = clean_text('<p>如图<img alt="示意图" src="cover.jpg"/></p>')
        self.assertIn("示意图", artwork)
        self.assertIn("image", {c for _, c, _ in issues(artwork)})

    def test_invalid_characters(self):
        for s in ("\x00", "\ufffd", "\ud800", "锟斤拷"):
            with self.subTest(s=s):
                self.assert_error("甲" + s + "乙", "encoding")
        for s in ("\ue001", "\U000f0000", "\U0010fffd"):
            with self.subTest(s=s):
                self.assert_error(s, "private_use")

    def test_blocked(self):
        for s in (
            "試讀已結束",
            "本章内容正在审核",
            "请下载番茄小说 APP",
            "章节加载失败",
            "请登录后继续阅读",
            "付费阅读完整章节",
            "403 Forbidden",
        ):
            with self.subTest(s=s):
                self.assert_error(("字" * 200) + "\n" + s, "blocked")
        self.assert_error("本章未完，点击下一页继续阅读。", "incomplete")
        self.assert_error("第1页，共3页\n正文", "incomplete")
        self.assert_error("正文\n本章未完……", "incomplete")
        self.assertEqual(issues("第1/2页\n" + "字" * 150 + "\n第2/2页\n下一段"), [])

    def test_digest(self):
        expected = sha256("甲乙".encode("utf-8")).hexdigest()
        self.assertEqual(fingerprint(" 甲 \r\n 　乙  "), expected)
        self.assertNotEqual(fingerprint("甲，乙"), expected)
