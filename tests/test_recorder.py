"""Recording what the user does on the simulated desktop, and doing it again."""
from __future__ import annotations

import datetime as dt

import pytest
from fake_desktop import Control, Window, notepad, wechat
from test_desk import form
from test_flows import Bench

from skydive_agent.actions.win32 import NAMED_KEYS, Key, Mouse
from skydive_agent.safety.apps import AppRules
from skydive_agent.workflows.recorder import Recorder, unfinished
from skydive_agent.workflows.script import dump


class User:
    """Hands on mouse and keyboard while the recorder watches."""

    def __init__(self, tmp_path, *windows, own=(), rules=None):
        self.b = Bench(tmp_path, *(windows or (form(),)), rules=rules)
        self.d, self.told = self.b.d, []
        if own:
            self.b.k.desk.own_windows = lambda: own
        self.b.skills.programs.refresh()
        self.r = Recorder(self.b.k.desk, self.b.skills.programs, on_step=lambda n, line: self.told.append((n, line)))
        self.r.begin()
        self.wait(0.5)

    def wait(self, s=0.05):
        """Time passes, the recorder looks every now and then."""
        end = self.d.now + s
        while self.d.now < end - 1e-9:
            self.d.sleep(0.05)
            self.r.tick()
            self.r.work()

    def move(self, name, hwnd=30):
        x = self.b.control(name, hwnd).rect
        self.go((x[0] + x[2]) // 2, (x[1] + x[3]) // 2)

    def go(self, x, y):
        self.d.user_moves(x, y)
        self.wait(0.15)

    def down(self, button="left"):
        self.d.send([Mouse(button=button)])
        self.r.tick()

    def up(self, button="left"):
        self.d.send([Mouse(button=button, up=True)])  # the program reacts before the recorder looks
        self.r.tick()
        self.r.work()

    def click(self, name="", hwnd=30, button="left", times=1):
        if name:
            self.move(name, hwnd)
        for _ in range(times):
            self.down(button)
            self.up(button)
            self.d.sleep(0.1)
        self.wait(0.6 if times == 1 else 0.1)

    def key(self, *names):
        """A chord such as ("ctrl", "s")."""
        vks = [NAMED_KEYS.get(n) or ord(n.upper()) for n in names]
        for vk in vks:
            if vk == vks[-1]:
                self.d.down.update(vks[:-1])
                self.r.key(vk)
            self.d.send([Key(vk)])
        self.d.send([Key(vk, up=True) for vk in reversed(vks)])
        self.r.work()
        self.wait(0.1)

    def write(self, text):
        """Typed letter by letter; what is no letter comes out of an input method."""
        for ch in text:
            if ch.isascii() and (ch.isalnum() or ch == " "):
                self.key("space" if ch == " " else ch)
            else:
                self.r.key(0x41)
                self.d.send([Key(unit=u) for u in _units(ch)])
                self.wait(0.05)

    def done(self):
        return self.r.finish()

    def lines(self):
        return [a.line() for a in self.done().steps]


def _units(ch):
    raw = ch.encode("utf-16-le")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


# ------------------------------------------------------------------ the whole way
def test_done_once_and_repeated_without_a_model(tmp_path):
    u = User(tmp_path, form(), notepad())
    u.click("标题")
    u.write("ribao 日报")
    u.click("公开")
    u.click("保存")
    s = u.done()
    assert [a.line() for a in s.steps] == ["打开 report", "在“标题”填入“ribao 日报”", "点“公开”，勾上", "点“保存”"]
    assert u.told[-1] == (4, "点“保存”") and not s.open_questions
    for name in ("标题", "公开", "保存"):
        c = u.b.control(name)
        c.text, c.checked, c.clicks = "", False, 0
    u.d.activate(10)
    w = u.d.win(30)
    for x in (w, *w.controls):
        x.rect = tuple(v + 40 for v in x.rect)
    s.name = "写日报"
    u.b.library.save(unfinished(s))
    assert u.b.say("运行写日报") == ("done", "“写日报”做完了") and not u.b.model.requests
    assert u.b.control("标题").text == "ribao 日报" and u.b.control("公开").checked and u.b.control("保存").silent == 1


def test_a_menu_that_closes_with_the_click(tmp_path):
    u = User(tmp_path)
    menu = Window(31, "", "report.exe", (600, 540, 760, 640), [Control("menuitem", "导出为 Excel", (600, 540, 760, 570), patterns={"invoke"})], cls="#32768", pid=u.d.win(30).pid, topmost=True)
    menu.controls[0].on_click = lambda d, _c: d.close(31)
    u.b.control("预览").on_click = lambda d, _c: (d.stack.insert(0, menu))
    u.click("预览")
    u.click("导出为 Excel", 31)
    s = u.done()
    assert [a.line() for a in s.steps][1:] == ["点“预览”", "点“导出为 Excel”"] and s.steps[-1].place.cls == "#32768"
    s.name = "导出"
    u.b.library.save(s)
    assert u.b.say("运行导出")[0] == "done" and menu.controls[0].silent == 1 and u.d.win(31) is None


# ------------------------------------------------------------------ writing
def test_what_is_kept_is_the_final_content(tmp_path):
    u = User(tmp_path)
    u.click("标题")
    u.write("ab")
    u.key("backspace")
    u.write("c d")
    u.key("tab")
    assert u.lines()[1:] == ["在“标题”填入“ac d”", "按 Tab"]


def test_adding_to_a_text_is_not_replacing_it(tmp_path):
    u = User(tmp_path, notepad())
    u.b.control("文本编辑器", 10).text = "第一行"
    u.click("文本编辑器", 10)
    u.write("xyz")
    assert u.lines()[1:] == ["在“文本编辑器”后面接着写“xyz”"]


def test_enter_in_a_text_a_line_and_an_input_method(tmp_path):
    u = User(tmp_path, notepad())
    u.click("文本编辑器", 10)
    u.write("a")
    u.key("enter")
    u.write("b")
    assert u.lines()[1:] == ["在“文本编辑器”填入“a\nb”"]

    w = form()
    w.enter = "none"
    u = User((tmp_path / "2").mkdir() or tmp_path / "2", w)
    u.click("标题")
    u.write("abc")
    u.key("enter")
    s = u.done()
    assert [a.line() for a in s.steps][1:] == ["在“标题”填入“abc”", "按 回车"] and s.steps[-1].what.name == "标题"

    w = form()
    w.enter = "none"
    u = User((tmp_path / "3").mkdir() or tmp_path / "3", w)
    u.d.chinese = True
    u.click("标题")
    u.write("abc")
    u.key("enter")  # takes the letters as they are
    u.write("de")
    u.key("space")
    u.key("enter")
    assert u.lines()[1:] == ["在“标题”填入“abcde ”", "按 回车"]


def test_a_message_that_is_sent_is_not_lost(tmp_path):
    w = form()
    w.enter = "send"
    u = User(tmp_path, w)
    u.click("标题")
    u.write("hi")
    u.key("enter")
    u.write("ok")
    u.key("enter")
    assert u.lines()[1:] == ["在“标题”填入“hi”", "按 回车", "在“标题”填入“ok”", "按 回车"] and w.sent == ["hi", "ok"]


def test_a_box_that_tells_nothing_is_asked_about(tmp_path):
    u = User(tmp_path, wechat())
    u.click("输入", 20)
    u.write("hi")
    u.key("enter")
    s = u.done()
    assert [(a.do, a.text, bool(a.note)) for a in s.steps] == [("open", "微信", False), ("type", "", True), ("press", "", False)] and s.open_questions == [1]
    assert [a.line() for a in unfinished(s).steps][1] == "由你来做：在“微信”里输入文字（没有读出内容）" and not unfinished(s).open_questions


def test_pasted_text_stays_a_paste(tmp_path):
    u = User(tmp_path)
    u.d.board.put_text("今天的数字 123")
    u.click("标题")
    u.key("ctrl", "a")
    u.key("ctrl", "v")
    u.write("x")
    u.key("ctrl", "s")
    s = u.done()
    assert [a.line() for a in s.steps][1:] == ["点“标题”", "按 Ctrl+A", "按 Ctrl+V", "在“标题”后面接着写“x”", "按 Ctrl+S"] and "123" not in dump(s)


def test_dates_and_card_numbers(tmp_path):
    u = User(tmp_path)
    u.click("标题")
    u.write(f"{dt.date.today():%Y%m%d}")
    u.click("正文")
    u.write("4111111111111111")
    s = u.done()
    assert [a.text for a in s.steps][1:] == ["{日期}", "{卡号}"] and [(v.name, v.kind) for v in s.values] == [("卡号", "ask"), ("日期", "date")] and "4111" not in dump(s)


# ------------------------------------------------------------------ clicks
def test_double_click_right_click_and_check_box(tmp_path):
    u = User(tmp_path)
    u.click("预览", times=2)
    u.click("预览", button="right")
    u.click("公开")
    u.click("公开")
    assert u.lines()[1:] == ["双击“预览”", "右键点“预览”", "点“公开”，勾上", "点“公开”，取消勾选"]


def test_the_same_name_twice_is_told_apart(tmp_path):
    w = form()
    w.controls += [Control("button", "修改", (120, 300 + 40 * i, 200, 330 + 40 * i), path=(who,), patterns={"invoke"}) for i, who in enumerate(("张三", "李四"))]
    u = User(tmp_path, w)
    x = w.controls[-1]
    u.go(150, 350)
    u.wait(1.0)
    u.click()
    a = u.done().steps[-1]
    assert (a.what.path, a.what.nth, a.what.of) == (("李四",), 1, 2)
    s = unfinished(u.r.finish())
    s.name = "修改李四"
    u.b.library.save(s)
    x.clicks = 0
    assert u.b.say("运行修改李四")[0] == "done" and x.silent == 1 and not w.controls[-2].silent


def test_a_program_without_names_is_read_from_the_picture(tmp_path):
    w = Window(40, "进销存", "erp.exe", (100, 100, 900, 700), [Control("button", "出库单", (140, 200, 260, 230), accessible=False), Control("button", "", (400, 400, 440, 440), accessible=False)])
    u = User(tmp_path, w)
    u.click("出库单", 40)
    u.go(420, 420)
    u.click()
    s = u.done()
    assert [(a.do, a.what.name if a.what else "", bool(a.note)) for a in s.steps][1:] == [("click", "出库单", False), ("say", "", True)]
    assert unfinished(s).steps[-1].do == "you"


def test_dragging(tmp_path):
    w = form()
    w.controls += [Control("listitem", "报表.xlsx", (750, 200, 850, 230)), Control("listitem", "存档", (750, 300, 850, 330))]
    u = User(tmp_path, w)
    for a, b in (("报表.xlsx", "存档"), ("正文", "标题")):  # the second one only marks text
        u.move(a)
        u.down()
        u.d.user_moves(*[(p + q) // 2 for p, q in zip(u.b.control(b).rect[:2], u.b.control(b).rect[2:])])
        u.up()
        u.wait(0.3)
    assert u.lines()[1:] == ["把“报表.xlsx”拖到“存档”"]


# ------------------------------------------------------------------ programs
def test_how_a_program_was_started_does_not_matter(tmp_path):
    bar = Window(2, "", "explorer.exe", (0, 1040, 1920, 1080), [Control("button", "记事本 - 1 个运行窗口", (300, 1040, 340, 1080), on_click=lambda d, _c: d.popup(notepad()))], cls="Shell_TrayWnd", topmost=True)
    u = User(tmp_path, form(), bar)
    u.click("保存")
    u.click("记事本 - 1 个运行窗口", 2)
    u.click("文本编辑器", 10)
    u.write("ab")
    s = u.done()
    assert [a.line() for a in s.steps] == ["打开 report", "点“保存”", "打开 记事本", "在“文本编辑器”填入“ab”"]
    assert not s.steps[2].wait


def test_a_window_brought_up_by_the_step_before_is_waited_for(tmp_path):
    u = User(tmp_path)
    u.b.control("预览").on_click = lambda d, _c: d.after(0.4, lambda: d.popup(notepad()))
    u.click("预览")
    u.wait(1)
    u.click("文本编辑器", 10)
    u.write("ab")
    s = u.done()
    assert [a.line() for a in s.steps][1:] == ["点“预览”", "等 记事本打开", "在“文本编辑器”填入“ab”"]


def test_files_and_programs_on_the_desktop(tmp_path):
    desk = Window(3, "Program Manager", "explorer.exe", (0, 0, 1920, 1040), [Control("listitem", "报表.xlsx", (20, 20, 90, 90)), Control("listitem", "微信", (20, 120, 90, 190), on_click=lambda d, _c: d.popup(wechat()))], cls="Progman")
    u = User(tmp_path, desk)
    u.click("报表.xlsx", 3, times=2)
    u.click("微信", 3, times=2)
    u.click("输入", 20)
    assert u.lines() == ["打开桌面的报表.xlsx", "打开 微信", "点“输入”"]


def test_a_long_wait_is_remembered(tmp_path):
    u = User(tmp_path)
    u.click("保存")
    u.wait(8)
    u.click("预览")
    s = u.done()
    assert s.steps[1].pause == 0 and 8 <= s.steps[2].pause < 10


# ------------------------------------------------------------------ what is left out
def test_passwords_and_hidden_windows(tmp_path):
    vault = form(31)
    vault.title, vault.exe = "我的库 - KeePass", "keepass.exe"
    u = User(tmp_path, form(), vault)
    u.click("密码")
    u.write("geheim1")
    u.click("保存")
    u.d.activate(31)
    u.click("标题", 31)
    u.write("geheim2")
    u.click("保存", 31)
    u.d.activate(30)
    u.click("预览")
    s = u.done()
    assert "geheim" not in dump(s) and "geheim" not in str(u.told)
    assert [a.line() for a in s.steps] == ["打开 report", "点“密码”", "由你来做：输入密码", "点“保存”", "由你来做：在“我的库 - KeePass”里的操作", "点“预览”"]


def test_a_bank_page_is_known_by_its_address(tmp_path):
    page = Window(50, "欢迎登录 - Google Chrome", "chrome.exe", (0, 0, 1000, 800), [Control("edit", "地址和搜索栏", (100, 40, 800, 60), text="https://www.icbc.com.cn/icbc"), Control("button", "转账", (100, 300, 200, 330))], url="https://www.icbc.com.cn/icbc")
    u = User(tmp_path, page)
    u.click("转账", 50)
    page.title, page.url = "新闻 - Google Chrome", "https://news.example.com/"
    u.click("转账", 50)
    s = u.done()
    assert [a.do for a in s.steps] == ["you", "open", "click"] and s.steps[-1].place.host == "news.example.com"


def test_our_own_windows_and_the_input_method_do_not_count(tmp_path):
    bar = Window(90, "随声", "suisheng.exe", (700, 900, 1200, 960), [Control("button", "完成", (1100, 900, 1200, 960))], topmost=True)
    words = Window(91, "", "report.exe", (300, 560, 500, 600), [Control("button", "日报", (300, 560, 350, 600), on_click=lambda d, _c: (setattr(d.win(30), "focus", d.win(30).controls[2]), d.activate(30)))], cls="SoPY_Comp", topmost=True)
    u = User(tmp_path, form(), bar, own=(90,))
    u.d.chinese = True
    u.click("标题")
    u.write("ri")
    u.d.stack.append(words)
    u.click("日报", 91)
    u.d.stack.remove(words)
    u.key("ctrl", "space")
    u.click("完成", 90)
    assert u.lines()[1:] == ["在“标题”填入“ri”"]


def test_rules_of_the_user_are_kept(tmp_path):
    u = User(tmp_path, rules=AppRules(blocked=["report.exe"]))
    u.click("保存")
    assert u.lines() == ["由你来做：在“日报系统”里的操作"]


@pytest.mark.parametrize("keys, line", [(("alt", "tab"), None), (("win", "e"), "按 Win+E"), (("f5",), "按 F5"), (("ctrl", "shift", "s"), "按 Ctrl+Shift+S"), (("escape",), "按 Esc"), (("capslock",), None)])
def test_keys(tmp_path, keys, line):
    u = User(tmp_path)
    u.click("预览")
    u.key(*keys)
    assert u.lines()[2:] == ([line] if line else [])
