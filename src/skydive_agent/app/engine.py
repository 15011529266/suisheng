"""Everything that is not drawing, on one background thread.

The window side calls `submit`, `answer`, `apply` … from its own thread and receives events through
`emit(name, *args)`, which must be safe to call from any thread:

    ready                               the desktop can be operated
    state    name, detail               idle working looking thinking acting waiting asking your_turn paused taken dictating
    step     text, status, rect         one action: ok | failed
    say      text                       an answer to show (and maybe read aloud)
    ask      text                       a question the user answers in words
    task     title, state, note         running | done | failed | stopped
    retitle  title                      the running task got longer
    understood text                     how the model puts what the user wants
    learned  word                       from a correction: written like this from now on
    heard    text, final                words from the microphone
    added    text, kind                 an instruction that went into the running task
    mic      state                      off | on | hearing | standby (open, but only the name counts)
    card     id, Card / card_gone id    a question with buttons
    annotate shape, rect, text, number, hwnd    hwnd: the window it belongs to
    numbers  [(number, rect)], hwnd     an empty list hides them
    metrics  dict
    notice   text, kind                 info | warn
    setup    text                       a model has to be chosen first
    settings Settings                   changed by the engine
    outside                             a tool from outside connected, failed or changed what it offers
    open     name                       settings | sent | history | flows | help, asked for in words
    recording n, line                   the user shows how something is done; n None: over
    draft    Script, goal               a routine to look at, name and save
    kept     ts                         this finished task can be saved as a routine
    speaking bool
    packs                               a larger model for hearing or speaking is being fetched, is there, or failed
    update   News                       a new version: found, being downloaded, ready to be put in place, or not
    step_aside                          SuiSheng's own window covers the place to click: hide it for a moment
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import sys
import threading
import time
import webbrowser
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from ..actions.desk import APP_NAMES, Desk
from ..agent.pilot import Card, Pilot, PilotSettings, PilotUI
from ..agent.steering import Instruction, classify, half_heard, says_nothing, tidy
from ..config import ASRConfig
from ..llm.catalog import VENDORS, ModelSettings, create_model
from ..llm.chatgpt import Account, pick
from ..llm.check import check, check_settings
from ..llm.errors import ModelError
from ..llm.ollama import Ollama
from ..llm.router import Crew
from ..safety.gate import Gate
from ..safety.privacy import Sent, Shield
from ..skills.dictation import is_start, is_stop
from ..skills.intents import chain, parse
from ..skills.outside import Outside, State
from ..skills.router import Skills
from ..skills.sites import SITES, find_site
from ..skills.sound import alike, names_near, pinyin
from ..workflows.polish import Advice, advise
from ..workflows.recorder import Recorder, unfinished
from ..workflows.script import Script, with_dates
from ..workflows.trail import Trace, steps_of, without_secrets
from ..workflows.trail import tidy as tidy_steps
from .hearing import MOST_SLOW, NEEDS_FREE, NEEDS_MEMORY, PACK, Careful, memory, plausible
from .hearing import load as load_ear
from .hotkey import Hotkey
from .natural import SAMPLE, TOO_SLOW, Natural
from .natural import load as load_voice
from .packs import Fetch, PackError, Packs
from .settings import HOTKEYS, MODES, Settings, Store
from .speaker import Speaker, Voices, chime
from .speaker import _engine as windows_voice
from .update import EVERY_S, FIRST_LOOK_S, News, Release, UpdateError, Updater
from .voice import Listener, MicError, Microphone, called, lesson, nearly_called

HOLD_S = 0.35  # a key held longer than this is "hold to talk"
IDLE_MS = 8000  # with nothing said for this long the microphone is released
JOIN_S = 1.2  # a pause up to this long after a sentence that counted as finished was only a breath
CARD_S = 20.0  # that long a question may be answered without the name first
DEAD_S = 6.0  # an open microphone that is silent for this long is gone
REST_S = 20 * 60.0  # unused for this long, a large model gives its memory back
_LIKE_NAME = re.compile(r"^(?:[嗨嘿黑海喂诶哎][，, ]?)?[随水谁睡虽岁碎隋遂穗税髓绥孙]")
LANGUAGE = "zh"  # left to itself the recognizer takes short or noisy words for Japanese or Korean; English and Cantonese still work
NO_MODEL = "还没有选择模型。打开设置，选一个并填好 key"
SEARCH = ("百度", "必应", "谷歌", "搜狗", "360搜索")

_YES = re.compile(r"^(?:嗯?(?:好|对|是|行)的?|好吧|好啊|可以|没错|没问题|确定|确认|同意|允许|执行|继续|发送|发吧|发|做吧|去吧|来吧|ok|okay|yes|yep|sure|go ahead)(?:[吧啊呀了的]|，?谢谢)*$", re.I)
_NO = re.compile(r"^(?:不|不行|不要|不可以|不能|不用|别|别发|别点|别做|先别|不同意|不允许|拒绝|不是|no|nope|don'?t)(?:[吧啊呀了]|，?谢谢)*$", re.I)
_NTH = re.compile(r"^(?:要|选|就)?第?([一二三四五六1-6])(?:个|号|项)?$")
_MODE = re.compile(r"^(?:请|帮我)?(?:(?P<verb>切换?(?:到|成|为)?|改[成为]|换[成到])|进入|打开|开启|用)?\s*(?:随声的?)?(?P<name>接管|直接操作|先看计划|看计划|计划|画圈引导|画圈|引导|只指不点|只引导)(?P<word>模式)?(?:吧|啊)?$")
_MODE_NAMES = {"接管": "drive", "直接操作": "drive", "先看计划": "plan", "看计划": "plan", "计划": "plan"}
_OPEN = ((re.compile(r"^(?:打开|看看?|显示)?随声的?设置$"), "settings"), (re.compile(r"^(?:给我|让我)?(?:看看|打开|显示)?(?:你|随声|都)*(?:发了|发出去了?|发送了?|传了)(?:些|了)?什么(?:出去|给云端|给AI)?$", re.I), "sent"),
         (re.compile(r"^(?:打开|看看?|显示)(?:随声的?)?(?:任务)?历史(?:记录)?$"), "history"),
         (re.compile(r"^(?:(?:打开|看看?|显示)(?:随声的?)?(?:我的)?(?:流程|捷径)(?:列表|和捷径)?|我的流程|流程列表)$"), "flows"),
         (re.compile(r"^(?:你|随声)(?:都|还)?(?:能|会|可以)(?:帮我)?(?:做|干|听懂|说)(?:些|点)?(?:什么|啥)(?:事|呢|呀|啊)?$|^(?:我)?(?:都|还)?(?:能|可以)(?:对你|跟你)?说(?:些)?(?:什么|啥)$|^随声(?:怎么用|的?(?:帮助|用法|说明))$"), "help"))
_RECORD = re.compile(r"^(?:开始)?录制(?:一个|一段)?(?:示范|流程|操作)$|^开始录制$|^我(?:来)?(?:给你)?(?:示范|演示)一遍$")
_RECORDED = re.compile(r"^(?:完成|好了|录好了?|录完了?|做完了?|我做完了|(?:停止|结束|完成)(?:录制|示范)|finish(?:ed)?|done)$", re.I)
_NOT_RECORDED = re.compile(r"^(?:取消|算了|不录了|别录了|取消(?:录制|示范)|cancel)$", re.I)
_KEEP = re.compile(r"^(?:把)?(?:刚才|刚刚|上一?个|上次|这个|这次)?(?:的)?(?:任务|操作|步骤|这些)?(?:保存|存|记)(?:成|为|下来作为)(?:一个)?(?:流程|剧本|捷径)$")
_UPDATE = re.compile(r"^(?:请|帮我)?(?:(?P<only_look>检查|看)(?:一下|看|下)?随声(?:的|有没有)?(?:更新|新版本?|升级)|(?:把)?随声(?:自己)?(?:更新|升级)(?:一下|到最新(?:版本?)?)?|(?:更新|升级)(?:一下)?随声(?:到最新(?:版本?)?)?)(?:吧|了吗|吗)?$")
_AGAIN = re.compile(r"^(?:请|帮我)?(?:再(?:做|来|试|执行|跑|弄)(?:一次|一遍|一下|一回)|重试(?:一次|一下)?|重新(?:做|来|执行)(?:一次|一遍)?|try again|again)(?:吧|啊)?$", re.I)
TRAILS = 20  # that many finished tasks can still be saved as a routine
_HUSH = re.compile(r"^(?:别念了|不要念了|别读了|不用念了|闭嘴|安静(?:一下|点)?|别说话了?|stop talking|be quiet)$", re.I)
_DEAF = re.compile(r"^(?:关(?:闭|掉)?麦克风|别听了|不用听了|停止听|stop listening)$", re.I)


@dataclass
class Entry:
    """A finished or running task, for the history."""

    title: str
    state: str = "running"
    note: str = ""
    ts: float = field(default_factory=time.time)
    steps: list[list[str]] = field(default_factory=list)  # [text, ok | failed]
    tokens: dict[str, int] = field(default_factory=dict)
    ms: dict[str, int] = field(default_factory=dict)
    model: str = ""
    meant: str = ""  # how the model put it


@dataclass
class Parts:
    """The pieces that touch the computer. Tests put a simulated desktop here."""

    desk: Desk
    system: Any = None
    board: Any = None
    recognize: Callable[[bytes], Awaitable[str]] | None = None
    careful: Callable[[bytes, str], Awaitable[str]] | None = None
    score: Callable[[bytes], float] | None = None
    forget: Callable[[], None] = lambda: None
    microphone: Any = None
    speaker: Any = None
    hotkey: Any = None
    chime: Callable[[], None] = chime


def windows_parts(engine: Engine, shield: Shield) -> Parts:
    from ..actions.clipboard import WinClipboard
    from ..actions.locator import Locator
    from ..actions.ocr import Reader
    from ..actions.screen_feed import Grabber
    from ..actions.win32 import Win32
    from ..actions.windows_executor import check_windows_uipi_target
    from ..skills.winsys import WinSys

    def allowed(*where: int) -> tuple[bool, str]:
        ok, _ = check_windows_uipi_target(*where)
        return ok, "" if ok else "这个窗口是用管理员身份运行的，Windows 不允许普通软件操作它。可以在设置里用管理员身份重启随声"

    board = WinClipboard()
    desk = Desk(Win32(), Grabber(notes=engine.store.folder), Locator(), Reader(), shield, board=board, own_windows=lambda: engine.windows, on_event=engine.desk_event, uipi=allowed, curtain=engine.curtain)
    return Parts(desk, WinSys(), board)


class Engine(PilotUI):
    def __init__(self, emit: Callable[..., None], *, store: Store | None = None, build: Callable[[Engine, Shield], Parts] = windows_parts) -> None:
        self.emit = emit
        self.store = store or Store()
        self.settings = self.store.load()
        self.account = Account(self.store.folder / "chatgpt.bin", self.store.box)
        self.windows: frozenset[int] = frozenset()  # SuiSheng's own windows
        self.exposed = False  # they show up in screenshots
        self.behind = threading.Event()  # they are off the screen now
        self.shield = Shield(self.settings.privacy(), self.settings.rules())
        self.history: list[Entry] = []
        self.now = ("idle", "")
        self._build = build
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready, self._quit = threading.Event(), asyncio.Event()
        self._measuring = asyncio.Lock()
        self._cards: dict[int, tuple[Card, asyncio.Future[str]]] = {}
        self._ids = itertools.count(1)
        self._models: tuple[Any, Any] | None = None
        self._crew: Crew | None = None  # the same two and the local model that helps them
        self._no_model = NO_MODEL
        self._by_voice = False
        self._mic_was_on = False
        self._jobs: set[asyncio.Task[Any]] = set()
        self._recognizer: Any = None
        self._ear: Careful | None = None  # the careful recognizer
        self.packs = Packs(self.store.folder)
        self.fetches: dict[str, Fetch] = {}
        self._fetching: dict[str, asyncio.Task[Any]] = {}
        self._told_fetch = False
        self._try_voice = ""  # to be heard as soon as it is there
        self.natural = Natural(self.packs.ready, load=self._load_voice)
        self._last_goal = ""  # to do it once more
        self._spoken_goal = False  # the running task was asked for aloud
        self._began = self._ended = self._pause = 0.0  # of what was said last, and before it
        self._awake_until = 0.0  # in "wake" mode: until then no name is needed
        self._for_us = True  # what is being said now is meant for SuiSheng
        self._dozed = False
        self._deaf = False  # the user has closed the microphone; it stays closed
        self._audio_at = 0.0
        self._told_at = -100.0
        self.updater = Updater(self.store.folder / "update")
        self.news = News()
        self._release: Release | None = None
        self._setup_file = Path()
        self._update_job: asyncio.Task[Any] | None = None
        self.recorder: Recorder | None = None
        self.trails: dict[float, list[Trace]] = {}  # of the last tasks, by their time in the history; never written to disk

    # ================================================================== life cycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="engine", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop everything. Called from the window thread when the program ends."""
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._quit.set)
            self._thread.join(timeout=6)

    def wait_ready(self, timeout: float = 30) -> bool:
        return self._ready.wait(timeout)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # noqa: BLE001
            print(f"[SuiSheng] The engine stopped: {type(exc).__name__}: {exc}", flush=True)
            self.emit("notice", f"随声的后台出错了：{type(exc).__name__}。请重新打开随声", "warn")

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._set_up()
        self._ready.set()
        self.emit("ready")
        if self.store.note:
            self.emit("notice", self.store.note, "warn")
        try:
            await self._quit.wait()
        finally:
            await self._tear_down()

    def _set_up(self) -> None:
        s = self.settings
        self.parts = parts = self._build(self, self.shield)
        self.desk = parts.desk
        self.skills = Skills(self.desk, system=parts.system, board=parts.board, settings=s.skills(), data_dir=self.store.folder,
                             outside=Outside(self.store.folder / "mcp", self.store.box, changed=lambda: self.emit("outside")))
        self.gate = Gate(s.confirm, self.shield.rules, free=set(s.no_ask))
        self.pilot = Pilot(self.desk, self, self._quick, strong=self._strong, gate=self.gate, skills=self.skills, settings=PilotSettings(s.mode, s.think, token_limit=s.token_limit),
                           crew=lambda: self._crew)
        self.pilot.has_model = lambda: self._models is not None
        self.desk.monitor.on_escape = lambda: self.call(self.pilot.stop, "按 Esc 停下了")
        self.speaker = parts.speaker or Speaker(make=lambda: Voices(self.natural, windows_voice()), changed=lambda on: self.emit("speaking", on), trouble=lambda text: self.emit("notice", text, "info"))
        self.listener = self._make_listener(parts)
        self.mic = parts.microphone or Microphone(self._audio_in, s.microphone)
        if parts.microphone is not None:
            parts.microphone.on_audio = self._audio_in
        self.hotkey = parts.hotkey or Hotkey(lambda: self.call(self._key_down), lambda held: self.call(self._key_up, held))
        self._load_history()
        self._make_models()
        self.skills.warm_up()
        self.skills.outside.use(s.outside, offline=s.use == "local")
        self._later(self._warm_up())
        self._later(self._watch_updates())
        self._later(self._keep_listening())
        self._later(self._watch_packs())

    def _make_listener(self, parts: Parts) -> Listener:
        score, forget = parts.score, parts.forget
        if score is None:
            score, forget = _speech_detector()
        listener = Listener(score, parts.recognize or self._transcribe, started=self._speech_began, heard=self._partly, sentence=self._sentence, noise=self._only_noise,
                            complete=self._is_complete, spoken=lambda: self.speaker.audible, forget=forget,
                            careful=None if parts.recognize is not None and parts.careful is None else parts.careful or self._listen_again,
                            literal=lambda: self.pilot.dictating)
        listener.words = list(self.settings.words)
        return listener

    async def _warm_up(self) -> None:
        """Slow first times, done before the user needs them."""
        if sys.platform == "win32" and not await asyncio.to_thread(self.hotkey.set, self.settings.hotkey):
            self.emit("notice", f"{HOTKEYS[self.settings.hotkey]} 已经被别的软件占用，请在设置里换一个热键", "warn")
        await asyncio.gather(self.pilot.do(getattr(self.desk.pixels, "warm_up", lambda: "")), self._load_recognizer(), self._warm_model(), return_exceptions=True)

    async def _tear_down(self) -> None:
        self.hotkey.close()
        if self.recorder is not None:
            await asyncio.to_thread(self.recorder.close)
        await asyncio.to_thread(self.mic.close)
        self.speaker.close()
        for _card, answer in list(self._cards.values()):
            if not answer.done():
                answer.cancel()
        await self.pilot.close()
        await asyncio.to_thread(self.desk.close)
        self.skills.close()
        if self._ear is not None:
            self._ear.close()
        await self.skills.outside.close()
        for job in list(self._jobs):
            job.cancel()
        for model in self._crew.models if self._crew else ():
            await model.aclose()

    def call(self, fn: Callable[..., Any], *args: Any) -> Future[Any]:
        """Run a function or coroutine function on the engine thread. The result can be waited for."""
        done: Future[Any] = Future()

        async def run() -> None:
            try:
                res = fn(*args)
                done.set_result(await res if asyncio.iscoroutine(res) else res)
            except asyncio.CancelledError:
                done.cancel()
                raise
            except BaseException as exc:  # noqa: BLE001 - belongs to the caller
                print(f"[SuiSheng] {getattr(fn, '__name__', fn)}: {type(exc).__name__}: {exc}", flush=True)
                done.set_exception(exc)

        if self._loop is None or self._loop.is_closed():
            done.set_exception(RuntimeError("the engine is not running"))
        else:
            self._loop.call_soon_threadsafe(lambda: self._later(run()))
        return done

    def _later(self, work: Any) -> asyncio.Task[Any]:
        job = asyncio.ensure_future(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return job

    # ================================================================== the model
    def _quick(self) -> Any:
        if self._models is None:
            self.emit("setup", self._no_model)
            raise ModelError(self._no_model)
        return self._models[0]

    def _strong(self) -> Any:
        return self._models[1] if self._models is not None else self._quick()

    def _make_models(self) -> None:
        """Create the clients for the current settings."""
        old, self._models, self._crew = self._crew, None, None
        chosen, helper = self.settings.lead(), self.settings.helper()
        self._no_model = NO_MODEL if chosen is None else f"{chosen.ready()}，请到设置里补上"
        if chosen is not None and not chosen.ready():
            try:
                quick = create_model(chosen, shield=self.shield, account=self.account)
                strong = create_model(chosen, strong=True, shield=self.shield, account=self.account)
            except (ModelError, ImportError) as exc:
                self._no_model = str(exc)
            else:
                # The instructions name one unit for positions, so a helper that counts differently cannot step in.
                if strong.model == quick.model or strong.camera.normalized != quick.camera.normalized:
                    self._later(strong.aclose())
                    strong = quick
                self._models = quick, strong
                self._crew = Crew(quick, strong, self._make_helper(helper) if helper is not None else None)
                for model, setup in ((quick, chosen), (self._crew.helper, helper)):
                    if model is not None and (ms := self.settings.vendors[setup.vendor].tested.get(model.model)):
                        self._crew.ms[model.name] = float(ms)
        for model in old.models if old else ():
            self._later(model.aclose())

    def _make_helper(self, setup: ModelSettings) -> Any:
        try:
            return create_model(setup, shield=self.shield)
        except (ModelError, ImportError) as exc:
            print(f"[SuiSheng] No local helper: {exc}", flush=True)
            return None

    async def _measure_helper(self) -> None:
        """A helper that nobody has tested yet: is it good and fast enough to take over simple steps?"""
        crew = self._crew
        if crew is None or crew.helper is None or crew.helper.name in crew.ms:
            return
        await self.pilot.wait()
        async with self._measuring:
            if crew.helper.name not in crew.ms:
                await self._measure(crew)

    async def _measure(self, crew: Crew) -> None:
        report = await check(crew.helper)
        if not report.ok and not report.total_ms:
            return  # Ollama is not running; that says nothing about the model
        crew.ms[crew.helper.name] = report.total_ms if report.ok else -1.0
        c = self.settings.vendors["ollama"]
        c.tested[crew.helper.model] = f"{crew.ms[crew.helper.name]:.0f}"
        if report.coords:
            c.coords[crew.helper.model] = report.coords
        print(f"[SuiSheng] Local helper {crew.helper.model}: {c.tested[crew.helper.model]} ms", flush=True)
        await self._save()

    def team_note(self) -> str:
        """How the two models share the work at the moment, for the settings page."""
        crew = self._crew
        if crew is None or crew.helper is None:
            return ""
        mine, other = crew.ms.get(crew.helper.name), crew.ms.get(crew.main.name)
        if mine is None:
            return "正在测试本地模型的速度…"
        if mine < 0:
            return "本地模型没有通过测试图片，只用在不能发给云端的窗口"
        speed = f"本地模型一次约 {mine / 1000:.1f} 秒" + (f"，云端约 {other / 1000:.1f} 秒" if other and other > 0 else "")
        return speed + ("。简单操作由本地做" if crew.quick else "。本地比较慢，只用在不能发给云端的窗口")

    async def _change_model(self) -> None:
        """A running task keeps its model until it is finished."""
        await self.pilot.wait()
        self._make_models()
        await self._warm_model()

    async def _warm_model(self) -> None:
        # A local model needs time to get into the memory of the graphics card.
        for model in (self._crew.main, self._crew.helper) if self._crew is not None else ():
            if model is not None and model.local:
                await model.warm_up()
        await self._measure_helper()

    async def check_model(self, chosen: ModelSettings) -> Any:
        """The "test connection" button."""
        return await check_settings(chosen, account=self.account)

    # ------------------------------------------------------------------ the ChatGPT account
    async def chatgpt_sign_in(self) -> str:
        """Opens the browser and returns the name of the account. Raises ModelError with the reason when it did not work."""
        await self.account.sign_in(lambda url: asyncio.to_thread(webbrowser.open, url))
        try:
            await self.chatgpt_models()
        except ModelError as exc:
            print(f"[SuiSheng] ChatGPT models: {exc}", flush=True)  # the usual names are tried then
        await self._change_model()
        return self.account.login.email or "已登录"

    async def chatgpt_models(self) -> list[str]:
        """What this plan offers. A chosen model that is not among them is replaced."""
        have = await self.account.fetch_models()
        c, v = self.settings.choice("chatgpt"), VENDORS["chatgpt"]
        if have:
            quick = c.model if c.model in have else pick(have, (v.fast, v.strong))
            strong = c.strong if c.strong in have else pick(have, (v.strong, quick))
            if (quick, strong) != (c.model, c.strong):
                c.model, c.strong = quick, strong
                await self._save()
        return have

    async def chatgpt_sign_out(self) -> None:
        try:
            await self.account.sign_out()
        finally:
            await self._change_model()

    async def chatgpt_cancel(self) -> None:
        self.account.cancel()

    async def local_models(self) -> tuple[str, list[str]]:
        """Version of Ollama and the models on this computer. Raises ModelError when it does not run."""
        server = Ollama(self.settings.vendors["ollama"].base_url if "ollama" in self.settings.vendors else "")
        try:
            return await server.version(), [m.name for m in await server.installed()]
        finally:
            await server.aclose()

    async def pull_model(self, name: str, progress: Callable[[str, float], None]) -> None:
        server = Ollama(self.settings.vendors["ollama"].base_url if "ollama" in self.settings.vendors else "")
        try:
            async for text, part in server.pull(name):
                progress(text, part)
        finally:
            await server.aclose()

    # ================================================================== settings
    def microphones(self) -> list[str]:
        return self.mic.devices() if self._ready.is_set() else []

    @staticmethod
    def search_engines() -> list[str]:
        return [name for name in SEARCH if find_site(name) is not None]

    @staticmethod
    def is_admin() -> bool | None:
        """None: does not matter on this system."""
        if sys.platform != "win32":
            return None
        from ..actions.windows_executor import is_windows_admin_or_high_integrity

        return is_windows_admin_or_high_integrity()

    async def apply(self, new: Settings) -> None:
        """Take over changed settings at once, without a restart."""
        old, self.settings = self.settings, deepcopy(new)
        s = self.settings
        self.shield.settings = s.privacy()
        self.shield.rules = self.gate.rules = s.rules()
        self.gate.level, self.gate.free = s.confirm, set(s.no_ask)
        self.pilot.settings = replace(self.pilot.settings, mode=s.mode, think=s.think, token_limit=s.token_limit)
        self.skills.settings, self.skills.files.allowed = s.skills(), list(s.folders)
        self.skills.web.use(s.web)
        self.skills.outside.use(s.outside, offline=s.use == "local")
        self.listener.words = list(s.words)
        if (old.lead(), old.helper()) != (s.lead(), s.helper()):
            if self.pilot.busy:
                self.emit("notice", "做完现在的任务就换成新模型", "info")
            self._later(self._change_model())
        if old.microphone != s.microphone:
            on = self.mic.is_open
            await asyncio.to_thread(self.mic.close)
            self.mic.device = s.microphone
            if on:
                await self._open_mic()
        if old.recognizer != s.recognizer:
            s.slow_hearing = False
            if s.recognizer == "fast" and self._ear is not None:
                self._ear.close()
                self._ear = None
        if (old.recognizer, old.voice, old.speak, old.use) != (s.recognizer, s.voice, s.speak, s.use):
            self._later(self._get_packs())
        if not s.speak:
            self.speaker.stop()
        if old.hotkey != s.hotkey and sys.platform == "win32" and not await asyncio.to_thread(self.hotkey.set, s.hotkey):
            self.emit("notice", f"{HOTKEYS[s.hotkey]} 已经被别的软件占用，请换一个热键", "warn")
        if old.listen != s.listen and "wake" in (old.listen, s.listen):
            self._deaf, self._awake_until = False, 0.0
            await (self._open_mic() if s.listen == "wake" else self.close_mic())
        await self._save()

    async def _save(self) -> None:
        try:
            await asyncio.to_thread(self.store.save, deepcopy(self.settings))
        except OSError as exc:
            self.emit("notice", f"设置没有存下来：{exc.strerror or exc}", "warn")
        self.emit("settings", deepcopy(self.settings))

    async def set_mode(self, mode: str) -> None:
        await self.apply(replace(self.settings, mode=mode))
        self.emit("notice", f"现在是“{MODES[mode]}”模式", "info")

    # ================================================================== what the user says
    async def submit(self, text: str, source: str = "text") -> None:
        text = (text or "").strip()
        if not text:
            self.pilot.hold(False)
            return
        if self._cards and (self._answered(text) or (source == "voice" and self._not_caught(text))):
            self.pilot.hold(False)
            return
        if not self.pilot.dictating and await self._to_the_program(text):
            self.pilot.hold(False)
            return
        if self.recorder is not None:  # what the hands do now belongs to the user
            self.emit("notice", "正在录制。做完后点“完成”，或者说“录完了”", "info")
            return
        if source == "text":
            self._by_voice = False
            if not self.pilot.busy:
                await self.pilot.do(self._give_focus_back)
        else:
            self._by_voice = True
        self.speaker.stop()
        if source == "voice" and self._goes_on(text):
            self.pilot.go_on_saying(text)
            return
        if not self.pilot.busy:
            self._last_goal, self._spoken_goal = text, source == "voice"
        await self.pilot.submit(text, source=source)

    def _goes_on(self, text: str) -> bool:
        """The user took a breath in the middle of the sentence, and the first part counted as the whole."""
        return self._spoken_goal and self._pause < JOIN_S and self.pilot.untouched and not self._cards and classify(text)[0] == "correct" and not says_nothing(text)

    async def correct(self, heard: str, meant: str) -> None:
        """The user has put a misheard sentence right. What it had started is dropped."""
        if (word := lesson(heard, meant, self._names())) and word not in self.settings.words:
            self.settings.words = [*self.settings.words, word][-300:]
            self.listener.words = list(self.settings.words)
            self._later(self._save())
            self.emit("settings", deepcopy(self.settings))
            self.emit("learned", word)
        part = heard.strip(" 。.，,")
        if self.pilot.busy and part and part in self._last_goal:  # not when it was a remark on the way
            if part != self._last_goal.strip(" 。.，,"):
                meant = self._last_goal.replace(part, meant.strip(" 。.，,"))
            self.pilot.queue.clear()
            self.pilot.stop("按你改的重新做")
            await self.pilot.wait()
        await self.submit(meant, "text")

    def forget_word(self, word: str) -> None:
        self.settings.words = [w for w in self.settings.words if w != word]
        self.listener.words = list(self.settings.words)
        self._later(self._save())
        self.emit("settings", deepcopy(self.settings))

    @property
    def last_goal(self) -> tuple[str, bool]:
        """What was asked for last, and whether aloud."""
        return self._last_goal, self._spoken_goal

    async def once_more(self) -> None:
        if self._last_goal and not self.pilot.busy:
            await self.submit(self._last_goal, "voice" if self._spoken_goal else "text")

    def _names(self) -> list[str]:
        return [*self.skills.programs.names(), *APP_NAMES.values(), *(site[0] for site in SITES)]

    def _give_focus_back(self) -> None:
        """The sentence was typed into SuiSheng, but it is meant for the window behind it."""
        behind = self.desk.front()
        if behind and self.desk.api.foreground_hwnd() in self.windows:
            self.desk.api.activate(behind)

    async def _to_the_program(self, text: str) -> bool:
        s = tidy(text)
        m = _MODE.match(s)
        if self.recorder is not None and (_RECORDED.match(s) or _NOT_RECORDED.match(s)):
            await (self.record_finish() if _RECORDED.match(s) else self.record_cancel())
        elif m and (m["word"] or m["verb"]):
            await self.set_mode(_MODE_NAMES.get(m["name"], "guide"))
        elif what := next((name for rule, name in _OPEN if rule.match(s)), ""):
            self.emit("open", what)
        elif _HUSH.match(s):
            self.speaker.stop()
        elif _DEAF.match(s):
            self._deaf = True
            await self.close_mic()
            if self.settings.listen == "wake":
                self.emit("notice", f"麦克风关了，叫“随声”也听不到。按 {HOTKEYS[self.settings.hotkey]} 再打开", "info")
        elif _RECORD.match(s):
            await self.record_start()
        elif _KEEP.match(s):
            self.flow_from_task()
        elif m := _UPDATE.match(s):
            self.update_look(asked=True, go=not m["only_look"])
        elif _AGAIN.match(s) and self._last_goal and not self.pilot.busy:
            await self.once_more()
        else:
            return False
        return True

    def _spoken_option(self, card: Card, text: str) -> str | None:
        """Which button do these words mean? None: they are not an answer."""
        s = tidy(text)
        for option, label in card.options:
            if s and (s.lower() == label.lower() or (len(s) >= 2 and alike(label, s) >= 0.9) or ("，" in label and len(s) >= 4 and alike(label.partition("，")[2], s) >= 0.9)):
                return option
        if _NO.match(s):
            return next((o for o, _ in card.options if o == "no"), None)
        if card.kind == "pick":
            n = _NTH.match(s)
            i = "一二三四五六".find(n[1]) if n and not n[1].isdigit() else int(n[1]) - 1 if n else -1
            named = [o for o, label in card.options if o != "no" and len(s) >= 2 and s.lower() in label.lower()]
            return card.options[i][0] if 0 <= i < len(card.options) - 1 else named[0] if len(named) == 1 else None
        return card.options[0][0] if _YES.match(s) else None

    def _answered(self, text: str) -> bool:
        cid, (card, _answer) = next(reversed(self._cards.items()))
        option = self._spoken_option(card, text)
        if option is None:
            return False
        if card.button_only and option != "no":
            self.emit("notice", "这一步要用鼠标点按钮才算数", "info")
        else:
            self.answer(cid, option)
        return True

    def _not_caught(self, text: str) -> bool:
        """A card is open and a few syllables came in that are no answer. The question stays; it is not taken for a new wish."""
        if classify(text)[0] != "correct" or not half_heard(text):
            return False
        card, _answer = next(reversed(self._cards.values()))
        self.emit("notice", "没有听清，请点按钮" if card.button_only else f"没有听清。可以说“{card.options[0][1]}”，或者点按钮", "info")
        return True

    def answer(self, cid: int, option: str) -> None:
        """A button of a card. On the engine thread."""
        if cid in self._cards and not self._cards[cid][1].done():
            self._cards[cid][1].set_result(option)

    def stop(self) -> None:
        """The stop button: also what was waiting for later."""
        if self._ready.is_set():
            self.pilot.queue.clear()
            self.pilot.stop()
            self.speaker.stop()

    def resume(self) -> None:
        if self._ready.is_set():
            self.pilot.resume()

    async def leave_box(self) -> None:
        """The user does not want to type after all."""
        if not self.pilot.busy:
            await self.pilot.do(self._give_focus_back)

    def place_bar(self, pos: list[int]) -> None:
        self.settings.bar_pos = pos
        self._later(self._save())

    def composing(self, on: bool) -> None:
        """The user is writing in SuiSheng's own box: no keys for other windows meanwhile."""
        self.desk.composing = on

    # ================================================================== PilotUI
    def state(self, name: str, detail: str = "") -> None:
        self.now = (name, detail)
        self.emit("state", name, detail)

    def step(self, text: str, status: str, rect: Any = None) -> None:
        if self.history and self.history[0].state == "running":
            self.history[0].steps.append([self.shield.vault.mask(text), status])
        self.emit("step", text, status, rect)

    def say(self, text: str) -> None:
        self.emit("say", text)
        self._speak(text)

    def ask(self, question: str) -> None:
        self.emit("ask", question)
        self._speak(question)

    def _speak(self, text: str) -> None:
        if self.settings.speak and self._by_voice:
            self.speaker.say(text, voice=self.settings.voice, speed=self.settings.speed)

    def retitle(self, title: str) -> None:
        self._last_goal, title = title, self.shield.vault.mask(title)
        if self.history and self.history[0].state == "running":
            self.history[0].title = title
        self.emit("retitle", title)

    def understood(self, goal: str) -> None:
        goal = self.shield.vault.mask(goal)
        if self.history and self.history[0].state == "running":
            self.history[0].meant = goal
        if pinyin(goal) != pinyin(self._last_goal):
            self.emit("understood", goal)

    def task(self, title: str, state: str, note: str = "") -> None:
        note, title = self.shield.vault.mask(note), self.shield.vault.mask(title)
        if state == "running":
            self.history.insert(0, Entry(title))
            del self.history[100:]
        elif self.history:
            self.history[0].state, self.history[0].note = state, note
            self._keep_trail(self.history[0])
            self._later(asyncio.to_thread(self._save_history))
            self.listener.quiet_ms = 0
            self._stay_awake()
        self.emit("task", title, state, note)

    def annotate(self, shape: str, rect: Any, text: str = "", number: int = 0) -> None:
        self.emit("annotate", shape, rect, text, number, self.desk.target)

    def numbers(self, items: list[tuple[int, Any]]) -> None:
        self.emit("numbers", items, self.desk.target)

    def heard(self, ins: Instruction) -> None:
        self.emit("added", ins.text, ins.kind)

    def metrics(self, data: dict[str, Any]) -> None:
        if self.history and self.history[0].state == "running":
            e = self.history[0]
            e.tokens = data.get("tokens") or e.tokens
            e.model = data.get("model") or e.model
            for k, v in (data.get("times") or {}).items():
                e.ms[k] = e.ms.get(k, 0) + v
        self.emit("metrics", data)

    # ================================================================== a new version
    async def _watch_updates(self) -> None:
        if self.updater.root is None:
            return  # started from the source code
        await asyncio.sleep(FIRST_LOOK_S)  # the first moments belong to the user
        await asyncio.to_thread(self.updater.tidy)
        while True:
            if self.settings.look_for_updates and self.settings.use != "local" and self.news.kind in ("idle", "latest", "failed"):
                self.update_look()
            await asyncio.sleep(EVERY_S)

    def _tell(self, kind: str, **kw: Any) -> None:
        r = self._release
        about = {"version": r.version, "lines": r.news, "size": r.fitting(self.updater.runtime).size} if r else {}
        self.news = News(kind, **{**about, **kw})
        self.emit("update", self.news)

    def update_look(self, asked: bool = False, go: bool = False) -> None:
        """Is there a new version? The answer comes as an event. `go`: and if so, take it."""
        if self._update_job is None or self._update_job.done():
            self._update_job = self._later(self._look(asked, go))

    async def _look(self, asked: bool, go: bool = False) -> None:
        if asked:
            self._tell("looking", asked=True)
        try:
            self._release = await self.updater.look() or self._release
        except UpdateError as exc:
            self._tell("found" if self._release else "failed", text=str(exc), asked=asked)
            return
        except Exception as exc:  # noqa: BLE001 - an update is never worth an accident
            print(f"[Update] {type(exc).__name__}: {exc}", flush=True)
            self._tell("failed", text="查新版时出错了。过一会儿再试", asked=asked)
            return
        if go and self._release is not None and self.updater.root is not None:
            await self._load(self._release)
        else:
            self._tell("found" if self._release else "latest", asked=asked)

    def update_later(self) -> None:
        """Not now. The menu and the settings still offer it, but no card does."""
        if self._release is not None:
            self.remember("update_later", self._release.version)

    def update_now(self) -> None:
        if self.updater.root is None:
            self._tell("failed", text="这一份随声是从源码运行的，不能自己更新", asked=True)
        elif self._release is not None and (self._update_job is None or self._update_job.done()):
            self._update_job = self._later(self._load(self._release))

    def update_cancel(self) -> None:
        """What has been downloaded stays for the next time."""
        if self.news.kind in ("loading", "waiting", "ready") and self._update_job is not None:
            self._update_job.cancel()
            self._tell("found")

    async def _load(self, release: Release) -> None:
        shown = 0.0

        def progress(done: int, _size: int) -> None:
            nonlocal shown
            if (now := time.monotonic()) - shown >= 0.15:
                shown = now
                self._tell("loading", done=done)

        self._tell("loading")
        try:
            setup = await self.updater.fetch(release, progress)
            while self.pilot.busy or self.pilot.dictating or self.recorder is not None or self._cards:
                if self.news.kind != "waiting":
                    self._tell("waiting")
                await asyncio.sleep(0.3)
            self._setup_file = setup
            self._tell("ready")
        except UpdateError as exc:
            self._tell("failed", text=str(exc), asked=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[Update] {type(exc).__name__}: {exc}", flush=True)
            self._tell("failed", text=f"没有更新成：{getattr(exc, 'strerror', None) or type(exc).__name__}。现在的版本没有动，可以接着用", asked=True)

    def update_install(self) -> None:
        """Nothing is open any more that would be lost."""
        if self.news.kind == "ready" and self._release is not None and (self._update_job is None or self._update_job.done()):
            self._tell("installing")
            self._update_job = self._later(self._install(self._release, self._setup_file))

    async def _install(self, release: Release, setup: Path) -> None:
        try:
            installer = await asyncio.to_thread(self.updater.install, setup, release)
            while installer.poll() is None:  # it closes this program, usually long before this ends
                await asyncio.sleep(0.5)
            self._tell("failed", text="没有装上，现在的版本没有动，可以接着用。可以再试一次，或者用浏览器下载安装包", asked=True)
        except UpdateError as exc:
            self._tell("failed", text=str(exc), asked=True)

    def remember(self, key: str, value: Any) -> None:
        setattr(self.settings, key, value)
        self._later(self._save())

    async def choose(self, card: Card) -> str:
        cid, answer = next(self._ids), asyncio.get_running_loop().create_future()
        self._cards[cid] = card, answer
        self._stay_awake(CARD_S)
        self.emit("card", cid, card)
        try:
            return await asyncio.wait_for(answer, card.timeout_s)
        except TimeoutError:
            return ""
        finally:
            self._cards.pop(cid, None)
            self.emit("card_gone", cid)

    def desk_event(self, kind: str, _data: dict[str, Any]) -> None:
        """From the thread that owns the hands."""
        if kind == "hands_off":
            self.emit("state", "waiting", "等你的手停下来再操作")
        elif kind == "in_the_way":
            self.emit("step_aside")

    @contextmanager
    def curtain(self) -> Iterator[None]:
        """Before Windows 10 version 2004 our windows show up in screenshots: they disappear for that moment."""
        if not self.exposed:
            yield
            return
        self.behind.clear()
        self.emit("curtain", True)
        self.behind.wait(0.4)
        time.sleep(0.05)  # until the desktop is drawn without them
        try:
            yield
        finally:
            self.emit("curtain", False)

    # ================================================================== routines
    def _keep_trail(self, e: Entry) -> None:
        """A task that worked can be done again without a model."""
        if e.state != "done" or self.pilot.routine or not self.pilot.trail or len(tidy_steps(steps_of(self.pilot.trail, self.shield.rules))) < 2:
            return
        self.trails[e.ts] = list(self.pilot.trail)
        while len(self.trails) > TRAILS:
            del self.trails[min(self.trails)]
        self.emit("kept", e.ts)

    def flow_from_task(self, ts: float = 0.0) -> bool:
        """Show the steps of a finished task (the last one) as a new routine."""
        ts = ts or max(self.trails, default=0.0)
        if (trail := self.trails.get(ts)) is None:
            self.emit("notice", "没有可以保存的任务。只有这次打开随声以后做成、并且不止一步的任务才能保存", "info")
            return False
        script = with_dates(without_secrets(Script("", tidy_steps(steps_of(trail, self.shield.rules)))))
        self.emit("draft", script, next((e.title for e in self.history if e.ts == ts), ""))
        return True

    async def record_start(self) -> bool:
        """From now on the user does it, and every step is written down."""
        if self.recorder is not None:
            return True
        if self.pilot.busy:
            self.emit("notice", "先等现在的任务做完，再录制", "info")
            return False
        self.recorder = recorder = Recorder(self.desk, self.skills.programs, on_step=lambda n, line: self.emit("recording", n, line))
        try:
            await asyncio.to_thread(recorder.start)
        except OSError as exc:
            self.recorder = None
            self.emit("notice", f"没有开始录制：{exc.strerror or exc}", "warn")
            return False
        self.emit("recording", 0, "")
        return True

    async def record_finish(self) -> None:
        recorder, self.recorder = self.recorder, None
        if recorder is None:
            return
        try:
            script = await asyncio.to_thread(recorder.finish)
        finally:
            self.emit("recording", None, "")
        if script.steps:
            self.emit("draft", script, "")
        else:
            self.emit("notice", "没有录到任何步骤。点“录制示范”以后，像平时那样做一遍，再点“完成”", "info")

    async def record_cancel(self) -> None:
        recorder, self.recorder = self.recorder, None
        if recorder is not None:
            await asyncio.to_thread(recorder.close)
            self.emit("recording", None, "")

    @property
    def flows(self) -> list[Script]:
        return self.skills.flows.library.all() if self._ready.is_set() else []

    async def polish(self, script: Script, goal: str = "") -> Advice:
        """Ask a model for a name and for what changes every time: the one on this computer if there is one."""
        if self._crew is None:
            return Advice()
        try:
            return await advise(script, self._crew.helper or self._crew.main, self.shield, goal)
        except (ModelError, TimeoutError, OSError) as exc:
            print(f"[SuiSheng] No suggestions for the routine: {type(exc).__name__}: {exc}", flush=True)
            return Advice()

    async def flow_save(self, script: Script) -> Script:
        """Raises ScriptError with what is wrong."""
        return await asyncio.to_thread(self.skills.flows.library.save, unfinished(script))

    async def flow_delete(self, sid: str) -> None:
        await asyncio.to_thread(self.skills.flows.library.delete, sid)

    async def flow_run(self, sid: str) -> None:
        if (script := self.skills.flows.library.get(sid)) is not None:
            await self.submit(f"运行 {script.name}")

    # ================================================================== microphone
    @property
    def level(self) -> float:
        """0..1, for the meter."""
        return max(0.0, min(1.0, (self.listener.level + 60) / 45)) if self._ready.is_set() and self.mic.is_open else 0.0

    @property
    def dozing(self) -> bool:
        """The microphone is open, but nobody has called: what is said is not for SuiSheng."""
        return (self.settings.listen == "wake" and time.monotonic() >= self._awake_until and not self.listener.held
                and not (self.pilot.asking or self.pilot.dictating or self.recorder is not None))

    def _mic_state(self) -> str:
        return "off" if not self.mic.is_open else "standby" if self.dozing else "on"

    def _stay_awake(self, seconds: float = IDLE_MS / 1000) -> None:
        if self.settings.listen == "wake" and (self._awake_until or not self.dozing):
            self._awake_until = max(self._awake_until, time.monotonic() + seconds)

    async def _wake(self) -> None:
        """Somebody has called, or pressed the key."""
        self._deaf, self._awake_until = False, time.monotonic() + IDLE_MS / 1000
        if not self.mic.is_open:
            await self._open_mic()
        else:
            self.emit("mic", "on")
            if not self.pilot.busy:
                self._later(self._get_ready())

    def _doze(self) -> None:
        self._awake_until = 0.0
        self.emit("mic", self._mic_state())

    async def _keep_listening(self) -> None:
        """For the name the microphone has to be open all the time, also after a headset was plugged in or the computer has slept."""
        told = False
        while True:
            await asyncio.sleep(2.0)
            if self.settings.listen != "wake" or self._deaf or self._recognizer is None and self.parts.recognize is None:
                continue
            if self.mic.is_open and time.monotonic() - self._audio_at < DEAD_S:
                told = False
                continue
            await asyncio.to_thread(self.mic.close)
            await self._open_mic(quiet=told)
            told = not self.mic.is_open

    async def toggle_mic(self) -> None:
        if self.settings.listen == "wake" and self.mic.is_open:
            if self.dozing:
                await self._wake()
            else:
                self.listener.finish()
                self._doze()
        elif self.mic.is_open:
            self.listener.finish()
            await self.close_mic()
        else:
            await self._wake()

    async def _open_mic(self, *, quiet: bool = False) -> None:
        if self.mic.is_open:
            return
        self.listener.reset()
        try:
            await asyncio.to_thread(self.mic.open)
        except MicError as exc:
            if not quiet:
                self.emit("notice", str(exc), "warn")
                self.emit("mic", "off")
            return
        self._audio_at = time.monotonic()
        self.emit("mic", self._mic_state())
        if self._ear is None or not self._ear.awake:
            self._later(self._wake_ear())
        if not self.pilot.busy and not self.dozing:
            self._later(self._get_ready())

    async def _get_ready(self) -> None:
        """The user is about to speak: connect to the model and read the window in front meanwhile."""
        try:
            if self._models is not None:
                await self.pilot.prepare()
            else:
                await self.pilot.do(self.desk.prefetch)
        except (ModelError, OSError) as exc:
            print(f"[SuiSheng] prepare: {exc}", flush=True)

    async def web_sign_in(self) -> None:
        """Open the browser for the web tools in the ordinary way, so the user can sign in to web sites."""
        await asyncio.to_thread(self.skills.web.browser.sign_in)

    def outside_states(self) -> dict[str, State]:
        """Which outside tools are connected. May be read from the window thread."""
        return self.skills.outside.states()

    async def outside_again(self, name: str, login: bool = False) -> str:
        """Connect one outside tool anew. Returns what went wrong, or ""."""
        return await self.skills.outside.again(name, login=login)

    async def close_mic(self) -> None:
        await asyncio.to_thread(self.mic.close)
        if self.listener.in_speech:
            self.listener.reset()
        self.emit("mic", "off")

    async def _key_down(self) -> None:
        self._mic_was_on = self.mic.is_open and not self.dozing
        self.listener.held = True
        self.speaker.stop()
        await self._wake()

    async def _key_up(self, held_s: float) -> None:
        if held_s >= HOLD_S:
            await asyncio.sleep(0.12)  # the last syllable is still on its way
            self.listener.held = False
            self.listener.finish()
            if not self._mic_was_on and self.settings.listen == "short":
                await self.close_mic()
            return
        self.listener.held = False
        if self._mic_was_on:
            await self.toggle_mic()

    def _audio_in(self, pcm: bytes) -> None:
        """From the audio thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._audio, pcm)

    def _audio(self, pcm: bytes) -> None:
        if not self.mic.is_open:
            return
        self._audio_at = time.monotonic()
        self.listener.feed(pcm)
        if self.settings.listen == "wake" and self._dozed != self.dozing and not self.listener.in_speech:
            self._dozed = not self._dozed
            self.emit("mic", self._mic_state())
        if self.listener.quiet_ms >= IDLE_MS and self.settings.listen == "short" and not (self.pilot.busy or self._cards or self.listener.held or self.listener.in_speech):
            self.listener.quiet_ms = 0
            self._later(self.close_mic())

    def _speech_began(self) -> None:
        self._began, self._for_us = time.monotonic(), not self.dozing
        self.listener.calm = not self._for_us
        if self._for_us:
            self._attend()

    def _attend(self) -> None:
        self.speaker.stop()
        self.pilot.hold(True)
        self.emit("mic", "hearing")

    def _meant(self, text: str) -> str | None:
        """Without the name in front, where a name is expected. None: this was not said to SuiSheng."""
        if self.settings.listen != "wake" or _UPDATE.match(tidy(text)):
            return text
        rest = called(text)
        if rest is None and (order := nearly_called(text)) and self._knows(order):
            return order
        if rest is None and (self._for_us or (self.pilot.busy and classify(text)[0] in ("stop", "pause"))):
            return text
        return rest

    def _knows(self, order: str) -> bool:
        """Something this computer does without a model."""
        several = chain(order, voice=True)
        i = several.steps[0][1] if several is not None and several.steps else parse(order, voice=True)
        return i is not None and i.kind != "type" and (i.kind != "open" or i.arg in self._names())

    def _partly(self, text: str) -> None:
        """The words so far."""
        if (mine := self._meant(text)) is None:
            return
        if not self._for_us:
            self._for_us, self.listener.calm = True, False
            self._attend()
        self.emit("heard", mine or "随声", False)

    def _only_noise(self) -> None:
        if self._for_us:
            self.pilot.hold(False)
            self.emit("heard", "", True)
            self.emit("mic", self._mic_state())

    def _sentence(self, text: str) -> None:
        if (mine := self._meant(text)) is None:
            return
        self._pause, self._ended = self._began - self._ended, time.monotonic()
        if not mine:  # only the name: the wish comes next
            self.pilot.hold(False)
            self.emit("heard", "", True)
            self._later(self._wake())
            self._later(asyncio.to_thread(self.parts.chime))
            return
        self._awake_until = max(self._awake_until, time.monotonic() + IDLE_MS / 1000)
        self.emit("heard", mine, True)
        self.emit("mic", self._mic_state())
        if self.listener.also:
            self.pilot.also = {mine: self.listener.also}
        self._later(self.submit(mine, "voice"))

    def _is_complete(self, text: str) -> bool:
        """Can this be carried out right away, without waiting for more words?"""
        text = self._meant(text) or ""
        if not text:
            return False
        if self.pilot.dictating:
            return is_stop(text)
        if self.recorder is not None:
            return bool(_RECORDED.match(tidy(text)))
        if self._cards:
            return self._spoken_option(next(reversed(self._cards.values()))[0], text) is not None
        if classify(text)[0] in ("stop", "pause", "resume") or is_start(text):
            return True
        intent = parse(text, voice=True)
        return intent is not None and intent.kind not in ("type", "chat", "search", "open", "click", "where", "find_file", "open_file")

    # ------------------------------------------------------------------ recognition
    async def _load_recognizer(self) -> None:
        if self.parts.recognize is not None:
            return
        from ..audio.asr import LocalSenseVoiceASR

        self._recognizer = asr = LocalSenseVoiceASR(ASRConfig(local_profile="sensevoice-small", language=LANGUAGE))
        try:
            await asr.prewarm()
        except Exception as exc:  # noqa: BLE001 - file missing, download failed, library missing
            print(f"[SuiSheng] Speech recognition is not available: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            self.emit("notice", "语音识别没有准备好，可以先打字。检查网络后重新打开随声再试", "warn")

    async def _transcribe(self, pcm: bytes) -> str:
        if self._recognizer is None:
            await self._load_recognizer()
        try:
            return str((await self._recognizer.transcribe(pcm, 16000)).text)
        except Exception:
            if time.monotonic() - self._told_at > 30:
                self._told_at = time.monotonic()
                self.emit("notice", "语音识别还没有准备好，可以先打字", "warn")
            raise

    async def _wake_ear(self) -> None:
        """Get the careful recognizer ready, when it is wanted and there."""
        if self._ear is None and self._wants_ear() and (folder := self.packs.ready(PACK)) is not None:
            self._ear = Careful(folder, load=self._load_ear)
        if self._ear is not None and not self._ear.awake:
            if 0 < memory(free=True) < NEEDS_FREE and sys.platform == "win32":
                print("[SuiSheng] Not enough free memory for the careful recognizer just now", flush=True)
                self._ear.close()
                self._ear = None
                return
            try:
                await self._ear.wake()
            except Exception as exc:  # noqa: BLE001 - the library raises its own types; the quick one still works
                print(f"[SuiSheng] The careful recognizer cannot be used: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
                self._ear = None

    def no_ear(self) -> str:
        """Why this computer cannot have the careful recognizer: memory | slow | ""."""
        return "memory" if (memory() or NEEDS_MEMORY) < NEEDS_MEMORY else "slow" if self.settings.slow_hearing else ""

    def _wants_ear(self) -> bool:
        return self.parts.recognize is None and self.settings.recognizer == "auto" and not self.no_ear()

    async def hear_again(self) -> None:
        """It was too slow, but the user wants to give it another chance."""
        await self.apply(replace(self.settings, slow_hearing=False))
        await self._get_packs()

    def _load_ear(self, folder: Path) -> Any:
        with self.packs.trying(PACK):
            return load_ear(folder)

    def _load_voice(self, folder: Path, pack: str) -> Any:
        with self.packs.trying(pack):
            return load_voice(folder, pack)

    async def _listen_again(self, pcm: bytes, quick: str) -> str:
        """The careful recognizer has the last word, unless the sentence was not meant for us or it says something odd."""
        ear = self._ear
        if ear is None or (self.settings.listen == "wake" and (called(quick) == "" or (self._meant(quick) is None and not _LIKE_NAME.match(quick)))):
            return quick
        near = await asyncio.to_thread(names_near, quick, [*self.settings.words, *self._names()])
        text = await ear.hear(pcm, [n for n in near if n.lower() not in quick.lower()][:2])
        if ear.slow >= MOST_SLOW and self._ear is ear:
            ear.close()
            self._ear, self.settings.slow_hearing = None, True
            self._later(self._save())
            self.emit("notice", "这台电脑跑更准的识别太慢，已经换回快的那个。可以在设置的“语音”里再打开", "info")
        return text if plausible(quick, text) else quick

    # ================================================================== larger models, fetched in the background
    def wanted_packs(self) -> list[str]:
        s, out = self.settings, []
        if self._wants_ear():
            out.append(PACK)
        if self.parts.speaker is None and s.speak and (s.voice == "" or self.natural.has(s.voice)):
            out.append(self.pack_of(s.voice))
        return out

    def pack_of(self, voice: str) -> str:
        """What has to be fetched for this voice, "" for one of Windows."""
        if voice and not self.natural.has(voice):
            return ""
        return voice.partition(":")[0] or ("matcha" if self.natural.pace.get("kokoro", 0.0) > TOO_SLOW else "kokoro")

    async def _watch_packs(self) -> None:
        for id_ in self.packs.packs:
            self._fetched(id_, "ready" if self.packs.ready(id_) else "failed" if self.packs.broken(id_) else "none", text="上次用它的时候出错了，先停用" if self.packs.broken(id_) else "", quiet=True)
        await self._use_packs()
        if self.updater.root is None:
            return  # started from the source code: only when asked
        await asyncio.sleep(FIRST_LOOK_S)
        while True:
            await self._get_packs()
            for _ in range(30):
                await asyncio.sleep(60)
                if self._ear is not None and not self.listener.in_speech:
                    self._ear.rest(REST_S)
                self.natural.rest(REST_S)

    async def _get_packs(self) -> None:
        """What the settings call for and is not there yet, one after the other."""
        await self._use_packs()
        if self.updater.root is None or self.settings.use == "local":
            return  # nothing goes in or out unasked
        missing = [i for i in self.wanted_packs() if i not in self.settings.no_packs and not self.packs.ready(i) and not self.packs.broken(i)]
        if missing and not self._told_fetch:
            self._told_fetch = True
            size = sum(self.packs.packs[i].size for i in missing) / 1e6
            self.emit("notice", f"正在后台下载{'和'.join(self.packs.packs[i].title for i in missing)}，一共 {size:.0f} MB。不影响使用，下载完自动换上。不想要可以在设置的“语音”里停下", "info")
        for id_ in missing:
            await self.fetch(id_)

    def _fetched(self, id_: str, kind: str, *, done: int = 0, size: int = 0, text: str = "", quiet: bool = False) -> None:
        self.fetches[id_] = Fetch(kind, done, size or self.packs.packs[id_].size, text)
        if not quiet:
            self.emit("packs")

    async def fetch(self, id_: str, asked: bool = False) -> None:
        """Download one of the larger models and use it."""
        if asked and id_ in self.settings.no_packs:
            self.settings.no_packs.remove(id_)
            await self._save()
        if (job := self._fetching.get(id_)) is None or job.done():
            job = self._fetching[id_] = self._later(self._fetch(id_))
        await asyncio.wait({job})

    async def _fetch(self, id_: str) -> None:
        shown = 0.0

        def progress(done: int, size: int) -> None:
            nonlocal shown
            if time.monotonic() - shown > 0.4:
                shown = time.monotonic()
                self._fetched(id_, "loading", done=done, size=size)

        self._fetched(id_, "waiting")
        try:
            await self.packs.get(id_, progress)
        except PackError as exc:
            self._fetched(id_, "failed", text=str(exc))
            return
        except asyncio.CancelledError:
            self._fetched(id_, "off")
            raise
        except Exception as exc:  # noqa: BLE001 - a better voice is never worth an accident
            print(f"[Packs] {type(exc).__name__}: {exc}", flush=True)
            self._fetched(id_, "failed", text="下载时出错了")
            return
        self._fetched(id_, "ready")
        await self._use_packs()
        self.emit("notice", f"{self.packs.packs[id_].title}已经换上了" + ("" if id_ == PACK else "。可以在设置的“语音”里试听、换别的声音"), "info")
        if (voice := self._try_voice) and voice.partition(":")[0] == id_:
            self.try_voice(voice)

    async def fetch_stop(self, id_: str) -> None:
        """The user does not want it. What is already there of it stays for another time."""
        self.settings.no_packs = [*dict.fromkeys([*self.settings.no_packs, id_])]
        if (job := self._fetching.get(id_)) is not None and not job.done():
            job.cancel()
        self._fetched(id_, "off")
        await self._save()

    async def _use_packs(self) -> None:
        await self._wake_ear()
        if self.parts.speaker is None and self.settings.speak and (self.settings.voice == "" or self.natural.has(self.settings.voice)):
            try:
                await asyncio.to_thread(self.natural.warm_up, self.settings.voice)
            except Exception as exc:  # noqa: BLE001
                print(f"[SuiSheng] The voice cannot be used: {type(exc).__name__}: {str(exc)[:200]}", flush=True)

    def try_voice(self, voice: str) -> None:
        """Let the user hear it, whatever the other settings say."""
        self._try_voice = ""
        id_ = voice.partition(":")[0] if voice else ""
        if id_ and self.natural.has(voice) and self.packs.ready(id_) is None:
            self._try_voice = voice
            self._later(self.fetch(id_, True))
            self.emit("notice", "这个声音还没下载，正在下载，好了就读给你听", "info")
            return
        self.speaker.say(SAMPLE, voice=voice, speed=self.settings.speed)

    # ================================================================== history and what was sent
    def sent(self) -> list[Sent]:
        return list(self.shield.sent)

    @property
    def _history_file(self) -> Path:
        return self.store.folder / "history.json"

    def _load_history(self) -> None:
        try:
            raw = json.loads(self._history_file.read_text("utf-8"))
            self.history = [Entry(**{k: e[k] for k in Entry.__dataclass_fields__ if k in e}) for e in raw if isinstance(e, dict) and isinstance(e.get("title"), str)][:100]
        except (OSError, ValueError, TypeError):
            self.history = []
        for e in self.history:
            if e.state == "running":
                e.state = "stopped"

    def _save_history(self) -> None:
        try:
            tmp = self._history_file.with_suffix(".tmp")
            self.store.folder.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps([asdict(e) for e in list(self.history)], ensure_ascii=False), "utf-8")
            os.replace(tmp, self._history_file)
        except OSError as exc:
            print(f"[SuiSheng] History not saved: {exc}", flush=True)

    def clear_history(self) -> None:
        self.history = [e for e in self.history if e.state == "running"]
        self.shield.sent.clear()
        self._history_file.unlink(missing_ok=True)

    def again(self, title: str) -> Awaitable[None]:
        return self.submit(title)


def _speech_detector() -> tuple[Callable[[bytes], float], Callable[[], None]]:
    """The Silero network, or loudness alone when it cannot be loaded."""
    from ..audio.vad import _locate_silero_onnx, _SileroOnnxScorer, rms_dbfs

    try:
        scorer = _SileroOnnxScorer(_locate_silero_onnx())
        return scorer.score, scorer.reset_states
    except Exception as exc:  # noqa: BLE001
        print(f"[SuiSheng] Speech detector missing, using loudness: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
        return (lambda win: 1.0 if rms_dbfs(win) > -38 else 0.0), (lambda: None)


__all__ = ["Engine", "Entry", "Parts", "windows_parts"]
