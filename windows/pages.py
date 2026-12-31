"""The ordinary windows: settings, history, and what was sent to the model."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
import tkinter as tk
import webbrowser
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

from PIL import Image, ImageTk

if __package__:
    from . import look as lk
    from .sayings import ANY_TIME, SAYINGS
else:
    import look as lk
    from sayings import ANY_TIME, SAYINGS

from skydive_agent.actions.desk import APP_NAMES
from skydive_agent.app import startup
from skydive_agent.app.update import PAGE
from skydive_agent.app.version import VERSION
from skydive_agent.app.natural import VOICES
from skydive_agent.app.settings import HOTKEYS, LEVELS, LISTEN, MODES, RECOGNIZERS, THINK, USES, WEB, Settings, VendorChoice
from skydive_agent.llm.catalog import VENDORS, ModelSettings
from skydive_agent.llm.ollama import CHOICES, recommend, video_memory_gb
from skydive_agent.safety.gate import LASTING
from skydive_agent.skills.outside import ConfigError, host_of, read_config

TABS = (("model", "模型"), ("voice", "语音"), ("work", "操作"), ("outside", "工具"), ("privacy", "隐私"), ("about", "关于"))
SHORT = {"qwen": "通义千问", "doubao": "豆包", "deepseek": "DeepSeek", "kimi": "Kimi", "claude": "Claude", "chatgpt": "ChatGPT", "openai": "OpenAI", "ollama": "本地模型", "custom": "其他接口"}
LIMITS = (("0", "不限"), ("50000", "5 万"), ("100000", "10 万"), ("200000", "20 万"), ("500000", "50 万"))
NOTICE = next((p for p in (Path(__file__).resolve().parent.parent / n for n in ("NOTICE.txt", "NOTICE")) if p.is_file()), Path("NOTICE"))
OLLAMA_PAGE = "https://ollama.com/download/windows"


def free_name(key: str) -> str:
    """"send|weixin.exe" as the user reads it."""
    category, _, place = key.partition("|")
    return " · ".join(x for x in (LASTING.get(category, category), APP_NAMES.get(place, place.removesuffix(".exe"))) if x)


class Page:
    """Common parts of the three windows."""

    def __init__(self, look: lk.Look, title: str, width: int, height: int, on_close: Callable[[], None]) -> None:
        self.look, self.root, self._on_close = look, look.root, on_close
        self.win = look.window(title, width, height)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda e: self.close())

    def show(self) -> None:
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def close(self) -> None:
        if self.win.winfo_exists():
            self.root.focus_set()  # a box that is being edited reports its text first
            self.win.update_idletasks()
            self.win.destroy()
            self._on_close()

    def later(self, work: Future[Any], then: Callable[[Any, BaseException | None], None]) -> None:
        """Hand over the result of the engine on this thread, unless the window is gone by then."""
        def look_again() -> None:
            if not self.win.winfo_exists():
                return
            if work.done():
                exc = work.exception() if not work.cancelled() else RuntimeError("已取消")
                then(None if exc else work.result(), exc)
            else:
                self.root.after(60, look_again)

        look_again()


class SettingsPage(Page):
    """Every change takes effect at once. There is no "save" button to forget."""

    def __init__(self, look: lk.Look, engine: Any, *, tab: str = "model", on_close: Callable[[], None] = lambda: None, on_open: Callable[[str], None] = lambda name: None,
                 kept_out: Callable[[], bool] = lambda: True, restart: Callable[[bool], None] = lambda admin: None) -> None:
        super().__init__(look, "随声 设置", 800, 640, on_close)
        self.engine, self.s, self._open, self._kept_out, self._restart = engine, deepcopy(engine.settings), on_open, kept_out, restart
        self.tab = tab
        self._pull: Future[Any] | None = None
        self._said: tk.Label | None = None
        self.nav = look.frame(self.win, width=look.sp(150))
        self.nav.pack(side="left", fill="y")
        self.nav.pack_propagate(False)
        self.body = look.frame(self.win)
        self.body.pack(side="left", fill="both", expand=True)
        self.draw()

    # ------------------------------------------------------------------ building blocks
    def draw(self, tab: str = "") -> None:
        look, sp = self.look, self.look.sp
        same = not tab or tab == self.tab
        at = self.inner.view.yview()[0] if same and hasattr(self, "inner") and self.inner.winfo_exists() else 0.0  # type: ignore[attr-defined]
        self.tab = tab or self.tab
        lk.clear(self.nav)
        lk.clear(self.body)
        look.frame(self.nav, height=sp(16)).pack()
        for key, text in TABS:
            look.button(self.nav, text, lambda k=key: self.draw(k), "chosen" if key == self.tab else "quiet", width=122, height=34).pack(pady=sp(2))
        self.inner = look.scroll(self.body, pad=14)
        look.frame(self.inner, height=sp(6)).pack()
        getattr(self, f"_{self.tab}")()
        look.frame(self.inner, height=sp(20)).pack()
        self.inner.adopt()  # type: ignore[attr-defined]
        if at:
            self.win.update_idletasks()
            self.inner.view.yview_moveto(at)  # type: ignore[attr-defined]

    def section(self, title: str) -> tk.Frame:
        self.look.label(self.inner, title, 13, "soft", bold=True).pack(anchor="w", padx=self.look.sp(4), pady=(self.look.sp(16), self.look.sp(7)))
        return self.look.panel(self.inner)

    def row(self, panel: tk.Frame, title: str, more: str = "", *, below: bool = False, room: int = 262) -> tk.Frame:
        """A line of the panel. Returns the place for its control, on the right or below the text. `room`: how wide the explanation may be."""
        look, sp = self.look, self.look.sp
        if panel.winfo_children():
            look.rule(panel)
        row = look.frame(panel)
        row.pack(fill="x", pady=sp(9))
        place = look.frame(row)
        if not below:
            place.pack(side="right", padx=(sp(12), 0))
        text = look.frame(row)
        text.pack(side="top" if below else "left", fill="x", anchor="w")
        look.label(text, title, 14).pack(anchor="w")
        if more:
            look.label(text, more, 12, "faint", width=sp(560 if below else room)).pack(anchor="w", pady=(sp(2), 0))
        if below:
            place.pack(side="top", fill="x", pady=(sp(8), 0))
        return place

    def put(self, **changes: Any) -> None:
        for name, value in changes.items():
            setattr(self.s, name, value)
        self.send()

    def send(self) -> None:
        self.engine.call(self.engine.apply, deepcopy(self.s))

    def refresh(self, new: Settings) -> None:
        """The engine changed something, e.g. the mode by voice."""
        if new != self.s:
            self.s = deepcopy(new)
            self.draw() if self.tab != "outside" else self._draw_tools()  # what is being filled in stays

    # ------------------------------------------------------------------ model
    def _model(self) -> None:
        look, sp, s = self.look, self.look.sp, self.s
        if not s.vendor:
            look.label(self.inner, "先选一个能看屏幕的模型", 17, bold=True).pack(anchor="w", padx=sp(4), pady=(sp(12), sp(4)))
            look.label(self.inner, "听写、音量、打开软件这类操作不需要模型，现在就能用。需要 AI 看屏幕判断的事，要先选一个模型。", 13, "soft", width=sp(580)).pack(anchor="w", padx=sp(4))
        look.frame(self.inner, height=sp(14)).pack()
        grid = look.frame(look.panel(self.inner))
        grid.pack(anchor="w", pady=sp(5))
        for i, v in enumerate(VENDORS):
            look.button(grid, SHORT.get(v, VENDORS[v].short), lambda v=v: self._vendor(v), "chosen" if v == s.vendor else "plain", width=139, height=38).grid(row=i // 4, column=i % 4, padx=(0, sp(8)), pady=sp(4))
        if s.vendor:
            {"ollama": self._ollama, "chatgpt": self._chatgpt}.get(s.vendor, self._online)()
            self._team()
        panel = self.section("用量")
        look.dropdown(self.row(panel, "单个任务最多用多少 token", "到了就停下来问你要不要继续"), LIMITS, str(s.token_limit), lambda v: self.put(token_limit=int(v)), width=150).pack()

    def _vendor(self, vendor: str) -> None:
        self.s.vendor = vendor
        self.s.choice(vendor)
        self.send()
        self.draw()

    def _team(self) -> None:
        """A cloud and a local model together."""
        look, sp, s = self.look, self.look.sp, self.s
        panel = self.section("云端和本地一起用")
        if s.vendor == "ollama" or not s.has_local:
            other = "再选一个云端模型并填好 key" if s.vendor == "ollama" else "再选“本地模型”，下载一个"
            look.label(panel, f"{other}，就能让两边配合：简单操作在本机做，复杂的由云端想办法，密码管理器和网银这类窗口只给本地看。", 13, "soft", width=sp(560)).pack(anchor="w", pady=sp(8))
            return
        look.segmented(self.row(panel, "怎么分工", "两边配合：云端想步骤，本机照着做"), list(USES.items()), s.use, lambda v: (self.put(use=v), self.draw())).pack()
        self._note = look.label(panel, self.engine.team_note() if s.use == "both" else "画面都不发到网上" if s.use == "local" else "", 12, "soft", width=sp(560))
        self._note.pack(anchor="w", pady=(0, sp(8)))
        self._watch_team(self._note)

    def _watch_team(self, note: tk.Label) -> None:
        """The measured speed arrives a little later."""
        if note.winfo_exists():
            if self.s.use == "both" and (text := self.engine.team_note()) and text != note.cget("text"):
                note.configure(text=text)
            self.root.after(700, self._watch_team, note)

    def _online(self) -> None:
        look, sp, s = self.look, self.look.sp, self.s
        v, c = VENDORS[s.vendor], s.choice()
        panel = self.section(v.title)

        def change(**kw: Any) -> None:
            for k, value in kw.items():
                setattr(c, k, value)
            self.send()

        if v.id == "custom":
            look.entry(self.row(panel, "接口地址", "支持 OpenAI 兼容格式"), c.base_url, lambda t: change(base_url=t), width=300, hint="https://…/v1").pack()
        place = self.row(panel, "API key", "用 Windows 自带的加密保存在这台电脑上" if v.id != "custom" else "没有就留空")
        self._key = look.entry(place, c.key, lambda t: change(key=t), width=300, secret=True, hint="粘贴到这里")
        self._key.pack()
        if v.key_page:
            look.button(place, "去拿 key", lambda: webbrowser.open(v.key_page), "link", size=12, height=24).pack(anchor="e")
        if len(v.sites) > 1:
            here = c.base_url or v.base_url
            look.dropdown(self.row(panel, "站点", "key 是在哪个站点申请的，就选哪个"), [(url, name) for name, url in v.sites], here, lambda t: change(base_url=t), width=300).pack()
        if v.models:
            self._choose(panel, v.models)
        else:
            look.entry(self.row(panel, "模型名", "要能看图"), c.model, lambda t: change(model=t), width=300, hint="例如 qwen3-vl-8b").pack()
        if v.id == "custom":
            look.switch(self.row(panel, "完全在本机运行", "只有画面不会离开这台电脑时才打开。打开后不再涂黑隐私内容", room=480), c.on_this_pc, lambda on: change(on_this_pc=on)).pack()
        if v.note:
            look.label(panel, v.note, 12, "soft", width=sp(560)).pack(anchor="w", pady=(sp(4), sp(8)))
        self._test(panel)

    def _choose(self, panel: tk.Frame, offered: Sequence[str]) -> None:
        """Which model for every day, which one when that is stuck."""
        look, v, c = self.look, VENDORS[self.s.vendor], self.s.choice()
        fast, strong = c.model or v.fast, c.strong or v.strong or c.model or v.fast

        def change(model: str, better: str) -> None:
            c.model, c.strong = model, better
            self.send()

        names = [(m, m) for m in dict.fromkeys((*offered, fast, strong))]
        look.dropdown(self.row(panel, "平时用"), names, fast, lambda t: change(t, c.strong or strong), width=300).pack()
        if len(names) > 1:
            look.dropdown(self.row(panel, "卡住时换用", "更聪明，也更贵、更慢"), names, strong, lambda t: change(c.model or fast, t), width=300).pack()

    def _chatgpt(self) -> None:
        """Signing in happens in the browser; meanwhile this page waits."""
        look, sp, v, account = self.look, self.look.sp, VENDORS["chatgpt"], self.engine.account
        panel = self.section(v.title)
        inside = account.ready
        place = self.row(panel, "账号", account.login.email or ("已登录" if inside else "") if inside else "会打开浏览器，在 ChatGPT 的网页上登录并同意")
        note = look.label(panel, "", 13, "red", width=sp(560))

        def finish(_res: Any, exc: BaseException | None) -> None:
            if place.winfo_exists():
                self.s = deepcopy(self.engine.settings)
                self.draw()
                if exc is not None and self._said is not None and self._said.winfo_exists():
                    self._said.configure(text=str(exc))
                    self._said.pack(anchor="w", pady=(0, sp(8)))

        def go() -> None:
            btn.set_text("等你在浏览器里登录…")
            btn.enable(False)
            look.button(place, "取消", lambda: self.engine.call(self.engine.chatgpt_cancel), "link", size=12, height=24).pack(anchor="e")
            self.later(self.engine.call(self.engine.chatgpt_sign_in), finish)

        self._said = note
        if not inside:
            btn = look.button(place, "用 ChatGPT 登录", go, "primary")
            btn.pack()
        else:
            look.button(place, "退出登录", lambda: self.later(self.engine.call(self.engine.chatgpt_sign_out), finish), "plain").pack()
            self._choose(panel, account.login.models or v.models)
        look.label(panel, v.note, 12, "soft", width=sp(560)).pack(anchor="w", pady=(sp(4), sp(8)))
        if inside:
            self._test(panel)

    def _test(self, panel: tk.Frame) -> None:
        """Ask the model to find two things in a picture, and show how it did."""
        look, sp = self.look, self.look.sp
        look.rule(panel)
        row = look.frame(panel)
        row.pack(fill="x", pady=sp(10))
        result = look.frame(row)

        def run() -> None:
            self.win.focus_set()  # the key box hands over its text
            self.win.update()
            chosen = self.s.model()
            lk.clear(result)
            if chosen is None or chosen.ready():
                look.label(result, chosen.ready() if chosen else "先选一个模型", 13, "amber").pack(anchor="w")
                return
            btn.set_text("正在测试…")
            btn.enable(False)
            self.later(self.engine.call(self.engine.check_model, chosen), done)

        def done(report: Any, exc: BaseException | None) -> None:
            if not btn.winfo_exists():
                return
            btn.set_text("测试连接")
            btn.enable()
            for line in report.lines if report else [f"✗ {exc}"]:
                look.label(result, line, 13, "green" if line.startswith("✓") else "red" if line.startswith("✗") else "soft", width=sp(400)).pack(anchor="w", pady=sp(1))
            if report and self.s.vendor and (report.coords or report.base_url):
                c = self.s.choice()
                if report.coords:
                    c.coords[c.model or VENDORS[self.s.vendor].fast] = report.coords
                c.base_url = report.base_url or c.base_url
                self.send()
            if report and self.s.vendor and (report.ok or report.total_ms):
                c = self.s.choice()
                c.tested[c.model or VENDORS[self.s.vendor].fast] = f"{report.total_ms:.0f}" if report.ok else "-1"
                self.send()

        btn = look.button(row, "测试连接", run, "primary")
        btn.pack(side="left", anchor="n")
        result.pack(side="left", padx=(sp(16), 0), fill="x", expand=True)
        look.label(result, "会发一张测试图，看它能不能看图、选编号、指位置，以及要多久", 12, "faint", width=sp(400)).pack(anchor="w", pady=sp(6))

    def _ollama(self) -> None:
        look, sp, c = self.look, self.look.sp, self.s.choice()
        panel = self.section("在这台电脑上运行，免费，画面不离开电脑")
        vram = video_memory_gb()
        best = recommend(vram)
        state = self.row(panel, "Ollama", "运行本地模型的免费软件，要先装好")
        status = look.label(state, "正在检查…", 13, "soft")
        status.pack(side="left")
        place = self.row(panel, "模型", (f"显卡有 {vram:.0f} GB 显存，推荐 {best.split(':')[1].split('-')[0].upper()}" if vram >= 3 else "没有找到够用的独立显卡，看屏幕会很慢") + "。数字越大越准，也越慢")
        names = [(name, f"{name.split(':')[1].split('-')[0].upper()}（下载 {size:.1f} GB）") for name, size, _ in CHOICES]
        current = c.model or best
        if current not in dict(names):
            names.append((current, current))
        chooser = look.dropdown(place, names, current, lambda t: (self._set_local(t), check()), width=250)
        chooser.pack()
        bottom = look.frame(panel)
        note = look.label(bottom, "", 12, "soft")
        get = look.button(bottom, "下载模型", lambda: start(), "primary")
        bottom.pack(fill="x", pady=(0, sp(10)))

        def check() -> None:
            self.later(self.engine.call(self.engine.local_models), found)

        def found(res: Any, exc: BaseException | None) -> None:
            if not status.winfo_exists():
                return
            get.pack_forget()
            note.pack_forget()
            lk.clear(state)
            if exc is not None:
                look.label(state, "没有运行", 13, "amber").pack(side="left", padx=(0, sp(10)))
                look.button(state, "去下载", lambda: webbrowser.open(OLLAMA_PAGE), "link").pack(side="left")
                look.button(state, "再查一次", check, "link").pack(side="left")
                return
            version, have = res
            look.label(state, f"已运行，版本 {version}", 13, "green").pack(side="left")
            if chooser.value in have:
                note.configure(text="这个模型已经下载好了", fg=look.c["green"])
                note.pack(side="left")
                if not c.model:
                    self._set_local(chooser.value)
            else:
                get.pack(side="left", padx=(0, sp(12)))
                note.configure(text="还没有下载", fg=look.c["soft"])
                note.pack(side="left")

        def start() -> None:
            get.enable(False)
            name = chooser.value
            progress = {"text": "准备下载", "part": 0.0}
            job = self._pull = self.engine.call(self.engine.pull_model, name, lambda text, part: progress.update(text=text, part=part))

            def follow() -> None:
                if note.winfo_exists() and not job.done():
                    note.configure(text=f"{progress['text']} {progress['part'] * 100:.0f}%", fg=look.c["soft"])
                    self.root.after(250, follow)

            def done(_res: Any, exc: BaseException | None) -> None:
                if note.winfo_exists():
                    get.enable()
                    if exc is None:
                        self._set_local(name)
                        check()
                    else:
                        note.configure(text=str(exc), fg=look.c["red"])

            follow()
            self.later(job, done)

        self._test(panel)
        check()

    def _set_local(self, name: str) -> None:
        self.s.choice("ollama").model = name
        self.send()

    # ------------------------------------------------------------------ voice
    def _voice(self) -> None:
        look, s = self.look, self.s
        self._lines: list[tuple[tk.Frame, str]] = []
        panel = self.section("听")
        look.segmented(self.row(panel, "识别", {"auto": "更能听懂口语和软件名，说完多等半秒左右", "fast": "说完马上就有字，口语和软件名容易听错"}[s.recognizer]),
                       list(RECOGNIZERS.items()), s.recognizer, lambda v: (self.put(recognizer=v), self.draw())).pack()
        if s.recognizer == "auto":
            self._pack_line(panel, "funasr-nano")
        look.dropdown(self.row(panel, "热键", "短按开关麦克风，按住说话、松开就发"), list(HOTKEYS.items()), s.hotkey, lambda v: self.put(hotkey=v)).pack()
        look.segmented(self.row(panel, "麦克风什么时候开", {"short": "按热键打开，没人说话 8 秒后自动关掉", "wake": "先叫一声“随声”，再说要做什么", "always": "按热键打开，再按一次才关"}[s.listen]),
                       list(LISTEN.items()), s.listen, lambda v: (self.put(listen=v), self.draw())).pack()
        if s.listen == "wake":
            look.label(panel, "麦克风会一直开着，识别都在这台电脑上完成。没有叫“随声”时听到的话当场丢掉，不保存，也不发给任何模型。任务进行中说“停”或“暂停”不用先叫它。", 13, "soft", width=look.sp(560)).pack(anchor="w", pady=(0, look.sp(8)))
        devices = [("", "跟随 Windows 设置"), *((d, d) for d in self.engine.microphones())]
        if s.microphone and s.microphone not in dict(devices):
            devices.append((s.microphone, f"{s.microphone}（没有插上）"))
        look.dropdown(self.row(panel, "用哪个麦克风"), devices, s.microphone, lambda v: self.put(microphone=v), width=280).pack()
        lk.TextBox(look, self.row(panel, "常用词", "人名、公司名、软件名，每行一个。读音一样时优先写成这些。你改正过的词会自动加进来", below=True), s.words, lambda v: self.put(words=v), width=580, rows=3, hint="例如：张珊").pack(anchor="w")
        look.label(panel, "语音识别在这台电脑上完成，录音不会上传，也不会保存。", 12, "faint").pack(anchor="w", pady=(0, look.sp(8)))
        panel = self.section("读")
        look.switch(self.row(panel, "把回答读出来", "只在你用语音下指令时读", room=480), s.speak, lambda on: self.put(speak=on)).pack()
        voices = [("", "自动"), *VOICES, *((v, f"{v}（Windows 自带）") for v in self.engine.speaker.voices)]
        place = self.row(panel, "声音", "选一个，点“试听”")
        look.button(place, "试听", lambda: self.engine.call(self.engine.try_voice, self.s.voice)).pack(side="right", padx=(look.sp(8), 0))
        look.dropdown(place, voices if s.voice in dict(voices) else [*voices, (s.voice, s.voice)], s.voice, lambda v: (self.put(voice=v), self.draw()), width=280).pack(side="right")
        if (pack := self.engine.pack_of(s.voice)) and s.speak:
            self._pack_line(panel, pack)
        speeds = [("0.8", "慢一点"), ("1.0", "正常"), ("1.25", "快一点"), ("1.5", "很快")]
        look.segmented(self.row(panel, "语速"), speeds, str(s.speed), lambda v: (self.put(speed=float(v)), self.draw())).pack()

    def _pack_line(self, panel: tk.Frame, pack: str) -> None:
        place = self.look.frame(panel)
        place.pack(fill="x", pady=(0, self.look.sp(9)))
        self._lines.append((place, pack))
        self.packs_changed()

    def packs_changed(self) -> None:
        """How far the larger models are, also while the page is open."""
        if self.tab != "voice":
            return
        look, sp, e = self.look, self.look.sp, self.engine
        for place, pack in self._lines:
            if not place.winfo_exists():
                continue
            lk.clear(place)
            f, ear = e.fetches.get(pack), pack == "funasr-nano"
            kind, size = (f.kind, f.size / 1e6) if f is not None else ("none", 0)
            now = "现在用的是快的识别" if ear else "现在用的是 Windows 自带的声音"
            fetch, stop = (lambda pack=pack: e.call(e.fetch, pack, True)), (lambda pack=pack: e.call(e.fetch_stop, pack))
            text, color, button, do = {
                "ready": ("已经下载好，正在用", "green", "", None), "waiting": (f"准备下载（{size:.0f} MB）。{now}", "faint", "先不下", stop),
                "loading": (f"正在下载 {100 * f.done // max(1, f.size) if f else 0}%（共 {size:.0f} MB）。{now}", "accent", "停下", stop),
                "failed": (f"{f.text if f else ''}。{now}", "amber", "再试一次", fetch), "off": (f"停下了，没有下载（{size:.0f} MB）。{now}", "faint", "接着下载", fetch)}.get(
                    kind, (f"要先下载 {size:.0f} MB。{now}", "faint", "下载", fetch))
            if ear and (why := e.no_ear()):
                text, color, button, do = ("这台电脑内存不到 8 GB，用不了，所以还是用快的", "amber", "", None) if why == "memory" else ("这台电脑跑起来太慢，已经换回快的", "amber", "再试一次", lambda: e.call(e.hear_again))
            if button:
                look.button(place, button, do, "link", size=12, height=24).pack(side="right")
            look.label(place, text, 12, color, width=sp(440)).pack(side="left", anchor="w")

    # ------------------------------------------------------------------ operating
    def _work(self) -> None:
        look, s = self.look, self.s
        panel = self.section("怎么操作")
        look.segmented(self.row(panel, "模式", "也可以在悬浮条上切换，或直接说“切到引导模式”"), list(MODES.items()), s.mode, lambda v: (self.put(mode=v), self.draw())).pack()
        look.segmented(self.row(panel, "先问再做", "智能：发送、提交、付款、删除之前问一次。不问：只剩付款、删除和系统命令会问"), list(LEVELS.items()), s.confirm, lambda v: (self.put(confirm=v), self.draw())).pack()
        look.segmented(self.row(panel, "动手前想多久", {"fast": "马上就动手，复杂的话容易理解错", "auto": "简单的马上做，复杂的先想清楚", "careful": "每次都先想清楚，慢几秒"}[s.think]),
                       list(THINK.items()), s.think, lambda v: (self.put(think=v), self.draw())).pack()
        if s.no_ask:
            place = self.row(panel, "已经不再问的", "在卡片上选过“以后都不问”", below=True)
            for key in s.no_ask:
                line = look.frame(place)
                line.pack(fill="x")
                look.label(line, look.fit(free_name(key), look.sp(480)), 13, "soft").pack(side="left")
                look.button(line, "恢复询问", lambda key=key: (self.put(no_ask=[x for x in s.no_ask if x != key]), self.draw()), "link", size=12, height=26).pack(side="right")
        panel = self.section("按软件和网站区分")
        for name, title, more, hint in (
            ("plan_apps", "先看计划", "只有写在这里的才先列计划，别的都直接做", "写软件名或窗口标题里的字，每行一个"),
            ("intranet", "只画圈引导", "网银和支付网站已经包括在内。公司内网请填网址或软件名", "例如：oa.example.com"),
            ("trusted", "放宽", "这里的软件和网站不再自动变严", "例如：测试系统")):
            lk.TextBox(look, self.row(panel, title, more, below=True), getattr(s, name), lambda v, n=name: self.put(**{n: v}), width=580, rows=2, hint=hint).pack(anchor="w")
        panel = self.section("文件和搜索")
        look.dropdown(self.row(panel, "搜索引擎"), [(n, n) for n in self.engine.search_engines()], s.search, lambda v: self.put(search=v)).pack()
        place = self.row(panel, "可以整理哪些文件夹", "只在这些文件夹里移动、改名、复制。删除只进回收站", below=True)
        for f in s.folders:
            line = look.frame(place)
            line.pack(fill="x")
            look.label(line, look.fit(f, look.sp(480)), 13, "soft").pack(side="left")
            look.button(line, "移除", lambda f=f: (self.put(folders=[x for x in s.folders if x != f]), self.draw()), "link", size=12, height=26).pack(side="right")
        look.button(place, "添加文件夹", self._add_folder, "plain", size=12, height=28).pack(anchor="w", pady=(look.sp(6), 0))
        panel = self.section("后台做网页")
        look.segmented(self.row(panel, "用哪个浏览器", {"own": "随声专用的窗口，平时最小化，不占你的鼠标和屏幕", "daily": "需要 Chrome 144 以上，每次连接 Chrome 都会问你",
                                                     "off": "网页也看着屏幕操作"}[s.web]), list(WEB.items()), s.web, lambda v: (self.put(web=v), self.draw())).pack()
        if s.web == "own":
            place = self.row(panel, "登录网站", "在专用窗口里登录一次，以后一直有效。登录完关掉窗口")
            note = look.label(panel, "", 13, "red", width=look.sp(560))

            def failed(_res: Any, exc: BaseException | None) -> None:
                if exc is not None and note.winfo_exists():
                    note.configure(text=str(exc))
                    note.pack(anchor="w", pady=(0, look.sp(8)))

            look.button(place, "打开专用窗口", lambda: self.later(self.engine.call(self.engine.web_sign_in), failed), "plain").pack()
        elif s.web == "daily":
            look.label(panel, "先在 Chrome 地址栏输入 chrome://inspect/#remote-debugging，勾选允许远程调试。随声只用自己打开的标签页，要看你打开的其他标签页会先问你。", 13, "soft",
                       width=look.sp(560)).pack(anchor="w", pady=(0, look.sp(8)))
        if self.engine.is_admin() is False:
            panel = self.section("管理员窗口")
            look.button(self.row(panel, "操作用管理员身份运行的软件", "Windows 不让普通软件操作它们。需要时再重启，平时不用"), "用管理员身份重启", lambda: self._restart(True)).pack()

    # ------------------------------------------------------------------ tools from outside
    def _outside(self) -> None:
        look, sp = self.look, self.look.sp
        look.label(self.inner, "这里可以接上别人做好的工具（MCP），比如地图、笔记、代码仓库。接上以后直接说要做什么，AI 会自己挑来用，每次用之前先给你看要交给它的内容。", 13, "soft",
                   width=sp(580)).pack(anchor="w", padx=sp(4), pady=(sp(12), 0))
        self._tool_list = look.frame(self.inner)
        self._tool_list.pack(fill="x")
        self._open_tool = getattr(self, "_open_tool", "")
        self._draw_tools()
        panel = self.section("加一个")
        self._new_config = lk.TextBox(look, self.row(panel, "配置", "把工具网站给的那段 JSON 整段粘贴进来，也可以只写启动命令或网址", below=True), [], lambda v: None, width=580, rows=5,
                                      hint='例如：npx -y @modelcontextprotocol/server-filesystem D:\\资料\n或者：https://mcp.example.com/mcp', sentences=True)
        self._new_config.pack(anchor="w")
        self._new_secret = look.entry(self.row(panel, "密钥", "不需要就空着。给程序用的写成 变量名=密钥"), "", lambda t: None, width=300, secret=True)
        self._new_secret.pack()
        self._new_name = look.entry(self.row(panel, "名字", "不写就自动起一个"), "", lambda t: None, width=300)
        self._new_name.pack()
        self._new_error = look.label(panel, "", 13, "red", width=sp(560))
        look.button(panel, "添加", self._add_tool, "primary", width=92, height=32).pack(anchor="e", pady=(sp(4), sp(10)))

    def _draw_tools(self) -> None:
        """Only the list, so that a form that is half filled in stays as it is."""
        look, sp, s = self.look, self.look.sp, self.s
        lk.clear(self._tool_list)
        self._tool_state = states = self.engine.outside_states()
        if not s.outside:
            return
        look.label(self._tool_list, "已经接上的", 13, "soft", bold=True).pack(anchor="w", padx=sp(4), pady=(sp(16), sp(7)))
        panel = look.panel(self._tool_list)
        for server in s.outside:
            st = states.get(server.name)
            state, tools = (st.state, st.tools) if st else ("starting", ())
            word = {"ready": f"能用，{len(tools)} 个工具", "starting": (st.note if st else "") or "正在连接", "failed": st.note if st else "", "login": st.note if st else "", "off": st.note if st else ""}[state]
            place = self.row(panel, server.name, f"{word}\n{server.place}", room=440)
            look.switch(place, server.on, lambda on, x=server: (setattr(x, "on", on), self.send())).pack(anchor="e")
            line = look.frame(panel)
            line.pack(fill="x", pady=(0, sp(6)))
            is_open = self._open_tool == server.name and state == "ready"
            for text, act, wanted in (("登录", lambda n=server.name: self._tool_again(n, True), state == "login"), ("重新连接", lambda n=server.name: self._tool_again(n, False), state in ("failed", "login")),
                                      ("收起" if is_open else "看看有哪些工具", lambda n="" if is_open else server.name: self._show_tools(n), state == "ready" and tools), ("移除", lambda x=server: self._drop_tool(x), True)):
                if wanted:
                    look.button(line, text, act, "link", size=12, height=24).pack(side="left", padx=(0, sp(12)))
            if is_open:
                look.label(panel, "右边打开以后，AI 用这个工具不再问你。会删除、付款或运行命令的始终要问。", 12, "faint", width=sp(560)).pack(anchor="w", pady=(sp(2), sp(4)))
                for t in tools:
                    row = look.frame(panel)
                    row.pack(fill="x", pady=sp(5))
                    if t.danger:
                        look.label(row, "每次都问", 12, "faint").pack(side="right")
                    else:
                        look.switch(row, server.always.get(t.name) == t.mark, lambda on, x=server, t=t: self._always(x, t, on)).pack(side="right")
                    text = look.frame(row)
                    text.pack(side="left", anchor="w")
                    look.label(text, look.fit(t.name, sp(420)), 13).pack(anchor="w")
                    if t.about:
                        look.label(text, look.fit(t.about, sp(470), 12), 12, "faint").pack(anchor="w")
        self.inner.adopt()  # type: ignore[attr-defined]

    def tools_changed(self) -> None:
        """One of them connected, failed or offers something else."""
        if self.tab == "outside" and self.engine.outside_states() != self._tool_state:
            self._draw_tools()

    def _show_tools(self, name: str) -> None:
        self._open_tool = name
        self._draw_tools()

    def _always(self, server: Any, tool: Any, on: bool) -> None:
        server.always = {k: v for k, v in server.always.items() if k != tool.name} | ({tool.name: tool.mark} if on else {})
        self.send()

    def _tool_again(self, name: str, login: bool) -> None:
        self.later(self.engine.call(self.engine.outside_again, name, login), lambda _res, _exc: self.tools_changed())

    def _drop_tool(self, server: Any) -> None:
        if messagebox.askokcancel("随声", f"移除“{server.name}”？填过的密钥也会一起删掉。", parent=self.win):
            self.put(outside=[x for x in self.s.outside if x.name != server.name])
            self._draw_tools()

    def _add_tool(self) -> None:
        def wrong(text: str) -> None:
            self._new_error.configure(text=text)
            self._new_error.pack(anchor="w", pady=(0, self.look.sp(8)))

        try:
            new = read_config("\n".join(self._new_config.get()), self._new_name.get().strip(), self._new_secret.get())
        except ConfigError as exc:
            return wrong(str(exc))
        have = {x.name.lower() for x in self.s.outside}
        if twice := [x.name for x in new if x.name.lower() in have]:
            return wrong(f"已经有一个叫“{twice[0]}”的了，换个名字，或者先移除原来的")
        programs = [x.line for x in new if x.command]
        hosts = [f"{x.name}：{host_of(x.url)}" for x in new if x.url]
        text = ("会在你的电脑上运行：\n" + "\n".join(programs) + "\n\n它能做的事和你自己装的程序一样多，只添加你信任的。" if programs else "") + ("\n\n" if programs and hosts else "") + (
            "会连接：\n" + "\n".join(hosts) + "\n\nAI 交给它的内容会发到那里。" if hosts else "")
        if messagebox.askokcancel("添加这个工具？", text, parent=self.win):
            self.put(outside=[*self.s.outside, *new])
            self.draw()

    def _add_folder(self) -> None:
        if folder := filedialog.askdirectory(parent=self.win, title="选一个文件夹"):
            folder = os.path.normpath(folder)
            if os.path.dirname(folder) == folder:
                messagebox.showinfo("随声", "整个磁盘太大了，请选里面的一个文件夹。", parent=self.win)
            elif folder not in self.s.folders:
                self.put(folders=[*self.s.folders, folder])
                self.draw()

    # ------------------------------------------------------------------ privacy
    def _privacy(self) -> None:
        look, sp, s = self.look, self.look.sp, self.s
        look.label(self.inner, "下面这些只影响发给云端模型的内容。用本地模型时，画面不会离开这台电脑。", 13, "soft", width=sp(580)).pack(anchor="w", padx=sp(4), pady=(sp(12), 0))
        panel = self.section("发出去之前先涂黑")
        look.switch(self.row(panel, "密码框", "有的软件不标记密码框，认不出来，可以把它加进下面的黑名单", room=480), s.mask_passwords, lambda on: self.put(mask_passwords=on)).pack()
        look.switch(self.row(panel, "银行卡号和身份证号", "本机认出数字后涂黑。靠识别，不保证百分之百", room=480), s.mask_numbers, lambda on: self.put(mask_numbers=on)).pack()
        look.switch(self.row(panel, "旁边的其他窗口", room=480), s.mask_other_windows, lambda on: self.put(mask_other_windows=on)).pack()
        lk.TextBox(look, self.row(panel, "整个窗口都不发", "密码管理器、网银和支付网站已经包括在内。可以加窗口标题、软件名或网址", below=True), s.blocked, lambda v: self.put(blocked=v), width=580, rows=3, hint="例如：张珊（某个聊天窗口的标题）").pack(anchor="w")
        panel = self.section("聊天软件")
        if s.chats:
            for exe, what in s.chats.items():
                place = self.row(panel, exe.removesuffix(".exe"), "可以发给云端" if what == "allow" else "永远不发")
                look.button(place, "下次再问我", lambda e=exe: (self.put(chats={k: v for k, v in s.chats.items() if k != e}), self.draw()), "link", size=12).pack()
        else:
            look.label(panel, "第一次要把聊天窗口发给云端时，会先问你。", 13, "soft").pack(anchor="w", pady=sp(8))
        panel = self.section("检查")
        look.button(self.row(panel, "看看发了什么", "最近发出去的图片和文字，关掉软件就清空", room=440), "打开", lambda: self._open("sent")).pack()
        look.switch(self.row(panel, "录屏和共享屏幕时显示标注", "默认别人看不到圈和箭头。打开后 AI 的截图里也会有", room=480), s.show_marks_in_recordings, lambda on: self.put(show_marks_in_recordings=on)).pack()

    # ------------------------------------------------------------------ about
    def _about(self) -> None:
        look, sp, s = self.look, self.look.sp, self.s
        head = look.frame(self.inner)
        head.pack(fill="x", pady=(sp(18), 0), padx=sp(4))
        logo = tk.Label(head, bg=head["bg"], bd=0)
        look.show(logo, look.logo(48))
        logo.pack(side="left", padx=(0, sp(14)))
        words = look.frame(head)
        words.pack(side="left")
        look.label(words, "随声", 19, bold=True).pack(anchor="w")
        look.label(words, f"版本 {VERSION}，基于开源项目 MiniSkydive（Apache-2.0）", 12, "faint").pack(anchor="w")
        panel = self.section("更新")
        self._news = look.frame(panel)
        self._news.pack(fill="x")
        self.news_changed()
        more = "打开随声时查一次，之后每 6 小时查一次。只到 GitHub 上看版本号，不发送你的任何内容" if s.use != "local" else "现在选的是“只用本地”，所以不会自动查。可以点上面的按钮自己查"
        look.switch(self.row(panel, "有新版时告诉我", more, room=440), s.look_for_updates, lambda v: self.put(look_for_updates=v)).pack()
        panel = self.section("平时")
        if startup.command() or startup.is_on():
            look.switch(self.row(panel, "开机时自动打开", "安静地打开，不弹窗口", room=480), startup.is_on(), startup.switch).pack()
        look.switch(self.row(panel, "不用时缩成小按钮", "没事做 8 秒后只留下麦克风，鼠标移上去就展开", room=480), s.shrink, lambda on: self.put(shrink=on)).pack()
        panel = self.section("外观")
        look.segmented(self.row(panel, "颜色"), [("auto", "跟随系统"), ("light", "浅色"), ("dark", "深色")], s.theme, lambda v: self.put(theme=v)).pack()
        panel = self.section("这台电脑")
        good = self._kept_out()
        look.label(self.row(panel, "AI 的截图里看不到随声自己", "" if good else "这个版本的 Windows 太旧，做不到。标注可能会出现在截图里"), "正常" if good else "不支持", 13, "green" if good else "amber").pack()
        folder = str(self.engine.store.folder)
        look.button(self.row(panel, "设置和日志", "日志里没有 key，卡号和邮箱已经打码。有问题时可以发出来排查", room=440), "打开文件夹", lambda: _reveal(folder)).pack()
        if NOTICE.is_file():
            look.button(self.row(panel, "开源许可", "随声用到的开源项目"), "查看", lambda: _reveal(str(NOTICE))).pack()
        look.button(self.row(panel, "清空历史", "任务历史和“看看发了什么”"), "清空", lambda: self.engine.call(self.engine.clear_history), "danger").pack()


    def news_changed(self) -> None:
        """The line about new versions, also while the page is open."""
        if self.tab != "about" or not self._news.winfo_exists():
            return
        look, sp, e, n = self.look, self.look.sp, self.engine, self.engine.news
        lk.clear(self._news)
        row = look.frame(self._news)
        row.pack(fill="x", pady=sp(9))
        side = look.frame(row)
        side.pack(side="right", padx=(sp(12), 0))
        text = look.frame(row)
        text.pack(side="left", fill="x", anchor="w")
        title, more, color = {
            "looking": ("正在查…", "", "faint"), "latest": ("已经是最新版", "", "faint"), "found": (f"有新版 {n.version}", n.text or "；".join(x.rstrip("。") for x in n.lines), "faint"),
            "loading": (f"正在下载 {n.version}", "进度在悬浮条上面的卡片里", "faint"), "waiting": (f"{n.version} 下载好了", "做完现在的事就更新", "faint"),
            "ready": (f"正在安装 {n.version}", "", "faint"), "installing": (f"正在安装 {n.version}", "", "faint"), "failed": ("没有更新成" if n.version else "没有查到", n.text, "amber")}.get(n.kind, ("新版本", "", "faint"))
        look.label(text, title, 14).pack(anchor="w")
        if more:
            look.label(text, more, 12, color, width=sp(400)).pack(anchor="w", pady=(sp(2), 0))
        if n.version and e.updater.root is None:
            look.button(side, "打开下载页面", lambda: webbrowser.open(PAGE)).pack()
        elif n.kind in ("found", "failed") and n.version:
            look.button(side, "更新" if n.kind == "found" else "再试一次", lambda: e.call(e.update_now), "primary").pack()
        elif n.kind in ("idle", "latest", "failed"):
            look.button(side, "检查更新", lambda: e.call(e.update_look, True)).pack()


class HistoryPage(Page):
    def __init__(self, look: lk.Look, engine: Any, *, on_close: Callable[[], None] = lambda: None, again: Callable[[str], None] = lambda title: None,
                 keep: Callable[[float], None] = lambda ts: None) -> None:
        super().__init__(look, "随声 历史记录", 620, 600, on_close)
        self.engine, self._again = engine, again
        self._keep = keep
        self._opened: set[float] = set()
        self._seen: Any = None
        self.draw()

    def draw(self) -> None:
        look, sp = self.look, self.look.sp
        entries = list(self.engine.history)
        self._seen = self._mark(entries)
        lk.clear(self.win)
        if not entries:
            look.label(self.win, "还没有做过任务", 15, "faint").place(relx=0.5, rely=0.45, anchor="center")
            return
        inner = look.scroll(self.win, pad=16)
        look.frame(inner, height=sp(12)).pack()
        for e in entries:
            self._entry(inner, e)
        inner.adopt()  # type: ignore[attr-defined]

    @staticmethod
    def _mark(entries: Sequence[Any]) -> Any:
        return [(e.ts, e.state, len(e.steps)) for e in entries]

    def tick(self) -> None:
        if self.win.winfo_exists() and self._mark(self.engine.history) != self._seen:
            self.draw()

    def _entry(self, inner: tk.Frame, e: Any) -> None:
        look, sp = self.look, self.look.sp
        panel = look.panel(inner)
        word, color = {"running": ("进行中", "accent"), "done": ("完成", "green"), "stopped": ("停下了", "amber")}.get(e.state, ("没做成", "red"))
        head = look.frame(panel)
        head.pack(fill="x", pady=(sp(5), sp(2)))
        look.label(head, word, 12, color, bold=True).pack(side="right", padx=(sp(10), 0))
        look.label(head, _when(e.ts), 12, "faint").pack(side="right", padx=(sp(10), 0))
        look.label(head, e.title, 14, bold=True, width=sp(400), lines=3).pack(side="left")
        if e.meant and e.meant != e.title:
            look.label(panel, f"理解成：{e.meant}", 12, "faint", width=sp(550), lines=2).pack(anchor="w", pady=(sp(1), 0))
        if e.note:
            look.label(panel, e.note, 13, "soft", width=sp(550), lines=6).pack(anchor="w", pady=(sp(2), 0))
        foot = look.frame(panel)
        foot.pack(fill="x", pady=(sp(4), sp(2)))
        look.label(foot, cost(e), 12, "faint").pack(side="left")
        if e.state != "running":
            look.button(foot, "再做一次", lambda: self._again(e.title), "link", size=12, height=24).pack(side="right")
        if e.ts in self.engine.trails:
            look.button(foot, "保存为流程", lambda: self._keep(e.ts), "link", size=12, height=24).pack(side="right")
        if e.steps:
            look.button(foot, "收起" if e.ts in self._opened else f"看 {len(e.steps)} 步", lambda: self._toggle(e.ts), "link", size=12, height=24).pack(side="right")
        if e.ts in self._opened:
            for i, (text, status) in enumerate(e.steps, 1):
                look.label(panel, f"{i}. {text}" + ("" if status == "ok" else "（没成功）"), 12, "soft" if status == "ok" else "amber", width=sp(540)).pack(anchor="w")
            look.frame(panel, height=sp(6)).pack()
        look.frame(inner, height=sp(8)).pack()

    def _toggle(self, ts: float) -> None:
        self._opened ^= {ts}
        self.draw()


class HelpPage(Page):
    """What can be said. A click puts the sentence into the box of the bar: seen, changed if necessary, sent with Enter."""

    def __init__(self, look: lk.Look, *, on_close: Callable[[], None] = lambda: None, pick: Callable[[str], None] = lambda text: None, hotkey: str = "Ctrl + 空格") -> None:
        super().__init__(look, "随声 能说什么", 640, 620, on_close)
        sp = look.sp
        inner = look.scroll(self.win, pad=16)
        look.label(inner, f"按 {hotkey} 说，或者点一句放进输入框，按回车就做。不用一字不差，意思对就行。", 13, "soft", width=sp(570)).pack(anchor="w", padx=sp(4), pady=(sp(14), 0))
        for title, more, model, examples in SAYINGS:
            head = look.frame(inner)
            head.pack(fill="x", padx=sp(4), pady=(sp(16), sp(7)))
            look.label(head, title, 14, bold=True).pack(side="left")
            look.label(head, "　".join(x for x in (more, "" if model else "不用 AI") if x), 12, "faint").pack(side="left", padx=(sp(10), 0))
            self._row(inner, [(text, lambda text=text: pick(text)) for text in examples])
        look.label(inner, "做事的时候随时能说", 14, bold=True).pack(anchor="w", padx=sp(4), pady=(sp(16), sp(7)))
        look.label(inner, "　".join(f"“{x}”" for x in ANY_TIME), 13, "soft", width=sp(570)).pack(anchor="w", padx=sp(4))
        look.label(inner, "听错了？在输入框里按 ↑ 找回那句话，改好按回车，改过的词会记住。不想每次按热键？在“设置 → 语音”里选“叫‘随声’才应”。", 13, "soft", width=sp(570)).pack(anchor="w", padx=sp(4), pady=(sp(10), sp(20)))
        inner.adopt()  # type: ignore[attr-defined]

    def _row(self, inner: tk.Frame, items: list[tuple[str, Callable[[], None]]]) -> None:
        """Buttons one after the other, in as many lines as they need."""
        look, sp, used, line = self.look, self.look.sp, 0, None
        for text, act in items:
            width = look.font(13).measure(text) + sp(28)
            if line is None or used + width > sp(585):
                line, used = look.frame(inner), 0
                line.pack(fill="x", padx=sp(4), pady=(0, sp(7)))
            look.button(line, text, act, "plain").pack(side="left", padx=(0, sp(7)))
            used += width + sp(7)


def cost(e: Any) -> str:
    """Where the time went, and what it used."""
    parts = []
    for text, keys in (("看屏幕", ("see_ms", "settle_ms")), ("等模型", ("first_ms", "model_ms")), ("动手", ("act_ms",))):
        if e.ms and (ms := sum(e.ms.get(k, 0) for k in keys)) >= 50:
            parts.append(f"{text} {ms / 1000:.1f} 秒")
    used = e.tokens.get("in", 0) + e.tokens.get("out", 0) if e.tokens else 0
    if used:
        hit = e.tokens.get("cached", 0)
        parts.append(f"{used:,} token" + (f"（{hit * 100 // max(1, e.tokens['in'])}% 走缓存）" if hit else ""))
    if e.tokens and (n := e.tokens.get("local", 0)):
        parts.append(f"本地 AI 答了 {n} 次")
    return "　".join(parts) or "没有用到 AI"


class SentPage(Page):
    """Exactly what left the computer: every picture and every word, after blacking out."""

    def __init__(self, look: lk.Look, engine: Any, *, on_close: Callable[[], None] = lambda: None) -> None:
        super().__init__(look, "随声 看看发了什么", 900, 640, on_close)
        self.engine = engine
        self.items = list(reversed(engine.sent()))
        self.at = 0
        self.side = look.frame(self.win, width=look.sp(210))
        self.main = look.frame(self.win)
        if not self.items:
            text = look.frame(self.win)
            text.place(relx=0.5, rely=0.45, anchor="center")
            look.label(text, "这次打开随声以后，还没有往云端发过东西", 15, "faint").pack()
            return
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        self.main.pack(side="left", fill="both", expand=True)
        self.draw()

    def draw(self) -> None:
        look, sp = self.look, self.look.sp
        lk.clear(self.side)
        lk.clear(self.main)
        bar = look.scroll(self.side, pad=8)
        look.frame(bar, height=sp(10)).pack()
        for i, s in enumerate(self.items):
            look.button(bar, f"{time.strftime('%H:%M:%S', time.localtime(s.ts))}  {len(s.images)} 图", lambda i=i: self._go(i), "chosen" if i == self.at else "quiet", width=180, height=32).pack(pady=sp(1))
        bar.adopt()  # type: ignore[attr-defined]
        s = self.items[self.at]
        inner = look.scroll(self.main, pad=14)
        kb = sum(len(j) for j in s.images) / 1024
        look.label(inner, f"发给 {s.provider}，{len(s.images)} 张图（{kb:.0f} KB），{len(s.text)} 个字", 13, "soft").pack(anchor="w", pady=(sp(14), sp(8)))
        for jpeg in s.images:
            img = Image.open(io.BytesIO(jpeg))
            img.thumbnail((sp(630), sp(460)), Image.Resampling.LANCZOS)
            lab = tk.Label(inner, bg=inner["bg"], bd=0)
            look.show(lab, ImageTk.PhotoImage(img, master=self.root))
            lab.pack(anchor="w", pady=(0, sp(8)))
        panel = look.panel(inner)
        look.label(panel, s.text, 12, "soft", width=sp(590)).pack(anchor="w", pady=sp(8))
        inner.adopt()  # type: ignore[attr-defined]

    def _go(self, i: int) -> None:
        self.at = i
        self.draw()


def _when(ts: float) -> str:
    s = time.time() - ts
    if s < 60:
        return "刚刚"
    if s < 3600:
        return f"{int(s // 60)} 分钟前"
    t = time.localtime(ts)
    return time.strftime("%H:%M" if t[:3] == time.localtime()[:3] else "%m-%d %H:%M", t)


def _reveal(path: str) -> None:
    """A folder in the file manager, or a text file in the editor."""
    if os.path.isfile(path):
        subprocess.Popen(["notepad.exe" if sys.platform == "win32" else "xdg-open", path])  # noqa: S603, S607
        return
    os.makedirs(path, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path])  # noqa: S603, S607


__all__ = ["HistoryPage", "ModelSettings", "SentPage", "SettingsPage", "VendorChoice", "cost"]
