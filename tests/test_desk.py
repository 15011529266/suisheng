"""Looking and acting on a simulated desktop: numbers, background clicks, focus theft, masking, waiting."""
from __future__ import annotations

import io
from contextlib import contextmanager

import numpy as np
import pytest
from fake_desktop import Control, FakeDesktop, FakeOcr, FakePixels, FakeUia, Window, notepad, wechat
from PIL import Image

from skydive_agent.actions.desk import Desk
from skydive_agent.actions.locator import Locator
from skydive_agent.actions.marks import Camera
from skydive_agent.actions.ocr import Reader
from skydive_agent.actions.takeover import Takeover
from skydive_agent.safety.apps import AppRules
from skydive_agent.safety.privacy import PrivacySettings, Shield
from skydive_agent.types import ActionCommand

CARD = "4111 1111 1111 1111"


def form(hwnd=30, **kw):
    """An ordinary program whose controls are all visible to UI Automation."""
    def saved(d, c):
        d.win(hwnd).controls.append(Control("text", "已保存", (500, 520, 580, 540)))

    controls = [
        Control("button", "文件(F)", (110, 130, 170, 154), patterns={"invoke"}), Control("button", "编辑(E)", (180, 130, 240, 154), patterns={"invoke"}),
        Control("edit", "标题", (200, 200, 700, 226), patterns={"value"}), Control("edit", "正文", (200, 240, 700, 440)),
        Control("check", "公开", (200, 460, 280, 480), patterns={"toggle"}), Control("button", "保存", (500, 480, 580, 508), patterns={"invoke"}, on_click=saved),
        Control("button", "预览", (600, 480, 680, 508)), Control("edit", "密码", (200, 520, 400, 546), password=True, text="hunter2"),
    ]
    return Window(hwnd, "日报系统", "report.exe", (100, 100, 900, 700), controls, **kw)


class Kit:
    def __init__(self, *windows, own=(), settings=None, rules=None, camera=None, **kw):
        self.d = FakeDesktop(list(windows), **kw)
        self.uia, self.ocr, self.pixels = FakeUia(self.d), FakeOcr(), FakePixels(self.d)
        self.takeovers, self.events = [], []
        self.desk = Desk(
            self.d, self.pixels, Locator(lambda: self.uia), Reader(self.ocr), Shield(settings, rules or AppRules()), board=self.d.board, camera=camera,
            own_windows=lambda: own, on_takeover=self._taken, on_event=lambda k, v: self.events.append(k), clock=self.d.clock, sleep=self.d.sleep)
        self.desk.begin_task()

    def _taken(self, t: Takeover):
        self.takeovers.append(t)
        self.desk.abort()

    def see(self, **kw):
        return self.desk.observe(**kw)

    def num(self, name):
        return next(m.id for m in self.desk.obs.marks if m.name == name)

    def do(self, verb, name=None, **args):
        if name is not None:
            args["target"] = self.num(name)
        return self.desk.act(ActionCommand(verb, args, verb))

    def control(self, name, hwnd=30):
        return next(c for c in self.d.win(hwnd).controls if c.name == name)


def picture(shot):
    return np.asarray(Image.open(io.BytesIO(shot.jpeg)))


# ------------------------------------------------------------------ looking
def test_observation_numbers_every_control():
    k = Kit(form(), notepad())
    obs = k.see()
    assert [m.name for m in obs.marks] == ["文件(F)", "编辑(E)", "标题", "正文", "公开", "保存", "预览", "密码"]
    assert obs.window.exe == "report.exe" and obs.app == "report" and obs.others == ("记事本",) and obs.readable
    assert k.ocr.reads == 1  # only to look for card numbers
    assert obs.shots[0].rect == (100, 100, 900, 700) and obs.shots[0].size == (800, 600)


def test_unreadable_window_gets_numbers_from_text_recognition():
    w = Window(40, "老系统", "erp.exe", (0, 0, 1000, 700), [Control("button", n, (50 + i * 120, 300, 150 + i * 120, 330), accessible=False) for i, n in enumerate(("查询", "导出", "打印"))])
    k = Kit(w)
    obs = k.see()
    assert not obs.readable and {"查询", "导出", "打印"} <= {m.name for m in obs.marks}
    res = k.do("click", "导出")
    assert res.ok and res.how == "mouse" and w.controls[1].clicks == 1


def test_every_picture_is_taken_behind_the_curtain():
    k, log = Kit(form(), notepad()), []

    @contextmanager
    def curtain():
        log.append("down")
        yield
        log.append("up")

    k.desk._curtain, grab = curtain, k.pixels.grab
    k.pixels.grab = lambda rect: (log.append("picture"), grab(rect))[1]
    k.see()
    assert log[:3] == ["down", "picture", "up"] and log.count("down") == log.count("up")
    depth = 0
    for x in log:
        depth += (x == "down") - (x == "up")
        assert x != "picture" or depth == 1


# ------------------------------------------------------------------ clicking
def test_click_in_the_background_moves_nothing():
    k = Kit(form(), notepad())
    k.see()
    k.d.activate(10)  # the user goes on writing in the editor
    before = k.d.cursor()
    res = k.do("click", "保存")
    assert res.ok and res.how == "invoke" and k.control("保存").silent == 1 and k.control("保存").clicks == 0
    assert k.d.cursor() == before and k.d.foreground_hwnd() == 10 and not k.desk.monitor.armed
    assert [m.name for m in k.see().marks][-1] in ("已保存", "密码") and k.desk.obs.window.hwnd == 30


def test_real_click_hits_the_middle_and_gives_everything_back():
    k = Kit(form(), notepad())
    k.see()
    k.d.pos = (33, 44)
    res = k.do("click", "预览")
    assert res.ok and res.how == "mouse" and k.control("预览").clicks == 1 and k.d.cursor() == (640, 494)
    k.desk.end_task()
    assert k.d.cursor() == (33, 44)


def test_checkbox_reports_success_at_once():
    k = Kit(form())
    k.see()
    res = k.do("click", "公开")
    assert res.ok and res.how == "toggle" and res.verify == "ok" and k.control("公开").checked


def test_moved_control_is_followed_and_missing_one_reported():
    k = Kit(form())
    k.see()
    k.control("预览").rect = (300, 600, 380, 628)
    assert k.do("click", "预览").ok and k.d.cursor() == (340, 614)
    k.see()
    gone = k.num("保存")
    k.d.win(30).controls = [c for c in k.d.win(30).controls if c.name != "保存"]
    res = k.desk.act(ActionCommand("click", {"target": gone}, ""))
    assert not res.ok and res.code == "gone" and "保存" in res.note
    assert k.desk.act(ActionCommand("click", {"target": 99}, "")).code == "gone"


def test_recognised_text_that_changed_is_not_clicked():
    w = Window(40, "老系统", "erp.exe", (0, 0, 1000, 700), [Control("button", "导出", (50, 300, 250, 330), accessible=False)])
    k = Kit(w)
    k.see()
    w.controls[0].name = "删除全部数据"
    res = k.do("click", "导出")
    assert not res.ok and res.code == "changed" and w.controls[0].clicks == 0


@pytest.mark.parametrize("dx, dy", [(0, 0), (35, 0), (-30, 20), (0, -38)])
def test_named_coordinates_snap_to_the_control(dx, dy):
    k = Kit(form())
    obs = k.see()
    x, y = obs.shots[-1].from_screen(640 + dx, 494 + dy)
    res = k.desk.act(ActionCommand("click", {"x": x, "y": y, "name": "预览"}, ""))
    assert res.ok and k.control("预览").clicks == 1 and k.control("保存").clicks == 0


def test_wrong_name_at_a_position_is_refused():
    k = Kit(form())
    obs = k.see()
    x, y = obs.shots[-1].from_screen(135, 142)
    res = k.desk.act(ActionCommand("click", {"x": x, "y": y, "name": "关闭窗口"}, ""))
    assert not res.ok and res.code == "mismatch" and "文件" in res.note and k.control("文件(F)").clicks == 0


def test_unnamed_spot_is_reported_as_unknown():
    k = Kit(form())
    obs = k.see()
    x, y = obs.shots[-1].from_screen(800, 300)
    where = k.desk.locate({"x": x, "y": y})
    assert where.code == "ok" and not where.target.known


# ------------------------------------------------------------------ text
def test_type_streams_and_is_checked():
    k = Kit(form())
    k.see()
    assert k.desk.type_begin("type", {"target": k.num("正文")}).ok
    for piece in ("今天", "完成了 3 项", "：A、B 和 C。"):
        assert k.desk.type_push(piece) is None
        assert k.control("正文").text.endswith(piece)
    res = k.desk.type_end()
    assert res.ok and res.verify in ("ok", "unknown") and k.control("正文").text == "今天完成了 3 项：A、B 和 C。" and k.desk.typed == "今天完成了 3 项：A、B 和 C。"


def test_a_slow_program_is_waited_for_and_nothing_is_written_twice():
    k = Kit(form())
    box = k.control("正文")
    box.slow, box.patterns = 3, {"value", "text"}
    k.see()
    text = "窗口正忙，字一个一个地出来。" * 12
    res = k.do("type", "正文", text=text)
    assert res.ok and res.verify == "ok" and box.text == text
    assert sum(getattr(key, "unit", 0) > 0 and not key.up for call in k.d.calls for key in call) == len(text)


@pytest.mark.parametrize("before, text", [("", "很长的文章。" * 900), ("原来就有的内容。" * 600, "再加一句。")])
def test_long_texts_are_compared_to_the_end(before, text):
    k = Kit(form())
    box = k.control("正文")
    box.text, box.patterns = before, {"value", "text"}
    k.see()
    res = k.do("type", "正文", text=text)
    assert res.ok and res.verify == "ok" and box.text == before + text, (res, len(box.text))


def test_a_program_that_tells_only_the_beginning_is_not_written_to_twice():
    k = Kit(form())
    box = k.control("正文")
    box.patterns, box.cut = {"value", "text"}, 4096
    k.see()
    res = k.do("type", "正文", text="很长的文章。" * 900)
    assert res.ok and res.verify == "unknown" and box.text == "很长的文章。" * 900


def test_fill_works_while_the_user_types_elsewhere():
    k = Kit(form(), notepad())
    k.see()
    k.control("标题").text = "旧标题"
    k.d.activate(10)
    res = k.do("fill", "标题", text="12 月日报")
    assert res.ok and res.how == "value" and res.verify == "ok" and k.control("标题").text == "12 月日报"
    assert k.d.foreground_hwnd() == 10 and not k.d.calls


@pytest.mark.parametrize("text", ["新的一行\n第二行", ""])
def test_a_program_hears_that_its_box_was_filled(text):
    k = Kit(form(), notepad())
    box = k.control("正文")
    box.cls, box.text, box.patterns = "WindowsForms10.EDIT.app.0.1", "旧的内容", {"value"}
    k.see()
    k.d.activate(10)
    res = k.do("fill", "正文", text=text)
    assert res.ok and res.how == "value" and box.text == text and box.told >= 1 and not k.d.calls


def test_fill_falls_back_to_the_keyboard():
    k = Kit(form())
    k.see()
    box = k.control("标题")
    box.text, box.accepts_value = "旧标题", False
    res = k.do("fill", "标题", text="新标题")
    assert res.ok and res.how == "keys" and box.text == "新标题"


def test_a_box_is_emptied_with_the_keyboard():
    k = Kit(form())
    k.see()
    box = k.control("标题")
    box.text, box.accepts_value = "旧标题", False
    res = k.do("fill", "标题", text="")
    assert res.ok and res.how == "keys" and box.text == ""


def test_password_box_gets_the_text_but_nothing_is_reported():
    k = Kit(form())
    k.see()
    k.control("密码").text = ""
    res = k.do("type", "密码", text="s3cret")
    assert res.ok and res.verify == "unknown" and k.control("密码").text == "s3cret"


def test_long_text_is_pasted_and_the_clipboard_comes_back():
    k = Kit(notepad())
    k.d.board.put_text("我复制的东西")
    k.see()
    text = "第一段\n" + "很长的内容" * 200
    res = k.do("type", text=text)
    k.desk.end_task()
    assert res.ok and k.d.win(10).controls[0].text == text and k.d.board.get_text() == "我复制的东西"


# ------------------------------------------------------------------ focus theft
def test_nothing_is_typed_into_a_window_that_popped_up():
    k = Kit(notepad())
    k.see()
    thief = k.d.popup(wechat())
    for verb, args in (("type", {"text": "机密内容"}), ("press", {"keys": ["enter"]}), ("click", {"target": 1})):
        res = k.desk.act(ActionCommand(verb, args, ""))
        assert not res.ok and res.code == "focus_lost" and "微信" in res.note, verb
    assert thief.controls[0].text == "" and not thief.sent and k.d.win(10).controls[0].text == ""


def test_popup_in_the_middle_of_a_text_stops_it():
    k = Kit(notepad())
    k.see()
    k.desk.type_begin("type", {})
    k.desk.type_push("前半句")
    thief = k.d.popup(wechat())
    res = k.desk.type_push("后半句")
    assert res is not None and res.code == "focus_lost" and thief.controls[0].text == "" and k.desk.type_end().code == "focus_lost"
    obs = k.see()
    assert obs.window.hwnd == 20 and "微信" in obs.note


def test_click_under_a_popup_is_refused():
    k = Kit(form())
    k.see()
    k.d.before_send.append(lambda d, ev: d.win(77) or d.popup(Window(77, "杀毒软件", "av.exe", (600, 450, 900, 650), [Control("button", "清理", (610, 480, 700, 510))])))
    res = k.do("click", "预览")
    assert not res.ok and res.code == "focus_lost" and "杀毒软件" in res.note and k.d.win(77).controls[0].clicks == 0


def test_enter_is_held_back_when_the_chat_partner_changed():
    k = Kit(wechat(), settings=PrivacySettings(chats={"weixin.exe": "allow"}))
    w = k.d.win(20)
    w.controls.append(Control("text", "张三", (520, 110, 640, 140), accessible=False))
    k.see()
    assert k.desk.obs.peer == "张三"
    assert k.do("type", text="在吗").ok
    w.controls[-1].name = "老板工作群（128）"
    res = k.do("press", keys=["enter"])
    assert not res.ok and res.code == "focus_lost" and "聊天对象" in res.note and w.sent == []
    w.controls[-1].name = "张三"
    k.see()
    assert k.do("press", keys=["enter"]).ok and w.sent == ["在吗"]


# ------------------------------------------------------------------ the user takes over
def test_takeover_during_a_drag_releases_the_button():
    k = Kit(form())
    k.see()
    k.d.ticks.append(k.desk.monitor.poll)
    state = {"n": 0}

    def grab_mouse(d, ev):
        state["n"] += 1
        if state["n"] == 4:
            d.after(0.001, lambda: d.user_moves(1500, 900))
    k.d.before_send.append(grab_mouse)
    res = k.desk.act(ActionCommand("drag", {"from": {"target": 1}, "to": {"target": 6}}, ""))
    k.d.sleep(0.05)
    assert k.takeovers and k.takeovers[0].kind == "mouse" and not k.d.buttons
    assert not res.ok and res.code == "cancelled"
    assert k.do("click", "预览").code == "cancelled" and k.control("预览").clicks == 0
    k.desk.resume()
    k.see()
    assert k.do("click", "预览").ok


def test_real_input_waits_for_the_users_hands():
    k = Kit(form())
    k.see()
    k.d.user_moves(10, 10)
    start = k.d.now
    assert k.do("click", "预览").ok and k.d.now - start >= 0.4 and "hands_off" in k.events


def test_typing_into_our_own_box_stops_the_keys():
    own = Window(90, "随声", "suisheng.exe", (0, 900, 400, 1000))
    k = Kit(form(), own, own=(90,))
    k.see()
    k.d.activate(90)
    k.desk.composing = True
    res = k.do("type", text="abc")
    assert not res.ok and res.code == "own_focus"
    assert k.see().window.hwnd == 30  # still looking at the program behind it


def test_our_own_window_makes_way_for_the_click():
    own = Window(90, "随声", "suisheng.exe", (0, 0, 1000, 1000), topmost=True)
    k = Kit(form(), own, own=(90,))
    k.d.activate(90)
    k.see()
    seen = []

    def event(kind, _data):
        seen.append(kind)
        if kind == "in_the_way":
            k.d.win(90).rect = (0, 900, 400, 1000)

    k.desk.on_event = event
    before = k.control("预览").clicks
    k.control("预览").patterns.clear()  # only a real click works
    assert k.do("click", "预览").ok and "in_the_way" in seen and k.control("预览").clicks == before + 1


def test_a_window_that_stays_in_the_way_is_not_clicked():
    own = Window(90, "随声", "suisheng.exe", (0, 0, 1000, 1000), topmost=True)
    k = Kit(form(), own, own=(90,))
    k.d.activate(90)
    k.see()
    k.control("预览").patterns.clear()
    start = k.d.now
    assert not k.do("click", "预览").ok and k.control("预览").clicks == 0 and k.d.now - start < 3 and "in_the_way" in k.events


# ------------------------------------------------------------------ privacy
def dark(img, box):
    x1, y1, x2, y2 = box
    return img[y1:y2, x1:x2].max() < 60


def test_secrets_are_black_before_they_can_leave():
    w = form()
    w.controls.append(Control("text", f"卡号 {CARD}", (200, 600, 460, 620)))
    w.controls.append(Control("edit", "身份证", (200, 640, 500, 664), text="11010519491231002X", patterns={"value"}))
    k = Kit(w, notepad())
    cover = Window(50, "私人聊天", "other.exe", (700, 300, 1100, 500), [Control("text", "秘密", (710, 320, 800, 340))])
    k.d.stack.insert(0, cover)
    k.d.fg = 30
    k.pixels.printable = lambda hwnd: False
    obs = k.see()
    img = picture(obs.shots[0])
    for box in ((110, 422, 290, 444), (105, 502, 350, 518), (105, 545, 390, 560), (610, 210, 790, 390)):
        assert dark(img, box), box
    assert not dark(img, (10, 32, 60, 50)) and obs.masked >= 4
    assert all(s.masked and k.desk.shield.is_sealed(s.jpeg) for s in obs.shots)
    assert not any("hunter2" in m.control.value for m in obs.marks)
    local = k.see(local=True)
    assert not dark(picture(local.shots[0]), (105, 502, 350, 518)) and not local.shots[0].masked and not k.desk.shield.is_sealed(local.shots[0].jpeg)


def test_black_listed_and_chat_windows():
    bank = Window(60, "招商银行网上银行", "chrome.exe", (0, 0, 800, 600), [Control("button", f"b{i}", (20 + i * 90, 100 + i * 80, 90 + i * 90, 130 + i * 80), patterns={"invoke"}) for i in range(6)], url="https://pbsz.ebank.cmbchina.com/")
    k = Kit(bank)
    obs = k.see()
    assert obs.policy == "black" and not obs.marks and picture(obs.shots[0]).max() < 20
    assert k.see(local=True).marks
    chat = Kit(wechat())
    obs = chat.see()
    assert obs.policy == "ask" and not obs.shots and not obs.marks
    chat.desk.shield.allow_for_task("weixin.exe")
    assert chat.see().shots


def test_masks_follow_a_picture_that_changes_while_it_is_read():
    w = form()
    k = Kit(w)
    real, n = k.uia.scan, {"i": 0}

    def scan(hwnd, exe=""):
        out = real(hwnd, exe)
        n["i"] += 1
        if n["i"] == 1:  # the password box jumps right after it was located
            k.control("密码").rect = (420, 560, 620, 586)
        return out
    k.uia.scan = scan
    obs = k.see()
    assert dark(picture(obs.shots[0]), (322, 462, 518, 484)) and n["i"] == 2


# ------------------------------------------------------------------ waiting
@pytest.mark.parametrize("delay", [0.03, 0.1, 0.5])
def test_waits_exactly_as_long_as_the_program_needs(delay):
    k = Kit(form())
    k.see()
    before = k.desk.before_step()
    k.d.after(delay, lambda: k.d.win(30).controls.append(Control("text", "完成了", (300, 600, 420, 620))))
    t0 = k.d.now
    res = k.desk.settle(before)
    assert res.changed and res.stable and delay + 0.2 <= k.d.now - t0 <= delay + 0.27


def test_no_reaction_and_slow_reaction():
    k = Kit(form())
    k.see()
    t0 = k.d.now
    res = k.desk.settle(k.desk.before_step())
    assert not res.changed and 0.55 <= k.d.now - t0 <= 0.7
    k.d.after(3.0, lambda: None)
    t0 = k.d.now
    assert not k.desk.settle(k.desk.before_step(), max_s=5, react_s=5).changed and k.d.now - t0 <= 5.1


def test_playing_video_does_not_hold_everything_up():
    k = Kit(form())
    film = Control("text", "帧0", (720, 150, 880, 170))
    k.d.win(30).controls.append(film)
    k.see()
    n = {"i": 0}

    def frame():
        n["i"] += 1
        film.name = f"帧{n['i'] % 200}"
    k.d.ticks.append(frame)
    before = k.desk.before_step()
    t0 = k.d.now
    res = k.desk.settle(before)
    assert res.changed and k.d.now - t0 <= 1.6


def test_new_window_is_noticed_and_becomes_the_target():
    k = Kit(form())
    k.see()
    before = k.desk.before_step()
    k.do("click", "预览")
    k.d.after(0.05, lambda: k.d.popup(Window(31, "预览窗口", "report.exe", (200, 200, 800, 650), [Control("button", "关闭预览", (300, 600, 400, 630))], pid=k.d.win(30).pid)))
    assert k.desk.settle(before).changed
    obs = k.see()
    assert obs.window.hwnd == 31 and "新窗口" in obs.note


def test_user_switching_away_does_not_stop_background_work():
    k = Kit(form(), notepad())
    k.see()
    k.d.sleep(2)
    k.d.activate(10)
    k.d.user_moves(500, 500)
    obs = k.see()
    assert obs.window.hwnd == 30 and k.do("click", "保存").ok and k.d.foreground_hwnd() == 10


# ------------------------------------------------------------------ close-ups
def test_zoom_shows_the_original_pixels_and_maps_back():
    w = Window(70, "表格", "excel.exe", (0, 0, 3840, 2160), [Control("cell", f"单元{i}", (100 + i % 40 * 60, 300 + i // 40 * 24, 156 + i % 40 * 60, 320 + i // 40 * 24)) for i in range(80)])
    k = Kit(w, screen=(0, 0, 3840, 2160), camera=Camera(max_edge=1280))
    obs = k.see()
    assert len(obs.shots) == 2 and obs.shots[1].name == "zoom"  # crowded: a close-up comes along at once
    box = k.desk.zoom_box({"target": k.num("单元5")})
    obs = k.see(zoom=box)
    shot = obs.shots[-1]
    x, y = shot.from_screen(100 + 5 * 60 + 28, 310)
    px, py = shot.to_screen(x, y)
    assert abs(px - 428) <= 1 and abs(py - 310) <= 1
    assert k.do("click", "单元5").ok and w.controls[5].clicks == 1


def test_zoom_adds_numbers_for_small_texts():
    w = Window(40, "老系统", "erp.exe", (0, 0, 1000, 700), [Control("button", "导出", (50, 300, 250, 330), accessible=False)])
    k = Kit(w)
    k.see()
    late = Control("button", "小字", (300, 300, 340, 312), accessible=False)
    real = k.ocr.read
    k.ocr.read = lambda img: [ln for ln in real(img) if ln.text != "小字" or ln.rect[3] - ln.rect[1] >= 14]  # too small for the full picture
    w.controls.append(late)
    assert "小字" not in [m.name for m in k.see().marks]
    obs = k.see(zoom=(260, 260, 580, 460))
    assert "小字" in [m.name for m in obs.marks] and k.do("click", "小字").ok and late.clicks == 1


# ------------------------------------------------------------------ guide mode and new windows
def test_guide_waits_for_the_user():
    k = Kit(form())
    k.see()
    box = k.control("预览").rect

    def press(x, y):
        k.d.user_moves(x, y)
        k.d.buttons.add("left")
        k.d.after(0.05, lambda: k.d.buttons.discard("left"))
    k.d.after(0.3, lambda: press(150, 640))
    assert k.desk.wait_user(box) == "miss"
    k.d.sleep(0.2)
    k.d.after(0.3, lambda: press(640, 494))
    assert k.desk.wait_user(box) == "hit" and not k.d.calls
    k.d.after(0.3, lambda: k.d.popup(notepad()))
    assert k.desk.wait_user(box) == "changed"


def test_started_program_is_picked_up():
    k = Kit(form())
    k.see()
    known = {w.hwnd for w in k.d.windows()}
    k.d.after(0.4, lambda: k.d.popup(notepad()))
    w = k.desk.wait_window(known, lambda w: w.exe == "notepad.exe")
    assert w is not None and w.hwnd == 10 and k.desk.target == 10
    assert k.see().window.hwnd == 10 and k.do("type", text="你好").ok


def test_scroll():
    w = form()
    w.controls.append(Control("list", "列表", (720, 150, 880, 460), patterns={"scroll"}))
    k = Kit(w, notepad())
    k.see()
    k.d.activate(10)
    assert k.do("scroll", dir="down", amount=3).how == "scroll" and k.control("列表").scrolled == 10 and k.d.foreground_hwnd() == 10
    k2 = Kit(form())
    k2.see()
    assert k2.do("scroll", dir="up", amount=2).how == "wheel" and [x[2] for x in k2.d.wheel] == [120, 120]
