"""Reads answers aloud with the voice that comes with Windows. Starts at once and stops at once."""
from __future__ import annotations

import queue
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from ..actions import com
from ..audio.tts import LocalDesktopTTSPlayer, clean_tts_text, contains_cjk

_CHINESE = ("804", "404", "c04", "1004")
NO_CHINESE_VOICE = "Windows 没有装中文语音，暂时不能朗读。可以在 Windows 设置的“时间和语言 > 语音”里添加"


class Sapi:
    """The speech interface of Windows, used from one thread only."""

    def __init__(self) -> None:
        com.join()
        import win32com.client

        self._voice = win32com.client.Dispatch("SAPI.SpVoice")
        self._default = self._voice.Voice

    def voices(self) -> list[tuple[str, bool]]:
        """(name, speaks Chinese)"""
        out = []
        for token in self._voice.GetVoices():
            langs = str(token.GetAttribute("Language")).lower().split(";")
            out.append((str(token.GetDescription()), any(x in _CHINESE for x in langs)))
        return out

    def start(self, text: str, voice: str, speed: float) -> None:
        tokens = list(self._voice.GetVoices())
        pick = next((t for t in tokens if voice and str(t.GetDescription()) == voice), None)
        if contains_cjk(text) and (pick is None or not self._chinese(pick)):
            pick = next((t for t in tokens if self._chinese(t)), None)
            if pick is None:
                raise LookupError(NO_CHINESE_VOICE)
        self._voice.Voice = pick or self._default
        self._voice.Rate = max(-10, min(10, round((speed - 1.0) * 8)))
        self._voice.Speak(text, 1 | 2 | 16)  # asynchronous, drop what is still being said, plain text

    @staticmethod
    def _chinese(token: Any) -> bool:
        return any(x in _CHINESE for x in str(token.GetAttribute("Language")).lower().split(";"))

    def busy(self) -> bool:
        return bool(self._voice.Status.RunningState & 2)

    def stop(self) -> None:
        self._voice.Speak("", 1 | 2)


class Player:
    """Where SAPI cannot be used directly: a helper process, a little slower to start."""

    def __init__(self) -> None:
        self._player = LocalDesktopTTSPlayer()

    def voices(self) -> list[tuple[str, bool]]:
        return []

    def start(self, text: str, voice: str, speed: float) -> None:
        if not self._player.speak_native(text, rate=speed):
            raise LookupError("这台电脑上没有可以朗读的语音")

    def busy(self) -> bool:
        return self._player.is_speaking

    def stop(self) -> None:
        self._player.stop()


def _engine() -> Any:
    if sys.platform == "win32":
        try:
            return Sapi()
        except Exception as exc:  # noqa: BLE001 - COM raises its own types
            print(f"[SuiSheng] SAPI unavailable: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
    return Player()


class Voices:
    """The natural voices where they are there, the ones of Windows otherwise."""

    def __init__(self, natural: Any, windows: Any) -> None:
        self._natural, self._windows = natural, windows
        self._now = natural

    def voices(self) -> list[tuple[str, bool]]:
        return self._windows.voices()

    def start(self, text: str, voice: str, speed: float) -> None:
        self._now.stop()
        ours = voice == "" or self._natural.has(voice)
        self._now = self._natural if ours and self._natural.pick(voice) else self._windows
        self._now.start(text, "" if ours and self._now is self._windows else voice, speed)

    def busy(self) -> bool:
        return self._now.busy()

    def stop(self) -> None:
        self._now.stop()


def chime() -> None:
    """Two short soft notes: "I am listening". Takes as long as they do, so it runs on a thread of its own."""
    if sys.platform != "win32":
        return
    import io
    import wave
    import winsound

    import numpy as np

    rate, out = 22050, []
    for hz, s in ((880.0, 0.07), (1318.5, 0.11)):
        t = np.arange(int(rate * s)) / rate
        out.append(np.sin(2 * np.pi * hz * t) * np.minimum(1, t / 0.008) * np.exp(-t * 16) * 0.22)
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.concatenate(out) * 32767).astype(np.int16).tobytes())
    try:
        winsound.PlaySound(data.getvalue(), winsound.SND_MEMORY)
    except RuntimeError:
        pass  # no sound device


class Speaker:
    ECHO_S = 0.5  # the room and the sound card are a little late

    def __init__(self, *, changed: Callable[[bool], None] = lambda on: None, trouble: Callable[[str], None] = lambda text: None, make: Callable[[], Any] = _engine) -> None:
        self._changed, self._trouble, self._make = changed, trouble, make
        self._jobs: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._text, self._ended = "", 0.0
        self._names: list[str] = []
        self._told = False
        self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
        self._thread.start()

    @property
    def audible(self) -> str:
        """What the microphone may be hearing from the loudspeaker right now."""
        text = self._text
        return text if text and (not self._ended or time.monotonic() - self._ended < self.ECHO_S) else ""

    @property
    def speaking(self) -> bool:
        return bool(self._text) and not self._ended

    @property
    def voices(self) -> list[str]:
        """Installed voices, the Chinese ones first."""
        return list(self._names)

    def say(self, text: str, *, voice: str = "", speed: float = 1.0) -> None:
        if cleaned := clean_tts_text(text, max_chars=300):
            self._jobs.put(("say", (cleaned, voice, speed)))

    def stop(self) -> None:
        self._jobs.put(("stop", None))

    def close(self) -> None:
        self._jobs.put(("close", None))
        self._thread.join(timeout=2)

    def _run(self) -> None:
        out = self._make()
        try:
            self._names = [n for n, _ in sorted(out.voices(), key=lambda v: not v[1])]
        except Exception as exc:  # noqa: BLE001
            print(f"[SuiSheng] No list of voices: {exc}", flush=True)
        while True:
            try:
                what, arg = self._jobs.get(timeout=0.05 if self.speaking else None)
            except queue.Empty:
                what, arg = "poll", None
            try:
                if what in ("stop", "close"):
                    if self.speaking:
                        out.stop()
                        self._over()
                    if what == "close":
                        return
                elif what == "say":
                    text, voice, speed = arg
                    out.start(text, voice, speed)
                    self._text, self._ended = text, 0.0
                    self._changed(True)
                elif not out.busy():
                    self._over()
            except LookupError as exc:
                if not self._told:
                    self._told = True
                    self._trouble(str(exc))
            except Exception as exc:  # noqa: BLE001 - sound is never worth a crash
                print(f"[SuiSheng] Speaking failed: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                self._over()

    def _over(self) -> None:
        if self.speaking:
            self._ended = time.monotonic()
            self._changed(False)
