"""Borrow the clipboard for a paste and give it back exactly as it was.

Pasted text is kept out of the clipboard history and out of cloud sync. If the current contents
cannot be restored completely, borrowing is refused and the caller types instead.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

T = TypeVar("T")

CF_TEXT, CF_BITMAP, CF_OEMTEXT, CF_DIB, CF_UNICODETEXT, CF_HDROP, CF_LOCALE, CF_DIBV5 = 1, 2, 7, 8, 13, 15, 16, 17
_COPYABLE = {CF_TEXT, CF_OEMTEXT, CF_DIB, CF_UNICODETEXT, CF_HDROP, CF_LOCALE, CF_DIBV5}
_SYNTHESIZED = {CF_BITMAP}  # Windows rebuilds it from CF_DIB
_NAMED_COPYABLE = {
    "html format", "rich text format", "png", "jfif", "gif", "image/png", "image/svg+xml", "csv", "text/html", "text/plain",
    "preferred dropeffect", "filenamew", "filename", "shell idlist array", "uniformresourcelocator", "uniformresourcelocatorw",
    "chromium web custom mime data format", "chromium internal source rfh token", "chromium internal source url",
    "chromium web custom format map", "text/x-moz-url", "text/_moz_htmlcontext", "text/_moz_htmlinfo",
    "vscode-editor-data", "qt/link", "application/x-qt-image",
}
_NAMED_IGNORABLE = {
    "dataobject", "ole private data", "clipboard history item id", "asynciamsflag", "enterprisedataprotectionid",
    "excludeclipboardcontentfrommonitorprocessing", "canincludeinclipboardhistory", "canuploadtocloudclipboard",
}
MAX_SNAPSHOT_BYTES = 48 * 1024 * 1024
_PRIVATE_MARKS = (
    ("ExcludeClipboardContentFromMonitorProcessing", b"\x01\x00\x00\x00"),
    ("CanIncludeInClipboardHistory", b"\x00\x00\x00\x00"),
    ("CanUploadToCloudClipboard", b"\x00\x00\x00\x00"),
)


class ClipboardBusy(OSError):
    pass


@dataclass
class Snapshot:
    items: list[tuple[int, bytes]] = field(default_factory=list)
    restorable: bool = True
    blocker: str = ""


def is_copyable(fmt: int, name: str) -> bool | None:
    """True: copy the bytes. None: safe to leave out. False: cannot be restored."""
    if fmt in _COPYABLE:
        return True
    if fmt in _SYNTHESIZED:
        return None
    low = name.lower()
    if low in _NAMED_COPYABLE:
        return True
    if low in _NAMED_IGNORABLE:
        return None
    return False


class WinClipboard:
    """Raw clipboard access, usable from any thread.

    One thread owns the clipboard window and keeps answering its messages. Otherwise the next program
    that copies something would have to wait for us.

    A text to paste is only announced (`offer`). Windows asks for it when somebody reads it, and that is
    the one sure sign that the keys Ctrl+V have done their work.
    """

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("the Windows clipboard is only available on Windows")
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        U, H = wintypes.UINT, wintypes.HANDLE
        for dll, name, res, args in (
            (u, "OpenClipboard", wintypes.BOOL, [wintypes.HWND]), (u, "CloseClipboard", wintypes.BOOL, []), (u, "EmptyClipboard", wintypes.BOOL, []),
            (u, "EnumClipboardFormats", U, [U]), (u, "GetClipboardData", H, [U]), (u, "SetClipboardData", H, [U, H]),
            (u, "GetClipboardSequenceNumber", wintypes.DWORD, []), (u, "RegisterClipboardFormatW", U, [wintypes.LPCWSTR]),
            (u, "GetClipboardFormatNameW", ctypes.c_int, [U, wintypes.LPWSTR, ctypes.c_int]),
            (u, "CreateWindowExW", wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]),
            (u, "PeekMessageW", wintypes.BOOL, [ctypes.POINTER(wintypes.MSG), wintypes.HWND, U, U, U]),
            (u, "DispatchMessageW", ctypes.c_ssize_t, [ctypes.POINTER(wintypes.MSG)]),
            (u, "DefWindowProcW", ctypes.c_ssize_t, [wintypes.HWND, U, wintypes.WPARAM, wintypes.LPARAM]),
            (u, "SetWindowLongPtrW", ctypes.c_void_p, [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]),
            (u, "GetClipboardOwner", wintypes.HWND, []), (u, "GetOpenClipboardWindow", wintypes.HWND, []),
            (u, "GetWindowThreadProcessId", wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
            (u, "MsgWaitForMultipleObjects", wintypes.DWORD, [wintypes.DWORD, ctypes.POINTER(H), wintypes.BOOL, wintypes.DWORD, wintypes.DWORD]),
            (k, "CreateEventW", H, [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]), (k, "SetEvent", wintypes.BOOL, [H]),
            (k, "GlobalAlloc", wintypes.HGLOBAL, [U, ctypes.c_size_t]), (k, "GlobalLock", wintypes.LPVOID, [wintypes.HGLOBAL]),
            (k, "GlobalUnlock", wintypes.BOOL, [wintypes.HGLOBAL]), (k, "GlobalSize", ctypes.c_size_t, [wintypes.HGLOBAL]), (k, "GlobalFree", wintypes.HGLOBAL, [wintypes.HGLOBAL]),
        ):
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, args
        self._jobs: deque[tuple[Callable[[], Any], Future[Any]]] = deque()
        self._wake = k.CreateEventW(None, False, False, None)
        self._hwnd = 0
        self._late: bytes | None = None  # the text on offer
        self.reader: int | None = None  # number of the program that fetched it, 0: not known, None: nobody so far
        threading.Thread(target=self._serve, name="clipboard", daemon=True).start()

    def _serve(self) -> None:
        self._hwnd = self._u.CreateWindowExW(0, "STATIC", "SuiShengClipboard", 0, 0, 0, 0, 0, wintypes.HWND(-3), None, None, None)
        self._answer = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)(self._message)
        self._u.SetWindowLongPtrW(self._hwnd, -4, ctypes.cast(self._answer, ctypes.c_void_p))  # GWLP_WNDPROC
        handles = (wintypes.HANDLE * 1)(self._wake)
        while True:
            self._u.MsgWaitForMultipleObjects(1, handles, False, 0xFFFFFFFF, 0x4FF)  # QS_ALLINPUT
            self._pump()
            while self._jobs:
                job, future = self._jobs.popleft()
                try:
                    future.set_result(job())
                except BaseException as exc:  # noqa: BLE001 - handed to the caller
                    future.set_exception(exc)

    def _pump(self) -> None:
        msg = wintypes.MSG()
        while self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            self._u.DispatchMessageW(ctypes.byref(msg))

    def _message(self, hwnd: int, msg: int, w: int, l: int) -> int:
        if msg == 0x0305 and w == CF_UNICODETEXT and self._late is not None:  # WM_RENDERFORMAT: somebody reads it now
            pid = wintypes.DWORD()
            if who := self._u.GetOpenClipboardWindow():
                self._u.GetWindowThreadProcessId(who, ctypes.byref(pid))
            self._put(CF_UNICODETEXT, self._late)
            self.reader = pid.value
            return 0
        return self._u.DefWindowProcW(hwnd, msg, w, l)

    def _run(self, job: Callable[[], T]) -> T:
        future: Future[T] = Future()
        self._jobs.append((job, future))
        self._k.SetEvent(self._wake)
        try:
            return future.result(timeout=3.0)
        except TimeoutError as exc:
            raise ClipboardBusy("剪贴板没有响应") from exc

    def _open(self) -> None:
        for wait in (0.002, 0.004, 0.008, 0.016, 0.03, 0.06, 0.12, 0):
            if self._u.OpenClipboard(self._hwnd):
                return
            # Whoever has it open may be waiting for our text, so keep answering.
            self._u.MsgWaitForMultipleObjects(0, None, False, max(1, int(wait * 1000)), 0x40)  # QS_SENDMESSAGE
            self._pump()
        raise ClipboardBusy("剪贴板正被别的程序占用")

    def offer(self, text: str) -> None:
        """Announce a text for one paste. It is handed over when a program asks for it."""
        self._run(lambda: self._offer(encode_text(text)))

    def _offer(self, data: bytes) -> None:
        self._open()
        try:
            self._u.EmptyClipboard()
            self._late, self.reader = data, None
            self._u.SetClipboardData(CF_UNICODETEXT, None)
            self._mark_private()
        finally:
            self._u.CloseClipboard()

    def offered(self) -> bool:
        """False once anything else was copied."""
        return self._late is not None and self._u.GetClipboardOwner() == self._hwnd

    def _mark_private(self) -> None:
        for name, data in _PRIVATE_MARKS:
            self._put(self._u.RegisterClipboardFormatW(name), data)

    def sequence(self) -> int:
        return int(self._u.GetClipboardSequenceNumber())

    def _name(self, fmt: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        return buf.value if fmt >= 0xC000 and self._u.GetClipboardFormatNameW(fmt, buf, 256) else ""

    def _get(self, fmt: int) -> bytes | None:
        h = self._u.GetClipboardData(fmt)
        if not h:
            return None
        size, p = self._k.GlobalSize(h), self._k.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.string_at(p, size)
        finally:
            self._k.GlobalUnlock(h)

    def _put(self, fmt: int, data: bytes) -> bool:
        h = self._k.GlobalAlloc(0x2, max(1, len(data)))
        p = self._k.GlobalLock(h) if h else None
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        self._k.GlobalUnlock(h)
        if self._u.SetClipboardData(fmt, h):
            return True
        self._k.GlobalFree(h)
        return False

    def snapshot(self) -> Snapshot:
        return self._run(self._snapshot)

    def _snapshot(self) -> Snapshot:
        self._open()
        try:
            snap, total, fmt = Snapshot(), 0, 0
            formats: list[int] = []
            while fmt := self._u.EnumClipboardFormats(fmt):
                formats.append(fmt)
            for fmt in formats:
                verdict = is_copyable(fmt, self._name(fmt))
                if verdict is None:
                    continue
                if verdict is False:
                    return Snapshot([], False, self._name(fmt) or f"format {fmt}")
            for fmt in formats:
                if not is_copyable(fmt, self._name(fmt)):
                    continue
                data = self._get(fmt)
                if data is None:
                    return Snapshot([], False, self._name(fmt) or f"format {fmt}")
                total += len(data)
                if total > MAX_SNAPSHOT_BYTES:
                    return Snapshot([], False, "内容太大")
                snap.items.append((fmt, data))
            return snap
        finally:
            self._u.CloseClipboard()

    def put(self, items: list[tuple[int, bytes]], *, private: bool = False) -> int:
        """Replace the clipboard contents. Returns the resulting sequence number."""
        return self._run(lambda: self._replace(items, private))

    def _replace(self, items: list[tuple[int, bytes]], private: bool) -> int:
        self._open()
        try:
            self._u.EmptyClipboard()
            self._late = None
            ok = all([self._put(fmt, data) for fmt, data in items])
            if private:
                self._mark_private()
            if not ok:
                raise ClipboardBusy("写入剪贴板失败")
        finally:
            self._u.CloseClipboard()
        return self.sequence()

    def put_text(self, text: str, *, private: bool = False) -> int:
        return self.put([(CF_UNICODETEXT, encode_text(text))], private=private)

    def _read_text(self) -> bytes | None:
        self._open()
        try:
            return self._get(CF_UNICODETEXT)
        finally:
            self._u.CloseClipboard()

    def is_private(self) -> bool:
        """Did the program that filled the clipboard (a password manager, for example) ask others not to look?"""
        def marked(name: str) -> bool:
            return bool(self._u.IsClipboardFormatAvailable(self._u.RegisterClipboardFormatW(name)))

        return self._run(lambda: marked("ExcludeClipboardContentFromMonitorProcessing") or marked("Clipboard Viewer Ignore"))

    def get_text(self) -> str:
        data = self._run(self._read_text)
        return (data or b"").decode("utf-16-le", "surrogatepass").split("\0", 1)[0].replace("\r\n", "\n")


def encode_text(text: str) -> bytes:
    crlf = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    return (crlf + "\0").encode("utf-16-le", "surrogatepass")


class ClipboardLoan:
    """Holds the user's clipboard while text is pasted; `give_back` restores it.

    Restoring is skipped when the user copied something new in the meantime.
    """

    def __init__(self, board: WinClipboard) -> None:
        self.board = board
        self._saved: Snapshot | None = None
        self._lock = threading.RLock()

    @property
    def active(self) -> bool:
        return self._saved is not None

    @property
    def reader(self) -> int | None:
        """The program that fetched the text: its number, 0 when that is not known, None as long as nobody did."""
        return self.board.reader if self.board.offered() else 0

    def lend(self, text: str) -> bool:
        """Put `text` on the clipboard. False when the present contents could not be restored later."""
        with self._lock:
            if self._saved is None or not self.board.offered():
                try:
                    snap = self.board.snapshot()
                except ClipboardBusy:
                    return False
                if not snap.restorable:
                    return False
                self._saved = snap
            try:
                self.board.offer(text)
            except ClipboardBusy:
                self.give_back()
                return False
            return True

    def give_back(self) -> bool:
        with self._lock:
            snap, self._saved = self._saved, None
            if snap is None or not self.board.offered():
                return False
            for _ in range(3):
                try:
                    self.board.put(snap.items, private=True)
                    return True
                except ClipboardBusy:
                    time.sleep(0.05)
            return False
