import json
from contextlib import redirect_stdout, redirect_stderr, nullcontext
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tomato


def fake_book(bid):
    return dict(
        book_id=bid,
        title="临时书" + bid,
        author="测试作者",
        chapters=[dict(id=f"{bid}{n}", title=f"第{n}章", version="") for n in range(6)],
    )


def fake_engine(bid, entries, ranges, **kwargs):
    for lo, hi in ranges:
        for row in entries[lo - 1 : hi]:
            yield dict(id=row["id"], title=row["title"], content="测试" * 70 + row["id"])


class CLITests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        cat = patch.object(tomato, "fetch_catalog", side_effect=fake_book)
        cat.start()
        self.addCleanup(cat.stop)
        engine = patch.object(tomato, "fetch_ranges", side_effect=fake_engine)
        self.engine = engine.start()
        self.addCleanup(engine.stop)
        prewarm = patch.object(
            tomato, "prepare_cold", side_effect=lambda bid, lookup: nullcontext((lookup(bid), None))
        )
        self.prewarm = prewarm.start()
        self.addCleanup(prewarm.stop)

    def cli(self, *args):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return tomato.main(["--home", str(self.home), *args])

    def test_multi_select_and_repeated_updates(self):
        self.assertEqual(self.cli("plan", "111", "222"), 0)
        self.engine.assert_not_called()
        self.prewarm.assert_not_called()
        self.assertEqual(self.cli("update", "111", "222", "111"), 0)
        self.assertEqual(self.engine.call_count, 2)
        self.assertEqual(self.cli("update", "--all"), 0)
        self.prewarm.assert_not_called()
        self.assertEqual(self.engine.call_args.kwargs["workers"], 2)
        self.assertEqual(self.engine.call_count, 2)
        self.assertEqual(self.cli("verify", "--txt", "--all"), 0)
        self.assertEqual(self.cli("update", "111", "--recent", "1"), 0)
        self.assertEqual(self.engine.call_args.args[2], [(6, 6)])
        self.assertEqual(len(list((self.home / "TXT").glob("*.txt"))), 2)

    def test_technical_output_requires_verbose(self):
        self.assertEqual(self.cli("update", "111"), 0)
        command = ["--home", str(self.home), "update", "111", "--recent", "0"]
        with redirect_stdout(StringIO()) as plain:
            self.assertEqual(tomato.main(command), 0)
        self.assertEqual(plain.getvalue().strip(), fake_book("111")["title"] + "　已是最新")
        with redirect_stdout(StringIO()) as details:
            self.assertEqual(tomato.main(command + ["--verbose"]), 0)
        self.assertIn("耗时", details.getvalue())
        self.assertIn("复用", details.getvalue())
        self.assertIn("111-update.json", details.getvalue())

    def test_one_bad_book_does_not_block_the_other(self):
        def partial(bid):
            if bid == "111":
                raise ValueError("模拟目录损坏")
            return fake_book(bid)

        with patch.object(tomato, "fetch_catalog", side_effect=partial):
            self.assertEqual(self.cli("update", "111", "222"), 1)
        report = self.home / "报告"
        self.assertFalse(json.loads((report / "111-update.json").read_bytes())["ok"])
        self.assertTrue(json.loads((report / "222-update.json").read_bytes())["ok"])

    def test_explicit_single_starts_engine_only_for_new_book(self):
        self.assertEqual(self.cli("update", "--workers", "1", "111"), 0)
        self.assertEqual(self.engine.call_args.kwargs["workers"], 1)
        self.assertEqual(self.cli("update", "111", "--workers", "1"), 0)
        self.assertEqual(self.prewarm.call_count, 1)
        self.assertEqual(self.engine.call_count, 1)

    def test_menu_worker_options(self):
        with redirect_stdout(StringIO()), patch.object(tomato, "HOME", self.home):
            for choice, expected in (("2", 2), ("7", 1)):
                with patch("builtins.input", side_effect=[choice, "111,222"]):
                    args = tomato.parser().parse_args(tomato.interactive())
                    self.assertEqual((args.ids, args.workers), (["111", "222"], expected))

    def test_offline_import_and_verify(self):
        data = fake_book("333")
        catalog = self.home / "toc.json"
        catalog.write_text(json.dumps(data), encoding="utf8")
        records = fake_engine("333", data["chapters"], [(1, 6)])
        (self.home / "downloaded_chapters.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf8"
        )
        with patch.object(tomato, "fetch_catalog", side_effect=AssertionError):
            self.assertEqual(self.cli("import", str(self.home), "--catalog", str(catalog)), 0)
            self.assertEqual(self.cli("verify", "333", "--txt"), 0)
            self.assertEqual(self.cli("export", "333"), 0)
        self.engine.assert_not_called()

    def test_bad_identifier_is_not_a_path(self):
        self.assertEqual(self.cli("update", "../111"), 1)
        self.assertEqual(self.cli("update", "111", "--all"), 1)
        self.engine.assert_not_called()
