"""Saved routines on the simulated desktop: doing them again without a model, and what happens when something has changed."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest
from fake_desktop import Control, Window, notepad, wechat
from test_desk import Kit, form
from test_pilot import UI, Model
from test_skills import System

from skydive_agent.agent.pilot import Pilot, PilotSettings
from skydive_agent.safety.apps import AppRules
from skydive_agent.safety.gate import Gate
from skydive_agent.skills.router import Skills
from skydive_agent.workflows import dates
from skydive_agent.workflows.script import Act, Library, Place, Script, ScriptError, Thing, Var, dump, load, with_dates
from skydive_agent.workflows.trail import find, steps_of, tidy, without_secrets

REPORT = Place("report.exe", "日报系统", "TestWindow")
TITLE, SAVE, PUBLIC = Thing("edit", "标题"), Thing("button", "保存"), Thing("checkbox", "公开")


class Bench:
    def __init__(self, tmp_path, *windows, replies=(), answers=(), level="smart", rules=None, model=True, **settings):
        self.k = Kit(*(windows or (form(),)), rules=rules)
        self.d = self.k.d
        self.system = System(self.k, tmp_path)
        self.skills = Skills(self.k.desk, system=self.system, board=self.d.board, data_dir=tmp_path)
        self.ui, self.model = UI(*answers), Model(*replies)
        self.pilot = Pilot(self.k.desk, self.ui, lambda: self.model, gate=Gate(level, self.k.desk.shield.rules), skills=self.skills, settings=PilotSettings(**settings))
        self.pilot.has_model = lambda: model
        self.library = self.skills.flows.library
        self.loop = asyncio.new_event_loop()

    def keep(self, *steps, name="导出日报", **kw):
        return self.library.save(Script(name, list(steps), **kw))

    def say(self, *texts, meanwhile=None):
        async def go():
            for t in texts:
                await self.pilot.submit(t)
                if meanwhile is not None:
                    await meanwhile(self)
                await asyncio.wait_for(self.pilot.wait(), 20)
        self.loop.run_until_complete(go())
        return self.ui.ended[-1][1:]

    def control(self, name, hwnd=30):
        return self.k.control(name, hwnd)

    @property
    def steps(self):
        return [t for s, t in self.ui.log if s in ("ok", "failed")]


# ------------------------------------------------------------------ the file
def test_a_routine_survives_the_file_and_stays_readable(tmp_path):
    s = Script("导出日报", [Act("fill", "日报 2026-12-30", REPORT, TITLE), Act("click", place=REPORT, what=PUBLIC, state=True), Act("press", keys=("ctrl", "s"), pause=4.0),
                        Act("tool", tool="move", params={"in": "下载", "moves": [["*.pdf", "下载/文档"]]})], phrases=["发日报"])
    s = with_dates(s, dt.date(2026, 12, 30))
    lib = Library(tmp_path)
    saved = lib.save(s)
    again = Library(tmp_path).all()[0]
    assert again.steps == s.steps and again.values == s.values and again.id == saved.id and again.phrases == ["发日报"]
    raw = json.loads((tmp_path / f"{saved.id}.json").read_text("utf-8"))
    assert raw["steps"][0] == {"do": "fill", "text": "日报 {日期}", "place": {"exe": "report.exe", "title": "日报系统", "cls": "TestWindow"}, "what": {"type": "edit", "name": "标题"}}
    assert s.lines({"日期": "2027-01-02"})[:3] == ["在“标题”填入“日报 2027-01-02”", "点“公开”，勾上", "按 Ctrl+S"]


def test_names_and_phrases_are_used_once_and_damaged_files_are_left_out(tmp_path):
    lib = Library(tmp_path)
    a = lib.save(Script("开工", [Act("say", "打开微信")], phrases=["早上好"]))
    for bad, why in ((Script("开 工", [Act("say", "x")]), "已经有"), (Script("上班", [Act("say", "x")], phrases=["早上好"]), "已经用在"), (Script("", [Act("say", "x")]), "名字"), (Script("空"), "步骤"),
                     (Script("坏", [Act("click")]), "不完整")):
        with pytest.raises(ScriptError, match=why):
            lib.save(bad)
    (tmp_path / "broken.json").write_text("{", "utf-8")
    (tmp_path / "newer.json").write_text('{"version": 9, "name": "x", "steps": []}', "utf-8")
    fresh = Library(tmp_path)
    assert [s.name for s in fresh.all()] == ["开工"] and sorted(fresh.broken) == ["broken.json", "newer.json"]
    fresh.delete(a.id)
    assert not fresh.all() and not (tmp_path / f"{a.id}.json").exists() and (tmp_path / "broken.json").exists()


@pytest.mark.parametrize("name", ["CON", "../../跑", "a/b:c*?", "……"])
def test_any_name_makes_a_harmless_file_name(tmp_path, name):
    lib = Library(tmp_path / "w")
    s = lib.save(Script(name, [Act("say", "x")]))
    assert [p.parent for p in tmp_path.rglob("*.json")] == [tmp_path / "w"] and s.id.lower() != "con" and Library(tmp_path / "w").all()[0].name == name


@pytest.mark.parametrize("text, day, later, new", [
    ("日报 2026-12-30.xlsx", (2026, 12, 30), (2027, 1, 5), "日报 2027-01-05.xlsx"), ("20261230", (2026, 12, 30), (2027, 1, 5), "20270105"), ("12月30日周报", (2026, 12, 30), (2027, 1, 5), "1月5日周报"),
    ("2026/12/29", (2026, 12, 30), (2027, 3, 1), "2027/02/28"), ("2026年12月", (2027, 1, 2), (2027, 3, 31), "2027年2月"), ("2027-1-2", (2027, 1, 2), (2027, 3, 4), "2027-3-4"),
    ("2020-01-01", (2026, 12, 30), (2027, 1, 5), "2020-01-01"), ("单号20261230123", (2026, 12, 30), (2027, 1, 5), "单号20261230123"), ("192.168.12.30", (2026, 12, 30), (2027, 1, 5), "192.168.12.30"),
])
def test_dates_move_with_the_day(text, day, later, new):
    s = with_dates(Script("x", [Act("fill", text)]), dt.date(*day))
    assert s.lines({v.name: v.today(dt.date(*later)) for v in s.values}) == [Act("fill", new).line()]


def test_card_numbers_are_asked_for_and_not_written_down():
    s = without_secrets(Script("x", [Act("fill", "卡号 4111 1111 1111 1111 完", REPORT, TITLE), Act("fill", "[卡号1]", REPORT, TITLE)]))
    assert "4111" not in dump(s) and [a.text for a in s.steps] == ["卡号 {卡号} 完", "{卡号}"] and s.values == [Var("卡号")]


# ------------------------------------------------------------------ finding things
def c(kind, name, x=0, y=0, **kw):
    from skydive_agent.actions.locator import Control as Real
    return Real(kind, name, (x, y, x + 50, y + 20), **kw)


def test_the_right_one_of_several():
    rows = [c("button", "编辑", 0, i * 30) for i in range(3)]
    paths = {0: ("张三",), 30: ("李四",), 60: ("王五",)}
    path_of = lambda x: paths[x.rect[1]]  # noqa: E731
    assert find(Thing("button", "编辑", path=("李四",)), rows, path_of)[0] is rows[1]
    assert find(Thing("button", "编辑", nth=2, of=3), rows)[0] is rows[2]
    assert find(Thing("button", "编辑", nth=2, of=4), rows) == (None, "有 3 个“编辑”，分不清是哪一个")
    assert find(Thing("button", "删除"), rows) == (None, "没有找到“删除”")
    assert find(Thing("treeitem", "收件箱 (3)"), [c("treeitem", "收件箱 (12)"), c("treeitem", "发件箱 (3)")])[0].name == "收件箱 (12)"
    assert find(Thing("button", "确定", "okBtn"), [c("button", "好的", aid="okBtn"), c("button", "取消")])[0].name == "好的"
    assert find(Thing("edit", ""), [c("edit", "内容"), c("button", "x")])[0].name == "内容"
    assert find(Thing("button", "导出"), [c("text", "导出", src="ocr")])[0] is not None


# ------------------------------------------------------------------ playing
def test_a_routine_runs_in_the_background_without_a_model(tmp_path):
    b = Bench(tmp_path, form(), notepad(), model=False)
    b.d.activate(10)
    b.keep(Act("fill", "日报 {日期}", REPORT, TITLE), Act("click", place=REPORT, what=PUBLIC, state=True), Act("click", place=REPORT, what=SAVE), values=[Var("日期", "date", form="YYYYMMDD")])
    w = b.d.win(30)  # somewhere else than last time
    for x in (w, *w.controls):
        x.rect = (x.rect[0] + 200, x.rect[1] - 50, x.rect[2] + 200, x.rect[3] - 50)
    pos = b.d.cursor()
    assert b.say("运行导出日报") == ("done", "“导出日报”做完了")
    assert b.control("标题").text == f"日报 {dt.date.today():%Y%m%d}" and b.control("公开").checked and b.control("保存").silent == 1
    assert b.d.foreground_hwnd() == 10 and b.d.cursor() == pos and not b.model.requests and not b.ui.cards
    b.say("运行流程导出日报")
    assert b.control("公开").checked and b.control("保存").silent == 2  # a box that is ticked stays ticked


def test_a_program_that_is_not_running_is_started(tmp_path):
    b = Bench(tmp_path, notepad())
    b.system.menu.append(type(b.system.menu[0])("日报系统", "shell:AppsFolder\\日报系统"))
    b.system.opens["日报系统"] = form()
    b.keep(Act("open", "日报系统", Place("report.exe")), Act("click", place=REPORT, what=SAVE))
    assert b.say("帮我运行一下导出日报")[0] == "done"
    assert b.control("保存").silent == 1 and b.system.started == ["shell:AppsFolder\\日报系统"]


def test_it_waits_for_what_comes_later(tmp_path):
    b = Bench(tmp_path)
    def slow(d, _c):
        d.after(2.5, lambda: d.popup(Window(31, "另存为", "report.exe", (300, 300, 700, 600), [Control("edit", "文件名", (320, 340, 600, 360), patterns={"value"}), Control("button", "保存(S)", (320, 500, 400, 530), patterns={"invoke"})],
                                            cls="#32770", pid=d.win(30).pid)))
    b.control("保存").on_click = slow
    dialog = Place("report.exe", "另存为", "#32770")
    b.keep(Act("click", place=REPORT, what=SAVE), Act("fill", "周报", dialog, Thing("edit", "文件名")), Act("click", place=dialog, what=Thing("button", "保存(S)")))
    assert b.say("运行导出日报")[0] == "done"
    assert b.control("文件名", 31).text == "周报" and b.control("保存(S)", 31).silent == 1 and not b.model.requests


def test_keys_reach_the_box_they_were_meant_for(tmp_path):
    w = form()
    w.enter = "send"
    b = Bench(tmp_path, w)
    b.keep(Act("fill", "日报", REPORT, TITLE), Act("fill", "正文内容", REPORT, Thing("edit", "正文")), Act("press", place=REPORT, what=TITLE, keys=("enter",)))
    assert b.say("运行导出日报")[0] == "done"
    assert w.sent == ["日报"] and b.control("正文").text == "正文内容"


def test_text_can_be_added_at_the_end(tmp_path):
    b = Bench(tmp_path, notepad())
    b.d.win(10).controls[0].text = "已有内容"
    b.keep(Act("type", "，新的一行", Place("notepad.exe", "无标题 - 记事本", "TestWindow"), Thing("edit", "文本编辑器")))
    assert b.say("运行导出日报")[0] == "done" and b.d.win(10).controls[0].text == "已有内容，新的一行"


def test_a_missing_button_is_solved_by_the_model_and_can_be_learned(tmp_path):
    b = Bench(tmp_path, replies=['click {更多}', 'click {导出为 Excel}\ndone "好了"', 'done "好了"'], answers=["yes"])
    b.control("预览").name = "更多"
    b.control("更多").on_click = lambda d, _c: d.win(30).controls.append(Control("menuitem", "导出为 Excel", (600, 520, 720, 545), patterns={"invoke"}))
    s = b.keep(Act("fill", "日报", REPORT, TITLE), Act("click", place=REPORT, what=Thing("button", "导出")), Act("click", place=REPORT, what=SAVE))
    assert b.say("运行导出日报")[0] == "done"
    told = b.model.requests[0].goal
    assert "第 2 步“点“导出””没有做成：没有找到“导出”" in told and "1. 在“标题”填入“日报”" in told
    assert b.control("保存").silent == 1 and not b.ui.said
    assert b.ui.cards[0].title.startswith("“导出日报”有几步变了") and b.ui.cards[0].lines == ("第 2 步 点“导出”", "　改成：点“更多”", "　改成：点“导出为 Excel”")
    assert [a.line() for a in b.library.get(s.id).steps] == ["在“标题”填入“日报”", "点“更多”", "点“导出为 Excel”", "点“保存”"]
    b.d.win(30).controls = [x for x in b.d.win(30).controls if x.name != "导出为 Excel"]
    before = len(b.model.requests)
    assert b.say("运行导出日报")[0] == "done" and len(b.model.requests) == before


def test_a_window_in_the_way_is_noticed_at_once(tmp_path):
    b = Bench(tmp_path, replies=["click {以后再说}", 'done ""'], answers=["no"])
    b.control("预览").on_click = lambda d, _c: (setattr(d.win(30), "disabled", True), d.popup(Window(31, "发现新版本", "report.exe", (300, 300, 700, 500), [
        Control("button", "以后再说", (400, 440, 500, 470), patterns={"invoke"}, on_click=lambda d, _c: (d.close(31), setattr(d.win(30), "disabled", False)))], pid=d.win(30).pid, cls="#32770")))
    b.keep(Act("click", place=REPORT, what=Thing("button", "预览")), Act("click", place=REPORT, what=SAVE), Act("fill", "完", REPORT, TITLE))
    t0 = b.d.now
    assert b.say("运行导出日报")[0] == "done" and b.d.now - t0 < 5
    assert "弹出了“发现新版本”" in b.model.requests[0].goal and b.control("标题").text == "完"


def test_without_a_model_it_says_where_it_stopped(tmp_path):
    b = Bench(tmp_path, model=False)
    b.keep(Act("click", place=REPORT, what=SAVE), Act("click", place=REPORT, what=Thing("button", "导出")), Act("fill", "x", REPORT, TITLE))
    assert b.say("运行导出日报") == ("failed", "停在第 2 步“点“导出””：没有找到“导出”")
    assert b.control("标题").text == "" and not b.model.requests


def test_sensitive_steps_are_still_confirmed(tmp_path):
    for answer, clicks, state in (("yes", 1, "done"), ("no", 0, "stopped")):
        b = Bench(tmp_path / answer if (tmp_path / answer).mkdir() is None else tmp_path, answers=[answer])
        b.control("预览").name = "提交"
        b.keep(Act("click", place=REPORT, what=Thing("button", "提交")), Act("fill", "x", REPORT, TITLE))
        assert b.say("运行导出日报")[0] == state
        assert b.control("提交").clicks == clicks and [x.title for x in b.ui.cards] == ["要提交吗？"] and b.control("标题").text == ("x" if clicks else "")


def test_a_password_is_typed_by_the_user(tmp_path):
    b = Bench(tmp_path, answers=["yes"])
    b.keep(Act("you", "输入密码"), Act("click", place=REPORT, what=SAVE))
    assert b.say("运行导出日报")[0] == "done" and b.ui.cards[0].detail == "输入密码" and b.control("保存").silent == 1
    b.ui.answers = ["no"]
    assert b.say("运行导出日报")[0] == "stopped" and b.control("保存").silent == 1


# ------------------------------------------------------------------ values
def test_a_value_is_asked_for_or_said_right_away(tmp_path):
    b = Bench(tmp_path)
    b.keep(Act("fill", "{文件名}.xlsx", REPORT, TITLE), values=[Var("文件名", value="日报")])

    async def tell(text):
        while not b.ui.asked:
            await asyncio.sleep(0.01)
        await b.pilot.submit(text)

    b.say("运行导出日报", meanwhile=lambda b: tell("周报"))
    assert b.ui.asked == ["“文件名”写什么？上次是“日报”，一样就说“一样”"] and b.control("标题").text == "周报.xlsx"
    b.ui.asked.clear()
    b.say("运行导出日报", meanwhile=lambda b: tell("一样"))
    assert "上次是“周报”" in b.ui.asked[0] and b.control("标题").text == "周报.xlsx"
    b.ui.asked.clear()
    b.say("运行导出日报，月报")
    assert not b.ui.asked and b.control("标题").text == "月报.xlsx"
    b.say("运行导出日报，文件名是年报")
    assert not b.ui.asked and b.control("标题").text == "年报.xlsx"


def test_other_words_after_the_name_are_a_new_wish(tmp_path):
    b = Bench(tmp_path, replies=['done "好"'] * 3)
    b.keep(Act("fill", "x", REPORT, TITLE))
    b.say("运行导出日报，然后发给张三")
    assert b.model.requests and b.control("标题").text == ""


# ------------------------------------------------------------------ interruptions
def test_moving_the_mouse_suspends_it_and_it_goes_on_where_it_was(tmp_path):
    b = Bench(tmp_path)
    b.control("保存").on_click = lambda d, _c: b.pilot._loop.call_soon_threadsafe(b.pilot.pause)
    b.keep(Act("click", place=REPORT, what=SAVE), Act("fill", "x", REPORT, TITLE))

    async def later(b):
        while not b.pilot.paused:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert b.control("标题").text == ""
        await b.pilot.submit("继续")

    assert b.say("运行导出日报", meanwhile=later) == ("done", "“导出日报”做完了")
    assert b.control("保存").silent == 1 and b.control("标题").text == "x"


def test_a_correction_hands_the_rest_to_the_model(tmp_path):
    b = Bench(tmp_path, replies=['fill {标题} "周报"\ndone "改好了"'])
    b.control("保存").on_click = lambda d, _c: b.pilot._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(b.pilot.submit("标题改成周报")))
    b.keep(Act("click", place=REPORT, what=SAVE), Act("fill", "日报", REPORT, TITLE))
    assert b.say("运行导出日报") == ("done", "改好了")
    r = b.model.requests[0]
    assert "前 1 步已经做完" in r.goal and "标题改成周报" in r.now and b.control("标题").text == "周报"


def test_stop_stops(tmp_path):
    b = Bench(tmp_path)
    b.control("保存").on_click = lambda d, _c: b.pilot._loop.call_soon_threadsafe(b.pilot.stop)
    b.keep(Act("click", place=REPORT, what=SAVE), Act("fill", "日报", REPORT, TITLE))
    assert b.say("运行导出日报")[0] == "stopped" and b.control("标题").text == ""


# ------------------------------------------------------------------ modes
def test_plan_mode_shows_all_of_it_once(tmp_path):
    b = Bench(tmp_path, mode="plan", answers=["yes"])
    b.keep(Act("fill", "日报", REPORT, TITLE), Act("click", place=REPORT, what=SAVE))
    assert b.say("运行导出日报")[0] == "done"
    assert [(x.kind, x.lines) for x in b.ui.cards] == [("plan", ("1. 在“标题”填入“日报”", "2. 点“保存”"))] and b.control("保存").silent == 1
    b.ui.answers = ["no"]
    assert b.say("运行导出日报")[0] == "stopped" and b.control("保存").silent == 1


def test_a_chat_is_shown_first_and_sending_is_confirmed(tmp_path):
    b = Bench(tmp_path, wechat(), answers=["yes", "yes"])
    chat = Place("weixin.exe", "微信", "TestWindow")
    b.keep(Act("fill", "日报发了", chat, Thing("edit", "输入")), Act("press", place=chat, what=Thing("edit", "输入"), keys=("enter",)))
    assert b.say("运行导出日报")[0] == "done"
    assert [x.kind for x in b.ui.cards] == ["plan", "confirm"] and b.ui.cards[1].title == "要发送吗？" and b.d.win(20).sent == ["日报发了"]


def test_guide_mode_only_points(tmp_path):
    b = Bench(tmp_path, mode="guide")
    b.keep(Act("fill", "日报", REPORT, TITLE), Act("click", place=REPORT, what=SAVE))
    waits = []
    b.k.desk.wait_user = lambda rect, **kw: (waits.append(rect), "hit")[1]
    assert b.say("运行导出日报")[0] == "done"
    assert waits == [b.control("标题").rect, b.control("保存").rect] and b.control("标题").text == "" and not b.control("保存").silent and not b.d.calls
    assert [t for s, _r, t in b.ui.rings if s == "circle"] == ["在这里填：日报", "点这里：保存"]


def test_windows_with_stricter_rules_keep_them(tmp_path):
    b = Bench(tmp_path, rules=AppRules(intranet=["report.exe"]))
    b.keep(Act("click", place=REPORT, what=SAVE))
    b.k.desk.wait_user = lambda rect, **kw: "hit"
    assert b.say("运行导出日报")[0] == "done" and not b.control("保存").silent and not b.control("保存").clicks and b.ui.rings


# ------------------------------------------------------------------ shortcuts made by the user
def test_one_sentence_starts_several_things_after_a_yes(tmp_path):
    b = Bench(tmp_path, notepad(), answers=["yes"])
    b.keep(Act("say", "音量调到 20%"), Act("say", "打开 https://example.com/a"), name="开工", phrases=["早上好"])
    assert b.say("早上好") == ("done", "“开工”做完了")
    assert b.system.volume == 20 and b.system.started == ["https://example.com/a"] and [x.lines for x in b.ui.cards] == [("1. 音量调到 20%", "2. 打开 https://example.com/a")]
    b.ui.answers = ["no"]
    assert b.say("开工")[0] == "stopped" and len(b.ui.cards) == 2
    b.ui.answers = ["always"]
    b.say("早上好")
    b.say("早上好")
    assert len(b.ui.cards) == 3 and Library(b.library.folder).all()[0].free


def test_a_line_that_needs_the_model_goes_to_the_model(tmp_path):
    b = Bench(tmp_path, replies=['fill {标题} "日报"\ndone "写好了"'])
    b.keep(Act("say", "把标题写成日报"), Act("say", "音量调到 20%"), name="开工", free=True)
    assert b.say("开工")[0] == "done" and b.control("标题").text == "日报" and b.system.volume == 20
    b = Bench((tmp_path / "b").mkdir() or tmp_path / "b", model=False)
    b.keep(Act("say", "把标题写成日报"), name="开工", free=True)
    assert b.say("开工") == ("failed", "停在第 1 步“把标题写成日报”：这一步要用 AI，还没有选择模型")


def test_a_routine_that_calls_itself_ends(tmp_path):
    b = Bench(tmp_path, model=False)
    b.keep(Act("say", "运行开工"), name="开工", free=True)
    out = b.say("开工")
    assert out[0] == "failed" and "又运行了自己" in out[1]


def test_programs_are_still_started_by_name(tmp_path):
    b = Bench(tmp_path, notepad())
    b.keep(Act("say", "静音"), name="开工")
    b.system.opens["微信"] = wechat()
    assert b.say("运行微信")[0] == "done" and b.d.foreground_hwnd() == 20 and not b.system.muted


# ------------------------------------------------------------------ used by the model
def test_the_model_can_use_a_routine(tmp_path):
    b = Bench(tmp_path, replies=['tool flow {"name":"导出日报","with":{"文件名":"周报"}}\nclick {预览}', 'done "导好了"'], answers=["yes"])
    b.keep(Act("fill", "{文件名}", REPORT, TITLE), Act("click", place=REPORT, what=SAVE), values=[Var("文件名")], about="导出并保存")
    assert b.say("把周报整理好再给我") == ("done", "导好了")
    assert "导出日报（要给：文件名）：导出并保存" in b.model.requests[0].system
    assert b.control("标题").text == "周报" and b.control("保存").silent == 1 and not b.control("预览").clicks  # the picture is old after that
    assert "“导出日报”做完了" in b.model.requests[1].turns[0].result and b.ui.cards[0].title.startswith("AI 要运行你的流程")


def test_the_model_learns_where_a_routine_got_stuck(tmp_path):
    b = Bench(tmp_path, replies=['tool flow {"name":"导出日报"}', 'tool flow {"name":"没有的"}', 'done "好"', 'done "好"'], answers=["yes"])
    b.keep(Act("click", place=REPORT, what=SAVE), Act("click", place=REPORT, what=Thing("button", "导出")), Act("fill", "x", REPORT, TITLE))
    b.say("把日报导出来吧，谢谢")
    told = b.model.requests[1].turns[0].result
    assert "做到第 2 步停下了：没有找到“导出”" in told and "3. 在“标题”填入“x”" in told and "没有这个流程" in b.model.requests[2].turns[1].result


# ------------------------------------------------------------------ from a finished task
def test_a_finished_task_becomes_a_routine(tmp_path):
    b = Bench(tmp_path, form(), notepad(), replies=['click {标题}\nfill {标题} "日报"\nclick {公开}\nclick {保存}\nscroll down\ndone "好了"', 'done "好了"'])
    b.say("写标题，公开，保存一下日报")
    steps = tidy(steps_of(b.pilot.trail, AppRules()))
    assert [a.line() for a in steps] == ["在“标题”填入“日报”", "点“公开”，勾上", "点“保存”"] and steps[0].place == REPORT
    b.keep(*steps)
    for name in ("标题", "公开", "保存"):
        x = b.control(name)
        x.text, x.checked, x.silent = "", False, 0
    n = len(b.model.requests)
    assert b.say("运行导出日报")[0] == "done" and len(b.model.requests) == n
    assert b.control("标题").text == "日报" and b.control("公开").checked and b.control("保存").silent == 1


def test_what_happens_in_hidden_windows_is_not_kept(tmp_path):
    w = form(31)
    w.title, w.exe = "KeePass", "keepass.exe"
    b = Bench(tmp_path, w, replies=['done "x"'])
    from skydive_agent.types import ActionCommand
    from skydive_agent.workflows.trail import Trace
    info = b.d.info(31)
    k = b.k.desk.locator.scan(31).controls
    steps = steps_of([Trace(ActionCommand("fill", {"text": "geheim"}, ""), info, "", k[2], k), Trace(ActionCommand("fill", {"text": "geheim2"}, ""), b.d.info(31), "", next(x for x in k if x.password), k)], AppRules())
    assert "geheim" not in dump(Script("x", steps)) and {a.do for a in steps} == {"you"}


def test_the_address_bar_and_the_tab_key_are_left_out():
    page = Place("chrome.exe", "新标签页", "Chrome_WidgetWin_", "")
    bar = Thing("edit", "地址和搜索栏")
    steps = tidy([Act("click", place=page, what=bar), Act("fill", "example.com/a?b=1", page, bar), Act("press", place=page, what=bar, keys=("enter",)), Act("fill", "张三", page, Thing("edit", "姓名")),
                  Act("press", place=page, keys=("tab",)), Act("fill", "13", page, Thing("edit", "年龄")), Act("fill", "天气 上海", page, bar), Act("press", place=page, what=bar, keys=("enter",))])
    assert [a.line() for a in steps] == ["打开网页 https://example.com/a?b=1", "在“姓名”填入“张三”", "在“年龄”填入“13”", "在“地址和搜索栏”填入“天气 上海”", "按 回车"]


def test_a_newer_date_module_covers_leap_days():
    assert dates.write(dates.shifted(dt.date(2028, 3, 1), -1), "YYYY-MM-DD") == "2028-02-29" and load(dump(Script("x", [Act("say", "y")]))).steps == [Act("say", "y")]
