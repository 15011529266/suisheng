"""Joining COM, through which Windows and Office let other programs use them."""
from __future__ import annotations

import contextlib
import ctypes
import sys
import threading

_first = threading.Lock()
_here = threading.local()


def join() -> None:
    """Every thread of this program that uses COM calls this before anything else.

    The first import of comtypes or pythoncom joins the thread in which it happens to take place, and unless
    `sys.coinit_flags` says otherwise as the only thread of its apartment. Such a thread has to serve messages all
    the time, cannot wait for the text recognition of Windows, and cannot change its mind afterwards. The threads
    of this program wait in queues, so they all share one apartment.
    """
    if sys.platform != "win32" or getattr(_here, "joined", False):
        return
    with _first:
        missing = object()
        before = getattr(sys, "coinit_flags", missing)
        sys.coinit_flags = 0  # type: ignore[attr-defined]
        try:
            for name in ("comtypes", "pythoncom"):
                with contextlib.suppress(ImportError):  # whoever needs it says so
                    __import__(name)
        finally:
            if before is missing:
                del sys.coinit_flags  # type: ignore[attr-defined]
            else:
                sys.coinit_flags = before  # type: ignore[attr-defined]
    ctypes.windll.ole32.CoInitializeEx(None, 0)  # type: ignore[attr-defined]
    _here.joined = True
