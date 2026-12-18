"""One local Windows speech session per desktop window, never a cloud fallback."""
import threading
import secrets
from contextlib import suppress

from .preferences import load


class Narrator:
    def __init__(self):
        self.lock = threading.RLock()
        self.commands = threading.Lock()
        self.worker = None
        self.session = ""
        self.state = "idle"
        self.paragraph = 0
        self.cancel = threading.Event()
        self.paused = threading.Event()

    def status(self):
        with self.lock:
            return dict(session=self.session, state=self.state, paragraph=self.paragraph)

    def stop(self):
        with self.commands:
            return self._stop()

    def _stop(self):
        self.cancel.set()
        if self.worker and self.worker.is_alive():
            self.worker.join(2)
        with self.lock:
            self.state = "idle"
            return self.status()

    def control(self, library, obj):
        op = obj.get("op")
        if op == "status":
            return self.status()
        with self.commands:
            if op == "start":
                entry = library.chapter(obj["book"], obj["chapter"])
                lines = entry["body"].split("\n")
                pos = obj.get("paragraph", 0)
                if type(pos) is not int or not 0 <= pos < len(lines):
                    raise ValueError("请选择要朗读的段落")
                self._stop()
                if self.worker and self.worker.is_alive():
                    raise ValueError("语音仍在停止，请稍后重试")
                self.paused.clear()
                self.cancel.clear()
                with self.lock:
                    self.session = secrets.token_hex(8)
                    self.paragraph = pos
                    self.state = "starting"
                    self.worker = threading.Thread(target=self._speak, args=(lines, pos, load(library.home)),
                                                   daemon=True, name="local-narrator")
                    self.worker.start()
                    return self.status()
            if obj.get("session") and obj["session"] != self.session:
                return self.status()
            if op == "stop":
                return self._stop()
            if op not in ("pause", "resume"):
                raise ValueError("未知的朗读操作")
            with self.lock:
                if self.state in ("playing","paused","starting"):
                    if op == "pause":
                        self.paused.set()
                        self.state = "paused"
                    else:
                        self.paused.clear()
                        self.state = "playing"
                return self.status()

    def _speak(self, lines, first, prefs):
        speaker = None
        try:
            from .audio import synthesizer
            speaker = synthesizer(prefs["voice"], prefs["rate"], prefs["volume"])
            speaker.SetOutputToDefaultAudioDevice()
            held = False
            for i in range(first,len(lines)):
                if self.cancel.is_set():
                    return
                text = lines[i].replace("【插图】","").strip()
                if not text:
                    continue
                with self.lock:
                    self.paragraph = i
                    self.state = "paused" if self.paused.is_set() else "playing"
                while self.paused.is_set():
                    if self.cancel.wait(.05):
                        return
                prompt = speaker.SpeakAsync(text)
                while not prompt.IsCompleted:
                    if self.cancel.wait(.06):
                        return
                    if held != self.paused.is_set():
                        held = not held
                        (speaker.Pause if held else speaker.Resume)()
                if held:
                    speaker.Resume()
                    held = False
            with self.lock:
                self.state = "finished"
        except Exception:
            with self.lock:
                self.state = "failed"
        finally:
            if speaker is not None:
                with suppress(Exception):
                    speaker.SpeakAsyncCancelAll()
                with suppress(Exception):
                    speaker.Dispose()
            if self.cancel.is_set():
                with self.lock:
                    self.state = "idle"
