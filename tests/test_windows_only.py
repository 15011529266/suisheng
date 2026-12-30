"""Things that only Windows can show, and that need neither a mouse nor a window. They run in programs of their own,
because what goes wrong depends on what a program does first."""
from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="only on Windows")


def fresh(code: str, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-X", "utf8", "-c", code, *map(str, args)], capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_keyboard_watch_can_start_and_stop_many_times():
    """Windows gives the number of a thread that has ended to the next one."""
    got = fresh("""
import gc, threading
from skydive_agent.actions.takeover import RawKeyboard
bad, seen = [], []
def run():
    try:
        seen.append(threading.get_ident())
        k = RawKeyboard(print)
        k.pump()
        k.close()
    except BaseException as exc:
        bad.append(exc)
for _ in range(300):
    t = threading.Thread(target=run); t.start(); t.join(); gc.collect(0)
print(len(seen), bad[:1])
""")
    assert got.returncode == 0 and got.stdout.strip() == "300 []", (got.returncode, got.stdout, got.stderr[-1500:])


def test_a_text_on_offer_is_handed_over_when_it_is_read():
    got = fresh("""
import ctypes, os, subprocess, sys, time
from skydive_agent.actions.clipboard import ClipboardLoan, WinClipboard
board = WinClipboard()
loan = ClipboardLoan(board)
board.put_text("原来的内容")
read = "import tkinter,sys; t=tkinter.Tk(); t.withdraw(); sys.stdout.buffer.write(t.clipboard_get().encode())"
other = lambda: subprocess.run([sys.executable, "-c", read], capture_output=True).stdout.decode()
out = []
for text in ("第一段", "第二段"):
    out += [loan.lend(text), loan.reader, other(), loan.reader is not None and loan.reader != os.getpid()]
out += [loan.give_back(), other(), loan.active]
out += [loan.lend("第三段"), board.put_text("别的内容") > 0, loan.give_back(), other()]
print(out)
""")
    assert got.stdout.strip() == str([True, None, "第一段", True, True, None, "第二段", True, True, "原来的内容", False, True, True, False, "别的内容"]), (got.stdout, got.stderr[-1500:])


def test_every_first_thread_joins_the_same_apartment():
    got = fresh("""
import ctypes, sys, threading
from skydive_agent.actions import com
kinds = []
def run():
    com.join(); com.join()
    import comtypes.client, pythoncom, win32com.client
    kind, how = ctypes.c_int(), ctypes.c_int()
    ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(how))
    kinds.append(kind.value)
for _ in range(3):
    t = threading.Thread(target=run); t.start(); t.join()
print(kinds, hasattr(sys, "coinit_flags"))
""")
    assert got.stdout.strip() == "[1, 1, 1] False", (got.returncode, got.stdout, got.stderr[-1500:])


def test_a_crash_is_written_down_and_nothing_else(tmp_path):
    note = tmp_path / "crash.log"
    code = """
import ctypes, faulthandler, sys
from skydive_agent.app.log import last_words
last_words(open(sys.argv[1], "a", encoding="utf-8"))
try:
    ctypes.windll.kernel32.RaiseException(0x8001010d, 0, 0, None)  # Windows raises this one often and settles it
except OSError:
    print("settled", flush=True)
def the_guilty_one():
    faulthandler._read_null()
if sys.argv[2] == "crash":
    the_guilty_one()
"""
    got = fresh(code, note, "work")
    assert (got.returncode, got.stdout.strip(), note.read_text("utf-8")) == (0, "settled", ""), got.stderr[-1500:]
    got = fresh(code, note, "crash")
    text = note.read_text("utf-8")
    assert got.returncode & 0xFFFFFFFF == 0xC0000005 and "Windows error 0xc0000005" in text and "the_guilty_one" in text and "0x8001010d" not in text, (got.returncode, text)
