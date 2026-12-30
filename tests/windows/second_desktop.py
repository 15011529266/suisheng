"""Can the AI have a desktop of its own? A trial, not part of the program.

Opens a Windows "child session" (a second desktop of the same user with its own mouse and keyboard), runs the
real desktop tests of this folder inside it and watches whether the first desktop stays untouched meanwhile.

    python tests/windows/second_desktop.py             only looks whether it could work here, changes nothing
    python tests/windows/second_desktop.py --run       the trial; child sessions must be switched on
    python tests/windows/second_desktop.py --run --enable
                                                       switches them on first. This is a setting of the whole
                                                       computer and may need administrator rights
    python tests/windows/second_desktop.py --disable   switches them off again

The result is printed and written to dist/real/second_desktop.json. SUISHENG_PROBE_PASSWORD holds the
password of this user where Windows cannot sign in by itself (used by the test machine).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "dist" / "real"
NONE = 0xFFFFFFFF
RDP = ("{A0C63C30-F08D-4AB4-907C-34905D770C7D}", "{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}", "{A3BC03A0-041D-42E3-AD22-882B7865C9C5}")  # newest first

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
k32.OpenProcess.restype = k32.GetModuleHandleW.restype = wintypes.HANDLE
u32.CreateWindowExW.restype = u32.GetForegroundWindow.restype = wintypes.HWND
u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]


class ProcessInfo(ctypes.Structure):  # WTS_PROCESS_INFOW
    _fields_ = [("session", wintypes.DWORD), ("pid", wintypes.DWORD), ("name", wintypes.LPWSTR), ("sid", wintypes.LPVOID)]


class StartupInfoEx(ctypes.Structure):
    class StartupInfo(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("a", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR), ("n", wintypes.DWORD * 7), ("flags", wintypes.DWORD), ("show", wintypes.WORD),
                    ("cb2", wintypes.WORD), ("r", wintypes.LPVOID), ("h", wintypes.HANDLE * 3)]

    _fields_ = [("info", StartupInfo), ("attributes", wintypes.LPVOID)]


class Started(ctypes.Structure):  # PROCESS_INFORMATION
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


def failed(what: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{what}: {ctypes.FormatError(code).strip()} ({code})")


# ---------------------------------------------------------------------- what Windows says
def switched_on() -> bool:
    on = wintypes.BOOL()
    if not wts.WTSIsChildSessionsEnabled(ctypes.byref(on)):
        raise failed("WTSIsChildSessionsEnabled")
    return bool(on)


def switch(on: bool) -> None:
    if not wts.WTSEnableChildSessions(on):
        raise failed("WTSEnableChildSessions")


def child() -> int:
    """The session number of the second desktop, 0 without one."""
    number = wintypes.ULONG(NONE)
    return number.value if wts.WTSGetChildSessionId(ctypes.byref(number)) and number.value != NONE else 0


def programs(session: int) -> dict[str, int]:
    rows, count = ctypes.POINTER(ProcessInfo)(), wintypes.DWORD()
    if not wts.WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(rows), ctypes.byref(count)):
        raise failed("WTSEnumerateProcesses")
    try:
        return {(rows[i].name or "").lower(): rows[i].pid for i in range(count.value) if rows[i].session == session}
    finally:
        wts.WTSFreeMemory(rows)


def facts() -> dict[str, Any]:
    import winreg

    def value(path: str, name: str) -> Any:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    mine = wintypes.DWORD()
    k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(mine))
    try:
        on: Any = switched_on()
    except (OSError, AttributeError) as exc:
        on = str(exc)
    return {
        "edition": value(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "EditionID"), "build": sys.getwindowsversion().build,
        "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()), "session": mine.value, "child_sessions_on": on,
        "remote_desktop_off": value(r"SYSTEM\CurrentControlSet\Control\Terminal Server", "fDenyTSConnections"),
        "control": (Path(os.environ["WINDIR"]) / "System32" / "mstscax.dll").exists(),
    }


# ---------------------------------------------------------------------- the window that holds the second desktop
class Holder:
    def __init__(self, width: int = 1280, height: int = 800) -> None:
        import comtypes
        import comtypes.client.dynamic
        from comtypes.automation import VARIANT, IDispatch

        class Extended(comtypes.IUnknown):  # IMsRdpExtendedSettings
            _iid_ = comtypes.GUID("{302D8188-0052-4807-806A-362B628F9AC5}")
            _methods_ = [comtypes.STDMETHOD(comtypes.HRESULT, "put", [comtypes.BSTR, ctypes.POINTER(VARIANT)]), comtypes.STDMETHOD(comtypes.HRESULT, "get", [comtypes.BSTR, ctypes.POINTER(VARIANT)])]

        atl = ctypes.WinDLL("atl")
        atl.AtlAxGetControl.argtypes = [wintypes.HWND, ctypes.POINTER(ctypes.POINTER(comtypes.IUnknown))]
        if not atl.AtlAxWinInit():
            raise RuntimeError("AtlAxWinInit")
        ctypes.windll.ole32.OleInitialize(None)
        here, unknown = k32.GetModuleHandleW(None), ctypes.POINTER(comtypes.IUnknown)()
        for clsid in RDP:
            # WS_EX_NOACTIVATE, WS_POPUP | WS_VISIBLE: shown, but it never takes the keyboard.
            self.hwnd = u32.CreateWindowExW(0x08000000, "AtlAxWin", clsid, 0x90000000, 40, 40, width, height, None, None, here, None)
            if self.hwnd and atl.AtlAxGetControl(self.hwnd, ctypes.byref(unknown)) == 0 and unknown:
                break
            if self.hwnd:
                u32.DestroyWindow(self.hwnd)
        else:
            raise RuntimeError("the remote desktop control is not there")
        yes = VARIANT(True)
        unknown.QueryInterface(Extended).put("ConnectToChildSession", ctypes.byref(yes))
        self.rdp = rdp = comtypes.client.dynamic.Dispatch(unknown.QueryInterface(IDispatch))
        rdp.Server, rdp.UserName, rdp.DesktopWidth, rdp.DesktopHeight = "localhost", os.environ.get("USERNAME", ""), width, height
        more = rdp.AdvancedSettings9
        more.EnableCredSspSupport, more.AuthenticationLevel = True, 0  # to this same computer: there is nobody in between
        if password := os.environ.get("SUISHENG_PROBE_PASSWORD"):
            more.ClearTextPassword = password
        rdp.Connect()

    def pump(self, seconds: float = 0.01) -> None:
        msg, end = wintypes.MSG(), time.monotonic() + seconds
        while True:
            while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
            if time.monotonic() >= end:
                return
            time.sleep(0.002)

    def close(self) -> None:
        if number := child():
            wts.WTSLogoffSession(None, number, False)
            self.pump(2)
        u32.DestroyWindow(self.hwnd)


def start_inside(session: int, line: str, folder: Path) -> Started:
    """A program on the second desktop: as a child of the Explorer that runs there, with nothing but the rights of this user."""
    there = programs(session)
    explorer = k32.OpenProcess(0x0080, False, there["explorer.exe"])  # PROCESS_CREATE_PROCESS
    if not explorer:
        raise failed("OpenProcess")
    explorer = wintypes.HANDLE(explorer)
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    room = ctypes.create_string_buffer(size.value)
    si, pi = StartupInfoEx(), Started()
    si.info.cb, si.attributes = ctypes.sizeof(si), ctypes.addressof(room)
    k32.UpdateProcThreadAttribute.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID, ctypes.c_size_t, wintypes.LPVOID, wintypes.LPVOID]
    if not k32.InitializeProcThreadAttributeList(room, 1, 0, ctypes.byref(size)) or not k32.UpdateProcThreadAttribute(room, 0, 0x00020000, ctypes.byref(explorer), ctypes.sizeof(explorer), None, None):
        raise failed("PROC_THREAD_ATTRIBUTE_PARENT_PROCESS")
    # EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW
    if not k32.CreateProcessW(None, ctypes.create_unicode_buffer(line), None, None, False, 0x00080000 | 0x08000000, None, str(folder), ctypes.byref(si), ctypes.byref(pi)):
        raise failed("CreateProcess")
    k32.CloseHandle(explorer)
    return pi


# ---------------------------------------------------------------------- the trial
def trial(tests: str, patience: float) -> dict[str, Any]:
    OUT.mkdir(parents=True, exist_ok=True)
    found: dict[str, Any] = {}
    begun, point, front = time.monotonic(), wintypes.POINT(), u32.GetForegroundWindow()
    u32.GetCursorPos(ctypes.byref(point))
    before = point.x, point.y
    holder = Holder()
    try:
        while not ((number := child()) and "explorer.exe" in programs(number)):
            holder.pump(0.05)
            if time.monotonic() - begun > patience:
                raise RuntimeError(f"no second desktop after {patience:.0f} s, connected={holder.rdp.Connected}, session={number}. Windows is probably asking for the password")
        found["ready_after_s"], found["second_session"] = round(time.monotonic() - begun, 1), number
        holder.pump(3)  # the desktop builds itself up
        log = OUT / "second_desktop.txt"
        os.environ["SUISHENG_REAL"] = "1"
        inside = subprocess.list2cmdline([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", tests])
        run = start_inside(number, f'cmd.exe /d /c "{inside} > "{log}" 2>&1"', ROOT)
        where = wintypes.DWORD()
        k32.ProcessIdToSessionId(run.pid, ctypes.byref(where))
        found["runs_in_session"] = where.value
        moved, fronts, longest, code = set(), set(), 0.0, wintypes.DWORD(259)
        while code.value == 259 and time.monotonic() - begun < patience * 8:  # STILL_ACTIVE
            tick = time.monotonic()
            holder.pump(0.01)
            longest = max(longest, time.monotonic() - tick)
            u32.GetCursorPos(ctypes.byref(point))
            if (point.x, point.y) != before:
                moved.add((point.x, point.y))
            if (now := u32.GetForegroundWindow()) != front:
                fronts.add(now)
            k32.GetExitCodeProcess(wintypes.HANDLE(run.process), ctypes.byref(code))
        found |= {"tests_exit_code": code.value, "tests": log.read_text("utf-8", "replace").splitlines()[-25:] if log.exists() else [], "first_desktop_mouse_moved": len(moved),
                  "first_desktop_other_windows_in_front": len(fronts), "longest_pause_ms": round(longest * 1000)}
    finally:
        holder.close()
    found["works"] = found["tests_exit_code"] == 0 and found["runs_in_session"] == number and not moved and not fronts
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--enable", action="store_true")
    ap.add_argument("--disable", action="store_true")
    ap.add_argument("--tests", default="tests/windows/test_real_desktop.py")
    ap.add_argument("--patience", type=float, default=60, help="seconds to wait for the second desktop")
    a = ap.parse_args()
    if a.disable:
        switch(False)
    found = facts()
    try:
        if a.run:
            if a.enable and found["child_sessions_on"] is False:
                switch(True)
                found["child_sessions_on"] = switched_on()
            found |= trial(a.tests, a.patience)
    except Exception as exc:  # noqa: BLE001 - the reason is the result
        found |= {"works": False, "reason": f"{type(exc).__name__}: {exc}"}
    text = json.dumps(found, ensure_ascii=False, indent=1)
    print(text)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "second_desktop.json").write_text(text, "utf-8")
    return 0 if not a.run or found.get("works") else 1


if __name__ == "__main__":
    sys.exit(main())
