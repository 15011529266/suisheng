"""A small simulated Windows desktop with the same methods as `Win32`, for tests on any platform."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from skydive_agent.actions.clipboard import CF_UNICODETEXT, Snapshot, encode_text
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
    readable: bool = True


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
    focus: Control | None = None
    enter: str = "newline"  # newline | send | click-default
    sent: list[str] = field(default_factory=list)
    keys: list[tuple[int, ...]] = field(default_factory=list)


class FakeClipboard:
    def __init__(self, items: list[tuple[int, bytes]] | None = None, *, restorable: bool = True) -> None:
        self.items, self.restorable, self.seq, self.private = list(items or []), restorable, 1, False

    def sequence(self) -> int:
        return self.seq

    def snapshot(self) -> Snapshot:
        return Snapshot(list(self.items)) if self.restorable else Snapshot([], False, "Embed Source")

    def put(self, items: list[tuple[int, bytes]], *, private: bool = False) -> int:
        self.items, self.private, self.seq, self.restorable = list(items), private, self.seq + 1, True
        return self.seq

    def put_text(self, text: str, *, private: bool = False) -> int:
        return self.put([(CF_UNICODETEXT, encode_text(text))], private=private)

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
        self.fg: int | None = None
        self._hi = 0
        self.drag_from: tuple[int, int] | None = None
        self.drags: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.wheel: list[tuple[int, int, int, bool]] = []
        self.closed: list[int] = []

    # -- time
    def clock(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s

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

    def windows(self) -> list[WindowInfo]:
        return [self.info(w.hwnd) for w in self.stack]

    def is_window(self, hwnd: int) -> bool:
        return self.win(hwnd) is not None

    def is_enabled(self, hwnd: int) -> bool:
        return True

    def is_maximized(self, hwnd: int) -> bool:
        return False

    def root_at(self, x: int, y: int) -> int:
        return next((w.hwnd for w in self.stack if not w.minimized and inside(w.rect, x, y)), 0)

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
                for ch in self.board.get_text():
                    self._type(ch)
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
                if c.on_click:
                    c.on_click(self, c)
                break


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
