"""Portable snapshots of the two SQLite databases. Exports remain independent."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .reader_store import ReaderStore, _SCHEMA
from .reader import preferences
from .store import Library, SCHEMA, RECHECK_SCHEMA


_NAMES = ("reading.sqlite3", "library.sqlite3")
_LIMIT = 32 * 1024**3
_META = "manifest.json"
_INVALID = "备份不完整或格式不受支持，当前书库未更改"


def _hash(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def _snapshot(path, dest, events):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(dest)) as target:
        source.backup(target, pages=512, progress=lambda *args: events.checkpoint())
        target.execute("PRAGMA journal_mode=DELETE")


def _schema(db):
    return {(typ, name): "".join(sql.lower().split()) for typ, name, sql in db.execute(
        "SELECT type, name, sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
    )}


def _check(stage):
    # No user-supplied SQL, triggers, extension tables or virtual tables are restored.
    for name in _NAMES:
        path = stage/name
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri()+"?immutable=1&mode=ro", uri=True)) as db, \
                closing(sqlite3.connect(":memory:")) as wanted:
            db.execute("PRAGMA trusted_schema=OFF")
            wanted.executescript(_SCHEMA if name == _NAMES[0] else SCHEMA + RECHECK_SCHEMA)
            actual = _schema(db)
            if name == _NAMES[0] and ("table","paused_updates") in actual:
                wanted.execute("CREATE TABLE paused_updates(book_id TEXT PRIMARY KEY)")
            if _schema(wanted) != actual or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError(_INVALID)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError(_INVALID)
            if name == _NAMES[0] and db.execute("""
                SELECT b.id FROM local_books b LEFT JOIN local_chapters c ON c.book_id=b.id
                GROUP BY b.id HAVING b.total<>count(c.id) OR b.total<1 OR min(c.pos)<>1
                    OR max(c.pos)<>b.total OR count(DISTINCT c.pos)<>b.total""").fetchone():
                raise ValueError(_INVALID)
    if (stage/_NAMES[1]).exists():
        with Library(stage/_NAMES[1]) as lib:
            for row in lib.books():
                if not lib.audit(row["book_id"])["ok"]:
                    raise ValueError("备份中的章节校验失败，当前书库未更改")
    library = ReaderStore(stage)
    preferences(library.settings())
    books = library.books()
    with closing(sqlite3.connect(library.path)) as db:
        marks = db.execute("SELECT count(*) FROM bookmarks").fetchone()[0]
    return dict(books=len(books), chapters=sum(b["total"] for b in books), marks=marks)


def backup(home, folder, events):
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    with tempfile.TemporaryDirectory(dir=folder, prefix=".snapshot-") as tmp:
        stage = Path(tmp)
        for name in _NAMES:
            if (home/name).is_file():
                _snapshot(home/name, stage/name, events)
        stats = _check(stage)
        files = {n: _hash(stage/n) for n in _NAMES if (stage/n).is_file()}
        manifest = dict(version=1, created=now.strftime("%Y-%m-%d %H:%M:%S"), files=files, **stats)
        zipped = stage/"snapshot.zip"
        with zipfile.ZipFile(zipped, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as out:
            out.writestr(_META, json.dumps(manifest))
            for name in files:
                events.checkpoint()
                with (stage/name).open("rb") as src, out.open(name, "w", force_zip64=True) as dest:
                    while block := src.read(1024**2):
                        events.checkpoint()
                        dest.write(block)
        events.checkpoint()
        dest = folder / ("番茄书房备份-" + now.strftime("%Y%m%d-%H%M%S-%f") + ".zip")
        if dest.exists():
            raise ValueError("备份文件已存在，请重试")
        zipped.rename(dest)
        return dest


def _manifest(z):
    if z.getinfo(_META).file_size > 8192:
        raise ValueError(_INVALID)
    raw = z.read(_META)
    data = json.loads(raw)
    files = data["files"]
    if (data["version"] != 1 or not isinstance(files,dict) or _NAMES[0] not in files
            or set(files)-set(_NAMES) or sorted(z.namelist()) != sorted([_META, *files])
            or any(type(data[k]) is not int or data[k] < 0 for k in ("books","marks","chapters"))
            or not isinstance(data["created"],str) or len(data["created"])>32
            or sum(f.file_size for f in z.infolist()) > _LIMIT):
        raise ValueError(_INVALID)
    data["token"] = hashlib.sha256(raw).hexdigest()
    return data


def preview(path):
    try:
        with zipfile.ZipFile(path) as z:
            data = _manifest(z)
        return {k:data[k] for k in ("created","token","books","marks","chapters")}
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ValueError(_INVALID) from exc


def _install(home, stage):
    # Close all WAL handles before switching; failure at any step rolls back both files.
    for name in _NAMES:
        if (home/name).exists():
            with closing(sqlite3.connect(home/name,timeout=2)) as current:
                if current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise ValueError("请先关闭其他书房窗口和阅读器，再恢复书库")
    previous = home / "恢复前备份" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    previous.mkdir(parents=True)
    moved, installed = [], []
    try:
        for name in _NAMES:
            for suffix in ("", "-wal", "-shm", "-journal"):
                file = home/(name+suffix)
                if file.exists():
                    file.rename(previous/file.name)
                    moved.append(file)
        for name in _NAMES:
            if (stage/name).is_file():
                (stage/name).rename(home/name)
                installed.append(home/name)
    except BaseException:
        for dest in reversed(installed):
            dest.rename(stage/dest.name)
        for src in reversed(moved):
            (previous/src.name).rename(src)
        raise
    return previous


def restore(home, source, token, events):
    with tempfile.TemporaryDirectory(dir=home, prefix=".restore-") as tmp:
        stage = Path(tmp)
        try:
            with zipfile.ZipFile(source) as z:
                data = _manifest(z)
                if token != data["token"]:
                    raise ValueError(_INVALID)
                if sum(f.file_size for f in z.infolist()) + 16*1024**2 > shutil.disk_usage(home).free:
                    raise ValueError("书库所在磁盘的可用空间不足")
                for name, digest in data["files"].items():
                    with z.open(name) as src, (stage/name).open("xb") as dest:
                        while block := src.read(1024**2):
                            events.checkpoint()
                            dest.write(block)
                    if _hash(stage/name) != digest:
                        raise ValueError(_INVALID)
            stats = _check(stage)
            if any(stats[k]!=data[k] for k in stats):
                raise ValueError(_INVALID)
        except (KeyError, TypeError, sqlite3.Error, zipfile.BadZipFile) as exc:
            raise ValueError(_INVALID) from exc
        events.checkpoint()
        return _install(home,stage)
