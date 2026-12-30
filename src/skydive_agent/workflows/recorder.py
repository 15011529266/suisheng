"""Learning a routine by watching the user do it once.

Two threads. One looks at the mouse buttons about every 10 ms and takes the key presses from Raw Input,
so the mouse never waits for this program. The other one finds out what is meant: it always knows the
control under the pointer, so a menu entry that disappears with the click is not missed, and it keeps
the content of the text box that is being written in. Only names and final contents are kept, no
pictures and no key strokes. Passwords and windows on the privacy list are left out.
"""
from __future__ import annotations

import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ..actions.desk import Desk, app_name
from ..actions.locator import Control, readable
from ..actions.takeover import RawKeyboard
from ..actions.win32 import NAMED_KEYS, VK_LBUTTON, VK_RBUTTON, WindowInfo
from ..safety.apps import BROWSER_EXES, CHAT_EXES
from .script import MAX_STEPS, Act, Place, Script, Thing, with_dates
from .trail import HIDDEN_KINDS, PASSWORD, UNNAMED, UNREAD, place, thing, tidy, without_secrets

POLL_S = 0.01
DOUBLE_S = 0.5
DRAG_PX = 12
PAUSE_S = 3.0  # a longer wait was needed for something
IN_THE_MIDDLE = "你是在原有内容中间改的，运行时会接在最后面写。不合适就改一下，或者删掉这一步"
MOVED = "这里拖动了什么没有认出来，写一句话说明，到时由 AI 看屏幕来做"
# Start menu, search, task switcher: how the user got to a program does not matter, only which one it was.
_LAUNCHERS = {"startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe", "searchui.exe", "shellexperiencehost.exe", "shellhost.exe", "lockapp.exe"}
_SHELL = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland", "XamlExplorerHostIslandWindow", "MultitaskingViewFrame", "TaskSwitcherWnd", "TaskListThumbnailWnd"}
_DESKTOP = {"Progman", "WorkerW"}
_IME = re.compile(r"\bIME\b|^IME|SoPY|SogouPY|Pinyin|Candidate|WeType|QQPY|QQWubi|BaiduPY|BaiduIME|iFly", re.I)
_IME_EXES = {"textinputhost.exe", "chsime.exe", "ctfmon.exe", "wetype_renderer.exe", "wetype_service.exe", "sogoucloud.exe", "sginput.exe", "baiduimepanel.exe"}
_NAME_OF = {vk: name for name, vk in reversed(NAMED_KEYS.items())} | {0x5C: "win", 0xA0: "shift", 0xA1: "shift", 0xA2: "ctrl", 0xA3: "ctrl", 0xA4: "alt", 0xA5: "alt", 0x5D: "apps"}
_SIGNS = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'", 0xE2: "\\", 0x6A: "*", 0x6B: "+", 0x6D: "-", 0x6E: ".", 0x6F: "/"}
_MODS = {"ctrl": 0x11, "alt": 0x12, "win": 0x5B, "shift": 0x10}
_IGNORED = {"ctrl", "alt", "win", "shift", "capslock", "numlock", "scrolllock", "printscreen", "pause", "volumeup", "volumedown", "volumemute", "playpause", "nexttrack", "prevtrack"}
_CARET = {"left", "right", "home", "end"}
_IN_TEXT = {"z", "y", "backspace", "delete", *_CARET, "up", "down"}  # with Ctrl: they only edit the text
_WINDOWS_KEYS = {"d", "e", "i", "r", "m", "up", "down", "left", "right"}


@dataclass(frozen=True)
class Down:
    button: str
    pos: tuple[int, int]
    root: int
    t: float


@dataclass(frozen=True)
class Up:
    down: Down
    pos: tuple[int, int]
    root: int
    t: float


@dataclass(frozen=True)
class Press:
    name: str
    mods: tuple[str, ...]
    root: int
    t: float


@dataclass(frozen=True)
class Seen:
    """What was under the pointer."""

    control: Control | None
    window: WindowInfo
    pos: tuple[int, int]
    path: tuple[str, ...]
    t: float


@dataclass
class Box:
    """The text box the user writes in."""

    control: Control
    window: WindowInfo
    path: tuple[str, ...]
    before: str = ""
    text: str | None = ""  # None: the program does not tell
    read_at: float = 0.0
    typed_at: float = 0.0
    dirty: bool = False
    changed_at: float = 0.0  # when the text became another one without a key, and what it was until then
    older: str = ""
    letters: int = 0  # typed into the input method and not yet turned into characters


class Recorder:
    def __init__(self, desk: Desk, programs: Any, *, on_step: Callable[[int, str], None] = lambda n, line: None) -> None:
        self.desk, self.api, self.programs, self.on_step = desk, desk.api, programs, on_step
        self._clock, self._sleep = desk._clock, desk._sleep
        self.steps: list[Act] = []
        self._events: deque[Down | Up | Press] = deque()
        self._held: dict[str, Down] = {}
        self._hover: Seen | None = None
        self._aimed: Seen | None = None  # what the button went down on
        self._box: Box | None = None
        self._focus_at = 0.0  # when the focus was last looked at
        self._moved_at = 0.0  # when the user did something that may have moved it
        self._opened: set[str] = set()
        self._known: set[int] = set()  # windows that were there at the last step
        self._windows: tuple[float, set[int]] = (0.0, set())  # and a moment ago
        self._last_pos = (-1, -1)
        self._pages: dict[int, str] = {}  # title of the page whose address was read
        self._launched, self._said = True, ""
        self._last_end = 0.0
        self._last_click: tuple[float, tuple[int, int]] = (0.0, (0, 0))
        self._boxes: list[tuple[float, int, Control]] = []  # check boxes to look at once more
        self._scan_at = 0.0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ================================================================== the two threads
    def start(self) -> None:
        self.begin()
        for name, run in (("record-watch", self._watch), ("record-work", self._work)):
            t = threading.Thread(target=run, name=name, daemon=True)
            self._threads.append(t)
            t.start()

    def begin(self) -> None:
        self._count_windows()
        self._known = self._windows[1]
        self._last_end = self._clock()

    def _watch(self) -> None:
        keys: RawKeyboard | None = None
        try:
            if sys.platform == "win32":
                keys = RawKeyboard(self.key)
        except OSError as exc:
            print(f"[SuiSheng] Raw keyboard input unavailable: {exc}", flush=True)
        try:
            while not self._stop.is_set():
                try:
                    if keys is not None:
                        keys.pump()
                    self.tick()
                except OSError:
                    pass
                self._stop.wait(POLL_S)
        finally:
            if keys is not None:
                keys.close()

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                self.work()
            except Exception as exc:  # noqa: BLE001 - one step that is not understood must not end the recording
                print(f"[SuiSheng] Recording: {type(exc).__name__}: {exc}", flush=True)
            self._stop.wait(0.015)

    def close(self) -> None:
        self._stop.set()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=2.0)
        self._threads = []

    def finish(self) -> Script:
        """End the recording. The result still has to be looked at by the user."""
        self.close()
        self.work()
        self._leave()
        steps = tidy(self.steps)[:MAX_STEPS]
        return with_dates(without_secrets(Script("", steps)))

    # ================================================================== watching (every 10 ms)
    def tick(self) -> None:
        pos = self.api.cursor()
        left, right = ("right", "left") if self.api.swapped_buttons() else ("left", "right")
        for vk, button in ((VK_LBUTTON, left), (VK_RBUTTON, right)):
            down, was = self.api.is_down(vk), self._held.get(button)
            if down and was is None:
                self._held[button] = was = Down(button, pos, self.api.root_at(*pos), self._clock())
                self._events.append(was)
            elif not down and was is not None:
                del self._held[button]
                self._events.append(Up(was, pos, self.api.root_at(*pos), self._clock()))

    def key(self, vk: int) -> None:
        """A physical key went down."""
        name = _NAME_OF.get(vk) or _SIGNS.get(vk) or (chr(vk).lower() if 0x30 <= vk <= 0x5A else str(vk - 0x60) if 0x60 <= vk <= 0x69 else "")
        if name and name not in _IGNORED:
            mods = tuple(m for m, code in _MODS.items() if self.api.is_down(code) or (m == "win" and self.api.is_down(0x5C)))
            self._events.append(Press(name, mods, self.api.foreground_hwnd(), self._clock()))

    # ================================================================== understanding
    def work(self) -> None:
        while self._events:
            ev = self._events.popleft()
            if isinstance(ev, Down):
                self._down(ev)
            elif isinstance(ev, Up):
                self._up(ev)
            else:
                self._press(ev)
        now = self._clock()
        self._look(now)
        if now - self._focus_at > (0.12 if self._box is not None and self._box.dirty else 0.25):
            self._refocus()
        while self._boxes and self._boxes[0][0] <= now:
            _t, i, c = self._boxes.pop(0)
            fresh = self.desk.locator.refresh(c)
            if fresh is not None and fresh.checked is not None and i < len(self.steps) and self.steps[i].do == "click":
                self.steps[i] = replace(self.steps[i], state=fresh.checked)

    def _class(self, w: WindowInfo) -> str:
        """own | ime | launcher | desktop | hidden | app"""
        if not w.hwnd or w.hwnd in set(self.desk.own_windows()):
            return "own"
        if w.exe in _IME_EXES or _IME.search(w.cls):
            return "ime"
        if w.exe in _LAUNCHERS or w.cls in _SHELL:
            return "launcher"
        if w.cls in _DESKTOP:
            return "desktop"
        return "hidden" if self.desk.shield.rules.kind(w.exe, w.title, self._url(w)) in HIDDEN_KINDS else "app"

    def _url(self, w: WindowInfo) -> str:
        if w.exe not in BROWSER_EXES:
            return ""
        if self._pages.get(w.hwnd) != w.title:  # another page: what is known about the last one says nothing
            scan = self.desk.locator.scan(w.hwnd, w.exe, since=time.monotonic(), budget_s=0.5)
            if scan.complete:
                self._pages[w.hwnd] = w.title
            return scan.url
        scan = self.desk.locator._last.get(w.hwnd)
        return scan.url if scan is not None else ""

    def _count_windows(self) -> None:
        self._windows = (self._clock(), {w.hwnd for w in self.api.windows()})

    # ------------------------------------------------------------------ the thing under the pointer
    def _look(self, now: float) -> None:
        pos = self.api.cursor()
        if now - self._windows[0] > 0.3:
            self._count_windows()
        still, self._last_pos = pos == self._last_pos, pos
        if self._held or (self._hover is not None and pos == self._hover.pos and now - self._hover.t < 0.4):
            return
        self._hover = self._at(pos, self.api.root_at(*pos), now, read=still)
        w = self._hover.window
        if now - self._scan_at > 0.8 and w.hwnd and self._class(w) in ("app", "hidden"):  # which other things have the same name, and the address of a page
            self._scan_at = now
            self.desk.locator.scan(w.hwnd, w.exe, budget_s=0.03)

    def _at(self, pos: tuple[int, int], root: int, now: float, *, read: bool = True) -> Seen:
        w = self.api.info(root) if root else WindowInfo(0)
        kind = self._class(w)
        if kind in ("own", "ime", "hidden"):
            return Seen(None, w, pos, (), now)
        c = self.desk.locator.at(*pos)
        if c is not None and c.type in ("window", "pane", "titlebar") and not c.editable:
            c = None
        if (c is None or not (c.name or c.editable or c.aid)) and kind == "app" and read:
            c = self._read_near(pos, w) or c
        return Seen(c, w, pos, self.desk.locator.path(c) if c is not None else (), now)

    def _read_near(self, pos: tuple[int, int], w: WindowInfo) -> Control | None:
        """The program does not name its controls: take the text that is written there."""
        scan = self.desk.locator._last.get(w.hwnd)
        if scan is not None and scan.controls and readable(scan.controls, w.rect):
            return None  # playing will not read the text of this window either
        area = (w.rect[0], max(w.rect[1], pos[1] - 40), w.rect[2], min(w.rect[3], pos[1] + 40))
        if area[2] - area[0] < 20 or area[3] - area[1] < 10:
            return None
        lines = self.desk._read_text(self.desk.pixels.grab(area), area, -w.hwnd)
        row = [(max(ln.rect[0] - pos[0], pos[0] - ln.rect[2], 0), ln) for ln in lines if ln.rect[1] - 6 <= pos[1] <= ln.rect[3] + 6]
        far, hit = min(row, key=lambda t: t[0], default=(999, None))
        hit = hit if far <= 60 else None  # beside the words is still the same button or line
        return Control("text", hit.text.strip()[:80], hit.rect, src="ocr") if hit is not None and hit.text.strip() else None

    def _down(self, ev: Down) -> None:
        h = self._hover
        self._count_windows()
        fits = h is not None and h.window.hwnd == ev.root and ev.t - h.t < 1.5 and h.control is not None and (h.pos == ev.pos or _in(h.control.rect, ev.pos))
        self._aimed = h if fits else self._at(ev.pos, ev.root, ev.t)

    def _up(self, ev: Up) -> None:
        seen, self._aimed, self._hover = self._aimed, None, None
        self._moved_at = ev.t
        if seen is None:
            return
        d, w, c = ev.down, seen.window, seen.control
        kind = self._class(w)
        if kind == "own":
            return
        if kind == "ime":
            if self._box is not None:
                self._box.dirty, self._box.letters, self._box.typed_at = True, 0, ev.t
            return
        if self._box is not None and not (c is not None and _same(c, self._box.control)):
            self._leave()
        far = max(abs(ev.pos[0] - d.pos[0]), abs(ev.pos[1] - d.pos[1])) > DRAG_PX * max(1.0, self.api.dpi_scale(*d.pos))
        if kind == "launcher":
            self._launched, self._said = True, re.split(r"[,，]\s", c.name)[0] if c is not None else ""
            return
        if kind == "desktop":
            if self._twice(ev) and c is not None and c.name:
                self._from_desktop(c.name, w, d.t)
            return
        if kind == "hidden":
            self._add(Act("you", f"在“{w.label}”里的操作"), w, d.t, ev.t)
            return
        if far:
            self._drag(seen, ev)
            return
        what = thing(c, self._others(w), seen.path) if c is not None and (c.name or c.editable or (c.aid and not c.aid.isdigit())) else None
        if d.button == "left" and self._twice(ev):
            last = self.steps[-1] if self.steps else None
            if last is not None and last.do == "click" and last.what == what:
                self.steps[-1] = replace(last, do="double_click", state=None)
                self._tell()
                return
        if what is None:
            if d.button == "left" and self._last_click == (0.0, (0, 0)) and self.steps and self.steps[-1].note == UNNAMED:
                return  # the second half of a double click
            self._add(Act("say", "", place(w, self._url(w)), note=UNNAMED), w, d.t, ev.t)
            return
        assert c is not None
        self._add(Act("click" if d.button == "left" else "right_click", place=place(w, self._url(w)), what=what, state=None if c.checked is None or d.button != "left" else not c.checked), w, d.t, ev.t)
        if c.checked is not None and d.button == "left":
            self._boxes.append((ev.t + 0.2, len(self.steps) - 1, c))
        if c.editable and d.button == "left" and self._box is None:
            self._open_box(c, w, seen.path)

    def _twice(self, ev: Up) -> bool:
        t, pos = self._last_click
        near = max(abs(ev.pos[0] - pos[0]), abs(ev.pos[1] - pos[1])) <= 6
        double = ev.t - t <= DOUBLE_S and near
        self._last_click = (0.0, (0, 0)) if double else (ev.t, ev.pos)
        return double

    def _others(self, w: WindowInfo) -> tuple[Control, ...]:
        scan = self.desk.locator._last.get(w.hwnd)
        return scan.controls if scan is not None else ()

    def _drag(self, a: Seen, ev: Up) -> None:
        c, w = a.control, a.window
        if ev.down.button != "left" or c is None or c.type in ("thumb", "scrollbar", "titlebar", "slider", "document") or c.editable:
            return  # moving a window, scrolling, marking text
        b = self._at(ev.pos, ev.root, ev.t)
        if b.control is not None and _same(b.control, c):
            return
        if c.name and b.control is not None and b.control.name and b.window.hwnd == w.hwnd:
            self._add(Act("drag", place=place(w, self._url(w)), what=thing(c, self._others(w), a.path), to=thing(b.control, self._others(w), b.path)), w, ev.down.t, ev.t)
        else:
            self._add(Act("say", "", place(w, self._url(w)), note=MOVED), w, ev.down.t, ev.t)

    def _from_desktop(self, name: str, w: WindowInfo, t: float) -> None:
        """A program is started by its name, a file is opened from the desktop."""
        self._launched = True
        if "." not in name and any(n == name for n in self.programs.names()):
            self._said = name
            return
        self._add(Act("say", f"打开桌面的{name}"), w, t, t)

    # ------------------------------------------------------------------ steps
    def _add(self, a: Act, w: WindowInfo, t: float, end: float) -> None:
        if len(self.steps) >= 2 * MAX_STEPS:
            return
        if a.do not in ("you", "say") or a.place is not None:
            self._opening(w)
        waited = t - self._last_end
        self.steps.append(replace(a, pause=round(waited, 1)) if waited > PAUSE_S else a)
        self._last_end = max(end, t)
        self._launched, self._said = False, ""
        self._known = self._windows[1] | {w.hwnd}
        self._tell()

    def _opening(self, w: WindowInfo) -> None:
        """The first step in a program needs the program."""
        if w.exe in self._opened or not w.exe:
            return
        self._opened.add(w.exe)
        came = not self._launched and bool(self.steps) and w.hwnd not in self._known
        self.steps.append(Act("open", self.programs.startable(w, self._said) or app_name(w), Place(w.exe), wait=came))

    def _tell(self) -> None:
        shown = [a for a in self.steps if a.do != "open"]
        self.on_step(len(shown), shown[-1].line() if shown and (shown[-1].text or shown[-1].what or shown[-1].keys) else "")

    # ------------------------------------------------------------------ text boxes
    def _refocus(self) -> None:
        """Which box has the focus, and what is in it now?"""
        now = self._focus_at = self._clock()
        w = self.api.info(self.api.foreground_hwnd())
        kind = self._class(w)
        if kind in ("own", "ime"):
            return
        c = self.desk.locator.focused() if kind == "app" else None
        box = self._box
        if box is not None and c is not None and _same(c, box.control) and w.hwnd == box.window.hwnd:
            self._read(box, now)
            return
        if box is not None:
            self._leave()
        if c is not None and c.editable and c.enabled:
            self._open_box(c, w, self.desk.locator.path(c))

    def _open_box(self, c: Control, w: WindowInfo, path: tuple[str, ...]) -> None:
        now = self._clock()
        text = None if c.password else _plain(self.desk.locator.text(c))
        self._box = Box(c, w, path, text or "", text, now)

    def _read(self, box: Box, now: float) -> None:
        if not box.control.password:
            text = _plain(self.desk.locator.text(box.control))
            if text is not None or box.text is None:
                box.text = text
            if text is not None and not box.dirty and text != box.before:
                box.older, box.before, box.changed_at = box.before, text, now
            box.read_at = now

    def _checkpoint(self, *, keep: str | None = None) -> None:
        """Put down what was written so far and go on in the same box."""
        box = self._box
        if box is None:
            return
        if keep is None:
            self._read(box, self._clock())
        else:
            box.text = keep
        self._write(box)
        box.before, box.dirty, box.letters = box.text or "", False, 0

    def _leave(self) -> None:
        """The user is done with this box."""
        box, self._box = self._box, None
        if box is None:
            return
        if box.dirty and not box.control.password and box.read_at < box.typed_at + 0.04:
            before = box.text
            self._read(box, self._clock())
            if before and box.text == "":  # sent or cleared by the very click that left it
                box.text = before
        self._write(box)

    def _write(self, box: Box) -> None:
        c, w = box.control, box.window
        if not box.dirty:
            return
        t = box.typed_at
        if c.password:
            self._add(Act("you", PASSWORD), w, t, t)
            return
        p, what = place(w, self._url(w)), thing(c, self._others(w), box.path)
        if box.text is None:
            self._add(Act("type", "", p, what, note=UNREAD), w, t, t)
        elif box.text != box.before:
            old = box.before.rstrip("\n")
            if old.strip() and box.text.startswith(old):
                if more := box.text[len(old) :].rstrip("\n"):
                    self._add(Act("type", more, p, what), w, t, t)
            elif old.strip() and c.type == "document":
                self._add(Act("type", _inserted(old, box.text), p, what, note=IN_THE_MIDDLE), w, t, t)
            else:
                self._add(Act("fill", box.text, p, what), w, t, t)

    # ------------------------------------------------------------------ keys
    def _press(self, ev: Press) -> None:
        w = self.api.info(ev.root)
        kind = self._class(w)
        if kind in ("own", "ime"):
            return
        strong = [m for m in ev.mods if m != "shift"]
        switching = (ev.name == "tab" and strong) or (ev.name == "escape" and "alt" in strong)
        if kind == "launcher" or switching or (strong == ["win"] and ev.name in ("s", "q")):
            self._leave()
            self._launched, self._moved_at = True, ev.t
            return
        if kind == "hidden":
            self._leave()
            self._add(Act("you", f"在“{w.label}”里的操作"), w, ev.t, ev.t)
            return
        if kind == "desktop" and "win" not in strong:
            return
        if self._box is None or self._box.window.hwnd != ev.root or self._moved_at > self._focus_at:
            self._refocus()
            self._moved_at = 0.0
        if strong:
            self._chord(ev, w, strong)
        elif len(ev.name) == 1 or ev.name in ("space", "backspace", "delete"):
            self._letter(ev, w)
        elif ev.name == "enter":
            self._enter(ev, w)
        elif ev.name == "tab":
            self._leave()
            self._moved_at = ev.t
            self._key(ev, w, None)
        elif self._box is not None and (ev.name in _CARET or ev.name in ("up", "down") and self._box.control.type == "document"):
            self._box.letters = 0
        else:
            self._checkpoint()
            self._key(ev, w, self._box.control if self._box is not None and ev.name in ("up", "down") else None)

    def _chord(self, ev: Press, w: WindowInfo, strong: list[str]) -> None:
        if ev.name == "space" or (strong == ["ctrl"] and ev.name in _IN_TEXT and self._box is not None):  # switches the input method, or only edits
            if self._box is not None and ev.name in ("z", "y", "backspace", "delete"):
                self._box.dirty, self._box.typed_at = True, ev.t
            return
        if "win" in strong:
            if ev.name in _WINDOWS_KEYS and strong == ["win"] and "shift" not in ev.mods:
                self._leave()
                self._add(Act("press", keys=("win", ev.name)), w, ev.t, ev.t)
            return
        on_text = strong == ["ctrl"] and ev.name in ("a", "c", "v", "x")
        self._checkpoint()
        self._key(ev, w, self._box.control if self._box is not None and (on_text or ev.name == "enter") else None)
        if self._box is not None and on_text and ev.name in ("v", "x"):  # what is pasted may be something else next time
            self._sleep(0.15)
            self._read(self._box, self._clock())
            self._box.before = self._box.text or ""

    def _letter(self, ev: Press, w: WindowInfo) -> None:
        box = self._box
        if box is None:
            if ev.name == "space" and (c := self.desk.locator.focused()) is not None and c.name:
                self._key(ev, w, c)
            elif ev.name == "delete":
                self._key(ev, w, None)
            elif ev.name != "backspace" and not (self.steps and self.steps[-1].note == UNREAD and self.steps[-1].what is None):
                self._add(Act("type", "", place(w, self._url(w)), note=UNREAD), w, ev.t, ev.t)
            return
        if not box.dirty and box.changed_at and box.changed_at > ev.t - 0.05:
            box.before = box.older  # this very key had changed it already
        elif not box.dirty and box.before and box.read_at >= ev.t and len(box.before) <= 2:
            box.before = ""  # the first letters were there before we could look
        box.dirty, box.typed_at = True, ev.t
        if ev.name.isalpha() and len(ev.name) == 1:
            if box.letters or self.api.writes_chinese(ev.root):
                box.letters += 1
        elif ev.name == "backspace":
            box.letters = max(0, box.letters - 1)
        elif ev.name != "'":
            box.letters = 0

    def _enter(self, ev: Press, w: WindowInfo) -> None:
        box = self._box
        if box is None:
            self._key(ev, w, self.desk.locator.focused())
            return
        if box.letters or "shift" in ev.mods:  # ends a word of the input method, or starts a new line
            box.letters, box.dirty, box.typed_at = 0, True, ev.t
            return
        before = box.text if box.read_at >= box.typed_at + 0.04 or not box.dirty else None
        self._sleep(max(0.0, ev.t + 0.15 - self._clock()))
        gone, last = self._clock(), box.text
        self._read(box, gone)
        after = box.text
        if before is None:
            before = after if after else last
        if after is not None and before is not None and after.count("\n") > before.count("\n"):
            box.dirty, box.typed_at = True, ev.t
            return
        if after is None and w.exe not in CHAT_EXES and box.control.type == "document":
            box.dirty, box.typed_at = True, ev.t
            return
        self._checkpoint(keep=before) if before is not None else self._checkpoint()
        self._key(ev, w, box.control)
        box.text = after
        box.before, box.dirty = after or "", False
        self._moved_at = ev.t

    def _key(self, ev: Press, w: WindowInfo, on: Control | None) -> None:
        keys = (*(m for m in ev.mods if m != "shift" or len(ev.mods) > 1 or len(ev.name) > 1), ev.name)
        named = on is not None and (on.name or on.editable or on.aid) and on.type not in ("window", "pane")
        what = thing(on, self._others(w), self._box.path if self._box is not None and on is self._box.control else ()) if on is not None and named else None
        self._add(Act("press", place=place(w, self._url(w)), what=what, keys=keys), w, ev.t, ev.t)


def _in(r: tuple[int, int, int, int], p: tuple[int, int]) -> bool:
    return r[0] <= p[0] < r[2] and r[1] <= p[1] < r[3]


def _same(a: Control, b: Control) -> bool:
    return a.type == b.type and a.name == b.name and a.aid == b.aid and a.hwnd == b.hwnd and abs(a.rect[0] - b.rect[0]) < 4 and abs(a.rect[1] - b.rect[1]) < 4


def _plain(text: str | None) -> str | None:
    return None if text is None else text.replace("\r\n", "\n").replace("\r", "\n")


def _inserted(old: str, new: str) -> str:
    n = 0
    while n < min(len(old), len(new)) and old[n] == new[n]:
        n += 1
    m = 0
    while m < min(len(old), len(new)) - n and old[-1 - m] == new[-1 - m]:
        m += 1
    return new[n : len(new) - m]


def unfinished(script: Script) -> Script:
    """What is still open when the user saves becomes something the user does."""
    steps = []
    for a in script.steps:
        if a.note and not a.text.strip() and a.do in ("say", "type", "fill"):
            where = f"在“{a.place.title or a.place.app}”里" if a.place else ""
            a = Act("you", f"{where}{'点一下或拖动（没有认出名字）' if a.do == 'say' else '输入文字（没有读出内容）'}", pause=a.pause)
        steps.append(replace(a, note=""))
    return replace(script, steps=steps)


__all__ = ["Recorder", "Thing", "unfinished"]
