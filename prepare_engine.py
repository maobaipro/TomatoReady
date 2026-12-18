"""Fetch and verify the exact upstream Windows executable required by this release."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

from library_plus.engine import _EXE, _SHA256

URL = "https://github.com/zhongbai2333/Tomato-Novel-Downloader/releases/download/v2.5.2/" + _EXE.name


def verify_engine(path: Path | None = None) -> None:
    path = _EXE if path is None else path
    if not path.is_file():
        raise FileNotFoundError("未找到下载引擎，请先运行 python prepare_engine.py")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != _SHA256:
        raise ValueError(f"{path.name} 的 SHA-256 与指定版本不符，请检查文件来源。")


def main() -> None:
    if not _EXE.exists():
        print(f"从上游发行页获取 {_EXE.name}", flush=True)
        with tempfile.TemporaryDirectory(dir=_EXE.parent) as tmp:
            target = Path(tmp) / _EXE.name
            with urlopen(URL, timeout=90) as response, target.open("xb") as out:
                shutil.copyfileobj(response, out)
            verify_engine(target)
            if not _EXE.exists():
                os.replace(target, _EXE)
    verify_engine()
    print(f"引擎校验通过  {_EXE.name}")


if __name__ == "__main__":
    main()
