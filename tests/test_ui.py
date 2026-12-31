"""The bar, the cards, the canvas and the settings, with the real engine behind them on a simulated desktop."""
from __future__ import annotations

import asyncio
import ctypes
import gc
import os
import sys
import threading
import time
import traceback
from pathlib import Path

import pytest
from test_app import Program
from test_desk import form

tk = pytest.importorskip("tkinter")
if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    pytest.skip("needs a display", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
import cards as cards_module  # noqa: E402
import look as lk  # noqa: E402
import pages  # noqa: E402
import suisheng  # noqa: E402

from skydive_agent.agent.pilot import Card  # noqa: E402
from skydive_agent.app.settings import Settings, VendorChoice  # noqa: E402
from skydive_agent.llm.check import Report  # noqa: E402
from skydive_agent.llm.errors import ModelError  # noqa: E402
from skydive_agent.safety.privacy import Sent  # noqa: E402


def pointer_away(root):
    """The bar stays large under the pointer, and nobody knows where the last user of this screen has left it."""
    end = time.monotonic() + 2
    while max(root.winfo_pointerxy()) > 9 and time.monotonic() < end:
        if sys.platform == "win32":
            ctypes.windll.user32.SetCursorPos(2, 2)
        else:
            w = tk.Toplevel(root)
            w.overrideredirect(True)
            w.geometry("8x8+0+0")
            w.update()
            w.event_generate("<Motion>", warp=True, x=2, y=2)
            w.update()
            w.destroy()
        time.sleep(0.01)


@pytest.fixture(scope="module")
def root():
    r = suisheng.window()
    r.withdraw()
    yield r
    r.destroy()


class Ui:
    """The whole program. `until` keeps its windows alive while waiting."""

    def __init__(self, root, prog):
        self.root, self.prog, self.troubles = root, prog, []
        self.app = suisheng.App(root, engine=prog.engine, scale=1.0)
        self.app.events = prog.events
        self.app._trouble = lambda kind, exc, trace: (self.troubles.append(exc), traceback.print_exception(kind, exc, trace))
        root.report_callback_exception = self.app._trouble
        self.app.pump()
        self.until(lambda: self.app.ready)

    def spin(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.003)

    def until(self, what, timeout=6.0):
        end = time.monotonic() + timeout
        while not (res := what()):
            assert time.monotonic() < end, "nothing happened"
            self.root.update()
            time.sleep(0.003)
        return res

    def all(self, top=None):
        for w in (top or self.root).winfo_children():
            yield w
            yield from self.all(w)

    def button(self, text, top=None):
        return next((w for w in self.all(top) if isinstance(w, lk.Button) and w._caption == text), None)

    def texts(self, top=None):
        return "\n".join(str(w["text"]) for w in self.all(top) if isinstance(w, tk.Label) and w["text"])

    def click(self, what, top=None):
        w = self.button(what, top) if isinstance(what, str) else what
        assert w is not None, f"no button {what} in\n{self.texts(top)}"
        self.root.update()
        w.event_generate("<ButtonPress-1>", x=3, y=3)
        w.event_generate("<ButtonRelease-1>", x=3, y=3)
        self.root.update()

    def type(self, text):
        self.app.bar.box.insert(0, text)
        self.app.bar.box.event_generate("<Return>")
        self.app.bar._submit()  # without a window manager the box may not get the key
        self.root.update()


@pytest.fixture
def ui(root, tmp_path, monkeypatch):
    made = []
    pointer_away(root)

    def make(*replies, settings=None, **kw):
        s = settings or Settings()
        s.theme = "light"
        made.append(Ui(root, Program(tmp_path, monkeypatch, *replies, settings=s, **kw)))
        return made[-1]

    yield make
    for u in made:
        u.app._closing = True
        for w in root.winfo_children():
            w.destroy()
        u.prog.engine.close()
        assert not u.troubles, u.troubles
    made.clear()
    gc.collect()


# ------------------------------------------------------------------ the bar
def test_a_typed_order_is_carried_out(ui):
    u = ui()
    assert u.app.bar._line[0] == "" and u.app.bar.win.winfo_viewable()
    u.type("音量调到 30%")
    u.until(lambda: u.prog.system.volume == 30)
    u.until(lambda: u.app.bar._flash)
    assert "30%" in u.app.bar._line[0] and u.app.bar.box.get() == ""
    u.until(lambda: u.app.bar._line[0] == "", timeout=5)  # the line goes away by itself


def test_the_line_says_what_is_going_on_and_offers_the_right_buttons(ui):
    bar = (u := ui()).app.bar
    low = bar.rect()[3]
    shown = lambda b: bool(b.winfo_manager())  # noqa: E731
    u.app.on_state("thinking", "想下一步")
    assert bar.line["text"] == "想下一步" and shown(bar.stop) and not shown(bar.resume) and bar.moving
    assert bar.rect()[3] == low  # it grows upwards
    u.app.on_state("taken", "检测到你接管了鼠标，随时告诉我继续")
    assert shown(bar.stop) and shown(bar.resume)
    u.app.on_heard("换右边那个", False)
    assert bar.line["text"] == "换右边那个"
    u.app.on_heard("", True)
    assert bar.line["text"].startswith("检测到你接管了鼠标")
    u.app.on_state("idle")
    assert not shown(bar.stop) and not bar._line[0] and not bar.moving


def test_long_speech_shows_its_newest_words(ui):
    bar = ui().app.bar
    bar.hear("前面说的话" * 20 + "最后这句", False)
    assert bar.line["text"].startswith("…") and bar.line["text"].endswith("最后这句")


def test_the_stop_and_resume_buttons_reach_the_engine(ui, monkeypatch):
    u, got = ui(), []
    monkeypatch.setattr(u.prog.engine, "stop", lambda: got.append("stop"))
    monkeypatch.setattr(u.prog.engine, "resume", lambda: got.append("resume"))
    u.app.on_state("taken", "x")
    u.click(u.app.bar.resume)
    u.click(u.app.bar.stop)
    u.until(lambda: got == ["resume", "stop"])


def test_the_mode_menu_changes_the_mode(ui):
    u = ui()
    u.app.bar.open_modes()
    menu = u.app.bar._menu
    row = next(w for w in u.all(menu) if isinstance(w, tk.Label) and w["text"] == "画圈引导")
    u.root.update()
    row.event_generate("<ButtonRelease-1>", x=1, y=1)
    u.until(lambda: u.app.bar.mode == "guide")
    assert u.prog.engine.pilot.settings.mode == "guide" and u.app.bar._menu is None and u.app.bar.mode_btn._caption == "画圈引导"


def test_the_bar_comes_back_when_the_microphone_opens(ui):
    u = ui()
    u.app.does("hide")
    assert u.app.bar.hidden and not u.app.bar.win.winfo_viewable()
    u.app.does("mic")
    u.until(lambda: u.app.bar.mic == "on")
    assert not u.app.bar.hidden and u.prog.mic.is_open
    u.app.does("mic")
    u.until(lambda: u.app.bar.mic == "off")


def test_the_bar_remembers_its_place(ui):
    u = ui()
    bar = u.app.bar
    x, foot = bar._x, bar._foot
    e = lambda dx, dy: type("E", (), {"x_root": x + 10 + dx, "y_root": foot - 10 + dy})  # noqa: E731
    bar._grab(e(0, 0))
    bar._move(e(-60, -150))
    bar._drop(e(-60, -150))
    u.until(lambda: u.prog.engine.settings.bar_pos == [x - 60, foot - 150])
    other = suisheng.Bar(u.app.look, lambda *a: None, pos=[x - 60, foot - 150])
    assert (other._x, other._foot) == (x - 60, foot - 150)
    gone = suisheng.Bar(u.app.look, lambda *a: None, pos=[9000, 9000])  # that monitor is not there any more
    assert (gone._x, gone._foot) == (x, foot)


def _key(u, key):
    u.app.bar._leaf({"up": 1, "down": -1}[key])
    u.root.update()
    return u.app.bar.box.get()


def test_the_arrow_keys_bring_back_what_was_said(ui):
    u = ui()
    u.type("音量调到 30%")
    u.until(lambda: u.prog.system.volume == 30)
    u.type("静音")
    u.until(lambda: u.prog.system.muted)
    assert [_key(u, k) for k in ("up", "up", "up", "down", "down", "down")] == ["静音", "音量调到 30%", "音量调到 30%", "静音", "", ""]
    _key(u, "up"), _key(u, "up")
    u.prog.system.volume = 5
    u.app.bar._submit()  # unchanged: once more
    u.until(lambda: u.prog.system.volume == 30)
    assert u.app.bar.box.get() == "" and u.app.bar._back == 0


def test_a_misheard_sentence_is_put_right_in_the_box(ui, monkeypatch):
    u, got = ui(), []
    monkeypatch.setattr(u.app, "does", lambda what, *a: got.append((what, *a)) if what in ("say", "correct") else None)
    u.app.bar.does = u.app.does
    bar = u.app.bar
    u.app.on_heard("找一下张山的合同", True)
    u.app.on_state("thinking")
    assert bar.line["text"] == "找一下张山的合同" and "↑" in bar.hint["text"]  # still readable, although the work has begun
    e = type("E", (), {"x_root": 10, "y_root": 10, "widget": bar.line})
    bar._grab(e)
    bar._drop(e)  # a click on the line
    assert bar.box.get() == "找一下张山的合同"
    bar.box.delete(4, 5)
    bar.box.insert(4, "珊")
    bar._submit()
    _key(u, "up"), _key(u, "up")
    assert bar.box.get() == "找一下张山的合同"
    bar.box.delete(0, "end")
    bar.box.insert(0, "今天天气怎么样")  # something else altogether
    bar._submit()
    assert got == [("correct", "找一下张山的合同", "找一下张珊的合同"), ("say", "今天天气怎么样")]


def test_what_it_learned_can_be_taken_back(ui):
    u = ui('done "好"', settings=Settings(words=["李四光"]))
    e = u.prog.engine
    e.call(e.correct, "给张山打个分", "给张珊打个分")
    card = u.until(lambda: u.app.cards._all.get("learned")).win
    assert "记住了“张珊”" in u.texts(card) and e.listener.words == ["李四光", "张珊"]
    u.until(lambda: "reply" in u.app.cards._all)  # the answer does not push it away
    u.click("不用记", card)
    u.until(lambda: e.listener.words == ["李四光"])


def test_the_line_says_what_was_done_and_how_long_it_has_been_waiting(ui):
    bar = (u := ui()).app.bar
    u.app.on_state("looking")
    assert bar.line["text"] == "正在看屏幕"
    u.app.on_state("acting", "点“保存”")
    u.app.on_step("点“保存”", "ok")
    u.app.on_state("looking")
    u.app.on_state("thinking")
    assert bar.line["text"] == "✓ 点“保存”"
    bar._since -= 5
    bar.tick()
    assert bar.line["text"] == "做完 1 步，正在想下一步 · 5 秒"
    u.app.on_state("idle")
    u.app.on_state("thinking")
    assert bar.line["text"] == "正在想下一步"


def test_the_bar_becomes_small_while_nothing_goes_on(ui, monkeypatch):
    u = ui()
    bar, over = u.app.bar, [False]
    monkeypatch.setattr(bar, "_over", lambda win: over[0])

    def later():
        bar._busy_at, bar._over_at, was = bar._busy_at - 60, bar._over_at - 60, u.app._slow
        u.until(lambda: u.app._slow > was)  # the next look at whether anything goes on

    later()
    assert not bar.small, "a new user should see all of it"
    u.type("静音")
    u.until(lambda: bar._flash and not u.app.busy)
    u.until(lambda: bar._line[0] == "")
    x, y = bar.rect()[:2]
    later()
    assert bar.small and bar.rect() == (x, y, x + 54, y + 52)
    u.until(lambda: bar.win.winfo_width() == 54)
    over[0] = True
    u.until(lambda: not bar.small and bar.win.winfo_width() == 540)
    assert bar.rect()[0] == x  # the microphone has not moved
    over[0] = False
    later()
    assert bar.small
    u.app.cards.notice("提示")
    assert not bar.small and u.app.cards._all["notice"].win.winfo_x() > x + 54
    u.app.cards.close()
    later()
    u.app.does("mic")
    u.until(lambda: bar.mic == "on")
    assert not bar.small and bar.line["text"] == "正在听"
    u.app.does("mic")
    u.until(lambda: bar.mic == "off")
    bar.box.insert(0, "写到一半")
    later()
    assert not bar.small
    bar.box.delete(0, "end")
    u.prog.engine.settings.shrink = False
    later()
    assert not bar.small


def test_the_bar_makes_way_for_a_film(ui, monkeypatch):
    u, film = ui(), [True]
    bar = u.app.bar
    monkeypatch.setattr(lk, "screen_taken", lambda place: film[0])
    u.until(lambda: not bar.win.winfo_viewable())
    assert bar.full and not bar.hidden
    u.app.does("mic")  # the key still works
    u.until(lambda: bar.win.winfo_viewable() and bar.mic == "on")
    u.spin(1.0)
    assert bar.win.winfo_viewable()
    u.app.does("mic")
    u.until(lambda: not bar.win.winfo_viewable())
    film[0] = False
    u.until(lambda: bar.win.winfo_viewable())


def test_waiting_for_its_name_looks_calm(ui):
    u = ui(settings=Settings(listen="wake"))
    bar = u.app.bar
    u.until(lambda: bar.mic == "standby")
    assert not bar.moving and bar._line[0] == "" and u.prog.mic.is_open
    u.prog.say("随声，静音")
    u.until(lambda: u.prog.system.muted)
    u.until(lambda: bar.said and bar.said[-1] == ("静音", True))


def test_starting_with_windows_is_quiet(root, tmp_path, monkeypatch):
    prog = Program(tmp_path, monkeypatch)
    pointer_away(root)
    app = suisheng.App(root, engine=prog.engine, scale=1.0, quiet=True)
    try:
        app.events, app.new_user = prog.events, True
        assert not app.bar.win.winfo_viewable()
        app.pump()
        end = time.monotonic() + 6
        while not app.ready and time.monotonic() < end:
            root.update()
        assert app.ready and app.bar.small and not app.pages
    finally:
        app._closing = True
        for w in root.winfo_children():
            w.destroy()
        prog.engine.close()


# ------------------------------------------------------------------ cards
def test_a_failed_task_can_be_tried_again_or_changed(ui):
    u = ui('fail "没有找到"', 'fail "没有找到"', 'done "好"', 'done "好"')
    u.type("找一下上个月的合同")
    card = u.until(lambda: u.app.cards._all.get("notice"), timeout=10).win
    shown = u.texts(card)
    assert "再试一次" in shown and "改一改" in shown and "打开设置" not in shown
    u.click("改一改", card)
    assert u.app.bar.box.get() == "找一下上个月的合同" and "notice" not in u.app.cards._all
    u.app.bar._leave()
    n = len(u.prog.model.requests)
    u.app.on_task("找一下上个月的合同", "failed", "API key 不对或已经失效，请到设置里检查（错误 401）")
    card = u.app.cards._all["notice"].win
    assert "打开设置" in u.texts(card)
    u.click("再试一次", card)
    u.until(lambda: len(u.prog.model.requests) > n and not u.app.busy)
    assert [e.title for e in u.prog.engine.history] == ["找一下上个月的合同"] * 2


def test_a_tip_that_is_closed_while_it_opens(ui, monkeypatch):
    u = ui()
    page = u.app.look.window("一页", 300, 200)
    btn = lk.Button(u.app.look, page, "按钮", lambda: None, tip="提示")
    btn.pack()
    page.deiconify()
    u.until(btn.winfo_viewable)
    popup = u.app.look.popup

    def slow(**kw):
        win = popup(**kw)
        monkeypatch.setattr(win, "update_idletasks", lambda: btn._untip())  # the pointer leaves right now
        return win

    monkeypatch.setattr(u.app.look, "popup", slow)
    btn._show_tip()
    assert btn._bubble is None
    monkeypatch.setattr(u.app.look, "popup", popup)
    btn._show_tip()
    assert btn._bubble.winfo_viewable()
    btn._untip()


def test_the_page_of_examples_fills_the_box(ui):
    u = ui()
    u.type("你能做什么")
    page = u.until(lambda: u.app.pages.get("help"))
    u.root.update()
    u.click("打开记事本，输入你好，然后全选", page.win)
    assert u.app.bar.box.get() == "打开记事本，输入你好，然后全选" and not u.prog.model.requests
    page.close()
    assert "help" not in u.app.pages


def test_every_example_works_as_it_says():
    import sayings

    from skydive_agent.app import engine as e
    from skydive_agent.skills.dictation import is_start
    from skydive_agent.skills.intents import chain, parse

    own = (e._AGAIN, e._UPDATE, e._MODE, *(p for p, _ in e._OPEN))
    known = lambda t: chain(t) is not None and not chain(t).more or parse(t) is not None or is_start(t) or any(p.match(t) for p in own)  # noqa: E731
    for title, _more, model, examples in sayings.SAYINGS:
        for text in examples:
            assert model or known(text), (title, text)
    assert all(len(t) <= 15 for t in sayings.TIPS)


def test_a_card_is_answered_with_its_button_but_not_by_accident(ui, monkeypatch):
    monkeypatch.setattr(cards_module, "CALM_S", 1.5)
    draw = cards_module.Cards._box
    monkeypatch.setattr(cards_module.Cards, "_box", lambda *a, **kw: (time.sleep(1.6), draw(*a, **kw)))  # a busy computer
    u = ui('click @6 "删除"\n', "done\n", windows=(_with("保存", "删除"),))
    u.type("把它删掉")
    card = u.until(lambda: next((s.win for n, s in u.app.cards._all.items() if n.startswith("card")), None))
    assert "删除" in u.texts(card)
    if (yes := u.button("允许", card)) is None:
        pytest.fail(u.texts(card))
    before = len(u.prog.engine._cards)
    u.click(yes)  # it has only just appeared
    u.spin(0.1)
    assert len(u.prog.engine._cards) == before == 1
    for w in (card, yes, u.app.bar.win):
        w.event_generate("<Return>")
        w.event_generate("<Key-y>")
    u.spin(cards_module.CALM_S)
    assert len(u.prog.engine._cards) == 1  # no key can say yes
    u.app.cards.step_aside(True)
    u.spin(0.05)
    u.app.cards.step_aside(False)
    u.spin(0.05)
    u.click(yes)  # it has only just come back
    u.spin(0.1)
    assert len(u.prog.engine._cards) == 1
    u.spin(cards_module.CALM_S + 0.8)  # with room for a computer that has drawn it late
    u.click(yes)
    u.until(lambda: not u.prog.engine._cards)
    u.until(lambda: not any(n.startswith("card") for n in u.app.cards._all))


def _with(old, new):
    w = form()
    for c in w.controls:
        if c.name == old:
            c.name = new
    return w


def test_a_command_is_shown_whole_and_hidden_characters_become_visible(ui):
    u = ui()
    command = "echo 1 \u202e& del x\u200b " + "参数ABCDEFGH " * 100 + "END"
    u.app.cards.ask(1, Card("confirm", "要运行这条命令吗？", command, button_only=True, timeout_s=180, code=True))
    shown = u.texts(u.app.cards._all["card1"].win).replace("\n", "")
    assert "⟨U+202E⟩" in shown and "⟨U+200B⟩" in shown and "END" in shown and shown.count("参数ABCDEFGH") == 100 and "往下滚动看完" in shown


def test_cards_stack_above_the_bar_or_below_it_at_the_top(ui):
    u = ui()
    c, bar = u.app.cards, u.app.bar
    c.answer("答案")
    c.notice("提示", "warn")
    c.ask(1, Card("pick", "打开哪一个？", options=(("0", "微信"), ("1", "企业微信"), ("no", "都不是"))))
    u.spin(0.05)
    tops = [c._all[n].win.winfo_rooty() + c._all[n].win.winfo_height() for n in ("card1", "reply", "notice")]
    assert bar.rect()[1] > tops[0] > tops[1] > tops[2]
    bar._x, bar._foot = 100, 60
    bar._place()
    u.spin(0.05)
    assert bar.rect()[3] < c._all["card1"].win.winfo_rooty() < c._all["reply"].win.winfo_rooty()


def test_answers_go_away_and_questions_stay(ui):
    u = ui()
    c, now = u.app.cards, time.monotonic()
    c.answer("好了")
    c.tick(now + 5)
    assert "reply" in c._all
    c.tick(now + 60)
    assert "reply" not in c._all
    u.app.on_ask("发给哪个张珊？")
    c.tick(now + 600)
    assert "reply" in c._all and "直接说" in u.texts(c._all["reply"].win)
    u.app.on_state("thinking")  # answered
    assert "reply" not in c._all


# ------------------------------------------------------------------ drawings
def test_a_circle_follows_its_window_and_disappears_after_the_task(ui, monkeypatch):
    u = ui()
    rect = {"now": (100, 100, 900, 700)}
    monkeypatch.setattr(lk, "window_rect", lambda hwnd: rect["now"])
    canvas = u.app.canvas
    u.app.on_state("your_turn")
    u.app.on_annotate("circle", (300, 200, 380, 230), "点这里", 1, 30)
    ink = canvas._layers["ink"].c
    u.spin(0.35)
    tag = canvas.marks[0].tag
    at = ink.bbox(tag)
    assert at[0] < 300 and at[2] > 380 and at[1] < 200 and at[3] > 230 and "点这里" in [ink.itemcget(i, "text") for i in ink.find_withtag(tag) if ink.type(i) == "text"]
    rect["now"] = (150, 120, 950, 720)
    canvas.tick()
    assert ink.bbox(tag)[0] == at[0] + 50 and ink.bbox(tag)[1] == at[1] + 20
    rect["now"] = None  # minimized
    canvas.tick()
    assert {ink.itemcget(i, "state") for i in ink.find_withtag(tag)} == {"hidden"}
    rect["now"] = (100, 100, 900, 700)
    canvas.tick(now=time.monotonic() + 3600)
    assert canvas.marks and ink.bbox(tag)[0] == at[0]  # as long as the task goes on
    u.app.on_task("t", "done", "")
    canvas.tick(now=time.monotonic() + 5)
    assert canvas.marks
    canvas.tick(now=time.monotonic() + 20)
    assert not canvas.marks and not canvas._layers["ink"].shown


def test_every_shape_and_the_numbers(ui, monkeypatch):
    u = ui()
    canvas = u.app.canvas
    for shape in ("circle", "arrow", "bubble", "highlight"):
        u.app.on_annotate(shape, (400, 300, 500, 330), "说明", 0, 0)
    u.app.on_annotate("circle", (100, 100, 900, 130), "长的", 0, 0)
    assert len(canvas.marks) == 5 and canvas._layers["marker"].shown
    monkeypatch.setattr(lk, "window_rect", lambda hwnd: (0, 0, 800, 600))
    u.app.on_numbers([(1, (10, 10, 60, 30)), (2, (80, 10, 160, 30))], 30)
    ink = canvas._layers["ink"].c
    assert [ink.itemcget(i, "text") for i in ink.find_withtag("number") if ink.type(i) == "text"] == ["1", "2"]
    monkeypatch.setattr(lk, "window_rect", lambda hwnd: (5, 0, 805, 600))
    canvas.tick()
    assert not canvas.tags and not ink.find_withtag("number")  # the numbers belong to the old position
    u.app.on_annotate("clear", None)
    assert not canvas.active and not canvas._layers["ink"].shown


def test_step_numbers_only_when_there_is_more_than_one(ui):
    u = ui()
    ink = u.app.canvas._layer("ink")
    badges = lambda: sorted(ink.itemcget(i, "text") for i in ink.find_all() if ink.type(i) == "text" and ink.itemcget(i, "text").isdigit())  # noqa: E731
    u.app.on_annotate("circle", (100, 100, 200, 130), "先点", 1)
    assert badges() == []
    u.app.on_annotate("circle", (300, 100, 400, 130), "再点", 2)
    assert badges() == ["1", "2"]


def test_the_bar_leaves_the_circled_place_and_returns(ui):
    u = ui()
    bar = u.app.bar
    l, t, r, b = home = bar.rect()
    u.app.on_annotate("circle", (l + 50, t + 5, l + 120, t + 30), "这里", 1, 0)
    now = bar.rect()
    assert now[3] < t or now[1] > b or now[2] < l + 50 or now[0] > l + 120
    u.app.on_annotate("clear", None)
    assert bar.rect() == home


def test_our_windows_step_aside_for_a_click(ui):
    u = ui()
    u.app.cards.answer("说明")
    u.spin(0.05)
    u.app.on_step_aside()
    u.spin(0.05)
    assert not u.app.bar.win.winfo_viewable() and not u.app.cards._all["reply"].win.winfo_viewable()
    u.app.on_step("点了", "ok", (10, 10, 60, 30))
    u.spin(0.05)
    assert u.app.bar.win.winfo_viewable() and u.app.cards._all["reply"].win.winfo_viewable()


def test_an_old_windows_takes_our_windows_off_the_screen_for_each_picture(ui):
    u = ui()
    u.app.cards.answer("说明")
    u.app.canvas.add("circle", (300, 300, 380, 330), "点这里")
    u.spin(0.05)
    e, bar = u.prog.engine, u.app.bar.win
    ours = [bar, u.app.cards._all["reply"].win, u.app.canvas._layers["ink"].win]
    assert not e.exposed and all(w.winfo_viewable() for w in ours)
    bar.kept_out, u.app._tops = False, ()  # what dress() reports before version 2004
    u.spin(0.05)
    assert e.exposed
    seen = []

    def take_picture():
        with e.curtain():
            seen.append(e.behind.is_set())
            time.sleep(0.15)
        seen.append("done")

    t = threading.Thread(target=take_picture)
    t.start()
    u.until(lambda: seen)
    assert seen == [True] and not any(w.winfo_viewable() for w in ours)
    u.until(lambda: len(seen) == 2)
    u.spin(0.1)
    t.join()
    assert all(w.winfo_viewable() for w in ours)
    u.app.on_step("点了", "ok", (10, 10, 60, 30))
    assert not u.app.canvas._flashes, "a flash would look like a change on the screen"


def test_a_file_that_windows_holds_back_for_a_moment_does_not_stop_the_start(monkeypatch):
    tries, made = [], object()

    def start():
        tries.append(1)
        if len(tries) < 4:
            raise tk.TclError('invalid command name "tcl_findLibrary"')
        return made

    monkeypatch.setattr(suisheng.tk, "Tk", start)
    monkeypatch.setattr(suisheng, "_ROOTS", [])
    monkeypatch.setattr(suisheng.time, "sleep", lambda s: None)
    assert suisheng.window() is made and len(tries) == 4
    monkeypatch.setattr(suisheng.tk, "Tk", lambda: (_ for _ in ()).throw(tk.TclError("no display")))
    with pytest.raises(tk.TclError):
        suisheng.window()


# ------------------------------------------------------------------ settings, history, what was sent
def test_the_first_start_asks_for_a_model(ui):
    u = ui(model=False)
    u.type("帮我看看这个窗口写了什么")
    page = u.until(lambda: u.app.pages.get("settings"))
    assert "先选一个能看屏幕的模型" in u.texts(page.win)
    u.click("DeepSeek", page.win)
    page._key.box.insert(0, "sk-new-key-1")
    page._key._tell()
    u.until(lambda: u.prog.made)
    e = u.prog.engine
    assert e.settings.vendor == "deepseek" and e.settings.vendors["deepseek"].key == "sk-new-key-1" and e._models


def test_a_new_user_sees_what_can_be_said_after_choosing_a_model(ui):
    u = ui(model=False)
    u.app.new_user = True
    u.app.open("settings")
    u.app.pages["settings"].close()
    u.spin(0.1)
    assert not u.app.pages  # no model yet: not the moment
    u.app.open("settings")
    u.prog.engine.settings.vendor = "qwen"
    u.app.pages["settings"].close()
    u.until(lambda: "help" in u.app.pages)
    assert not u.app.new_user


def test_every_page_opens_and_switches_take_effect_at_once(ui):
    s = Settings(words=["张珊"], chats={"wechat.exe": "allow"})
    u = ui(settings=s)
    u.prog.mic.devices = lambda: ["USB 麦克风"]
    for vendor in pages.VENDORS:
        u.app.open("settings", "model")
        u.app.pages["settings"]._vendor(vendor)
        u.root.update()
    for tab, _ in pages.TABS:
        u.app.open("settings", tab)
        u.root.update()
    page = u.app.pages["settings"]
    page.draw("work")
    u.click("每步都问", page.win)
    u.until(lambda: u.prog.engine.gate.level == "every")
    page.draw("privacy")
    assert "wechat" in u.texts(page.win)
    u.click("下次再问我", page.win)
    u.until(lambda: u.prog.engine.settings.chats == {})
    page.draw("voice")
    box = next(w for w in u.all(page.win) if isinstance(w, lk.TextBox))
    box.box.insert("end", "\n李四光，张珊")
    box._tell()
    u.until(lambda: u.prog.engine.listener.words == ["张珊", "李四光"])


def test_what_is_no_longer_asked_can_be_asked_again(ui):
    u = ui(settings=Settings(no_ask=["files", "send|weixin.exe", "submit|oa.example.com"]))
    e = u.prog.engine
    assert e.gate.is_free("send", "weixin.exe")
    u.app.open("settings", "work")
    page = u.app.pages["settings"]
    shown = u.texts(page.win)
    assert "发送 · 微信" in shown and "提交 · oa.example.com" in shown and "改动文件" in shown
    u.click("恢复询问", page.win)
    u.until(lambda: e.gate.free == {"send|weixin.exe", "submit|oa.example.com"})
    assert "改动文件" not in u.texts(page.win)


def test_choosing_the_browser_for_web_pages(ui, monkeypatch):
    u = ui()
    e, asked = u.prog.engine, []

    async def sign_in():
        asked.append(1)
        raise OSError("没有找到 Chrome 或 Edge")

    monkeypatch.setattr(e, "web_sign_in", sign_in)
    u.app.open("settings", "work")
    page = u.app.pages["settings"]
    u.click("打开专用窗口", page.win)
    u.until(lambda: "没有找到 Chrome 或 Edge" in u.texts(page.win))
    u.click("日常的 Chrome", page.win)
    u.until(lambda: e.skills.web.browser.daily)
    assert "chrome://inspect" in u.texts(page.win) and "打开专用窗口" not in u.texts(page.win) and e.settings.web == "daily"
    u.click("不用", page.win)
    u.until(lambda: e.skills.web.off)
    assert asked == [1]


def test_a_mode_chosen_by_voice_shows_in_the_open_settings(ui):
    u = ui()
    u.app.open("settings", "work")
    u.type("切换到引导模式")
    u.until(lambda: u.app.pages["settings"].s.mode == "guide")
    assert u.button("画圈引导", u.app.pages["settings"].win).kind == "chosen"


def test_the_connection_test_shows_its_lines_and_keeps_what_it_learned(ui, monkeypatch):
    u = ui()

    async def check(chosen):
        assert chosen.key == "sk-1"
        return Report(True, ["✓ 能看图", "✗ 指位置偏了"], 300, 900, 4, "pixel", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")

    monkeypatch.setattr(u.prog.engine, "check_model", check)
    u.app.open("settings", "model")
    page = u.app.pages["settings"]
    u.click("测试连接", page.win)
    u.until(lambda: "能看图" in u.texts(page.win))
    u.until(lambda: u.prog.engine.settings.vendors["qwen"].coords)
    c = u.prog.engine.settings.vendors["qwen"]
    assert c.coords == {"a": "pixel"} and c.base_url.startswith("https://dashscope-intl")


def test_cloud_and_local_can_share_the_work(ui, monkeypatch):
    u = ui()
    u.app.open("settings", "model")
    page = u.app.pages["settings"]
    assert "再选“本地模型”" in u.texts(page.win) and "只用本地" not in u.texts(page.win)
    page.s.choice("ollama").model = "qwen3-vl:4b-instruct"
    monkeypatch.setattr(u.prog.engine, "team_note", lambda: "本地模型一次约 0.9 秒")
    page.send()
    page.draw()
    assert "本地模型一次约 0.9 秒" in u.texts(page.win)
    u.click("只用本地", page.win)
    u.until(lambda: u.prog.engine.settings.use == "local")
    assert u.prog.engine.settings.lead().vendor == "ollama" and "画面都不发到网上" in u.texts(page.win)


def test_signing_in_to_chatgpt(ui, monkeypatch):
    u = ui()
    e, gate, told = u.prog.engine, threading.Event(), []

    async def sign_in():
        while not gate.is_set():
            await asyncio.sleep(0.01)
        if not told:
            told.append(1)
            raise ModelError("等了 10 分钟没有等到登录结果，请再点一次")
        e.account.login.email, e.account.login.refresh, e.account.login.models = "li@example.com", "r", ["gpt-6-luna", "gpt-6.1-terra"]
        return "li@example.com"

    async def sign_out():
        e.account.login.refresh = ""

    monkeypatch.setattr(e, "chatgpt_sign_in", sign_in)
    monkeypatch.setattr(e, "chatgpt_sign_out", sign_out)
    u.app.open("settings", "model")
    page = u.app.pages["settings"]
    u.click("ChatGPT", page.win)
    assert "测试连接" not in u.texts(page.win) and "API key" not in u.texts(page.win)
    u.click("用 ChatGPT 登录", page.win)
    assert "等你在浏览器里登录" in u.texts(page.win) and "取消" in u.texts(page.win)
    gate.set()
    u.until(lambda: "等了 10 分钟" in u.texts(page.win))
    u.click("用 ChatGPT 登录", page.win)
    u.until(lambda: "li@example.com" in u.texts(page.win))
    assert "测试连接" in u.texts(page.win) and "gpt-6-luna" in u.texts(page.win)
    u.click("退出登录", page.win)
    u.until(lambda: "用 ChatGPT 登录" in u.texts(page.win))


def test_changing_the_colors_keeps_everything_in_place(ui):
    u = ui()
    u.app.open("settings", "about")
    old = u.app.bar
    u.click("深色", u.app.pages["settings"].win)
    u.until(lambda: u.app.bar is not old)
    assert u.app.look.dark and u.app.bar.win.winfo_viewable() and u.app.pages["settings"].tab == "about" and u.app.bar.rect() == old.rect()


def test_history_and_what_was_sent(ui):
    u = ui()
    u.app.open("history")
    assert "还没有做过任务" in u.texts(u.app.pages["history"].win)
    u.type("音量调到 20%")
    u.until(lambda: "音量调到 20%" in u.texts(u.app.pages["history"].win))
    u.until(lambda: u.button("再做一次", u.app.pages["history"].win))
    u.prog.system.volume = 50
    u.click("再做一次", u.app.pages["history"].win)
    u.until(lambda: u.prog.system.volume == 20)
    import io

    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (800, 500), "#88AACC").save(b, "JPEG")
    u.prog.engine.shield.sent.append(Sent(time.time(), "通义千问", "窗口：记事本", (b.getvalue(),)))
    u.app.open("sent")
    shown = u.texts(u.app.pages["sent"].win)
    assert "发给 通义千问，1 张图" in shown and "窗口：记事本" in shown


def test_quitting_closes_everything(root, tmp_path, monkeypatch):
    top = tk.Toplevel(root)
    prog = Program(tmp_path, monkeypatch, settings=Settings(theme="light", vendors={"qwen": VendorChoice(key="k")}))
    app = suisheng.App(root, engine=prog.engine, scale=1.0)
    monkeypatch.setattr(root, "destroy", lambda: top.destroy())
    app.open("settings", "voice")
    app.quit()
    app.quit()
    assert not prog.engine._thread.is_alive() and not app.pages
    for w in root.winfo_children():
        w.destroy()


# ------------------------------------------------------------------ text
def test_lines_break_the_chinese_way(root):
    look = lk.Look(root, "light", 1.0)
    f = look.font(13)
    text = "点它之后选“突出显示单元格规则”，再选大于，C:\\Users\\me\\Desktop\\report-2026.docx，填上 100，确定。" * 3
    rows = look.wrap(text, 260).split("\n")
    assert "".join(rows).replace(" ", "") == text.replace(" ", "") and all(f.measure(r) <= 260 for r in rows)
    assert not any(r[0] in "，。”、" for r in rows if r) and not any(r.endswith("“") for r in rows)
    assert look.wrap("一二三四五六七八九十" * 9, 100, lines=2).endswith("…")
    assert look.fit("很长的标题" * 30, 120).endswith("…") and f.measure(look.fit("很长的标题" * 30, 120)) <= 120
    assert look.wrap("a" * 200, 60).count("\n") > 2  # one long word has to be cut


def test_nothing_can_hide_in_a_card():
    assert lk.visible("rm\u200b -rf\u202e x\r\n\ty\x07") == "rm⟨U+200B⟩ -rf⟨U+202E⟩ x\n\ty⟨U+0007⟩" and lk.visible("好 👨‍👩‍👧 é") == "好 👨‍👩‍👧 é"


# ------------------------------------------------------------------ a new version
def news(kind, version="9.1.0", **kw):
    from skydive_agent.app.update import News

    return News(kind, version, ("更新只要几秒", "修了几个小问题"), 4_266_032, **kw)


def told(u, n):
    u.prog.engine.news = n
    u.app.on_update(n)
    u.root.update()


def card(u):
    return s.win if (s := u.app.cards._all.get("update")) is not None else None


def test_a_new_version_is_offered_once_and_when_nothing_is_going_on(ui, monkeypatch):
    u, did = ui(), []
    for name in ("update_now", "update_later", "update_cancel", "update_install"):
        monkeypatch.setattr(u.prog.engine, name, lambda name=name: did.append(name))
    u.app.on_state("acting", "")
    told(u, news("found"))
    u.spin(0.5)
    assert card(u) is None
    u.app.on_state("idle")
    win = u.until(lambda: card(u))
    assert "随声有新版 9.1.0" in u.texts(win) and "更新只要几秒" in u.texts(win) and "4.3 MB" in u.texts(win)
    u.click("以后再说", win)
    u.until(lambda: did == ["update_later"])
    told(u, news("found"))
    u.spin(0.5)
    assert card(u) is None  # said once is enough; the menu still has it
    u.app.bar.open_menu()
    assert "更新到 9.1.0" in u.texts(u.app.bar._menu)
    u.app.does("update", "now")
    u.until(lambda: did == ["update_later", "update_now"])


def test_a_version_the_user_does_not_want_now_is_not_offered_after_the_next_start(ui):
    u = ui(settings=Settings(update_later="9.1.0"))
    told(u, news("found"))
    u.spin(0.5)
    assert card(u) is None
    told(u, news("found", "9.2.0"))
    assert u.until(lambda: card(u))


def test_the_card_shows_how_far_the_download_is(ui, monkeypatch):
    u, did = ui(), []
    monkeypatch.setattr(u.prog.engine, "update_install", lambda: did.append("install"))
    monkeypatch.setattr(u.prog.engine, "update_cancel", lambda: did.append("cancel"))
    told(u, news("loading"))
    first = card(u)
    told(u, news("loading", done=2_133_016))
    assert card(u) is first and "2.1 MB，共 4.3 MB" in u.texts(first)
    u.click("取消", first)
    u.until(lambda: did == ["cancel"])
    told(u, news("ready"))
    u.until(lambda: did == ["cancel", "install"])
    assert "正在安装 9.1.0" in u.texts(card(u))
    told(u, news("failed", text="没有装上，现在的版本没有动", asked=True))
    assert "没有装上，现在的版本没有动" in u.texts(card(u)) and u.button("再试一次", card(u)) and u.button("用浏览器下载", card(u))
    u.click("关闭", card(u))
    assert card(u) is None


def test_an_unsaved_routine_stops_the_update_when_the_user_says_so(ui, monkeypatch):
    from tkinter import messagebox

    u, did = ui(), []
    monkeypatch.setattr(u.prog.engine, "update_install", lambda: did.append("install"))
    monkeypatch.setattr(u.prog.engine, "update_cancel", lambda: did.append("cancel"))
    u.app.open("flows")
    monkeypatch.setattr(type(u.app.pages["flows"]), "unsaved", property(lambda self: True), raising=False)
    monkeypatch.setattr(messagebox, "askyesno", lambda title, text, **kw: "要更新吗" not in text)
    told(u, news("ready"))
    u.until(lambda: did == ["cancel"])


def test_the_settings_say_which_version_there_is(ui, monkeypatch):
    from pathlib import Path

    u, did = ui(), []
    monkeypatch.setattr(u.prog.engine, "update_look", lambda asked: did.append("look"))
    monkeypatch.setattr(u.prog.engine, "update_now", lambda: did.append("now"))
    u.prog.engine.updater.root = Path("C:/SuiSheng")
    u.app.open("settings", "about")
    win = u.app.pages["settings"].win
    u.click("检查更新", win)
    u.until(lambda: did == ["look"])
    told(u, news("latest", "", asked=True))
    assert "已经是最新版" in u.texts(win)
    told(u, news("found", asked=True))
    assert "有新版 9.1.0" in u.texts(win)
    u.click("更新", win)
    u.until(lambda: did == ["look", "now"])
    told(u, news("failed", "", text="连不上 GitHub", asked=False))
    assert "连不上 GitHub" in u.texts(win) and card(u) is None or "连不上" not in u.texts(card(u))
    u.app.pages["settings"].draw("voice")
    told(u, news("found"))  # the line is not there now


def test_choosing_a_voice_and_seeing_how_far_the_download_is(ui, monkeypatch):
    from skydive_agent.app.packs import Fetch

    u = ui()
    e, called = u.prog.engine, []
    monkeypatch.setattr(e, "no_ear", lambda: "")
    for name in ("fetch", "fetch_stop", "try_voice", "hear_again"):
        monkeypatch.setattr(e, name, lambda *a, name=name: called.append((name, *a)))
    e.fetches = {"funasr-nano": Fetch("loading", 300_000_000, 750_000_000), "kokoro": Fetch("failed", 0, 390_000_000, "网络不通")}
    u.app.open("settings", "voice")
    page = u.app.pages["settings"]
    assert "正在下载 40%（共 750 MB）" in u.texts(page.win) and "网络不通。现在用的是 Windows 自带的声音" in u.texts(page.win)
    u.click("停下", page.win)
    u.click("再试一次", page.win)
    u.click("试听", page.win)
    u.until(lambda: len(called) == 3)
    assert called == [("fetch_stop", "funasr-nano"), ("fetch", "kokoro", True), ("try_voice", "")]
    e.fetches["funasr-nano"] = Fetch("ready")
    e.emit("packs")
    u.until(lambda: "已经下载好，正在用" in u.texts(page.win))
    monkeypatch.setattr(e, "no_ear", lambda: "slow")
    u.app.on_packs()
    u.click("再试一次", page.win) if "太慢" in u.texts(page.win) else pytest.fail("not said")
    page.draw("work")
    u.click("仔细", page.win)
    u.until(lambda: e.pilot.settings.think == "careful")
    page.draw("voice")
    u.click("快", page.win)
    u.until(lambda: e.settings.recognizer == "fast")
    assert "正在用" not in u.texts(page.win)


def test_what_was_understood_is_seen_for_a_moment(ui):
    u = ui()
    u.app.on_understood("把标题改成日报")
    u.root.update()
    assert "明白：把标题改成日报" in u.texts()
