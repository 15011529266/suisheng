"""Real windows for the tests in this folder: the test program, a second person at the keyboard, and the real hands and eyes."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"


def build(folder: Path) -> Path:
    exe = folder / "TestForm.exe"
    if not exe.exists():
        out = subprocess.run([str(CSC), "/nologo", "/codepage:65001", "/target:winexe", f"/out:{exe}", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", str(HERE / "TestForm.cs")], capture_output=True)
        assert out.returncode == 0, (out.stdout + out.stderr).decode("utf-8", "replace")
    return exe


def until(what, seconds=10.0, step=0.02):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = what()
        if value.size if hasattr(value, "shape") else value:  # a picture or anything else
            return value
        time.sleep(step)
    raise AssertionError("it did not happen in time")


class Form:
    """One window of the test program in its own process."""

    made = 0

    def __init__(self, folder: Path, mode: str = "form", x: int = 20, y: int = 20, **env: str) -> None:
        Form.made += 1
        self.log = folder / f"{mode}{Form.made}.log"
        self.log.touch()
        self.proc = subprocess.Popen([str(build(folder)), mode, str(self.log), str(x), str(y)], env={**os.environ, **env})
        ready = until(lambda: [e for e in self.events() if e[0] == "ready"], 20)[0]
        self.hwnd = int(ready[2])
        time.sleep(0.3)

    def events(self, *kinds: str) -> list[tuple[str, str, str]]:
        for _ in range(20):
            try:
                rows = self.log.read_text("utf-8").splitlines()
                return [r for r in (tuple(ln.split("\t")) for ln in rows) if len(r) == 3 and (not kinds or r[0] in kinds)]  # type: ignore[misc]
            except PermissionError:
                time.sleep(0.01)
        raise AssertionError("the log cannot be read")

    def text(self, name: str) -> str:
        path = Path(f"{self.log}.{name}.txt")
        for _ in range(20):
            try:
                return path.read_bytes().decode("utf-8") if path.exists() else ""
            except PermissionError:
                time.sleep(0.01)
        return ""

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(5)


class Real:
    """Same shape as `Kit` in test_desk.py, but nothing is simulated."""

    def __init__(self, folder: Path, **settings) -> None:
        from skydive_agent.app.engine import windows_parts
        from skydive_agent.safety.apps import AppRules
        from skydive_agent.safety.privacy import PrivacySettings, Shield

        self.events: list[str] = []
        self.engine = SimpleNamespace(windows=frozenset(), store=SimpleNamespace(folder=folder), curtain=nullcontext, desk_event=lambda k, v: self.events.append(k))
        self.shield = Shield(PrivacySettings(**settings), AppRules())
        parts = windows_parts(self.engine, self.shield)  # type: ignore[arg-type]
        self.desk, self.system, self.board, self.api = parts.desk, parts.system, parts.board, parts.desk.api
        self.pixels = self.desk.pixels
        self.pixels.warm_up()
        for w in (self.desk.locator._reader, self.desk.locator._doer):  # the first time on a computer this takes seconds; the program does it while it starts
            w.call(lambda _u: None, 60)
        self.desk.begin_task()

    def on(self, form: Form):
        assert self.api.activate(form.hwnd), "the window did not come to the front"
        self.desk.attach()
        return self.desk.observe()

    def num(self, name: str) -> int:
        return next(m.id for m in self.desk.obs.marks if m.name == name)

    def do(self, verb: str, name: str | None = None, **args):
        from skydive_agent.types import ActionCommand

        if name is not None:
            args["target"] = self.num(name)
        return self.desk.act(ActionCommand(verb, args, verb))

    def close(self) -> None:
        self.desk.monitor.stop()
        self.desk.end_task()
        self.desk.close()


# ---------------------------------------------------------------------- somebody else at the computer, as another process
def somebody(code: str, *args: object) -> subprocess.Popen:
    """Runs `code` in another process. It has `u` (user32), `api` (Win32), `time` and `args`."""
    head = f"import sys, time, ctypes\nsys.path[:0] = {[str(HERE.parent.parent / 'src')]!r}\nfrom skydive_agent.actions.win32 import *\nctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))\nu, api, args = ctypes.windll.user32, Win32(), sys.argv[1:]\n"
    return subprocess.Popen([sys.executable, "-c", head + code, *map(str, args)])
