import hashlib
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import prepare_engine as engine


class EngineSetupTests(unittest.TestCase):
    def test_rejects_modified_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.exe"
            path.write_bytes(b"wrong")
            with self.assertRaises(ValueError):
                engine.verify_engine(path)

    def test_download_verified_before_publish_and_reuse(self):
        content = b"offline fixture"
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "engine.exe"
            with (patch.object(engine, "_EXE", dest),
                  patch.object(engine, "_SHA256", hashlib.sha256(content).hexdigest()),
                  patch.object(engine, "urlopen", side_effect=[io.BytesIO(b"short"), io.BytesIO(content)]) as get,
                  redirect_stdout(io.StringIO())):
                with self.assertRaises(ValueError):
                    engine.main()
                self.assertFalse(dest.exists())
                engine.main()
                engine.main()
                self.assertEqual(dest.read_bytes(), content)
                self.assertEqual(get.call_count, 2)
