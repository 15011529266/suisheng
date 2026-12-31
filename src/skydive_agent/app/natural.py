"""Voices that sound like people. They are computed on this computer; what is read out goes nowhere.

A sentence is spoken in pieces: the first one is played while the next is being computed, so it starts soon.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

# (id, name for the user). The number is the speaker inside the pack.
VOICES: tuple[tuple[str, str], ...] = (
    ("kokoro:18", "女声 1 · 语调丰富"), ("kokoro:9", "女声 2 · 高低适中"), ("kokoro:3", "女声 3 · 高一些"), ("kokoro:13", "女声 4 · 低一些"),
    ("kokoro:59", "男声 1 · 语调丰富"), ("kokoro:63", "男声 2 · 低沉"), ("matcha", "女声 5 · 反应最快，只会读中文"))
SAMPLE = "你好，我是随声。微信已经打开了，要给谁发消息？"
FIRST, MOST = 3, 42  # characters of the first piece at least, and of the others at most
TOO_SLOW = 0.75  # seconds of work for one second of speech
_LOUD = 0.085  # wanted loudness (root mean square)

_UNITS = {"gb": "G", "mb": "兆", "kb": "K", "tb": "T", "km": "公里", "cm": "厘米", "mm": "毫米", "kg": "公斤", "ms": "毫秒"}
_ENDING = re.compile(r"(?<=[\w\u4e00-\u9fff])\.(?:docx?|xlsx?|pptx?|pdf|txt|png|jpe?g|gif|zip|rar|7z|exe|mp[34]|csv|md|html?|py|json)\b", re.I)
_SITE = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|cn|net|org|io|ai|tv|cc|gov|edu))\b", re.I)

_DIGITS = "零一二三四五六七八九"
_MEASURE = r"(?=\s*(?:个|条|张|次|遍|位|只|台|种|份|天|年|封|家|部|件|页|步|点(?!\d)|分钟|小时|周|处|段|行|列|句|首|倍|块|本|项|组|场|万|千|百))"
_NUMBER = re.compile(rf"(?P<nth>第\s*)?(?P<minus>(?<![\w.])-)?(?:(?P<year>\d{{4}})(?=\s*年)|(?P<parts>\d+(?:\.\d+)+)|(?P<two>(?<!月)(?<!点)2){_MEASURE}|(?P<whole>\d+))")


def _value(n: int) -> str:
    """1080 -> 一千零八十"""
    if n >= 10000:
        high, low = divmod(n, 10000)
        return ("两" if high == 2 else _value(high)) + "万" + ("" if not low else ("零" if low < 1000 else "") + _value(low))
    out, gap = "", False
    for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, unit)
        if d:
            out += ("零" if gap and out else "") + ("两" if d == 2 and not out and unit >= 100 else _DIGITS[d]) + name
            gap = False
        else:
            gap = True
    return out.removeprefix("一") if out.startswith("一十") else out or "零"


def numbers(text: str) -> str:
    """Numbers in words. The file that comes with the voices for this cannot be opened below a folder with a Chinese name."""
    one_by_one = lambda s: "".join(_DIGITS[int(c)] for c in s)  # noqa: E731
    whole = lambda s: one_by_one(s) if len(s) > 8 or (len(s) > 1 and s[0] == "0") else _value(int(s))  # noqa: E731

    def words(m: re.Match[str]) -> str:
        if m["year"]:
            said = one_by_one(m["year"])
        elif m["parts"]:
            first, *rest = m["parts"].split(".")
            said = "点".join([whole(first), *(one_by_one(r) for r in rest)])
        else:
            said = "两" if m["two"] and not m["nth"] else whole(m["two"] or m["whole"])
        cold = m["minus"] and re.match(r"\s*度", text[m.end() :])
        return ("第" if m["nth"] else "") + ("零下" if cold else "负" if m["minus"] else "") + said

    text = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", text)
    text = re.sub(r"(?<![\d-])(\d{1,4})\s*[-–]\s*(\d{1,4})(?![\d-])", r"\1到\2", text)
    return _NUMBER.sub(words, text)


def speakable(text: str) -> str:
    """Signs, sizes, file names, numbers and abbreviations as they are read out. The voices only know words."""
    s = re.sub(r"https?://(?:www\.)?|\bwww\.", "", text)
    s = _ENDING.sub("", s)
    s = _SITE.sub(lambda m: m[1].replace(".", " 点 "), s)
    s = re.sub(r"bilibili", "哔哩哔哩", s, flags=re.I)
    s = re.sub(r"(\d{4})-(\d{1,2})-(\d{1,2})", lambda m: f"{m[1]}年{int(m[2])}月{int(m[3])}日", s)
    s = re.sub(r"(?<![\d:])(\d{1,2}):(\d{2})(?::\d{2})?(?![\d:])", lambda m: f"{int(m[1])}点" + ("" if m[2] == "00" else f"零{int(m[2])}分" if m[2][0] == "0" else f"{m[2]}分"), s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*[%％]", r"百分之\1", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:℃|°C)", r"\1度", s)
    s = re.sub(r"(\d)\s*(gb|mb|kb|tb|km|cm|mm|kg|ms)\b", lambda m: m[1] + _UNITS[m[2].lower()], s, flags=re.I)
    s = re.sub(r"(?<=\d)[*×x](?=\d)", "乘", s)
    s = s.translate(str.maketrans({"+": "加", "&": "和", "@": " at ", "#": "井", "=": "等于", "_": " ", "/": " ", "\\": " ", "|": " ", "~": " ", "…": "，", "—": "，", "·": " ", "*": " "}))
    s = re.sub(r"[“”‘’\"'「」『』《》〈〉【】\[\]()（）{}<>`^]", " ", s)
    s = re.sub(r"[A-Za-z]+", lambda m: " " + (" ".join(m[0].lower()) if (m[0].isupper() and len(m[0]) <= 5) or len(m[0]) == 1 else m[0].lower()) + " ", s)
    s = re.sub(r"(?<=[\u4e00-\u9fff，。！？；：])\s+|\s+(?=[\u4e00-\u9fff，。！？；：])", " ", s)
    return re.sub(r"\s+", " ", numbers(s)).strip()


def pieces(text: str) -> list[str]:
    """Cut where one breathes: a short beginning, so that it can be heard soon, and longer parts after it."""
    out: list[str] = []
    for part in re.findall(r"[^，,。.！!？?；;：:\n]+(?:\.(?=\d)[^，,。.！!？?；;：:\n]+)*[，,。.！!？?；;：:\n]*", text):
        part = part.strip()
        if not re.search(r"\w", part):
            continue
        if out and (len(out[-1]) < (FIRST if len(out) == 1 else MOST // 2)) and len(out[-1]) + len(part) <= MOST:
            out[-1] += part
        else:
            out.append(part)
    return out


def even(x: np.ndarray) -> np.ndarray:
    """The same loudness for every voice, without clipping."""
    x = np.asarray(x, np.float32)
    if not x.size:
        return x
    loud = np.abs(x) > 0.01
    rms = float(np.sqrt(np.mean(x[loud] ** 2))) if loud.any() else 0.0
    return x * min(_LOUD / rms, 0.92 / float(np.abs(x).max())) if rms > 1e-4 else x


class Sound:
    """The loudspeaker. Plays what is put in and falls silent at once when asked to."""

    def __init__(self, rate: int, *, sd: Any = None) -> None:
        if sd is None:
            import sounddevice as sd
        self._left: deque[np.ndarray] = deque()
        self._lock = threading.Lock()
        self.rate = rate
        self.heard_to = 0.0  # when the last sample will have left the loudspeaker
        info = sd.query_devices(kind="output")
        for wanted in (rate, int(info["default_samplerate"])):
            try:
                self._out, self.rate = sd.OutputStream(samplerate=wanted, channels=1, dtype="float32", latency="low", callback=self._more), wanted
                break
            except Exception:  # noqa: BLE001 - PortAudio raises its own types; some devices take one rate only
                if wanted != rate:
                    raise
        self._late = float(self._out.latency)
        self._out.start()

    def _more(self, out: np.ndarray, frames: int, _time: Any, _status: Any) -> None:
        at = 0
        with self._lock:
            while at < frames and self._left:
                part = self._left.popleft()
                n = min(len(part), frames - at)
                out[at : at + n, 0] = part[:n]
                at += n
                if n < len(part):
                    self._left.appendleft(part[n:])
        out[at:] = 0
        if at:
            self.heard_to = time.monotonic() + self._late + frames / self.rate

    def play(self, x: np.ndarray, rate: int) -> None:
        if rate != self.rate and len(x):
            n = round(len(x) * self.rate / rate)
            x = np.interp(np.arange(n) * rate / self.rate, np.arange(len(x)), x).astype(np.float32)
        with self._lock:
            self._left.append(x)

    def busy(self) -> bool:
        return bool(self._left) or time.monotonic() < self.heard_to

    def close(self, *, now: bool = True) -> None:
        with self._lock:
            self._left.clear()
        self._out.abort() if now else self._out.stop()
        self._out.close()


def load(folder: Path, pack: str) -> Any:
    import sherpa_onnx as so

    f, threads = lambda name: str(folder / name), max(1, min(4, (os.cpu_count() or 2) // 2))
    if pack == "matcha":
        own = {"matcha": so.OfflineTtsMatchaModelConfig(acoustic_model=f("model-steps-3.onnx"), vocoder=f("vocos-16khz-univ.onnx"), lexicon=f("lexicon.txt"), tokens=f("tokens.txt"))}
    else:
        own = {"kokoro": so.OfflineTtsKokoroModelConfig(model=f("model.onnx"), voices=f("voices.bin"), tokens=f("tokens.txt"), lexicon=f"{f('lexicon-us-en.txt')},{f('lexicon-zh.txt')}")}
    return so.OfflineTts(so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(**own, num_threads=threads), max_num_sentences=1))


class Natural:
    """Same interface as the voices of Windows: `start` returns at once, `busy` says whether it is still talking, `stop` ends it at once."""

    def __init__(self, ready: Callable[[str], Path | None], *, load: Callable[[Path, str], Any] = load, sound: Callable[[int], Any] = Sound) -> None:
        self._ready, self._load, self._sound = ready, load, sound
        self._models: dict[str, Any] = {}
        self._made: OrderedDict[tuple[str, str, float], tuple[np.ndarray, int]] = OrderedDict()  # short answers come again and again
        self._work = threading.Lock()
        self._turn = 0  # changes with every start and stop
        self._talking = 0  # the turn that is still being computed or played
        self._used = time.monotonic()
        self.pace: dict[str, float] = {}  # pack -> seconds of work for a second of speech

    @staticmethod
    def has(voice: str) -> bool:
        return voice in dict(VOICES)

    def pick(self, voice: str) -> str:
        """The voice that is really used, "" when none of these can be."""
        if voice and voice not in dict(VOICES):
            return ""
        order = (voice.partition(":")[0],) if voice else ("matcha", "kokoro") if self.pace.get("kokoro", 0.0) > TOO_SLOW else ("kokoro", "matcha")
        for pack in (*order, *(p for p in ("kokoro", "matcha") if p not in order)):
            if self._ready(pack) is not None:
                return voice if voice.partition(":")[0] == pack else next(v for v, _ in VOICES if v.partition(":")[0] == pack)
        return ""

    def warm_up(self, voice: str = "") -> None:
        """Load the model and find out how fast it is here."""
        if (v := self.pick(voice)) and v.partition(":")[0] not in self.pace:
            self._make("好的，已经打开了。", v, 1.0)

    def rest(self, after_s: float) -> None:
        """Give the memory back when nothing was read out for a while."""
        if self._models and time.monotonic() - self._used > after_s and self._work.acquire(blocking=False):
            self._models = {}
            self._work.release()

    def start(self, text: str, voice: str, speed: float) -> None:
        v = self.pick(voice)
        parts = pieces(speakable(text))
        if not v:
            raise LookupError("声音还没有下载好")
        self._turn += 1
        turn = self._talking = self._turn
        threading.Thread(target=self._talk, args=(turn, parts, v, speed), name="voice", daemon=True).start()

    def busy(self) -> bool:
        return self._talking != 0

    def stop(self) -> None:
        self._turn += 1
        self._talking = 0

    def _talk(self, turn: int, parts: list[str], voice: str, speed: float) -> None:
        out: Any = None
        try:
            for part in parts:
                if self._turn != turn:
                    return
                x, rate = self._make(part, voice, speed)
                if self._turn != turn:
                    return
                if out is None:
                    out = self._sound(rate)
                out.play(x, rate)
            while out is not None and out.busy() and self._turn == turn:
                time.sleep(0.015)
        except Exception as exc:  # noqa: BLE001 - sound is never worth a crash
            print(f"[SuiSheng] Voice: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
        finally:
            if out is not None:
                out.close(now=self._turn != turn)
            if self._talking == turn:
                self._talking = 0

    def _make(self, text: str, voice: str, speed: float) -> tuple[np.ndarray, int]:
        key = (text, voice, speed)
        with self._work:
            self._used = time.monotonic()
            if key in self._made:
                self._made.move_to_end(key)
                return self._made[key]
            pack, _, number = voice.partition(":")
            if pack not in self._models:
                folder = self._ready(pack)
                if folder is None:
                    raise LookupError(pack)
                self._models = {pack: self._load(folder, pack)}  # one at a time, they are large
                self._models[pack].generate("好的。", sid=int(number or 0), speed=1.0)  # the first time is always slower
            t0 = time.perf_counter()
            made = self._models[pack].generate(text, sid=int(number or 0), speed=speed)
            x = even(made.samples)
            if len(x):
                took = (time.perf_counter() - t0) / (len(x) / made.sample_rate)
                self.pace[pack] = took if pack not in self.pace else self.pace[pack] * 0.7 + took * 0.3
            self._made[key] = x, made.sample_rate
            while len(self._made) > 60:
                self._made.popitem(last=False)
            return self._made[key]


__all__ = ["Natural", "SAMPLE", "Sound", "TOO_SLOW", "VOICES", "even", "numbers", "pieces", "speakable"]
