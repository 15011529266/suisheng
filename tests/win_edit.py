"""A native multi-line EDIT window in its own process, for input tests on real Windows (also runs under Wine).

`python win_edit.py TITLE [X Y W H]` shows the window until the process is killed.
"""
from __future__ import annotations

import ctypes
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path


def run(title: str, rect: tuple[int, int, int, int], ready) -> None:
    u = ctypes.WinDLL("user32")
    u.CreateWindowExW.restype = wintypes.HWND
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.SetForegroundWindow.argtypes = u.SetFocus.argtypes = [wintypes.HWND]
    hwnd = u.CreateWindowExW(0, "EDIT", title, 0x10CF0000 | 0x4 | 0x40 | 0x1000, *rect, None, None, None, None)
    u.SendMessageW(hwnd, 0xC5, 0, 0)  # EM_SETLIMITTEXT: no limit
    u.SendMessageW(hwnd, 0x0B, 0, 0)  # WM_SETREDRAW off: text drawing is not what is tested here
    u.SendMessageW(hwnd, 0xB1, 0, -1)  # the title doubles as the text; start empty
    u.SendMessageW(hwnd, 0x303, 0, 0)
    u.SetForegroundWindow(hwnd)
    u.SetFocus(hwnd)
    ready(int(hwnd))
    msg = wintypes.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def main() -> None:
    title = sys.argv[1] if len(sys.argv) > 1 else "edit"
    rect = tuple(map(int, sys.argv[2:6])) if len(sys.argv) > 5 else (100, 100, 500, 300)
    run(title, rect, lambda hwnd: print(hwnd, flush=True))


class EditWindow:
    """`thread=True` keeps the window in this process (Wine corrupts memory when text is read across processes)."""

    def __init__(self, api, title: str = "edit", rect: tuple[int, int, int, int] = (100, 100, 500, 300), *, thread: bool = False) -> None:
        self.api, self.proc = api, None
        if thread:
            got: queue.Queue[int] = queue.Queue()
            threading.Thread(target=run, args=(title, rect, got.put), daemon=True).start()
            self.hwnd = got.get(timeout=5)
        else:
            self.proc = subprocess.Popen([sys.executable, str(Path(__file__)), title, *map(str, rect)], stdout=subprocess.PIPE, text=True)
            self.hwnd = int(self.proc.stdout.readline())
        self.focus()

    def focus(self) -> None:
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.api.activate(self.hwnd):
            time.sleep(0.05)

    def text(self) -> str:
        n = self.api.message(self.hwnd, 0x0E) or 0
        buf = ctypes.create_unicode_buffer(n + 2)
        self.api.message(self.hwnd, 0x0D, n + 1, ctypes.cast(buf, ctypes.c_void_p).value)
        return buf.value.replace("\r\n", "\n")

    def wait(self, want: str, timeout: float = 5.0) -> float | None:
        """Milliseconds until the box holds `want`, None when it never does."""
        t = time.perf_counter()
        while time.perf_counter() - t < timeout:
            if self.text() == want:
                return round((time.perf_counter() - t) * 1000, 1)
            time.sleep(0.003)
        return None

    def clear(self) -> None:
        self.api.message(self.hwnd, 0xB1, 0, -1)  # EM_SETSEL all
        self.api.message(self.hwnd, 0x303)  # WM_CLEAR
        assert self.wait("") is not None, self.text()

    def close(self) -> None:
        if self.proc is None:
            self.api.close(self.hwnd)
            return
        self.proc.kill()
        self.proc.wait()


if __name__ == "__main__":
    main()
