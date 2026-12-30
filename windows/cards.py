"""The cards above the bar: answers, questions with buttons, short notices.

No card takes the keyboard. A question ignores clicks in its first moments, so that a card which
appears under the pointer is not answered by accident, and no key can answer it.
"""
from __future__ import annotations

import time
import tkinter as tk
from collections.abc import Callable, Sequence
from typing import Any

if __package__:
    from . import look as lk
else:
    import look as lk

WIDTH = 460
OFFER_S = 60.0  # a new version is offered for this long
CALM_S = 0.45  # clicks do not count before a card has been in sight for this long

_NO_ANSWER = {"confirm": "后自动拒绝", "plan": "后自动取消", "privacy": "后自动拒绝", "budget": "后自动停下", "pick": "后自动取消"}


class _Shown:
    def __init__(self, win: tk.Toplevel, order: int, until: float = 0.0) -> None:
        self.win, self.order, self.until = win, order, until
        self.tick: Callable[[float], None] | None = None
        self.question = 0
        self.about: Any = None
        self.follow: Callable[[Any], None] = lambda now: None


def megabytes(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n < 1e7 else f"{n / 1e6:.0f} MB"


class Cards:
    """Stacks everything above the bar, or below it when the bar is at the top of the screen."""

    def __init__(self, look: lk.Look, place: Callable[[], tuple[int, int, int, int]], *, on_answer: Callable[[int, str], None] = lambda cid, option: None) -> None:
        self.look, self.root, self._bar, self._on_answer = look, look.root, place, on_answer
        self._all: dict[str, _Shown] = {}
        self._away = False
        self._n = 0

    # ------------------------------------------------------------------ the stack
    def handles(self) -> set[int]:
        return {lk.handle(s.win) for s in self._all.values()}

    def _open(self, name: str, order: int, until: float = 0.0) -> tuple[_Shown, tk.Frame]:
        self.drop(name)
        win = self.look.popup()
        body = self.look.frame(win)
        body.pack(fill="both", expand=True, padx=self.look.sp(18), pady=self.look.sp(14))
        shown = self._all[name] = _Shown(win, order, until)
        return shown, body

    def _show(self, shown: _Shown) -> None:
        shown.win.update_idletasks()
        self.arrange()
        if not self._away:
            shown.win.deiconify()

    def arrange(self) -> None:
        """Put every card in its place."""
        if not self._all:
            return
        l, t, r, b = self._bar()
        left, top, right, bottom = lk.work_area(self.root)
        gap, up = self.look.sp(8), t - top >= bottom - b
        edge = t if up else b
        for s in sorted(self._all.values(), key=lambda s: s.order):
            w, h = max(self.look.sp(WIDTH), s.win.winfo_reqwidth()) if s.order < 3 else s.win.winfo_reqwidth(), s.win.winfo_reqheight()
            x = min(max((l + r - w) // 2, left + gap), right - w - gap)
            y = edge - gap - h if up else edge + gap
            y = min(max(y, top + gap), bottom - h - gap)
            edge = y if up else y + h
            s.win.geometry(f"{w}x{h}{x:+d}{y:+d}")

    def drop(self, name: str) -> None:
        if (s := self._all.pop(name, None)) is not None:
            s.win.destroy()
            self.arrange()

    def close(self) -> None:
        for name in list(self._all):
            self.drop(name)

    def lift(self) -> None:
        for s in self._all.values():
            s.win.lift()

    def step_aside(self, away: bool) -> None:
        """Out of the way of a click, and back again."""
        self._away = away
        for s in self._all.values():
            s.win.withdraw() if away else s.win.deiconify()

    def tick(self, now: float | None = None) -> None:
        now = now or time.monotonic()
        for name, s in list(self._all.items()):
            if s.tick is not None:
                s.tick(now)
            if s.until and now >= s.until:
                px, py = s.win.winfo_pointerxy()
                over = s.win.winfo_rootx() <= px < s.win.winfo_rootx() + s.win.winfo_width() and s.win.winfo_rooty() <= py < s.win.winfo_rooty() + s.win.winfo_height()
                if over:
                    s.until = now + 2  # being read
                else:
                    self.drop(name)

    @property
    def active(self) -> bool:
        return bool(self._all)

    # ------------------------------------------------------------------ answers and notices
    def answer(self, text: str, *, asking: bool = False) -> None:
        """What the model says. A question stays until it is answered."""
        look, sp = self.look, self.look.sp
        text = text.strip()
        if not text:
            return
        self.drop("notice")
        shown, body = self._open("reply", 1, 0.0 if asking else time.monotonic() + max(8.0, min(45.0, 5 + len(text) / 7)))
        head = look.frame(body)
        head.pack(fill="x", pady=(0, sp(6)))
        look.label(head, "想问你一下" if asking else "随声", 12, "accent", bold=True).pack(side="left")
        look.icon_button(head, "close", lambda: self.drop("reply"), "关闭", height=24).pack(side="right")
        look.icon_button(head, "copy", lambda: self._copy(text), "复制", height=24).pack(side="right")
        width, wrapped = sp(WIDTH - 36), look.wrap(text, sp(WIDTH - 36), 14)
        if wrapped.count("\n") < 12:
            look.label(body, wrapped, 14).pack(fill="x")
        else:
            box = look.frame(body, height=sp(270), width=width)
            box.pack(fill="x")
            box.pack_propagate(False)
            inner = look.scroll(box)
            look.label(inner, text, 14, width=width - sp(14)).pack(fill="x")
            inner.adopt()  # type: ignore[attr-defined]
        if asking:
            look.label(body, "直接说，或在下面的框里回答", 12, "faint").pack(fill="x", pady=(sp(8), 0))
        self._show(shown)

    def offer(self, text: str, act: Callable[[], None]) -> None:
        """A line under the answer that is on the screen: something to do with what was just done."""
        if (s := self._all.get("reply")) is None or not s.until:
            return
        body = s.win.winfo_children()[0]

        def go() -> None:
            self.drop("reply")
            act()

        self.look.button(body, text, go, "link", size=12, height=24).pack(anchor="w", pady=(self.look.sp(8), 0))
        s.win.update_idletasks()
        self.arrange()

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.notice("已复制", "info", seconds=1.2)

    def answered(self) -> None:
        """The open question of the model has got its answer."""
        if (s := self._all.get("reply")) is not None and not s.until:
            self.drop("reply")

    def notice(self, text: str, kind: str = "info", *, seconds: float = 0.0, buttons: Sequence[tuple[str, Callable[[], None]]] = (), name: str = "notice") -> None:
        look, sp = self.look, self.look.sp
        shown, body = self._open(name, 3, time.monotonic() + (seconds or max(3.5, len(text) / 7) + (3 if kind == "warn" else 0)))
        row = look.frame(body)
        row.pack(fill="x")
        color = {"warn": "amber", "ok": "green"}.get(kind, "accent")
        mark = tk.Label(row, bg=row["bg"], bd=0)
        look.show(mark, look.glyph({"warn": "warning", "ok": "check"}.get(kind, "waveform"), 17, color))
        mark.pack(side="left", padx=(0, sp(9)), anchor="n", pady=sp(1))
        look.label(row, text, 13, width=sp(WIDTH - 80)).pack(side="left")
        if buttons:
            shown.until += 8
            line = look.frame(body)
            line.pack(fill="x", pady=(sp(12), 0))
            for i, (caption, act) in enumerate(buttons):
                look.button(line, caption, lambda act=act: (self.drop(name), act()), "primary" if i == 0 and kind == "warn" else "plain", size=12, height=28).pack(side="right", padx=(sp(8), 0))
        self._show(shown)

    # ------------------------------------------------------------------ a new version
    def update(self, n: Any, act: Callable[[str], None]) -> None:
        """What is new, how far the download is, or why it did not work. act: now | later | cancel | page"""
        look, sp, inner = self.look, self.look.sp, self.look.sp(WIDTH - 36)
        same = (n.kind, n.version)
        if (s := self._all.get("update")) is not None and n.kind == "loading" and s.about == same:
            s.follow(n)
            return
        shown, body = self._open("update", 2, time.monotonic() + OFFER_S if n.kind == "found" else 0.0)
        shown.about = same
        head = look.frame(body)
        head.pack(fill="x")
        bad = n.kind == "failed"
        mark = tk.Label(head, bg=head["bg"], bd=0)
        look.show(mark, look.glyph("warning" if bad else "download", 18, "amber" if bad else "accent"))
        mark.pack(side="left", padx=(0, sp(9)), anchor="n", pady=sp(2))
        title = {"found": f"随声有新版 {n.version}", "loading": f"正在下载 {n.version}", "waiting": f"{n.version} 下载好了", "failed": "没有更新成" if n.version else "没有查到新版"}.get(n.kind, f"正在安装 {n.version}")
        look.label(head, title, 15, bold=True, width=inner - sp(30)).pack(side="left", fill="x")
        if n.kind == "found" and n.lines:
            self._box(body, list(n.lines), inner)
        text = {"found": f"要下载 {megabytes(n.size)}。装好后自己重新打开，设置会保留", "waiting": "做完现在的事就更新", "failed": n.text}.get(n.kind, "" if n.kind == "loading" else "随声会自己关掉，再重新打开")
        if text:
            look.label(body, text, 13, "soft", width=inner).pack(fill="x", pady=(sp(9), 0))
        buttons = {"found": (("now", "更新"), ("later", "以后再说")), "waiting": (("cancel", "先不更新"),), "loading": (("cancel", "取消"),), "failed": (("now", "再试一次"), ("page", "用浏览器下载"), ("close", "关闭"))}.get(n.kind, ())
        if n.kind == "loading":
            track = tk.Frame(body, bg=look.c["field"], height=sp(6), width=inner)
            track.pack(fill="x", pady=(sp(14), 0))
            fill = tk.Frame(track, bg=look.c["accent"])
        row = look.frame(body)
        row.pack(fill="x", pady=(sp(14) if buttons else 0, 0))
        for i, (what, caption) in enumerate(buttons):
            look.button(row, caption, lambda w=what: (self.drop("update"), act(w)), "primary" if i == 0 and n.kind != "loading" and what != "cancel" else "plain").pack(side="right", padx=(sp(8), 0))
        if n.kind == "loading":
            far = look.label(row, "", 12, "faint")
            far.pack(side="left")

            def follow(now: Any) -> None:
                fill.place(x=0, y=0, relheight=1, relwidth=min(1.0, now.done / max(1, now.size)))
                far.configure(text=f"{megabytes(now.done)}，共 {megabytes(now.size)}")

            shown.follow = follow
            follow(n)
        self._show(shown)

    # ------------------------------------------------------------------ questions with buttons
    def ask(self, cid: int, card: Any) -> None:
        """A question of the engine: may I, which one, go on?"""
        look, sp, inner = self.look, self.look.sp, self.look.sp(WIDTH - 36)
        shown, body = self._open(f"card{cid}", 0)
        shown.question = cid
        born, end = time.monotonic(), time.monotonic() + card.timeout_s
        seen, hidden = born, True

        def appears(e: Any) -> None:
            """Drawing takes a while, longer on a busy computer. What counts is when the user can see it, also when it comes back."""
            nonlocal seen, hidden
            if e.widget is shown.win and (hidden or e.type == tk.EventType.Map):
                seen, hidden = time.monotonic(), e.type == tk.EventType.Map

        shown.win.bind("<Map>", appears, add="+")
        shown.win.bind("<Expose>", appears, add="+")
        risky = card.button_only or card.kind == "confirm"

        def pick(option: str) -> None:
            if time.monotonic() - seen >= CALM_S:
                self._on_answer(cid, option)

        head = look.frame(body)
        head.pack(fill="x")
        mark = tk.Label(head, bg=head["bg"], bd=0)
        look.show(mark, look.glyph("shield" if card.kind == "privacy" else "warning" if risky else "list", 18, "amber" if risky else "accent"))
        mark.pack(side="left", padx=(0, sp(9)), anchor="n", pady=sp(2))
        look.label(head, card.title, 15, bold=True, width=inner - sp(30)).pack(side="left", fill="x")
        if card.detail and card.kind == "confirm":  # what is going to be sent, deleted or run
            self._box(body, [card.detail], inner, mono=card.code)
        elif card.detail:
            look.label(body, lk.visible(card.detail), 13, "soft", width=inner).pack(fill="x", pady=(sp(7), 0))
        if card.lines:
            self._box(body, list(card.lines), inner, numbered=card.kind == "plan")
        if card.kind == "pick":
            for option, text in card.options:
                look.button(body, text, lambda o=option: pick(o), "quiet" if option == "no" else "field", width=WIDTH - 36, height=34).pack(anchor="w", pady=(sp(6), 0))
            row = look.frame(body)
            row.pack(fill="x", pady=(sp(8), 0))
        else:
            row = look.frame(body)
            row.pack(fill="x", pady=(sp(14), 0))
            for i, (option, text) in enumerate(card.options):
                look.button(row, text, lambda o=option: pick(o), "primary" if i == 0 else "plain").pack(side="right", padx=(sp(8), 0))
        left = look.label(row, "", 12, "faint")
        left.pack(side="left")
        ending = _NO_ANSWER.get(card.kind, "后自动取消")

        def count(now: float) -> None:
            s = max(0, round(end - now))
            text = f"{s // 60} 分 {s % 60:02d} 秒{ending}" if s > 60 else f"{s} 秒{ending}"
            if left["text"] != text:
                left.configure(text=text)

        shown.tick = count
        count(born)
        self._show(shown)

    def _box(self, body: tk.Frame, parts: list[str], inner: int, *, mono: bool = False, numbered: bool = False) -> None:
        """What is going to happen, complete. Long texts scroll; nothing is left out."""
        look, sp = self.look, self.look.sp
        width = inner - sp(44 if numbered else 24)
        texts = [look.wrap(lk.visible(p), width - sp(12), 13, mono=mono) for p in parts]
        rows = sum(t.count("\n") + 1 for t in texts)
        box = tk.Frame(body, bg=look.c["field"], bd=0)
        box.pack(fill="x", pady=(sp(10), 0))
        if rows > 10:
            look.label(body, f"共 {rows} 行，往下滚动看完", 12, "amber").pack(anchor="w", pady=(sp(4), 0))
            box.configure(height=sp(200), width=inner)
            box.pack_propagate(False)
            holder = look.scroll(box, pad=10)
        else:
            holder = look.frame(box)
            holder.pack(fill="x", padx=sp(12), pady=sp(7))
        for i, text in enumerate(texts, 1):
            row = look.frame(holder)
            row.pack(fill="x", pady=sp(2))
            if numbered:
                look.label(row, str(i), 13, "accent", bold=True).pack(side="left", anchor="n", padx=(0, sp(10)))
            look.label(row, text, 13, mono=mono).pack(side="left", anchor="n")
        if rows > 10:
            holder.adopt()  # type: ignore[attr-defined]

    def gone(self, cid: int) -> None:
        self.drop(f"card{cid}")
