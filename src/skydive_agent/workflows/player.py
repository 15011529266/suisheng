"""Doing a saved routine again. No model is needed: every step finds its control by name, wherever it is now.

Only when something is missing or a window that was not there before gets in the way, a model looks at
the screen, solves this one step, and the user is asked whether the routine should be changed.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ..actions.desk import Observation
from ..actions.locator import Control
from ..actions.marks import norm_name
from ..actions.win32 import WindowInfo
from ..safety.apps import BROWSER_EXES, host_of, stricter
from ..types import ActionCommand
from .script import Act, Library, Place, Script, ScriptError, fill_in, filled
from .trail import find, fitting, steps_of, tidy

if TYPE_CHECKING:
    from ..agent.pilot import Outcome, Pilot
    from ..skills.router import Skills

PATIENCE_S = 6.0  # for a control or window that is not there yet
POLL_S = 0.2
_RUN = re.compile(r"^(?:请|帮我|给我)?(?:运行|执行|跑一?下?|开始|启动|回放|用|走一?遍)(?:一下|一遍)?\s*(?:我的|那个)?\s*(?:流程|剧本|捷径)?\s*[“\"「]?(?P<name>.{1,40}?)[”\"」]?\s*(?:的?(?:流程|剧本|捷径))?\s*(?:吧|一下|一遍)?$")
_SAME = re.compile(r"^(?:一样|照旧|默认|不变|同样|还是(?:一样|上次的?)|上次的?|和上次一样|跟上次一样|same)[的吧]?$", re.I)
HELP = """用户在运行自己保存的流程“{name}”。全部步骤：
{steps}
前 {done} 步已经做完。第 {no} 步“{line}”没有做成：{why}。
请看屏幕把第 {no} 步做完，比如先关掉挡住的弹窗，或者在别的位置找到它。只做这一步，做完就输出 done，后面的步骤由程序接着做。实在做不成就输出 fail 和原因。"""
CHANGE = """用户在运行自己保存的流程“{name}”。全部步骤：
{steps}
前 {done} 步已经做完。现在用户有新的要求，按新要求调整剩下的步骤，做完输出 done。"""


class Flows:
    def __init__(self, library: Library, skills: Skills) -> None:
        self.library, self.skills, self.desk = library, skills, skills.desk
        self._running: list[str] = []

    # ------------------------------------------------------------------ which one
    def match(self, goal: str) -> tuple[Script, dict[str, str], bool] | None:
        """(routine, values that were said along with it, was it asked for by "run …")"""
        if not self.library.all():
            return None
        s = goal.strip().rstrip("。.!！?？")
        head, _, tail = s.partition("，") if "，" in s else s.partition(",")
        for text, rest in ((s, ""), (head, tail)):
            if not text:
                continue
            m = _RUN.match(text)
            if m and (script := self.library.named(m["name"]) or self.library.called(m["name"])) is not None:
                if (given := self._given(script, rest)) is not None:
                    return script, given, True
            if (script := self.library.called(text)) is not None and (given := self._given(script, rest)) is not None:
                return script, given, False
        return None

    @staticmethod
    def _given(script: Script, rest: str) -> dict[str, str] | None:
        """ "文件名是周报" or just the value when there is only one. None: these words are about something else."""
        rest = rest.strip()
        if not rest:
            return {}
        asked = [v.name for v in script.values if v.kind == "ask"]
        out: dict[str, str] = {}
        for part in re.split(r"[，,；;]\s*", rest):
            m = re.match(r"^(?P<name>.{1,20}?)\s*(?:是|为|用|叫|写|填|改成|=|：|:)\s*(?P<value>.+)$", part)
            if m and (name := next((n for n in asked if norm_name(n) == norm_name(m["name"])), "")):
                out[name] = m["value"].strip("“”\"")
            elif len(asked) == 1 and not out and part == rest:
                out[asked[0]] = part.strip("“”\"")
            else:
                return None
        return out

    # ------------------------------------------------------------------ from a sentence
    async def start(self, script: Script, given: dict[str, str], pilot: Pilot, *, asked: bool) -> Outcome:
        from ..agent.pilot import Outcome

        if script.id in self._running or len(self._running) > 2:
            return Outcome("failed", f"流程“{script.name}”里又运行了自己，先停下了")
        outer = pilot.scripted
        mode = self._mode(script, pilot)
        if mode == "guide":
            if script.spoken:
                return Outcome("failed", "现在是画圈引导模式，我不动手。需要的话先切到接管模式")
        elif not outer and (no := await self._agreed(script, mode, pilot, asked=asked)) is not None:
            return no
        self._running.append(script.id)
        pilot.routine = script.name
        try:
            values = await self._values(script, given, pilot)
            pilot.scripted = mode != "guide"
            out = await self._play(script, values, pilot, guide=pilot.settings.mode == "guide")
        finally:
            self._running.remove(script.id)
            pilot.scripted = outer
        if out.state == "done":
            keep = [replace(v, value=values[v.name]) if v.kind == "ask" and v.value and not _private(values[v.name]) else v for v in script.values]
            script = self.library.get(script.id) or script
            await self.skills._bg(self._note_use, replace(script, used=time.time(), values=keep))
        return out

    def _note_use(self, script: Script) -> None:
        try:
            self.library.save(script)
        except (OSError, ScriptError) as exc:
            print(f"[SuiSheng] Routine not updated: {exc}", flush=True)

    def _mode(self, script: Script, pilot: Pilot) -> str:
        """The strictest mode one of its windows asks for. Guide windows only concern their own steps."""
        mode = pilot.settings.mode
        for a in script.steps:
            if a.place is not None and (m := self.desk.shield.rules.mode_for(a.place.exe, a.place.title, a.place.host)) == "plan":
                mode = stricter(mode, m)
        return mode

    async def _agreed(self, script: Script, mode: str, pilot: Pilot, *, asked: bool) -> Outcome | None:
        """Shortcuts ask before they start until the user says "always"."""
        from ..agent.pilot import Card, Outcome

        lines = tuple(f"{n}. {ln}" for n, ln in enumerate(script.lines({v.name: self._shown(v) for v in script.values}), 1))
        if mode == "plan":
            pick = await pilot.choose(Card("plan", f"运行“{script.name}”？", script.about, lines, (("yes", "全部执行"), ("no", "取消")), timeout_s=600))
        elif asked or script.free:
            return None
        else:
            pick = await pilot.choose(Card("confirm", f"运行“{script.name}”？", script.about, lines, (("yes", "运行"), ("always", "以后都不用问"), ("no", "取消")), timeout_s=120))
        if pick == "always":
            await self.skills._bg(self._note_use, replace(script, free=True))
        return None if pick in ("yes", "always") else Outcome("stopped", "没有执行")

    @staticmethod
    def _shown(v: Any) -> str:
        return v.today(dt.date.today()) if v.kind == "date" else v.value or f"（{v.name}）"

    async def _values(self, script: Script, given: Mapping[str, str], pilot: Pilot) -> dict[str, str]:
        today, out = dt.date.today(), {}
        used = set(script.holes())
        for v in script.values:
            if v.kind == "date":
                out[v.name] = v.today(today)
            elif v.name in given:
                out[v.name] = given[v.name]
            elif v.name in used:
                text = await pilot.question(f"“{v.name}”写什么？" + (f"上次是“{v.value}”，一样就说“一样”" if v.value else ""))
                out[v.name] = v.value if v.value and _SAME.match(text.strip("。.！! ")) else text
        return out

    # ------------------------------------------------------------------ as a tool of the model
    def prompt(self) -> str:
        """The model may use what the user has saved."""
        items = [s for s in self.library.all() if not any(a.note for a in s.steps)][:20]
        if not items:
            return ""
        rows = [f"{s.name}" + (f"（要给：{'、'.join(asks)}）" if (asks := [v.name for v in s.values if v.kind == "ask"]) else "") + (f"：{s.about[:60]}" if s.about else "") for s in items]
        return 'tool flow {"name":"流程名","with":{"要给的内容":"……"}}  运行用户保存的流程，比一步步点快得多。有这些：\n' + "\n".join(rows)

    async def inside(self, params: dict[str, Any], pilot: Pilot) -> tuple[bool, str]:
        """(worked, what the model should know)"""
        from ..agent.pilot import Card

        script = self.library.named(str(params.get("name") or ""))
        if script is None:
            return False, "没有这个流程"
        if self._running:
            return False, "流程里不能再运行流程"
        given = {str(k): pilot.desk.shield.restore(str(v)) for k, v in (params.get("with") or {}).items()} if isinstance(params.get("with"), dict) else {}
        if missing := [v.name for v in script.values if v.kind == "ask" and v.name in script.holes() and not given.get(v.name)]:
            return False, f"还要在 with 里写：{'、'.join(missing)}"
        values = {v.name: v.today(dt.date.today()) if v.kind == "date" else given.get(v.name, "") for v in script.values}
        if not script.free:
            pick = await pilot.choose(Card("confirm", f"AI 要运行你的流程“{script.name}”，可以吗？", "", tuple(f"{n}. {ln}" for n, ln in enumerate(script.lines(values), 1)),
                                           (("yes", "可以"), ("always", "以后都不用问"), ("no", "不要")), timeout_s=120))
            if pick == "always":
                await self.skills._bg(self._note_use, replace(script, free=True))
            if pick not in ("yes", "always"):
                return False, "用户没有同意"
        self._running.append(script.id)
        pilot.routine = script.name
        try:
            pilot.scripted = True
            out = await self._play(script, values, pilot, help_=False)
        finally:
            self._running.remove(script.id)
            pilot.scripted = False
        return out.state == "done", out.note

    # ------------------------------------------------------------------ step by step
    async def _play(self, script: Script, values: dict[str, str], pilot: Pilot, *, guide: bool = False, help_: bool = True) -> Outcome:
        from ..agent.pilot import Interrupted, Outcome

        steps, n, changes = script.steps, 0, {}
        lines = script.lines(values)
        while n < len(steps):
            a, line = filled(steps[n], values), lines[n]
            try:
                await pilot.clear()
                if help_ and pilot.queue.wish():  # the user wants something else from here on
                    if not pilot.has_model():
                        pilot.queue.drain()
                        return Outcome("stopped", f"在第 {n + 1} 步“{line}”前停下了。还没有选择模型，听不懂新的要求")
                    return await pilot.work(CHANGE.format(name=script.name, steps=_numbered(lines), done=n), quiet=False)
                pilot.ui.state("acting", f"{n + 1}/{len(steps)} {line}")
                trouble, step = await self._do(a, pilot, lines[n - 1] if n and guide else "", guide=guide)
                if trouble:
                    pilot.ui.step(f"{n + 1}/{len(steps)} {line}：{trouble}", "failed")
                    if not help_:
                        rest = _numbered(lines[n:], n + 1)
                        return Outcome("failed", f"流程做到第 {n + 1} 步停下了：{trouble}。没做的步骤：\n{rest}")
                    if guide or not pilot.has_model():
                        return Outcome("failed", f"停在第 {n + 1} 步“{line}”：{trouble}")
                    done = len(pilot.trail)
                    out = await pilot.work(HELP.format(name=script.name, steps=_numbered(lines), done=n, no=n + 1, line=line, why=trouble), tuple(_plan(filled(x, values)) for x in steps), quiet=True)
                    if out.state != "done":
                        return Outcome(out.state, f"停在第 {n + 1} 步“{line}”：{out.note or trouble}")
                    if new := tidy(steps_of(pilot.trail[done:], self.desk.shield.rules)):
                        changes[n] = new
                else:
                    pilot.ui.step(f"{n + 1}/{len(steps)} {line}", "ok", step.result.rect if step is not None and step.result else None)
                n += 1
                if step is not None:
                    await pilot.settled(step)
            except Interrupted:
                continue
        if changes and help_:
            await self._offer(script, changes, values, pilot)
        return Outcome("done", f"“{script.name}”做完了")

    async def _offer(self, script: Script, changes: dict[int, list[Act]], values: Mapping[str, str], pilot: Pilot) -> None:
        """What the model did instead may be the new way."""
        from ..agent.pilot import Card

        rows = []
        for n, new in sorted(changes.items()):
            rows += [f"第 {n + 1} 步 {script.steps[n].line()}", *(f"　改成：{a.line()}" for a in new)]
        if await pilot.choose(Card("confirm", f"“{script.name}”有几步变了，要更新流程吗？", "", tuple(rows), (("yes", "更新"), ("no", "不用")), timeout_s=120)) != "yes":
            return
        from .script import with_value

        steps: list[Act] = []
        for n, a in enumerate(script.steps):
            new = changes.get(n)
            if new is not None:
                for v in script.values:  # the texts of today stand for the same values
                    if len(values.get(v.name, "")) >= 2 and f"{{{v.name}}}" in a.text + (a.what.name if a.what else ""):
                        new = with_value(new, values[v.name], v.name)
            steps += [a] if new is None else new
        await self.skills._bg(self._note_use, replace(script, steps=steps))

    async def _do(self, a: Act, pilot: Pilot, before: str, *, guide: bool) -> tuple[str, Any]:
        """(what went wrong, the step that still has to settle)"""
        from ..agent.pilot import REFUSED, Card, Stopped

        if a.note and not a.text:
            return a.note, None
        if a.do == "you" or (guide and a.what is None and a.do != "open"):
            what = a.text if a.do == "you" else a.line()
            pick = await pilot.choose(Card("pick", "这一步请你来做", what, options=(("yes", "做好了"), ("no", "停下")), timeout_s=900))
            if pick != "yes":
                raise Stopped("停下了")
            return "", None
        if a.do == "say":
            out = await self.skills.handle(a.text, pilot)
            if out is None:
                if not pilot.has_model():
                    return "这一步要用 AI，还没有选择模型", None
                out = await pilot.work(a.text)
            if out.state == "stopped":
                raise Stopped(out.note)
            return ("" if out.state == "done" else out.note or "没有做成"), None
        if a.do == "open":
            return await self._open(a, pilot), None
        if a.do in ("url", "tool", "shell"):
            cmd = {"url": lambda: ActionCommand("open_url", {"text": a.text}, "script"), "tool": lambda: ActionCommand("tool", {"name": a.tool, "params": a.params}, "script"),
                   "shell": lambda: ActionCommand("run_shell", {"command": a.text}, "script")}[a.do]()
            step = await pilot.follow(cmd)
            if step.note == REFUSED:
                raise Stopped("你没有同意，流程停下了")
            return ("" if step.ok else step.note or "没有做成"), step if step.ok else None
        for attempt in (1, 2, 3):
            found = await self._look_for(a, pilot)
            if isinstance(found, str):
                return found, None
            obs, c = found
            if guide or pilot.mode(obs) == "guide":
                await self._show(a, c, pilot, before)
                return "", None
            if a.state is not None and c is not None and c.checked == a.state:
                return "", None  # is already ticked
            cmds = await self._commands(a, c, obs, pilot)
            if isinstance(cmds, str):
                return cmds, None
            for cmd in cmds:
                step = await pilot.follow(cmd)
                if not step.ok:
                    break
            if step.ok:
                return "", step
            if step.note == REFUSED:
                raise Stopped("你没有同意，流程停下了")
            code = step.result.code if step.result else "gone"
            if attempt == 3 or code not in ("gone", "changed", "mismatch", "focus_lost", "own_focus"):
                break
        return step.note or "没有做成", None

    async def _commands(self, a: Act, c: Control | None, obs: Observation, pilot: Pilot) -> list[ActionCommand] | str:
        at = {"control": c} if c is not None else {}
        if a.do == "press":
            return [ActionCommand("press", {"keys": list(a.keys), "times": a.times, **at}, "script")]
        if a.do == "scroll":
            return [ActionCommand("scroll", {"dir": a.text or "down", "amount": 3 * a.times, **at}, "script")]
        if a.do == "type":  # goes after what is there already
            return [ActionCommand("press", {"keys": ["ctrl", "end"], **at}, "script"), ActionCommand("type", {"text": a.text}, "script")]
        if a.do == "drag":
            assert a.to is not None
            end, why = await pilot.do(find, a.to, obs.controls, self.desk.locator.path)
            return [ActionCommand("drag", {"from": at, "to": {"control": end}}, "script")] if end is not None else why
        return [ActionCommand(a.do, {**at, **({"text": a.text} if a.do == "fill" else {})}, "script")]

    # ------------------------------------------------------------------ windows
    async def _open(self, a: Act, pilot: Pilot) -> str:
        """Make sure the program is there. It is not brought to the front when it runs already."""
        exe = a.place.exe if a.place else ""

        def windows() -> list[WindowInfo]:
            own = set(self.desk.own_windows())
            if exe:
                return [w for w in self.desk.api.windows() if w.exe == exe and w.hwnd not in own]
            return self.skills.programs.windows_of(a.text)

        end = self.desk._clock() + self._patience(a) if a.wait else 0.0
        while not (hit := await pilot.hands(windows)) and self.desk._clock() < end:
            await pilot.hands(self.desk._sleep, POLL_S)
        if hit:
            return ""
        if a.wait:
            return f"“{a.text}”没有打开"
        step = await pilot.follow(ActionCommand("open_app", {"text": a.text}, "script"))
        return "" if step.ok else step.note or f"没有打开“{a.text}”"

    @staticmethod
    def _patience(a: Act) -> float:
        return min(90.0, max(PATIENCE_S, 2 * a.pause + 3))

    def _window(self, p: Place) -> tuple[WindowInfo | None, str]:
        own = set(self.desk.own_windows())
        windows = [w for w in self.desk.api.windows() if w.hwnd not in own]
        found = fitting(p, windows) if p.title else fitting(p, [w for w in self.desk.api.windows(True) if w.hwnd not in own and not w.title])
        if not found:
            return None, f"没有找到“{p.title or p.app}”这个窗口"
        w = found[0]
        if not self.desk.api.is_enabled(w.hwnd):
            top = next((x for x in windows if x.pid == w.pid and x.hwnd != w.hwnd and self.desk.api.is_enabled(x.hwnd)), None)
            return None, f"弹出了“{top.label}”，要先处理" if top else f"“{w.label}”现在不能操作"
        return w, ""

    async def _look_for(self, a: Act, pilot: Pilot) -> tuple[Observation, Control | None] | str:
        """The window and the control of a step, as soon as they are there."""
        start = self.desk._clock()
        patience, why, turned = self._patience(a), "", False
        if a.place is None:
            obs = await pilot.hands(self.desk.observe, local=True, pictures=False)
            return obs, None
        while True:
            w, why = await pilot.hands(self._window, a.place)
            if w is None and why.startswith("弹出") and self.desk._clock() - start > 1.0:
                return why  # it does not go away by itself
            if w is not None:
                try:
                    obs = await pilot.hands(self.desk.observe, hwnd=w.hwnd, local=True, pictures=False)
                except OSError as exc:
                    obs, why = None, str(exc)
                if obs is not None and a.place.host and w.exe in BROWSER_EXES and obs.url and host_of(obs.url) != a.place.host:
                    why = f"浏览器里现在是 {host_of(obs.url)}，不是 {a.place.host}"
                elif obs is not None:
                    if a.what is None:
                        return obs, None
                    c, why = await pilot.do(find, a.what, obs.controls, self.desk.locator.path)
                    if c is not None and c.enabled:
                        return obs, c
                    if c is not None:
                        why = f"{a.what.label}是灰色的，点不了"
                    elif obs.scrollers and not turned and self.desk._clock() - start > patience * 0.25:
                        turned = True
                        if (hit := await self._scroll_to(a, w.hwnd, obs, pilot)) is not None:
                            return hit
            if self.desk._clock() - start > patience:
                return why
            await pilot.hands(self.desk._sleep, POLL_S)

    async def _scroll_to(self, a: Act, hwnd: int, obs: Observation, pilot: Pilot) -> tuple[Observation, Control] | None:
        """It may be further down in a list. Only where scrolling needs no mouse."""
        assert a.what is not None
        pane = max(obs.scrollers, key=lambda c: (c.rect[2] - c.rect[0]) * (c.rect[3] - c.rect[1]))
        await pilot.hands(self.desk.background.scroll, pane, "up", 90)
        for _ in range(25):
            obs = await pilot.hands(self.desk.observe, hwnd=hwnd, local=True, pictures=False)
            c, _why = await pilot.do(find, a.what, obs.controls, self.desk.locator.path)
            if c is not None and c.enabled:
                return obs, c
            if not await pilot.hands(self.desk.background.scroll, pane, "down", 3):
                break
        return None

    async def _show(self, a: Act, c: Control | None, pilot: Pilot, before: str) -> None:
        """Guide mode: point at it and wait for the user."""
        from ..agent.pilot import Card, Stopped

        if c is None or a.do in ("press", "drag", "scroll"):
            if await pilot.choose(Card("pick", "这一步请你来做", a.line(), options=(("yes", "做好了"), ("no", "停下")), timeout_s=900)) != "yes":
                raise Stopped("停下了")
            return
        text = {"fill": f"在这里填：{a.text}", "type": f"在这里接着写：{a.text}", "double_click": "双击这里", "right_click": "用右键点这里"}.get(a.do, f"点这里：{c.name}")
        pilot.ui.annotate("circle", c.rect, text)
        await pilot.watch(c.rect)


def _numbered(lines: list[str], first: int = 1) -> str:
    return "\n".join(f"{n}. {ln}" for n, ln in enumerate(lines, first))


def _plan(a: Act) -> str:
    """The step the way a plan is written, for the check whether something belongs to it."""
    return f"{a.line()} | {a.what.name if a.what else ''} | {'+'.join(a.keys) or a.text}"


def _private(text: str) -> bool:
    from ..safety.privacy import find_numbers

    return bool(find_numbers(text))


__all__ = ["Flows", "fill_in"]
