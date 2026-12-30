"""Find the controls of a window through Windows UI Automation (UIA).

One request fetches every visible control together with its properties, so a scan costs a single round
trip. All UIA work runs in worker threads: a program that hangs can never block the assistant.
"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time
import traceback
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field, replace
from typing import Any, Callable, TypeVar

from . import com
from .screen_feed import Rect, area, clip

T = TypeVar("T")

P_RECT, P_PID, P_TYPE, P_NAME, P_FOCUS, P_FOCUSABLE, P_ENABLED, P_AID, P_CLASS, P_HELP = 30001, 30002, 30003, 30005, 30008, 30009, 30010, 30011, 30012, 30013
P_IS_CONTROL, P_PASSWORD, P_HWND, P_OFFSCREEN, P_FRAMEWORK = 30016, 30019, 30020, 30022, 30024
P_HAS_EXPAND, P_HAS_INVOKE, P_HAS_SCROLL, P_HAS_SCROLL_ITEM, P_HAS_SELECT, P_HAS_TEXT, P_HAS_TOGGLE, P_HAS_VALUE = 30028, 30031, 30034, 30035, 30036, 30040, 30041, 30043
P_VALUE, P_READONLY, P_EXPAND_STATE, P_SELECTED, P_TOGGLE_STATE, P_HAS_LEGACY = 30045, 30046, 30070, 30079, 30086, 30090
PAT_INVOKE, PAT_VALUE, PAT_SCROLL, PAT_EXPAND, PAT_SELECT, PAT_TEXT, PAT_TOGGLE, PAT_SCROLL_ITEM, PAT_LEGACY = 10000, 10002, 10004, 10005, 10010, 10014, 10015, 10017, 10018

TYPES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50006: "image", 50007: "listitem",
    50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem", 50012: "progress", 50013: "radio", 50014: "scrollbar", 50015: "slider",
    50016: "spinner", 50017: "statusbar", 50018: "tabs", 50019: "tab", 50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "tree",
    50024: "treeitem", 50025: "custom", 50026: "group", 50027: "thumb", 50028: "grid", 50029: "cell", 50030: "document", 50031: "button",
    50032: "window", 50033: "pane", 50034: "header", 50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator", 50040: "appbar",
}
ZH_TYPES = {
    "button": "按钮", "checkbox": "复选框", "combobox": "下拉框", "edit": "输入框", "link": "链接", "image": "图片", "listitem": "列表项", "menuitem": "菜单",
    "radio": "单选", "slider": "滑块", "spinner": "数字框", "tab": "标签页", "text": "文字", "treeitem": "树节点", "cell": "单元格", "document": "文档",
    "headeritem": "表头", "custom": "控件", "group": "区域", "thumb": "拖动块", "calendar": "日历", "pane": "区域", "progress": "进度条", "list": "列表",
    "tree": "树", "grid": "表格", "table": "表格", "tooltip": "提示", "window": "窗口", "toolbar": "工具栏",
}
# Things a user would click, and containers that only count when they carry a name and can be invoked.
INTERACTIVE = {"button", "checkbox", "combobox", "edit", "link", "listitem", "menuitem", "radio", "slider", "spinner", "tab", "treeitem", "cell",
               "headeritem", "document", "thumb", "calendar"}
_FETCH_TYPES = [t for t, n in TYPES.items() if n not in ("separator", "titlebar", "statusbar", "menubar", "toolbar", "scrollbar", "appbar", "tabs", "window")]
_CHROME_NAMES = re.compile(r"^(?:最小化|最大化|还原|向下还原|关闭|关闭窗口|系统|minimi[sz]e|maximi[sz]e|restore(?: down)?|close|system)$", re.I)
_BROWSER_EXES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "360se.exe", "360chrome.exe", "360chromex.exe", "qqbrowser.exe"}


VALUE_LIMIT = 2000  # of a longer text only the beginning is kept; `Locator.text` reads all of it


@dataclass(frozen=True)
class Control:
    type: str
    name: str
    rect: Rect
    value: str = ""
    enabled: bool = True
    focused: bool = False
    password: bool = False
    selected: bool = False
    checked: bool | None = None
    expanded: bool | None = None
    can: frozenset[str] = frozenset()  # invoke, value, select, toggle, expand, scroll, text
    aid: str = ""
    cls: str = ""
    hwnd: int = 0
    src: str = "uia"  # uia | ocr
    words: tuple[tuple[str, Rect], ...] = ()
    readonly: bool = False
    ref: Any = field(default=None, compare=False, repr=False)

    @property
    def text(self) -> str:
        return self.name

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2

    @property
    def zh_type(self) -> str:
        return ZH_TYPES.get(self.type, "控件")

    @property
    def editable(self) -> bool:
        return self.type in ("edit", "document", "combobox", "spinner") and not (self.readonly and self.type == "edit")


@dataclass(frozen=True)
class Scan:
    controls: tuple[Control, ...] = ()
    complete: bool = True
    ms: float = 0.0
    at: float = 0.0
    url: str = ""
    error: str = ""


def is_window_button(c: Control, window: Rect) -> bool:
    """Minimise, maximise and close: present in almost every window, so they say nothing about readability."""
    return c.type == "button" and bool(_CHROME_NAMES.match(c.name.strip())) and c.rect[1] < window[1] + 60


def readable(controls: list[Control] | tuple[Control, ...], window: Rect) -> bool:
    """Whether the control tree describes the window well enough to do without text recognition."""
    real = [c for c in controls if not is_window_button(c, window) and c.type != "pane"]
    if len(real) < 5:
        return False
    # A few controls in one corner (a toolbar around a remote desktop or a picture) are not enough.
    l = min(c.rect[0] for c in real)
    t = min(c.rect[1] for c in real)
    r = max(c.rect[2] for c in real)
    b = max(c.rect[3] for c in real)
    return area(clip((l, t, r, b), window)) >= 0.35 * max(1, area(window))


class Worker:
    """A thread with its own COM apartment. A call that never returns only costs this thread."""

    def __init__(self, setup: Callable[[], Any], name: str = "uia") -> None:
        self._setup, self._name = setup, name
        self._jobs: queue.Queue[tuple[Callable[[Any], Any], Future[Any]]] = queue.Queue()
        self._lock = threading.Lock()
        self._gen = 0
        self._busy_since: float | None = None
        self._start()

    def _start(self) -> None:
        self._gen += 1
        self._jobs = queue.Queue()
        self._busy_since = None
        threading.Thread(target=self._run, args=(self._gen, self._jobs), name=f"{self._name}-{self._gen}", daemon=True).start()

    def _run(self, gen: int, jobs: queue.Queue) -> None:
        ctx = self._try()
        tried = time.monotonic()
        while gen == self._gen:
            job, future = jobs.get()
            if not future.set_running_or_notify_cancel():
                continue
            if gen == self._gen:
                self._busy_since = time.monotonic()
            try:
                if isinstance(ctx, Exception) and time.monotonic() - tried > 2.0:
                    ctx, tried = self._try(), time.monotonic()
                if isinstance(ctx, Exception):
                    raise ctx
                future.set_result(job(ctx))
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                future.set_exception(exc)
            if gen == self._gen:
                self._busy_since = None

    def _try(self) -> Any:
        for again in (True, False):
            try:
                return self._setup()
            except Exception as exc:  # noqa: BLE001 - the calls that need it get the reason
                where = " < ".join(f"{f.name}:{f.lineno}" for f in reversed(traceback.extract_tb(exc.__traceback__)[-4:]))
                print(f"[SuiSheng] {self._name} did not start: {type(exc).__name__}: {str(exc)[:200]} ({where})", flush=True)
                if not again:
                    return exc
                time.sleep(0.05)
        return None

    def submit(self, job: Callable[[Any], T]) -> Future[T]:
        with self._lock:
            if self._busy_since is not None and time.monotonic() - self._busy_since > 3.0:
                self._start()  # the old thread is stuck inside a hung program
            future: Future[T] = Future()
            self._jobs.put((job, future))
            return future

    def call(self, job: Callable[[Any], T], timeout: float) -> T:
        future = self.submit(job)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            with self._lock:
                if not future.cancel() and not future.done():
                    self._start()  # still running: leave that thread behind so the next call does not wait
            raise


class _Uia:
    """Everything that touches UIA interfaces. Lives in one worker thread."""

    PROPS = (P_RECT, P_TYPE, P_NAME, P_FOCUS, P_ENABLED, P_AID, P_CLASS, P_PASSWORD, P_HWND, P_HAS_EXPAND, P_HAS_INVOKE, P_HAS_SCROLL,
             P_HAS_SELECT, P_HAS_TEXT, P_HAS_TOGGLE, P_HAS_VALUE, P_VALUE, P_READONLY, P_EXPAND_STATE, P_SELECTED, P_TOGGLE_STATE, P_FOCUSABLE)

    _first = threading.Lock()

    def __init__(self) -> None:
        com.join()
        with self._first:  # two threads that start this at the same moment disturb each other
            self._open()

    def _open(self) -> None:
        import comtypes
        import comtypes.client

        self.mod = comtypes.client.GetModule("UIAutomationCore.dll")  # writes a file the first time
        try:
            self.uia = comtypes.CoCreateInstance(self.mod.CUIAutomation8._reg_clsid_, self.mod.IUIAutomation2, comtypes.CLSCTX_INPROC_SERVER)
            self.uia.AutoSetFocus = False  # looking at a control must never move the focus
            self.uia.ConnectionTimeout, self.uia.TransactionTimeout = 1500, 2500
        except Exception:  # noqa: BLE001 - very old Windows
            self.uia = comtypes.CoCreateInstance(self.mod.CUIAutomation._reg_clsid_, self.mod.IUIAutomation, comtypes.CLSCTX_INPROC_SERVER)
        u = self.uia
        types = None
        for t in _FETCH_TYPES:
            c = u.CreatePropertyCondition(P_TYPE, t)
            types = c if types is None else u.CreateOrCondition(types, c)
        visible = u.CreatePropertyCondition(P_OFFSCREEN, False)
        self.condition = u.CreateAndCondition(visible, u.CreateAndCondition(u.ControlViewCondition, types))
        self.cache = u.CreateCacheRequest()
        for p in self.PROPS:
            self.cache.AddProperty(p)
        self.cache.AutomationElementMode = 1  # keep live references for clicking in the background
        self.edit_condition = u.CreateAndCondition(u.CreatePropertyCondition(P_TYPE, 50004), visible)

    def control(self, el: Any) -> Control | None:
        r = el.CachedBoundingRectangle
        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        if rect[2] - rect[0] < 4 or rect[3] - rect[1] < 4:
            return None

        def get(pid: int, default: Any = None) -> Any:
            try:
                v = el.GetCachedPropertyValue(pid)
                return default if v is None else v
            except Exception:  # noqa: BLE001
                return default

        kind = TYPES.get(int(el.CachedControlType), "custom")
        can = frozenset(n for p, n in ((P_HAS_INVOKE, "invoke"), (P_HAS_VALUE, "value"), (P_HAS_SELECT, "select"), (P_HAS_TOGGLE, "toggle"),
                                       (P_HAS_EXPAND, "expand"), (P_HAS_SCROLL, "scroll"), (P_HAS_TEXT, "text")) if get(p) is True)
        password = get(P_PASSWORD) is True
        readonly = "value" in can and get(P_READONLY) is True
        value = "" if password or "value" not in can else str(get(P_VALUE, ""))[:VALUE_LIMIT]
        if readonly:
            can -= {"value"}
        toggle, expand = get(P_TOGGLE_STATE) if "toggle" in can else None, get(P_EXPAND_STATE) if "expand" in can else None
        return Control(
            type=kind, name=(el.CachedName or "").strip()[:200], rect=rect, value=value, enabled=bool(el.CachedIsEnabled), focused=bool(el.CachedHasKeyboardFocus),
            password=password, selected="select" in can and get(P_SELECTED) is True, checked=None if toggle is None else toggle == 1,
            expanded=None if expand in (None, 3) else expand in (1, 2), can=can, aid=str(get(P_AID, "")), cls=str(get(P_CLASS, "")), hwnd=int(get(P_HWND, 0) or 0), readonly=readonly, ref=el,
        )

    def scan(self, hwnd: int, exe: str = "") -> Scan:
        t0 = time.monotonic()
        root = self.uia.ElementFromHandleBuildCache(hwnd, self.cache)
        out = self._collect(root)
        if len(out) < 12 and exe in _BROWSER_EXES:
            time.sleep(0.2)  # browsers switch their accessibility tree on when first asked
            out = self._collect(root) or out
        url = self._url(out) if exe in _BROWSER_EXES else ""
        return Scan(tuple(out), True, (time.monotonic() - t0) * 1000, time.monotonic(), url)

    def _collect(self, root: Any) -> list[Control]:
        found = root.FindAllBuildCache(4, self.condition, self.cache)
        out = []
        for i in range(min(found.Length, 3000)):
            try:
                c = self.control(found.GetElement(i))
            except Exception:  # noqa: BLE001 - a control vanished while we were reading
                continue
            if c is not None:
                out.append(c)
        return out

    @staticmethod
    def _url(controls: list[Control]) -> str:
        """The address bar is the first edit box near the top that holds something like an address."""
        for c in controls:
            if c.type == "edit" and c.value and not c.password and re.match(r"^(?:[a-z][a-z0-9+.\-]*://)?[\w\-]+(?:\.[\w\-]+)+(?::\d+)?(?:[/?#]|$)|^(?:about|chrome|edge|file):", c.value, re.I):
                return c.value
        return ""

    def focused(self) -> Control | None:
        el = self.uia.GetFocusedElementBuildCache(self.cache)
        return self.control(el) if el else None

    def at(self, x: int, y: int) -> Control | None:
        """The smallest named, clickable thing under a point."""
        pt = self.mod.tagPOINT(x, y)
        el = self.uia.ElementFromPointBuildCache(pt, self.cache)
        walker = self.uia.ControlViewWalker
        first: Control | None = None
        for _ in range(5):
            if not el:
                break
            c = self.control(el)
            if c is not None:
                first = first or c
                if c.type in INTERACTIVE and (c.name or c.editable):
                    return c
                if c.type == "window":
                    break
            el = walker.GetParentElementBuildCache(el, self.cache)
        return first

    def path(self, ref: Any) -> tuple[str, ...]:
        """Names of what a control is in, from the inside out, without the window itself."""
        walker, out, el = self.uia.ControlViewWalker, [], ref
        for _ in range(12):
            el = walker.GetParentElementBuildCache(el, self.cache)
            if not el or TYPES.get(int(el.CachedControlType)) == "window":
                break
            if name := (el.CachedName or "").strip()[:80]:
                out.append(name)
        return tuple(out[:6])

    def text(self, ref: Any) -> str | None:
        """The whole content of a text box, however long. None when the program does not tell."""
        best: str | None = None
        for pid, name in ((PAT_VALUE, "IUIAutomationValuePattern"), (PAT_TEXT, "IUIAutomationTextPattern")):
            try:
                p = self.pattern(ref, pid, name)
                if p is None:
                    continue
                got = str(p.CurrentValue or "" if pid == PAT_VALUE else p.DocumentRange.GetText(50_000) or "")
            except Exception:  # noqa: BLE001 - offered, but not answered
                continue
            best = got if best is None or len(got) > len(best) else best
            if len(best) < VALUE_LIMIT:
                break  # some programs cut a long value short, so only a long one is asked for in both ways
        return best

    def refresh(self, ref: Any) -> Control | None:
        """Read one control again; None when it is gone."""
        try:
            c = self.control(ref.BuildUpdatedCache(self.cache))
        except Exception:  # noqa: BLE001
            return None
        return c

    def pattern(self, ref: Any, pid: int, name: str) -> Any:
        p = ref.GetCurrentPattern(pid)
        return p.QueryInterface(getattr(self.mod, name)) if p else None


class Locator:
    """Thread-safe front. Scans run ahead of time and are reused when nothing changed since."""

    def __init__(self, setup: Callable[[], Any] = _Uia) -> None:
        self.available = sys.platform == "win32" or setup is not _Uia
        self._reader = Worker(setup, "uia-read") if self.available else None
        self._doer = Worker(setup, "uia-act") if self.available else None
        self._pending: dict[int, tuple[float, Future[Scan]]] = {}
        self._last: dict[int, Scan] = {}

    def prefetch(self, hwnd: int, exe: str = "") -> None:
        if self._reader is not None:
            self._pending[hwnd] = (time.monotonic(), self._reader.submit(lambda u: u.scan(hwnd, exe)))

    def scan(self, hwnd: int, exe: str = "", *, since: float = 0.0, budget_s: float = 1.2) -> Scan:
        """Controls of a window as they are after `since` (monotonic time)."""
        if self._reader is None:
            return Scan(error="unavailable")
        started, future = self._pending.pop(hwnd, (0.0, None))
        if future is None or started < since:
            future = self._reader.submit(lambda u: u.scan(hwnd, exe))
        try:
            scan = future.result(timeout=budget_s)
        except FutureTimeout:
            self._pending[hwnd] = (time.monotonic(), future)
            old = self._last.get(hwnd)
            return replace(old, complete=False) if old else Scan(complete=False, error="timeout")
        except Exception as exc:  # noqa: BLE001
            return Scan(complete=False, error=f"{type(exc).__name__}: {str(exc)[:120]}")
        self._last = {hwnd: scan, **dict([(h, old) for h, old in self._last.items() if h != hwnd][:4])}
        return scan

    def _ask(self, job: Callable[[Any], T], timeout: float) -> T | None:
        if self._doer is None:
            return None
        try:
            return self._doer.call(job, timeout)
        except Exception:  # noqa: BLE001 - "not known" is a normal answer
            return None

    def focused(self, timeout: float = 0.4) -> Control | None:
        return self._ask(lambda u: u.focused(), timeout)

    def at(self, x: int, y: int, timeout: float = 0.5) -> Control | None:
        return self._ask(lambda u: u.at(x, y), timeout)

    def refresh(self, control: Control, timeout: float = 0.4) -> Control | None:
        return self._ask(lambda u: u.refresh(control.ref), timeout) if control.ref is not None else None

    def text(self, control: Control, timeout: float = 0.4) -> str | None:
        return self._ask(lambda u: u.text(control.ref), timeout) if control.ref is not None and not control.password else None

    def path(self, control: Control, timeout: float = 0.3) -> tuple[str, ...]:
        return (self._ask(lambda u: u.path(control.ref), timeout) if control.ref is not None else None) or ()

    def act(self, job: Callable[[Any], T], timeout: float = 2.0) -> T:
        """Run a control pattern. Raises when the control refuses or does not answer."""
        if self._doer is None:
            raise OSError("UI Automation is not available")
        return self._doer.call(job, timeout)
