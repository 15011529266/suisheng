"""A cloud model and a local model sharing the work: plans, handing over, private windows, and a cloud that is gone."""
from __future__ import annotations

import pytest
from fake_desktop import Control, notepad, wechat
from test_desk import Kit, form
from test_pilot import UI, Model, go, run

from skydive_agent.agent.pilot import ModelError, Pilot, PilotSettings
from skydive_agent.llm.router import Crew, simple
from skydive_agent.safety.apps import AppRules
from skydive_agent.safety.gate import Gate


class Cloud(Model):
    name = "云端模型"


class Local(Model):
    name, local = "本地模型", True


def team(kit, cloud, local, *answers, ms=400.0, **settings):
    ui = UI(*answers)
    crew = Crew(cloud, cloud, local, {local.name: ms})
    return Pilot(kit.desk, ui, lambda: cloud, gate=Gate(rules=kit.desk.shield.rules), settings=PilotSettings(**settings), crew=lambda: crew), ui, crew


def seen(model):
    """Everything this model was ever sent, as text."""
    return "\n".join(f"{r.system}\n{r.goal}\n{r.turns}\n{r.now}" for r in model.requests)


def shows(k, button, name, **kw):
    k.control(button).on_click = lambda d, c: d.win(30).controls.append(Control("button", name, (300, 600, 420, 620), patterns={"invoke"}, **kw))


@pytest.mark.parametrize("goal, yes", [("点一下保存", True), ("把标题改成日报", True), ("打开设置里的蓝牙", True), ("整理下载文件夹", False), ("先打开文件，然后点保存", False), ("把每张图片都改名", False), ("写一封请假邮件", False),
                                       ("把这一列的数字加起来填到最下面那个空白的格子里面去好吗谢谢", False)])
def test_what_counts_as_simple(goal, yes):
    assert simple(goal) is yes


def test_a_simple_task_never_reaches_the_cloud():
    k, cloud, local = Kit(form()), Cloud(), Local('click {公开}\ndone "勾上了"')
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "勾选公开"))
    assert k.control("公开").checked and not cloud.requests and ui.ended[0][1:] == ("done", "勾上了")
    assert pilot.tokens["calls"] == 0 and pilot.tokens["local"] == 1


def test_the_plan_of_the_cloud_is_carried_out_without_asking_again():
    k = Kit(form())
    done = []

    def export(d, c):
        done.append("导出")
        d.win(30).controls.append(Control("text", "导出完成", (300, 640, 420, 660)))

    shows(k, "预览", "导出", on_click=export)
    cloud = Cloud('click {预览}\nnext "点击 | 导出 | "\nnext "填写 | 标题 | 日报"\nnext "完成 |  | 导出好了"', 'done "导出好了"')
    local = Local()
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "打开预览，然后导出，再把标题写成日报"))
    assert done == ["导出"] and k.control("标题").text == "日报" and not local.requests
    assert ui.ended[0][1:] == ("done", "导出好了") and len(cloud.requests) <= 2  # the second only when an effect could not be proven


def test_the_local_model_finds_what_the_name_alone_does_not_tell():
    k = Kit(form())
    cloud = Cloud('click {公开}\nnext "点击 | 存盘的那个按钮 | "\nnext "完成 |  | 好了"', 'done "好了"')
    local = Local(lambda r: "click {保存}")
    k.control("保存").on_click = lambda d, c: d.win(30).controls.append(Control("text", "已保存", (300, 600, 420, 620)))
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "先勾选公开，然后存盘"))
    assert len(local.requests) == 1 and "现在只做这一步" in local.requests[0].now and "存盘的那个按钮" in local.requests[0].now
    assert k.control("保存").clicks + k.control("保存").silent == 1 and ui.ended[0][1] == "done"
    assert "next" in cloud.requests[0].system and "next" not in local.requests[0].system


def test_when_the_local_model_fails_the_cloud_takes_over():
    k = Kit(form())
    cloud, local = Cloud('click {公开}\ndone "好了"'), Local('fail "找不到"')
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "勾选公开"))
    assert len(local.requests) == 1 and len(cloud.requests) == 1 and ui.ended[0][1] == "done"


def test_a_plan_that_no_longer_fits_goes_back_to_the_cloud():
    k = Kit(form())
    cloud = Cloud('click {公开}\nnext "点击 | 不存在的按钮 | "', lambda r: 'done "停"' if "不存在的按钮" in r.now + repr(r.turns) else 'fail "?"')
    local = Local('fail "没有这个按钮"')
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "先勾选公开，然后点那个按钮"))
    assert ui.ended[0][1:] == ("done", "停") and "助手没有做成" in cloud.requests[1].now


def test_a_slow_local_model_is_left_out():
    k, cloud, local = Kit(form()), Cloud('click {公开}\ndone "好了"'), Local()
    pilot, ui, crew = team(k, cloud, local, ms=9000)
    go(run(pilot, "勾选公开"))
    assert not crew.quick and not local.requests and ui.ended[0][1] == "done"
    assert not Crew(cloud, cloud, local, {}).quick and not Crew(cloud, cloud, local, {"本地模型": -1}).quick


def test_a_private_window_is_only_shown_to_the_local_model():
    k = Kit(form(), rules=AppRules(blocked=["日报系统"]))
    k.control("保存").on_click = lambda d, c: d.win(30).controls.append(Control("text", "余额 88888 元", (300, 600, 420, 620)))
    cloud, local = Cloud(), Local('note "余额是 88888"\nclick {保存}', 'done "余额是 88888"')
    pilot, ui, _ = team(k, cloud, local, ms=9000)  # slow, but nobody else may look
    go(run(pilot, "先看看余额，然后告诉我"))
    assert not cloud.requests and len(local.requests) == 2 and not ui.cards and ui.ended[0][2] == "余额是 88888"
    assert "88888" not in "".join(pilot.past)


def test_the_cloud_never_reads_what_happened_in_a_private_window():
    k = Kit(form(), notepad(), rules=AppRules(blocked=["记事本"]))

    def to_notepad(d, c):
        d.activate(10)

    k.control("预览").on_click = to_notepad
    seen_by_local = []

    def answer(r):
        seen_by_local.append(r.now)
        k.d.activate(30)
        return 'note "暗号 蓝色大象"\nsay "记下了"'

    cloud = Cloud("click {预览}", 'done "好"', 'done "好"')
    local = Local(answer, 'done "好"', 'done "好"')
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "先看看记事本里写了什么，然后回到表单"))
    assert seen_by_local and "蓝色大象" not in seen(cloud) and "蓝色大象" in repr(pilot._talk.secrets)


def test_a_chat_window_can_be_kept_for_the_local_model():
    k = Kit(wechat())
    cloud, local = Cloud(), Local('done "他说好的"')
    pilot, ui, _ = team(k, cloud, local, "local", ms=9000)
    go(run(pilot, "先看看他说了什么，然后告诉我"))
    assert [i for i, _ in ui.cards[0].options] == ["task", "always", "local", "no"] and not cloud.requests and ui.ended[0][1] == "done"


def test_without_a_connection_simple_things_go_on_here():
    k = Kit(form())
    cloud, local = Cloud(ModelError("连不上")), Local('click {公开}\ndone "好了"')
    pilot, ui, _ = team(k, cloud, local, ms=9000)
    go(run(pilot, "勾选公开"))
    assert ui.ended[0][1] == "done" and k.control("公开").checked and not ui.cards


def test_without_a_connection_a_long_task_asks_first():
    k = Kit(form())
    cloud, local = Cloud(ModelError("连不上云端模型"), ModelError("连不上云端模型")), Local('click {公开}\ndone "好了"')
    pilot, ui, _ = team(k, cloud, local, "again", "local")
    go(run(pilot, "先勾选公开，然后告诉我"))
    assert len(ui.cards) == 2 and "连不上" in ui.cards[0].detail and len(cloud.requests) == 2 and ui.ended[0][1] == "done"
    k = Kit(form())
    pilot, ui, _ = team(k, Cloud(ModelError("连不上云端模型")), Local(), "no")
    go(run(pilot, "先勾选公开，然后告诉我"))
    assert ui.ended[0][1:] == ("failed", "连不上云端模型")


def test_a_local_model_that_is_gone_is_replaced():
    k = Kit(form())
    cloud, local = Cloud('click {公开}\ndone "好了"'), Local(ModelError("Ollama 没有运行"))
    pilot, ui, _ = team(k, cloud, local)
    go(run(pilot, "勾选公开"))
    assert ui.ended[0][1] == "done" and len(cloud.requests) == 1


def test_an_approved_plan_runs_without_more_questions_to_the_cloud():
    k = Kit(form())
    cloud = Cloud('plan "填写 | 标题 | 日报"\nplan "点击 | 公开 | "\nplan "完成 |  | 好了"', 'done "好了"')
    pilot, ui, _ = team(k, cloud, Local(), "all", mode="plan")
    go(run(pilot, "先把标题写成日报，然后勾选公开"))
    assert k.control("标题").text == "日报" and k.control("公开").checked and ui.ended[0][1] == "done" and len(cloud.requests) <= 2


def test_sensitive_steps_of_a_plan_still_ask():
    k = Kit(form())
    k.d.win(30).controls.append(Control("button", "删除", (300, 640, 420, 660), patterns={"invoke"}))
    cloud = Cloud('click {公开}\nnext "点击 | 删除 | "', 'fail "用户不同意"')
    pilot, ui, _ = team(k, cloud, Local(), "no")
    go(run(pilot, "先勾选公开，然后删除"))
    assert ui.cards[0].kind == "confirm" and not k.control("删除").clicks and not k.control("删除").silent


# ------------------------------------------------------------------ in the engine: which models are made, and how good the helper is
def program(tmp_path, monkeypatch, *, use="both", tested="", speed=0.0, right=True):
    import skydive_agent.app.engine as engine_module
    from skydive_agent.app.settings import Settings, VendorChoice
    from skydive_agent.llm.check import BUTTON, SPOT
    from test_app import Program

    s = Settings(use=use)
    s.vendors["ollama"] = VendorChoice(model="qwen3-vl:4b-instruct", tested={"qwen3-vl:4b-instruct": tested} if tested else {})
    made = {}

    def create(chosen, strong=False, shield=None, account=None):
        x, y = SPOT[0] / 1.2, SPOT[1] / 0.64
        answer = f'click @{BUTTON if right else 4}\nclick {x:.0f} {y:.0f} "五角星"'
        m = Local(answer, answer, delay=speed) if chosen.vendor == "ollama" else Cloud('click {公开}\nnext "点击 | 预览 | "\nnext "完成 |  | 好了"', 'done "好了"')
        m.model, m.name, m.shield, m.last_ttft_ms = chosen.model, f"{m.name} {chosen.model}", shield, 5.0
        m.camera = type(m.camera)(normalized=True)

        async def nothing(): ...

        m.aclose = m.warm_up = nothing
        made.setdefault(chosen.vendor, m)
        return made[chosen.vendor]

    p = Program(tmp_path, monkeypatch, settings=s)
    monkeypatch.setattr(engine_module, "create_model", create)
    p.do(p.engine._make_models)
    p.do(p.engine._warm_model)
    return p, made


def test_the_engine_tests_the_helper_once_and_remembers_it(tmp_path, monkeypatch):
    p, made = program(tmp_path, monkeypatch)
    e = p.engine
    try:
        ms = float(e.settings.vendors["ollama"].tested["qwen3-vl:4b-instruct"])
        assert ms >= 0 and e._crew.helper is made["ollama"] and len(made["ollama"].requests) == 1 and "本地模型一次约" in e.team_note()
        assert e.store.load().vendors["ollama"].tested == e.settings.vendors["ollama"].tested
        p.do(e._warm_model)
        assert len(made["ollama"].requests) == 1
    finally:
        e.close()


def test_a_helper_that_picks_the_wrong_number_only_gets_private_windows(tmp_path, monkeypatch):
    p, made = program(tmp_path, monkeypatch, right=False)
    try:
        assert p.engine.settings.vendors["ollama"].tested == {"qwen3-vl:4b-instruct": "-1"} and not p.engine._crew.quick and "没有通过" in p.engine.team_note()
    finally:
        p.engine.close()


@pytest.mark.parametrize("use, main, helper", [("both", "qwen", "ollama"), ("cloud", "qwen", None), ("local", "ollama", None)])
def test_the_choice_in_the_settings(tmp_path, monkeypatch, use, main, helper):
    p, made = program(tmp_path, monkeypatch, use=use, tested="700")
    try:
        crew = p.engine._crew
        assert crew.main is made[main] and crew.helper is (made[helper] if helper else None)
        if helper:
            assert crew.ms[crew.helper.name] == 700 and not made["ollama"].requests
    finally:
        p.engine.close()
