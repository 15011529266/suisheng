"""The window for routines, and what the bar shows while recording."""
from __future__ import annotations

import datetime as dt

import pytest
from test_routines import STEPS, Recording
from test_ui import lk, root, ui  # noqa: F401

import skydive_agent.app.engine as engine_module
from skydive_agent.workflows.trail import UNNAMED
from skydive_agent.workflows.script import Act, Script, Var

import flows as flows_page  # noqa: E402  isort: skip - in the folder that test_ui adds


@pytest.fixture(autouse=True)
def recording(monkeypatch):
    monkeypatch.setattr(engine_module, "Recorder", Recording)
    monkeypatch.setattr(Recording, "steps", STEPS[:3])


@pytest.fixture
def yes(monkeypatch):
    said = []
    monkeypatch.setattr(flows_page.messagebox, "askyesno", lambda title, text, **kw: (said.append(title), True)[1])
    return said


def fill(box, text):
    if isinstance(box, lk.Entry):
        box.set("")
        box.box.insert(0, text)
    else:
        box.box.delete("1.0", "end")
        box.box.insert("1.0", text)


def boxes(u, page):
    return [w for w in u.all(page.win) if isinstance(w, (lk.Entry, lk.TextBox))]


def test_recording_from_the_menu_to_the_saved_routine(ui):  # noqa: F811
    u = ui('name "写日报"\nabout "填好标题就保存"\nvar "标题内容" "销售日报"\ndrop 2')
    u.prog.model.local = False
    u.app.bar.open_menu()
    assert "录制示范" in u.texts() and "把刚才的任务存成流程" not in u.texts()
    u.app.bar.close_menu()
    u.app.does("record")
    u.until(lambda: u.app.bar.recording == (0, ""))
    Recording.last.on_step(2, "点“预览”")
    u.until(lambda: "正在录制 · 2 步：点“预览”" in u.texts(u.app.bar.win))
    assert u.app.bar.recorded.winfo_manager() and u.app.bar.dropped.winfo_manager() and not u.app.bar.stop.winfo_manager()
    u.click(u.app.bar.recorded)
    page = u.until(lambda: u.app.pages.get("flows"))
    u.until(lambda: page.script is not None and page.script.name == "写日报")
    assert u.app.bar.recording is None and not u.app.bar.recorded.winfo_manager()
    text = u.texts(page.win)
    assert "{标题内容}" in text and "这次写的是“销售日报”" in text and "这一步可能是多余的" in text and "步骤，共 3 步" in text
    drop = [w for w in u.all(page.win) if isinstance(w, lk.Button) and w._caption == "删掉"]
    u.click(drop[1])
    assert "步骤，共 2 步" in u.texts(page.win) and "可能是多余的" not in u.texts(page.win)
    u.click("保存", page.win)
    u.until(lambda: page.script is None)
    saved = u.prog.engine.flows[0]
    assert (saved.name, saved.about, len(saved.steps), saved.values[0].name) == ("写日报", "填好标题就保存", 2, "标题内容") and "会问你：标题内容" in u.texts(page.win)


def test_what_the_user_has_written_stays(ui):  # noqa: F811
    u = ui('name "别的名字"\nabout "别的说明"', delay=0.1)
    u.app.on_draft(Script("", STEPS[:2]), "写日报")
    page = u.app.pages["flows"]
    assert page.script.name == "写日报" and "AI 正在起名字" in u.texts(page.win)
    fill(boxes(u, page)[0], "我起的名字")
    u.until(lambda: not page.asking)
    assert page.script.name == "我起的名字" and page.script.about == "别的说明" and boxes(u, page)[0].get() == "我起的名字"


def test_an_unknown_step_wants_a_sentence(ui, monkeypatch):  # noqa: F811
    u = ui(model=False)
    u.app.on_draft(Script("", [STEPS[0], Act("say", "", STEPS[0].place, note=UNNAMED), Act("say", "", STEPS[0].place, note=UNNAMED)]), "")
    page = u.app.pages["flows"]
    u.until(lambda: not page.asking)
    assert UNNAMED in u.texts(page.win)
    lines = boxes(u, page)[3:]
    fill(lines[0], "点下载图标")
    u.click("保存", page.win)
    u.until(lambda: page.script is None)
    s = u.prog.engine.flows[0]
    assert [a.do for a in s.steps] == ["fill", "say", "you"] and s.steps[1].text == "点下载图标" and not s.open_questions  # what is left open is done by the user


def test_values_and_texts_can_be_changed(ui):  # noqa: F811
    today = dt.date.today()
    u = ui(model=False)
    s = Script("日报", [Act("fill", "日报 {日期}", STEPS[0].place, STEPS[0].what), Act("fill", "第一行\n第二行", STEPS[0].place, STEPS[0].what), STEPS[1]], values=[Var("日期", "date", "", "YYYY-MM-DD")])
    s = u.prog.do(u.prog.engine.flow_save, s)
    u.app.open("flows")
    page = u.app.pages["flows"]
    u.click("修改", page.win)
    assert f"当天的日期，写成 {today.isoformat()}" in u.texts(page.win)
    name = next(b for b in boxes(u, page) if b.get() == "日期")
    fill(name, "今天")
    u.click("每次问我", page.win)  # what is in the boxes is taken over before anything is drawn anew
    assert [v.name for v in page.script.values] == ["今天", "标题"] and page.script.steps[0].text == "日报 {今天}" and page.script.steps[1].text == "{标题}"
    keep = [w for w in u.all(page.win) if isinstance(w, lk.Button) and w._caption == "改成固定的"]
    u.click(keep[0])
    assert page.script.steps[0].text == f"日报 {today.isoformat()}"
    u.click([w for w in u.all(page.win) if isinstance(w, lk.Button) and w._caption == "改成固定的"][0])
    assert page.script.steps[1].text == "第一行\n第二行"
    u.click([w for w in u.all(page.win) if isinstance(w, lk.Button) and w._caption == "改"][1])
    box = next(b for b in boxes(u, page)[3:] if isinstance(b, lk.TextBox))
    assert box.box.get("1.0", "end-1c") == "第一行\n第二行"
    fill(box, "只有一行，带逗号")
    u.click("加一步", page.win)
    fill(boxes(u, page)[-1], "按回车")
    u.click("保存", page.win)
    u.until(lambda: page.script is None)
    again = u.prog.engine.flows[0]
    assert [a.text for a in again.steps] == [f"日报 {today.isoformat()}", "只有一行，带逗号", "", "按回车"] and again.values == [] and again.id == s.id and not again.open_questions


def test_an_own_shortcut_runs_by_its_phrase(ui):  # noqa: F811
    u = ui(model=False)
    u.app.open("flows")
    page = u.app.pages["flows"]
    assert "新建捷径" in u.texts(page.win) and "密码不会记" in u.texts(page.win)
    u.click("新建捷径", page.win)
    u.click("保存", page.win)
    u.until(lambda: "起个名字" in u.texts(page.win))
    name, _about, phrases, lines = boxes(u, page)
    fill(name, "开工")
    fill(phrases, "早上好")
    fill(lines, "音量调到 30%\n\n在标题里输入，{今天的事}")
    u.click("保存", page.win)
    u.until(lambda: page.script is None)
    s = u.prog.engine.flows[0]
    assert s.spoken and s.phrases == ["早上好"] and [a.text for a in s.steps] == ["音量调到 30%", "在标题里输入，{今天的事}"] and [v.name for v in s.values] == ["今天的事"]
    assert "2 句话" in u.texts(page.win) and "说“早上好”也行" in u.texts(page.win) and "还没有运行过" in u.texts(page.win)


def test_nothing_is_lost_by_accident(ui, yes, monkeypatch):  # noqa: F811
    u = ui(model=False)
    u.app.on_draft(Script("", STEPS[:2]), "第一个")
    u.app.on_draft(Script("", STEPS[1:3]), "第二个")  # while the first one is not saved yet
    page = u.app.pages["flows"]
    u.until(lambda: not page.asking)
    assert page.script.name == "第一个" and "在后面等着" in u.texts(page.win) and page.unsaved
    u.app.on_settings(__import__("dataclasses").replace(u.prog.engine.settings, theme="dark"))  # new windows
    page = u.app.pages["flows"]
    assert page.script.name == "第一个" and len(page.waiting) == 1 and not yes
    u.click("保存", page.win)
    u.until(lambda: page.script is not None and page.script.name == "第二个")
    monkeypatch.setattr(flows_page.messagebox, "askyesno", lambda *a, **kw: False)
    page.close()
    assert page.win.winfo_exists() and page.script.name == "第二个"
    monkeypatch.setattr(flows_page.messagebox, "askyesno", lambda *a, **kw: True)
    page.close()
    assert "flows" not in u.app.pages and [s.name for s in u.prog.engine.flows] == ["第一个"]


def test_running_and_deleting_from_the_list(ui, yes):  # noqa: F811
    u = ui(model=False)
    u.prog.do(u.prog.engine.flow_save, Script("写日报", STEPS[:2]))
    u.app.open("flows")
    page = u.app.pages["flows"]
    u.click("运行", page.win)
    u.until(lambda: u.prog.engine.history and u.prog.engine.history[0].state == "done")
    assert u.prog.kit.control("标题").text == "销售日报"
    u.until(lambda: "上次运行 刚刚" in u.texts(page.win))  # the list follows
    u.click("删除", page.win)
    u.until(lambda: not u.prog.engine.flows)
    assert yes == ["删除"]
    u.until(lambda: "亲手做一遍" in u.texts(page.win))


def test_a_finished_task_offers_to_be_kept(ui):  # noqa: F811
    u = ui('fill {标题} "日报"\nclick {公开}\ndone "填好了"')
    u.type("填好标题再勾上公开")
    u.until(lambda: u.app.bar.can_keep)
    assert "填好了" in u.texts()
    u.app.bar.open_menu()
    assert "把刚才的任务存成流程" in u.texts()
    u.app.bar.close_menu()
    u.app.open("history")
    assert u.button("保存为流程", u.app.pages["history"].win) is not None
    u.click(next(w for w in u.all(u.app.cards._all["reply"].win) if isinstance(w, lk.Button) and w._caption == "保存为流程"))
    page = u.until(lambda: u.app.pages.get("flows"))
    u.until(lambda: page.script is not None)
    assert page.script.name == "填好标题再勾上公开" and len(page.script.steps) == 2
