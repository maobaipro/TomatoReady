"""Build dist/TomatoReady-Windows-x64.exe using the pinned Windows dependencies."""

import os
import importlib.metadata
import subprocess
import sys
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True

from library_plus.desktop_window import webview_dlls
from prepare_engine import verify_engine

PROJECT = Path(__file__).resolve().parent
WORK = PROJECT / ".build"
ICON = PROJECT / "build_assets" / "book.ico"


def build(entry: Path, name: str) -> Path:
    """Stage in a dedicated directory so a failed build leaves the previous EXE intact."""
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise RuntimeError("请使用 Windows 64 位 Python 构建。")
    verify_engine()
    stage = WORK / name
    stage.mkdir(parents=True, exist_ok=True)
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--noupx",
        "--collect-data", "reportlab",
        "--collect-data", "certifi",
        "--collect-submodules", "aiohttp",
        "--name",
        name,
        "--distpath",
        str(stage / "dist"),
        "--workpath",
        str(stage / "build"),
        "--specpath",
        str(stage),
        "--paths",
        str(PROJECT),
        "--icon",
        str(ICON),
    ]
    notices = ["Python", (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf8")]
    for package in ("pythonnet", "clr_loader", "cffi", "pycparser", "pywebview",
                    "reportlab","pillow","edge-tts","aiohttp","aiosignal","certifi",
                    "charset-normalizer","idna","typing_extensions","attrs","frozenlist",
                    "multidict","propcache","tabulate","yarl","aiohappyeyeballs"):
        dist = importlib.metadata.distribution(package)
        for license_file in dist.files:
            if license_file.name.lower() in {"license", "license.txt","license.md"}:
                notices.extend([f"{package} {dist.version}", license_file.read_text(encoding="utf8")])
    with zipfile.ZipFile(PROJECT / "library_plus" / "opencc.zip") as cc:
        notices.extend(["OpenCC", cc.read("NOTICE.txt").decode(), cc.read("LICENSE.txt").decode()])
    notice_file = stage / "notices.txt"
    notice_file.write_text("\n\n".join(notices), encoding="utf8")
    args.extend(["--add-data", f"{notice_file};."])
    # Only ship public runtime resources. Never glob the project, library or user profiles.
    files = [
        ICON,
        PROJECT / "TomatoNovelDownloader-Win64-v2.5.2.exe",
        PROJECT / "LICENSE-Tomato.txt",
        PROJECT / "library_plus" / "opencc.zip",
        PROJECT / "docs" / "guide.md",
    ]
    ui = PROJECT / "library_plus" / "reader_ui"
    if not (ui / "index.html").is_file():
        raise FileNotFoundError(ui / "index.html")
    static = {".css", ".html", ".js", ".svg", ".woff", ".woff2", ".png", ".webp", ".jpg", ".ico"}
    files.extend(path for path in sorted(ui.rglob("*")) if path.suffix.lower() in static)
    for path in files:
        if not path.is_file() or not path.resolve().is_relative_to(PROJECT):
            raise FileNotFoundError(path)
        args.extend(["--add-data", f"{path};{path.parent.relative_to(PROJECT)}"])

    # We host the managed controls directly, without the browser bridge or alternate renderers.
    for dll in (
        Path("Microsoft.Web.WebView2.Core.dll"),
        Path("Microsoft.Web.WebView2.WinForms.dll"),
        Path("runtimes/win-x64/native/WebView2Loader.dll"),
    ):
        source = webview_dlls() / dll
        if not source.is_file():
            raise FileNotFoundError(source)
        args.extend(["--add-binary", f"{source};webview/lib/{dll.parent.as_posix()}"])

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYINSTALLER_CONFIG_DIR=str(WORK / "cache"))
    subprocess.run([*args, str(entry.resolve(strict=True))], cwd=PROJECT, env=env, check=True)
    return stage / "dist" / f"{name}.exe"


if __name__ == "__main__":
    exe = build(PROJECT / "desktop.py", "TomatoReady-Windows-x64")
    output = PROJECT / "dist"
    output.mkdir(exist_ok=True)
    print(exe.replace(output / exe.name))
