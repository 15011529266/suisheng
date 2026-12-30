"""Numbers on the screenshot (Set-of-Mark), close-ups, and coordinates that map back to the screen.

The model picks a number; this computer knows exactly where that control is. Coordinates are only
needed for things without a name, and always refer to one specific picture.
"""
from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Callable, Iterable, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .locator import INTERACTIVE, Control, is_window_button
from .ocr import TextLine
from .screen_feed import Rect, area, clip

MAX_MARKS = 80
PALETTE = ("#d7263d", "#1b6ca8", "#2e7d32", "#8e24aa", "#b35900", "#00796b", "#c2185b", "#3949ab")


@dataclass(frozen=True)
class Mark:
    id: int
    control: Control

    @property
    def rect(self) -> Rect:
        return self.control.rect

    @property
    def name(self) -> str:
        return self.control.name

    @property
    def type(self) -> str:
        return self.control.type


@dataclass(frozen=True)
class Shot:
    """One picture for the model and the screen area it shows."""

    name: str  # window | desktop | zoom
    jpeg: bytes
    size: tuple[int, int]
    rect: Rect
    masked: bool = False

    def base64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    def to_screen(self, x: float, y: float, *, normalized: bool = False) -> tuple[int, int]:
        if x <= 1 and y <= 1 and (x % 1 or y % 1):  # some models answer in fractions, whatever they are told
            x, y, normalized = x * 1000, y * 1000, True
        w, h = (1000, 1000) if normalized else self.size
        l, t, r, b = self.rect
        px = l + (x + 0.5) * (r - l) / w - 0.5
        py = t + (y + 0.5) * (b - t) / h - 0.5
        return min(max(int(round(px)), l), r - 1), min(max(int(round(py)), t), b - 1)

    def from_screen(self, x: int, y: int, *, normalized: bool = False) -> tuple[int, int]:
        w, h = (1000, 1000) if normalized else self.size
        l, t, r, b = self.rect
        return int((x + 0.5 - l) * w / max(1, r - l)), int((y + 0.5 - t) * h / max(1, b - t))


# --------------------------------------------------------------------------- choosing what gets a number
def _overlap(a: Rect, b: Rect) -> float:
    """Share of the smaller rectangle that lies inside the other one."""
    i = area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))) if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]) else 0
    return i / max(1, min(area(a), area(b)))


def useful(c: Control, window: Rect) -> bool:
    if area(clip(c.rect, window)) < 0.4 * area(c.rect) or area(c.rect) < 36:
        return False
    if c.type in INTERACTIVE:
        return bool(c.name or c.value or c.editable or c.can & {"invoke", "toggle", "select"})
    if c.type in ("text", "image", "custom", "group", "pane", "progress", "tooltip", "list", "tree", "grid", "table"):
        return bool(c.name) and bool(c.can & {"invoke", "toggle", "select", "expand"})
    return False


def _rank(c: Control, window: Rect) -> tuple:
    big = area(c.rect) > 0.5 * area(window)
    order = 0 if c.focused or c.editable else 1 if c.type in ("button", "menuitem", "tab", "checkbox", "radio", "combobox", "link") else 2 if c.type != "cell" else 3
    return (not c.enabled, big, order, 0 if c.name else 1)


def merge(controls: Iterable[Control], lines: Iterable[TextLine], window: Rect) -> list[Control]:
    """Controls plus the recognised texts that no control covers."""
    items = [replace(c, rect=clip(c.rect, window)) for c in controls if useful(c, window)]
    named = [c for c in items if c.name]
    for ln in lines:
        text = ln.text.strip()
        if len(text) < 1 or area(ln.rect) < 40 or (len(text) == 1 and not text.isalnum()):
            continue
        box = clip(ln.rect, window)
        if any(_overlap(c.rect, box) > 0.6 and area(c.rect) < 12 * area(box) for c in named):
            continue
        items.append(Control("text", text[:120], box, src="ocr", words=ln.words))
    return items


def _targets(items: Sequence[Control]) -> list[Control]:
    """Without the parts of a control that do nothing the control itself would not do."""
    entries = [c for c in items if c.type in ("listitem", "treeitem", "cell")]
    boxes = [c for c in items if c.type == "combobox"]
    buttons = [c for c in items if c.type == "button"]

    def within(c: Control, those: list[Control], fits: Callable[[Control], bool] = lambda _o: True) -> bool:
        x, y = c.center
        near = (o for o in those if o.rect[1] <= y < o.rect[3] and o.rect[0] <= x < o.rect[2] and o is not c)
        return any(area(o.rect) >= area(c.rect) and _overlap(o.rect, c.rect) > 0.85 and fits(o) for o in near)

    def beside(b: Control, t: Control) -> bool:  # an arrow of the scroll bar that the thumb belongs to
        (l, u, r, d), (tl, tu, tr, td) = b.rect, t.rect
        return max(abs(l - tl), abs(r - tr)) <= 2 or max(abs(u - tu), abs(d - td)) <= 2

    parts: set[int] = set()
    for t in items:
        if t.type == "thumb" and len(arrows := [b for b in buttons if beside(b, t)]) >= 2:
            parts |= {id(t), *map(id, arrows)}
    return [
        c for c in items
        if id(c) not in parts
        # The columns of a file list: a click on the entry does the same, unless its name is being changed.
        and not (c.type == "edit" and not c.focused and within(c, entries, lambda e, c=c: c.readonly or bool(c.value) and c.value == e.name))
        and not (c.type in ("listitem", "text") and within(c, boxes))
    ]


def choose(items: Sequence[Control], window: Rect, *, limit: int = MAX_MARKS, first: int = 1) -> list[Mark]:
    """Drop duplicates, keep the most useful ones, number them in reading order."""
    items = _targets(items)
    ranked = sorted(items, key=lambda c: (_rank(c, window), is_window_button(c, window)))
    kept: list[Control] = []
    cells: dict[tuple[int, int], list[Control]] = {}
    for c in ranked:
        if len(kept) >= limit:
            break
        cx, cy = c.center
        near = [k for dx in (-1, 0, 1) for dy in (-1, 0, 1) for k in cells.get((cx // 64 + dx, cy // 64 + dy), ())]
        # A list entry and the text inside it are one target.
        if any(_overlap(k.rect, c.rect) > 0.85 and (area(k.rect) < 4 * area(c.rect) and area(c.rect) < 4 * area(k.rect)) and (not c.name or not k.name or _same(c.name, k.name)) for k in near):
            continue
        kept.append(c)
        cells.setdefault((cx // 64, cy // 64), []).append(c)
    rows: list[list[Control]] = []
    for c in sorted(kept, key=lambda c: c.center[1]):
        if rows and c.center[1] - rows[-1][0].center[1] < 12:
            rows[-1].append(c)
        else:
            rows.append([c])
    ordered = [c for row in rows for c in sorted(row, key=lambda c: c.rect[0])]
    return [Mark(first + i, c) for i, c in enumerate(ordered)]


# --------------------------------------------------------------------------- names
_NOISE = re.compile(r"[\s\u3000()（）\[\]【】:：,，.。…·'\"“”‘’|/\\_\-—*&]+|\((?:[A-Z])\)")


def norm_name(s: str) -> str:
    return _NOISE.sub("", re.sub(r"[(（]&?[A-Za-z][)）]", "", s or "")).lower()


def _same(a: str, b: str) -> bool:
    x, y = norm_name(a), norm_name(b)
    return bool(x) and bool(y) and (x == y or x in y or y in x)


def similarity(want: str, have: str) -> float:
    """0..1, how well a spoken or claimed name fits a control name."""
    x, y = norm_name(want), norm_name(have)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    if x in y:
        return 0.75 + 0.2 * len(x) / len(y)
    if y in x and len(y) >= 2:
        return 0.6 + 0.2 * len(y) / len(x)
    return 0.8 * SequenceMatcher(None, x, y).ratio()


def find_by_name(items: Iterable[Control], name: str, *, near: tuple[int, int] | None = None, radius: int = 0, at_least: float = 0.72) -> list[tuple[float, Control]]:
    """Controls whose name fits, best first. With `near` only those within `radius` pixels of the point."""
    out = []
    for c in items:
        s = similarity(name, c.name)
        if s < at_least:
            continue
        if near is not None:
            l, t, r, b = c.rect
            dx, dy = max(l - near[0], 0, near[0] - r + 1), max(t - near[1], 0, near[1] - b + 1)
            if dx * dx + dy * dy > radius * radius:
                continue
            s -= (dx * dx + dy * dy) ** 0.5 / 1000
        if c.type in INTERACTIVE:
            s += 0.02
        out.append((s, c))
    return sorted(out, key=lambda x: -x[0])


# --------------------------------------------------------------------------- drawing
def _font(px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for name in ("arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default(px)


_fonts: dict[int, ImageFont.ImageFont | ImageFont.FreeTypeFont] = {}


def font(px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    if px not in _fonts:
        _fonts[px] = _font(px)
    return _fonts[px]


def draw_marks(img: Image.Image, marks: Iterable[Mark], rect: Rect, *, px: int = 12) -> None:
    """Thin frame plus a small number tag per mark. Tags avoid each other and the text of the control."""
    d = ImageDraw.Draw(img)
    sx, sy = img.width / max(1, rect[2] - rect[0]), img.height / max(1, rect[3] - rect[1])
    f, taken = font(px), []
    for m in marks:
        l, t = (m.rect[0] - rect[0]) * sx, (m.rect[1] - rect[1]) * sy
        r, b = (m.rect[2] - rect[0]) * sx - 1, (m.rect[3] - rect[1]) * sy - 1
        if r <= 0 or b <= 0 or l >= img.width or t >= img.height:
            continue
        color, label = PALETTE[m.id % len(PALETTE)], str(m.id)
        d.rectangle((l, t, r, b), outline=color, width=1)
        w, h = d.textlength(label, font=f) + 4, px + 2
        spots = [(l, t - h), (l - w, t), (r - w, t - h), (l, t), (r - w, t), (r, t), (l, b), (r - w, b - h)]
        inside = [(max(0, min(x, img.width - w)), max(0, min(y, img.height - h))) for x, y in spots]
        spot = min(inside, key=lambda p: sum(_hit(p, w, h, q) for q in taken) * 1000 + inside.index(p))
        taken.append((spot[0], spot[1], w, h))
        d.rectangle((spot[0], spot[1], spot[0] + w, spot[1] + h), fill=color)
        d.text((spot[0] + 2, spot[1] + h / 2), label, fill="white", font=f, anchor="lm")


def _hit(p: tuple[float, float], w: float, h: float, q: tuple[float, float, float, float]) -> float:
    ix = min(p[0] + w, q[0] + q[2]) - max(p[0], q[0])
    iy = min(p[1] + h, q[1] + q[3]) - max(p[1], q[1])
    return ix * iy if ix > 0 and iy > 0 else 0.0


def draw_grid(img: Image.Image, *, normalized: bool = False, lines: int = 8) -> None:
    """Fine grid with coordinate labels in the unit the model answers in."""
    over = Image.new("RGBA", img.size)
    d, f = ImageDraw.Draw(over), font(11)
    for i in range(1, lines):
        x, y = img.width * i // lines, img.height * i // lines
        d.line((x, 0, x, img.height), fill=(255, 0, 80, 90))
        d.line((0, y, img.width, y), fill=(255, 0, 80, 90))
        for text, pos in ((str(1000 * i // lines if normalized else x), (x + 2, 1)), (str(1000 * i // lines if normalized else y), (1, y + 1))):
            d.rectangle((pos[0] - 1, pos[1], pos[0] + d.textlength(text, font=f) + 1, pos[1] + 12), fill=(255, 255, 255, 190))
            d.text(pos, text, fill=(200, 0, 60, 255), font=f)
    img.paste(over, (0, 0), over)


def to_rgb(bgra: np.ndarray) -> Image.Image:
    return Image.fromarray(np.ascontiguousarray(bgra[..., 2::-1]))


def encode(img: Image.Image, quality: int = 78) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def fit(size: tuple[int, int], max_edge: int, max_pixels: int = 0) -> tuple[int, int]:
    w, h = size
    k = min(1.0, max_edge / max(w, h))
    if max_pixels:
        k = min(k, (max_pixels / (w * h)) ** 0.5)
    return max(1, round(w * k)), max(1, round(h * k))


@dataclass
class Camera:
    """How pictures for the current model have to look."""

    max_edge: int = 1568
    max_pixels: int = 0
    normalized: bool = False
    quality: int = 78
    grid_lines: int = 8
    multiple: int = field(default=1)

    def _size(self, size: tuple[int, int]) -> tuple[int, int]:
        w, h = fit(size, self.max_edge, self.max_pixels)
        m = self.multiple
        return (max(m, w // m * m), max(m, h // m * m)) if m > 1 else (w, h)

    def window(self, bgra: np.ndarray, rect: Rect, marks: Sequence[Mark], *, name: str = "window") -> Shot:
        img = to_rgb(bgra)
        size = self._size(img.size)
        if size != img.size:
            img = img.resize(size, Image.Resampling.LANCZOS if size[0] * 2 > img.width else Image.Resampling.BOX)
        draw_marks(img, marks, rect)
        return Shot(name, encode(img, self.quality), size, rect)

    def zoom(self, bgra: np.ndarray, rect: Rect, box: Rect, marks: Sequence[Mark], *, edge: int = 1024) -> Shot:
        """Close-up of `box` cut from the original pixels, enlarged, with grid and numbers."""
        b = clip(box, rect)
        cut = to_rgb(bgra[b[1] - rect[1] : b[3] - rect[1], b[0] - rect[0] : b[2] - rect[0]])
        k = min(4.0, min(edge, self.max_edge) / max(cut.size))
        size = (max(1, round(cut.width * k)), max(1, round(cut.height * k)))
        img = cut.resize(size, Image.Resampling.LANCZOS)
        draw_grid(img, normalized=self.normalized, lines=self.grid_lines)
        inside = [m for m in marks if _overlap(m.rect, b) > 0.5 and area(m.rect) <= 1.5 * area(b)]
        draw_marks(img, inside, b, px=13)
        return Shot("zoom", encode(img, 85), size, b)


def grow(box: Rect, bounds: Rect, *, pad: int = 24, least: tuple[int, int] = (320, 200)) -> Rect:
    """Area around a target that is worth showing in a close-up."""
    l, t, r, b = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    dx, dy = max(0, least[0] - (r - l)) // 2, max(0, least[1] - (b - t)) // 2
    l, t, r, b = l - dx, t - dy, r + dx, b + dy
    w, h = min(r - l, bounds[2] - bounds[0]), min(b - t, bounds[3] - bounds[1])
    l, t = min(max(l, bounds[0]), bounds[2] - w), min(max(t, bounds[1]), bounds[3] - h)
    return l, t, l + w, t + h


def dense_area(marks: Sequence[Mark], rect: Rect, scale: float) -> Rect | None:
    """A crowded part that becomes unreadable when the picture is shrunk; worth a close-up right away."""
    if scale >= 0.8:
        return None
    small = [m for m in marks if (m.rect[3] - m.rect[1]) * scale < 11]
    if len(small) < 8:
        return None
    cols, rows = 4, 4
    w, h = (rect[2] - rect[0]) / cols, (rect[3] - rect[1]) / rows
    count: dict[tuple[int, int], int] = {}
    for m in small:
        cx, cy = m.control.center
        k = (min(cols - 1, int((cx - rect[0]) / w)), min(rows - 1, int((cy - rect[1]) / h)))
        count[k] = count.get(k, 0) + 1
    (x, y), n = max(count.items(), key=lambda kv: kv[1])
    if n < 6:
        return None
    return grow((int(rect[0] + x * w), int(rect[1] + y * h), int(rect[0] + (x + 1) * w), int(rect[1] + (y + 1) * h)), rect, pad=20)


def list_marks(marks: Iterable[Mark], *, limit: int = 0) -> str:
    """The short legend that goes with the picture."""
    out = []
    for m in marks:
        c = m.control
        bits = [f"@{m.id}", c.zh_type, c.name[:60].replace("\n", " ") or ("(密码框)" if c.password else "(无名)")]
        if c.value and c.value != c.name:
            v = c.value.replace("\n", "⏎")
            bits.append(f'= "{v[:60]}{"…" if len(v) > 60 else ""}"')
        flags = [n for ok, n in ((c.focused, "正在输入"), (c.password, "密码"), (c.checked is True, "已勾选"), (c.checked is False and c.type in ("checkbox", "radio"), "未勾选"),
                                 (c.selected, "已选中"), (c.expanded is True, "已展开"), (not c.enabled, "不可用")) if ok]
        if flags:
            bits.append(f"[{'，'.join(flags)}]")
        out.append(" ".join(bits))
    return "\n".join(out[:limit] if limit else out)


__all__ = ["Camera", "Mark", "Shot", "choose", "dense_area", "find_by_name", "grow", "list_marks", "merge", "similarity"]
