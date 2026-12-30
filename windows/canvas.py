"""Drawings above everything on the screen: circles, arrows, speech bubbles, highlighter, numbers.

Two see-through windows cover all monitors, one for ink and a pale one for the highlighter. Clicks go
through them to the program below, and Windows leaves them out of screenshots, so the model never
sees its own drawings. They exist only while there is something to show.
"""
from __future__ import annotations

import ctypes
import itertools
import math
import time
import tkinter as tk
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field

if __package__:
    from . import look as lk
else:
    import look as lk

Rect = tuple[int, int, int, int]
INK, HALO, PAPER, TEXT = "#FF4B2B", "#FFFFFF", "#1D2129", "#FFFFFF"
MARKER, TAG, TAG_TEXT, FLASH = "#FFD400", "#FFE14D", "#16181C", "#2A6BF2"


@dataclass
class Mark:
    shape: str
    rect: Rect
    text: str = ""
    number: int = 0
    hwnd: int = 0
    tag: str = ""
    base: Rect | None = None  # where its window was when it was drawn
    moved: tuple[int, int] = (0, 0)
    until: float = 0.0  # 0: stays until it is cleared
    visible: bool = True

    @property
    def now(self) -> Rect:
        l, t, r, b = self.rect
        return l + self.moved[0], t + self.moved[1], r + self.moved[0], b + self.moved[1]


@dataclass
class _Layer:
    win: tk.Toplevel
    c: tk.Canvas
    shown: bool = field(default=False)


def loop_points(rect: Rect, gap: float) -> list[tuple[float, float]]:
    """A line around the rectangle: like a hand-drawn circle, or a rounded frame when it is very long."""
    l, t, r, b = rect
    w, h, cx, cy = max(1, r - l), max(1, b - t), (l + r) / 2, (t + b) / 2
    if max(w, h) <= 5 * min(w, h):
        a, c, n = w * 0.62 + gap, h * 0.62 + gap, 64
        out = []
        for i in range(n + 1):
            k = i / n
            angle, grow = math.radians(-118 + 384 * k), 0.975 + 0.05 * k  # the ends pass each other, as with a pen
            out.append((cx + a * grow * math.cos(angle), cy + c * grow * math.sin(angle)))
        return out
    x0, y0, x1, y1, q = l - gap, t - gap, r + gap, b + gap, min(gap * 1.6, h / 2 + gap)
    out = []
    for ox, oy, start in ((x1 - q, y0 + q, -90), (x1 - q, y1 - q, 0), (x0 + q, y1 - q, 90), (x0 + q, y0 + q, 180)):
        out += [(ox + q * math.cos(math.radians(start + 15 * i)), oy + q * math.sin(math.radians(start + 15 * i))) for i in range(7)]
    out = [*out, out[0]]
    dense: list[tuple[float, float]] = []
    for (ax, ay), (bx, by) in itertools.pairwise(out):  # even steps, so that it can be drawn little by little
        steps = max(1, int(math.dist((ax, ay), (bx, by)) // 24))
        dense += [(ax + (bx - ax) * i / steps, ay + (by - ay) * i / steps) for i in range(steps)]
    return [*dense, out[-1]]


class Canvas:
    LIFE = 12.0  # seconds a circle stays after the task is over
    DRAW_MS = 260

    def __init__(self, look: lk.Look, *, hidden: bool = True, on_show: Callable[[], None] = lambda: None) -> None:
        self.look, self.root, self.hidden, self._on_show = look, look.root, hidden, on_show
        self.marks: list[Mark] = []
        self.tags: list[int] = []
        self.kept_out = True  # Windows keeps the drawings out of screenshots
        self._ids = itertools.count(1)
        self._layers: dict[str, _Layer] = {}
        self._area = (0, 0, 0, 0)
        self._tag_hwnd, self._tag_base = 0, None
        self._flashes = 0
        self._was_down = False

    # ------------------------------------------------------------------ windows
    def _layer(self, name: str) -> tk.Canvas:
        if name not in self._layers:
            win = tk.Toplevel(self.root, bg=lk.KEY, bd=0, highlightthickness=0)
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            if lk.ON_WINDOWS:
                win.attributes("-transparentcolor", lk.KEY)
                if name == "marker":
                    win.attributes("-alpha", 0.4)
            c = tk.Canvas(win, bg=lk.KEY, bd=0, highlightthickness=0)
            c.pack(fill="both", expand=True)
            self._layers[name] = _Layer(win, c)
        layer = self._layers[name]
        area = lk.whole_screen(self.root)
        if area != self._area or not layer.shown:
            self._area = area
            l, t, r, b = area
            layer.win.geometry(f"{r - l}x{b - t}{l:+d}{t:+d}")
        if not layer.shown:
            layer.win.update_idletasks()
            self.kept_out = lk.dress(layer.win, through=True, hidden=self.hidden) and self.kept_out
            layer.win.deiconify()
            layer.shown = True
            if name == "marker" and "ink" in self._layers:
                self._layers["ink"].win.lift()
            self._on_show()
        return layer.c

    def step_aside(self, away: bool) -> None:
        for layer in self._layers.values():
            if layer.shown:
                layer.win.withdraw() if away else layer.win.deiconify()

    def handles(self) -> set[int]:
        return {lk.handle(x.win) for x in self._layers.values()}

    def _rest(self) -> None:
        """Nothing left to show: take the windows away."""
        if not self.marks and not self.tags and not self._flashes:
            for layer in self._layers.values():
                if layer.shown:
                    layer.win.withdraw()
                    layer.shown = False

    def set_hidden(self, hidden: bool) -> None:
        """Whether recordings and screenshots leave the drawings out."""
        self.hidden = hidden
        for layer in self._layers.values():
            lk.dress(layer.win, through=True, hidden=hidden)

    def close(self) -> None:
        for layer in self._layers.values():
            layer.win.destroy()
        self._layers.clear()

    # ------------------------------------------------------------------ drawing
    def _at(self, x: float, y: float) -> tuple[float, float]:
        return x - self._area[0], y - self._area[1]

    def _flat(self, points: list[tuple[float, float]]) -> list[float]:
        return [v for p in points for v in self._at(*p)]

    def add(self, shape: str, rect: Rect, text: str = "", number: int = 0, hwnd: int = 0) -> Mark:
        sp = self.look.sp
        m = Mark(shape if shape in ("circle", "arrow", "bubble", "highlight") else "circle", tuple(int(v) for v in rect), text, number, hwnd, f"m{next(self._ids)}", lk.window_rect(hwnd) if hwnd else None)  # type: ignore[arg-type]
        self.marks.append(m)
        ink = self._layer("ink")
        around = m.rect
        if m.shape == "circle":
            path = loop_points(m.rect, sp(8))
            around = (int(min(p[0] for p in path)), int(min(p[1] for p in path)), int(max(p[0] for p in path)), int(max(p[1] for p in path)))
            self._draw_line(ink, m.tag, path)
        elif m.shape == "highlight":
            l, t, r, b = m.rect
            g = self._layer("marker")
            g.create_rectangle(*self._at(l - sp(3), t - sp(2)), *self._at(r + sp(3), b + sp(2)), fill=MARKER, outline=MARKER, tags=m.tag)
        if m.shape == "arrow":
            around = self._arrow(ink, m, text)
        elif text:
            self._bubble(ink, m.tag, text, around)
        if number > 1 or (number == 1 and sum(x.number > 0 for x in self.marks) > 1):
            for other in self.marks:
                if other.number == 1 and other is not m and not ink.find_withtag(other.tag + "n"):
                    self._badge(ink, other)
            self._badge(ink, m)
        self._on_show()
        return m

    def _draw_line(self, c: tk.Canvas, tag: str, path: list[tuple[float, float]]) -> None:
        """The circle appears as if someone draws it."""
        w, flat = self.look.sp(4), self._flat(path)
        halo = c.create_line(*flat[:4], fill=HALO, width=w + self.look.sp(4), capstyle="round", joinstyle="round", tags=tag)
        line = c.create_line(*flat[:4], fill=INK, width=w, capstyle="round", joinstyle="round", tags=tag)
        begin = time.monotonic()

        def grow() -> None:
            if not c.winfo_exists() or not c.find_withtag(tag):
                return
            part = min(1.0, (time.monotonic() - begin) * 1000 / self.DRAW_MS)
            n = max(2, round(len(path) * part)) * 2
            dx, dy = next((m.moved for m in self.marks if m.tag == tag), (0, 0))
            piece = [v + (dx if i % 2 == 0 else dy) for i, v in enumerate(flat[:n])]
            c.coords(halo, *piece)
            c.coords(line, *piece)
            if part < 1:
                self.root.after(16, grow)

        grow()

    def _monitor(self, rect: Rect) -> Rect:
        """The monitor the rectangle is on, so that a bubble is not torn apart."""
        a = lk.api()
        if a is None:
            return self._area

        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        info = Info(ctypes.sizeof(Info))
        a.u.MonitorFromPoint.restype, a.u.MonitorFromPoint.argtypes = wintypes.HMONITOR, [wintypes.POINT, wintypes.DWORD]
        a.u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        mon = a.u.MonitorFromPoint(wintypes.POINT((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2), 2)
        if not a.u.GetMonitorInfoW(mon, ctypes.byref(info)):
            return self._area
        return info.work.left, info.work.top, info.work.right, info.work.bottom

    def _paper(self, c: tk.Canvas, tag: str, text: str, x: float, y: float, w: int, h: int, tail: list[tuple[float, float]] | None) -> None:
        q, sp = self.look.sp(9), self.look.sp
        corners = [(x + w - q, y + q, -90), (x + w - q, y + h - q, 0), (x + q, y + h - q, 90), (x + q, y + q, 180)]
        shape = [(ox + q * math.cos(math.radians(s + 18 * i)), oy + q * math.sin(math.radians(s + 18 * i))) for ox, oy, s in corners for i in range(6)]
        for grow, color in ((sp(2), INK), (0, PAPER)):
            if tail:
                c.create_polygon(*self._flat(tail), fill=color, outline=color, width=grow * 2 or 1, joinstyle="round", tags=tag)
            c.create_polygon(*self._flat(shape), fill=color, outline=color, width=grow * 2 or 1, joinstyle="round", tags=tag)
        c.create_text(*self._at(x + sp(13), y + h / 2), text=text, font=self.look.font(15, bold=True), fill=TEXT, anchor="w", justify="left", tags=tag)

    def _measure(self, text: str) -> tuple[str, int, int]:
        sp, f = self.look.sp, self.look.font(15, bold=True)
        text = self.look.wrap(text, sp(300), 15, bold=True, lines=6)
        rows = text.split("\n")
        return text, max(f.measure(r) for r in rows) + sp(27), len(rows) * f.metrics("linespace") + sp(17)

    def _bubble(self, c: tk.Canvas, tag: str, text: str, target: Rect) -> None:
        """Text on dark paper with a tail that points at the target: below it, else above, else beside."""
        sp, (l, t, r, b), (ml, mt, mr, mb) = self.look.sp, target, self._monitor(target)
        text, w, h = self._measure(text)
        gap, cx = sp(15), min(max((l + r) / 2, l + sp(18)), r)
        x = min(max(cx - w / 2, ml + sp(6)), mr - w - sp(6))
        tip = min(max(cx, x + sp(20)), x + w - sp(20))
        if b + gap + h <= mb - sp(4):
            y = b + gap
            tail = [(tip - sp(9), y + 1), (tip, y - sp(10)), (tip + sp(9), y + 1)]
        elif t - gap - h >= mt + sp(4):
            y = t - gap - h
            tail = [(tip - sp(9), y + h - 1), (tip, y + h + sp(10)), (tip + sp(9), y + h - 1)]
        else:
            y, cy = min(max((t + b) / 2 - h / 2, mt + sp(6)), mb - h - sp(6)), (t + b) / 2
            if r + gap + w <= mr:
                x = r + gap
                tail = [(x + 1, cy - sp(9)), (x - sp(10), cy), (x + 1, cy + sp(9))]
            else:
                x = max(ml + sp(6), l - gap - w)
                tail = [(x + w - 1, cy - sp(9)), (x + w + sp(10), cy), (x + w - 1, cy + sp(9))] if l - gap - w >= ml else []
        self._paper(c, tag, text, x, y, w, h, tail or None)

    def _arrow(self, c: tk.Canvas, m: Mark, text: str) -> Rect:
        """A bent arrow from the side with more room, with the text at its tail."""
        sp, (l, t, r, b), (ml, mt, mr, mb) = self.look.sp, m.rect, self._monitor(m.rect)
        cx, cy = (l + r) / 2, (t + b) / 2
        text, w, h = self._measure(text) if text else ("", 0, 0)
        down, right = mb - b >= t - mt, mr - r >= l - ml
        sy, sx = 1 if down else -1, 1 if right else -1
        tip = (cx, (b if down else t) + sy * sp(5))
        tail = (min(max(cx + sx * sp(76), ml + sp(20)), mr - sp(20)), min(max(tip[1] + sy * sp(74), mt + sp(20)), mb - sp(20)))
        bend = (cx + sx * sp(6), (tip[1] + tail[1]) / 2 + sy * sp(16))
        flat, head, width = self._flat([tail, bend, tip]), sp(17), sp(4)
        for extra, color in ((sp(4), HALO), (0, INK)):
            c.create_line(*flat, fill=color, width=width + extra, smooth=True, splinesteps=24, capstyle="round", arrow="last", arrowshape=(head + extra, head + sp(3) + extra, sp(8) + extra), tags=m.tag)
        if text:
            x = min(max(tail[0] - (sp(16) if right else w - sp(16)), ml + sp(6)), mr - w - sp(6))
            y = tail[1] - sp(2) if down else tail[1] - h + sp(2)
            self._paper(c, m.tag, text, x, min(max(y, mt + sp(4)), mb - h - sp(4)), w, h, None)
        return m.rect

    def _badge(self, c: tk.Canvas, m: Mark) -> None:
        r, (x, y) = self.look.sp(13), self._at(m.now[0] - self.look.sp(8), m.now[1] - self.look.sp(10))
        x, y = max(x, r + 2), max(y, r + 2)
        c.create_oval(x - r, y - r, x + r, y + r, fill=INK, outline=HALO, width=self.look.sp(2), tags=(m.tag, m.tag + "n"))
        c.create_text(x, y, text=str(m.number), fill="#FFFFFF", font=self.look.font(15, bold=True), tags=(m.tag, m.tag + "n"))

    def clear(self) -> None:
        for m in self.marks:
            self._erase(m)
        self.marks.clear()
        self._rest()

    def _erase(self, m: Mark) -> None:
        for layer in self._layers.values():
            layer.c.delete(m.tag)

    # ------------------------------------------------------------------ numbers and flashes
    def numbers(self, items: list[tuple[int, Rect]], hwnd: int = 0) -> None:
        if self.tags:
            self._layer("ink").delete("number")
        self.tags = [n for n, _ in items]
        if items:
            c, f, sp = self._layer("ink"), self.look.font(12, bold=True), self.look.sp
            self._tag_hwnd, self._tag_base = hwnd, lk.window_rect(hwnd) if hwnd else None
            for n, (l, t, _r, _b) in items:
                w, h = f.measure(str(n)) + sp(8), f.metrics("linespace") + sp(1)
                x, y = self._at(l - sp(4), t - h * 0.55)
                x, y = max(1, x), max(1, y)
                c.create_rectangle(x, y, x + w, y + h, fill=TAG, outline=TAG_TEXT, tags="number")
                c.create_text(x + w / 2, y + h / 2, text=str(n), font=f, fill=TAG_TEXT, tags="number")
        self._rest()

    def flash(self, rect: Rect) -> None:
        """Shows where a step was carried out, in place of a sliding pointer."""
        c, sp = self._layer("ink"), self.look.sp
        l, t, r, b = rect
        if r - l > sp(900) or b - t > sp(500):
            return self._rest()
        tag = f"f{next(self._ids)}"
        self._flashes += 1
        path = [(l - sp(3), t - sp(3)), (r + sp(3), t - sp(3)), (r + sp(3), b + sp(3)), (l - sp(3), b + sp(3))]
        c.create_polygon(*self._flat(path), fill="", outline=HALO, width=sp(5), joinstyle="round", tags=tag)
        c.create_polygon(*self._flat(path), fill="", outline=FLASH, width=sp(3), joinstyle="round", tags=tag)

        def off() -> None:
            self._flashes -= 1
            if c.winfo_exists():
                c.delete(tag)
                self._rest()

        self.root.after(300, off)

    # ------------------------------------------------------------------ over time
    def let_go(self, now: float | None = None) -> None:
        """The task is over: what is still circled goes away by itself."""
        for m in self.marks:
            m.until = m.until or (now or time.monotonic()) + self.LIFE

    @property
    def active(self) -> bool:
        return bool(self.marks or self.tags)

    def tick(self, pointer: tuple[int, int] | None = None, now: float | None = None) -> None:
        """Follow the windows, and take away what is done with. Call it often while `active`."""
        now, down = now or time.monotonic(), lk.pointer_down()
        clicked, self._was_down = down and not self._was_down, down
        for m in list(self.marks):
            l, t, r, b = m.now
            gap = self.look.sp(8)
            hit = clicked and pointer is not None and l - gap <= pointer[0] <= r + gap and t - gap <= pointer[1] <= b + gap
            if m.until and (now >= m.until or hit):
                self._erase(m)
                self.marks.remove(m)
            elif m.base is not None:
                self._follow(m, lk.window_rect(m.hwnd))
        if self.tags and self._tag_base is not None and lk.window_rect(self._tag_hwnd) != self._tag_base:
            self.numbers([])  # numbers belong to exactly this picture
        self._rest()

    def _follow(self, m: Mark, rect: Rect | None) -> None:
        assert m.base is not None
        if (rect is not None) != m.visible:
            m.visible = rect is not None
            for layer in self._layers.values():
                layer.c.itemconfigure(m.tag, state="normal" if m.visible else "hidden")
        if rect is not None and (to := (rect[0] - m.base[0], rect[1] - m.base[1])) != m.moved:
            dx, dy = to[0] - m.moved[0], to[1] - m.moved[1]
            m.moved = to
            for layer in self._layers.values():
                layer.c.move(m.tag, dx, dy)
