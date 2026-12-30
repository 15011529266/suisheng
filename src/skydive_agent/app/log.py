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
    faulthandler.enable(_crash_file)
