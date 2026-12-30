"""The window for saved routines and the user's own shortcuts: list, preview, edit."""
from __future__ import annotations

import datetime as dt
import re
import tkinter as tk
from collections.abc import Callable
from dataclasses import replace
from tkinter import messagebox
from typing import Any

if __package__:
    from . import look as lk
    from .pages import Page, _when
else:
    import look as lk
    from pages import Page, _when

from skydive_agent.workflows.polish import Advice, usual_name
from skydive_agent.workflows.script import Act, Script, ScriptError, Var, with_value, without_value

WRITABLE = {"fill", "type", "say", "you", "url", "shell", "open"}
_SHIFT = {(0, 0): "当天", (-1, 0): "前一天", (1, 0): "后一天", (0, -1): "上个月", (0, 1): "下个月"}


def is_shortcut(s: Script) -> bool:
    """Plain sentences, edited as lines of text."""
    return not s.steps or all(a.do == "say" and not a.note and a.place is None for a in s.steps)


class FlowsPage(Page):
    def __init__(self, look: lk.Look, engine: Any, *, on_close: Callable[[], None] = lambda: None, record: Callable[[], None] = lambda: None) -> None:
        super().__init__(look, "随声 流程和捷径", 760, 660, on_close)
        self.engine, self._record = engine, record
        self.script: Script | None = None  # what is being edited
        self.goal = ""
        self.changed = False
        self.waiting: list[tuple[Script, str]] = []  # recorded while another one was open
        self.extra: list[int] = []  # steps the model thinks are superfluous
        self.editing = -1
        self.asking = False
        self._own: set[str] = set()  # what the user has written: no suggestion replaces it
        self._boxes: list[Callable[[], None]] = []  # take over what is in the boxes
        self._seen: Any = None
        self._error: tk.Label | None = None
        self.draw()

    # ------------------------------------------------------------------ list
    def draw(self) -> None:
        lk.clear(self.win)
        self._boxes = []
        if self.script is not None:
            self._edit()
        else:
            self._list()

    def _mark(self) -> Any:
        return [(s.id, s.used, s.free, s.name) for s in self.engine.flows]

    def tick(self) -> None:
        if self.script is None and self.win.winfo_exists() and self._mark() != self._seen:
            self.draw()

    def _list(self) -> None:
        look, sp = self.look, self.look.sp
        self._seen = self._mark()
        head = look.frame(self.win)
        head.pack(fill="x", padx=sp(20), pady=(sp(16), sp(6)))
        look.button(head, "录制示范", self._record, "primary").pack(side="right")
        look.button(head, "新建捷径", lambda: self.open(Script()), "plain").pack(side="right", padx=(0, sp(8)))
        look.label(head, "做过一次的事，以后说名字就能再做一遍", 13, "soft").pack(side="left")
        flows = self.engine.flows
        broken = self.engine.skills.flows.library.broken
        inner = look.scroll(self.win, pad=16)
        look.frame(inner, height=sp(8)).pack()
        if not flows:
            panel = look.panel(inner)
            for title, more in (("录制示范", "点上面的按钮，亲手做一遍，再点“完成”。每一步会记下来，密码不会记。"), ("保存做成的任务", "随声帮你做完一件事以后，说“保存为流程”，或在历史记录里点“保存为流程”。"),
                                ("新建捷径", "写下几句话和一个名字，例如“开工”对应“打开微信”“打开日报系统”。")):
                look.label(panel, title, 14, bold=True).pack(anchor="w", pady=(sp(10), 0))
                look.label(panel, more, 13, "soft", width=sp(640)).pack(anchor="w", pady=(sp(2), sp(6)))
        for s in flows:
            self._entry(inner, s)
        if broken:
            look.label(inner, f"有 {len(broken)} 个文件读不出来，没有列出：{'、'.join(broken[:5])}", 12, "amber", width=sp(660)).pack(anchor="w", pady=sp(8))
        inner.adopt()  # type: ignore[attr-defined]

    def _entry(self, inner: tk.Frame, s: Script) -> None:
        look, sp = self.look, self.look.sp
        panel = look.panel(inner)
        head = look.frame(panel)
        head.pack(fill="x", pady=(sp(6), sp(1)))
        look.button(head, "运行", lambda: self._run(s), "plain", size=12, height=28).pack(side="right", padx=(sp(8), 0))
        look.button(head, "修改", lambda: self.open(s), "link", size=12, height=28).pack(side="right")
        look.button(head, "删除", lambda: self._delete(s), "link", size=12, height=28, color="red").pack(side="right")
        look.label(head, s.name, 14, bold=True, width=sp(440), lines=2).pack(side="left")
        if s.about:
            look.label(panel, s.about, 13, "soft", width=sp(640), lines=3).pack(anchor="w")
        parts = [f"{len(s.steps)} 句话" if s.spoken else f"{len(s.steps)} 步"]
        if s.phrases:
            parts.append(f"说{'、'.join(f'“{p}”' for p in s.phrases[:3])}也行")
        if asks := [v.name for v in s.values if v.kind == "ask" and v.name in s.holes()]:
            parts.append(f"会问你：{'、'.join(asks)}")
        parts.append(f"上次运行 {_when(s.used)}" if s.used else "还没有运行过")
        look.label(panel, "　".join(parts), 12, "faint", width=sp(640), lines=2).pack(anchor="w", pady=(sp(2), sp(6)))
        look.frame(inner, height=sp(8)).pack()

    def _run(self, s: Script) -> None:
        self.engine.call(self.engine.flow_run, s.id)

    def _delete(self, s: Script) -> None:
        if messagebox.askyesno("删除", f"删除“{s.name}”吗？删掉以后找不回来。", parent=self.win, default="no"):
            self.later(self.engine.call(self.engine.flow_delete, s.id), lambda _r, _e: self.draw())

    # ------------------------------------------------------------------ one routine
    def open(self, script: Script, goal: str = "", *, fresh: bool = False) -> None:
        """Edit it. `fresh`: just recorded or taken from a task, not saved yet."""
        if self.script is not None and self.changed:
            self.waiting.append((script, goal))  # not lost: comes up when the other one is done
            self._again()
            return
        self.script, self.goal, self.changed, self.extra, self.editing, self._own = replace(script), goal, fresh, [], -1, set()
        if fresh:
            self.script.name = usual_name(script, goal, [s.name for s in self.engine.flows])
        elif script.name:
            self._own = {"name", "about"}
        self.asking = fresh
        self.draw()
        if fresh:
            self._ask_model()

    def _ask_model(self) -> None:
        s = self.script
        assert s is not None
        self.later(self.engine.call(self.engine.polish, s, self.goal), lambda advice, _e: self._advised(s, advice))

    def _advised(self, script: Script, advice: Advice | None) -> None:
        """The names and values the model proposes; what the user has touched stays."""
        self.asking = False
        if self.script is None or self.script.made != script.made:
            return
        self._take()
        if advice is not None:
            same = len(self.script.steps) == len(script.steps)
            self.script = advice.apply(self.script, name="name" not in self._own, about="about" not in self._own)
            taken = [s.name for s in self.engine.flows if s.id != self.script.id]
            if self.script.name in taken:
                self.script.name = usual_name(self.script, self.script.name, taken)
            self.extra = list(advice.extra) if same else []
        boxes = self._inputs()
        at = next((i for i, w in enumerate(boxes) if w is self.root.focus_get()), -1)
        self._again(taken=True)
        if 0 <= at < len(boxes := self._inputs()):  # the user may be writing just now
            boxes[at].focus_set()
            if isinstance(boxes[at], tk.Entry):
                boxes[at].icursor("end")

    def _inputs(self) -> list[Any]:
        out: list[Any] = []

        def look_into(w: tk.Misc) -> None:
            for x in w.winfo_children():
                if isinstance(x, (tk.Entry, tk.Text)):
                    out.append(x)
                look_into(x)

        look_into(self.win)
        return out

    def _take(self) -> None:
        for box in self._boxes:
            box()

    def _touch(self, what: str, text: Any) -> None:
        assert self.script is not None
        if getattr(self.script, what) != text:
            setattr(self.script, what, text)
            self._own.add(what)
            self.changed = True

    def _edit(self) -> None:
        look, sp, s = self.look, self.look.sp, self.script
        assert s is not None
        short = is_shortcut(s)
        foot = look.frame(self.win)
        foot.pack(side="bottom", fill="x", padx=sp(20), pady=sp(14))
        look.button(foot, "保存", self.save, "primary").pack(side="right")
        look.button(foot, "不保存" if self.changed or not s.id else "返回", self.leave, "plain").pack(side="right", padx=(0, sp(8)))
        self._error = look.label(foot, "", 13, "amber", width=sp(500))
        self._error.pack(side="left")
        if self.asking:
            self._error.configure(text="AI 正在起名字，找每次会变的内容…", fg=look.c["soft"])
        elif self.waiting:
            self._error.configure(text=f"还有 {len(self.waiting)} 个刚录好的在后面等着", fg=look.c["soft"])
        self.inner = inner = look.scroll(self.win, pad=16)
        look.frame(inner, height=sp(12)).pack()
        panel = look.panel(inner)
        self._field(panel, "名字", "说“运行”加名字，就会照做", s.name, "name", hint="例如：导出日报")
        self._field(panel, "说明", "", s.about, "about", hint="可以不写")
        place = self._row(panel, "说这些话也会运行", "一行一句。随声听到完全一样的话才会运行")
        phrases = lk.TextBox(look, place, s.phrases, lambda v: self._touch("phrases", v), width=380, rows=2, hint="例如：早上好")
        phrases.pack()
        self._boxes.append(lambda: self._touch("phrases", phrases.get()))
        look.switch(self._row(panel, "听到就直接做，不再问我", "发送、付款、删除这类步骤还是会先问你"), s.free, lambda on: self._touch("free", on)).pack()
        if short:
            self._sentences(inner, s)
        else:
            self._values(inner, s)
            self._steps(inner, s)
        look.frame(inner, height=sp(16)).pack()
        inner.adopt()  # type: ignore[attr-defined]

    def _row(self, panel: tk.Frame, title: str, more: str = "") -> tk.Frame:
        look, sp = self.look, self.look.sp
        if panel.winfo_children():
            look.rule(panel)
        row = look.frame(panel)
        row.pack(fill="x", pady=sp(8))
        place = look.frame(row)
        place.pack(side="right", padx=(sp(12), 0))
        text = look.frame(row)
        text.pack(side="left", anchor="w")
        look.label(text, title, 14).pack(anchor="w")
        if more:
            look.label(text, more, 12, "faint", width=sp(250)).pack(anchor="w", pady=(sp(2), 0))
        return place

    def _field(self, panel: tk.Frame, title: str, more: str, value: str, what: str, *, hint: str = "") -> None:
        e = self.look.entry(self._row(panel, title, more), value, lambda t: self._touch(what, t), width=380, hint=hint)
        e.pack()
        self._boxes.append(lambda: self._touch(what, e.get()))

    def _title(self, inner: tk.Frame, text: str) -> tk.Frame:
        self.look.label(inner, text, 13, "soft", bold=True).pack(anchor="w", padx=self.look.sp(4), pady=(self.look.sp(16), self.look.sp(7)))
        return self.look.panel(inner)

    # -- a shortcut
    def _sentences(self, inner: tk.Frame, s: Script) -> None:
        look, sp = self.look, self.look.sp
        panel = self._title(inner, "依次做这些事")
        box = lk.TextBox(look, panel, [a.text for a in s.steps], self._said, width=660, rows=8, hint="一行写一件事，和平时对随声说的话一样，例如：\n打开微信\n音量调到 30%\n在百度搜 {关键词}", sentences=True)
        box.pack(pady=(sp(8), sp(4)))
        self._boxes.append(lambda: self._said(box.get()))
        look.label(panel, "写成 {关键词} 这样的地方，每次运行时会问你。", 12, "faint").pack(anchor="w", pady=(0, sp(6)))

    def _said(self, lines: list[str]) -> None:
        assert self.script is not None
        if lines != [a.text for a in self.script.steps]:
            self.script.steps = [Act("say", ln) for ln in lines]
            self.changed = True

    # -- what changes
    def _values(self, inner: tk.Frame, s: Script) -> None:
        look, sp = self.look, self.look.sp
        used = s.holes()
        values = [v for v in s.values if v.name in used]
        if not values:
            return
        panel = self._title(inner, "每次会变的内容")
        for v in values:
            place = self._row(panel, f"{{{v.name}}}", self._means(v))
            look.button(place, "改成固定的", lambda v=v: self._fix(v), "link", size=12, height=28).pack(side="right")
            e = look.entry(place, v.name, lambda t, v=v: self._rename(v, t), width=180)
            e.pack(side="right", padx=(0, sp(6)))
            self._boxes.append(lambda e=e, v=v: self._rename(v, e.get(), draw=False))

    @staticmethod
    def _means(v: Var) -> str:
        if v.kind == "date":
            return f"{_SHIFT.get((v.days, v.months), '运行时')}的日期，写成 {v.today(dt.date.today())}"
        return "运行时问你" + (f"，这次写的是“{v.value[:30]}”" if v.value else "")

    def _rename(self, v: Var, name: str, *, draw: bool = True) -> None:
        assert self.script is not None
        s, name = self.script, re.sub(r"[{}\s]", "", name)[:20]
        if not name or name == v.name or v not in s.values:
            return
        if any(x.name == name for x in s.values):
            self._say(f"已经有一个叫“{name}”的了")
            return
        self.script = replace(s, steps=with_value(s.steps, f"{{{v.name}}}", name), values=[replace(x, name=name) if x == v else x for x in s.values])
        self.changed = True
        if draw:
            self._again()

    def _fix(self, v: Var) -> None:
        self._take()
        s = self.script
        assert s is not None
        v = next((x for x in s.values if x == v), v)
        text = v.today(dt.date.today()) if v.kind == "date" else v.value
        self.script = replace(s, steps=without_value(s.steps, v.name, text), values=[x for x in s.values if x.name != v.name])
        self.changed = True
        self._again(taken=True)

    def _ask_for(self, n: int) -> None:
        """The content of this step is asked for every time."""
        self._take()
        s = self.script
        assert s is not None
        a = s.steps[n]
        base = re.sub(r"[{}\s]", "", a.what.name)[:12] if a.what and a.what.name else "内容"
        name = next(x for x in (base, *(f"{base}{i}" for i in range(2, 999))) if all(v.name != x for v in s.values))
        steps = list(s.steps)
        steps[n] = replace(a, text=f"{{{name}}}")
        self.script = replace(s, steps=steps, values=[*s.values, Var(name, "ask", a.text)])
        self.changed, self.editing = True, -1
        self._again(taken=True)

    # -- the steps
    def _steps(self, inner: tk.Frame, s: Script) -> None:
        look, sp = self.look, self.look.sp
        panel = self._title(inner, f"步骤，共 {len(s.steps)} 步")
        where = None
        for n, a in enumerate(s.steps):
            here = a.place.title or a.place.app if a.place and a.do != "open" else where
            if here != where and here:
                look.label(panel, look.fit(f"在“{here}”里", sp(640), 12), 12, "faint").pack(anchor="w", pady=(sp(8), 0))
            where = here
            self._step(panel, n, a)
        look.button(panel, "加一步", self._more, "link", size=12, height=28).pack(anchor="w", pady=(sp(4), sp(4)))

    def _step(self, panel: tk.Frame, n: int, a: Act) -> None:
        look, sp = self.look, self.look.sp
        row = look.frame(panel)
        row.pack(fill="x", pady=sp(2))
        number = look.frame(row, width=sp(28), height=sp(24))
        number.pack(side="left", anchor="n", pady=(sp(3), 0))
        number.pack_propagate(False)
        look.label(number, f"{n + 1}", 12, "faint").pack(side="left", anchor="n", pady=(sp(1), 0))
        look.button(row, "删掉", lambda: self._drop(n), "link", size=12, height=26, color="soft").pack(side="right", anchor="n")
        missing = bool(a.note) and not a.text.strip()
        if self.editing == n or missing:
            hint = "例如：点右上角的下载图标" if a.do == "say" else ""
            if self.editing == n:
                look.button(row, "好了", lambda: self._written(), "link", size=12, height=26).pack(side="right", anchor="n")
            body = look.frame(row)
            body.pack(side="left", fill="x", expand=True)
            if a.note:
                look.label(body, a.note, 12, "amber", width=sp(500)).pack(anchor="w", pady=(sp(3), sp(3)))
            if "\n" in a.text:
                box: Any = lk.TextBox(look, body, a.text.split("\n"), lambda v: None, width=500, rows=min(8, a.text.count("\n") + 2), sentences=True)
                read = lambda: box.box.get("1.0", "end-1c")  # noqa: E731
            else:
                box = look.entry(body, a.text, lambda t: None, width=500, hint=hint)
                read = box.box.get
            box.pack(anchor="w")
            self._boxes.append(lambda: self._write(n, read()))
            if self.editing == n:
                box.box.focus_set()
            return
        if a.do in WRITABLE:
            look.button(row, "改", lambda: self._change(n), "link", size=12, height=26).pack(side="right", anchor="n")
        if a.do in ("fill", "type") and a.text and "{" not in a.text:
            look.button(row, "每次问我", lambda: self._ask_for(n), "link", size=12, height=26).pack(side="right", anchor="n")
        body = look.frame(row)
        body.pack(side="left", fill="x", expand=True)
        look.label(body, a.line(), 13, width=sp(440), lines=4).pack(anchor="w", pady=(sp(3), 0))
        if a.note:
            look.label(body, a.note, 12, "amber", width=sp(440)).pack(anchor="w")
        if n in self.extra:
            look.label(body, "这一步可能是多余的", 12, "amber").pack(anchor="w")

    def _change(self, n: int) -> None:
        self._take()
        self.editing = n
        self._again(taken=True)

    def _written(self) -> None:
        self._take()
        self.editing = -1
        self._again(taken=True)

    def _write(self, n: int, text: str) -> None:
        assert self.script is not None
        if n < len(self.script.steps) and text != self.script.steps[n].text:
            steps = list(self.script.steps)
            steps[n] = replace(steps[n], text=text)
            self.script.steps, self.changed = steps, True

    def _drop(self, n: int) -> None:
        self._take()
        assert self.script is not None
        self.script.steps = [a for i, a in enumerate(self.script.steps) if i != n]
        self.extra = [i - (i > n) for i in self.extra if i != n]
        self.editing = self.editing - (self.editing > n) if self.editing != n else -1
        self.changed = True
        self._again(taken=True)

    def _more(self) -> None:
        self._take()
        assert self.script is not None
        self.script.steps = [*self.script.steps, Act("say", "", note="写一句话，和平时对随声说的一样")]
        self.changed, self.editing = True, len(self.script.steps) - 1
        self._again(taken=True, end=True)

    def _again(self, *, taken: bool = False, end: bool = False) -> None:
        """Draw anew and stay where we are."""
        if not taken:
            self._take()
        at = self.inner.view.yview()[0]  # type: ignore[attr-defined]
        self.draw()
        self.win.update_idletasks()
        self.inner.view.yview_moveto(1.0 if end else at)  # type: ignore[attr-defined]

    # ------------------------------------------------------------------ the end
    def _say(self, text: str) -> None:
        if self._error is not None and self._error.winfo_exists():
            self._error.configure(text=self.look.wrap(text, self.look.sp(500), 13), fg=self.look.c["amber"])

    def save(self) -> None:
        self._take()
        s = self.script
        assert s is not None
        steps = [a for a in s.steps if not (a.do == "say" and not a.text.strip() and a.place is None)]  # added and left empty
        steps = [replace(a, note="") if a.note and a.text.strip() else a for a in steps]
        s = replace(s, steps=steps)
        for a in steps:  # a name in brackets that nothing is known about is asked for
            for name in re.findall(r"\{([^{}\n]{1,20})\}", a.text) if a.do == "say" else ():
                if all(v.name != name for v in s.values):
                    s.values = [*s.values, Var(name)]
        s.values = [v for v in s.values if v.name in s.holes()]
        self.later(self.engine.call(self.engine.flow_save, s), self._saved)

    def _saved(self, script: Script | None, exc: BaseException | None) -> None:
        if exc is not None:
            self._say(str(exc) if isinstance(exc, ScriptError) else f"没有存下来：{getattr(exc, 'strerror', None) or exc}")
            return
        self._next()

    def _sure(self) -> bool:
        self._take()
        if self.script is None or not self.changed or not self.script.steps:
            return True
        return bool(messagebox.askyesno("还没有保存", "这个流程还没有保存，要丢掉改动吗？", parent=self.win, default="no"))

    def leave(self) -> None:
        if self._sure():
            self._next()

    def _next(self) -> None:
        self.script, self.changed, self.asking = None, False, False
        if self.waiting:
            script, goal = self.waiting.pop(0)
            self.open(script, goal, fresh=True)
        else:
            self.draw()

    def take_over(self, old: FlowsPage) -> None:
        """The same in a new window, with other colors."""
        for name in ("script", "goal", "changed", "waiting", "extra", "editing", "asking", "_own"):
            setattr(self, name, getattr(old, name))
        self.draw()
        if self.asking:  # the answer would go to the old window
            self._ask_model()

    @property
    def unsaved(self) -> bool:
        if self.script is not None:
            self._take()
        return bool(self.waiting) or (self.script is not None and self.changed and bool(self.script.steps))

    def close(self, *, ask: bool = True) -> None:
        if not ask or not self.win.winfo_exists() or (self._sure() and not self.waiting):
            super().close()
        elif self.waiting:
            self._next()


__all__ = ["FlowsPage", "is_shortcut"]
