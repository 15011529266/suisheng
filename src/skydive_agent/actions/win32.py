"""The Win32 calls SuiSheng needs, typed for 64-bit and wrapped in plain Python.

The module imports on every platform; creating `Win32()` needs Windows. Tests use a fake desktop with
the same methods, so everything built on top of it can be checked without Windows.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable, Iterable

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t

# Marks every event we inject, so our own input is never mistaken for the user's.
INJECTED_TAG = 0x53534844

KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x1, 0x8000, 0x4000
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x800, 0x1000
_BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}

VK_BACK, VK_TAB, VK_RETURN, VK_SHIFT, VK_CONTROL, VK_MENU, VK_ESCAPE = 0x08, 0x09, 0x0D, 0x10, 0x11, 0x12, 0x1B
VK_LBUTTON, VK_RBUTTON, VK_MBUTTON, VK_LWIN, VK_RWIN = 0x01, 0x02, 0x04, 0x5B, 0x5C
SW_MAXIMIZE, SW_SHOWNOACTIVATE, SW_SHOW, SW_MINIMIZE, SW_RESTORE = 3, 4, 5, 6, 9

NAMED_KEYS: dict[str, int] = {
    "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "pause": 0x13, "apps": 0x5D, "menu": 0x5D,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD, "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
    "browserback": 0xA6, "browserforward": 0xA7, "browserrefresh": 0xA8,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}
MODIFIERS = ("ctrl", "shift", "alt", "win")
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x2C, 0x90,
             0xA6, 0xA7, 0xA8, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}
# US layout fallback for keys that VkKeyScan cannot resolve in the active layout.
_US_SYMBOLS = {"`": (0xC0, 0), "-": (0xBD, 0), "=": (0xBB, 0), "[": (0xDB, 0), "]": (0xDD, 0), "\\": (0xDC, 0), ";": (0xBA, 0),
               "'": (0xDE, 0), ",": (0xBC, 0), ".": (0xBE, 0), "/": (0xBF, 0), "+": (0xBB, 1), "_": (0xBD, 1), "?": (0xBF, 1)}


class _KeybdInput(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeybdInput)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str = ""
    cls: str = ""
    pid: int = 0
    exe: str = ""  # lower-case file name, e.g. "notepad.exe"
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    minimized: bool = False

    @property
    def label(self) -> str:
        return self.title or self.exe or f"窗口 {self.hwnd}"


@dataclass(frozen=True)
class Key:
    """One key event: a virtual key, or one UTF-16 unit when `unit` is set."""

    vk: int = 0
    up: bool = False
    unit: int | None = None


@dataclass(frozen=True)
class Mouse:
    """One mouse event: absolute move, button change or wheel."""

    x: int | None = None
    y: int | None = None
    button: str = ""
    up: bool = False
    wheel: int = 0
    horizontal: bool = False


InputEvent = Key | Mouse


def utf16_units(text: str) -> list[int]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]


def text_events(text: str) -> list[InputEvent]:
    out: list[InputEvent] = []
    for unit in utf16_units(text):
        out += (Key(unit=unit), Key(unit=unit, up=True))
    return out


def chord_events(vks: Iterable[int]) -> list[InputEvent]:
    keys = list(vks)
    return [Key(vk) for vk in keys] + [Key(vk, up=True) for vk in reversed(keys)]


def click_events(x: int, y: int, *, button: str = "left", count: int = 1, move: bool = True) -> list[InputEvent]:
    out: list[InputEvent] = [Mouse(x, y)] if move else []
    for _ in range(count):
        out += (Mouse(button=button), Mouse(button=button, up=True))
    return out


class Win32Error(OSError):
    pass


class Win32:
    """Real desktop access. Every method is safe to call from any thread."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise Win32Error("Win32 is only available on Windows")
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        H, B, D, I, L = wintypes.HWND, wintypes.BOOL, wintypes.DWORD, ctypes.c_int, wintypes.LPCWSTR
        self._enum_proto = ctypes.WINFUNCTYPE(B, H, wintypes.LPARAM)

        def sig(dll: Any, name: str, res: Any, *args: Any) -> None:
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, list(args)

        for name, res, *args in (
            ("GetForegroundWindow", H), ("SetForegroundWindow", B, H), ("BringWindowToTop", B, H), ("IsWindow", B, H),
            ("IsWindowVisible", B, H), ("IsIconic", B, H), ("IsZoomed", B, H), ("IsWindowEnabled", B, H), ("GetWindow", H, H, wintypes.UINT),
            ("GetAncestor", H, H, wintypes.UINT), ("WindowFromPoint", H, wintypes.POINT), ("GetDesktopWindow", H),
            ("GetWindowTextLengthW", I, H), ("GetWindowTextW", I, H, wintypes.LPWSTR, I), ("GetClassNameW", I, H, wintypes.LPWSTR, I),
            ("GetWindowThreadProcessId", D, H, ctypes.POINTER(D)), ("GetWindowRect", B, H, ctypes.POINTER(wintypes.RECT)),
            ("GetWindowLongPtrW", ctypes.c_ssize_t, H, I), ("EnumWindows", B, self._enum_proto, wintypes.LPARAM),
            ("GetCursorPos", B, ctypes.POINTER(wintypes.POINT)), ("SetCursorPos", B, I, I), ("GetSystemMetrics", I, I),
            ("SendInput", wintypes.UINT, wintypes.UINT, ctypes.POINTER(INPUT), I), ("GetAsyncKeyState", wintypes.SHORT, I),
            ("MapVirtualKeyW", wintypes.UINT, wintypes.UINT, wintypes.UINT), ("VkKeyScanExW", wintypes.SHORT, wintypes.WCHAR, wintypes.HKL),
            ("GetKeyboardLayout", wintypes.HKL, D), ("GetGUIThreadInfo", B, D, ctypes.POINTER(_GuiThreadInfo)),
            ("GetLastInputInfo", B, ctypes.POINTER(_LastInputInfo)), ("ShowWindow", B, H, I), ("ShowWindowAsync", B, H, I),
            ("SetWindowPos", B, H, H, I, I, I, I, wintypes.UINT), ("PostMessageW", B, H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM),
            ("SendMessageTimeoutW", LRESULT, H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ULONG_PTR)),
            ("MonitorFromPoint", wintypes.HMONITOR, wintypes.POINT, D), ("AttachThreadInput", B, D, D, B),
        ):
            sig(u, name, res, *args)
        for name, res, *args in (
            ("OpenProcess", wintypes.HANDLE, D, B, D), ("CloseHandle", B, wintypes.HANDLE), ("GetCurrentThreadId", D), ("GetTickCount64", ctypes.c_ulonglong),
            ("QueryFullProcessImageNameW", B, wintypes.HANDLE, D, wintypes.LPWSTR, ctypes.POINTER(D)),
        ):
            sig(k, name, res, *args)
        self._dwm = self._shcore = None
        try:
            self._dwm = ctypes.WinDLL("dwmapi")
            sig(self._dwm, "DwmGetWindowAttribute", ctypes.c_long, H, D, ctypes.c_void_p, D)
        except (OSError, AttributeError):
            self._dwm = None
        try:
            self._shcore = ctypes.WinDLL("shcore")
            sig(self._shcore, "GetDpiForMonitor", ctypes.c_long, wintypes.HMONITOR, I, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT))
        except (OSError, AttributeError):
            self._shcore = None
        self._imm = None
        try:
            self._imm = ctypes.WinDLL("imm32")
            sig(self._imm, "ImmGetDefaultIMEWnd", H, H)
        except (OSError, AttributeError):
            self._imm = None
        self._exe_cache: dict[int, tuple[float, str, str]] = {}

    # ---------------------------------------------------------------- windows
    def foreground_hwnd(self) -> int:
        return int(self._u.GetForegroundWindow() or 0)

    def foreground(self) -> WindowInfo | None:
        hwnd = self.foreground_hwnd()
        return self.info(hwnd) if hwnd else None

    def root_at(self, x: int, y: int) -> int:
        """Top-level window that would receive a click at this point (our click-through overlay is skipped)."""
        h = self._u.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        return int(self._u.GetAncestor(h, 2) or h or 0) if h else 0

    def root_owner(self, hwnd: int) -> int:
        return int(self._u.GetAncestor(hwnd, 3) or hwnd)

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd) and bool(self._u.IsWindow(hwnd))

    def is_enabled(self, hwnd: int) -> bool:
        return bool(self._u.IsWindowEnabled(hwnd))

    def is_maximized(self, hwnd: int) -> bool:
        return bool(self._u.IsZoomed(hwnd))

    def info(self, hwnd: int) -> WindowInfo:
        u = self._u
        n = u.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(max(1, min(n, 1024)) + 1)
        u.GetWindowTextW(hwnd, title, len(title))
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return WindowInfo(
            hwnd=int(hwnd), title=title.value, cls=cls.value, pid=pid.value,
            exe=os.path.basename(self.exe_path(pid.value)).lower(), rect=self.rect(hwnd), minimized=bool(u.IsIconic(hwnd)),
        )

    def exe_path(self, pid: int) -> str:
        now = time.monotonic()
        hit = self._exe_cache.get(pid)
        if hit and now - hit[0] < 30:
            return hit[1]
        path = ""
        handle = self._k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                size = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(size.value)
                if self._k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    path = buf.value
            finally:
                self._k.CloseHandle(handle)
        if len(self._exe_cache) > 256:
            self._exe_cache.clear()
        self._exe_cache[pid] = (now, path, "")
        return path

    def rect(self, hwnd: int) -> tuple[int, int, int, int]:
        """Visible window bounds in physical pixels (without the invisible resize border)."""
        r = wintypes.RECT()
        if not (self._dwm and self._dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) == 0 and r.right > r.left):
            self._u.GetWindowRect(hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def _cloaked(self, hwnd: int) -> bool:
        v = wintypes.DWORD()
        return bool(self._dwm) and self._dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), 4) == 0 and v.value != 0

    def windows(self, every: bool = False) -> list[WindowInfo]:
        """Ordinary visible top-level windows, front to back. `every`: also menus and lists that drop down."""
        found: list[int] = []

        def visit(hwnd: int, _l: int) -> bool:
            if self._u.IsWindowVisible(hwnd) and not self._cloaked(hwnd):
                ex = self._u.GetWindowLongPtrW(hwnd, -20)
                if every or not ex & 0x80 or ex & 0x40000:  # skip tool windows unless they ask for a taskbar button
                    found.append(int(hwnd))
            return True

        self._u.EnumWindows(self._enum_proto(visit), 0)
        out = [self.info(h) for h in found]
        return [w for w in out if (w.title or every) and (w.minimized or (w.rect[2] > w.rect[0] and w.rect[3] > w.rect[1])) and w.cls not in ("Progman", "WorkerW")]

    def focus_hwnd(self, hwnd: int) -> int:
        tid = self._u.GetWindowThreadProcessId(hwnd, None)
        gti = _GuiThreadInfo(cbSize=ctypes.sizeof(_GuiThreadInfo))
        return int(gti.hwndFocus or 0) if tid and self._u.GetGUIThreadInfo(tid, ctypes.byref(gti)) else 0

    def activate(self, hwnd: int, *, timeout: float = 0.6) -> bool:
        """Bring a window to the front. Returns False when Windows refuses."""
        if self._u.IsIconic(hwnd):
            self._u.ShowWindowAsync(hwnd, SW_RESTORE)
        end = time.monotonic() + timeout
        for attempt in range(4):
            if self.foreground_hwnd() == hwnd:
                return True
            if attempt == 2:
                tid, me = self._u.GetWindowThreadProcessId(self.foreground_hwnd(), None), self._k.GetCurrentThreadId()
                attached = bool(tid and tid != me and self._u.AttachThreadInput(me, tid, True))
                self._u.BringWindowToTop(hwnd)
                self._u.SetForegroundWindow(hwnd)
                if attached:
                    self._u.AttachThreadInput(me, tid, False)
            else:
                # A process may only take the foreground if it produced the last input event.
                self.send([Mouse()])
                self._u.SetForegroundWindow(hwnd)
            until = min(end, time.monotonic() + timeout / 4)
            while time.monotonic() < until:
                if self.foreground_hwnd() == hwnd:
                    return True
                time.sleep(0.005)
        return self.foreground_hwnd() == hwnd

    def show(self, hwnd: int, how: int) -> None:
        self._u.ShowWindowAsync(hwnd, how)

    def place(self, hwnd: int, rect: tuple[int, int, int, int] | None = None, *, bottom: bool = False) -> None:
        """Move/resize without activating, or push the window behind all others."""
        flags = 0x10 | (0x3 if rect is None else 0x4)  # NOACTIVATE | (NOSIZE+NOMOVE or NOZORDER)
        l, t, r, b = rect or (0, 0, 0, 0)
        self._u.SetWindowPos(hwnd, 1 if bottom else 0, l, t, r - l, b - t, flags)

    def close(self, hwnd: int) -> None:
        self._u.PostMessageW(hwnd, 0x10, 0, 0)

    def message(self, hwnd: int, msg: int, wparam: int = 0, lparam: int = 0, *, timeout_ms: int = 800) -> int | None:
        """SendMessage that gives up on hung windows. Returns None on failure."""
        res = ULONG_PTR()
        ok = self._u.SendMessageTimeoutW(hwnd, msg, wparam, lparam, 0x2, timeout_ms, ctypes.byref(res))
        return int(res.value) if ok else None

    def message_text(self, hwnd: int, msg: int, wparam: int, text: str, *, timeout_ms: int = 1500) -> int | None:
        buf = ctypes.create_unicode_buffer(text)
        return self.message(hwnd, msg, wparam, ctypes.cast(buf, ctypes.c_void_p).value or 0, timeout_ms=timeout_ms)

    # ---------------------------------------------------------------- pointer and screen
    def cursor(self) -> tuple[int, int]:
        p = wintypes.POINT()
        self._u.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def virtual_screen(self) -> tuple[int, int, int, int]:
        m = self._u.GetSystemMetrics
        l, t = m(76), m(77)
        return l, t, l + m(78), t + m(79)

    def dpi_scale(self, x: int, y: int) -> float:
        if self._shcore:
            mon = self._u.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
            dx, dy = wintypes.UINT(), wintypes.UINT()
            if mon and self._shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                return dx.value / 96.0
        return 1.0

    def is_down(self, vk: int) -> bool:
        return bool(self._u.GetAsyncKeyState(vk) & 0x8000)

    def swapped_buttons(self) -> bool:
        """Left-handed mouse: the button on the right clicks."""
        return bool(self._u.GetSystemMetrics(23))

    def writes_chinese(self, hwnd: int) -> bool:
        """Is an input method turning letters into characters right now? Then Enter ends a word and not the line."""
        box = self._imm.ImmGetDefaultIMEWnd(self.focus_hwnd(hwnd) or hwnd) if self._imm else 0
        if not box:
            return False
        ask = lambda what: self.message(int(box), 0x283, what, 0, timeout_ms=60) or 0  # noqa: E731 - WM_IME_CONTROL
        return bool(ask(5)) and bool(ask(1) & 1)

    def tick_ms(self) -> int:
        return int(self._k.GetTickCount64())

    def idle_ms(self) -> int:
        """Milliseconds since the last input event of any kind."""
        info = _LastInputInfo(cbSize=ctypes.sizeof(_LastInputInfo))
        if not self._u.GetLastInputInfo(ctypes.byref(info)):
            return 0
        return (self.tick_ms() - info.dwTime) & 0xFFFFFFFF

    # ---------------------------------------------------------------- input
    def vk_for(self, key: str) -> tuple[int, tuple[int, ...]] | None:
        """Resolve a key name to (virtual key, extra modifiers it needs)."""
        name = key.lower() if len(key) > 1 else key
        if name in NAMED_KEYS:
            return NAMED_KEYS[name], ()
        if len(key) != 1:
            return None
        layout = self._u.GetKeyboardLayout(self._u.GetWindowThreadProcessId(self.foreground_hwnd(), None))
        code = self._u.VkKeyScanExW(key, layout)
        if code != -1:
            mods = tuple(vk for bit, vk in ((1, VK_SHIFT), (2, VK_CONTROL), (4, VK_MENU)) if (code >> 8) & bit)
            return code & 0xFF, mods
        if key in _US_SYMBOLS:
            vk, shift = _US_SYMBOLS[key]
            return vk, (VK_SHIFT,) if shift else ()
        if key.isascii() and key.isalnum():
            return ord(key.upper()), ()
        return None

    def _raw(self, ev: InputEvent) -> INPUT:
        item = INPUT()
        if isinstance(ev, Key):
            item.type = 1
            if ev.unit is not None:
                item.ki = _KeybdInput(0, ev.unit, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if ev.up else 0), 0, INJECTED_TAG)
            else:
                flags = (KEYEVENTF_KEYUP if ev.up else 0) | (KEYEVENTF_EXTENDEDKEY if ev.vk in _EXTENDED else 0)
                item.ki = _KeybdInput(ev.vk, self._u.MapVirtualKeyW(ev.vk, 0) & 0xFFFF, flags, 0, INJECTED_TAG)
            return item
        item.type, flags, dx, dy, data = 0, 0, 0, 0, 0
        if ev.x is not None and ev.y is not None:
            l, t, r, b = self.virtual_screen()
            # +0.5 rounding lands on exactly the requested pixel.
            dx = int(((ev.x - l) * 65536 + 32768) / max(1, r - l))
            dy = int(((ev.y - t) * 65536 + 32768) / max(1, b - t))
            flags |= MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        if ev.button:
            flags |= _BUTTONS[ev.button][1 if ev.up else 0]
        if ev.wheel:
            flags |= MOUSEEVENTF_HWHEEL if ev.horizontal else MOUSEEVENTF_WHEEL
            data = ev.wheel & 0xFFFFFFFF
        item.mi = _MouseInput(dx, dy, data, flags, 0, INJECTED_TAG)
        return item

    def send(self, events: list[InputEvent]) -> int:
        """Inject events in one atomic call. Returns how many Windows accepted."""
        if not events:
            return 0
        arr = (INPUT * len(events))(*[self._raw(e) for e in events])
        return int(self._u.SendInput(len(events), arr, ctypes.sizeof(INPUT)))


Api = Win32 | Any
WindowReader = Callable[[int], WindowInfo]
