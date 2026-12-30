"""The human always comes first: moving the mouse or typing takes the computer back immediately.

SuiSheng remembers where it last put the pointer. While it works in the foreground the real position
is read about every 10 ms; a difference of more than 40 pixels (scaled with the display) means the
user is moving the mouse. Physical key presses are seen through Raw Input. There is no global hook,
so the mouse never has to wait for this program.
"""
from __future__ import annotations

import ctypes
import itertools
import math
import sys
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from .win32 import INJECTED_TAG, VK_LBUTTON, VK_MBUTTON, VK_RBUTTON, Key, Mouse

THRESHOLD_PX = 40
POLL_S = 0.01
TAKEOVER_MESSAGE = "检测到你接管了鼠标，随时告诉我继续"
KEYBOARD_MESSAGE = "检测到你在用键盘，我先停下，随时告诉我继续"
VK_ESCAPE = 0x1B
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x14, 0x90, 0x91}
_MEDIA_VKS = set(range(0xAD, 0xB8))
_BUTTONS = ((VK_LBUTTON, "left"), (VK_RBUTTON, "right"), (VK_MBUTTON, "middle"))


@dataclass(frozen=True)
class Takeover:
    kind: str  # "mouse" | "click" | "keyboard"
    distance: int = 0
    pos: tuple[int, int] = (0, 0)

    @property
    def message(self) -> str:
        return KEYBOARD_MESSAGE if self.kind == "keyboard" else TAKEOVER_MESSAGE


class TakeoverMonitor:
    """Armed from the first foreground action until the task ends; background work never arms it."""

    def __init__(self, api: Any, on_takeover: Callable[[Takeover], None], *, threshold: int = THRESHOLD_PX,
                 clock: Callable[[], float] = time.monotonic, ignore_keys: Callable[[int], bool] = lambda vk: False,
                 own_foreground: Callable[[], bool] = lambda: False) -> None:
        self.api, self.on_takeover, self.threshold = api, on_takeover, threshold
        self._clock, self._ignore_keys, self._own_foreground = clock, ignore_keys, own_foreground
        self._lock = threading.RLock()
        self._armed = False
        self._busy = 0
        self._expected: tuple[int, int] | None = None
        self._quiet_until = 0.0
        self._last_tick = -1
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.taken: Takeover | None = None
        self.on_escape: Callable[[], None] | None = None  # the user pressed Esc, wherever the focus is
        # What the executor holds down right now (chords, drags); only these are released on takeover.
        self.held_keys: set[int] = set()
        self.held_buttons: set[str] = set()

    # -- called by the code that injects input
    @contextmanager
    def program_input(self) -> Iterator[None]:
        """Wrap every injection: movement inside this window is ours."""
        with self._lock:
            self._busy += 1
        try:
            yield
        finally:
            with self._lock:
                self._busy -= 1
                self._expected = self.api.cursor()
                self._armed = True
                self._quiet_until = self._clock() + 0.03
                self._last_tick = self.api.tick_ms()

    def arm(self) -> None:
        with self._lock:
            if self._expected is None:
                self._expected = self.api.cursor()
            self._armed = True
            self.taken = None

    def disarm(self) -> None:
        with self._lock:
            self._armed, self._expected, self.taken = False, None, None

    def resume(self) -> None:
        """The user handed control back: forget where the pointer used to be."""
        with self._lock:
            self.taken, self._expected = None, self.api.cursor()

    @property
    def armed(self) -> bool:
        return self._armed

    def user_acted(self) -> bool:
        """Did the user touch mouse or keyboard after our last own input?"""
        return self.api.tick_ms() - self.api.idle_ms() > self._last_tick + 15

    # -- detection
    def poll(self, *, now: bool = False) -> Takeover | None:
        """One check. Returns the takeover when it happens (once). `now` skips the short pause after our own input."""
        with self._lock:
            if not self._armed or self._busy or self.taken is not None or self._expected is None or (not now and self._clock() < self._quiet_until):
                return None
            x, y = self.api.cursor()
            dist = math.hypot(x - self._expected[0], y - self._expected[1])
            hit: Takeover | None = None
            if dist > self.threshold * max(1.0, self.api.dpi_scale(x, y)):
                if self.api.idle_ms() > 150:
                    # Nobody touched the mouse: Windows itself moved the pointer ("snap to default button").
                    self._expected = (x, y)
                    return None
                hit = Takeover("mouse", int(dist), (x, y))
            elif any(self.api.is_down(vk) and name not in self.held_buttons for vk, name in _BUTTONS):
                hit = Takeover("click", int(dist), (x, y))
            if hit is None:
                return None
            self.taken = hit
        self._fire(hit)
        return hit

    def key_pressed(self, vk: int) -> Takeover | None:
        """Called for every physical key press."""
        if vk == VK_ESCAPE and self.on_escape is not None:
            self.on_escape()
            return None
        with self._lock:
            if not self._armed or self.taken is not None or vk in _MODIFIER_VKS or vk in _MEDIA_VKS or self._ignore_keys(vk):
                return None
            if self._own_foreground():  # typing a correction into SuiSheng is not a takeover
                return None
            hit = self.taken = Takeover("keyboard", 0, self.api.cursor())
        self._fire(hit)
        return hit

    def _fire(self, hit: Takeover) -> None:
        self.release_held()
        self.on_takeover(hit)

    def release_held(self) -> None:
        """Let go of keys and buttons that an interrupted action may have left pressed."""
        ups: list[Any] = [Key(vk, up=True) for vk in self.held_keys] + [Mouse(button=b, up=True) for b in self.held_buttons]
        self.held_keys.clear()
        self.held_buttons.clear()
        if ups:
            self.api.send(ups)

    # -- waiting for the user's hands
    def wait_hands_off(self, *, idle_s: float = 0.6, timeout_s: float = 20.0, cancelled: Callable[[], bool] = lambda: False,
                       on_wait: Callable[[], None] = lambda: None, sleep: Callable[[float], None] = time.sleep) -> bool:
        """Before the first real mouse or key action: wait until the user has stopped moving and typing."""
        if self._armed:
            return True
        end, told = self._clock() + timeout_s, False
        while self.api.idle_ms() < idle_s * 1000:
            if cancelled() or self._clock() > end:
                return False
            if not told:
                told = True
                on_wait()
            sleep(0.03)
        return True

    # -- thread
    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="takeover", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=1.0)

    def _run(self) -> None:
        keys: RawKeyboard | None = None
        try:
            if sys.platform == "win32":
                keys = RawKeyboard(self.key_pressed)
        except OSError as exc:
            print(f"[SuiSheng] Raw keyboard input unavailable: {exc}", flush=True)
        try:
            while not self._stop.is_set():
                try:
                    if keys is not None:
                        keys.pump()
                    self.poll()
                except OSError:
                    pass
                self._stop.wait(POLL_S if self._armed else 0.05)
        finally:
            if keys is not None:
                keys.close()


# --------------------------------------------------------------------------- raw keyboard input
class _RawInputDevice(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]


class _RawInputHeader(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]


class _RawKeyboard(ctypes.Structure):
    _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT), ("Reserved", wintypes.USHORT), ("VKey", wintypes.USHORT),
                ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]


class _RawInput(ctypes.Structure):
    _fields_ = [("header", _RawInputHeader), ("keyboard", _RawKeyboard), ("pad", ctypes.c_byte * 64)]


class RawKeyboard:
    """Physical key presses for one thread, without a hook. Injected keys are filtered out."""

    _numbers = itertools.count(1)

    def __init__(self, on_press: Callable[[int], Any]) -> None:
        self.on_press = on_press
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        lresult = ctypes.c_ssize_t
        proc_t = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WndClass(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", proc_t), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        for name, res, args in (
            ("DefWindowProcW", lresult, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
            ("RegisterClassW", wintypes.ATOM, [ctypes.POINTER(WndClass)]), ("DestroyWindow", wintypes.BOOL, [wintypes.HWND]),
            ("UnregisterClassW", wintypes.BOOL, [wintypes.LPCWSTR, wintypes.HINSTANCE]),
            ("CreateWindowExW", wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]),
            ("RegisterRawInputDevices", wintypes.BOOL, [ctypes.POINTER(_RawInputDevice), wintypes.UINT, wintypes.UINT]),
            ("GetRawInputData", wintypes.UINT, [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(wintypes.UINT), wintypes.UINT]),
            ("PeekMessageW", wintypes.BOOL, [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]),
            ("DispatchMessageW", lresult, [ctypes.POINTER(wintypes.MSG)]),
        ):
            fn = getattr(u, name)
            fn.restype, fn.argtypes = res, args

        self._proc = proc_t(self._on_message)  # keep a reference while the window lives
        # Never the same name twice: Windows would keep calling the function of the first window, which is gone by then.
        self._name = name = f"SuiShengRawKeys{next(self._numbers)}"
        cls = WndClass(lpfnWndProc=self._proc, lpszClassName=name)
        if not u.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd = u.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, wintypes.HWND(-3), None, None, None)
        dev = _RawInputDevice(1, 6, 0x100, self.hwnd)  # keyboard, RIDEV_INPUTSINK: also while in the background
        if not self.hwnd or not u.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
            exc = ctypes.WinError(ctypes.get_last_error())
            self._forget()
            raise exc

    def _on_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0xFF:  # WM_INPUT
            raw, size = _RawInput(), wintypes.UINT(ctypes.sizeof(_RawInput))
            n = self._u.GetRawInputData(wintypes.HANDLE(lparam), 0x10000003, ctypes.byref(raw), ctypes.byref(size), ctypes.sizeof(_RawInputHeader))
            if n not in (0, 0xFFFFFFFF) and raw.header.dwType == 1:
                kb = raw.keyboard
                ours = not raw.header.hDevice or kb.ExtraInformation == INJECTED_TAG & 0xFFFFFFFF
                if not ours and not kb.Flags & 1 and kb.VKey != 0xFF:
                    self.on_press(int(kb.VKey))
        return self._u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def pump(self) -> None:
        msg = wintypes.MSG()
        for _ in range(200):
            if not self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                break
            self._u.DispatchMessageW(ctypes.byref(msg))

    def close(self) -> None:
        dev = _RawInputDevice(1, 6, 0x1, None)  # RIDEV_REMOVE
        self._u.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev))
        self._forget()

    def _forget(self) -> None:
        if self.hwnd:
            self._u.DestroyWindow(self.hwnd)
        self._u.UnregisterClassW(self._name, None)

