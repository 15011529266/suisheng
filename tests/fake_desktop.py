"""A small simulated Windows desktop with the same methods as `Win32`, for tests on any platform."""
from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from skydive_agent.actions import locator as uia
from skydive_agent.actions.clipboard import CF_UNICODETEXT, Snapshot, encode_text
from skydive_agent.actions.ocr import TextLine
from skydive_agent.actions.win32 import (
    NAMED_KEYS, VK_BACK, VK_CONTROL, VK_MENU, VK_RETURN, VK_SHIFT, Key, Mouse, WindowInfo,
)

Rect = tuple[int, int, int, int]


def inside(r: Rect, x: int, y: int) -> bool:
    return r[0] <= x < r[2] and r[1] <= y < r[3]


@dataclass
class Control:
    kind: str  # button, edit, check, listitem, text ...
    name: str
    rect: Rect
    text: str = ""
    password: bool = False
    enabled: bool = True
    selected_all: bool = False
    on_click: Callable[["FakeDesktop", "Control"], None] | None = None
    clicks: int = 0
    # What the UI Automation interface of this control supports.
    patterns: set[str] = field(default_factory=set)
    readable: bool = True  # the program reports the content of the box
    accessible: bool = True  # the program tells UI Automation about this control at all
    accepts_value: bool = True
    slow: int = 0  # letters that appear between two looks, 0: all at once
    shown: int = 0
    told: int = 0  # how often the program heard of a change that did not come from the keyboard
    cut: int = 0  # the program tells no more letters than this
    checked: bool = False
    chosen: bool = False
    open: bool = False
    scrolled: int = 0
    silent: int = 0  # how often it was operated without the mouse
    cls: str = ""
    aid: str = ""
    path: tuple[str, ...] = ()


@dataclass
class Window:
    hwnd: int
    title: str
    exe: str
    rect: Rect
    controls: list[Control] = field(default_factory=list)
    cls: str = "TestWindow"
    pid: int = 0
    owner: int = 0
    minimized: bool = False
    topmost: bool = False
    focus: Control | None = None
    enter: str = "newline"  # newline | send | click-default
    sent: list[str] = field(default_factory=list)
    keys: list[tuple[int, ...]] = field(default_factory=list)
    url: str = ""
    busy: float = 0.0  # seconds until it does what the keys ask for
    disabled: bool = False  # a dialog of its own has to be answered first


class FakeClipboard:
    def __init__(self, items: list[tuple[int, bytes]] | None = None, *, restorable: bool = True) -> None:
        self.items, self.restorable, self.seq, self.private = list(items or []), restorable, 1, False
        self.reader: int | None = None
        self._late = False

    def sequence(self) -> int:
        return self.seq

    def snapshot(self) -> Snapshot:
        return Snapshot(list(self.items)) if self.restorable else Snapshot([], False, "Embed Source")

    def put(self, items: list[tuple[int, bytes]], *, private: bool = False) -> int:
        self.items, self.private, self.seq, self.restorable, self._late = list(items), private, self.seq + 1, True, False
        return self.seq

    def offer(self, text: str) -> None:
        self.put_text(text, private=True)
        self._late, self.reader = True, None

    def offered(self) -> bool:
        return self._late

    def put_text(self, text: str, *, private: bool = False) -> int:
        return self.put([(CF_UNICODETEXT, encode_text(text))], private=private)

    def is_private(self) -> bool:
        return self.private

    def get_text(self) -> str:
        data = dict(self.items).get(CF_UNICODETEXT, b"")
        return data.decode("utf-16-le", "surrogatepass").split("\0", 1)[0].replace("\r\n", "\n")


class FakeDesktop:
    def __init__(self, windows: list[Window] | None = None, *, screen: Rect = (0, 0, 1920, 1080), scale: float = 1.0) -> None:
        self.stack = list(windows or [])  # front to back
        for i, w in enumerate(self.stack):
            w.pid = w.pid or 1000 + i
        self.screen, self.scale = screen, scale
        self.pos = (960, 540)
        self.now = 100.0
        self.last_input = 0.0
        self.down: set[int] = set()
        self.buttons: set[str] = set()
        self.calls: list[list[Any]] = []
        self.before_send: list[Callable[["FakeDesktop", list[Any]], None]] = []
        self.accept: Callable[[int], int] = lambda n: n
        self.board = FakeClipboard()
        self.watcher = 0  # another program that reads whatever is copied
        self.fg: int | None = None
        self._hi = 0
        self.drag_from: tuple[int, int] | None = None
        self.drags: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.wheel: list[tuple[int, int, int, bool]] = []
        self.closed: list[int] = []
        self.todo: list[tuple[float, Callable[[], None]]] = []
        self.chinese = False  # an input method is on
        self.ticks: list[Callable[[], None]] = []

    # -- time
    def clock(self) -> float:
        return self.now

    def after(self, delay: float, fn: Callable[[], None]) -> None:
        """Run `fn` once the simulated clock has moved on by `delay` seconds."""
        self.todo.append((self.now + delay, fn))

    def sleep(self, s: float) -> None:
        end = self.now + s
        while self.todo and min(t for t, _ in self.todo) <= end:
            t, fn = min(self.todo, key=lambda x: x[0])
            self.todo.remove((t, fn))
            self.now = max(self.now, t)
            fn()
        self.now = end
        for tick in list(self.ticks):
            tick()

    # -- windows
    def win(self, hwnd: int) -> Window | None:
        return next((w for w in self.stack if w.hwnd == hwnd), None)

    def front(self) -> Window | None:
        if self.fg is not None:
            return self.win(self.fg)
        return next((w for w in self.stack if not w.minimized), None)

    def popup(self, window: Window) -> Window:
        window.pid = window.pid or 5000 + window.hwnd
        self.stack.insert(0, window)
        self.fg = window.hwnd
        return window

    def foreground_hwnd(self) -> int:
        w = self.front()
        return w.hwnd if w else 0

    def foreground(self) -> WindowInfo | None:
        w = self.front()
        return self.info(w.hwnd) if w else None

    def info(self, hwnd: int) -> WindowInfo:
        w = self.win(hwnd)
        return WindowInfo(hwnd, w.title, w.cls, w.pid, w.exe, w.rect, w.minimized) if w else WindowInfo(hwnd)

    def windows(self, every: bool = False) -> list[WindowInfo]:
        return [self.info(w.hwnd) for w in self.stack if w.title or every]

    def is_window(self, hwnd: int) -> bool:
        return self.win(hwnd) is not None

    def is_enabled(self, hwnd: int) -> bool:
        w = self.win(hwnd)
        return w is not None and not w.disabled

    def is_maximized(self, hwnd: int) -> bool:
        return False

    def root_at(self, x: int, y: int) -> int:
        return next((w.hwnd for w in sorted(self.stack, key=lambda w: not w.topmost) if not w.minimized and inside(w.rect, x, y)), 0)

    def root_owner(self, hwnd: int) -> int:
        w = self.win(hwnd)
        return self.root_owner(w.owner) if w and w.owner else hwnd

    def focus_hwnd(self, hwnd: int) -> int:
        w = self.win(hwnd)
        return hwnd * 100 + (w.controls.index(w.focus) + 1 if w.focus in w.controls else 0) if w and w.focus else 0

    def activate(self, hwnd: int, *, timeout: float = 0.6) -> bool:
        w = self.win(hwnd)
        if not w:
            return False
        w.minimized = False
        self.stack.remove(w)
        self.stack.insert(0, w)
        self.fg = hwnd
        return True

    def show(self, hwnd: int, how: int) -> None:
        if w := self.win(hwnd):
            w.minimized = how == 6

    def place(self, hwnd: int, rect: Rect | None = None, *, bottom: bool = False) -> None:
        if (w := self.win(hwnd)) and rect:
            w.rect = rect

    def message_text(self, hwnd: int, msg: int, wparam: int, text: str) -> int | None:
        w = self.win(hwnd // 100)
        if w is None or not 0 < hwnd % 100 <= len(w.controls):
            return None
        c, plain = w.controls[hwnd % 100 - 1], text.replace("\r\n", "\n")
        c.text = plain if msg == 0x0C or c.selected_all else c.text + plain
        c.selected_all = False
        c.told += 1 if msg == 0xC2 else 0
        return 1

    def message(self, hwnd: int, msg: int, wparam: int = 0, lparam: int = 0) -> int | None:
        w = self.win(hwnd // 100)
        if w is None or not 0 < hwnd % 100 <= len(w.controls):
            return None
        if msg == 0xB1:  # EM_SETSEL
            w.controls[hwnd % 100 - 1].selected_all = (wparam, lparam) == (0, -1)
        return 0

    def close(self, hwnd: int) -> None:
        self.closed.append(hwnd)
        self.stack = [w for w in self.stack if w.hwnd != hwnd]
        if self.fg == hwnd:
            self.fg = None

    def rect(self, hwnd: int) -> Rect:
        return self.info(hwnd).rect

    # -- pointer
    def cursor(self) -> tuple[int, int]:
        return self.pos

    def virtual_screen(self) -> Rect:
        return self.screen

    def dpi_scale(self, x: int, y: int) -> float:
        return self.scale

    def is_down(self, vk: int) -> bool:
        return vk in self.down or {1: "left", 2: "right", 4: "middle"}.get(vk) in self.buttons

    def tick_ms(self) -> int:
        return int(self.now * 1000)

    def swapped_buttons(self) -> bool:
        return False

    def writes_chinese(self, hwnd: int) -> bool:
        return self.chinese

    def idle_ms(self) -> int:
        return int((self.now - self.last_input) * 1000)

    # -- the user's own hands
    def user_moves(self, x: int, y: int) -> None:
        self.pos, self.last_input = (x, y), self.now

    # -- input
    def vk_for(self, key: str) -> tuple[int, tuple[int, ...]] | None:
        if key in NAMED_KEYS:
            return NAMED_KEYS[key], ()
        if len(key) == 1 and key.isascii() and key.isalnum():
            return ord(key.upper()), (VK_SHIFT,) if key.isupper() else ()
        return {"+": (0xBB, (VK_SHIFT,)), "-": (0xBD, ()), "/": (0xBF, ())}.get(key)

    def send(self, events: list[Any]) -> int:
        for hook in list(self.before_send):
            hook(self, events)
        n = max(0, min(len(events), self.accept(len(events))))
        self.calls.append(list(events[:n]))
        self.last_input = self.now
        for ev in events[:n]:
            self._key(ev) if isinstance(ev, Key) else self._mouse(ev)
        return n

    def _type(self, ch: str) -> None:
        w = self.front()
        if w is None:
            return
        c = w.focus
        if c is None or c.kind != "edit" or not c.enabled:
            return
        if c.selected_all:
            c.text, c.selected_all = "", False
        c.text += ch

    def _key(self, ev: Key) -> None:
        if ev.unit is not None:
            if ev.up:
                return
            if 0xD800 <= ev.unit < 0xDC00:
                self._hi = ev.unit
                return
            if 0xDC00 <= ev.unit < 0xE000:
                self._type(chr(0x10000 + ((self._hi - 0xD800) << 10) + (ev.unit - 0xDC00)))
                return
            self._type(chr(ev.unit))
            return
        if ev.up:
            self.down.discard(ev.vk)
            return
        self.down.add(ev.vk)
        w = self.front()
        if w is None or ev.vk in (VK_SHIFT, VK_CONTROL, VK_MENU, 0x5B):
            return
        chord = tuple(sorted(self.down))
        w.keys.append(chord)
        c = w.focus
        if VK_CONTROL in self.down:
            if ev.vk == 0x56:
                self.after(w.busy, lambda: self._paste(w)) if w.busy else self._paste(w)
            elif ev.vk == 0x41 and c is not None:
                c.selected_all = True
            return
        if ev.vk == VK_RETURN:
            if w.enter == "send" and VK_SHIFT not in self.down and c is not None:
                w.sent.append(c.text)
                c.text = ""
            elif w.enter != "none":
                self._type("\n")
        elif ev.vk == VK_BACK and c is not None:
            c.text = "" if c.selected_all else c.text[:-1]
            c.selected_all = False
        elif 0x20 == ev.vk or 0x30 <= ev.vk <= 0x5A:
            self._type(chr(ev.vk) if VK_SHIFT in self.down else chr(ev.vk).lower())

    def _paste(self, w: Window) -> None:
        self.board.reader = self.watcher or w.pid
        for ch in self.board.get_text():
            self._type(ch)

    def _mouse(self, ev: Mouse) -> None:
        if ev.x is not None and ev.y is not None:
            self.pos = (ev.x, ev.y)
        if ev.wheel:
            self.wheel.append((*self.pos, ev.wheel, ev.horizontal))
        if not ev.button:
            return
        if not ev.up:
            self.buttons.add(ev.button)
            self.drag_from = self.pos
            return
        self.buttons.discard(ev.button)
        if self.drag_from and self.drag_from != self.pos:
            self.drags.append((self.drag_from, self.pos))
            self.drag_from = None
            return
        hwnd = self.root_at(*self.pos)
        if not hwnd:
            return
        self.activate(hwnd)
        w = self.win(hwnd)
        assert w is not None
        for c in w.controls:
            if inside(c.rect, *self.pos) and c.enabled:
                c.clicks += 1
                if c.kind == "edit":
                    w.focus = c
                if c.kind == "check":
                    c.checked = not c.checked
                if c.on_click:
                    c.on_click(self, c)
                break


# --------------------------------------------------------------------------- what the desktop looks like
class FakePixels:
    """Draws the simulated windows. Every text is a bar in a colour of its own, which `FakeOcr` can read back."""

    texts: dict[tuple[int, int, int], str] = {}

    def __init__(self, desktop: FakeDesktop) -> None:
        self.d = desktop
        self.grabs = 0
        self.printable: Callable[[int], bool] = lambda hwnd: True

    @classmethod
    def colour(cls, text: str) -> tuple[int, int, int]:
        for c, t in cls.texts.items():
            if t == text:
                return c
        i = len(cls.texts) + 1
        c = (i % 251, 128 + i * 97 % 128, 1 + i // 251)
        cls.texts[c] = text
        return c

    def _bar(self, img: np.ndarray, x: int, y: int, text: str, width: int, height: int) -> None:
        if text and width > 2 and height > 2:
            h, w = min(14, height), min(width, 7 * len(text) + 4)
            bar = np.zeros((h, w, 3), np.uint8)
            strokes = np.random.default_rng(zlib.crc32(text.encode())).random((h // 2 + 1, w // 2 + 1)) < 0.5  # every text looks different
            on = np.repeat(np.repeat(strokes, 2, 0), 2, 1)[:h, :w]
            on[[0, -1]] = on[:, [0, -1]] = True
            bar[on] = self.colour(text)
            y0, x0 = max(0, -y), max(0, -x)
            part = img[max(0, y) : max(0, y + h), max(0, x) : max(0, x + w), :3]
            part[:] = bar[y0 : y0 + part.shape[0], x0 : x0 + part.shape[1]]

    def _draw(self, w: Window, img: np.ndarray, ox: int, oy: int) -> None:
        l, t, r, b = w.rect[0] - ox, w.rect[1] - oy, w.rect[2] - ox, w.rect[3] - oy
        img[max(0, t) : max(0, b), max(0, l) : max(0, r)] = (240, 240, 240, 255)
        self._bar(img, l + 8, t + 8, w.title, r - l - 120, 14)
        for c in w.controls:
            x1, y1, x2, y2 = c.rect[0] - ox, c.rect[1] - oy, c.rect[2] - ox, c.rect[3] - oy
            y1c, y2c, x1c, x2c = max(0, t, y1), max(0, min(y2, b)), max(0, l, x1), max(0, min(x2, r))
            if y2c <= y1c or x2c <= x1c:
                continue
            img[y1c:y2c, x1c:x2c, :3] = 255 if c.kind == "edit" else (225 if c.enabled else 200)
            shown = "•" * len(c.text) if c.password else c.text if c.kind == "edit" else c.name
            self._bar(img, x1 + 3, y1 + max(2, min((y2 - y1 - 14) // 2, 10)), shown, x2 - x1 - 6, y2 - y1 - 4)
            if c.kind == "check" and c.checked:
                img[y1c + 2 : y1c + 12, x1c + 2 : x1c + 12, :3] = 0

    def grab(self, rect: Rect) -> np.ndarray:
        self.grabs += 1
        l, t, r, b = rect
        img = np.full((b - t, r - l, 4), 60, np.uint8)
        for w in reversed(self.d.stack):
            if not w.minimized:
                self._draw(w, img, l, t)
        return img

    def window(self, hwnd: int, rect: Rect) -> np.ndarray | None:
        w = self.d.win(hwnd)
        if w is None or w.minimized or not self.printable(hwnd):
            return None
        img = np.full((rect[3] - rect[1], rect[2] - rect[0], 4), 60, np.uint8)
        self._draw(w, img, rect[0], rect[1])
        return img


class FakeOcr:
    name = "fake"

    def __init__(self) -> None:
        self.reads = 0

    def read(self, img: np.ndarray) -> list[TextLine]:
        self.reads += 1
        flat = img[..., 0].astype(np.uint32) | img[..., 1].astype(np.uint32) << 8 | img[..., 2].astype(np.uint32) << 16
        out = []
        for v in np.unique(flat):
            text = FakePixels.texts.get((int(v) & 255, int(v) >> 8 & 255, int(v) >> 16))
            if text is None or not text.strip("•"):
                continue
            ys, xs = np.nonzero(flat == v)
            for part in np.split(np.arange(len(ys)), np.nonzero(np.diff(ys) > 4)[0] + 1):  # the same text further down
                x, y = xs[part], ys[part]
                out.append(TextLine(text, (int(x.min()), int(y.min()), int(x.max()) + 1, int(y.max()) + 1)))
        return sorted(out, key=lambda ln: (ln.rect[1], ln.rect[0]))


class FakeElement:
    """Stands for a live UI Automation element."""

    def __init__(self, d: FakeDesktop, w: Window, c: Control) -> None:
        self.d, self.w, self.c = d, w, c

    def SetFocus(self) -> None:  # noqa: N802 - name of the real interface
        if self.c.kind != "edit":
            raise OSError("cannot take the focus")
        self.w.focus = self.c


class FakePattern:
    CurrentHorizontalScrollPercent = -1.0

    def __init__(self, el: FakeElement) -> None:
        self.el = el

    def _fire(self) -> None:
        c = self.el.c
        c.silent += 1
        if c.on_click:
            c.on_click(self.el.d, c)

    def Invoke(self) -> None:  # noqa: N802
        self._fire()

    def Toggle(self) -> None:  # noqa: N802
        self.el.c.checked = not self.el.c.checked
        self._fire()

    def Select(self) -> None:  # noqa: N802
        self.el.c.chosen = True
        self._fire()

    def Expand(self) -> None:  # noqa: N802
        self.el.c.open = True
        self._fire()

    def Collapse(self) -> None:  # noqa: N802
        self.el.c.open = False

    def SetValue(self, text: str) -> None:  # noqa: N802
        if not self.el.c.accepts_value:
            return
        self.el.c.text = text

    @property
    def CurrentVerticalScrollPercent(self) -> float:  # noqa: N802
        return float(self.el.c.scrolled)

    def Scroll(self, h: int, v: int) -> None:  # noqa: N802
        self.el.c.scrolled = max(0, min(100, self.el.c.scrolled + {0: -10, 1: -2, 3: 10, 4: 2}.get(v, 0)))


_KINDS = {"check": "checkbox"}


class FakeUia:
    """UI Automation of the simulated desktop: what a real program would tell about its controls."""

    def __init__(self, desktop: FakeDesktop) -> None:
        self.d = desktop
        self.scans = 0

    def _control(self, w: Window, c: Control) -> uia.Control:
        can = frozenset(c.patterns)
        return uia.Control(
            _KINDS.get(c.kind, c.kind), c.name, c.rect, value="" if c.password or not c.readable or c.kind != "edit" else self._told(c)[: uia.VALUE_LIMIT], enabled=c.enabled,
            focused=w.focus is c and self.d.front() is w, password=c.password, selected=c.chosen, checked=c.checked if c.kind == "check" else None,
            expanded=c.open if "expand" in can else None, can=can, hwnd=w.hwnd * 100 + w.controls.index(c) + 1, cls=c.cls, aid=c.aid, ref=FakeElement(self.d, w, c))

    def scan(self, hwnd: int, exe: str = "") -> uia.Scan:
        self.scans += 1
        w = self.d.win(hwnd)
        if w is None:
            raise OSError("window is gone")
        return uia.Scan(tuple(self._control(w, c) for c in w.controls if c.accessible), url=w.url, at=self.d.now)

    def focused(self) -> uia.Control | None:
        w = self.d.front()
        return self._control(w, w.focus) if w and w.focus and w.focus in w.controls and w.focus.accessible else None

    def at(self, x: int, y: int) -> uia.Control | None:
        w = self.d.win(self.d.root_at(x, y))
        c = next((c for c in w.controls if c.accessible and inside(c.rect, x, y)), None) if w else None
        return self._control(w, c) if w and c else None

    def path(self, el: FakeElement) -> tuple[str, ...]:
        return el.c.path

    def text(self, el: FakeElement) -> str | None:
        return self._told(el.c) if el.w in self.d.stack and el.c.readable and el.c.kind == "edit" else None

    def _told(self, c: Control) -> str:
        """What the program shows so far. A slow one takes its keys one by one, a few between two looks."""
        if c.slow:
            c.shown = min(len(c.text), c.shown + c.slow)
            return c.text[: c.shown]
        return c.text[: c.cut or None]

    def refresh(self, el: FakeElement) -> uia.Control | None:
        return self._control(el.w, el.c) if el.w in self.d.stack and el.c in el.w.controls else None

    def pattern(self, el: FakeElement, pid: int, name: str) -> FakePattern:
        need = {uia.PAT_INVOKE: "invoke", uia.PAT_VALUE: "value", uia.PAT_SELECT: "select", uia.PAT_TOGGLE: "toggle", uia.PAT_EXPAND: "expand", uia.PAT_SCROLL: "scroll"}[pid]
        if need not in el.c.patterns or not el.c.enabled:
            raise OSError(f"{name} is not supported")
        return FakePattern(el)


def notepad(hwnd: int = 10, title: str = "无标题 - 记事本", **kw: Any) -> Window:
    box = Control("edit", "文本编辑器", (110, 160, 890, 690))
    w = Window(hwnd, title, "notepad.exe", (100, 100, 900, 700), [box], **kw)
    w.focus = box
    return w


def wechat(hwnd: int = 20, peer: str = "张三") -> Window:
    box = Control("edit", "输入", (400, 600, 1000, 700), readable=False)
    w = Window(hwnd, "微信", "weixin.exe", (200, 100, 1000, 750), [box], enter="send")
    w.focus = box
    w.peer = peer  # type: ignore[attr-defined]
    return w
