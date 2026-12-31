"""SuiSheng: the program itself. Windows and drawings live on this thread, everything else in the engine."""
from __future__ import annotations

import ctypes
import os
import queue
import re
import sys
import time
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE.parent / "src"):
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import look as lk  # noqa: E402
from bar import Bar  # noqa: E402
from canvas import Canvas  # noqa: E402
from cards import Cards  # noqa: E402

from skydive_agent.app import log, packs  # noqa: E402
from skydive_agent.app.engine import Engine  # noqa: E402
from skydive_agent.app.settings import HOTKEYS, Settings, Store  # noqa: E402
from skydive_agent.app.version import VERSION  # noqa: E402

BUSY = ("working", "looking", "thinking", "acting", "waiting", "asking", "your_turn", "paused", "taken", "dictating")
ASIDE_S = 1.2
FULL_S = 0.7  # another program has filled the screen for this long: the bar makes way
_SET_UP = re.compile(r"API key|设置|余额|额度|登录|控制台|没有开通|换一个.{0,8}模型|请换一")
TROUBLE = 70


class OneCopy:
    """The program runs once. Starting it again shows the bar of the copy that is running."""

    def __init__(self, name: str = "SuiSheng") -> None:
        self.first, self._event, self._leave = True, None, None
        if sys.platform != "win32":
            return
        self._k = k = ctypes.WinDLL("kernel32", use_last_error=True)
        for fn in ("CreateMutexW", "CreateEventW"):
            getattr(k, fn).restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k.SetEvent.argtypes = k.CloseHandle.argtypes = [ctypes.c_void_p]
        self._name = name
        self._event = k.CreateEventW(None, False, False, f"Local\\{name}.Show")
        self._leave = k.CreateEventW(None, False, False, f"Local\\{name}.Quit")
        self._take()

    def _take(self) -> None:
        self._mutex = self._k.CreateMutexW(None, False, f"Local\\{self._name}.Running")
        self.first = ctypes.get_last_error() not in (183, 5)  # it exists, or it belongs to a copy with administrator rights
        if not self.first and self._mutex:
            self._k.CloseHandle(self._mutex)

    def wait(self, seconds: float) -> bool:
        """For a restart: the old copy needs a moment to close."""
        end = time.monotonic() + seconds
        while not self.first and time.monotonic() < end:
            time.sleep(0.1)
            self._take()
        return self.first

    def call(self) -> None:
        if self._event:
            self._k.SetEvent(self._event)

    def called(self) -> bool:
        return bool(self._event) and self._k.WaitForSingleObject(self._event, 0) == 0

    def told_to_quit(self) -> bool:
        """The installer asks for this before it replaces the files."""
        return bool(self._leave) and self._k.WaitForSingleObject(self._leave, 0) == 0


class App:
    def __init__(self, root: tk.Tk, *, engine: Any = None, once: OneCopy | None = None, scale: float = 0.0, quiet: bool = False) -> None:
        self.root, self.once, self._scale, self._quiet = root, once, scale, quiet
        self._said: list[tuple[str, bool]] = []  # for the arrow key in the box
        self._full = 0.0  # since then another program has had the whole screen
        self.events: queue.SimpleQueue[tuple[Any, ...]] = queue.SimpleQueue()
        self.new_user = False
        if engine is None:
            store = Store()
            self.new_user = not store.path.exists()
            engine = Engine(lambda *e: self.events.put(e), store=store)
        self.engine = engine
        self.busy = self.ready = self._closing = False
        self._typing = False
        self._offer: Any = None  # a new version that has not been mentioned yet
        self._offered: set[str] = set()
        self._aside = 0.0
        self._slow = self._drawn = 0.0
        self._tops: tuple[Any, ...] = ()
        self.pages: dict[str, Any] = {}
        root.report_callback_exception = self._trouble  # type: ignore[assignment]
        self._build(engine.settings)
        self.bar.set_state("waiting", "正在准备…")
        if not quiet:  # started together with Windows: nobody is waiting for it
            self.bar.show()
        else:
            self.bar.hide()

    def _build(self, s: Settings) -> None:
        self.theme = s.theme
        self.look = lk.Look(self.root, s.theme, self._scale)
        self.cards = Cards(self.look, self._under_the_cards, on_answer=lambda cid, option: self.engine.call(self.engine.answer, cid, option))
        self.canvas = Canvas(self.look, hidden=not s.show_marks_in_recordings, on_show=self._on_top)
        self.bar = Bar(self.look, self.does, mode=s.mode, hotkey=HOTKEYS[s.hotkey], pos=s.bar_pos, said=self._said)

    def _under_the_cards(self) -> tuple[int, int, int, int]:
        self.bar.grow()
        return self.bar.rect()

    def start(self) -> None:
        self.engine.start()
        self.pump()

    def run(self) -> None:
        self.start()
        self.root.mainloop()

    # ------------------------------------------------------------------ the clock
    def pump(self) -> None:
        """Take over what the engine reports, then let things move. Quick while something is going on."""
        if self._closing:
            return
        for _ in range(200):
            try:
                name, *args = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                getattr(self, f"on_{name}")(*args)
            except Exception:  # noqa: BLE001 - one bad drawing must not stop the program
                self._trouble(*sys.exc_info())
        self._tick()
        lively = self.busy or self.bar.moving or self.canvas.active or self._aside
        self.root.after(15 if lively else 50, self.pump)

    def _tick(self) -> None:
        now = time.monotonic()
        tops = tuple(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        if tops != self._tops:
            self._tops = tops
            self.engine.windows = frozenset(h for w in tops if (h := lk.handle(w)))
            self.engine.exposed = not (self.bar.win.kept_out and self.canvas.kept_out)
        if now - self._drawn >= 0.03:
            self._drawn = now
            if self.bar.moving:
                self.bar.tick(self.engine.level)
            if self.canvas.active:
                self.canvas.tick(self.root.winfo_pointerxy(), now)
                if not self.canvas.active:
                    self.bar.go_home()
        if self._aside and now >= self._aside:
            self._step_back()
        if self._typing != (typing := self.bar.typing):
            self._typing = typing
            self.engine.call(self.engine.composing, typing)
        if now - self._slow >= 0.2:
            self._slow = now
            if self.cards.active:
                self.cards.tick(now)
            self._quiet_times(now)
            if self._offer is not None and self.ready and not (self.busy or self.cards.active or not self.bar.visible):
                n, self._offer = self._offer, None
                self.cards.update(n, self._update)
            for name in ("history", "flows"):
                if (page := self.pages.get(name)) is not None:
                    page.tick()
            if self.once is not None and self.once.told_to_quit():
                self.quit()
                return
            if self.once is not None and self.once.called():
                self.bar.show()

    def _quiet_times(self, now: float) -> None:
        """Nothing goes on: the bar takes less room, and none at all while a film or a slide show has the screen."""
        bar, e = self.bar, self.engine
        idle = self.ready and not self.busy and bar.mic in ("off", "standby") and bar.recording is None and not self.cards.active
        if not (idle and not bar.hidden and not bar.typing and lk.screen_taken(bar.rect())):
            self._full = 0.0
            bar.make_way(False)
        elif not self._full:
            self._full = now
        elif now - self._full >= FULL_S:
            bar.make_way(True)
        bar.rest(idle and e.settings.shrink and (bool(e.history) or self._quiet) and not self.pages)

    def _trouble(self, kind: Any, exc: Any, trace: Any) -> None:
        print("[SuiSheng] " + "".join(traceback.format_exception(kind, exc, trace))[-1500:], flush=True)

    # ------------------------------------------------------------------ from the engine
    def on_ready(self) -> None:
        self.ready = True
        self.bar.set_state("idle")
        self._said[:0] = [(e.title, False) for e in reversed(self.engine.history[:30])]
        if self._quiet:
            self.bar.show()
            if self.engine.settings.shrink:
                self.bar.shrink()
        elif self.new_user:
            self.open("settings")

    def on_state(self, name: str, detail: str = "") -> None:
        self.busy = name in BUSY
        self.bar.set_state(name, detail)
        if name != "asking":
            self.cards.answered()
        if name in ("your_turn", "taken", "asking", "paused") and self.bar.hidden:
            self.bar.show()

    def on_step(self, text: str, status: str, rect: Any = None) -> None:
        if self._aside:
            self._step_back()
        if status == "ok":
            self.bar.step(text)
            if rect and self.canvas.hidden and not self.engine.exposed:  # in a screenshot the flash would pass for a change
                self.canvas.flash(rect)
        else:
            self.bar.flash(f"{text}，没有成功", "amber", 1.4)

    def on_say(self, text: str) -> None:
        self.cards.answer(text)

    def on_ask(self, question: str) -> None:
        self.cards.answer(question, asking=True)

    def on_task(self, title: str, state: str, note: str = "") -> None:
        if state == "running":
            self.canvas.clear()
            self.bar.go_home()
            return
        self.canvas.let_go()
        if state == "done":
            self.bar.flash(note if note and len(note) <= 30 else "完成", "green")
        elif state == "failed" and note:
            setup = (("打开设置", lambda: self.open("settings", "model")),) if _SET_UP.search(note) else ()
            self.cards.notice(note, "warn", buttons=(*setup, ("再试一次", lambda: self.does("again")), ("改一改", lambda: self.bar.put(*self.engine.last_goal))))
        elif note:
            self.cards.notice(note, "info")

    def on_retitle(self, title: str) -> None:
        self.bar.flash(title, "accent", 1.6)

    def on_understood(self, text: str) -> None:
        self.bar.flash(f"明白：{text}", "accent", 2.0)

    def on_packs(self) -> None:
        if (page := self.pages.get("settings")) is not None:
            page.packs_changed()

    def on_learned(self, word: str) -> None:
        self.cards.notice(f"记住了“{word}”，以后读音一样就写成它", "ok", buttons=(("不用记", lambda: self.engine.call(self.engine.forget_word, word)),), name="learned")

    def on_kept(self, _ts: float) -> None:
        self.bar.can_keep = True
        self.cards.offer("保存为流程", lambda: self.does("keep"))

    def on_recording(self, n: int | None, line: str = "") -> None:
        self.bar.set_recording(n, line)
        if n is not None and self.bar.hidden:
            self.bar.show()

    def on_draft(self, script: Any, goal: str) -> None:
        self.open("flows")
        self.pages["flows"].open(script, goal, fresh=True)

    def on_heard(self, text: str, final: bool) -> None:
        self.bar.hear(text, final)

    def on_added(self, text: str, kind: str) -> None:
        self.bar.flash(f"{'排在后面' if kind == 'after' else '收到'}：{text}", "accent", 1.8)

    def on_mic(self, state: str) -> None:
        if state in ("on", "hearing") and not self.bar.visible:
            self.bar.show()
        self.bar.set_mic(state)

    def on_card(self, cid: int, card: Any) -> None:
        if not self.bar.visible:
            self.bar.show()
        self.cards.ask(cid, card)

    def on_card_gone(self, cid: int) -> None:
        self.cards.gone(cid)

    def on_annotate(self, shape: str, rect: Any, text: str = "", number: int = 0, hwnd: int = 0) -> None:
        if shape == "clear" or rect is None:
            self.canvas.clear()
            self.bar.go_home()
            return
        self.bar.avoid(rect)
        self.canvas.add(shape, rect, text, number, hwnd)
        if not self.busy:
            self.canvas.let_go()

    def on_numbers(self, items: Any, hwnd: int = 0) -> None:
        self.canvas.numbers(items, hwnd)

    def on_metrics(self, data: dict[str, Any]) -> None:
        pass  # the history shows them

    def on_notice(self, text: str, kind: str = "info") -> None:
        self.cards.notice(text, kind)

    # ------------------------------------------------------------------ a new version
    def on_update(self, n: Any) -> None:
        self.bar.newer = n.version if n.kind in ("found", "failed") else ""
        if (page := self.pages.get("settings")) is not None:
            page.news_changed()
        if n.kind == "found" and not n.asked:
            if n.version not in self._offered and n.version != self.engine.settings.update_later:
                self._offered.add(n.version)
                self._offer = n
        elif n.kind in ("looking", "latest"):
            if n.asked:
                self.bar.flash("正在查有没有新版" if n.kind == "looking" else "已经是最新版", "accent" if n.kind == "looking" else "green", 1.6)
        elif n.kind != "failed" or n.asked:
            self._offer = None
            self._offered.add(n.version)
            self.cards.update(n, self._update)
        if n.kind == "ready":
            self.root.after_idle(self._put_in_place)

    def _update(self, what: str) -> None:
        e = self.engine
        if what == "page":
            from skydive_agent.app.update import PAGE

            webbrowser.open(PAGE)
        elif what == "now" and not e.news.version:
            e.call(e.update_look, True)
        elif what in ("now", "later", "cancel"):
            e.call({"now": e.update_now, "later": e.update_later, "cancel": e.update_cancel}[what])

    def _put_in_place(self) -> None:
        self.engine.call(self.engine.update_install if self._nothing_unsaved("更新") else self.engine.update_cancel)

    def on_outside(self) -> None:
        if (page := self.pages.get("settings")) is not None:
            page.tools_changed()

    def on_setup(self, text: str) -> None:
        self.open("settings", "model")
        self.cards.notice(text, "warn")

    def on_settings(self, s: Settings) -> None:
        if s.theme != self.theme:
            self._dress_again(s)
        self.bar.set_mode(s.mode)
        self.bar.hotkey = HOTKEYS[s.hotkey]
        self.bar.set_state(self.bar.state, self.bar.detail)
        self.canvas.set_hidden(not s.show_marks_in_recordings)
        if (page := self.pages.get("settings")) is not None:
            page.refresh(s)

    def on_open(self, name: str) -> None:
        self.open(name)

    def on_speaking(self, on: bool) -> None:
        pass

    def on_step_aside(self) -> None:
        """The place to click lies under our own window."""
        self._aside = time.monotonic() + ASIDE_S
        self.bar.step_aside(True)
        self.cards.step_aside(True)
        self.root.update_idletasks()

    def on_curtain(self, down: bool) -> None:
        """Only where Windows cannot keep our windows out of screenshots."""
        self.canvas.step_aside(down)
        if down or not self._aside:
            self.bar.step_aside(down)
            self.cards.step_aside(down)
        self.root.update_idletasks()
        if down:
            self.engine.behind.set()

    def _step_back(self) -> None:
        self._aside = 0.0
        self.bar.step_aside(False)
        self.cards.step_aside(False)

    def _on_top(self) -> None:
        if hasattr(self, "bar"):
            self.bar.win.lift()
            self.cards.lift()

    # ------------------------------------------------------------------ from the bar
    def does(self, what: str, *args: Any) -> None:
        e = self.engine
        if what == "placed":
            self.cards.arrange()
        elif what == "say":
            e.call(e.submit, args[0], "text")
        elif what == "correct":
            e.call(e.correct, *args)
        elif what == "again":
            e.call(e.once_more)
        elif what == "mic":
            e.call(e.toggle_mic)
        elif what == "stop":
            e.call(e.stop)
        elif what == "resume":
            e.call(e.resume)
        elif what == "mode":
            e.call(e.set_mode, args[0])
        elif what == "moved":
            e.call(e.place_bar, list(args))
        elif what == "leave":
            e.call(e.leave_box)
        elif what == "open":
            self.open(args[0])
        elif what in ("record", "recorded", "not_recorded", "keep"):
            if what == "record" and (page := self.pages.get("flows")) is not None:
                page.win.iconify()  # out of the way; it comes back with the result
            e.call({"record": e.record_start, "recorded": e.record_finish, "not_recorded": e.record_cancel, "keep": e.flow_from_task}[what])
        elif what == "update":
            self._update(args[0])
        elif what == "hide":
            self.bar.hide()
        elif what == "quit":
            self._ask_to_quit()

    def _nothing_unsaved(self, what: str) -> bool:
        """Asks only when something would be lost."""
        from tkinter import messagebox

        page = self.pages.get("flows")
        return page is None or not page.unsaved or bool(messagebox.askyesno("还没有保存", f"有流程还没有保存，{what}后就没有了。要{what}吗？", parent=page.win, default="no"))

    def _ask_to_quit(self) -> None:
        if self._nothing_unsaved("退出"):
            self.quit()

    def open(self, name: str, tab: str = "") -> None:
        import pages  # not needed at every start

        if (page := self.pages.get(name)) is not None and name != "sent":
            if tab:
                page.draw(tab)
            page.show()
            return
        if page is not None:
            page.close()
        gone = lambda: self._gone(name)  # noqa: E731
        if name == "settings":
            page = pages.SettingsPage(self.look, self.engine, tab=tab or "model", on_close=gone, on_open=self.open, kept_out=lambda: self.bar.win.kept_out and self.canvas.kept_out, restart=self.restart)
        elif name == "history":
            page = pages.HistoryPage(self.look, self.engine, on_close=gone, again=lambda title: self.does("say", title), keep=lambda ts: self.engine.call(self.engine.flow_from_task, ts))
        elif name == "help":
            page = pages.HelpPage(self.look, on_close=gone, pick=self.bar.put, hotkey=self.bar.hotkey)
        elif name == "flows":
            import flows

            page = flows.FlowsPage(self.look, self.engine, on_close=gone, record=lambda: self.does("record"))
        else:
            page = pages.SentPage(self.look, self.engine, on_close=gone)
        self.pages[name] = page
        page.show()

    def _gone(self, name: str) -> None:
        self.pages.pop(name, None)
        if name == "settings" and self.new_user and self.engine.settings.vendor and not self._closing:  # the first thing a new user wants to know
            self.new_user = False
            self.root.after_idle(lambda: self.open("help"))

    def _dress_again(self, s: Settings) -> None:
        """Other colors: make every window anew."""
        new, self.new_user = self.new_user, False
        opened, before = {n: getattr(p, "tab", "") for n, p in self.pages.items()}, self.pages.get("flows")
        if before is not None:
            before._take()
        self._close_pages()
        state, hidden, newer = (self.bar.state, self.bar.detail, self.bar.mic), self.bar.hidden, self.bar.newer
        recording, keep = self.bar.recording, self.bar.can_keep
        self.cards.close()
        self.canvas.close()
        self.bar.close()
        s.bar_pos = s.bar_pos or []
        self._build(s)
        self.bar.set_mic(state[2])
        self.bar.set_state(*state[:2])
        self.bar.can_keep, self.bar.newer = keep, newer
        self.bar.set_recording(*(recording or (None,)))
        if not hidden:
            self.bar.show()
        for name, tab in opened.items():
            self.open(name, tab)
        if before is not None:
            self.pages["flows"].take_over(before)
        self.new_user = new

    def _close_pages(self) -> None:
        for name, page in list(self.pages.items()):
            page.close(**({"ask": False} if name == "flows" else {}))

    # ------------------------------------------------------------------ the end
    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._close_pages()
        for w in self.root.winfo_children():
            if isinstance(w, tk.Toplevel):
                w.withdraw()
        self.root.update_idletasks()
        self.engine.close()
        self.root.destroy()

    def restart(self, admin: bool = False) -> None:
        """Close and open again, with more rights if the user agrees to the question of Windows."""
        if sys.platform != "win32":
            return
        from skydive_agent.actions.windows_executor import relaunch_windows_as_admin

        exe = os.environ.get("SUISHENG_EXE", "")
        run, args = (exe, []) if os.path.isfile(exe) else (sys.executable, [str(HERE / "suisheng.py")])
        if relaunch_windows_as_admin(run, [*args, "--after-restart"]):
            self.quit()


_ROOTS: list[tk.Tk] = []  # kept to the end: Tcl ends the whole program when another thread clears one away


def window() -> tk.Tk:
    """The first window. Now and then Windows keeps a file of the library back for a moment, right after an installation above all."""
    for again in (True, True, True, True, False):
        try:
            root = tk.Tk()
            _ROOTS.append(root)
            return root
        except tk.TclError as exc:
            if not again:
                raise
            print(f"[SuiSheng] No window yet: {str(exc)[:200]}", flush=True)
            time.sleep(0.3)
    raise AssertionError


def main() -> int:
    """Exit codes: 0 closed by the user, TROUBLE after an error (the launcher then opens the program once more)."""
    try:
        return _main()
    except Exception:  # noqa: BLE001 - it has to end up in the log
        traceback.print_exc()
        return TROUBLE


def _main() -> int:
    from skydive_agent.actions.windows_executor import enable_windows_dpi_awareness

    once = OneCopy()
    quiet = "--quiet" in sys.argv
    if not once.first and not ("--after-restart" in sys.argv and once.wait(10)):
        if not quiet:
            once.call()
        return 0
    store = Store()
    path = log.start(store.folder)
    print(f"[SuiSheng] {VERSION} starts. Python {sys.version.split()[0]}, {sys.platform}, log {path.name}", flush=True)
    enable_windows_dpi_awareness()
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SuiSheng")
    from skydive_agent.app import startup

    startup.keep_true()
    os.chdir(store.folder if store.folder.is_dir() else HERE)
    root = window()
    root.withdraw()
    root.title("随声")
    app = App(root, once=once, quiet=quiet)
    if "--after-trouble" in sys.argv:
        app.on_notice("刚才出错关掉了，已经重新打开。", "warn")
    elif "--after-update" in sys.argv:
        app.on_notice(f"已经更新到 {VERSION}", "ok")
    elif "--update-failed" in sys.argv:
        app.on_notice("新版没有装上，现在还是原来的版本，可以接着用。过一会儿可以在“更多”里再点更新。", "warn")
    app.run()
    print("[SuiSheng] Closed", flush=True)
    return 0


def leave(code: int) -> None:
    """Everything is put away by now. A library that is just loading a model must not keep the program open: an update waits for its end."""
    packs.closing()
    for out in (sys.stdout, sys.stderr):
        try:
            out.flush()
        except (AttributeError, OSError, ValueError):
            pass
    os._exit(code)


if __name__ == "__main__":
    leave(main())
