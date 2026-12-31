"""The task loop: look, ask the model for up to five steps, do them, prove the effect, look again.

The user stays in charge at every moment. Speaking freezes the hands, a new instruction reaches the
model with the very next request, moving the mouse suspends the task, and nothing sensitive happens
without a yes. The goal and the progress survive all of that.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, TypeVar

from ..actions.desk import APP_NAMES, ActResult, Desk, Located, Observation, app_name
from ..actions.marks import Shot
from ..actions.screen_feed import Rect
from ..actions.step_parser import StepEvent, StepParser
from ..actions.takeover import Takeover
from ..llm.errors import ModelError
from ..llm.router import ONE_STEP, Crew, simple
from ..safety.apps import TERMINAL_EXES, stricter
from ..safety.gate import READ_ONLY, Decision, Gate, Scene, Target, describe, sensitivity
from ..skills.sound import names_near
from ..types import ActionCommand
from ..workflows.trail import Trace
from .ahead import MAX_AHEAD, to_command
from .dialogue import FIRST, GUIDE_RULE, PLAN_RULE, Dialogue, system_prompt
from .progress import EFFECT, POINTER, Step, Verdict, judge, may_repeat, signature
from .steering import Instruction, SteeringQueue, classify, says_again, says_nothing

T = TypeVar("T")
_END = object()
_WHERE = re.compile(r"在哪|哪里|哪儿|什么地方|怎么(?:弄|设|做|用|找|打开|关|改|加|调|切|开|操作|进|才能)|如何|教我|教教我|指给我|指一下|圈出来|where is|how (?:do|can|to)", re.I)
_DO_IT = re.compile(r"帮我|给我(?!指|圈|看)|替我|请你?(?:把|打开|点)|直接")
# "在哪" inside a message or a search is content, not a question to us.
_TELLS = re.compile(r"^(?:[给跟向].{1,16}?(?:发|说|留|回|讲)|告诉|问(?!题)|回复|搜(?:索|一下)|查(?:一下|询)|输入(?!法|框)|写(?:一|个|封|上)|发(?:消息|邮件|微信|给)|翻译|把)")
_PROGRAM = re.compile(r"软件|程序|应用|客户端|工具|播放器|浏览器|打开|启动|切换?到|想(?:听|看|写|玩|剪|画|聊|录)|\bapp\b|\bopen\b", re.I)
MOST_PROGRAMS = 60  # names of installed programs in one request
BACK_AFTER_TAKEOVER = "用户刚才自己动手操作过，画面可能和之前不同，请按现在的画面继续。"
REFUSED = "用户没有同意"
NO_WINDOW = frozenset({"tool", "run_shell", "open_app", "open_url", "wait"})  # do not depend on what is on the screen


def asks_where(goal: str) -> bool:
    """Does the user want to be shown something instead of having it done?"""
    return bool(_WHERE.search(goal)) and not _DO_IT.search(goal) and not _TELLS.match(goal.strip())


def join(first: str, more: str) -> str:
    """Two parts of one sentence with a pause in between."""
    return f"{first.rstrip(' 。.，,')}，{more.lstrip(' ，,')}"


class Interrupted(Exception):
    """The current turn is over: a new instruction, a pause or a takeover."""


class Stopped(Exception):
    pass


@dataclass(frozen=True)
class Card:
    """A question with buttons. It never takes the focus and never listens to the Enter key."""

    kind: str  # confirm | plan | privacy | budget | pick
    title: str
    detail: str = ""
    lines: tuple[str, ...] = ()
    options: tuple[tuple[str, str], ...] = (("yes", "允许"), ("no", "拒绝"))
    button_only: bool = False  # a spoken yes is not enough
    timeout_s: float = 60.0
    code: bool = False  # the detail is a command, to be shown letter by letter


class PilotUI:
    """What the loop shows to the user. Every method may be overridden; the base class stays silent."""

    def state(self, name: str, detail: str = "") -> None: ...
    def step(self, text: str, status: str, rect: Rect | None = None) -> None: ...
    def say(self, text: str) -> None: ...
    def ask(self, question: str) -> None: ...
    def task(self, title: str, state: str, note: str = "") -> None: ...
    def retitle(self, title: str) -> None: ...
    def understood(self, goal: str) -> None: ...  # how the model puts what the user wants
    def annotate(self, shape: str, rect: Rect | None, text: str = "", number: int = 0) -> None: ...
    def numbers(self, items: list[tuple[int, Rect]]) -> None: ...  # an empty list hides them
    def heard(self, ins: Instruction) -> None: ...
    def metrics(self, data: dict[str, Any]) -> None: ...
    def remember(self, key: str, value: Any) -> None: ...

    async def choose(self, card: Card) -> str:
        """Id of the chosen option, "" when nobody answered in time."""
        return ""


@dataclass
class PilotSettings:
    mode: str = "drive"  # drive | plan | guide
    think: str = "auto"  # fast | auto | careful: who takes the first look at a wish, see `Pilot._deep`
    max_turns: int = 36
    token_limit: int = 0  # per task, 0 = no limit
    max_zooms: int = 2
    hold_limit_s: float = 12.0
    loading_limit_s: float = 10.0
    answer_limit_s: float = 900.0


@dataclass(frozen=True)
class Outcome:
    state: str  # done | failed | stopped
    note: str = ""


@dataclass
class TurnEnd:
    kind: str = ""  # "" | done | fail | ask | zoom | plan | failed | escalate
    text: str = ""
    box: Rect | None = None


@dataclass
class PlanGuard:
    """The user has said yes to these steps, or to one action asked for word for word. What else it takes is done without another question."""

    lines: tuple[str, ...] = ()
    each: bool = False  # ask before every step


class Pilot:
    def __init__(self, desk: Desk, ui: PilotUI, model: Callable[[], Any], *, strong: Callable[[], Any] | None = None, gate: Gate | None = None,
                 skills: Any = None, settings: PilotSettings | None = None, crew: Callable[[], Crew | None] = lambda: None) -> None:
        self.desk, self.ui, self._model, self._strong, self._crew = desk, ui, model, strong, crew
        self.gate = gate or Gate(rules=desk.shield.rules)
        self.skills, self.settings = skills, settings or PilotSettings()
        self.queue = SteeringQueue(self._on_instruction)
        self.past: list[str] = []
        self.also: dict[str, str] = {}  # goal -> what another recognizer heard
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hands")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._interrupt, self._go, self._news = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self._go.set()
        self._free = asyncio.Event()  # not set while the user is speaking
        self._free.set()
        self._hold_timer: asyncio.TimerHandle | None = None
        self._stopping = ""
        self._taken: Takeover | None = None
        self._remark = ""
        self._plan: PlanGuard | None = None
        self._guide_once = False
        self._steps: list[Step] = []
        self._raw: list[str] = []
        self._before: Any = None
        self._talk: Dialogue | None = None
        self._times: dict[str, float] = {}
        self._share_out(None)
        self.tokens = {"in": 0, "out": 0, "cached": 0, "calls": 0}
        self.trail: list[Trace] = []  # what was done in this task, to do it again without a model
        self.scripted = False  # the user has agreed to a whole routine, its steps need no plan of their own
        self.routine = ""  # the saved routine that ran in this task
        self.has_model: Callable[[], bool] = lambda: True
        self._quiet = False
        self._goal = ""
        self.started: tuple[str, ...] = ()  # what shortcuts have done of this task, before a model took over
        self.halfway = False  # a shortcut with several steps is not at its end yet
        self.trouble = ""  # why it did not get further
        self._asking = False  # the user was asked something, so even "好" is an answer
        self._alone = False  # a shortcut is running, without a model that could make sense of a remark
        desk.monitor.on_takeover = self._taken_from_thread

    # ================================================================== what the outside calls (event loop thread)
    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    @property
    def asking(self) -> bool:
        """The task waits for an answer in words."""
        return self._asking

    @property
    def dictating(self) -> bool:
        return self.skills is not None and self.skills.dictating

    async def prepare(self) -> None:
        """The user is about to say something: get everything ready in the meantime."""
        if not self.busy:
            await self.do(self.desk.prefetch)
            warm = getattr(self._model(), "warm_up", None)
            if warm is not None:
                await warm()

    async def submit(self, text: str, *, source: str = "text") -> None:
        """A sentence from the user. Starts a task, or steers the one that is running."""
        self._loop = asyncio.get_running_loop()
        text = (text or "").strip()
        if not text:
            self.hold(False)
            return
        if self.busy:
            if self.dictating:
                self.skills.dictated(text, source, self)
                return
            if source == "voice" and self.in_passing(text):
                self.hold(False)
                return
            if classify(text)[0] == "correct" and self.skills is not None and await self.skills.aside(text, self):
                self.hold(False)  # volume, media keys: does not concern the task
                return
            self.queue.put(text, source=source)
            self.hold(False)
            return
        self.hold(False)
        kind, payload = classify(text)
        if kind in ("stop", "pause", "resume"):
            self.ui.state("idle", "现在没有在做的任务")
            return
        if source == "voice" and kind == "correct" and says_nothing(text):
            return  # "好的，谢谢" after a task is not the next task
        self._start(payload if kind in ("after", "replace") else text, source)

    def in_passing(self, text: str) -> bool:
        """Heard while working, but nothing that should change the work."""
        return not self._asking and classify(text)[0] == "correct" and (says_nothing(text) or (self._alone and says_again(text, self._goal)))

    @property
    def untouched(self) -> bool:
        """The model is still looking and thinking, nothing has been done: more words can still belong to the same sentence."""
        return self.busy and not (self._alone or self.trail or self._steps or self._asking or self.paused or self._stopping)

    def go_on_saying(self, text: str) -> None:
        """The user only took a breath. The goal gets longer and is looked at anew."""
        self.queue.push(Instruction(text, "more", "voice"))
        self.hold(False)

    def stop(self, reason: str = "") -> None:
        if self.busy:
            self._stopping = reason or "已停下"
            self._break()
            self._go.set()
            self._news.set()

    def pause(self) -> None:
        if self.busy:
            self._go.clear()
            self._break()
            self.ui.state("paused", "已暂停，说“继续”接着做")

    def resume(self) -> None:
        if not self._go.is_set():
            if self._taken is not None:
                self._remark, self._taken = BACK_AFTER_TAKEOVER, None
            self._go.set()
            self.ui.state("working")

    def hold(self, on: bool) -> None:
        """The user began to speak: freeze at once. Released when it was only noise or the text has arrived."""
        if self._hold_timer is not None:
            self._hold_timer.cancel()
            self._hold_timer = None
        if on and self.busy and not self.dictating:
            self._free.clear()
            self.desk.hold(True)
            self._hold_timer = asyncio.get_running_loop().call_later(self.settings.hold_limit_s, self.hold, False)
        else:
            self._free.set()
            self.desk.hold(False)

    async def close(self) -> None:
        self.stop()
        if self._task is not None:
            await asyncio.wait({self._task}, timeout=5)
        self._thread.shutdown(wait=False, cancel_futures=True)

    async def wait(self) -> None:
        while self.busy:
            assert self._task is not None
            await asyncio.wait({self._task})

    # ================================================================== interruptions
    def _on_instruction(self, ins: Instruction) -> None:
        self.ui.heard(ins)
        if ins.kind == "stop":
            self.stop()
        elif ins.kind == "pause":
            self.pause()
        elif ins.kind == "resume":
            self.resume()
        elif ins.kind != "after":
            self._break()
            self._news.set()
            self.resume()

    def _break(self) -> None:
        self._interrupt.set()
        self.desk.abort()

    def _taken_from_thread(self, t: Takeover) -> None:
        self.desk.abort()
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._on_taken, t)

    def _on_taken(self, t: Takeover) -> None:
        if self.busy and not self._stopping:
            self._taken = t
            self._go.clear()
            self._break()
            self.ui.state("taken", t.message)

    async def race(self, work: Awaitable[T]) -> T:
        """Await something that may be dropped the moment the user interrupts."""
        task, brk = asyncio.ensure_future(work), asyncio.ensure_future(self._interrupt.wait())
        try:
            await asyncio.wait({task, brk}, return_when=asyncio.FIRST_COMPLETED)
            if self._interrupt.is_set() or not task.done():
                raise Interrupted
            return task.result()
        finally:
            brk.cancel()
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=1)

    async def do(self, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
        """Run blocking desktop work in the one thread that owns the hands."""
        return await asyncio.get_running_loop().run_in_executor(self._thread, partial(fn, *args, **kw))

    async def _clear_to_go(self) -> None:
        while True:
            if self._stopping:
                raise Stopped(self._stopping)
            if not self._go.is_set():
                await self._go.wait()
            elif not self._free.is_set() and not self._interrupt.is_set():
                await self._race_quietly(self._free.wait())
            else:
                break
        self._interrupt.clear()
        if self.desk.cancelled:
            await self.do(self.desk.resume)

    async def _race_quietly(self, work: Awaitable[Any]) -> None:
        try:
            await self.race(work)
        except Interrupted:
            pass

    # ================================================================== a task from start to end
    def _start(self, goal: str, source: str) -> None:
        self._stopping, self._taken, self._remark, self._plan = "", None, "", None
        self._interrupt.clear()
        self._go.set()
        self._guide_once = False
        self._task = asyncio.ensure_future(self._run(goal, source))

    def _share_out(self, team: Crew | None) -> None:
        """Start values for a cloud and a local model working together."""
        self._team = team
        self._who: Any = None  # the model that gets the current picture
        self._local = False  # the local model leads
        self._cut = False  # the cloud cannot be reached
        self._private = self._hidden = False  # this window, or one before it, is not for the cloud
        self._keep: set[str] = set()  # programs that the user wants to show to the local model only
        self._ahead: list[str] = []  # steps the cloud announced for the next pictures
        self._coming: list[str] = []
        self._proven = True

    async def _run(self, goal: str, source: str) -> None:
        self.tokens = {"in": 0, "out": 0, "cached": 0, "calls": 0}
        self.trail, self.scripted, self.routine, self._quiet = [], False, "", False
        self._goal, self._asking, self._alone, self._meaning = goal, False, True, ""
        self.started, self.halfway, self.trouble = (), False, ""
        self._looked: dict[str, str] = {}  # windows of this task that are not for everybody, and their kind
        self.gate.new_task()
        self._share_out(None)
        await self.do(self.desk.begin_task)
        self.desk.monitor.start()
        self.ui.task(goal, "running")
        out = Outcome("failed", "")
        try:
            handled = await self._shortcut(goal, source) if self.skills is not None else None
            out = handled if handled is not None else await self._work(goal, spoken=source == "voice")
        except Stopped as exc:
            out = Outcome("stopped", str(exc))
        except Interrupted:
            out = Outcome("stopped", self._stopping or "已停下")
        except ModelError as exc:
            out = Outcome("failed", str(exc))
        except OSError as exc:
            out = Outcome("failed", str(exc) or type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - a bug must not take the whole program down
            print(f"[SuiSheng] Task failed: {type(exc).__name__}: {exc}", flush=True)
            out = Outcome("failed", f"出了点意外：{type(exc).__name__}")
            if __debug__ and isinstance(exc, AssertionError):
                raise
        finally:
            await self.do(self.desk.end_task)
            self.desk.monitor.stop()
        goal = self._goal  # more may have been said since the beginning
        said = goal if self._hidden else self._meaning or goal  # "它" in the next sentence is easier to find in this one
        self.past = [*self.past, f"{said[:80]}（{ {'done': '完成', 'failed': '没做成', 'stopped': '中途停下'}[out.state] }{'：' + out.note[:80] if out.note and not self._hidden else ''}）"][-3:]
        self.ui.metrics({"tokens": dict(self.tokens)})
        self.ui.task(goal, out.state, out.note)
        self.ui.state("idle")
        self.queue.drain()
        if out.state == "stopped":
            self.queue.clear()  # "stop" also means the things that were lined up
        following = self.queue.next_task()
        if following is not None:
            self._start(following.text, following.source)

    async def _shortcut(self, goal: str, source: str) -> Outcome | None:
        """Things this computer can do without any model."""
        try:
            return await self.skills.handle(goal, self, source)
        except Interrupted:
            if self.halfway and self.has_model():  # the sentence may be about what is being done, and there is more to do
                await self._clear_to_go()
                return None
            if self.queue.defer():  # the next sentence came while this one was being carried out
                self._interrupt.clear()
                return Outcome("done", "")
            await self._clear_to_go()
            return None

    # ------------------------------------------------------------------ for the skills: one action, asked for word for word
    async def hands(self, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
        """Like `do`, but ends the shortcut when the user has interrupted."""
        res = await self.do(fn, *args, **kw)
        if self._interrupt.is_set():
            raise Interrupted
        return res

    async def allow(self, what: str, *, mode: str = "", every: bool = True) -> Outcome | None:
        """The operation mode applies to shortcuts as well. Returns an outcome when it must not happen."""
        mode = mode or self.settings.mode
        if mode == "guide":
            w = self.desk.api.info(self.desk.target) if self.desk.target and self.settings.mode != "guide" else None
            return Outcome("failed", (f"“{app_name(w)}”设成了只引导" if w else "现在是画圈引导模式") + "，我不动手。需要的话先切到接管模式")
        if (mode == "plan" and not self.scripted) or (every and self.gate.level == "every"):
            pick = await self.choose(Card("plan", "要执行吗？", lines=(what,), options=(("all", "执行"), ("no", "取消"))))
            if pick != "all":
                return Outcome("stopped", "没有执行")
        self._plan = PlanGuard()
        return None

    async def direct(self, cmd: ActionCommand, *, literal: bool = False) -> tuple[Outcome, str]:
        """Do exactly this and say how it went, with the code of the problem.

        Sensitive actions are still confirmed. `literal` text needs no plan because it is the user's own.
        """
        obs = self.desk.obs
        mode = self.mode(obs)
        if mode == "guide" or (mode == "plan" and not literal and not self.scripted):
            where, scene = await self.hands(self.desk.locate, cmd.args), await self.hands(self.desk.scene)
            # When the gate is going to ask anyway, that one card is enough.
            if mode == "guide" or self.gate.decide(cmd, where.target, scene).allowed:
                if (no := await self.allow(describe(cmd, where.target, scene), mode=mode, every=False)) is not None:
                    return no, "mode"
        self._plan = PlanGuard()
        step = await self._perform(cmd, obs)
        self.ui.step(step.text, "ok" if step.ok else "failed", step.result.rect if step.result else None)
        state = "done" if step.ok else "stopped" if step.note == REFUSED else "failed"
        return Outcome(state, step.note), step.result.code if step.result else ""

    # ------------------------------------------------------------------ for saved routines
    async def clear(self) -> None:
        """Go on only when nothing stands in the way: not paused, nobody speaking. Raises when the user wants to stop."""
        await self._clear_to_go()

    async def follow(self, cmd: ActionCommand) -> Step:
        """One step the user has agreed to as part of a routine. Sensitive ones are still confirmed."""
        self._plan = PlanGuard()
        self._before = None
        return await self._perform(cmd, self.desk.obs)

    async def settled(self, step: Step) -> None:
        await self._settle(step)

    async def watch(self, rect: Rect) -> None:
        """Wait until the user has clicked there."""
        await self._watch_user(rect)
        self._remark = ""

    async def work(self, goal: str, lines: tuple[str, ...] = (), *, quiet: bool = False) -> Outcome:
        """Let the model do something. `lines` is a plan the user has agreed to."""
        self._quiet = quiet
        try:
            return await self._work(goal, PlanGuard(lines) if lines else None)
        finally:
            self._quiet, self._remark = False, ""

    async def question(self, text: str) -> str:
        """Ask for something in words and wait for the answer."""
        self.ui.ask(text)
        self.ui.state("asking", text)
        self.desk.monitor.disarm()
        self._news.clear()
        self._asking = True
        try:
            await asyncio.wait_for(self._news.wait(), self.settings.answer_limit_s)
        except TimeoutError:
            raise Stopped("没有等到回答，先停下了") from None
        finally:
            self._asking = False
        await self._clear_to_go()
        return next((i.text for i in reversed(self.queue.drain()) if i.kind in ("correct", "replace")), "")

    # ------------------------------------------------------------------ the loop
    async def _work(self, goal: str, plan: PlanGuard | None = None, *, spoken: bool = False) -> Outcome:
        self._model()  # raises when none is set up
        self._alone = False
        team = self._crew()
        self._share_out(team if team is not None and team.helper is not None else None)
        self._local = self._team is not None and simple(goal)
        self._plan, self._guide_once = plan, plan is None and asks_where(goal)
        near, installed = await self.do(self._software, goal) if self.skills is not None else ((), ())
        talk = self._talk = Dialogue(goal, "", tuple(self.past), spoken=spoken, begun=self.started, also=self.also.pop(goal, ""), near=near, programs=installed)
        self._remark = self._remark or self.trouble
        tools, rules = self.skills.prompt() if self.skills else "", {}
        last: Observation | None = None
        zoom: Rect | None = None
        claim, stuck, empty, repeats, prev_sig, strong = "", 0, 0, 0, "", False
        limit, turns = self.settings.token_limit, self.settings.max_turns  # both grow when the user says "go on"
        zooms: dict[tuple[int, int], int] = {}
        for turn in range(1, 10_000):
            try:
                await self._clear_to_go()
                self._steering(talk)
                if turn > turns:
                    if not await self._go_on(f"已经做了 {turn - 1} 轮，还没有完成"):
                        return Outcome("stopped", "步骤太多，先停下了")
                    turns += self.settings.max_turns
                if limit and self.tokens["in"] + self.tokens["out"] > limit:
                    if not await self._go_on(f"这个任务已经用了 {self.tokens['in'] + self.tokens['out']} 个 token，到了你设的上限"):
                        return Outcome("stopped", "到了用量上限，先停下了")
                    limit *= 2
                was_private = self._private
                self._who = self._pick()
                obs = await self._observe(zoom)
                zoom, order, trouble = None, "", False
                verdict = Verdict("ok")
                if last is not None and (self._steps or self._raw):
                    obs, verdict = await self._effect(last, obs)
                    # What happens in a private window stays here, also what it says after a step from outside.
                    talk.add("\n".join(self._raw), self._result(self._steps, Verdict("ok") if self._private and not was_private else verdict), private=was_private)
                    sig = signature(self._steps)
                    repeats = repeats + 1 if sig and sig == prev_sig else 0
                    prev_sig = sig
                    bad = verdict.stuck or repeats >= 2 or any(not s.ok for s in self._steps)
                    stuck, trouble = stuck + 1 if bad else 0, bad or verdict.kind == "switched"
                    if stuck >= 5:
                        return Outcome("failed", f"换了几种办法还是不行，卡在：{next((s.text for s in reversed(self._steps) if s.cmd.verb in EFFECT), '看不懂的画面')}")
                self._steps, self._raw = [], []
                if self._team is not None:
                    if trouble and (self._ahead or self._local):
                        obs = await self._hand_over(obs)
                    if self._ahead:
                        line = self._ahead[0]
                        mode = self.mode(obs)
                        if self._private or mode == "guide" or (mode == "plan" and self._plan is None):
                            self._ahead.clear()
                        elif (cmd := to_command(line, obs)) is not None and cmd.verb == "done":
                            self._ahead.clear()
                            if self._proven:
                                return self._finish(str(cmd.args.get("text") or ""), "done")
                            claim = "done"
                        elif cmd is not None:
                            self._ahead.pop(0)
                            self._before, last, claim = None, obs, ""
                            await self._command(cmd, obs, mode, talk, [])
                            if acted := [s for s in self._steps if s.cmd.verb in EFFECT]:
                                self._proven = self._proven and all(s.sure for s in acted)
                                await self._settle(acted[-1])
                            continue
                        elif self._team.quick:
                            order, self._who = self._ahead.pop(0), self._team.helper
                            obs = await self._observe()
                        else:
                            self._ahead.clear()
                helping = self._team is not None and self._who is self._team.helper
                remarks = [ONE_STEP.format(step=_plan_text(order))] if order else []
                remarks += [self._remark] if self._remark else []
                self._remark = ""
                if claim:
                    remarks.append("你刚才说已经完成。请看图确认：确实达成就输出 done，否则接着做。")
                if verdict.kind == "switched":
                    remarks.append(f"现在前面是另一个窗口。目标没有变：{talk.aim}。如果是跑偏了，先回到原来的窗口再接着做。")
                if empty:
                    remarks.append("上一次没有给出可以执行的动作。目标达成就输出 done，否则给出下一步。")
                if stuck >= 2:
                    remarks.append("已经几次没有效果了，请换一种完全不同的办法。")
                fresh = not talk.turns and plan is None and not order
                if fresh and (spoken or not simple(talk.goal)):
                    remarks.insert(0, FIRST)
                hard = stuck >= 2 or strong or (fresh and self._deep(talk.goal))
                mode = self.mode(obs)
                rule = GUIDE_RULE if mode == "guide" else PLAN_RULE if mode == "plan" and self._plan is None else ""
                extra: tuple[Shot, ...] = (replace(last.shots[0], name="before"),) if hard and last is not None and last.shots and last.policy == "send" and (helping or not was_private) else ()
                unit = (self._who.camera.normalized, self._team is not None and not helping)
                if unit not in rules:
                    rules[unit] = system_prompt(normalized=unit[0], tools=tools, team=unit[1])
                request = talk.request(obs, rule=rule, remark="\n".join(remarks), mode=mode, think=hard, extra=extra, system=rules[unit], local=helping or self._who.local)
                last, claim, strong = obs, "", False
                try:
                    end = await self._turn(talk, request, obs, mode, hard)
                except ModelError as exc:
                    if self._team is None or not await self._replace_model(exc, helping, goal):
                        raise
                    continue
                talk.seen()
                acted = [s for s in self._steps if s.cmd.verb in EFFECT]
                empty = 0 if acted or end.kind or any(not x.lstrip().startswith("goal") for x in self._raw) else empty + 1
                self._proven = all(s.sure for s in acted) and (self._proven or not order)
                if self._team is not None and not helping:
                    self._ahead = self._coming[:MAX_AHEAD] if end.kind == "" else []
                elif helping and not self._private and not self._cut:
                    if end.kind in ("fail", "escalate") or empty or (order and end.kind in ("ask", "zoom")) or (order and not acted):
                        await self._hand_over(None)
                        self._remark, empty, end = f"本机助手没有做成这一步：{_plan_text(order)}。" if order else "", 0, TurnEnd()
                    elif order and end.kind == "done":
                        end = TurnEnd()
                if empty >= 3:
                    return Outcome("failed", "模型没有给出可以执行的动作，可以换一个模型试试")
                if end.kind == "done":
                    if all(s.sure for s in acted):
                        return self._finish(end.text, "done")
                    claim = end.text or "done"
                elif end.kind == "fail":
                    return self._finish(end.text or "没有做成", "failed")
                elif end.kind == "ask":
                    await self._answer(talk, end.text)
                elif end.kind == "plan":
                    if not await self._approve(end.text, obs):
                        return Outcome("stopped", "计划没有执行")
                    if self._team is not None and self._plan is not None and not self._private:
                        self._ahead, self._remark, self._proven = list(self._plan.lines), "", False
                elif end.kind == "zoom" and end.box is not None:
                    key = (end.box[0] // 80, end.box[1] // 80)
                    zooms[key] = zooms.get(key, 0) + 1
                    if zooms[key] > self.settings.max_zooms:
                        self._remark = "这里已经放大过两次了。还是看不清就用 ask 问用户。"
                    else:
                        zoom = end.box
                elif end.kind == "escalate":
                    strong = True
                if acted:
                    await self._settle(acted[-1])
            except Interrupted:
                if self._stopping:
                    raise Stopped(self._stopping) from None
                if last is not None and (self._raw or self._steps):
                    talk.add("\n".join(self._raw), self._result(self._steps, Verdict("ok"), cut=True), private=self._private)
                self._steps, self._raw, claim = [], [], ""
                self._ahead.clear()
        return Outcome("failed", "")

    def _deep(self, goal: str) -> bool:
        """Is this worth a longer thought before the first step? A wish of several parts that is understood wrong costs more time than that."""
        how = self.settings.think
        return how == "careful" or (how == "auto" and not simple(goal))

    def _software(self, goal: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """What the model should know about this computer: names that sound like a part of the goal, and what is installed when it is about a program."""
        names = self.skills.programs.names()
        near = tuple(n for n in names_near(goal, [*names, *APP_NAMES.values()]) if n.lower() not in goal.lower())
        named = near or any(n.lower() in goal.lower() for n in names if len(n) >= 2)
        return near, tuple(names[:MOST_PROGRAMS]) if _PROGRAM.search(goal) and not named else ()

    # ------------------------------------------------------------------ a cloud and a local model together
    def _pick(self) -> Any:
        """Who gets the next picture."""
        t = self._team
        return t.helper if t is not None and (self._cut or (self._local and t.quick)) else self._model()

    async def _hand_over(self, obs: Observation | None) -> Any:
        """The local model or the plan got stuck: from here on the cloud model leads again."""
        self._ahead.clear()
        self._local = False
        if obs is None or self._team is None or self._private or self._cut or self._who is not self._team.helper:
            return obs
        self._who = self._model()
        return await self._observe()

    async def _replace_model(self, exc: ModelError, helping: bool, goal: str) -> bool:
        """One of the two models does not answer. Can the other one go on?"""
        if helping:
            if self._private or self._cut:
                return False  # nobody else may look at this window, or nobody else is there
            self.ui.state("working", "本地 AI 没有回应，改用云端")
            self._share_out(None)
            return True
        if not simple(goal):
            pick = await self.choose(Card("pick", "云端模型用不了", str(exc), options=(("local", "用本地 AI 接着做"), ("again", "再试一次"), ("no", "停下")), timeout_s=300))
            if pick != "local":
                return pick == "again"
        self.ui.state("working", "云端用不了，先用本地 AI")
        self._cut = True
        self._ahead.clear()
        return True

    @property
    def _stays_here(self) -> bool:
        """Results of tools are only read by a model on this computer."""
        who = self._who or self._model()
        return bool(who.local) and (self._team is None or self._private)

    def _finish(self, text: str, state: str) -> Outcome:
        if text and not self._quiet:
            self.ui.say(text)
        return Outcome(state, text)

    def _steering(self, talk: Dialogue) -> None:
        self._news.clear()
        answer, self._asking = self._asking, False
        for ins in self.queue.drain():
            self._ahead, self._local = [], False  # what was planned may no longer be what the user wants
            if ins.kind == "more":
                self._goal = talk.goal = join(talk.goal, ins.text)
                self._local, self._guide_once = self._team is not None and simple(self._goal), asks_where(self._goal)
                self.ui.retitle(self._goal)
            elif ins.kind == "replace":
                talk.retarget(ins.text)
                self._plan = None
                self._guide_once = asks_where(ins.text)
            elif ins.kind == "correct":
                (talk.overhear if ins.source == "voice" and not answer else talk.correct)(ins.text)

    def _result(self, steps: list[Step], verdict: Verdict, *, cut: bool = False) -> str:
        """The one or two sentences that replace the old picture in the history."""
        bad = next((s for s in steps if not s.ok), None)
        done = [s.text for s in steps if s.ok and s.cmd.verb in EFFECT]
        out: list[str] = []
        if cut:
            out.append(f"用户打断了。已经做完：{'、'.join(done) if done else '无'}。其余没有做。")
        elif bad is not None:
            out.append((f"做完了：{'、'.join(done)}。" if done else "") + f"{bad.text}没有做：{bad.note or '执行失败'}。它后面的动作都没有做。")
        out += [s.note for s in steps if s.ok and s.note]
        if verdict.text and not cut:
            out.append(verdict.text + "。")
        return "\n".join(out) or "已执行。"

    async def _go_on(self, why: str) -> bool:
        return await self.choose(Card("budget", "要继续吗？", why, options=(("yes", "继续"), ("no", "停下")), timeout_s=300)) == "yes"

    # ------------------------------------------------------------------ looking
    def mode(self, obs: Observation | None = None) -> str:
        """The stricter of what the user chose and what this window asks for."""
        w = self.desk.api.info(self.desk.target) if self.desk.target else None
        mode = "guide" if self._guide_once else self.settings.mode
        if w is not None:
            url = obs.url if obs is not None and obs.window.hwnd == w.hwnd else ""
            mode = stricter(mode, self.gate.rules.mode_for(w.exe, w.title, url, url_known=bool(url)))
        return mode

    async def _observe(self, zoom: Rect | None = None) -> Observation:
        model = self._who = self._who or self._model()
        self.desk.camera = model.camera
        self.ui.state("looking")
        t0 = time.perf_counter()
        shield = self.desk.shield
        obs = await self.do(self.desk.observe, local=model.local, zoom=zoom)
        if self._team is not None:
            helper = self._team.helper
            policy = shield.window_policy(obs.window.exe, obs.window.title, obs.url)
            self._private = policy != "send"
            if self._private and model is not helper and (policy == "black" or self._team.quick or obs.window.exe in self._keep):
                obs = await self._show_helper(zoom)
        for _ in range(2):
            if obs.policy == "send" or self._who.local:
                break
            exe, name = obs.window.exe, obs.app
            if obs.policy == "ask":
                pick = await self.choose(Card(
                    "privacy", f"可以把“{name}”的画面发给“{model.name}”吗？", "AI 要看到聊天窗口才能帮你操作。密码框和卡号会先涂黑。",
                    options=(("task", "这次可以"), ("always", "以后都可以"), *((("local", "只给本地 AI 看"),) if self._team is not None else ()), ("no", "不可以")), timeout_s=120))
            else:
                pick = await self.choose(Card(
                    "privacy", f"“{name}”按隐私设置不发给云端", "可以只对这个任务放行，或者改用本地模型。",
                    options=(("task", "这次放行"), ("no", "不放行")), button_only=True, timeout_s=120))
            if pick == "local":
                self._keep.add(exe)
                obs = await self._show_helper(zoom)
                break
            if pick not in ("task", "always"):
                raise Stopped(f"没有把“{name}”的画面发出去")
            self._private = False
            shield.allow_for_task(exe)
            if pick == "always":
                shield.settings.chats[exe] = "allow"
                self.ui.remember("chats", dict(shield.settings.chats))
            obs = await self.do(self.desk.observe, local=model.local, zoom=zoom)
        self._hidden = self._hidden or self._private
        if (kind := shield.rules.kind(obs.window.exe, obs.window.title, obs.url)) != "normal":
            self._looked[obs.app] = kind
        self._times["see_ms"] = (time.perf_counter() - t0) * 1000
        return obs

    async def _show_helper(self, zoom: Rect | None) -> Observation:
        """This window is only for the model on this computer."""
        assert self._team is not None
        self._who, self._ahead = self._team.helper, []
        self.desk.camera = self._who.camera
        return await self.do(self.desk.observe, local=True, zoom=zoom)

    async def _settle(self, step: Step) -> None:
        if self._before is None:
            return
        before, self._before = self._before, None
        t0 = time.perf_counter()
        await self.do(self.desk.settle, before, sure=step.sure)
        self._times["settle_ms"] = (time.perf_counter() - t0) * 1000
        if self._interrupt.is_set():
            raise Interrupted

    async def _effect(self, last: Observation, obs: Observation) -> tuple[Observation, Verdict]:
        """Compare before and after; wait for loading, and try a dead click once more in another way."""
        verdict = judge(last, obs, self._steps)
        end = time.monotonic() + self.settings.loading_limit_s
        while verdict.kind == "loading" and time.monotonic() < end:
            self.ui.state("waiting", "还在加载")
            seen = await self.do(self.desk.before_step)
            await self.do(self.desk.settle, seen, react_s=2.0, max_s=3.0)
            if self._interrupt.is_set():
                raise Interrupted
            obs = await self._observe()
            verdict = judge(last, obs, self._steps)
        acted = [s for s in self._steps if s.cmd.verb in EFFECT]
        if verdict.stuck and acted and acted[-1] is self._steps[-1] and may_repeat(acted[-1]) and not acted[-1].cmd.args.get("mouse"):
            step = acted[-1]
            assert step.result is not None
            where = await self.do(self.desk.find, step.result.name, step.result.rect)
            if where is not None:
                self._before = await self.do(self.desk.before_step)
                again = await self.do(self.desk.act, replace(step.cmd, args={**step.cmd.args, "mouse": True}), where)
                if again.ok:
                    await self._settle(replace(step, result=again))
                    obs = await self._observe()
                    verdict = judge(last, obs, self._steps)
                    if verdict.stuck:
                        verdict = Verdict("nothing", f"{step.text}试了两种点法都没有反应")
        return obs, verdict

    # ------------------------------------------------------------------ one request to the model
    async def _turn(self, talk: Dialogue, request: Any, obs: Observation, mode: str, hard: bool) -> TurnEnd:
        model = self._who or self._model()
        if hard and self._strong is not None and (self._team is None or model is not self._team.helper):
            model = self._strong()
        parser, end, plan, self._coming = StepParser(), TurnEnd(), [], []
        self._before = None
        self.ui.state("thinking")
        t0, first = time.perf_counter(), 0.0
        rings: list[Rect] = []
        act_ms = 0.0
        text: _Text | None = None
        async with _closing(self._stream(model, request)) as pieces:
            async for piece in pieces:
                first = first or (time.perf_counter() - t0) * 1000
                for ev in parser.flush() if piece is _END else parser.feed(piece):
                    await self._hands_free()
                    t1 = time.perf_counter()
                    if ev.kind in ("type_start", "type_text", "type_end"):
                        text, end = await self._text_event(ev, text, obs, mode)
                    elif ev.kind == "cmd" and ev.cmd is not None:
                        if ev.cmd.verb == "plan":
                            plan.append(str(ev.cmd.args["text"]))
                            self._raw.append(ev.cmd.raw)
                        elif ev.cmd.verb == "next":
                            self._coming.append(str(ev.cmd.args["text"]))
                            self._raw.append(ev.cmd.raw)
                        else:
                            end = await self._command(ev.cmd, obs, mode, talk, rings)
                    act_ms += (time.perf_counter() - t1) * 1000
                    if end.kind:
                        break
                if end.kind:
                    break
        self._account(model, first, (time.perf_counter() - t0) * 1000 - act_ms, act_ms)
        if not end.kind and getattr(model, "last_finish", "") == "length":
            self._remark = "上一次的输出太长，在中途断开了。请从断开的地方接着写，不要重复已经写好的部分。"
        if plan and end.kind in ("", "done"):
            return TurnEnd("plan", "\n".join(plan))
        if rings and mode == "guide" and end.kind == "":
            await self._watch_user(rings[-1])
        return end

    def _account(self, model: Any, first: float, model_ms: float, act_ms: float) -> None:
        u = getattr(model, "last_usage", None) or {}
        cached = u.get("cached") or 0
        if self._team is not None:
            self._team.note(model, model_ms)
            if model is self._team.helper:  # costs nothing
                self.tokens["local"] = self.tokens.get("local", 0) + 1
                u = {}
        self.tokens["in"] += int(u.get("in") or 0)
        self.tokens["out"] += int(u.get("out") or 0)
        self.tokens["cached"] += int(cached)
        self.tokens["calls"] += 0 if self._team is not None and model is self._team.helper else 1
        self._times.update(first_ms=first, model_ms=model_ms, act_ms=act_ms)
        self.ui.metrics({"tokens": dict(self.tokens), "times": {k: round(v) for k, v in self._times.items()}, "model": model.name})
        self._times = {}

    async def _stream(self, model: Any, request: Any) -> AsyncIterator[Any]:
        """Text pieces as they arrive, then `_END`. One silent retry when the connection breaks before the first piece."""
        for attempt in (1, 2):
            agen, started = model.stream(request), False
            try:
                while (piece := await self.race(_next(agen))) is not _END:
                    started = True
                    yield piece
                yield _END
                return
            except ModelError as exc:
                if started or attempt == 2 or not exc.retry:
                    raise
                await self.race(asyncio.sleep(0.6))
            finally:
                await agen.aclose()

    async def _hands_free(self) -> None:
        """Between two steps: respect a pause, and freeze while the user is speaking."""
        if self._interrupt.is_set():
            raise Interrupted
        if not self._free.is_set():
            await self.race(self._free.wait())

    # ------------------------------------------------------------------ steps
    def _note(self, step: Step, raw: str) -> TurnEnd:
        self._steps.append(step)
        self._raw.append(raw)
        self.ui.step(step.text, "ok" if step.ok else "failed", step.result.rect if step.result else None)
        return TurnEnd() if step.ok else TurnEnd("failed", step.note)

    async def _command(self, cmd: ActionCommand, obs: Observation, mode: str, talk: Dialogue, rings: list[Rect]) -> TurnEnd:
        verb, text = cmd.verb, str(cmd.args.get("text") or "")
        if verb in ("say", "note", "noop", "goal"):
            self._raw.append(cmd.raw)
            if verb == "goal" and text and not talk.turns:
                self._meaning = text
                self.ui.understood(text)
            if verb == "say":
                self.ui.say(text)
            elif verb == "note":
                (talk.secrets if self._private else talk.notes).append(text)
            return TurnEnd()
        if verb in ("done", "fail", "ask", "escalate"):
            self._raw.append(cmd.raw)
            return TurnEnd(verb, text)
        if verb == "annotate" or (mode == "guide" and verb in POINTER):
            return await self._annotate(cmd, rings)
        if verb == "tool" and cmd.args.get("name") == "flow" and self.skills is not None:
            return await self._flow(cmd, obs)
        if verb == "zoom_in":
            box = await self.do(self.desk.zoom_box, cmd.args)
            self._raw.append(cmd.raw)
            return TurnEnd("zoom", box=box) if box is not None else TurnEnd("failed", "没有这个位置")
        if self._before is not None and self._steps and verb not in NO_WINDOW:
            await self._between()
            if popped := await self.do(self.desk.surprise):
                return self._note(Step(cmd, describe(cmd, Target(), Scene()), False, popped), cmd.raw)
        return self._note(await self._perform(cmd, obs), cmd.raw)

    async def _flow(self, cmd: ActionCommand, obs: Observation) -> TurnEnd:
        """A saved routine as one step of the model. Afterwards the screen looks different, so the turn ends here."""
        plan, name = self._plan, str((cmd.args.get("params") or {}).get("name") or "")
        if blocked := self.gate.mode_block(cmd, self.mode(obs), approved=plan is not None):
            return self._note(Step(cmd, f"运行流程“{name}”", False, blocked), cmd.raw)
        try:
            ok, text = await self.skills.flows.inside(dict(cmd.args.get("params") or {}), self)
        finally:
            self._plan, self._before = plan, None
        end = self._note(Step(cmd, f"运行流程“{name}”", ok, text), cmd.raw)
        return end if end.kind else TurnEnd("flow")

    async def _between(self) -> None:
        """A short look between two steps of a batch."""
        before, self._before = self._before, None
        await self.do(self.desk.settle, before, more=True, sure=self._steps[-1].sure)
        if self._interrupt.is_set():
            raise Interrupted

    async def _perform(self, cmd: ActionCommand, obs: Observation) -> Step:
        """One action with everything that has to be checked before it."""
        where = await self.do(self.desk.locate, cmd.args) if cmd.verb in POINTER | {"type", "fill", "scroll", "move"} else Located(code="none")
        scene = await self.do(self.desk.scene)
        text = describe(cmd, where.target, scene)
        refused, decision = await self._permit(cmd, where, scene, obs)
        if refused:
            return Step(cmd, text, False, refused)
        if where.code in ("gone", "changed", "mismatch"):
            return Step(cmd, text, False, where.note)
        self.ui.state("acting", text)
        mark = await self.do(self._mark, cmd, where)
        if self._before is None or cmd.verb not in NO_WINDOW:
            self._before = await self.do(self.desk.before_step)
        if cmd.verb in ("open_app", "open_url", "tool", "run_shell"):
            res, note = await self._skill(cmd)
        else:
            res, note = await self.do(self.desk.act, cmd, where if where.code != "none" else None), ""
        if self._interrupt.is_set() and not res.ok:
            raise Interrupted
        if res.ok:
            self.trail.append(replace(mark, note=note))
        return Step(cmd, text, res.ok, note or res.note, res, decision.category if decision else "")

    def _mark(self, cmd: ActionCommand, where: Located) -> Trace:
        """Where a step happens, so that it can be repeated later. Taken before it changes anything."""
        desk, c, end = self.desk, where.control, None
        if cmd.verb in NO_WINDOW or not desk.target:
            return Trace(cmd, desk.api.info(desk.target))
        if cmd.verb == "drag":
            c, end = desk.locate(cmd.args.get("from") or {}).control, desk.locate(cmd.args.get("to") or {}).control
        elif c is None and cmd.verb in ("press", "type", "fill"):
            c = desk.locator.focused()
        controls = desk.obs.controls if desk.obs is not None else ()
        double = c is not None and sum(x.type == c.type and x.name == c.name for x in controls) > 1
        return Trace(cmd, desk.api.info(desk.target), desk.obs.url if desk.obs is not None else "", c, controls, desk.locator.path(c) if c is not None and double else (), end)

    async def _permit(self, cmd: ActionCommand, where: Located, scene: Scene, obs: Observation) -> tuple[str, Decision | None]:
        """Mode, plan and confirmation. Returns a reason when the action must not happen."""
        if blocked := self.gate.mode_block(cmd, self.mode(obs), approved=self._plan is not None):
            return blocked, None
        decision = self.gate.decide(cmd, where.target, scene)
        if decision.verdict != "deny" and cmd.verb in ("tool", "open_url") and self.skills is not None:
            special = await self.race(self.skills.rule(cmd, self.gate, local=self._stays_here, seen=self._looked))
            decision = decision if special.allowed else special  # its card says more than "do this step?"
        if decision.category == "shell" and decision.verdict == "ask" and cmd.verb == "run_shell" and not self._stays_here:
            decision = replace(decision, lines=(*decision.lines, f"运行结果会发给 {self._model().name}"))
        if decision.allowed and cmd.verb not in READ_ONLY and self._plan is not None and self._plan.each and self.mode(obs) == "plan":
            decision = Decision("ask", "step", "执行这一步吗？", describe(cmd, where.target, scene))
        if decision.allowed:
            return "", decision
        if decision.verdict == "deny":
            return decision.reason or "这个操作不允许", decision
        if not await self.confirm(decision, scene):
            return REFUSED, decision
        if where.point is not None and where.code == "ok":  # look again: the screen may have changed while the card was open
            now = await self.do(self.desk.recheck, where)
            if now.code != "ok" or now.target.name != where.target.name:
                return "等你确认的时候画面变了，这一步没有执行", decision
        return "", decision

    async def confirm(self, decision: Decision, scene: Scene) -> bool:
        options = (("yes", "允许"), *((("task", "这次任务里都允许"),) if decision.rememberable else ()), *((("always", "以后都允许"),) if decision.always else ()),
                   *((("free", "允许，以后都不问"),) if decision.lasting else ()), ("no", "拒绝"))
        pick = await self.choose(Card("confirm", decision.title, decision.detail, decision.lines, options, decision.button_only, 180 if decision.lines else 60, code=decision.category == "shell"))
        if pick == "task":
            self.gate.remember(decision.category, scene if decision.scope is None else Scene(exe=decision.scope))
        elif pick == "always":
            self.skills.outside.allow_always(decision.always)
            self.ui.remember("outside", self.skills.outside.servers)
        elif pick == "free":
            self.no_more_questions(decision.category, decision.place)
        return pick in ("yes", "task", "always", "free")

    def no_more_questions(self, category: str, *places: str) -> None:
        for place in places:
            self.gate.set_free(category, place)
        self.ui.remember("no_ask", sorted(self.gate.free))

    async def choose(self, card: Card) -> str:
        """Show a card. Reaching for its buttons must not count as taking over the mouse."""
        self.desk.monitor.disarm()
        self.ui.state("asking", card.title)
        return await self.race(self.ui.choose(card))

    # -- text that is still being generated
    async def _text_event(self, ev: StepEvent, text: _Text | None, obs: Observation, mode: str) -> tuple[_Text | None, TurnEnd]:
        if ev.kind == "type_start":
            assert ev.cmd is not None
            if self._before is not None and self._steps:
                await self._between()
                if popped := await self.do(self.desk.surprise):
                    return None, self._note(Step(ev.cmd, "输入文字", False, popped), ev.cmd.raw)
            text = _Text(ev.cmd)
            exe = self.desk.api.info(self.desk.target).exe if self.desk.target else ""
            if self.gate.level == "every" or exe in TERMINAL_EXES or (self._plan is not None and mode == "plan") or self.gate.mode_block(ev.cmd, self.mode(obs), approved=self._plan is not None):
                return text, TurnEnd()  # has to be judged as a whole
            where = await self.do(self.desk.locate, ev.cmd.args)
            text.mark = await self.do(self._mark, ev.cmd, where)
            self._before = await self.do(self.desk.before_step)
            self.ui.state("acting", "输入文字")
            begun = await self.do(self.desk.type_begin, ev.cmd.verb, ev.cmd.args, where)
            if not begun.ok:
                return None, self._typed(replace(ev.cmd, args={**ev.cmd.args, "text": ""}), begun)
            text.live = True
            return text, TurnEnd()
        if text is None:
            return None, TurnEnd()
        if ev.kind == "type_text":
            if text.live and (bad := await self.do(self.desk.type_push, ev.text)) is not None:
                await self.do(self.desk.type_end)
                return None, self._typed(replace(text.cmd, args={**text.cmd.args, "text": ev.text}), bad)
            return text, TurnEnd()
        assert ev.cmd is not None
        if text.live:
            res = await self.do(self.desk.type_end)
            if res.ok and text.mark is not None:
                self.trail.append(replace(text.mark, cmd=ev.cmd))
            return None, self._typed(ev.cmd, res)
        return None, self._note(await self._perform(ev.cmd, obs), ev.cmd.raw)

    def _typed(self, cmd: ActionCommand, res: ActResult) -> TurnEnd:
        if not res.ok and self._interrupt.is_set():
            raise Interrupted
        return self._note(Step(cmd, describe(cmd, Target(res.name), Scene()), res.ok, res.note, res), cmd.raw)

    # -- programs, web pages, tools
    async def _skill(self, cmd: ActionCommand) -> tuple[ActResult, str]:
        if self.skills is None:
            return ActResult(False, "unsupported", "没有这个工具"), ""
        if cmd.verb in ("tool", "run_shell"):
            res = await self.race(self.skills.run(cmd))
            if res.view and self._talk is not None:
                self._talk.show(res.view, private=self._stays_here)
            return ActResult(res.ok, "ok" if res.ok else "error", "" if res.ok else res.text, how="tool", verify="ok" if res.ok and res.sure else "unknown"), res.text if res.ok else ""
        return await self.launch(cmd.verb, str(cmd.args.get("text") or "")), ""

    async def launch(self, verb: str, text: str) -> ActResult:
        """Start or switch to a program or page and wait for its window."""
        known = {w.hwnd: w.title for w in await self.do(self.desk.api.windows)}
        start = await self.race(self.skills.launch(verb, text, known))
        if not start.ok:
            return ActResult(False, "error", start.note)
        w = await self.do(self.desk.wait_window, set(known), start.wanted, timeout=start.timeout_s)
        if self._interrupt.is_set():
            raise Interrupted
        return ActResult(True, how=verb, verify="ok" if w else "unknown", note="" if w else "已经启动，但还没看到窗口", name=text)

    # ------------------------------------------------------------------ drawing, asking, planning
    async def _annotate(self, cmd: ActionCommand, rings: list[Rect]) -> TurnEnd:
        a = cmd.args
        if a.get("shape") == "clear":
            self.ui.annotate("clear", None)
            return TurnEnd()
        where = await self.do(self.desk.locate, a)
        if where.point is None:
            return self._note(Step(cmd, "圈出位置", False, where.note or "没有这个位置"), cmd.raw)
        rect = where.control.rect if where.control else await self.do(self.desk.box_around, where.point, a)
        rings.append(rect)
        text = str(a.get("text") or "") or (f"点这里：{where.target.name}" if where.target.name else "点这里") if cmd.verb != "annotate" or a.get("text") else ""
        self.ui.annotate(str(a.get("shape") or "circle"), rect, text, len(rings))
        self._raw.append(cmd.raw)
        self._steps.append(Step(cmd, f"圈出“{where.target.name or text}”"))
        return TurnEnd()

    async def _watch_user(self, rect: Rect) -> None:
        """Guide mode: the user does the step. A wrong click only gets a hint."""
        self.ui.state("your_turn", "点圈出来的地方")
        while True:
            how = await self.do(self.desk.wait_user, rect)
            if self._interrupt.is_set() or how == "cancelled":
                raise Interrupted
            if how == "miss":
                self.ui.state("your_turn", "不是这里，请点圈出来的地方")
                continue
            if how == "timeout":
                raise Stopped("等了很久没有动静，先停下了")
            break
        self.ui.annotate("clear", None)
        self._remark = "用户已经点了你圈的地方。" if how == "hit" else "画面已经变了，用户可能自己操作了。"
        await self.do(self.desk.settle, await self.do(self.desk.before_step), react_s=0.5)

    async def _answer(self, talk: Dialogue, question: str) -> None:
        self.ui.ask(question or "请再说清楚一点")
        self.ui.state("asking", question)
        self.desk.monitor.disarm()
        self._asking = True  # until the loop has read the answer
        if not self.queue.pending():
            try:
                await asyncio.wait_for(self._news.wait(), self.settings.answer_limit_s)
            except TimeoutError:
                raise Stopped("没有等到回答，先停下了") from None
        if self._stopping:
            raise Stopped(self._stopping)
        self._remark = f"（上面是用户对“{question}”的回答）"

    async def _approve(self, plan: str, obs: Observation) -> bool:
        lines = tuple(ln for ln in plan.splitlines() if ln.strip())
        first = next((p for ln in lines if len(p := [x.strip() for x in ln.split("|")]) > 1 and p[1]), None)
        if first is not None:
            where = await self.do(self.desk.find, first[1], None)
            if where is not None and where.control is not None:
                self.ui.annotate("circle", where.control.rect, "第一步", 1)
        pick = await self.choose(Card(
            "plan", "按这个计划做吗？", app_name(obs.window), tuple(_plan_text(ln) for ln in lines), (("all", "全部执行"), ("each", "逐步确认"), ("no", "取消")), timeout_s=600))
        self.ui.annotate("clear", None)
        if pick not in ("all", "each"):
            return False
        self._plan = PlanGuard(lines, each=pick == "each")
        self._remark = "用户同意了计划，现在按计划执行。"
        return True


@dataclass
class _Text:
    cmd: ActionCommand
    live: bool = False
    mark: Trace | None = None
    parts: list[str] = field(default_factory=list)


def _plan_text(line: str) -> str:
    verb, goal, content = [p.strip() for p in (line.split("|") + ["", ""])[:3]]
    return " ".join(x for x in (verb, f"“{goal}”" if goal else "", f"：{content}" if content else "") if x) if "|" in line else line.strip()


async def _next(agen: Any) -> Any:
    try:
        return await anext(agen)
    except StopAsyncIteration:
        return _END


class _closing:  # noqa: N801 - `contextlib.aclosing` for generators that may already be running down
    def __init__(self, gen: Any) -> None:
        self.gen = gen

    async def __aenter__(self) -> Any:
        return self.gen

    async def __aexit__(self, *exc: Any) -> None:
        await self.gen.aclose()


__all__ = ["Card", "Interrupted", "ModelError", "Outcome", "Pilot", "PilotSettings", "PilotUI", "PlanGuard", "Stopped", "sensitivity"]
