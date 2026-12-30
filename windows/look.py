"""Colors, fonts and small parts for SuiSheng's windows, and the few Windows calls that Tk lacks."""
from __future__ import annotations

import ctypes
import os
import sys
import tkinter as tk
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path
from tkinter import font as tkfont
from typing import Any

from PIL import Image, ImageDraw, ImageTk

if __package__:
    from . import ui_theme
else:
    import ui_theme

LIGHT = {"win": "#F5F6F8", "card": "#FFFFFF", "fg": "#1D2129", "soft": "#5A6270", "faint": "#8A919C", "line": "#E4E7EC", "field": "#F1F3F6", "hover": "#E8EBF0",
         "press": "#DDE1E8", "accent": "#2A6BF2", "accent_hover": "#1F5BD8", "on_accent": "#FFFFFF", "tint": "#E8F0FE", "green": "#1E9E4A", "amber": "#C26A00", "red": "#D93A35", "off": "#C5CAD3"}
DARK = {"win": "#1A1C20", "card": "#24272C", "fg": "#F1F2F4", "soft": "#B4BAC4", "faint": "#858C98", "line": "#363A42", "field": "#1C1F23", "hover": "#30343B",
        "press": "#3A3F47", "accent": "#4B87FF", "accent_hover": "#649AFF", "on_accent": "#FFFFFF", "tint": "#26344F", "green": "#4CC575", "amber": "#EBA13F", "red": "#FF7B74", "off": "#545B66"}

ON_WINDOWS = sys.platform == "win32"
_NOACTIVATE, _TOOL, _THROUGH, _LAYERED = 0x08000000, 0x80, 0x20, 0x80000
KEY = "#010203"  # this color is see-through on the canvas


# ------------------------------------------------------------------ Windows
class _Api:
    def __init__(self) -> None:
        self.u, self.d = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("dwmapi")
        h, i = wintypes.HWND, ctypes.c_int
        for name, res, args in (
            ("GetWindowLongPtrW", ctypes.c_ssize_t, [h, i]), ("SetWindowLongPtrW", ctypes.c_ssize_t, [h, i, ctypes.c_ssize_t]), ("SetWindowDisplayAffinity", wintypes.BOOL, [h, wintypes.DWORD]),
            ("GetForegroundWindow", h, []), ("SetForegroundWindow", wintypes.BOOL, [h]), ("GetAsyncKeyState", ctypes.c_short, [i]), ("GetWindowRect", wintypes.BOOL, [h, ctypes.POINTER(wintypes.RECT)]),
            ("IsWindowVisible", wintypes.BOOL, [h]), ("IsIconic", wintypes.BOOL, [h]), ("GetClassNameW", i, [h, wintypes.LPWSTR, i]), ("GetWindowThreadProcessId", wintypes.DWORD, [h, ctypes.POINTER(wintypes.DWORD)]),
            ("MonitorFromRect", ctypes.c_void_p, [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]), ("GetMonitorInfoW", wintypes.BOOL, [ctypes.c_void_p, ctypes.c_void_p]), ("SystemParametersInfoW", wintypes.BOOL, [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]),
        ):
            fn = getattr(self.u, name)
            fn.restype, fn.argtypes = res, args
        self.d.DwmSetWindowAttribute.argtypes = [h, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    def dwm(self, hwnd: int, what: int, value: int) -> None:
        v = ctypes.c_int(value)
        self.d.DwmSetWindowAttribute(hwnd, what, ctypes.byref(v), ctypes.sizeof(v))


@lru_cache(maxsize=1)
def api() -> _Api | None:
    return _Api() if ON_WINDOWS else None


def handle(win: tk.Misc) -> int:
    """The window handle other programs see."""
    try:
        return int(win.winfo_toplevel().wm_frame(), 16)
    except (tk.TclError, ValueError):
        return 0


def colorref(color: str) -> int:
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return r | g << 8 | b << 16


def dress(win: tk.Misc, *, quiet: bool = True, through: bool = False, hidden: bool = True, border: str = "", dark: bool = False) -> bool:
    """Styles that Tk has no option for. `quiet`: a click does not activate it; `through`: clicks reach the window below;
    `hidden`: it does not appear in screenshots. False when Windows is too old to keep it out of screenshots."""
    a, hwnd = api(), handle(win)
    if a is None or not hwnd:
        return True
    style = a.u.GetWindowLongPtrW(hwnd, -20) | (_NOACTIVATE | _TOOL if quiet else 0) | (_THROUGH | _LAYERED if through else 0)
    a.u.SetWindowLongPtrW(hwnd, -20, style)
    if not through:
        a.dwm(hwnd, 33, 2)  # round corners and a shadow, Windows 11
        a.dwm(hwnd, 20, int(dark))
        if border:
            a.dwm(hwnd, 34, colorref(border))
    return bool(a.u.SetWindowDisplayAffinity(hwnd, 0x11 if hidden else 0)) or not hidden


def foreground() -> int:
    a = api()
    return a.u.GetForegroundWindow() or 0 if a else 0


def pointer_down() -> bool:
    a = api()
    return bool(a and (a.u.GetAsyncKeyState(1) & 0x8000 or a.u.GetAsyncKeyState(2) & 0x8000))


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """None when the window is gone, hidden or minimized."""
    a, r = api(), wintypes.RECT()
    if a is None or not a.u.IsWindowVisible(hwnd) or a.u.IsIconic(hwnd) or not a.u.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return r.left, r.top, r.right, r.bottom


# The desktop, the taskbar, the task switcher, the start menu and the search. (An app from the store is an ApplicationFrameWindow.)
_SHELL = ("#32769", "Progman", "WorkerW", "Shell_TrayWnd", "XamlExplorerHostIslandWindow", "MultitaskingViewFrame", "ForegroundStaging", "Windows.UI.Core.CoreWindow")


class _Monitor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def screen_taken(place: tuple[int, int, int, int]) -> bool:
    """A film, a game or a slide show of another program fills the monitor that `place` is on. A maximized window does not count."""
    a, hwnd = api(), foreground()
    if a is None or not hwnd or (r := window_rect(hwnd)) is None:
        return False
    style, pid, name = a.u.GetWindowLongPtrW(hwnd, -16), wintypes.DWORD(), ctypes.create_unicode_buffer(80)
    a.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    a.u.GetClassNameW(hwnd, name, 80)
    if style & 0xC00000 == 0xC00000 or style & 0x1000000 or pid.value == os.getpid() or name.value in _SHELL:
        return False
    m = _Monitor(size=ctypes.sizeof(_Monitor))
    if not a.u.GetMonitorInfoW(a.u.MonitorFromRect(ctypes.byref(wintypes.RECT(*place)), 2), ctypes.byref(m)):
        return False
    return r[0] <= m.all.left and r[1] <= m.all.top and r[2] >= m.all.right and r[3] >= m.all.bottom


def work_area(root: tk.Misc) -> tuple[int, int, int, int]:
    """The main monitor without the taskbar."""
    a, r = api(), wintypes.RECT()
    if a is not None and a.u.SystemParametersInfoW(48, 0, ctypes.byref(r), 0):
        return r.left, r.top, r.right, r.bottom
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def whole_screen(root: tk.Misc) -> tuple[int, int, int, int]:
    """All monitors together."""
    a = api()
    if a is None:
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
    x, y, w, h = (a.u.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    return x, y, x + w, y + h


def screen_scale(root: tk.Misc) -> float:
    a = api()
    if a is not None:
        try:
            return max(1.0, a.u.GetDpiForSystem() / 96)
        except AttributeError:
            pass
    return 1.0


# ------------------------------------------------------------------ pictures
@lru_cache(maxsize=256)
def icon(name: str, size: int, color: str) -> Image.Image:
    if name not in ("mic", "chevron", "more", "copy", "check", "play", "eye", "plus", "off", "download"):
        return ui_theme.render_icon(name, size, color)
    s = size * 4
    img = Image.new("RGBA", (s, s))
    d, w = ImageDraw.Draw(img), max(2, round(s * 0.085))

    def at(*xy: float) -> list[tuple[float, float]]:
        return [(xy[i] * s, xy[i + 1] * s) for i in range(0, len(xy), 2)]

    if name == "mic":
        d.rounded_rectangle(at(0.36, 0.08, 0.64, 0.58), s * 0.14, fill=color)
        d.arc(at(0.22, 0.22, 0.78, 0.74), 0, 180, fill=color, width=w)
        d.line(at(0.5, 0.74, 0.5, 0.9), fill=color, width=w)
        d.line(at(0.34, 0.9, 0.66, 0.9), fill=color, width=w)
    elif name == "chevron":
        d.line(at(0.24, 0.38, 0.5, 0.64, 0.76, 0.38), fill=color, width=w, joint="curve")
    elif name == "more":
        for y in (0.27, 0.5, 0.73):
            d.line(at(0.18, y, 0.82, y), fill=color, width=w)
    elif name == "copy":
        d.rounded_rectangle(at(0.34, 0.32, 0.86, 0.88), s * 0.08, outline=color, width=w)
        d.line(at(0.66, 0.2, 0.66, 0.14, 0.16, 0.14, 0.16, 0.7, 0.24, 0.7), fill=color, width=w, joint="curve")
    elif name == "check":
        d.line(at(0.18, 0.54, 0.42, 0.76, 0.84, 0.28), fill=color, width=round(w * 1.3), joint="curve")
    elif name == "play":
        d.polygon(at(0.3, 0.18, 0.82, 0.5, 0.3, 0.82), fill=color)
    elif name == "eye":
        d.arc(at(0.06, 0.24, 0.94, 0.98), 205, 335, fill=color, width=w)
        d.arc(at(0.06, 0.02, 0.94, 0.76), 25, 155, fill=color, width=w)
        d.ellipse(at(0.38, 0.38, 0.62, 0.62), fill=color)
    elif name == "plus":
        d.line(at(0.5, 0.2, 0.5, 0.8), fill=color, width=w)
        d.line(at(0.2, 0.5, 0.8, 0.5), fill=color, width=w)
    elif name == "download":
        d.line(at(0.5, 0.12, 0.5, 0.64), fill=color, width=w)
        d.line(at(0.28, 0.44, 0.5, 0.66, 0.72, 0.44), fill=color, width=w, joint="curve")
        d.line(at(0.14, 0.62, 0.14, 0.86, 0.86, 0.86, 0.86, 0.62), fill=color, width=w, joint="curve")
    elif name == "off":
        d.arc(at(0.18, 0.2, 0.82, 0.84), -50, 230, fill=color, width=w)
        d.line(at(0.5, 0.12, 0.5, 0.48), fill=color, width=w)
    return img.resize((size, size), Image.Resampling.LANCZOS)


# ------------------------------------------------------------------ the parts
class Look:
    """Makes widgets. One object per color scheme."""

    def __init__(self, root: tk.Misc, theme: str = "auto", scale: float = 0.0) -> None:
        self.root = root
        self.dark = (ui_theme.detect_windows_theme() if theme not in ("light", "dark") else theme) == "dark"
        self.c = DARK if self.dark else LIGHT
        self.scale = scale or screen_scale(root)
        have = set(tkfont.families(root))
        self.face = next((f for f in ("Microsoft YaHei UI", "Microsoft YaHei", "WenQuanYi Micro Hei", "Noto Sans CJK SC") if f in have), "TkDefaultFont")
        self.mono = next((f for f in ("Cascadia Mono", "Consolas", "WenQuanYi Micro Hei Mono", "DejaVu Sans Mono") if f in have), self.face)
        self._fonts: dict[tuple[int, bool, bool], tkfont.Font] = {}
        self._photos: dict[Any, ImageTk.PhotoImage] = {}

    def sp(self, n: float) -> int:
        return round(n * self.scale)

    def font(self, size: float = 13, bold: bool = False, mono: bool = False) -> tkfont.Font:
        key = self.sp(size), bold, mono
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(self.root, family=self.mono if mono else self.face, size=-key[0], weight="bold" if bold else "normal")
        return self._fonts[key]

    def color(self, name: str) -> str:
        return self.c.get(name, name)

    # -- images
    def photo(self, key: Any, make: Callable[[], Image.Image]) -> ImageTk.PhotoImage:
        if key not in self._photos:
            if len(self._photos) > 400:
                self._photos.clear()  # widgets keep the ones they show
            self._photos[key] = ImageTk.PhotoImage(make(), master=self.root)
        return self._photos[key]

    def box(self, w: int, h: int, r: int, fill: str, bg: str, edge: str = "") -> ImageTk.PhotoImage:
        w, h, fill, bg, edge = max(1, w), max(1, h), self.color(fill), self.color(bg), self.color(edge) if edge else ""
        return self.photo(("box", w, h, r, fill, bg, edge), lambda: ui_theme.rounded(w, h, min(r, w // 2, h // 2), fill, background=bg, edge=edge or None))

    def glyph(self, name: str, size: float, color: str) -> ImageTk.PhotoImage:
        px, c = self.sp(size), self.color(color)
        return self.photo(("icon", name, px, c), lambda: icon(name, px, c))

    @staticmethod
    def show(widget: tk.Label, photo: ImageTk.PhotoImage) -> None:
        widget.configure(image=photo)
        widget.picture = photo  # type: ignore[attr-defined]  # Tk alone would let it be thrown away

    # -- text
    def wrap(self, text: str, width: int, size: float = 13, bold: bool = False, mono: bool = False, lines: int = 0) -> str:
        """Break lines the Chinese way. Tk itself only breaks at spaces. `lines`: at most this many, then …"""
        measure, out = self.font(size, bold, mono).measure, []
        for para in str(text).replace("\r", "").replace("\t", "    ").split("\n"):
            while para and measure(para) > width:
                lo, hi = 1, len(para)
                while lo + 1 < hi:
                    mid = (lo + hi) // 2
                    lo, hi = (mid, hi) if measure(para[:mid]) <= width else (lo, mid)
                end = lo
                while end > 1 and (_word(para[end - 1]) and _word(para[end]) or para[end] in "，。！？、：；…）】》”’」,.!?;:)]}%" or para[end - 1] in "（【《“‘「(["):
                    end -= 1
                end = end if end > 1 else lo
                out.append(para[:end].rstrip())
                para = para[end:].lstrip(" ")
            out.append(para)
        if lines and len(out) > lines:
            last = out[lines - 1]
            while last and measure(last + "…") > width:
                last = last[:-1]
            out = [*out[: lines - 1], last + "…"]
        return "\n".join(out)

    def fit(self, text: str, width: int, size: float = 13, bold: bool = False) -> str:
        """One line, shortened when it is too long."""
        measure, text = self.font(size, bold).measure, " ".join(str(text).split())
        if measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if measure(text[:mid] + "…") <= width else (lo, mid)
        return text[:lo] + "…"

    # -- widgets
    def frame(self, parent: tk.Misc, bg: str = "", **kw: Any) -> tk.Frame:
        return tk.Frame(parent, bg=self.color(bg) if bg else parent["bg"], bd=0, highlightthickness=0, **kw)

    def label(self, parent: tk.Misc, text: str = "", size: float = 13, color: str = "fg", *, bold: bool = False, mono: bool = False, width: int = 0, lines: int = 0, **kw: Any) -> tk.Label:
        """`width` in pixels: break the text to fit."""
        shown = self.wrap(text, width, size, bold, mono, lines) if width else text
        return tk.Label(parent, text=shown, font=self.font(size, bold, mono), fg=self.color(color), bg=parent["bg"], bd=0, padx=0, pady=0, highlightthickness=0,
                        **{"justify": "left", "anchor": "w", **kw})

    def rule(self, parent: tk.Misc, pad: int = 0) -> tk.Frame:
        line = tk.Frame(parent, bg=self.c["line"], height=1, bd=0, highlightthickness=0)
        line.pack(fill="x", padx=pad)
        return line

    def button(self, parent: tk.Misc, text: str, command: Callable[[], Any], kind: str = "plain", **kw: Any) -> Button:
        return Button(self, parent, text, command, kind, **kw)

    def icon_button(self, parent: tk.Misc, name: str, command: Callable[[], Any], tip: str = "", **kw: Any) -> Button:
        return Button(self, parent, "", command, "quiet", icon=name, tip=tip, **kw)

    def switch(self, parent: tk.Misc, value: bool, command: Callable[[bool], Any]) -> tk.Label:
        w, h, state = self.sp(38), self.sp(22), [value]
        lab = tk.Label(parent, bg=parent["bg"], bd=0, cursor="hand2", takefocus=True)

        def draw() -> None:
            on, bg = state[0], parent["bg"]
            self.show(lab, self.photo(("switch", w, h, on, bg, self.dark), lambda: ui_theme.render_switch(w, h, is_on=on, accent_hex=self.c["accent"], off_hex=self.c["off"], bg_hex=bg)))

        def flip(_e: Any = None) -> None:
            state[0] = not state[0]
            draw()
            command(state[0])

        draw()
        lab.bind("<Button-1>", flip)
        lab.bind("<space>", flip)
        return lab

    def segmented(self, parent: tk.Misc, options: Sequence[tuple[str, str]], value: str, command: Callable[[str], Any]) -> tk.Frame:
        outer = self.frame(parent)
        for key, text in options:
            Button(self, outer, text, lambda k=key: command(k), "chosen" if key == value else "plain", height=28).pack(side="left", padx=(self.sp(6), 0))
        return outer

    def dropdown(self, parent: tk.Misc, options: Sequence[tuple[str, str]], value: str, command: Callable[[str], Any], width: int = 220) -> Button:
        """A button that opens the system menu, so it also works with many entries and with the keyboard."""
        names = dict(options)

        def open_menu() -> None:
            menu = tk.Menu(btn, tearoff=False, font=self.font(13), bg=self.c["card"], fg=self.c["fg"], activebackground=self.c["accent"], activeforeground="#FFFFFF", bd=0)
            for key, text in options:
                menu.add_command(label=("✓ " if key == btn.value else "    ") + text, command=lambda k=key: choose(k))
            menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height() + 2)

        def choose(key: str) -> None:
            btn.value = key
            btn.set_text(names[key])
            command(key)

        btn = Button(self, parent, names.get(value, value), open_menu, "field", width=width, trailing="chevron")
        btn.value = value
        return btn

    def entry(self, parent: tk.Misc, value: str, command: Callable[[str], Any], *, width: int = 260, secret: bool = False, hint: str = "", mono: bool = False) -> Entry:
        return Entry(self, parent, value, command, width=width, secret=secret, hint=hint, mono=mono)

    def panel(self, parent: tk.Misc, *, pad: int = 16, fill: str = "card") -> tk.Frame:
        """A rounded surface that grows with its content. Returns the inside."""
        outer = self.frame(parent)
        outer.pack(fill="x")
        back = tk.Label(outer, bg=parent["bg"], bd=0)
        back.place(x=0, y=0, relwidth=1, relheight=1)
        inner = tk.Frame(outer, bg=self.color(fill), bd=0)
        inner.pack(fill="x", padx=self.sp(pad), pady=self.sp(6))

        def paint(e: Any) -> None:
            if e.width > 8 and e.height > 8 and (e.width, e.height) != getattr(back, "size", None):
                back.size = e.width, e.height
                img = ui_theme.rounded(e.width, e.height, self.sp(10), self.color(fill), background=parent["bg"])
                self.show(back, ImageTk.PhotoImage(img, master=self.root))

        outer.bind("<Configure>", paint)
        return inner

    def scroll(self, parent: tk.Misc, *, pad: int = 0) -> tk.Frame:
        """A frame that scrolls when its content is higher than the window."""
        box = self.frame(parent)
        box.pack(fill="both", expand=True)
        canvas = tk.Canvas(box, bg=parent["bg"], bd=0, highlightthickness=0, yscrollincrement=self.sp(8))
        rail = tk.Canvas(box, bg=parent["bg"], bd=0, highlightthickness=0, width=self.sp(10))
        rail.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = self.frame(canvas)
        item = canvas.create_window(self.sp(pad), 0, window=inner, anchor="nw")

        def thumb(first: str, last: str) -> None:
            rail.delete("all")
            a, b = float(first), float(last)
            if b - a < 0.999:
                h = rail.winfo_height()
                rail.create_line(self.sp(5), h * a + self.sp(4), self.sp(5), max(h * a + self.sp(20), h * b - self.sp(4)), width=self.sp(5), fill=self.c["off"], capstyle="round")

        def room(_e: Any = None) -> None:
            canvas.configure(scrollregion=(0, 0, 1, max(inner.winfo_reqheight(), canvas.winfo_height())))

        def drag(e: Any) -> None:
            canvas.yview_moveto(max(0.0, (e.y - self.sp(20)) / max(1, rail.winfo_height())))

        def wheel(e: Any) -> str:
            if inner.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(-6 * (1 if e.delta > 0 or e.num == 4 else -1), "units")
            return "break"

        canvas.configure(yscrollcommand=thumb)
        canvas.bind("<Configure>", lambda e: (canvas.itemconfigure(item, width=max(1, e.width - 2 * self.sp(pad))), room()))
        inner.bind("<Configure>", room)
        rail.bind("<Button-1>", drag)
        rail.bind("<B1-Motion>", drag)
        tag = f"Wheel{id(canvas)}"
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind_class(tag, seq, wheel)

        def adopt(w: tk.Misc) -> None:
            w.bindtags((tag, *[t for t in w.bindtags() if t != tag]))
            for child in w.winfo_children():
                adopt(child)

        inner.adopt = lambda: adopt(box)  # type: ignore[attr-defined]  # call after filling it, so the wheel works everywhere
        inner.view = canvas  # type: ignore[attr-defined]
        return inner

    def logo(self, size: int) -> ImageTk.PhotoImage:
        file = Path(__file__).resolve().parent.parent / "assets" / "SuiSheng.png"
        n = self.sp(size)
        return self.photo(("logo", n), lambda: Image.open(file).convert("RGBA").resize((n, n), Image.Resampling.LANCZOS))

    # -- windows
    def popup(self, *, through: bool = False, hidden: bool = True) -> tk.Toplevel:
        """A borderless window above all others that never takes the keyboard away from the user's program."""
        win = tk.Toplevel(self.root, bg=self.c["card"], bd=0, highlightthickness=0 if ON_WINDOWS and not through else 1, highlightbackground=self.c["line"], highlightcolor=self.c["line"])
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.update_idletasks()
        win.kept_out = dress(win, through=through, hidden=hidden, border=self.c["line"], dark=self.dark)  # type: ignore[attr-defined]
        return win

    def window(self, title: str, width: int, height: int) -> tk.Toplevel:
        """An ordinary window with a title bar."""
        left, top, right, bottom = work_area(self.root)
        w, h = min(self.sp(width), right - left - self.sp(20)), min(self.sp(height), bottom - top - self.sp(60))
        win = tk.Toplevel(self.root, bg=self.c["win"])
        win.withdraw()
        win.title(title)
        win.geometry(f"{w}x{h}+{(left + right - w) // 2}+{(top + bottom - h) // 2}")
        win.minsize(w, min(h, self.sp(420)))
        win.logo = self.logo(32)  # type: ignore[attr-defined]
        win.iconphoto(False, win.logo)  # type: ignore[attr-defined]
        win.update_idletasks()
        dress(win, quiet=False, dark=self.dark)
        return win


def visible(text: str) -> str:
    """Characters that hide or reorder text become readable, so that a card shows what really is there."""
    return "".join(c if c in "\n\t\u200d\ufe0f" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn", "Zl", "Zp") else f"⟨U+{ord(c):04X}⟩" for c in str(text).replace("\r\n", "\n"))


def _word(c: str) -> bool:
    return c.isascii() and (c.isalnum() or c in "_-./\\@#$&=+'")


class Button(tk.Label):
    """kinds: plain, primary, danger, chosen, field (looks like an input), quiet (no surface), link"""

    def __init__(self, look: Look, parent: tk.Misc, text: str, command: Callable[[], Any], kind: str = "plain", *, size: float = 13, height: int = 32, width: int = 0,
                 icon: str = "", trailing: str = "", tip: str = "", color: str = "") -> None:
        super().__init__(parent, bg=parent["bg"], bd=0, padx=0, pady=0, highlightthickness=0, cursor="hand2", font=look.font(size, kind == "primary"), compound="center", takefocus=True)
        self.look, self.command, self.kind, self.size_, self.h, self.fixed = look, command, kind, size, look.sp(height), look.sp(width)
        self.icon, self.trailing, self.tip, self.tint = icon, trailing, tip, color
        self.value: Any = None
        self.enabled, self._over, self._down = True, False, False
        self._bubble: tk.Toplevel | None = None
        self._timer = ""
        self._caption = text
        self._draw()
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", lambda e: self._press(True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<space>", lambda e: self.enabled and self.command())
        self.bind("<Destroy>", lambda e: self._untip())

    def set_text(self, text: str) -> None:
        self._caption = text
        self._draw()

    def set_icon(self, name: str, color: str = "") -> None:
        if (name, color) != (self.icon, self.tint):
            self.icon, self.tint = name, color
            self._draw()

    def enable(self, on: bool = True) -> None:
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self) -> None:
        k, c, look = self.kind, self.look.c, self.look
        bg = self["bg"]
        fill, fg = {"primary": (c["accent"], c["on_accent"]), "danger": (c["field"], c["red"]), "chosen": (c["tint"], c["accent"]), "field": (c["field"], c["fg"]),
                    "quiet": (bg, c["soft"]), "link": (bg, c["accent"])}.get(k, (c["field"], c["fg"]))
        if self.tint:
            fg = look.color(self.tint)
        if not self.enabled:
            fg = c["on_accent"] if k == "primary" else c["faint"]
            fill = c["off"] if k == "primary" else fill
        elif self._down or self._over:
            fill = (c["accent_hover"] if k == "primary" else c["press"] if self._down else c["hover"]) if k != "chosen" else fill
        text = self._caption
        measured = look.font(self.size_, k == "primary").measure(text) if text else 0
        tail = look.sp(20) if self.trailing else 0
        w = self.fixed or (self.h if self.icon and not text else measured + tail + look.sp(8 if k == "link" else 28))
        if text and self.fixed:
            text = look.fit(text, w - tail - look.sp(20), self.size_)
        edge = c["accent"] if k == "chosen" else ""

        def make() -> Image.Image:
            img = ui_theme.rounded(w, self.h, min(look.sp(8), self.h // 2), fill, background=bg, edge=edge or None).convert("RGBA")
            for name, x in ((self.icon, (w - look.sp(17)) // 2 if not text else look.sp(10)), (self.trailing, w - look.sp(24))):
                if name:
                    img.alpha_composite(icon(name, look.sp(17 if name != "chevron" else 12), fg), (x, (self.h - look.sp(17 if name != "chevron" else 12)) // 2))
            return img

        look.show(self, look.photo(("button", w, self.h, fill, bg, edge, self.icon, self.trailing, fg, bool(text)), make))
        left = k == "field" and self.fixed
        pad = " " * (round(look.sp(20) / max(1, look.font(self.size_).measure(" ")))) if self.trailing and not left else ""
        self.configure(text=text + pad, fg=fg)
        if left and text:
            # Tk centers text over a picture. Blanks after it move it to the left edge.
            blank = max(1, look.font(self.size_).measure(" "))
            self.configure(text=text + " " * max(0, (w - look.sp(24) - look.font(self.size_).measure(text)) // blank))

    def _enter(self, _e: Any) -> None:
        self._over = True
        self._draw()
        if self.tip and not self._timer:
            self._timer = self.after(500, self._show_tip)

    def _leave(self, _e: Any) -> None:
        self._over = self._down = False
        self._draw()
        self._untip()

    def _press(self, down: bool) -> None:
        self._down = down and self.enabled
        self._draw()
        self._untip()

    def _release(self, e: Any) -> None:
        was, self._down = self._down, False
        if self.winfo_exists():
            self._draw()
        if was and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.command()

    def _show_tip(self) -> None:
        self._timer = ""
        if not self.winfo_viewable():
            return
        b = self._bubble = self.look.popup()
        try:
            self.look.label(b, self.tip, 12).pack(padx=self.look.sp(9), pady=self.look.sp(5))
            b.update_idletasks()
            x = self.winfo_rootx() + (self.winfo_width() - b.winfo_reqwidth()) // 2
            b.geometry(f"+{max(0, x)}+{self.winfo_rooty() - b.winfo_reqheight() - self.look.sp(8)}")
            b.deiconify()
        except tk.TclError:  # the pointer has left, or the button is gone, before the tip was up
            self._untip()

    def _untip(self) -> None:
        if self._timer:
            try:
                self.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = ""
        if self._bubble is not None:
            bubble, self._bubble = self._bubble, None
            try:
                bubble.destroy()
            except tk.TclError:
                pass


class Entry(tk.Frame):
    """One line of text on a rounded surface. `command` gets the new text when the user leaves the box or presses Enter."""

    def __init__(self, look: Look, parent: tk.Misc, value: str, command: Callable[[str], Any], *, width: int = 260, secret: bool = False, hint: str = "", mono: bool = False) -> None:
        w, h = look.sp(width), look.sp(32)
        super().__init__(parent, bg=parent["bg"], width=w, height=h, bd=0, highlightthickness=0)
        self.look, self._command, self._last, self._hint = look, command, value, hint
        self.pack_propagate(False)
        self._back = tk.Label(self, bg=parent["bg"], bd=0)
        self._back.place(x=0, y=0, relwidth=1, relheight=1)
        self.box = tk.Entry(self, font=look.font(13, mono=mono), bg=look.c["field"], fg=look.c["fg"], insertbackground=look.c["accent"], relief="flat", bd=0, highlightthickness=0,
                            selectbackground=look.c["accent"], selectforeground="#FFFFFF", show="•" if secret else "")
        self.box.insert(0, value)
        self._shown = look.label(self, hint, 13, "faint", cursor="xterm")
        self._shown.configure(bg=look.c["field"])
        right = look.sp(34 if secret else 10)
        self.box.place(x=look.sp(10), rely=0.5, anchor="w", width=w - look.sp(10) - right, height=h - look.sp(8))
        if secret:
            self._eye = Button(look, self, "", self._peek, "quiet", icon="eye", height=24, tip="显示或隐藏")
            self._eye.configure(bg=look.c["field"])
            self._eye._draw()
            self._eye.place(x=w - look.sp(29), rely=0.5, anchor="w")
        self._shown.bind("<Button-1>", lambda e: self.box.focus_set())
        self.box.bind("<FocusIn>", lambda e: self._paint(True))
        self.box.bind("<FocusOut>", lambda e: (self._paint(False), self._tell()))
        self.box.bind("<Return>", lambda e: self._tell())
        self.box.bind("<KeyRelease>", lambda e: self._paint(True))
        self._paint(False)

    def get(self) -> str:
        return self.box.get().strip()

    def set(self, text: str) -> None:
        self.box.delete(0, "end")
        self.box.insert(0, text)
        self._last = text
        self._paint(False)

    def _peek(self) -> None:
        self.box.configure(show="" if self.box["show"] else "•")

    def _tell(self) -> None:
        if self.get() != self._last:
            self._last = self.get()
            self._command(self._last)

    def _paint(self, focused: bool) -> None:
        w, h = int(self["width"]), int(self["height"])
        self.look.show(self._back, self.look.box(w, h, self.look.sp(8), "field", self["bg"], "accent" if focused else ""))
        if self.box.get() or not self._hint:
            self._shown.place_forget()
        else:
            self._shown.place(x=self.look.sp(11), rely=0.5, anchor="w")
            self._shown.lift()


class TextBox(tk.Frame):
    """Several lines, one entry per line. `command` gets the list when the user leaves the box."""

    def __init__(self, look: Look, parent: tk.Misc, values: Iterable[str], command: Callable[[list[str]], Any], *, width: int = 300, rows: int = 3, hint: str = "", sentences: bool = False) -> None:
        f = look.font(13)
        self._sentences = sentences  # a comma belongs to the text, and a line may come twice
        w, h = look.sp(width), rows * f.metrics("linespace") + look.sp(16)
        super().__init__(parent, bg=parent["bg"], width=w, height=h, bd=0, highlightthickness=0)
        self.look, self._command, self._hint = look, command, hint
        self.pack_propagate(False)
        self._back = tk.Label(self, bg=parent["bg"], bd=0)
        self._back.place(x=0, y=0, relwidth=1, relheight=1)
        self.box = tk.Text(self, font=f, bg=look.c["field"], fg=look.c["fg"], insertbackground=look.c["accent"], relief="flat", bd=0, highlightthickness=0, wrap="char",
                           selectbackground=look.c["accent"], selectforeground="#FFFFFF", padx=0, pady=0, undo=True)
        self.box.insert("1.0", "\n".join(values))
        self._last = self.get()
        self.box.place(x=look.sp(10), y=look.sp(8), width=w - look.sp(20), height=h - look.sp(16))
        self._shown = look.label(self, look.wrap(hint, w - look.sp(24), 13), 13, "faint", cursor="xterm")
        self._shown.configure(bg=look.c["field"])
        self._shown.bind("<Button-1>", lambda e: self.box.focus_set())
        self.box.bind("<FocusIn>", lambda e: self._paint(True))
        self.box.bind("<FocusOut>", lambda e: (self._paint(False), self._tell()))
        self.box.bind("<KeyRelease>", lambda e: self._paint(True))
        self._paint(False)

    def get(self) -> list[str]:
        if self._sentences:
            return [x.strip() for x in self.box.get("1.0", "end").splitlines() if x.strip()]
        return list(dict.fromkeys(x.strip() for x in self.box.get("1.0", "end").replace("，", "\n").replace(",", "\n").splitlines() if x.strip()))

    def _tell(self) -> None:
        if self.get() != self._last:
            self._last = self.get()
            self._command(self._last)

    def _paint(self, focused: bool) -> None:
        self.look.show(self._back, self.look.box(int(self["width"]), int(self["height"]), self.look.sp(8), "field", self["bg"], "accent" if focused else ""))
        if self.box.get("1.0", "end").strip() or not self._hint:
            self._shown.place_forget()
        else:
            self._shown.place(x=self.look.sp(11), y=self.look.sp(8))


def clear(parent: tk.Misc) -> None:
    for child in list(parent.winfo_children()):
        child.destroy()


def packed(widgets: Iterable[tk.Misc], **kw: Any) -> None:
    for w in widgets:
        w.pack(**kw)  # type: ignore[attr-defined]
