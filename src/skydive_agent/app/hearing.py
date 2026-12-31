"""The second, careful look at a sentence: FunASR Nano, on this computer.

It understands loosely spoken wishes and the names of programs much better than the quick recognizer, but it needs
half a second or more for a sentence. So the quick one shows the words while they are being said and finds the end,
and this one has the last word. When it is missing, too slow or says something odd, the quick result counts.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np

from ..skills.sound import pinyin, soft
from .voice import RATE

PACK = "funasr-nano"
NEEDS_MEMORY = 7_400_000_000  # a computer sold with 8 GB has a little less
NEEDS_FREE = 1_900_000_000  # it takes 1.4 GB; more than there is would slow down everything else
MOST_SLOW = 3  # that many sentences in a row took too long: this computer is not made for it


def memory(*, free: bool = False) -> int:
    """Bytes of memory in this computer, or what is free of it just now. 0 when it cannot be found out."""
    if sys.platform == "win32":
        class Status(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong), *((n, ctypes.c_ulonglong) for n in ("total", "free", "page", "page_free", "virtual", "virtual_free", "extended"))]

        s = Status(size=ctypes.sizeof(Status))
        return int(s.free if free else s.total) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)) else 0
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_AVPHYS_PAGES" if free else "SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0


def threads() -> int:
    return max(2, min(6, (os.cpu_count() or 4) // 2))


def plausible(quick: str, careful: str) -> bool:
    """A language model that hears nothing clear may make something up. Both have to be about the same sounds."""
    a, b = [soft((x,)) for x in pinyin(quick)], [soft((x,)) for x in pinyin(careful)]
    if not b:
        return False
    if len(b) > 2 * len(a) + 6 or len(a) > 2 * len(b) + 6:
        return False
    return len(a) < 4 or SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.3


def load(folder: Path) -> Any:
    import sherpa_onnx as so

    f = lambda name: str(folder / name)  # noqa: E731
    return so.OfflineRecognizer.from_funasr_nano(encoder_adaptor=f("encoder_adaptor.int8.onnx"), llm=f("llm.int8.onnx"), embedding=f("embedding.int8.onnx"),
                                                 tokenizer=f("Qwen3-0.6B"), num_threads=threads(), language="中文")


class Careful:
    def __init__(self, folder: Path, *, load: Callable[[Path], Any] = load) -> None:
        self._folder, self._load = folder, load
        self._model: Any = None
        self._thread = ThreadPoolExecutor(1, "careful-ear")
        self.used = time.monotonic()
        self.slow = 0  # sentences in a row that took too long

    @property
    def awake(self) -> bool:
        return self._model is not None

    async def wake(self) -> None:
        """Load the model. It takes a few seconds and a good gigabyte of memory."""
        self.used = time.monotonic()
        await asyncio.get_running_loop().run_in_executor(self._thread, self._ready)

    def _ready(self) -> Any:
        if self._model is None:
            t0 = time.perf_counter()
            self._model = self._load(self._folder)
            self._run(b"\0\0" * (RATE // 2), ())  # the first time is always slower
            print(f"[SuiSheng] The careful recognizer is ready after {time.perf_counter() - t0:.1f} s", flush=True)
        return self._model

    def rest(self, after_s: float) -> None:
        """Give the memory back when nobody has said anything for a while."""
        if self._model is not None and time.monotonic() - self.used > after_s:
            self._thread.submit(self._forget)

    def _forget(self) -> None:
        self._model = None

    def close(self) -> None:
        self._thread.shutdown(wait=False, cancel_futures=True)

    async def hear(self, pcm: bytes, names: Iterable[str] = ()) -> str:
        """The sentence, "" when it took too long. `names` are words it may contain; every one of them costs time."""
        self.used = time.monotonic()
        limit, waking = 2.0 + 0.5 * len(pcm) / (2 * RATE), self._model is None
        work = asyncio.get_running_loop().run_in_executor(self._thread, self._run, pcm, tuple(names))
        done, _ = await asyncio.wait({work}, timeout=limit)
        if not done:
            work.cancel()
            work.add_done_callback(lambda f: f.cancelled() or f.exception())
            self.slow += not waking
            return ""
        self.slow = 0
        return work.result()

    def _run(self, pcm: bytes, names: tuple[str, ...]) -> str:
        model = self._ready() if self._model is None else self._model
        stream = model.create_stream()
        if names:
            stream.set_option("hotwords", ",".join(names))
        stream.accept_waveform(RATE, louder(pcm))
        model.decode_stream(stream)
        return str(stream.result.text).strip()


def louder(pcm: bytes) -> np.ndarray:
    """Quiet microphones are common. The loudest part is brought to a normal level."""
    x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    peak = float(np.percentile(np.abs(x), 99.8)) if len(x) else 0.0
    return np.clip(x * min(12.0, 0.5 / peak), -1.0, 1.0) if 0.002 < peak < 0.35 else x


__all__ = ["Careful", "MOST_SLOW", "NEEDS_FREE", "NEEDS_MEMORY", "PACK", "louder", "memory", "plausible"]
