import tempfile
import time
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor, CancelledError

from desktop import DesktopServer
from library_plus import media, preferences
from library_plus.files import write_json
from library_plus.store import Library


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.app = DesktopServer(self.home)
        self.queue = self.app.reviews
        self.queue.delay = 0
        self.addCleanup(self.app.server_close)
        chapters = [dict(id=x, title="章"+x) for x in ("104","103","110","109")]
        with Library(self.home / "library.sqlite3") as lib:
            plan = lib.plan(dict(book_id="42",title="测试",author="作者",chapters=chapters))
            lib.sync(plan, lambda _: [dict(row,content="测试"+row["id"]) for row in chapters])
        fake = patch.object(media,"_fetch",side_effect=self.response)
        self.addCleanup(fake.stop)
        self.fetch = fake.start()
        self.addCleanup(self.queue.clear,close=True)

    @staticmethod
    def response(bid,cid,*args,**kwargs):
        review = dict(text="段评"+cid,user={"name":"读者","avatar":"https://a.byteimg.com/avatar"})
        return "<p>测试"+cid+"</p>", dict(paras={"0":dict(count=1,detail=dict(reviews=[review]))})

    def idle(self):
        with self.queue.condition:
            self.assertTrue(self.queue.condition.wait_for(lambda:self.queue.worker is None,4))

    def focus(self,revision,cid):
        return self.app.post("review-focus",dict(revision=revision,book="42",chapter=cid))

    def read(self,revision,cid):
        return self.app.post("comments",dict(book="42",chapter=cid,paragraph=0,revision=revision))

    def fetched(self):
        return [call.args[1] for call in self.fetch.call_args_list]

    def counts(self, revision, cid, load=False):
        return self.app.post("review-counts", dict(
            book="42", chapter=cid, revision=revision, load=load))

    def test_counts_match_readable_local_rows_and_ignore_remote_totals(self):
        self.app.post("preferences", dict(preloadReviews=False))
        self.focus(1, "104")
        path = self.home / "媒体/42/104/comments.json"
        rows = [dict(author="甲", text="短评", likes=1)]
        doc = dict(items={"0": rows}, limit=5, updated=1)
        write_json(path, doc)
        self.assertEqual(self.counts(1, "104")["counts"], {"0": 1})
        write_json(path, dict(doc, counts={"0": 37, "1": 2, "-1": 9}))
        self.assertEqual(self.counts(1, "104")["counts"], {"0": 1})
        self.assertEqual(len(self.read(1, "104")), 1)
        write_json(path, dict(doc, items={"0": None}, counts={"0": 15}))
        self.assertEqual(self.counts(1, "104")["counts"], {})
        write_json(path, dict(doc, items={"0": [None, {}, dict(rows[0], text="  ")] + rows * 3}))
        self.assertEqual(self.counts(1, "104")["counts"], {"0": 3})
        self.app.post("preferences", dict(commentLimit=2))
        self.assertEqual(self.counts(1, "104")["counts"], {"0": 2})
        self.assertEqual(len(self.read(1, "104")), 2)
        for value in (0, -8, None, True, "4"):
            write_json(path, dict(doc, items={"0": []}, counts={"0": value}))
            self.assertEqual(self.counts(1, "104")["counts"], {})
        self.fetch.assert_not_called()

    def test_count_lookup_does_not_fetch_until_manual_load_or_wait_for_network(self):
        self.app.post("preferences", dict(preloadReviews=False))
        self.focus(1, "104")
        state = self.counts(1, "104")
        self.assertFalse(state["pending"] or state["counts"] or state["cached"])
        self.fetch.assert_not_called()
        self.assertTrue(self.counts(1, "104", load=True)["pending"])
        self.idle()
        self.assertEqual(self.counts(1, "104")["counts"], {"0": 1})
        self.focus(2, "103")
        self.assertTrue(self.counts(1, "104", load=True)["obsolete"])
        self.assertTrue(self.counts(2, "104", load=True)["obsolete"])
        self.assertEqual(self.fetched(), ["104"])

    def test_prefetch_follows_local_order_stops_at_end_and_reuses_cache(self):
        self.focus(1,"104")
        self.idle()
        self.assertEqual(self.fetched(),["104","103"])
        self.focus(2,"103")
        self.assertEqual(self.read(2,"103")[0]["text"],"段评103")
        self.idle()
        self.assertEqual(self.fetched(),["104","103","110"])
        self.focus(3,"109")
        self.idle()
        self.assertEqual(self.fetched(),["104","103","110","109"])

    def test_current_click_skips_delay_and_shares_inflight_next(self):
        began, release = threading.Event(), threading.Event()
        def wait_for_turn(bid,cid,*args,**kwargs):
            if cid=="103":
                began.set()
                self.assertTrue(release.wait(4))
            return self.response(bid,cid)
        self.fetch.side_effect=wait_for_turn
        self.queue.delay=60
        self.focus(1,"104")
        self.assertEqual(self.read(1,"104")[0]["text"],"段评104")
        self.assertTrue(began.wait(2))
        self.focus(2,"103")
        with ThreadPoolExecutor(2) as pool:
            waiting = [pool.submit(self.read,2,"103") for _ in range(2)]
            release.set()
            for item in waiting:
                self.assertEqual(item.result(3)[0]["text"],"段评103")
        self.assertEqual(self.fetched().count("103"),1)

    def test_jump_aborts_obsolete_work_and_old_navigation_cannot_restart_it(self):
        began, cancelled=threading.Event(),threading.Event()
        def slow(bid,cid,*args,checkpoint=None,**kwargs):
            if cid=="104":
                began.set()
                try:
                    while not cancelled.wait(.01):
                        checkpoint()
                except CancelledError:
                    cancelled.set()
                    raise
            return self.response(bid,cid)
        self.fetch.side_effect=slow
        self.focus(1,"104")
        self.assertTrue(began.wait(2))
        self.focus(3,"109")
        self.focus(2,"103")
        self.assertTrue(cancelled.wait(2))
        self.idle()
        self.assertEqual(self.fetched(),["104","109"])
        self.assertFalse((self.home/"媒体/42/104/comments.json").is_file())

    def test_toggle_off_skip_local_books_and_no_background_when_disabled(self):
        self.queue.delay=60
        self.focus(1,"104")
        self.app.post("review-focus",dict(revision=2))
        self.idle()
        with self.assertRaises(ValueError):
            self.app.post("review-focus",dict(revision=3,book="txt-abc",chapter="1"))
        self.app.post("preferences",dict(preloadReviews=False))
        self.focus(4,"104")
        self.idle()
        self.fetch.assert_not_called()
        self.assertEqual(self.read(4,"104")[0]["text"],"段评104")
        self.idle()
        self.assertEqual(self.fetched(),["104"])

    def test_stale_text_returns_during_offline_refresh_and_changed_text_invalidates(self):
        file=self.home/"媒体/42/109/comments.json"
        write_json(file,dict(updated=1,limit=5,items={"0":[dict(author="甲",text="旧评",likes=1)]}))
        self.fetch.side_effect=OSError("offline")
        self.focus(1,"109")
        self.assertEqual(self.read(1,"109")[0]["text"],"旧评")
        self.idle()
        self.assertTrue(file.is_file())
        self.fetch.side_effect=self.response
        self.focus(2,"109")
        self.idle()
        self.assertEqual(self.read(2,"109")[0]["text"],"段评109")
        self.assertEqual(media.review_snapshot(self.home,"42","109","修改后的正文",
                                               preferences.load(self.home)),(None,False))

    def test_no_avatar_download_before_text_and_foreground_request(self):
        self.app.post("preferences",dict(avatars=True))
        with patch.object(media,"_download",return_value="a"*32+".jpg") as fetch:
            self.focus(1,"109")
            self.idle()
            self.assertEqual(self.read(1,"109")[0]["text"],"段评109")
            fetch.assert_not_called()
            data=self.app.post("review-pictures",dict(book="42",chapter="109",paragraph=0))
            self.assertTrue(data[0]["avatar"])
            fetch.assert_called_once()

    def test_failed_prefetch_can_retry_and_does_not_stop_adjacent_chapter(self):
        def fail_first(bid,cid,*args,**kwargs):
            if self.fetch.call_count==1:
                raise RuntimeError("模拟失败")
            return self.response(bid,cid)
        self.fetch.side_effect=fail_first
        self.focus(1,"104")
        self.idle()
        self.assertEqual(self.read(1,"104")[0]["text"],"段评104")
        self.assertEqual(self.fetched(),["104","103","104"])
