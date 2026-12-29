"""Runs one PowerShell command that the user has approved. No window, no administrator rights, with a time limit."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..safety.commands import forbidden

LIMIT = 4000
_SECRET_ENV = re.compile(r"key|token|secret|passw|credential", re.I)


def clip_output(text: str, limit: int = LIMIT) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\r\n", "\n").replace("\0", "")).strip()
    return text if len(text) <= limit else f"{text[: limit * 2 // 3]}\n……中间省略 {len(text) - limit} 字……\n{text[-limit // 3:]}"


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("oem" if sys.platform == "win32" else "gb18030", "replace")


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        import psutil

        for child in psutil.Process(proc.pid).children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except Exception:  # noqa: BLE001 - the process may be gone already
        pass
    proc.kill()


def argv(command: str) -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh", "-c", command]  # only used by the tests
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
    return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; {command}"]


def run(command: str, *, timeout_s: float = 60.0, cancelled: Callable[[], bool] = lambda: False) -> tuple[bool, str]:
    """(success, output). Stops the command and everything it started on timeout or when the user says stop."""
    if reason := forbidden(command):
        return False, f"这条命令{reason}，软件不会执行"
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    proc = subprocess.Popen(argv(command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=Path.home(), env=env,
                            creationflags=0x08000000 if sys.platform == "win32" else 0)
    chunks: list[bytes] = []

    def read() -> None:
        assert proc.stdout is not None
        size = 0
        while chunk := proc.stdout.read1(65536):  # type: ignore[attr-defined]
            if size < 2_000_000:
                chunks.append(chunk)
            size += len(chunk)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    end, why = time.monotonic() + timeout_s, ""
    while proc.poll() is None:
        if cancelled():
            why = "已停下"
        elif time.monotonic() > end:
            why = f"超过 {timeout_s:.0f} 秒还没有结束，已停止"
        if why:
            _kill_tree(proc)
            break
        time.sleep(0.02)
    reader.join(timeout=1.0)
    text = clip_output(_decode(b"".join(chunks)))
    if why:
        return False, why + (f"。已有的输出：\n{text}" if text else "")
    if proc.returncode:
        return False, f"命令出错（代码 {proc.returncode}）：\n{text}" if text else f"命令出错，代码 {proc.returncode}"
    return True, text or "命令已执行，没有输出"
