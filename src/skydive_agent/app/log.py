"""The log file: everything the program prints, without card numbers and without keys."""
from __future__ import annotations

import faulthandler
import io
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..safety.privacy import find_numbers

_KEYS = re.compile(r"\b(?:sk|ak|pk|key|Bearer)[-_ ][A-Za-z0-9_\-.]{12,}|\b[A-Za-z0-9_\-]{40,}\b")
_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def clean(line: str) -> str:
    for a, b, kind in reversed(find_numbers(line)):
        line = f"{line[:a]}[{kind}]{line[b:]}"
    return _MAIL.sub("[邮箱]", _KEYS.sub("[key]", line))


class LogFile(io.TextIOBase):
    """Takes the place of stdout and stderr. Two files at most, the older one ends in `.1`."""

    def __init__(self, path: Path, *, limit: int = 1_500_000) -> None:
        self.path, self.limit = path, limit
        self._lock = threading.Lock()
        self._line = ""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8", errors="replace")

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            self._line += text
            *done, self._line = self._line.split("\n")
            if done:
                stamp = time.strftime("%m-%d %H:%M:%S")
                self._file.write("".join(f"{stamp} {clean(ln)}\n" for ln in done if ln.strip()))
                self._file.flush()
                if self._file.tell() > self.limit:
                    self._turn_over()
        return len(text)

    def _turn_over(self) -> None:
        self._file.close()
        try:
            os.replace(self.path, self.path.with_suffix(self.path.suffix + ".1"))
        except OSError:
            pass
        self._file = self.path.open("a", encoding="utf-8", errors="replace")

    def flush(self) -> None:
        pass


def start(folder: Path) -> Path:
    """From now on everything printed goes to the log. Returns its path."""
    path = folder / "logs" / "suisheng.log"
    try:
        sys.stdout = sys.stderr = LogFile(path)
        _watch(path.with_name("crash.log"))
    except OSError:
        pass  # without a log the program still works
    return path


_crash_file: io.TextIOWrapper | None = None


def _watch(path: Path) -> None:
    """If a library brings the whole program down, this file says where it happened."""
    global _crash_file
    if path.exists() and path.stat().st_size > 200_000:
        path.unlink()
    _crash_file = path.open("a", encoding="utf-8")
    last_words(_crash_file)


_filter: Any = None


def last_words(file: Any) -> None:
    """Writes down what every thread was doing when the program is about to be ended by an error outside Python."""
    global _filter
    if sys.platform != "win32":
        faulthandler.enable(file)
        return
    # `faulthandler.enable` also writes a page for every error that Windows raises and settles by itself.
    # Reading the controls of a window causes several of those a second.
    import ctypes

    class Record(ctypes.Structure):
        _fields_ = [("code", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("next", ctypes.c_void_p), ("address", ctypes.c_void_p)]

    class Pointers(ctypes.Structure):
        _fields_ = [("record", ctypes.POINTER(Record)), ("context", ctypes.c_void_p)]

    kind = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.POINTER(Pointers))

    def tell(info: Any) -> int:
        try:
            r = info.contents.record.contents
            file.write(f"\n{time.strftime('%m-%d %H:%M:%S')} Windows error 0x{r.code:08x} at 0x{r.address or 0:x}\n")
            file.flush()
            faulthandler.dump_traceback(file)
        except Exception:  # noqa: BLE001, S110 - the program ends anyway
            pass
        return 0  # go on: Windows ends the program, and its starter opens it again

    _filter = kind(tell)
    set_filter = ctypes.windll.kernel32.SetUnhandledExceptionFilter
    set_filter.restype, set_filter.argtypes = ctypes.c_void_p, [kind]
    set_filter(_filter)
