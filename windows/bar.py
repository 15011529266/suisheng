"""The floating bar: microphone, input box, mode, menu, and a line that says what is going on."""
from __future__ import annotations

import math
import time
import tkinter as tk
from collections.abc import Callable
from typing import Any

from PIL import Image, ImageDraw

if __package__:
    from . import look as lk
else:
    import look as lk

WIDTH = 540
MODES = (("drive", "接管", "直接操作，发送、付款、删除之前会先问你"), ("plan", "先看计划", "先列出每一步，你同意后就一直做完"), ("guide", "画圈引导", "只圈出该点哪里，由你自己点"))
_WORDS = {"working": "正在做", "looking": "正在看屏幕", "thinking": "正在想下一步", "acting": "正在操作", "waiting": "等一下", "asking": "等你回答", "your_turn": "请你来点",
          "paused": "已暂停", "taken": "你接管了鼠标", "dictating": "正在听写"}
_BUSY = ("working", "looking", "thinking", "acting", "waiting")
_HOLD = ("paused", "taken")


class Bar:
    """`does` gets what the user wants: ("say", text), ("mic",), ("stop",), ("resume",), ("mode", id), ("open", name), ("hide",), ("quit",), ("moved", x, y), ("leave",), ("record",), ("recorded",), ("not_recorded",), ("keep",)"""

    def __init__(self, look: lk.Look, does: Callable[..., None], *, mode: str = "drive", hotkey: str = "Ctrl + 空格", pos: list[int] | None = None) -> None:
        self.look, self.root, self.does, self.mode, self.hotkey = look, look.root, does, mode, hotkey
        self.state, self.detail = "idle", ""
        self.recording: tuple[int, str] | None = None  # steps so far, the last one
        self.can_keep = False  # the last task can be saved as a routine
        self.mic = "off"
        self.level = 0.0
        self.words = ""  # what the microphone has understood so far
        self._flash: tuple[str, str, float] | None = None  # text, color, until
        self._line = ("", "", False)
        self._drag: tuple[int, int] | None = None
        self._menu: tk.Toplevel | None = None
        self.newer = ""  # a version that could be installed
        self._was_down = False
        self._away = self.hidden = False
        self._home: tuple[int, int] | None = None  # where it was before it made room for a circle
        self._ring = -1
        self.win = look.popup()
        self._build()
        self._mode_label()
        self._paint_mic()
        self._place(pos)
        self.refresh()

    # ------------------------------------------------------------------ parts
    def _build(self) -> None:
        look, sp, c = self.look, self.look.sp, self.look.c
        self.top = look.frame(self.win, height=sp(34))
        self.top.pack_propagate(False)
        self.dot = tk.Canvas(self.top, width=sp(16), height=sp(16), bg=c["card"], bd=0, highlightthickness=0)
        self.dot.pack(side="left", padx=(sp(18), sp(8)))
        self.stop = look.button(self.top, "停止", lambda: self.does("stop"), "danger", size=12, height=26)
        self.resume = look.button(self.top, "继续", lambda: self.does("resume"), "primary", size=12, height=26)
        self.recorded = look.button(self.top, "完成", lambda: self.does("recorded"), "primary", size=12, height=26)
        self.dropped = look.button(self.top, "取消", lambda: self.does("not_recorded"), "plain", size=12, height=26)
        self.line = look.label(self.top, "", 13, "soft")
        self.line.pack(side="left", fill="x", expand=True)
        self.edge = tk.Frame(self.win, bg=c["line"], height=1, bd=0)

        self.row = look.frame(self.win, height=sp(52))
        self.row.pack(side="bottom", fill="x")
        self.row.pack_propagate(False)
        self.mic_btn = tk.Label(self.row, bg=c["card"], bd=0, cursor="hand2")
        self.mic_btn.pack(side="left", padx=(sp(10), sp(6)))
        self.mic_btn.bind("<Button-1>", lambda e: self.does("mic"))
        look.icon_button(self.row, "more", self.open_menu, "更多", height=34).pack(side="right", padx=(0, sp(10)))
        self.mode_btn = look.button(self.row, "", self.open_modes, "quiet", size=12, height=30, trailing="chevron")
        self.mode_btn.pack(side="right", padx=(sp(4), sp(2)))
        self.holder = tk.Label(self.row, bg=c["card"], bd=0)
        self.holder.pack(side="left", fill="both", expand=True, pady=sp(9))
        self.box = tk.Entry(self.row, font=look.font(14), bg=c["field"], fg=c["fg"], insertbackground=c["accent"], relief="flat", bd=0, highlightthickness=0, selectbackground=c["accent"], selectforeground="#FFFFFF")
        self.hint = look.label(self.row, "", 14, "faint", cursor="xterm")
        self.hint.configure(bg=c["field"])
        self.holder.bind("<Configure>", self._lay_out)
        for w in (self.holder, self.hint, self.box):
            w.bind("<Button-1>", self.focus)
        self.box.bind("<Return>", self._submit)
        self.box.bind("<Escape>", self._leave)
        self.box.bind("<KeyRelease>", lambda e: self._hints())
        self.box.bind("<FocusIn>", lambda e: self._hints())
        self.box.bind("<FocusOut>", lambda e: self._hints())
        for w in (self.win, self.top, self.row, self.line, self.dot):
            w.bind("<ButtonPress-1>", self._grab)
            w.bind("<B1-Motion>", self._move)
            w.bind("<ButtonRelease-1>", self._drop)
            w.bind("<Button-3>", lambda e: self.open_menu())
        self._hints()

    def _lay_out(self, e: Any) -> None:
        look = self.look
        look.show(self.holder, look.box(e.width, e.height, look.sp(9), "field", "card"))
        x = self.holder.winfo_x() + look.sp(12)
        self.box.place(x=x, y=self.holder.winfo_y() + look.sp(4), width=e.width - look.sp(20), height=e.height - look.sp(8))
        self.hint.place(x=x + 1, rely=0.5, anchor="w")
        self._hints()

    def _hints(self) -> None:
        busy = self.state != "idle"
        text = "像平时那样做一遍，做完点“完成”" if self.recording is not None else "随时可以插话纠正" if busy and self.state != "asking" else "直接回答" if self.state == "asking" else f"按 {self.hotkey} 说话，或在这里打字"
        self.hint.configure(text=text)
        if self.box.get():
            self.hint.lower(self.box)
        else:
            self.hint.lift(self.box)

    def _mode_label(self) -> None:
        self.mode_btn.set_text(next(t for m, t, _ in MODES if m == self.mode))

    # ------------------------------------------------------------------ typing
    def focus(self, _e: Any = None) -> None:
        """The box is the only part that takes the keyboard, and only when the user goes there."""
        self.win.focus_force()
        self.box.focus_force()

    @property
    def typing(self) -> bool:
        """The keyboard belongs to our box right now."""
        try:
            return self.root.focus_get() is self.box and (not lk.ON_WINDOWS or lk.foreground() == lk.handle(self.win))
        except (KeyError, tk.TclError):
            return False

    def _submit(self, _e: Any = None) -> str:
        if text := self.box.get().strip():
            self.box.delete(0, "end")
            self._hints()
            self.does("say", text)
        return "break"

    def _leave(self, _e: Any = None) -> str:
        self.box.delete(0, "end")
        self._hints()
        self.root.focus_set()
        self.does("leave")
        return "break"

    # ------------------------------------------------------------------ what is going on
    def set_state(self, name: str, detail: str = "") -> None:
        if name != "idle":
            self._flash = None
        self.state, self.detail = name, detail
        self._hints()
        self.refresh()

    def set_recording(self, n: int | None, line: str = "") -> None:
        self.recording = None if n is None else (n, line)
        self._flash = None
        self._hints()
        self.refresh()

    def set_mic(self, state: str) -> None:
        self.mic = state
        if state == "off":
            self.words, self.level = "", 0.0
        self._paint_mic()
        self.refresh()

    def hear(self, text: str, final: bool) -> None:
        self.words = text
        if final:
            self.words = ""
            if text:
                self.flash(text, "accent", 1.6)
        self.refresh()

    def flash(self, text: str, color: str = "green", seconds: float = 2.5) -> None:
        """Shown for a moment in place of the usual line."""
        self._flash = text, color, time.monotonic() + seconds
        self.refresh()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._mode_label()

    def _what(self) -> tuple[str, str, bool]:
        """(text, color of the dot, does the dot move)"""
        if self.words:
            return self.words, "accent", True
        if self.recording is not None:
            n, line = self.recording
            return f"正在录制 · {n} 步" + (f"：{line}" if line else ""), "red", True
        if self._flash and time.monotonic() < self._flash[2]:
            return self._flash[0], self._flash[1], False
        self._flash = None
        if self.state != "idle":
            text = self.detail if self.detail and self.state != "asking" else _WORDS.get(self.state, "")
            color = "amber" if self.state in (*_HOLD, "asking", "your_turn") else "green" if self.state == "dictating" else "accent"
            return text, color, self.state in _BUSY
        return ("正在听", "accent", True) if self.mic != "off" else ("", "", False)

    def refresh(self) -> None:
        text, color, moves = self._what()
        if (text, color, moves) == self._line and text:
            return
        grow, had = bool(text), bool(self._line[0])
        self._line = text, color, moves
        look, sp = self.look, self.look.sp
        records = self.recording is not None
        running = self.state != "idle" and not records
        buttons = ((self.stop, running), (self.dropped, records), (self.recorded, records), (self.resume, self.state in _HOLD and not records))
        for btn, on in buttons:
            if on and not btn.winfo_manager():
                btn.pack(side="right", padx=(sp(6), sp(12) if btn in (self.stop, self.dropped) else 0), before=self.line)
            elif not on and btn.winfo_manager():
                btn.pack_forget()
        room = sp(WIDTH - 60) - sp(66) * sum(on for _, on in buttons)
        shown = text
        if self.words:  # the newest words matter
            f = look.font(13)
            while len(shown) > 1 and f.measure("…" + shown) > room:
                shown = shown[1:]
            shown = shown if shown == text else "…" + shown
        self.line.configure(text=look.fit(shown, room), fg=look.c["fg"] if self.words or color != "accent" else look.c["soft"])
        self._dot(0.0)
        if grow != had or not self.top.winfo_manager() and grow:
            if grow:
                self.edge.pack(side="bottom", fill="x")
                self.top.pack(side="top", fill="x")
            else:
                self.top.pack_forget()
                self.edge.pack_forget()
            self._place()

    def _dot(self, phase: float) -> None:
        look, sp = self.look, self.look.sp
        text, color, moves = self._line
        self.dot.delete("all")
        if text:
            m, r = sp(8), sp(3.5) + (sp(1.8) * (0.5 + 0.5 * math.sin(phase * 5)) if moves else 0)
            self.dot.create_oval(m - r, m - r, m + r, m + r, fill=look.color(color), outline="")

    def _paint_mic(self) -> None:
        """Blue while listening, with a ring as loud as the voice."""
        look, sp, on = self.look, self.look.sp, self.mic != "off"
        size, ring = sp(38), round(self.level * 6) if on else 0
        if (key := (self.mic, ring)) == self._ring:
            return
        self._ring = key

        def make() -> Image.Image:
            s, c = 4, look.c
            img = Image.new("RGBA", (size * s, size * s), c["card"])
            d, mid = ImageDraw.Draw(img), size * s / 2
            r = sp(15) * s
            if on:
                wide = r + ring * sp(4) * s / 6
                d.ellipse((mid - wide, mid - wide, mid + wide, mid + wide), fill=c["tint"])
            d.ellipse((mid - r, mid - r, mid + r, mid + r), fill=c["accent"] if on else c["field"])
            img = img.resize((size, size), Image.Resampling.LANCZOS)
            g = lk.icon("mic", sp(18), "#FFFFFF" if on else c["soft"])
            img.alpha_composite(g, ((size - g.width) // 2, (size - g.height) // 2))
            return img

        look.show(self.mic_btn, look.photo(("mic", size, on, ring, look.dark), make))

    def tick(self, level: float = 0.0) -> None:
        """Movement: about 30 times a second while something is going on."""
        self.level = max(level, self.level * 0.8) if self.mic != "off" else 0.0
        self._paint_mic()
        if self._flash and time.monotonic() >= self._flash[2]:
            self.refresh()
        if self._line[2]:
            self._dot(time.monotonic())
        if self._menu is not None:
            down = lk.pointer_down()
            if down and not self._was_down and not self._over(self._menu):
                self.close_menu()
            self._was_down = down

    @property
    def moving(self) -> bool:
        return self.mic != "off" or self._line[2] or self._flash is not None or self._menu is not None

    # ------------------------------------------------------------------ place
    def rect(self) -> tuple[int, int, int, int]:
        return self._x, self._y, self._x + self.look.sp(WIDTH), self._y + self._h

    def _place(self, pos: list[int] | None = None) -> None:
        """Keeps its lower edge, so that the line grows upwards."""
        sp = self.look.sp
        left, top, right, bottom = lk.work_area(self.root)
        w, h = sp(WIDTH), sp(52) + (sp(35) if self._line[0] else 0)
        if not hasattr(self, "_x") or pos:
            fits = pos and len(pos) == 2 and self._on_screen(pos[0], pos[1])
            self._x, self._foot = (pos[0], pos[1]) if fits and pos else ((left + right - w) // 2, bottom - sp(14))
        self._h, self._y = h, max(top, self._foot - h)
        self.win.geometry(f"{w}x{h}{self._x:+d}{self._y:+d}")
        self.does("placed")

    def _on_screen(self, x: int, foot: int) -> bool:
        l, t, r, b = lk.whole_screen(self.root)
        return l - 1 <= x <= r - self.look.sp(WIDTH) + 1 and t + self.look.sp(52) <= foot <= b

    def avoid(self, rect: tuple[int, int, int, int]) -> None:
        """Something is going to be circled here: the bar goes elsewhere until `go_home`."""
        pad, w = self.look.sp(24), self.look.sp(WIDTH)
        left, top, right, bottom = lk.work_area(self.root)

        def free(x: int, foot: int) -> bool:
            return x + w <= rect[0] - pad or x >= rect[2] + pad or foot <= rect[1] - pad or foot - self._h >= rect[3] + pad

        if free(self._x, self._foot):
            return
        mid, low, high = (left + right - w) // 2, bottom - self.look.sp(14), top + self.look.sp(14) + self._h
        spot = next((p for p in ((mid, low), (mid, high), (left + pad, low), (right - w - pad, low)) if free(*p)), None)
        if spot is not None:
            self._home = self._home or (self._x, self._foot)
            self._x, self._foot = spot
            self._place()

    def go_home(self) -> None:
        if self._home is not None:
            (self._x, self._foot), self._home = self._home, None
            self._place()

    def _grab(self, e: Any) -> None:
        self._drag, self._home = (e.x_root - self._x, e.y_root - self._foot), None

    def _move(self, e: Any) -> None:
        if self._drag is not None:
            l, t, r, b = lk.whole_screen(self.root)
            self._x = min(max(l, e.x_root - self._drag[0]), r - self.look.sp(WIDTH))
            self._foot = min(max(t + self._h, e.y_root - self._drag[1]), b)
            self._place()

    def _drop(self, _e: Any) -> None:
        if self._drag is not None:
            self._drag = None
            self.does("moved", self._x, self._foot)

    def show(self) -> None:
        self.hidden = False
        if not self._away:
            self.win.deiconify()
            self.win.lift()

    def hide(self) -> None:
        self.hidden = True
        self.close_menu()
        self.win.withdraw()

    def step_aside(self, away: bool) -> None:
        self._away = away
        if away:
            self.close_menu()
            self.win.withdraw()
        elif not self.hidden:
            self.win.deiconify()

    # ------------------------------------------------------------------ menus
    @staticmethod
    def _over(win: tk.Misc) -> bool:
        x, y = win.winfo_pointerxy()
        return win.winfo_rootx() <= x < win.winfo_rootx() + win.winfo_width() and win.winfo_rooty() <= y < win.winfo_rooty() + win.winfo_height()

    def _list(self, rows: list[tuple[str, str, bool, Callable[[], None]]], width: int) -> None:
        """A menu that leaves the keyboard where it is. rows: title, explanation, chosen, action"""
        again = self._menu is not None
        self.close_menu()
        if again:
            return
        look, sp = self.look, self.look.sp
        m = self._menu = look.popup()
        self._was_down = True
        inside = look.frame(m)
        inside.pack(padx=sp(6), pady=sp(6))
        for title, more, chosen, act in rows:
            row = tk.Frame(inside, bg=look.c["card"], width=sp(width), height=sp(54 if more else 36), cursor="hand2")
            row.pack()
            row.pack_propagate(False)
            text = look.frame(row)
            text.pack(side="left", padx=sp(12))
            parts = [look.label(text, title, 13, "accent" if chosen else "fg", bold=chosen)]
            if more:
                parts.append(look.label(text, more, 12, "faint"))
            lk.packed(parts, anchor="w")

            def paint(_e: Any, color: str, every: tuple[tk.Misc, ...] = (row, text, *parts)) -> None:
                for w in every:
                    w.configure(bg=look.c[color])  # type: ignore[call-overload]

            def choose(_e: Any, act: Callable[[], None] = act) -> None:
                self.close_menu()
                act()

            row.bind("<Enter>", lambda e, p=paint: p(e, "hover"))
            row.bind("<Leave>", lambda e, p=paint: p(e, "card"))
            for w in (row, text, *parts):
                w.bind("<ButtonRelease-1>", choose)
        m.update_idletasks()
        l, t, r, _b = self.rect()
        left, top, right, bottom = lk.work_area(self.root)
        w, h = m.winfo_reqwidth(), m.winfo_reqheight()
        y = t - h - sp(8) if t - h - sp(8) >= top else self._y + self._h + sp(8)
        m.geometry(f"{min(max(left, r - w), right - w):+d}{y:+d}")
        m.deiconify()
        m.lift()
        self.does("placed")

    def close_menu(self) -> None:
        if self._menu is not None:
            menu, self._menu = self._menu, None
            menu.destroy()

    def open_modes(self) -> None:
        self._list([(t, more, m == self.mode, lambda m=m: self.does("mode", m)) for m, t, more in MODES], 290)

    def open_menu(self) -> None:
        newer = [(f"更新到 {self.newer}", "", True, lambda: self.does("update", "now"))] if self.newer else []
        keep = [("把刚才的任务存成流程", "", False, lambda: self.does("keep"))] if self.can_keep else []
        record = [] if self.recording is not None else [("录制示范", "你做一遍，它学会", False, lambda: self.does("record"))]
        self._list([*newer, *keep, *record, ("流程和捷径", "", False, lambda: self.does("open", "flows")), ("历史记录", "", False, lambda: self.does("open", "history")), ("看看发了什么", "", False, lambda: self.does("open", "sent")), ("设置", "", False, lambda: self.does("open", "settings")),
                    ("隐藏悬浮条", f"按 {self.hotkey} 会再出现", False, lambda: self.does("hide")), ("退出随声", "", False, lambda: self.does("quit"))], 210)

    def handles(self) -> set[int]:
        return {lk.handle(w) for w in (self.win, self._menu) if w is not None}

    def close(self) -> None:
        self.close_menu()
        self.win.destroy()
