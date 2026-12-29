"""Windows services behind the shortcuts: sound, brightness, programs, folders, recycle bin, processes.

Everything with an effect outside this program is a method of `WinSys`, so tests can replace it. The
methods block; they run in one worker thread that owns the COM objects.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FOLDER_IDS = {
    "桌面": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "下载": "374DE290-123F-4565-9164-39C4925E467B", "文档": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "图片": "33E28130-4E1E-4676-835A-98395C3BC3BB", "音乐": "4BD8D571-6D19-48D3-BE97-422220080E43", "视频": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "截图": "B7BEDE81-DF94-4682-A7D8-57A52620B86F",
}
_FALLBACK = {"桌面": "Desktop", "下载": "Downloads", "文档": "Documents", "图片": "Pictures", "音乐": "Music", "视频": "Videos", "截图": "Pictures/Screenshots"}
SHELL_PLACES = {"回收站": "shell:RecycleBinFolder", "此电脑": "shell:MyComputerFolder"}
# Ending one of these takes the whole system down, or us.
PROTECTED = frozenset({
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe",
    "explorer.exe", "ctfmon.exe", "logonui.exe", "msmpeng.exe", "securityhealthservice.exe", "searchhost.exe", "startmenuexperiencehost.exe", "suisheng.exe",
})
NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class StartApp:
    """An entry of the start menu. `target` is what Windows needs to start it."""

    name: str
    target: str


@dataclass(frozen=True)
class Proc:
    pid: int
    exe: str
    memory_mb: int = 0


class WinSys:
    def __init__(self) -> None:
        self._mine = threading.local()  # COM objects must stay in the thread that made them

    # ------------------------------------------------------------------ COM
    @staticmethod
    def _com() -> None:
        import comtypes

        try:
            comtypes.CoInitializeEx()
        except OSError:
            pass  # this thread already has another kind of apartment

    def shell(self) -> Any:
        if getattr(self._mine, "shell", None) is None:
            self._com()
            import comtypes.client

            # Late bound on purpose: generated type libraries would have to be written to disk.
            self._mine.shell = comtypes.client.CreateObject("Shell.Application", dynamic=True)
        return self._mine.shell

    # ------------------------------------------------------------------ sound and light
    def _volume(self) -> Any:
        """The current default output; looked up every time because headphones come and go."""
        self._com()
        from pycaw.pycaw import AudioUtilities

        return AudioUtilities.GetSpeakers().EndpointVolume

    def get_volume(self) -> int:
        return round(self._volume().GetMasterVolumeLevelScalar() * 100)

    def set_volume(self, percent: int) -> int:
        v = self._volume()
        v.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100, None)
        if percent > 0 and v.GetMute():
            v.SetMute(0, None)
        return round(v.GetMasterVolumeLevelScalar() * 100)

    def set_mute(self, on: bool) -> bool:
        v = self._volume()
        v.SetMute(1 if on else 0, None)
        return bool(v.GetMute())

    def get_brightness(self) -> int:
        self._com()
        import screen_brightness_control as sbc

        levels = [v for v in sbc.get_brightness() if v is not None]
        if not levels:
            raise OSError("这台显示器不支持调亮度")
        return int(levels[0])

    def set_brightness(self, percent: int) -> int:
        self._com()
        import screen_brightness_control as sbc

        try:
            sbc.set_brightness(max(1, min(100, percent)))  # 0 may switch the panel off
        except Exception as exc:  # noqa: BLE001 - the library has many error types
            raise OSError("这台显示器不支持调亮度") from exc
        return self.get_brightness()

    def show_desktop(self) -> None:
        self.shell().MinimizeAll()  # Win+D would bring the windows back when the desktop is already visible

    def lock(self) -> None:
        if not ctypes.windll.user32.LockWorkStation():  # type: ignore[attr-defined]
            raise ctypes.WinError()  # type: ignore[attr-defined]

    # ------------------------------------------------------------------ starting things
    def start(self, target: str) -> None:
        """Hand something to the Windows shell. Callers only pass entries of the start menu, checked addresses and checked files."""
        self._com()
        os.startfile(target)  # type: ignore[attr-defined]

    def reveal(self, path: str) -> None:
        """Open the folder and select the file."""
        subprocess.Popen(f'explorer.exe /select,"{path}"')

    def start_menu(self) -> list[StartApp]:
        """Every program of the start menu, desktop programs as well as Store apps."""
        out: list[StartApp] = []
        try:
            items = self.shell().NameSpace("shell:AppsFolder").Items()
            for i in range(items.Count):
                it = items.Item(i)
                name, target = str(it.Name or "").strip(), str(it.Path or "").strip()
                if name and target:
                    out.append(StartApp(name, target if target.lower().startswith(("http:", "https:")) else f"shell:AppsFolder\\{target}"))
        except Exception as exc:  # noqa: BLE001 - fall back to the shortcuts on disk
            print(f"[SuiSheng] Start menu list unavailable: {type(exc).__name__}", flush=True)
        return out or list(self._shortcuts())

    def default_browser(self) -> str:
        """Name of the program that opens web links."""
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:  # type: ignore[attr-defined]
                prog = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()  # type: ignore[attr-defined]
        except (ImportError, OSError):
            prog = ""
        return next((n for key, n in (("chrome", "Google Chrome"), ("firefox", "Firefox"), ("360", "360安全浏览器"), ("qqbrowser", "QQ浏览器")) if key in prog), "Microsoft Edge")

    @staticmethod
    def _shortcuts() -> Iterable[StartApp]:
        for base in (os.environ.get("APPDATA"), os.environ.get("PROGRAMDATA")):
            root = Path(base or "") / "Microsoft/Windows/Start Menu/Programs"
            if base and root.is_dir():
                yield from (StartApp(p.stem, str(p)) for p in root.rglob("*.lnk"))
        for base in (os.environ.get("USERPROFILE"), os.environ.get("PUBLIC")):
            desk = Path(base or "") / "Desktop"
            if base and desk.is_dir():
                yield from (StartApp(p.stem, str(p)) for p in desk.glob("*.lnk"))

    # ------------------------------------------------------------------ folders and files
    def folder(self, name: str) -> Path | None:
        """Real place of a personal folder, wherever OneDrive or the user moved it."""
        guid = FOLDER_IDS.get(name)
        if guid is None:
            return None
        if sys.platform != "win32":
            return Path.home() / _FALLBACK[name]
        buf = ctypes.c_wchar_p()
        raw = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(raw), 0, None, ctypes.byref(buf))
        path = Path(buf.value) if hr == 0 and buf.value else None
        ole32.CoTaskMemFree(ctypes.cast(buf, ctypes.c_void_p))
        return path or Path.home() / _FALLBACK[name]

    def recycle(self, paths: list[Path]) -> None:
        """Move files to the recycle bin; refuses drives that have none."""
        for drive in {p.drive for p in paths}:
            if ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") != 3:  # type: ignore[attr-defined]
                raise OSError(f"{drive or '这个位置'} 没有回收站，删除后找不回来，所以没有删")

        class FileOp(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort),
                        ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

        names = ctypes.create_unicode_buffer("\0".join(str(p) for p in paths) + "\0\0")
        # DELETE; ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI | WANTNUKEWARNING (Windows asks when something does not fit into the bin)
        op = FileOp(None, 3, ctypes.cast(names, ctypes.c_void_p), None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, False, None, None)
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
        if res != 0 or op.fAnyOperationsAborted:
            raise OSError("有文件没有删成，可能正被别的软件打开")

    def unrecycle(self, paths: list[Path]) -> list[Path]:
        """Bring files back from the recycle bin. Returns the ones that are there again."""
        wanted = {str(p).lower() for p in paths}
        bin_ = self.shell().NameSpace(10)
        items = bin_.Items()
        for it in [items.Item(i) for i in range(items.Count)]:
            home = str(bin_.GetDetailsOf(it, 1) or "").strip()  # column 1: original location
            names = {f"{home}\\{it.Name}".lower(), f"{home}\\{it.Name}{Path(str(it.Path)).suffix}".lower()}  # the name may lack its extension
            if names & wanted:
                it.InvokeVerb("undelete")
        end = time.monotonic() + 3
        while time.monotonic() < end and not all(p.exists() for p in paths):
            _pump()
            time.sleep(0.03)
        return [p for p in paths if p.exists()]

    # ------------------------------------------------------------------ processes
    def processes(self) -> list[Proc]:
        import psutil

        out = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            mem = p.info.get("memory_info")
            out.append(Proc(p.info["pid"], p.info.get("name") or "", int((mem.rss if mem else 0) / 1048576)))
        return out

    def kill(self, pid: int) -> None:
        import psutil

        try:
            psutil.Process(pid).terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied as exc:
            raise OSError("没有权限结束这个程序") from exc

    # ------------------------------------------------------------------ screen
    def work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        """The monitor at a point, without the taskbar."""

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        u = ctypes.WinDLL("user32")
        u.MonitorFromPoint.restype, u.MonitorFromPoint.argtypes = wintypes.HMONITOR, [wintypes.POINT, wintypes.DWORD]
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        if not u.GetMonitorInfoW(u.MonitorFromPoint(wintypes.POINT(x, y), 2), ctypes.byref(info)):
            raise ctypes.WinError()  # type: ignore[attr-defined]
        r = info.rcWork
        return r.left, r.top, r.right, r.bottom


def _pump() -> None:
    """Let COM objects of this thread do their work."""
    msg, u = wintypes.MSG(), ctypes.windll.user32  # type: ignore[attr-defined]
    while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))
