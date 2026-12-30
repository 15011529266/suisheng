"""Eyes and hands on the Windows desktop: look at a window, act on it, prove what happened.

`observe` returns a numbered picture of the window being worked on, already cleared by the privacy
shield. `act` performs one step. It works through control interfaces first and uses the real mouse
and keyboard only when it has to, always behind the focus guard and the takeover monitor.

All methods block and are meant to run in one worker thread; `abort` may be called from any thread.
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from ..safety.apps import CHAT_EXES
from ..safety.gate import Scene, Target
from ..safety.privacy import Shield
from ..types import ActionCommand
from .background import Background
from .clipboard import ClipboardLoan
from .fast_text import PartialSend, TextStream, TextWriter, same_text, target_kind, verify_insert
from .focus_guard import FocusGuard, FocusLost
from .locator import VALUE_LIMIT, Control, Locator, Scan, readable
from .marks import Camera, Mark, Shot, choose, dense_area, find_by_name, grow, merge, similarity
from .ocr import Reader, TextLine
from .screen_feed import Pixels, Rect, Settle, area, changed_blocks, clip, luma, wait_settled
from .takeover import Takeover, TakeoverMonitor
from .win32 import VK_BACK, VK_CONTROL, VK_RETURN, Key, Mouse, WindowInfo, chord_events, click_events

APP_NAMES = {
    "weixin.exe": "微信", "wechat.exe": "微信", "qq.exe": "QQ", "wxwork.exe": "企业微信", "dingtalk.exe": "钉钉", "feishu.exe": "飞书", "chrome.exe": "Chrome",
    "msedge.exe": "Edge", "firefox.exe": "Firefox", "excel.exe": "Excel", "winword.exe": "Word", "powerpnt.exe": "PowerPoint", "outlook.exe": "Outlook", "olk.exe": "Outlook",
    "explorer.exe": "文件资源管理器", "notepad.exe": "记事本", "wps.exe": "WPS", "et.exe": "WPS 表格", "code.exe": "VS Code", "windowsterminal.exe": "终端", "cmd.exe": "命令提示符",
    "powershell.exe": "PowerShell", "taskmgr.exe": "任务管理器", "mspaint.exe": "画图", "calculatorapp.exe": "计算器", "applicationframehost.exe": "应用", "systemsettings.exe": "设置",
}
_LOADING = re.compile(r"加载中|正在加载|载入中|请稍[候等]|正在(?:打开|处理|连接|启动)|loading|please wait|processing", re.I)
SNAP_PX = 40


def app_name(w: WindowInfo | None) -> str:
    return "" if w is None else APP_NAMES.get(w.exe, w.exe.removesuffix(".exe") or w.title)


@dataclass(frozen=True)
class Located:
    """An action target as found on this computer right now."""

    point: tuple[int, int] | None = None
    control: Control | None = None
    code: str = "ok"  # ok | gone | changed | mismatch | none
    note: str = ""
    shift: int = 0  # pixels between the claimed and the real position

    @property
    def target(self) -> Target:
        c = self.control
        if c is None:
            return Target(known=self.point is None)
        return Target(c.name or ("输入框" if c.editable else ""), c.type, known=bool(c.name) or c.editable, password=c.password)


@dataclass(frozen=True)
class ActResult:
    ok: bool
    code: str = "ok"  # ok | focus_lost | own_focus | gone | changed | mismatch | unsupported | cancelled | refused | error
    note: str = ""
    how: str = ""  # interface or device that did it
    verify: str = "unknown"  # ok | mismatch | unknown
    name: str = ""
    rect: Rect | None = None
    ms: float = 0.0


@dataclass(frozen=True)
class Observation:
    id: int
    window: WindowInfo
    foreground: int
    marks: tuple[Mark, ...] = ()
    shots: tuple[Shot, ...] = ()
    focus: Control | None = None
    url: str = ""
    others: tuple[str, ...] = ()
    peer: str = ""
    policy: str = "send"  # send | black | ask
    masked: int = 0
    note: str = ""
    readable: bool = True
    loading: bool = False
    complete: bool = True
    controls: tuple[Control, ...] = field(default=(), repr=False)
    scrollers: tuple[Control, ...] = field(default=(), repr=False)
    texts: frozenset[str] = field(default=frozenset(), repr=False)  # everything readable, to describe what changed
    luma: np.ndarray | None = field(default=None, repr=False, compare=False)
    at: float = 0.0

    @property
    def app(self) -> str:
        return app_name(self.window)

    def mark(self, number: int) -> Mark | None:
        return next((m for m in self.marks if m.id == number), None)


class Hands:
    """`Win32` with every injection registered at the takeover monitor and stopped by `abort`."""

    def __init__(self, api: Any, monitor: TakeoverMonitor, cancelled: Callable[[], bool], sleep: Callable[[float], None]) -> None:
        self._api, self._monitor, self._cancelled, self._sleep = api, monitor, cancelled, sleep

    def __getattr__(self, name: str) -> Any:
        return getattr(self._api, name)

    def send(self, events: list[Any]) -> int:
        self._monitor.poll(now=True)  # is the pointer still where we left it?
        if self._cancelled():
            raise InterruptedError("已停下")
        with self._monitor.program_input():
            n = self._api.send(events)
            goal = next(((e.x, e.y) for e in reversed(events[:n]) if isinstance(e, Mouse) and e.x is not None), None)
            for _ in range(5 if goal else 0):  # normally true at once
                if self._api.cursor() == goal:
                    break
                self._sleep(0.002)
            return n


class Desk:
    def __init__(
        self, api: Any, pixels: Pixels, locator: Locator, reader: Reader | None = None, shield: Shield | None = None, *, board: Any = None,
        camera: Camera | None = None, own_windows: Callable[[], Iterable[int]] = lambda: (), on_takeover: Callable[[Takeover], None] = lambda t: None,
        on_event: Callable[[str, dict[str, Any]], None] = lambda kind, data: None, uipi: Callable[..., tuple[bool, str]] | None = None,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep, stable_s: float = 0.2,
        curtain: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> None:
        self.api, self.pixels, self.locator, self.reader = api, pixels, locator, reader or Reader()
        self.shield, self.camera, self.own_windows = shield or Shield(), camera or Camera(), own_windows
        self.on_event, self._uipi, self._clock, self._sleep, self.stable_s = on_event, uipi, clock, sleep, stable_s
        self._curtain = curtain  # takes SuiSheng's own windows off the screen while a picture is taken, where Windows cannot leave them out
        self._cancel = threading.Event()
        self._held = threading.Event()
        self.monitor = TakeoverMonitor(api, on_takeover, clock=clock, own_foreground=lambda: api.foreground_hwnd() in set(own_windows()))
        self.hands = Hands(api, self.monitor, self._stopped, sleep)
        self.guard = FocusGuard(api, own_windows=own_windows, peer_probe=self._header, same_peer=self._same_header)
        self.writer = TextWriter(self.hands, self.guard, ClipboardLoan(board) if board is not None else None, cancelled=self._stopped, sleep=sleep)
        self.background = Background(locator, api)
        self.obs: Observation | None = None
        self.target = 0  # window the task works on
        self.composing = False  # the user is typing into SuiSheng's own box
        self.typed = ""
        self._serial = 0
        self._last_fg = 0
        self._fg_before = 0  # what was in front when our last action began
        self._typing: _Typing | None = None
        self._restore: tuple[int, tuple[int, int]] | None = None
        self._acted = False
        self._changed_at = 0.0

    # ------------------------------------------------------------------ life cycle
    def begin_task(self) -> None:
        self._cancel.clear()
        self.target, self.typed, self._acted, self._restore, self._typing = 0, "", False, None, None
        self.obs = None
        self.reader.forget()

    def close(self) -> None:
        """The program ends: nothing can be given back later."""
        self.writer.settle(last=True)

    def end_task(self) -> None:
        """Give mouse, window and clipboard back."""
        self.monitor.disarm()
        self.writer.settle()
        self._typing = None
        back, self._restore = self._restore, None
        if back and not self._cancel.is_set() and self.api.is_window(back[0]):
            if self.api.foreground_hwnd() != back[0]:
                self.api.activate(back[0])
            self.api.send([Mouse(*back[1])])
        self.shield.end_task()

    def abort(self) -> None:
        """Stop whatever is being typed or clicked right now. Callable from any thread."""
        self._cancel.set()

    def hold(self, on: bool) -> None:
        """Freeze the hands while the user is speaking; `False` lets them go on where they stopped."""
        self._held.set() if on else self._held.clear()

    def _stopped(self) -> bool:
        while self._held.is_set() and not self._cancel.is_set():
            self._sleep(0.01)
        return self._cancel.is_set()

    def resume(self) -> None:
        self._cancel.clear()
        self.monitor.resume()
        self._typing = None

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ------------------------------------------------------------------ which window
    def _own(self) -> set[int]:
        return set(self.own_windows())

    def front(self) -> int:
        """The window in front, looking through SuiSheng's own windows."""
        fg = self.api.foreground_hwnd()
        if fg and fg not in self._own() and not self.api.info(fg).minimized:
            self._last_fg = fg
            return fg
        if self._last_fg and self.api.is_window(self._last_fg) and not self.api.info(self._last_fg).minimized:
            return self._last_fg
        own = self._own()
        return next((w.hwnd for w in self.api.windows() if w.hwnd not in own and not w.minimized), 0)

    def attach(self, *, controls: bool = False) -> WindowInfo:
        """Work on the window in front without taking a picture. `controls` reads its control tree, which also tells the address of a web page."""
        hwnd = self.front()
        if not hwnd:
            raise OSError("没有找到可以操作的窗口")
        if hwnd != self.target:
            self.typed = ""
        self.target, self.obs = hwnd, None
        w = self.api.info(hwnd)
        if controls:
            scan = self.locator.scan(hwnd, w.exe, since=self._changed_at, budget_s=0.5)
            self.obs = Observation(self._serial, w, self.api.foreground_hwnd(), url=scan.url, complete=scan.complete, controls=scan.controls,
                                   scrollers=tuple(c for c in scan.controls if "scroll" in c.can), at=self._clock())
        self.guard.arm(hwnd)
        return w

    def recall(self, obs: Observation) -> bool:
        """Work with an earlier numbered picture again. Every target is still checked before it is touched."""
        if not self.api.is_window(obs.window.hwnd):
            return False
        self.obs, self.target = obs, obs.window.hwnd
        self.guard.arm(self.target)
        return True

    def prefetch(self) -> None:
        """Read the controls of the window in front ahead of time, e.g. while the user is still speaking."""
        if hwnd := self.front():
            self.locator.prefetch(hwnd, self.api.info(hwnd).exe)

    def tap(self, *keys: str) -> None:
        """Keys that belong to no window: media keys."""
        vks = [hit[0] for k in keys if (hit := self.api.vk_for(k))]
        with self.monitor.program_input():
            self.api.send(chord_events(vks))

    def _family(self, a: int, b: int) -> bool:
        return a == b or self.api.root_owner(a) == self.api.root_owner(b) or (self.api.info(a).pid == self.api.info(b).pid != 0)

    def _choose(self) -> tuple[int, str]:
        """Window to look at, and a remark when it is not the one from before."""
        fg = self.front()
        old = self.target if self.target and self.api.is_window(self.target) else 0
        if not old:
            self.target = fg
            return fg, ("原来的窗口已经关闭" if self.obs is not None else "")
        if fg == old:
            return old, ""
        if fg and self._family(fg, old):
            self.target = fg
            return fg, f"同一个软件里打开了新窗口“{self.api.info(fg).label}”"
        if self._acted and fg != self._fg_before and not self.monitor.taken and not self.monitor.user_acted():
            self.target = fg or old
            return self.target, f"现在前面的是“{self.api.info(self.target).label}”"
        # The user went to another window. Keep working on ours as long as that needs no foreground.
        if self.obs is not None and self.obs.readable and not self.monitor.armed:
            return old, ""
        self.target = fg or old
        return self.target, f"“{self.api.info(self.target).label}”到了前面"

    # ------------------------------------------------------------------ looking
    def _covering(self, hwnd: int, rect: Rect) -> list[WindowInfo]:
        """Windows of other programs that lie above ours."""
        out, own, me = [], self._own(), self.api.info(hwnd)
        for w in self.api.windows() if me.title else self.api.windows(True):
            if w.hwnd == hwnd:
                break
            if w.hwnd not in own and not w.minimized and w.pid != me.pid and area(clip(w.rect, rect)) > 0:
                out.append(w)
        return out

    def _picture(self, w: WindowInfo, rect: Rect) -> tuple[np.ndarray, list[Rect], str]:
        """Pixels of a window, rectangles in it that belong to other windows, remark."""
        with self._curtain():
            return self._take(w, rect)

    def _take(self, w: WindowInfo, rect: Rect) -> tuple[np.ndarray, list[Rect], str]:
        above = self._covering(w.hwnd, rect)
        hidden = sum(area(clip(o.rect, rect)) for o in above)
        if hidden > 0.02 * area(rect) or w.minimized:
            img = self.pixels.window(w.hwnd, rect)
            if img is not None and img.shape[:2] == (rect[3] - rect[1], rect[2] - rect[0]):
                return img, [], ""
        img = self.pixels.grab(rect)
        note = "窗口有一部分被别的窗口挡住了" if hidden > 0.05 * area(rect) else ""
        return img, [o.rect for o in above], note

    def observe(self, *, local: bool = False, zoom: Rect | None = None, budget_s: float = 1.2, desktop: bool = False, pictures: bool = True, hwnd: int = 0) -> Observation:
        """Look at the current window, or at `hwnd`. `local` pictures stay on this computer and are not masked; `pictures=False` only reads."""
        note = ""
        if not hwnd:
            hwnd, note = self._choose()
        elif hwnd != self.target:
            self.target, self.typed = hwnd, ""
        if not hwnd:
            raise OSError("没有找到可以操作的窗口")
        w = self.api.info(hwnd)
        if w.minimized:
            self.api.show(hwnd, 4)
            self.api.place(hwnd, bottom=True)
            self._sleep(0.15)
            w = self.api.info(hwnd)
        rect = clip(w.rect, self.api.virtual_screen())
        if area(rect) < 100:
            raise OSError(f"“{w.label}”没有可见的内容")
        for attempt in range(3):
            img, foreign, cover_note = self._picture(w, rect)
            before = luma(img)
            scan = self.locator.scan(hwnd, w.exe, since=self._changed_at, budget_s=budget_s)
            policy = self.shield.window_policy(w.exe, w.title, scan.url, local=local)
            need_text = not readable(scan.controls, rect) or (not local and policy == "send" and self.shield.settings.mask_numbers)
            lines = self._read_text(img, rect, hwnd) if need_text and policy != "black" else []
            again, foreign, cover_note = self._picture(w, rect)
            diff = changed_blocks(before, luma(again))
            if attempt == 2 or not self._matters(diff, rect, scan, lines):
                img = again
                break
        focus = next((c for c in scan.controls if c.focused and c.type not in ("window", "pane")), None) or self.locator.focused()
        obs = self._compose(w, rect, img, scan, lines, focus, policy, foreign, local, zoom, desktop, pictures)
        self._serial += 1
        self.obs = replace(obs, id=self._serial, foreground=self.api.foreground_hwnd(), note="；".join(x for x in (note, cover_note) if x), at=self._clock())
        self.guard.arm(hwnd)
        self._acted = False
        return self.obs

    def _matters(self, diff: np.ndarray, rect: Rect, scan: Scan, lines: list[TextLine]) -> bool:
        """Did the picture change so much while we were reading that positions or masks may be wrong?"""
        if not diff.any():
            return False
        if diff.mean() > 0.12:
            return True
        secret = [c.rect for c in scan.controls if c.password] + self.shield.number_rects(lines)
        for l, t, r, b in secret:
            y, x = slice(max(0, (t - rect[1]) // 16 - 1), (b - rect[1]) // 16 + 2), slice(max(0, (l - rect[0]) // 16 - 1), (r - rect[0]) // 16 + 2)
            if diff[y, x].any():
                return True
        return False

    def _read_text(self, img: np.ndarray, rect: Rect, key: int) -> list[TextLine]:
        out = []
        for ln in self.reader.read(img, key):
            move = lambda r: (r[0] + rect[0], r[1] + rect[1], r[2] + rect[0], r[3] + rect[1])  # noqa: E731
            out.append(TextLine(ln.text, move(ln.rect), tuple((t, move(r)) for t, r in ln.words)))
        return out

    def _compose(self, w: WindowInfo, rect: Rect, img: np.ndarray, scan: Scan, lines: list[TextLine], focus: Control | None, policy: str,
                 foreign: list[Rect], local: bool, zoom: Rect | None, desktop: bool, pictures: bool = True) -> Observation:
        picture = luma(img)
        is_readable = readable(scan.controls, rect)
        items = merge(scan.controls, lines if not is_readable else (), rect)
        marks = choose(items, rect)
        masked = 0
        if not local:
            s = self.shield.settings
            hide: list[Rect] = list(foreign) if s.mask_other_windows else []
            if s.mask_passwords:
                hide += [c.rect for c in scan.controls if c.password] + ([focus.rect] if focus and focus.password else [])
            hide += self.shield.number_rects(lines)
            if s.mask_numbers:
                hide += [c.rect for c in scan.controls if c.type != "document" and area(c.rect) < 0.2 * area(rect) and (self.shield.text(c.name) != c.name or self.shield.text(c.value) != c.value)]
            img = img.copy()
            masked = self.shield.paint(img, hide, rect[:2])
            if policy != "send":
                img[:] = 0
                marks, masked = [], masked + 1
        shots: list[Shot] = []
        if policy != "ask" and pictures:
            shots.append(self.camera.window(img, rect, marks))
            scale = shots[0].size[0] / max(1, rect[2] - rect[0])
            box = zoom or (dense_area(marks, rect, scale) if policy == "send" else None)
            if box is not None and policy == "send":
                extra = self._zoom_marks(marks, img, rect, box) if zoom is not None and not is_readable else []
                marks = [*marks, *extra]
                shots.append(self.camera.zoom(img, rect, box, marks))
        shots = [replace(s, masked=not local) for s in shots]
        if not local:
            for s in shots:
                self.shield.seal(s.jpeg)
        chat = w.exe in CHAT_EXES
        return Observation(
            0, w, 0, tuple(marks), tuple(shots), focus, scan.url, self._others(w.hwnd), self._peer_name(w, lines) if chat else "", policy, masked,
            readable=is_readable, loading=self._is_loading(scan, lines), complete=scan.complete, controls=tuple(items),
            scrollers=tuple(c for c in scan.controls if "scroll" in c.can and c.ref is not None), luma=picture,
            texts=frozenset(t[:80] for t in [*(c.name for c in scan.controls), *(c.value for c in scan.controls), *(ln.text for ln in lines)] if t.strip()),
        )

    def _zoom_marks(self, marks: list[Mark], img: np.ndarray, rect: Rect, box: Rect) -> list[Mark]:
        """Small texts that only become readable in the enlarged part get numbers as well."""
        b = clip(box, rect)
        part = img[b[1] - rect[1] : b[3] - rect[1], b[0] - rect[0] : b[2] - rect[0]]
        if part.shape[0] > 700 or part.shape[1] > 1200:
            return []
        lines = [TextLine(ln.text, (ln.rect[0] // 2 + b[0], ln.rect[1] // 2 + b[1], ln.rect[2] // 2 + b[0], ln.rect[3] // 2 + b[1]))
                 for ln in self.reader.read(np.repeat(np.repeat(part, 2, 0), 2, 1), -1)]
        known = [m.control for m in marks]
        fresh = [c for c in merge(known, lines, rect) if c.src == "ocr" and c not in known]
        return choose(fresh, rect, limit=30, first=len(marks) + 1)

    def _others(self, hwnd: int) -> tuple[str, ...]:
        own, names = self._own(), []
        for w in self.api.windows():
            n = app_name(w)
            if w.hwnd != hwnd and w.hwnd not in own and n and n not in names:
                names.append(n)
        return tuple(names[:12])

    @staticmethod
    def _is_loading(scan: Scan, lines: list[TextLine]) -> bool:
        return any(c.type == "progress" or (c.type in ("text", "button") and len(c.name) < 24 and _LOADING.search(c.name)) for c in scan.controls) or any(
            len(ln.text) < 24 and _LOADING.search(ln.text) for ln in lines)

    # -- chat partner
    def _strip(self, w: WindowInfo) -> Rect:
        k = self.api.dpi_scale(w.rect[0], w.rect[1])
        l, t, r, _b = w.rect
        return clip((l + int((r - l) * 0.3), t + 2, max(l + int((r - l) * 0.3) + 60, r - int(150 * k)), t + int(68 * k)), self.api.virtual_screen())

    def _header(self, hwnd: int) -> Any:
        """Fingerprint of a chat window's title area; it shows who will receive the message."""
        w = self.api.info(hwnd)
        if w.exe not in CHAT_EXES or w.minimized:
            return None
        try:
            return luma(self.pixels.grab(self._strip(w)))
        except OSError:
            return None

    def _same_header(self, a: Any, b: Any) -> bool:
        if a.shape == b.shape and changed_blocks(a, b).mean() < 0.03:
            return True
        w = self.api.info(self.guard.anchor.hwnd) if self.guard.anchor else None
        if w is None:
            return False
        # The title briefly turns into "typing…" while the other side writes.
        return any("正在输入" in ln.text or "typing" in ln.text.lower() for ln in self.reader.read(self.pixels.grab(self._strip(w)), -2))

    def _peer_name(self, w: WindowInfo, lines: list[TextLine]) -> str:
        s = self._strip(w)
        hits = [ln for ln in lines if s[0] <= ln.rect[0] <= s[2] and s[1] <= (ln.rect[1] + ln.rect[3]) / 2 <= s[3] and not re.fullmatch(r"[\d:：\s]+", ln.text)]
        if not hits:
            try:
                hits = self.reader.read(self.pixels.grab(s), -2)
            except OSError:
                hits = []
        return max(hits, key=lambda ln: ln.rect[3] - ln.rect[1]).text if hits else ""

    # ------------------------------------------------------------------ finding targets
    def locate(self, args: dict[str, Any]) -> Located:
        """Turn a mark number or picture coordinates into a real position, checked against the screen."""
        obs = self.obs
        if not args.keys() & {"target", "control", "x"}:
            return Located(code="none")
        if obs is None:
            return Located(code="gone", note="还没有看过屏幕")
        if isinstance(args.get("control"), Control):  # found by name on this computer
            return self._follow(args["control"], obs)
        if "target" in args:
            m = obs.mark(int(args["target"]))
            return self._follow(m.control, obs) if m else Located(code="gone", note=f"这张图上没有编号 @{args['target']}")
        if "x" in args and "y" in args:
            return self._from_point(float(args["x"]), float(args["y"]), str(args.get("name") or ""), obs)
        return Located(code="none")

    def _follow(self, c: Control, obs: Observation) -> Located:
        win = clip(self.api.info(self.target).rect, self.api.virtual_screen())
        if c.ref is not None:
            now = self.locator.refresh(c)
            if now is None:
                hit = find_by_name([x for x in self.locator.scan(self.target, obs.window.exe, since=self._clock()).controls if x.type == c.type], c.name, at_least=0.98) if c.name else []
                if len(hit) != 1:
                    return Located(code="gone", note=f"“{c.name or c.zh_type}”已经不在了")
                now = hit[0][1]
            now = replace(now, name=now.name or c.name)
            box = clip(now.rect, win)
            if area(box) < 16:
                return Located(code="gone", note=f"“{c.name or c.zh_type}”滚到看不见的地方了")
            return Located(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2), now, shift=abs(now.rect[0] - c.rect[0]) + abs(now.rect[1] - c.rect[1]))
        dx, dy = self.api.info(self.target).rect[0] - obs.window.rect[0], self.api.info(self.target).rect[1] - obs.window.rect[1]
        c = replace(c, rect=(c.rect[0] + dx, c.rect[1] + dy, c.rect[2] + dx, c.rect[3] + dy)) if dx or dy else c
        if self._looks_different(c.rect, obs, (dx, dy)):
            return Located(c.center, c, code="changed", note=f"“{c.name}”那里的画面变了")
        return Located(c.center, c)

    def _looks_different(self, box: Rect, obs: Observation, moved: tuple[int, int] = (0, 0)) -> bool:
        """Compare a small area with the picture the model saw."""
        if obs.luma is None:
            return False
        r = clip(obs.window.rect, self.api.virtual_screen())
        part = clip(box, (r[0] + moved[0], r[1] + moved[1], r[2] + moved[0], r[3] + moved[1]))
        if area(part) < 64:
            return True
        l, t = ((part[0] - moved[0] - r[0]) // 2) * 2, ((part[1] - moved[1] - r[1]) // 2) * 2
        old = obs.luma[t // 2 : (part[3] - moved[1] - r[1]) // 2, l // 2 : (part[2] - moved[0] - r[0]) // 2]
        try:
            new = luma(self.pixels.grab((r[0] + moved[0] + l, r[1] + moved[1] + t, part[2], part[3])))
        except OSError:
            return False
        h, w = min(old.shape[0], new.shape[0]), min(old.shape[1], new.shape[1])
        return h > 0 and w > 0 and float((np.abs(old[:h, :w].astype(np.int16) - new[:h, :w]) > 40).mean()) > 0.2

    def _from_point(self, x: float, y: float, name: str, obs: Observation) -> Located:
        if not obs.shots:
            return Located(code="gone", note="没有可以对照的图")
        px, py = obs.shots[-1].to_screen(x, y, normalized=self.camera.normalized)
        reach = int(SNAP_PX * max(1.0, self.api.dpi_scale(px, py)))
        if name:
            hits = find_by_name(obs.controls, name, near=(px, py), radius=reach)
            if hits:
                found = self._follow(hits[0][1], obs)
                if found.code == "ok" and found.point:
                    return replace(found, shift=max(abs(found.point[0] - px), abs(found.point[1] - py)))
        at = self.locator.at(px, py)
        if at is not None and at.name and at.type not in ("window", "pane", "document"):
            if not name or similarity(name, at.name) >= 0.6:
                return Located((px, py), at)
            if at.type in ("button", "link", "menuitem", "listitem", "tab", "checkbox", "radio"):
                return Located((px, py), at, code="mismatch", note=f"那个位置是“{at.name}”，不是“{name}”")
        text = next((c for c in obs.controls if c.src == "ocr" and c.rect[0] <= px < c.rect[2] and c.rect[1] <= py < c.rect[3]), None)
        if text is not None:
            if name and similarity(name, text.name) < 0.6:
                return Located((px, py), text, code="mismatch", note=f"那个位置写着“{text.name}”，不是“{name}”")
            return Located((px, py), text)
        return Located((px, py), at if at is not None and at.editable else None)

    def find(self, name: str, rect: Rect | None = None) -> Located | None:
        """A control by its name in the newest picture, the one closest to `rect` when there are several."""
        if self.obs is None or not name:
            return None
        hits = find_by_name(self.obs.controls, name, at_least=0.85)
        if rect is not None:
            hits.sort(key=lambda h: abs(h[1].rect[0] - rect[0]) + abs(h[1].rect[1] - rect[1]))
        return self._follow(hits[0][1], self.obs) if hits else None

    def recheck(self, where: Located) -> Located:
        """The same target again, after time has passed."""
        if self.obs is None:
            return Located(code="gone")
        if where.control is not None:
            return self._follow(where.control, self.obs)
        x, y = where.point or (0, 0)
        same = not self._looks_different((x - 24, y - 24, x + 24, y + 24), self.obs)
        return where if same else replace(where, code="changed", note="那里的画面变了")

    def box_around(self, point: tuple[int, int], args: dict[str, Any]) -> Rect:
        """Area for a drawing at bare coordinates: the size the model gave, or a small default."""
        shot = self.obs.shots[-1] if self.obs and self.obs.shots else None
        if shot is not None and args.get("w") and args.get("h"):
            unit = (1000, 1000) if self.camera.normalized else shot.size
            w, h = float(args["w"]) * (shot.rect[2] - shot.rect[0]) / unit[0], float(args["h"]) * (shot.rect[3] - shot.rect[1]) / unit[1]
        else:
            w = h = 44 * self.api.dpi_scale(*point)
        return int(point[0] - w / 2), int(point[1] - h / 2), int(point[0] + w / 2), int(point[1] + h / 2)

    def surprise(self) -> str:
        """Between two steps: did a window come up that the model has not seen?"""
        fg = self.api.foreground_hwnd()
        if self.obs is None or not fg or fg in (self.target, self.obs.foreground) or fg in self._own():
            return ""
        return f"弹出了“{self.api.info(fg).label}”，先看一眼"

    def scene(self) -> Scene:
        """Facts for the confirmation gate, read from the computer and not from the model."""
        obs = self.obs
        w = self.api.info(self.target) if self.target else WindowInfo(0)
        f = self.locator.focused() or (obs.focus if obs else None)
        focus = Target(f.name, f.type, known=True, password=f.password) if f else Target()
        return Scene(w.exe, w.title, obs.url if obs else "", focus, obs.peer if obs else "", self.typed)

    # ------------------------------------------------------------------ real mouse and keyboard
    def _to_front(self) -> None:
        """Before real input: our window in front, the user's hands off, nothing unexpected in between."""
        fg, obs = self.api.foreground_hwnd(), self.obs
        own = fg in self._own()
        if self.guard.anchor is None:
            self.guard.arm(self.target)
        if own and self.composing or (not own and fg and obs is not None and fg not in (obs.foreground, self.target)):
            raise self.guard.lost(fg)
        if not self.monitor.armed and not self.monitor.wait_hands_off(
            idle_s=0.4, cancelled=self._cancel.is_set, on_wait=lambda: self.on_event("hands_off", {}), sleep=self._sleep):
            raise InterruptedError("你正在用鼠标键盘，这一步先不做")
        if self._cancel.is_set():
            raise InterruptedError("已停下")
        if fg != self.target and not self.api.info(self.target).title and self._family(fg, self.target):
            self.guard.arm(self.target)  # a menu belongs to the window in front and closes when it is brought forward itself
        elif fg != self.target:
            if not own and fg and self._restore is None:
                self._restore = (fg, self.api.cursor())
            if not self.api.activate(self.target):
                raise OSError(f"“{self.api.info(self.target).label}”切不到前面")
        elif self._restore is None:
            self._restore = (self.target, self.api.cursor())
        if self._uipi is not None:
            ok, why = self._uipi()
            if not ok:
                raise PermissionError(why)
        a = self.guard.anchor
        if a is None or a.hwnd != self.target:
            self.guard.arm(self.target)

    def _make_way(self, *points: tuple[int, int]) -> None:
        """SuiSheng's own bar or card may lie on the target. The window side moves it, then the click goes ahead."""
        def in_the_way() -> bool:
            own = self._own()
            return bool(own) and any(self.api.root_at(*p) in own for p in points)

        if in_the_way():
            self.on_event("in_the_way", {})
            end = self._clock() + 0.5
            while in_the_way() and self._clock() < end:
                self._sleep(0.01)

    def _mouse(self, point: tuple[int, int], button: str = "left", count: int = 1) -> None:
        self._make_way(point)
        self.hands.send([Mouse(*point)])
        self.guard.check_point(*point)
        self.hands.send(click_events(*point, button=button, count=count, move=False))

    # ------------------------------------------------------------------ steps
    def act(self, cmd: ActionCommand, located: Located | None = None) -> ActResult:
        """Do one step. Problems come back as a result with a code, never as an exception."""
        t0 = self._clock()
        try:
            handler = getattr(self, f"_do_{cmd.verb}", None)
            if handler is None:
                return ActResult(False, "unsupported", f"不认识的动作 {cmd.verb}")
            if self._cancel.is_set():
                raise InterruptedError("已停下")
            self._fg_before = self.api.foreground_hwnd()
            where = located
            if where is None and cmd.verb not in ("press", "wait"):
                where = self.locate(cmd.args)
            if where is not None and where.code in ("gone", "changed", "mismatch"):
                return ActResult(False, where.code, where.note, name=where.target.name)
            res: ActResult = handler(cmd, where)
        except FocusLost as exc:
            res = ActResult(False, "own_focus" if exc.own else "focus_lost", str(exc))
        except InterruptedError as exc:
            res = ActResult(False, "cancelled", str(exc))
        except PermissionError as exc:
            res = ActResult(False, "refused", str(exc))
        except (OSError, PartialSend) as exc:
            res = ActResult(False, "error", str(exc))
        finally:
            self._acted, self._changed_at = True, self._clock()
        return replace(res, ms=(self._clock() - t0) * 1000)

    def _click(self, cmd: ActionCommand, where: Located, button: str, count: int) -> ActResult:
        c, point = where.control, where.point
        if point is None:
            return ActResult(False, "gone", "没有说明点哪里")
        name = c.name if c else ""
        if button == "left" and count == 1 and c is not None and not cmd.args.get("mouse"):
            how = self.background.click(c)
            if how:
                return ActResult(True, how=how, name=name, rect=c.rect, verify=self._state_changed(c, how))
        self._to_front()
        self._mouse(point, button, count)
        if c is not None and c.editable:
            self._focus_moved()
        self.typed = ""
        return ActResult(True, how="mouse", name=name, rect=c.rect if c else None, verify=self._state_changed(c, "mouse") if c else "unknown")

    def _state_changed(self, c: Control, how: str) -> str:
        """Checkbox ticked, entry selected, box focused: provable right away."""
        if c.ref is None or not (how in ("toggle", "select", "expand") or c.type in ("checkbox", "radio", "tab", "listitem") or c.editable):
            return "unknown"
        for _ in range(4):
            now = self.locator.refresh(c)
            if now is None:
                return "unknown"
            if (c.editable and now.focused) or now.checked != c.checked or (now.selected and not c.selected) or now.expanded != c.expanded:
                return "ok"
            self._sleep(0.02)
        return "unknown"

    def _focus_moved(self) -> None:
        before = self.guard.anchor.focus if self.guard.anchor else 0
        for _ in range(5):
            if self.api.focus_hwnd(self.target) != before:
                break
            self._sleep(0.008)
        self.guard.refocus()

    def _do_click(self, cmd: ActionCommand, where: Located) -> ActResult:
        return self._click(cmd, where, str(cmd.args.get("button") or "left"), 1)

    def _do_double_click(self, cmd: ActionCommand, where: Located) -> ActResult:
        return self._click(cmd, where, "left", 2)

    def _do_right_click(self, cmd: ActionCommand, where: Located) -> ActResult:
        return self._click(cmd, where, "right", 1)

    def _do_middle_click(self, cmd: ActionCommand, where: Located) -> ActResult:
        return self._click(cmd, where, "middle", 1)

    def _do_move(self, cmd: ActionCommand, where: Located) -> ActResult:
        if where.point is None:
            return ActResult(False, "gone", "没有说明移到哪里")
        self._to_front()
        self._make_way(where.point)
        self.guard.check_point(*where.point)
        self.hands.send([Mouse(*where.point)])
        return ActResult(True, how="mouse", name=where.target.name)

    def _do_press(self, cmd: ActionCommand, _where: Located | None) -> ActResult:
        """Keys for the window, or for one thing in it when the command names a `control`."""
        keys, vks = [str(k) for k in cmd.args.get("keys") or []], []
        for k in keys:
            hit = self.api.vk_for(k)
            if hit is None:
                return ActResult(False, "unsupported", f"没有“{k}”这个键")
            vks += [m for m in hit[1] if m not in vks and len(keys) == 1] + [hit[0]]
        there = self.locate(cmd.args) if "control" in cmd.args else None
        if there is not None and there.code != "ok":
            return ActResult(False, there.code, there.note, name=there.target.name)
        self._to_front()
        if there is not None and there.control is not None and not self._put_focus(there.control, there.point):
            return ActResult(False, "gone", f"光标放不到“{there.control.name or there.control.zh_type}”上", name=there.target.name)
        self.monitor.held_keys.update(vks)
        try:
            res = self.writer.press(vks, times=int(cmd.args.get("times") or 1), peer=keys[-1:] == ["enter"])
        finally:
            self.monitor.held_keys.clear()
        if res.lost is not None:
            raise res.lost
        if not res.ok:
            return ActResult(False, "cancelled" if self._cancel.is_set() else "error", res.error)
        if keys[-1:] in (["enter"], ["tab"], ["escape"]):
            self.typed = ""
            self._sleep(0.01)
        self.guard.refocus()
        return ActResult(True, how="keys")

    def _do_scroll(self, cmd: ActionCommand, where: Located) -> ActResult:
        direction, amount = str(cmd.args.get("dir") or "down"), int(cmd.args.get("amount") or 3)
        if direction in ("top", "bottom"):
            direction, amount = "up" if direction == "top" else "down", 60
        c = where.control
        if c is not None and self.background.scroll(c, direction, amount):
            return ActResult(True, how="scroll", verify="ok", name=c.name)
        if c is None and self.obs is not None:
            pane = max(self.obs.scrollers, key=lambda x: area(x.rect), default=None)
            if where.point is None and pane is not None and self.background.scroll(pane, direction, amount):
                return ActResult(True, how="scroll", verify="ok", name=pane.name)
        l, t, r, b = clip(self.api.info(self.target).rect, self.api.virtual_screen())
        point = where.point or ((l + r) // 2, (t + b) // 2)
        self._to_front()
        self._make_way(point)
        self.guard.check_point(*point)
        step = 120 if direction in ("up", "right") else -120
        self.hands.send([Mouse(*point)] + [Mouse(wheel=step, horizontal=direction in ("left", "right"))] * amount)
        return ActResult(True, how="wheel", name=c.name if c else "")

    def _do_drag(self, cmd: ActionCommand, _where: Located) -> ActResult:
        a, b = self.locate(cmd.args.get("from") or {}), self.locate(cmd.args.get("to") or {})
        for p in (a, b):
            if p.code != "ok" or p.point is None:
                return ActResult(False, p.code if p.code != "none" else "gone", p.note or "拖动的起点或终点不清楚")
        assert a.point and b.point
        self._to_front()
        self._make_way(a.point, b.point)
        self.guard.check_point(*a.point)
        self.hands.send([Mouse(*a.point)])
        self.monitor.held_buttons.add("left")
        try:
            self.hands.send([Mouse(button="left")])
            steps = 6
            for i in range(1, steps + 1):
                self._sleep(0.008)
                self.hands.send([Mouse(a.point[0] + (b.point[0] - a.point[0]) * i // steps, a.point[1] + (b.point[1] - a.point[1]) * i // steps)])
            self._sleep(0.012)
        finally:
            if "left" in self.monitor.held_buttons:
                self.monitor.held_buttons.discard("left")
                self.api.send([Mouse(button="left", up=True)])
        return ActResult(True, how="drag", name=a.target.name)

    def _do_wait(self, cmd: ActionCommand, _where: Located | None) -> ActResult:
        end = self._clock() + min(int(cmd.args.get("ms") or 500), 10_000) / 1000
        while self._clock() < end:
            if self._cancel.is_set():
                raise InterruptedError("已停下")
            self._sleep(0.02)
        return ActResult(True, how="wait", verify="ok")

    # ------------------------------------------------------------------ text
    def _do_type(self, cmd: ActionCommand, where: Located) -> ActResult:
        res = self.type_begin(cmd.verb, cmd.args, where)
        if not res.ok:
            return res
        self.type_push(str(cmd.args.get("text") or ""))
        return self.type_end()

    _do_fill = _do_type

    def type_begin(self, verb: str, args: dict[str, Any], where: Located | None = None) -> ActResult:
        """Put the caret where the text belongs. Afterwards `type_push` may be called as text arrives."""
        try:
            if self._cancel.is_set():
                raise InterruptedError("已停下")
            self._fg_before = self.api.foreground_hwnd()
            where = where or self.locate(args)
            if where.code in ("gone", "changed", "mismatch"):
                return ActResult(False, where.code, where.note, name=where.target.name)
            self._typing = self._prepare(verb, where)
            return ActResult(True, how=self._typing.how, name=where.target.name)
        except FocusLost as exc:
            return ActResult(False, "own_focus" if exc.own else "focus_lost", str(exc))
        except InterruptedError as exc:
            return ActResult(False, "cancelled", str(exc))
        except PermissionError as exc:
            return ActResult(False, "refused", str(exc))
        except OSError as exc:
            return ActResult(False, "error", str(exc))

    def _prepare(self, verb: str, where: Located) -> _Typing:
        c, w = where.control, self.api.info(self.target)
        in_front = self.api.foreground_hwnd() == self.target
        if c is not None and c.editable and not c.password:
            if verb == "fill" and "value" in c.can:
                return _Typing(verb, "value", c, before=self._value(c))
            if not in_front and verb == "type" and self.background.append_text(c, ""):
                return _Typing(verb, "message", c, before=self._value(c))
        self._to_front()
        if c is not None and where.point is not None and not (c.focused and self._is_focused(c)):
            if not (c.editable and self.background.focus(c) and self._is_focused(c)):
                self._mouse(where.point)
            self._focus_moved()
            self.typed = ""
        focus = self.locator.focused() or c
        kind = target_kind(w.exe, w.cls, password=bool(focus and focus.password))
        before = self._value(focus) if focus is not None and ("value" in focus.can or focus.value) else None
        if verb == "fill":
            self._select_all(focus)
            before = ""
        return _Typing(verb, "keys", focus, before=before, stream=TextStream(self.writer, kind=kind))

    def _put_focus(self, c: Control, point: tuple[int, int] | None) -> bool:
        if self._is_focused(c) or (self.background.focus(c) and self._is_focused(c)):
            self.guard.refocus()
            return True
        if not c.editable or point is None:
            return False
        self._mouse(point)
        self._focus_moved()
        return True

    def _is_focused(self, c: Control) -> bool:
        for _ in range(4):
            f = self.locator.focused()
            if f is not None and (f.rect == c.rect or (f.name == c.name and f.type == c.type)):
                return True
            self._sleep(0.01)
        return False

    def type_push(self, piece: str) -> ActResult | None:
        """Write the next piece. Returns a result only when something went wrong."""
        t = self._typing
        if t is None or t.failed is not None:
            return t.failed if t else ActResult(False, "error", "还没有选好输入位置")
        piece = self.shield.restore(piece)
        t.text += piece
        try:
            if t.how == "keys":
                assert t.stream is not None
                res = t.stream.push(piece)
                self.typed += piece
                if res is not None and not res.ok:
                    if res.lost is not None:
                        raise res.lost
                    raise InterruptedError(res.error) if self._cancel.is_set() else OSError(res.error)
            elif self._cancel.is_set():
                raise InterruptedError("已停下")
            elif t.how == "message":
                if not self.background.append_text(t.control, piece):
                    raise OSError("输入框没有接收文字")
            elif self._clock() - t.last >= 0.15 and t.text:
                t.last = self._clock()
                self.background.set_text(t.control, t.text)  # shows progress; the final call counts
        except FocusLost as exc:
            t.failed = ActResult(False, "own_focus" if exc.own else "focus_lost", str(exc) + self._stray(exc))
        except InterruptedError as exc:
            t.failed = ActResult(False, "cancelled", str(exc))
        except OSError as exc:
            t.failed = ActResult(False, "error", str(exc))
        return t.failed

    @staticmethod
    def _stray(exc: FocusLost) -> str:
        return f"，前面已输入 {exc.sent} 个字" if exc.sent else ""

    def type_end(self) -> ActResult:
        """Finish the text and compare the box with what was meant to be there."""
        t0, t, self._typing = self._clock(), self._typing, None
        self._acted = True
        if t is None:
            return ActResult(False, "error", "还没有选好输入位置")
        try:
            if t.failed is not None:
                return t.failed
            name = t.control.name if t.control else ""
            if t.how == "keys":
                assert t.stream is not None
                res = t.stream.push("", final=True)
                if res is not None and not res.ok:
                    if res.lost is not None:
                        raise res.lost
                    return ActResult(False, "cancelled" if self._cancel.is_set() else "error", res.error, name=name)
                if t.verb == "fill" and not t.text:
                    self.guard.check_keys(control=True)
                    self.hands.send(chord_events([VK_BACK]))
                verify = self._check_text(t)
                if verify == "unknown" and not self.writer.fetched(1.0):
                    return ActResult(True, how="keys", verify="mismatch", note="软件好像没有收下粘贴的内容", name=name, ms=(self._clock() - t0) * 1000)
                if verify == "mismatch" and t.before == "" and not self._is_auto_format(t):
                    self._select_all(t.control)
                    again = self.writer.write(t.text, kind=t.stream.kind)
                    verify = self._check_text(t) if again.ok else "mismatch"
                note = "" if verify != "mismatch" else "输入框里的内容和要输入的不完全一样，可能是软件自动改了格式"
                return ActResult(True, how=t.stream.kind if t.stream.kind != "normal" else "keys", verify=verify, note=note, name=name, ms=(self._clock() - t0) * 1000)
            if t.how == "value" and not (self.background.set_text(t.control, t.text) and self._check_text(t) == "ok"):
                # The interface accepted nothing useful: do it with the keyboard.
                where = self._follow(t.control, self.obs) if self.obs else Located(code="gone")
                if where.code != "ok":
                    return ActResult(False, where.code, where.note, name=name)
                stripped = replace(where, control=replace(where.control, can=where.control.can - {"value"}) if where.control else None)
                self._typing = self._prepare("fill", stripped)
                self.type_push(t.text)
                return self.type_end()
            self.typed = t.text
            return ActResult(True, how=t.how, verify=self._check_text(t), name=name, rect=t.control.rect if t.control else None, ms=(self._clock() - t0) * 1000)
        except FocusLost as exc:
            return ActResult(False, "own_focus" if exc.own else "focus_lost", str(exc) + self._stray(exc))
        except InterruptedError as exc:
            return ActResult(False, "cancelled", str(exc))
        except OSError as exc:
            return ActResult(False, "error", str(exc))
        finally:
            self._changed_at = self._clock()

    def _check_text(self, t: _Typing) -> str:
        c = t.control
        if c is None or c.password or c.ref is None or not ("value" in c.can or c.value):
            return "unknown"
        verdict, seen, still = "unknown", None, 0
        end = self._clock() + 2.0 + len(t.text) / 250
        while still < 8 and self._clock() < end:  # programs need a moment to take the keys, slow ones a long one
            now = self.locator.refresh(c)
            value = self._value(now) if now is not None else None
            if value is None:
                return "unknown"
            verdict = ("ok" if same_text(t.text, value) else "mismatch") if t.verb == "fill" else verify_insert(t.before, value, t.text)
            if verdict == "ok":
                return "ok"
            still = still + 1 if value == seen else 0
            seen = value
            self._sleep(0.02)
        if verdict == "mismatch" and t.verb == "type" and t.before == "" and seen and len(seen) >= VALUE_LIMIT and same_text(t.text.replace("\r\n", "\n")[: len(seen.replace("\r\n", "\n"))], seen):
            return "unknown"  # the beginning is right, and the program does not tell more
        return verdict

    def _select_all(self, c: Control | None) -> None:
        self.guard.check_keys(control=True)
        if c is not None:
            self.background.select_all(c)
        self.hands.send(chord_events([VK_CONTROL, 0x41]))

    def _value(self, c: Control) -> str | None:
        """All that is in a text box. None when only a part of it can be read."""
        return c.value if len(c.value) < VALUE_LIMIT else self.locator.text(c)

    def _is_auto_format(self, t: _Typing) -> bool:
        """The program changed quotes, blanks or capitals by itself: leave that alone."""
        now = self.locator.refresh(t.control) if t.control else None
        plain = lambda s: re.sub(r"[\s\"'“”‘’…\.]", "", s or "").lower()  # noqa: E731
        return now is not None and plain(t.text) in plain(now.value)

    # ------------------------------------------------------------------ afterwards
    def before_step(self) -> np.ndarray | None:
        """Picture to compare with after the step."""
        try:
            return luma(self.pixels.grab(clip(self.api.info(self.target).rect, self.api.virtual_screen())))
        except OSError:
            return None

    def settle(self, before: np.ndarray | None, *, more: bool = False, sure: bool = False, react_s: float = 0.6, max_s: float = 1.5) -> Settle:
        """Wait for the effect of a step: briefly between the steps of a batch, properly after the last one."""
        w = self.api.info(self.target)
        rect = clip(w.rect, self.api.virtual_screen())
        fg = self.api.foreground_hwnd()
        if before is None or area(rect) < 100:
            self._sleep(0.1 if more else 0.3)
            return Settle(False, False, 0)
        if more:
            if sure:
                return Settle(True, True, 0)
            react_s, max_s = min(react_s, 0.15), min(max_s, 0.8)
        elif sure:
            react_s = min(react_s, 0.12)
        res = wait_settled(
            self.pixels, rect, before, stable_s=0.08 if more else self.stable_s, react_s=react_s, max_s=max_s, cancelled=self._cancel.is_set,
            on_quiet=lambda: self.locator.prefetch(self.target, w.exe), done=lambda: self.api.foreground_hwnd() != fg and not more, clock=self._clock, sleep=self._sleep)
        if self.api.foreground_hwnd() != fg:
            # A new window came up: let it draw itself before looking.
            self._changed_at = self._clock()
            new = self.api.foreground_hwnd()
            if new and new not in self._own():
                r2 = clip(self.api.info(new).rect, self.api.virtual_screen())
                if area(r2) >= 100:
                    wait_settled(self.pixels, r2, luma(self.pixels.grab(r2)), stable_s=self.stable_s, react_s=self.stable_s, max_s=1.2, cancelled=self._cancel.is_set,
                                 clock=self._clock, sleep=self._sleep)
            return replace(res, changed=True)
        return res

    def wait_window(self, known: set[int], wanted: Callable[[WindowInfo], bool], *, timeout: float = 8.0) -> WindowInfo | None:
        """After starting a program: the window that appeared or came to the front."""
        end, own = self._clock() + timeout, self._own()
        while self._clock() < end and not self._cancel.is_set():
            fg = self.api.foreground()
            if fg and fg.hwnd not in own and wanted(fg):
                return self._adopt(fg)
            fresh = [w for w in self.api.windows() if w.hwnd not in known and w.hwnd not in own and not w.minimized and area(w.rect) > 10_000]
            hit = next((w for w in fresh if wanted(w)), None)
            if hit is not None:
                self.api.activate(hit.hwnd)
                return self._adopt(hit)
            self._sleep(0.03)
        return None

    def _adopt(self, w: WindowInfo) -> WindowInfo:
        self.target, self.typed, self._acted, self._changed_at = w.hwnd, "", False, self._clock()
        self.guard.arm(w.hwnd)
        return w

    def zoom_box(self, args: dict[str, Any]) -> Rect | None:
        """Area for a close-up: around a mark, a point or the box the model asked for."""
        obs = self.obs
        if obs is None or not obs.shots:
            return None
        bounds = clip(obs.window.rect, self.api.virtual_screen())
        if "target" in args:
            m = obs.mark(int(args["target"]))
            return grow(m.rect, bounds) if m else None
        shot = obs.shots[-1]
        if "box" in args:
            x1, y1, x2, y2 = args["box"]
            a, b = shot.to_screen(x1, y1, normalized=self.camera.normalized), shot.to_screen(x2, y2, normalized=self.camera.normalized)
            return grow((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]) + 1, max(a[1], b[1]) + 1), bounds, pad=8, least=(160, 100))
        if "x" in args:
            x, y = shot.to_screen(args["x"], args["y"], normalized=self.camera.normalized)
            return grow((x, y, x + 1, y + 1), bounds)
        return None

    # ------------------------------------------------------------------ guide mode
    def wait_user(self, box: Rect | None, *, timeout: float = 600.0) -> str:
        """Watch, without touching anything, until the user did the step: hit | miss | changed | cancelled | timeout."""
        rect = clip(self.api.info(self.target).rect, self.api.virtual_screen())
        before, end, fg = luma(self.pixels.grab(rect)), self._clock() + timeout, self.api.foreground_hwnd()
        down = self.api.is_down(1)
        while self._clock() < end:
            if self._cancel.is_set():
                return "cancelled"
            pressed = self.api.is_down(1)
            if pressed and not down:
                x, y = self.api.cursor()
                if self.api.root_at(x, y) not in self._own():
                    if box is not None and box[0] - 6 <= x < box[2] + 6 and box[1] - 6 <= y < box[3] + 6:
                        while self.api.is_down(1) and self._clock() < end:
                            self._sleep(0.01)
                        self._acted, self._changed_at = True, self._clock()
                        return "hit"
                    return "miss"
            down = pressed
            now = self.api.foreground_hwnd()
            if now != fg and now not in self._own():
                self._acted, self._changed_at = True, self._clock()
                return "changed"
            self._sleep(0.015)
            if box is None and int(self._clock() * 4) % 2 == 0 and changed_blocks(before, luma(self.pixels.grab(rect))).mean() > 0.05:
                self._acted, self._changed_at = True, self._clock()
                return "changed"
        return "timeout"


@dataclass
class _Typing:
    verb: str
    how: str  # keys | value | message
    control: Control | None
    before: str | None = None
    stream: TextStream | None = None
    text: str = ""
    last: float = 0.0
    failed: ActResult | None = None


__all__ = ["ActResult", "Desk", "Hands", "Key", "Located", "Observation", "VK_RETURN", "app_name"]
