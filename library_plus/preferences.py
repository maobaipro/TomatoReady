"""Desktop-only settings. Filesystem destinations can only come from a native picker."""
import json
from pathlib import Path
from threading import RLock

from .files import write_json

_LOCK = RLock()
DEFAULTS = dict(
    appearance="system", format="ask", after="none", images=False, imageLimit=10,
    imageWidth=900, commentLimit=5, voice="", rate=0, volume=90, continuous=True,
    directory="", commentImages=False, avatars=False, preloadReviews=True,
)
CHOICES = {
    "appearance": ("light", "dark", "system"),
    "format": ("ask", "txt", "epub", "pdf", "chapters"),
    "after": ("none", "folder", "file"),
}
BOUNDS = {"imageLimit": (1,50), "imageWidth": (240,2400), "commentLimit": (1,30),
          "rate": (-50,100), "volume": (1,100)}


def _validate(key, value):
    if key not in DEFAULTS or type(value) is not type(DEFAULTS[key]):
        return False
    if key in CHOICES:
        return value in CHOICES[key]
    if key in BOUNDS:
        return BOUNDS[key][0] <= value <= BOUNDS[key][1]
    if key == "voice":
        return len(value) <= 250
    return True


def load(home):
    with _LOCK:
        try:
            data = json.loads((Path(home) / "desktop.json").read_text("utf8"))
        except (OSError, ValueError):
            data = {}
        prefs = DEFAULTS.copy()
        if isinstance(data, dict):
            prefs.update({k: v for k,v in data.items() if _validate(k,v)})
        return prefs


def save(home, changes, *, native=False):
    if (not isinstance(changes, dict) or ("directory" in changes and not native)
            or not all(_validate(k,v) for k,v in changes.items())):
        raise ValueError("请检查选项和数值范围")
    with _LOCK:
        result = {**load(home), **changes}
        write_json(Path(home) / "desktop.json", result)
        return result


def destination(home):
    path = load(home)["directory"]
    if path:
        folder = Path(path)
        if not folder.is_absolute() or not folder.is_dir():
            raise ValueError("上次选择的导出目录不可用，请重新选择")
        return folder
    return Path(home) / "导出"
