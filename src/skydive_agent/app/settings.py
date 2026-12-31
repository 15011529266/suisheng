"""Everything the user can choose, kept in one JSON file under %LOCALAPPDATA%\\SuiSheng.

API keys are encrypted with Windows DPAPI: only the same Windows account on the same computer can
read them back. Where that is not available the key is kept in memory and never written to disk.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import threading
from ctypes import wintypes
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Protocol

from ..config import _default_user_data_dir, sanitize_api_token
from ..llm.catalog import VENDORS, ModelSettings
from ..safety.apps import AppRules
from ..safety.privacy import PrivacySettings
from ..skills.outside import Server
from ..skills.router import SkillSettings

FILE = "suisheng.json"
MODES = {"drive": "接管", "plan": "先看计划", "guide": "画圈引导"}
LEVELS = {"smart": "智能", "every": "每步都问", "never": "不问"}
HOTKEYS = {"ctrl+space": "Ctrl + 空格", "alt+space": "Alt + 空格", "ctrl+alt+space": "Ctrl + Alt + 空格", "ctrl+shift+space": "Ctrl + Shift + 空格", "f9": "F9"}
LISTEN = {"short": "说完自动关", "wake": "叫“随声”才应", "always": "一直听"}
WEB = {"own": "专用窗口", "daily": "日常的 Chrome", "off": "不用"}
THINK = {"fast": "快", "auto": "自动", "careful": "仔细"}
RECOGNIZERS = {"auto": "准", "fast": "快"}
USES = {"both": "两边配合", "cloud": "只用云端", "local": "只用本地"}


class KeyBox(Protocol):
    """Encrypts API keys for the disk."""

    persistent: bool

    def lock(self, plain: str) -> str: ...
    def unlock(self, sealed: str) -> str: ...


class MemoryBox:
    """Without Windows there is no safe place on disk, so keys last until the program ends."""

    persistent = False

    def lock(self, plain: str) -> str:
        return ""

    def unlock(self, sealed: str) -> str:
        return ""


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


class DpapiBox:
    """CryptProtectData for the current Windows account."""

    persistent = True
    _MARK = "dpapi:"
    _EXTRA = b"SuiSheng API key"

    def __init__(self) -> None:
        self._c = ctypes.WinDLL("crypt32", use_last_error=True)
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k.LocalFree.argtypes, self._k.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
        blob = ctypes.POINTER(_Blob)
        for name in ("CryptProtectData", "CryptUnprotectData"):
            fn = getattr(self._c, name)
            fn.restype = wintypes.BOOL
            fn.argtypes = [blob, ctypes.c_void_p, blob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob]

    def _run(self, name: str, data: bytes) -> bytes:
        raw, extra = ctypes.create_string_buffer(data, len(data)), ctypes.create_string_buffer(self._EXTRA, len(self._EXTRA))
        source = _Blob(len(data), ctypes.cast(raw, ctypes.POINTER(ctypes.c_char)))
        entropy = _Blob(len(self._EXTRA), ctypes.cast(extra, ctypes.POINTER(ctypes.c_char)))
        out = _Blob()
        if not getattr(self._c, name)(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(out)):  # 1: no dialog
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(out.data, out.size)
        finally:
            self._k.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))

    def lock(self, plain: str) -> str:
        return self._MARK + base64.b64encode(self._run("CryptProtectData", plain.encode("utf-8"))).decode("ascii") if plain else ""

    def unlock(self, sealed: str) -> str:
        if not sealed.startswith(self._MARK):
            return ""
        try:
            return self._run("CryptUnprotectData", base64.b64decode(sealed.removeprefix(self._MARK))).decode("utf-8")
        except (OSError, ValueError):
            return ""  # another account or another computer


def key_box() -> KeyBox:
    if sys.platform == "win32":
        try:
            return DpapiBox()
        except (OSError, AttributeError) as exc:
            print(f"[SuiSheng] Key encryption unavailable, keys will not be saved: {exc}", flush=True)
    return MemoryBox()


@dataclass
class VendorChoice:
    """What the user filled in for one vendor. Kept when another one is selected."""

    model: str = ""
    strong: str = ""
    base_url: str = ""
    key: str = field(default="", repr=False)
    on_this_pc: bool = False
    coords: dict[str, str] = field(default_factory=dict)
    tested: dict[str, str] = field(default_factory=dict)  # model -> milliseconds for one answer, "-1" when it failed the test picture
    num_ctx: int = 0


@dataclass
class Settings:
    version: int = 2  # of this file
    # model
    vendor: str = ""  # "" until the user has chosen one
    vendors: dict[str, VendorChoice] = field(default_factory=dict)
    use: str = "both"  # when a cloud and a local model are set up
    token_limit: int = 0  # per task, 0: no limit
    # working
    mode: str = "drive"
    think: str = "auto"  # fast | auto | careful
    confirm: str = "smart"
    no_ask: list[str] = field(default_factory=list)  # what the user has said "do not ask again" to, see Gate.key
    plan_apps: list[str] = field(default_factory=list)
    intranet: list[str] = field(default_factory=list)
    trusted: list[str] = field(default_factory=list)
    search: str = "百度"
    folders: list[str] = field(default_factory=lambda: ["桌面", "下载", "文档"])
    web: str = "own"  # which browser the web tools use
    outside: list[Server] = field(default_factory=list)  # tools the user connected (MCP)
    # voice
    hotkey: str = "ctrl+space"
    listen: str = "short"
    microphone: str = ""  # name of the device, "": the Windows default
    recognizer: str = "auto"  # auto: a careful recognizer has the last word where the computer is good enough for it | fast
    slow_hearing: bool = False  # it was not
    words: list[str] = field(default_factory=list)  # names the recognizer should get right
    speak: bool = True
    voice: str = ""
    speed: float = 1.0
    no_packs: list[str] = field(default_factory=list)  # models the user does not want to be fetched, see packs.py
    # privacy
    mask_passwords: bool = True
    mask_numbers: bool = True
    mask_other_windows: bool = True
    chats: dict[str, str] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    # updates
    look_for_updates: bool = True
    update_later: str = ""  # the version the user does not want to be reminded of
    # looks
    theme: str = "auto"
    show_marks_in_recordings: bool = False
    shrink: bool = True  # the bar is only a small circle while nothing goes on
    bar_pos: list[int] = field(default_factory=list)

    def choice(self, vendor: str = "") -> VendorChoice:
        return self.vendors.setdefault(vendor or self.vendor, VendorChoice())

    @property
    def has_local(self) -> bool:
        return "ollama" in self.vendors and bool(self.vendors["ollama"].model)

    def lead(self) -> ModelSettings | None:
        """The model that does the work."""
        return self.model("ollama" if self.use == "local" and self.vendor and self.has_local else "")

    def helper(self) -> ModelSettings | None:
        """The local model that helps the one in the cloud."""
        return self.model("ollama") if self.use == "both" and self.vendor not in ("", "ollama") and self.has_local else None

    def model(self, vendor: str = "") -> ModelSettings | None:
        """What the model factory needs, or None as long as nothing was chosen."""
        vendor = vendor or self.vendor
        if vendor not in VENDORS:
            return None
        c = self.choice(vendor)
        return ModelSettings(vendor=vendor, model=c.model, strong=c.strong, base_url=c.base_url, key=c.key, on_this_pc=c.on_this_pc,
                             coords=dict(c.coords), **({"num_ctx": c.num_ctx} if c.num_ctx else {}))

    def rules(self) -> AppRules:
        return AppRules(blocked=self.blocked, intranet=self.intranet, plan=self.plan_apps, trusted=self.trusted)

    def privacy(self) -> PrivacySettings:
        return PrivacySettings(self.mask_passwords, self.mask_numbers, self.mask_other_windows, self.chats)

    def skills(self) -> SkillSettings:
        return SkillSettings(search=self.search, folders=self.folders, web=self.web)


def _clean(value: Any, like: Any, kind: str) -> Any:
    """`value` when it fits the field, otherwise the default. A damaged file must not stop the program."""
    if isinstance(like, bool):
        return value if isinstance(value, bool) else like
    if isinstance(like, float):
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else like
    if isinstance(like, int):
        return value if isinstance(value, int) and not isinstance(value, bool) else like
    if isinstance(like, str):
        return value if isinstance(value, str) else like
    if isinstance(like, list):
        return [x for x in value if isinstance(x, int if "int" in kind else str)] if isinstance(value, list) else like
    if isinstance(like, dict):
        return {str(k): v for k, v in value.items() if isinstance(v, str)} if isinstance(value, dict) else like
    return like


class Store:
    """Reads and writes the settings file. Writing replaces the file in one step, so a crash cannot leave half a file."""

    def __init__(self, folder: Path | None = None, box: KeyBox | None = None) -> None:
        self.folder = folder or _default_user_data_dir()
        self.path = self.folder / FILE
        self.box = box or key_box()
        self.note = ""  # something the user should know after loading
        self._lock = threading.Lock()

    def load(self) -> Settings:
        s, self.note = Settings(), ""
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return s
        except (OSError, ValueError):
            self.note = "设置文件读不出来，已恢复默认设置，原文件留作备份"
            try:
                os.replace(self.path, self.path.with_suffix(".bad"))
            except OSError:
                pass
            return s
        for f in fields(Settings):
            if f.name in raw and f.name not in ("vendors", "outside"):
                setattr(s, f.name, _clean(raw[f.name], getattr(s, f.name), str(f.type)))
        saved = raw.get("vendors")
        for name, entry in (saved.items() if isinstance(saved, dict) else ()):
            if name in VENDORS and isinstance(entry, dict):
                c = VendorChoice()
                for f in fields(VendorChoice):
                    if f.name in entry and f.name != "key":
                        setattr(c, f.name, _clean(entry[f.name], getattr(c, f.name), str(f.type)))
                sealed = entry.get("key")
                if isinstance(sealed, str) and sealed:
                    c.key = self.box.unlock(sealed)
                    if not c.key:
                        self.note = f"{VENDORS[name].title}的 key 在这台电脑上解不开，请重新填一次"
                s.vendors[name] = c
        for entry in raw["outside"] if isinstance(raw.get("outside"), list) else ():
            if not isinstance(entry, dict) or not isinstance(name := entry.get("name"), str) or name in {x.name for x in s.outside}:
                continue
            tool = Server.unpacked(name, self.box.unlock(str(entry.get("sealed") or "")))
            if tool is None:
                self.note = f"外部工具“{name}”的设置在这台电脑上解不开，请重新加一次"
                continue
            tool.on, tool.always = entry.get("on") is not False, _clean(entry.get("always"), {}, "")
            s.outside.append(tool)
        for name, allowed in (("mode", MODES), ("confirm", LEVELS), ("hotkey", HOTKEYS), ("listen", LISTEN), ("use", USES), ("web", WEB), ("think", THINK), ("recognizer", RECOGNIZERS)):
            if getattr(s, name) not in allowed:
                setattr(s, name, getattr(Settings(), name))
        if "version" not in raw and s.mode == "plan":
            s.mode = "drive"  # until 0.2.1 chat programs needed a plan; the user wants things done at once
        s.version = Settings.version
        if s.vendor not in VENDORS:
            s.vendor = ""
        s.speed = max(0.5, min(2.0, s.speed))
        return s

    def save(self, s: Settings) -> None:
        data = asdict(s)
        for entry in data["vendors"].values():
            key = sanitize_api_token(entry.pop("key", ""))
            if key and (sealed := self.box.lock(key)):
                entry["key"] = sealed
        # Command lines and addresses often contain a key, so all of it is encrypted.
        data["outside"] = [{"name": x.name, "on": x.on, "always": x.always, "sealed": sealed} for x in s.outside if (sealed := self.box.lock(x.packed()))]
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, self.path)
