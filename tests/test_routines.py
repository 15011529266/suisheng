"""Around the saved routines: recording from the bar, saving a finished task, and a model that names it."""
from __future__ import annotations

import asyncio

import pytest
from fake_desktop import wechat
from test_app import program, until  # noqa: F401
from test_desk import form
from test_pilot import Model

import skydive_agent.app.engine as engine_module
from skydive_agent.safety.apps import AppRules
from skydive_agent.safety.privacy import PrivacySettings, Shield
from skydive_agent.workflows.polish import HIDDEN, Advice, advise, parse, shown, usual_name
from skydive_agent.workflows.script import Act, Place, Script, ScriptError, Thing, Var

REPORT, CHAT = Place("report.exe", "日报系统"), Place("weixin.exe", "微信")
TITLE = Thing("edit", "标题")
STEPS = [Act("fill", "销售日报", REPORT, TITLE), Act("click", place=REPORT, what=Thing("button", "预览")), Act("click", place=REPORT, what=Thing("button", "保存")), Act("fill", "晚上一起吃饭", CHAT, Thing("edit"))]


# ------------------------------------------------------------------ what the model may do
def test_suggestions_that_do_not_fit_are_left_out():
    s = Script("", STEPS)
    a = parse('好的，整理如下：\nname "导出{日报}"\nabout “填好标题再保存”\nvar "标题内容" "销售日报"\nvar "按钮" "保存"\nvar “短” “日”\nvar "标题内容" "晚上"\ndrop 2\ndrop 9\nclick @3\nadd "删除全部"', s)
    assert a == Advice("导出日报", "填好标题再保存", (("标题内容", "销售日报"),), (1,))
    assert parse("drop 1 2 3", s).extra == () and parse("", s) == Advice()
    done = a.apply(s)
    assert done.steps[0].text == "{标题内容}" and done.values == [Var("标题内容", "ask", "销售日报")] and len(done.steps) == len(s.steps) and s.steps[0].text == "销售日报"
    named = a.apply(Script("我起的", STEPS, about="说明"), name=False, about=False)
    assert (named.name, named.about) == ("我起的", "说明") and Advice().apply(s, name=True).name == ""


def test_the_cloud_does_not_see_steps_in_private_windows():
    s, shield = Script("", STEPS), Shield(PrivacySettings(), AppRules())
    assert shown(s, shield, local=False)[3] == HIDDEN and "吃饭" in shown(s, shield, local=True)[3]
    model = Model('name "写日报"')
    model.local = False
    assert asyncio.run(advise(s, model, shield, "写日报并保存")).name == "写日报"
    sent = "\n".join(m["content"] for m in model.requests[0].messages())
    assert "销售日报" in sent and "写日报并保存" in sent and "吃饭" not in sent and "微信" not in sent and not model.requests[0].images
    asked = Model()
    asked.local = False
    assert asyncio.run(advise(Script("", STEPS[3:]), asked, shield)) == Advice() and not asked.requests  # nothing left to ask about


def test_a_name_without_a_model():
    s = Script("", STEPS)
    assert usual_name(s, "写好销售日报。", []) == "写好销售日报" and len(usual_name(s, "很长的要求" * 9, [])) == 20 and usual_name(s, "", ["report流程"]) == "report流程 2" and usual_name(Script("", [Act("say", "x")]), "", []) == "我的流程"


# ------------------------------------------------------------------ the engine
class Recording:
    """Stands in for the recorder; what it does with real clicks is in test_recorder.py."""

    steps: list = []

    def __init__(self, desk, programs, on_step=None):
        self.on_step, self.state = on_step, "new"
        Recording.last = self

    def start(self):
        if self.steps == "broken":
            raise OSError("no")
        self.state = "running"

    def finish(self):
        self.state = "finished"
        return Script("", list(self.steps))

    def close(self): self.state = "closed"


@pytest.fixture
def recording(monkeypatch):
    monkeypatch.setattr(engine_module, "Recorder", Recording)
    monkeypatch.setattr(Recording, "steps", STEPS[:3])


def test_showing_it_once_and_running_it(program, recording):  # noqa: F811
    p = program(model=False)
    p.do(p.engine.submit, "录制示范")
    p.wait("recording", 0)
    p.do(p.engine.submit, "把标题写成别的")  # the hands belong to the user now
    p.wait("notice")
    assert not p.engine.pilot.busy and Recording.last.state == "running"
    Recording.last.on_step(1, "点“预览”")
    p.wait("recording", 1, "点“预览”")
    assert p.engine._is_complete("录完了。") and not p.engine._is_complete("音量调到30%")
    p.do(p.engine.submit, "录完了。")
    p.wait("recording", None)
    script = p.wait("draft")[1]
    assert script.steps == STEPS[:3] and Recording.last.state == "finished" and p.engine.recorder is None
    script.name = "写日报"
    saved = p.do(p.engine.flow_save, script)
    assert [s.name for s in p.engine.flows] == ["写日报"]
    p.do(p.engine.flow_run, saved.id)
    assert p.ended("运行 写日报")[0] == "done" and p.kit.control("标题").text == "销售日报" and p.kit.control("保存").silent == 1
    assert not p.engine.trails  # it is one already
    p.do(p.engine.flow_delete, saved.id)
    assert p.engine.flows == []


def test_a_recording_can_be_dropped_or_stay_empty(program, recording, monkeypatch):  # noqa: F811
    p = program()
    p.do(p.engine.record_start)
    p.do(p.engine.submit, "取消")
    p.wait("recording", None)
    assert Recording.last.state == "closed"
    monkeypatch.setattr(Recording, "steps", [])
    p.do(p.engine.record_start)
    p.do(p.engine.record_finish)
    assert p.wait("notice")[1].startswith("没有录到")
    monkeypatch.setattr(Recording, "steps", "broken")
    assert p.do(p.engine.record_start) is False and p.engine.recorder is None
    assert not [e for e in p.seen if e[0] == "draft"]


def test_no_recording_while_a_task_runs(program, recording):  # noqa: F811
    p = program('click {预览}', 'done "好"', delay=0.1)
    p.do(p.engine.submit, "点预览以后告诉我有什么变化")
    p.wait("state", "thinking")
    assert p.do(p.engine.record_start) is False
    p.ended("点预览以后告诉我有什么变化")


def test_a_finished_task_is_offered_and_saved_with_dates(program):  # noqa: F811
    import datetime as dt

    today = dt.date.today().isoformat()
    p = program(f'fill {{标题}} "日报 {today}"\nclick {{公开}}\ndone "填好了"', 'done "看过了"')
    p.do(p.engine.submit, "填好标题再勾上公开")
    p.wait("kept")
    p.do(p.engine.submit, "这个表单里有什么")
    assert p.ended("这个表单里有什么")[0] == "done"
    p.do(p.engine.submit, "把刚才的任务保存为流程")
    _, script, goal = p.wait("draft")
    assert goal == "填好标题再勾上公开" and script.lines() == ["在“标题”填入“日报 {日期}”", "点“公开”，勾上"] and len(p.engine.trails) == 1
    with pytest.raises(ScriptError, match="名字"):
        p.do(p.engine.flow_save, script)


def test_there_is_nothing_to_save_after_a_failure(program):  # noqa: F811
    p = program('click {预览}\nfail "不会"')
    p.do(p.engine.submit, "先点预览再想办法做完")
    p.ended("先点预览再想办法做完")
    p.do(p.engine.submit, "保存为流程")
    assert p.wait("notice")[1].startswith("没有可以保存的任务")


def test_the_model_names_it_and_an_error_is_no_trouble(program):  # noqa: F811
    p = program('name "写日报"\nvar "内容" "销售日报"', engine_module.ModelError("断网了"))
    p.model.local = False
    a = p.do(p.engine.polish, Script("", STEPS[:3]), "")
    assert (a.name, a.values) == ("写日报", (("内容", "销售日报"),)) and p.do(p.engine.polish, Script("", STEPS[:3]), "") == Advice()
    q = p.engine
    q._crew = None
    assert p.do(q.polish, Script("", STEPS), "") == Advice()


def test_routines_can_be_asked_for_in_words(program):  # noqa: F811
    p = program(windows=[form(), wechat()])
    for text in ("打开我的流程", "看看流程", "流程列表"):
        p.do(p.engine.submit, text)
        p.wait("open", "flows")
    for text in ("录制屏幕", "完成", "取消", "打开流程图.vsdx", "保存", "把表格存成流程图"):
        assert not p.do(p.engine._to_the_program, text), text
