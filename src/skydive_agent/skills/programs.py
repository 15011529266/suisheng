"""Installed programs and open windows by the names people say."""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..actions.desk import APP_NAMES, app_name
from ..actions.marks import norm_name
from ..actions.win32 import WindowInfo
from ..safety.apps import BROWSER_EXES
from .sound import alike
from .winsys import StartApp, WinSys

# Names for one program, and the files it runs as.
GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("微信", "wechat", "weixin", "vx"), ("weixin.exe", "wechat.exe")), (("QQ", "腾讯QQ", "qq聊天"), ("qq.exe",)), (("企业微信", "企微", "wecom", "wxwork"), ("wxwork.exe",)),
    (("钉钉", "dingtalk"), ("dingtalk.exe",)), (("飞书", "feishu", "lark"), ("feishu.exe", "lark.exe")), (("腾讯会议", "tencent meeting", "voov meeting"), ("wemeetapp.exe",)),
    (("网易云音乐", "网易云", "netease cloud music", "cloudmusic"), ("cloudmusic.exe",)), (("QQ音乐", "qqmusic"), ("qqmusic.exe",)), (("酷狗音乐", "酷狗"), ("kugou.exe",)),
    (("Google Chrome", "chrome", "谷歌浏览器", "谷歌", "chrome浏览器"), ("chrome.exe",)), (("Microsoft Edge", "edge", "edge浏览器", "微软浏览器"), ("msedge.exe",)),
    (("Firefox", "火狐", "火狐浏览器"), ("firefox.exe",)), (("360安全浏览器", "360浏览器"), ("360se.exe",)), (("360极速浏览器", "360极速浏览器x"), ("360chrome.exe", "360chromex.exe")), (("QQ浏览器",), ("qqbrowser.exe",)),
    (("Word", "microsoft word", "word文档"), ("winword.exe",)), (("Excel", "microsoft excel", "excel表格"), ("excel.exe",)), (("PowerPoint", "microsoft powerpoint", "ppt", "幻灯片"), ("powerpnt.exe",)),
    (("Outlook", "microsoft outlook", "outlook (classic)"), ("outlook.exe", "olk.exe")), (("OneNote",), ("onenote.exe",)), (("WPS Office", "wps"), ("wps.exe", "wpsoffice.exe")), (("WPS 表格",), ("et.exe",)), (("WPS 演示",), ("wpp.exe",)),
    (("记事本", "notepad"), ("notepad.exe",)), (("计算器", "calculator"), ("calculatorapp.exe", "calc.exe")), (("画图", "paint", "画板"), ("mspaint.exe",)),
    (("文件资源管理器", "资源管理器", "文件管理器", "file explorer", "explorer"), ("explorer.exe",)), (("任务管理器", "task manager"), ("taskmgr.exe",)), (("控制面板", "control panel"), ("control.exe",)),
    (("设置", "系统设置", "windows设置", "settings", "电脑设置"), ("systemsettings.exe",)), (("命令提示符", "命令行", "cmd", "command prompt"), ("cmd.exe",)), (("终端", "windows terminal", "terminal"), ("windowsterminal.exe",)),
    (("Windows PowerShell", "powershell"), ("powershell.exe", "pwsh.exe")), (("Visual Studio Code", "vscode", "vs code", "code"), ("code.exe",)), (("截图工具", "snipping tool"), ("snippingtool.exe",)),
    (("照片", "photos", "microsoft photos", "图片查看器"), ("photos.exe", "microsoft.photos.exe")), (("微软商店", "应用商店", "microsoft store"), ("winstore.app.exe",)), (("时钟", "闹钟", "clock", "alarms & clock"), ("time.exe",)),
    (("百度网盘", "baidunetdisk"), ("baidunetdisk.exe",)), (("迅雷", "thunder"), ("thunder.exe",)), (("剪映专业版", "剪映"), ("jianyingpro.exe",)), (("腾讯视频",), ("qqlive.exe",)), (("Telegram", "电报", "telegram desktop"), ("telegram.exe",)),
    (("Photoshop", "ps", "adobe photoshop"), ("photoshop.exe",)), (("Microsoft Teams", "teams"), ("ms-teams.exe", "teams.exe")), (("Steam",), ("steam.exe",)), (("Zoom", "zoom workplace"), ("zoom.exe",)),
)
# Parts of Windows that start without being looked up, whatever language the start menu is in.
BUILTIN = {
    "记事本": "notepad.exe", "计算器": "calc.exe", "画图": "mspaint.exe", "文件资源管理器": "explorer.exe", "任务管理器": "taskmgr.exe", "控制面板": "control.exe", "设置": "ms-settings:",
    "命令提示符": "cmd.exe", "Windows PowerShell": "powershell.exe", "截图工具": "ms-screenclip:", "微软商店": "ms-windows-store:", "Microsoft Edge": "msedge.exe",
}
_JUNK = re.compile(r"卸载|uninstall|帮助|\bhelp\b|readme|使用说明|release notes|更新日志|官方?网站|website|修复工具|\brepair\b|license|许可|反馈|意见", re.I)
_BROWSER = re.compile(r"^(?:浏览器|网页浏览器|默认浏览器|上网|browser)$", re.I)


@dataclass(frozen=True)
class Found:
    """What a spoken program name stands for."""

    name: str
    window: WindowInfo | None = None  # already open
    app: StartApp | None = None
    options: tuple[str, ...] = ()  # several fit equally well
    exes: tuple[str, ...] = ()
    sure: bool = True  # False: only part of the name agrees


@dataclass(frozen=True)
class Start:
    ok: bool
    note: str = ""
    wanted: Callable[[WindowInfo], bool] = lambda w: False
    timeout_s: float = 8.0


def _group(name: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    n = norm_name(name)
    best, score = ((), ()), 0.0
    for names, exes in GROUPS:
        s = max(1.0 if norm_name(x) == n else alike(name, x) if len(n) > 1 else 0.0 for x in names)
        if s > score:
            best, score = (names, exes), s  # type: ignore[assignment]
    return best if score >= 0.94 else ((), ())


class Programs:
    def __init__(self, system: WinSys, api: Any, own_windows: Callable[[], Any] = lambda: ()) -> None:
        self.system, self.api, self._own = system, api, own_windows
        self._apps: list[StartApp] = []
        self._read_at = 0.0
        self._lock = threading.Lock()

    def refresh(self, *, older_than: float = 0.0) -> None:
        """Read the start menu again. Takes a moment, so it runs once at the start and when a name is unknown."""
        with self._lock:
            if self._apps and time.monotonic() - self._read_at < older_than:
                return
            self._apps = [a for a in self.system.start_menu() if not _JUNK.search(a.name)]
            self._read_at = time.monotonic()

    def names(self) -> list[str]:
        return [a.name for a in self._apps]

    # ------------------------------------------------------------------ finding
    def _windows(self) -> list[WindowInfo]:
        own = set(self._own())
        return [w for w in self.api.windows() if w.hwnd not in own]

    def matches(self, w: WindowInfo, name: str, exes: tuple[str, ...] = ()) -> bool:
        if exes:
            return w.exe in exes
        n = norm_name(name)
        if not n:
            return False
        if max(alike(name, app_name(w)), alike(name, w.exe.removesuffix(".exe"))) >= 0.9:
            return True
        if w.exe in APP_NAMES and w.exe not in ("applicationframehost.exe",):
            return False  # a known program is recognised by its own name, not by a document title
        tail = re.split(r"\s[-–—|]\s", w.title)[-1]
        return alike(name, w.title) >= 0.9 or alike(name, tail) >= 0.9

    def windows_of(self, name: str) -> list[WindowInfo]:
        if _BROWSER.match(name.strip()):
            return [w for w in self._windows() if w.exe in BROWSER_EXES]
        _names, exes = _group(name)
        return [w for w in self._windows() if self.matches(w, name, exes)]

    def find(self, name: str) -> Found | None:
        name = name.strip()
        if not name:
            return None
        if _BROWSER.match(name):
            name = next((app_name(w) for w in self._windows() if w.exe in BROWSER_EXES), "") or self.system.default_browser()
        names, exes = _group(name)
        open_ = [w for w in self._windows() if self.matches(w, name, exes)]
        if open_:
            return Found(app_name(open_[0]) or name, window=open_[0], exes=exes)
        for attempt in (0, 1):
            hit = self._installed(name, names, exes)
            if hit is not None:
                return hit
            if attempt == 0:
                self.refresh(older_than=20)
        builtin = next((x for x in names if x in BUILTIN), None)
        return Found(builtin, app=StartApp(builtin, BUILTIN[builtin]), exes=exes) if builtin else None

    def _installed(self, name: str, names: tuple[str, ...], exes: tuple[str, ...]) -> Found | None:
        spoken = names or (name,)
        scored = sorted(((max(alike(x, a.name) for x in spoken), -len(a.name), a) for a in self._apps), key=lambda t: t[:2], reverse=True)
        if not scored or scored[0][0] < 0.72:
            return None
        best = scored[0][0]
        close = [a for s, _, a in scored if s >= max(0.72, best - 0.03)]
        distinct = {norm_name(a.name): a for a in reversed(close)}
        if best >= 0.9 or len(distinct) == 1:
            return Found(scored[0][2].name, app=scored[0][2], exes=exes, sure=best >= 0.9)
        return Found(name, options=tuple(a.name for a in list(reversed(distinct.values()))[:4]), sure=False)

    def startable(self, w: WindowInfo, said: str = "") -> str:
        """The name under which this program can be started again. "" when it is in no list."""
        tail = re.split(r"\s[-–—|]\s", w.title)[-1]
        for name in filter(None, (app_name(w), said, tail, w.exe.removesuffix(".exe"))):
            names, exes = _group(name)
            if exes and w.exe not in exes:
                continue
            hit = self._installed(name, names, exes)
            if hit is not None and hit.app is not None and hit.sure:
                return hit.app.name
            if builtin := next((x for x in names if x in BUILTIN), ""):
                return builtin
        return ""

    # ------------------------------------------------------------------ starting
    def start(self, name: str, known: Mapping[int, str]) -> Start:
        """Switch to the program, or start it. `known` holds the windows (and titles) from before."""
        hit = self.find(name)
        if hit is None:
            return Start(False, f"没有找到“{name}”这个软件")
        if hit.options:
            return Start(False, f"有几个名字相近的软件：{'、'.join(hit.options)}。请写完整的名字")
        if hit.window is not None:
            hwnd = hit.window.hwnd
            self.api.activate(hwnd)
            return Start(True, wanted=lambda w: w.hwnd == hwnd, timeout_s=2.0)
        assert hit.app is not None
        self.system.start(hit.app.target)
        t0, title = time.monotonic(), hit.app.name

        def wanted(w: WindowInfo) -> bool:
            # A new window of unknown origin counts only after a moment, when no better one came up.
            return self.matches(w, title, hit.exes) or (w.hwnd not in known and time.monotonic() - t0 > 1.2)

        return Start(True, wanted=wanted, timeout_s=12.0)

    def visit(self, url: str, known: Mapping[int, str]) -> Start:
        self.system.start(url)
        return Start(True, wanted=lambda w: w.exe in BROWSER_EXES and known.get(w.hwnd) != w.title, timeout_s=6.0)

    def exes_of(self, name: str) -> set[str]:
        """Program files behind a name, for the process list."""
        n = name.strip().lower()
        return {n} if n.endswith(".exe") else {*_group(name)[1], *(w.exe for w in self.windows_of(name))}

    def close(self, name: str) -> tuple[bool, str]:
        """Ask the windows of a program to close, the way a click on the cross does."""
        found = self.windows_of(name)
        if not found:
            return False, ""
        label = app_name(found[0]) or name
        for w in found:
            self.api.close(w.hwnd)
        end = time.monotonic() + 1.5
        while time.monotonic() < end and any(self.api.is_window(w.hwnd) and not self.api.info(w.hwnd).minimized for w in found):
            time.sleep(0.03)
        left = [w for w in found if any(x.hwnd == w.hwnd for x in self._windows())]
        return True, f"“{label}”还开着，可能在等你确认保存" if left else f"“{label}”关了"
