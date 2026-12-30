"""The global key that starts listening: tap to switch, hold to talk.

`RegisterHotKey` comes before the input method, so Ctrl+Space does not switch the Chinese IME. The
key is watched only while it is down; there is no hook in the way of other programs.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

_ALT, _CTRL, _SHIFT, _NO_REPEAT = 1, 2, 4, 0x4000
_WM_HOTKEY, _WM_QUIT, _WM_CHANGE = 0x312, 0x12, 0x8001
COMBOS = {"ctrl+space": (_CTRL, 0x20), "alt+space": (_ALT, 0x20), "ctrl+alt+space": (_CTRL | _ALT, 0x20), "ctrl+shift+space": (_CTRL | _SHIFT, 0x20), "f9": (0, 0x78)}


class Hotkey:
    def __init__(self, pressed: Callable[[], None], released: Callable[[float], None]) -> None:
        self._pressed, self._released = pressed, released
        self._want = ""
        self._ok = False
        self._answer = threading.Event()
        self._tid = 0
        self._thread: threading.Thread | None = None

    def set(self, combo: str) -> bool:
        """Use this combination from now on. False when another program already has it."""
        if sys.platform != "win32":
            return False
        self._want = combo
        self._answer.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="hotkey", daemon=True)
            self._thread.start()
        else:
            ctypes.windll.user32.PostThreadMessageW(self._tid, _WM_CHANGE, 0, 0)
        return self._answer.wait(2) and self._ok

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            ctypes.windll.user32.PostThreadMessageW(self._tid, _WM_QUIT, 0, 0)
            self._thread.join(timeout=1)

    def _run(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetAsyncKeyState.restype = ctypes.c_short
        msg = wintypes.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # makes the message queue, so posts are not lost
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        vk = self._register(u)
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == _WM_CHANGE:
                    u.UnregisterHotKey(None, 1)
                    vk = self._register(u)
                elif msg.message == _WM_HOTKEY:
                    start = time.monotonic()
                    self._pressed()
                    while u.GetAsyncKeyState(vk) & 0x8000:
                        time.sleep(0.01)
                    self._released(time.monotonic() - start)
        finally:
            u.UnregisterHotKey(None, 1)

    def _register(self, u: ctypes.WinDLL) -> int:
        mods, vk = COMBOS.get(self._want, COMBOS["ctrl+space"])
        self._ok = bool(u.RegisterHotKey(None, 1, mods | _NO_REPEAT, vk))
        self._answer.set()
        return vk
