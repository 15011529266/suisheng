"""Text recognition on this computer: the engine built into Windows, or RapidOCR when it is installed.

Only areas that changed since the last picture are read again.
"""
from __future__ import annotations

import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
from PIL import Image

from . import com
from .screen_feed import Rect, boxes_of, changed_blocks, luma

_CJK = r"\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f"


@dataclass(frozen=True)
class TextLine:
    text: str
    rect: Rect
    words: tuple[tuple[str, Rect], ...] = ()


class Engine(Protocol):
    name: str

    def read(self, bgra: np.ndarray) -> list[TextLine]: ...


def join_words(words: list[tuple[str, Rect]]) -> str:
    """Put words together: blanks between Latin words, none between Chinese characters."""
    out = ""
    for w, _r in words:
        if out and not (re.search(f"[{_CJK}]$", out) or re.match(f"[{_CJK}]", w)):
            out += " "
        out += w
    return out


def split_line(words: list[tuple[str, Rect]]) -> list[TextLine]:
    """Cut a row at wide gaps, so that neighbouring menu entries become separate targets."""
    groups: list[list[tuple[str, Rect]]] = []
    for w in sorted((w for w in words if w[0].strip()), key=lambda w: w[1][0]):
        if groups:
            prev = groups[-1][-1][1]
            height = max(prev[3] - prev[1], w[1][3] - w[1][1])
            if w[1][0] - prev[2] <= 0.9 * height:
                groups[-1].append(w)
                continue
        groups.append([w])
    return [TextLine(join_words(g), (min(w[1][0] for w in g), min(w[1][1] for w in g), max(w[1][2] for w in g), max(w[1][3] for w in g)), tuple(g)) for g in groups]


class WinOcr:
    """`Windows.Media.Ocr`: offline, part of Windows, needs the language pack of the text."""

    name = "windows"

    def __init__(self) -> None:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        tags = [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
        pick = next((t for t in tags if t.lower().startswith("zh-hans") or t.lower() == "zh-cn"), None) or next((t for t in tags if t.lower().startswith("zh")), None)
        self.chinese = pick is not None
        self._engine = OcrEngine.try_create_from_language(Language(pick)) if pick else OcrEngine.try_create_from_user_profile_languages()
        if self._engine is None:
            raise OSError("no recognizer language installed")
        self.limit = int(OcrEngine.max_image_dimension)
        self._thread = ThreadPoolExecutor(1, "ocr", initializer=com.join)  # waiting for the answer is not possible in every thread

    def read(self, bgra: np.ndarray) -> list[TextLine]:
        return self._thread.submit(self._read, bgra).result()

    def _read(self, bgra: np.ndarray) -> list[TextLine]:
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap

        h, w = bgra.shape[:2]
        # Interface text is small; the engine reads it far better at twice the size.
        up = 2 if max(w, h) * 2 <= min(self.limit, 4200) else 1
        gray = Image.fromarray(luma(bgra, 1))
        if up > 1:
            gray = gray.resize((w * up, h * up), Image.Resampling.BICUBIC)
        bitmap = SoftwareBitmap.create_copy_from_buffer(gray.tobytes(), BitmapPixelFormat.GRAY8, gray.width, gray.height)
        result = self._engine.recognize_async(bitmap).get()
        out: list[TextLine] = []
        for line in result.lines:
            words = []
            for word in line.words:
                b = word.bounding_rect
                words.append((word.text, (int(b.x / up), int(b.y / up), int((b.x + b.width) / up + 0.5), int((b.y + b.height) / up + 0.5))))
            out += split_line(words)
        return out


class RapidOcr:
    """RapidOCR (Apache-2.0), offline as well. Optional download, reads Chinese without a language pack."""

    name = "rapidocr"
    chinese = True

    def __init__(self) -> None:
        from rapidocr import RapidOCR  # type: ignore[import-not-found]

        self._ocr = RapidOCR()

    def read(self, bgra: np.ndarray) -> list[TextLine]:
        res = self._ocr(np.ascontiguousarray(bgra[..., :3]))
        if res is None or getattr(res, "boxes", None) is None:
            return []
        out = []
        for box, text, score in zip(res.boxes, res.txts, res.scores):
            if score >= 0.5 and text.strip():
                xs, ys = [int(p[0]) for p in box], [int(p[1]) for p in box]
                out.append(TextLine(text.strip(), (min(xs), min(ys), max(xs), max(ys))))
        return out


class Reader:
    """Chooses an engine, remembers the last picture per window and re-reads only what changed."""

    def __init__(self, engine: Engine | None = None) -> None:
        self._lock = threading.Lock()
        self._engine, self._tried = engine, engine is not None
        self._seen: dict[int, tuple[np.ndarray, list[TextLine]]] = {}

    @property
    def engine(self) -> Engine | None:
        with self._lock:
            if not self._tried:
                self._tried = True
                self._engine = self._pick()
            return self._engine

    @staticmethod
    def _pick() -> Engine | None:
        if sys.platform != "win32":
            return None
        first: Any = None
        for cls in (WinOcr, RapidOcr):
            try:
                eng = cls()
            except Exception as exc:  # noqa: BLE001 - missing language pack or package
                print(f"[SuiSheng] Text recognition '{cls.name}' is not available: {type(exc).__name__}", flush=True)
                continue
            if eng.chinese:
                return eng
            first = first or eng
        return first

    def read(self, img: np.ndarray, key: int = 0) -> list[TextLine]:
        """Lines of text in an image, coordinates relative to it."""
        engine = self.engine
        if engine is None:
            return []
        small = luma(img)
        with self._lock:
            seen = self._seen.get(key)
        if seen is not None and seen[0].shape == small.shape:
            diff = changed_blocks(seen[0], small)
            if not diff.any():
                return seen[1]
            if diff.mean() < 0.35:
                lines = self._update(engine, img, seen[1], diff)
                self._store(key, small, lines)
                return lines
        lines = engine.read(img)
        self._store(key, small, lines)
        return lines

    def _store(self, key: int, small: np.ndarray, lines: list[TextLine]) -> None:
        with self._lock:
            self._seen = {key: (small, lines), **{k: v for k, v in list(self._seen.items())[:3] if k != key}}

    @staticmethod
    def _update(engine: Engine, img: np.ndarray, old: list[TextLine], diff: np.ndarray) -> list[TextLine]:
        """Read horizontal bands that contain changes; keep the lines outside of them."""
        h, w = img.shape[:2]
        bands: list[list[int]] = []
        for _l, t, _r, b in sorted(boxes_of(diff, limit=10_000), key=lambda r: r[1]):
            # Whole text lines only: grow the band over every old line it touches.
            t, b = max(0, t - 12), min(h, b + 12)
            for ln in old:
                if ln.rect[1] < b and ln.rect[3] > t:
                    t, b = min(t, ln.rect[1] - 2), max(b, ln.rect[3] + 2)
            t, b = max(0, t), min(h, b)
            if bands and t <= bands[-1][1]:
                bands[-1][1] = max(bands[-1][1], b)
            else:
                bands.append([t, b])
        keep = [ln for ln in old if not any(ln.rect[1] < b and ln.rect[3] > t for t, b in bands)]
        for t, b in bands:
            for ln in engine.read(img[t:b]):
                l1, t1, r1, b1 = ln.rect
                keep.append(TextLine(ln.text, (l1, t1 + t, r1, b1 + t), tuple((x, (r[0], r[1] + t, r[2], r[3] + t)) for x, r in ln.words)))
        return sorted(keep, key=lambda ln: (ln.rect[1], ln.rect[0]))

    def forget(self) -> None:
        with self._lock:
            self._seen.clear()
