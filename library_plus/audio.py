"""Offline Windows speech and explicitly requested online MP3 generation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import wave
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

_EDGE = {
    "zh-CN-XiaoxiaoNeural": "晓晓 · 普通话",
    "zh-CN-YunxiNeural": "云希 · 普通话",
    "zh-CN-XiaoyiNeural": "晓伊 · 普通话",
    "zh-CN-YunjianNeural": "云健 · 普通话",
    "zh-HK-HiuMaanNeural": "晓曼 · 粤语",
    "zh-TW-HsiaoChenNeural": "晓臻 · 台湾普通话",
}


def _engine():
    if os.name != "nt":
        raise RuntimeError("本地语音需要 Windows 和已安装的语音包。")
    import clr

    assembly = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/WPF/System.Speech.dll"
    clr.AddReference(str(assembly))
    from System.Speech.Synthesis import SpeechSynthesizer

    return SpeechSynthesizer()


def voices(kind="wav"):
    """Return local voice identifiers or static MP3 presets, never contact a service."""
    if kind == "mp3":
        return [dict(id=k, name=v) for k, v in _EDGE.items()]
    if kind != "wav":
        raise ValueError("未知语音格式。")
    try:
        engine = _engine()
        try:
            options = [v.VoiceInfo for v in engine.GetInstalledVoices() if v.Enabled]
            options.sort(key=lambda v: not v.Culture.Name.startswith("zh"))
            return [dict(id=v.Name, name=f"{v.Name} · {v.Culture.Name}") for v in options]
        finally:
            engine.Dispose()
    except Exception:
        return []


def _settings(rate, volume):
    if type(rate) is not int or not -50 <= rate <= 100:
        raise ValueError("语速调整应为 -50 到 100 之间的整数百分比。")
    if type(volume) is not int or not 1 <= volume <= 100:
        raise ValueError("音量应为 1 到 100 之间的整数。")


def synthesizer(voice="", rate=0, volume=100):
    """Caller owns the returned System.Speech.Synthesis.SpeechSynthesizer."""
    _settings(rate, volume)
    engine = _engine()
    try:
        if not voice:
            voice = next(
                (
                    v.VoiceInfo.Name
                    for v in engine.GetInstalledVoices()
                    if v.Enabled and v.VoiceInfo.Culture.Name.startswith("zh")
                ),
                "",
            )
        if voice:
            engine.SelectVoice(voice)
        engine.Volume = volume
        engine.Rate = round(rate / (5 if rate < 0 else 10))
        return engine
    except Exception:
        engine.Dispose()
        raise


def _wav(engine, text, target, checkpoint):
    engine.SetOutputToWaveFile(str(target))
    try:
        prompt = engine.SpeakAsync(text)
        while not prompt.IsCompleted:
            checkpoint()
            time.sleep(0.09)
    finally:
        engine.SpeakAsyncCancelAll()
        engine.SetOutputToNull()
    with wave.open(str(target), "rb") as recording:
        if not recording.getnframes():
            raise ValueError("本地语音未生成有效声音，请检查语音包。")


async def _mp3(text, target, voice, rate, volume, checkpoint):
    import edge_tts
    from aiohttp import ClientError
    from edge_tts.exceptions import EdgeTTSException

    request = edge_tts.Communicate(
        text,
        voice,
        rate=f"{rate:+d}%",
        volume=f"{volume-100:+d}%",
        connect_timeout=8,
        receive_timeout=20,
    )

    async def receive():
        with target.open("xb") as output:
            async for part in request.stream():
                if part["type"] == "audio":
                    output.write(part["data"])
            if not output.tell():
                raise ValueError("在线语音未返回有效音频，请稍后续做或改用离线 WAV。")

    # Check the stop button even while waiting for the first packet.
    pending = asyncio.create_task(receive())
    try:
        while not pending.done():
            await asyncio.wait((pending,), timeout=0.25)
            checkpoint()
        await pending
    except (ClientError, EdgeTTSException, TimeoutError):
        raise ValueError("在线语音暂时不可用，请稍后续做或改用离线 WAV。已生成的章节会保留。") from None
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


def _digest(data):
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


def _completed(folder):
    """Trust only files published by this exporter and unchanged since the last run."""
    journal = folder / ".completed.jsonl"
    entries = {}
    if journal.is_file():
        with journal.open("rb") as source:
            for line in source:
                try:
                    record = json.loads(line)
                    path = folder / record["name"]
                    if path.parent != folder or not path.is_file() or path.is_symlink():
                        continue
                    info = path.stat()
                    if info.st_size and (info.st_size, info.st_mtime_ns) == (
                        record["size"],
                        record["mtime"],
                    ):
                        entries[record["key"]] = path
                except (KeyError, TypeError, OSError, ValueError):
                    continue
    return entries


@contextmanager
def audiobook(folder, title, book, kind, voice, rate, volume, checkpoint, publish):
    """Commit one chapter at a time. A cancellation keeps the previous complete tracks."""
    _settings(rate, volume)
    if kind == "mp3":
        voice = voice if voice in _EDGE else next(iter(_EDGE))
        engine = None
    else:
        engine = synthesizer("" if voice in _EDGE else voice, rate, volume)
        voice = engine.Voice.Name
    try:
        key = _digest(json.dumps([book, title, kind, voice, rate, volume]))
        destination = folder / f"{title}·{kind.upper()}·{key}"
        destination.mkdir(exist_ok=True)
        if destination.resolve().parent != folder.resolve():
            raise ValueError("有声书目录指向外部路径。")
        journal = destination / ".completed.jsonl"
        if journal.is_symlink():
            raise ValueError("有声书记录文件不可为链接。")
        done = _completed(destination)
        with TemporaryDirectory(dir=destination) as tmp:

            def write(chapter, filename):
                text = chapter["title"] + "。\n" + chapter["body"]
                tag = _digest(
                    json.dumps([key, chapter["pos"], chapter["id"], text], ensure_ascii=False)
                )
                if tag in done:
                    return
                checkpoint()
                draft = Path(tmp) / ("track." + kind)
                if kind == "mp3":
                    asyncio.run(_mp3(text, draft, voice, rate, volume, checkpoint))
                else:
                    _wav(engine, text, draft, checkpoint)
                checkpoint()
                final = publish(draft, destination, filename, "." + kind)
                info = final.stat()
                entry = dict(key=tag, name=final.name, size=info.st_size, mtime=info.st_mtime_ns)
                with journal.open("a", encoding="utf-8") as output:
                    output.write(json.dumps(entry, ensure_ascii=False) + "\n")

            yield destination, write
    finally:
        if engine is not None:
            engine.Dispose()
