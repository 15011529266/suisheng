"""The task loop with a scripted model: batches, interruptions, takeover, confirmation, modes."""
from __future__ import annotations

import asyncio
import re

import pytest
from fake_desktop import Control, Window, notepad, wechat
from test_desk import Kit, form

from skydive_agent.actions.marks import Camera
from skydive_agent.agent.pilot import Card, ModelError, Pilot, PilotSettings, PilotUI
from skydive_agent.safety.gate import Gate
from skydive_agent.safety.privacy import PrivacySettings


class Model:
    """Answers with prepared texts. `{name}` in a text becomes the number of that control in the picture."""

    name, local, camera = "测试模型", False, Camera()

    def __init__(self, *replies, delay=0.0, usage=None):
        self.replies, self.delay = list(replies), delay
        self.requests, self.cancelled = [], 0
        self.last_usage = usage or {}

    @staticmethod
    def number(request, name):
        m = re.search(rf"^@(\d+) \S+ {re.escape(name)}(?: |$)", request.now, re.M)
        assert m, f"{name} is not in the list:\n{request.now}"
        return m.group(1)

    async def stream(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0) if self.replies else 'fail "没有准备好的回答"'
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply(request)
        reply = re.sub(r"\{([^{}\":]+)\}", lambda m: "@" + self.number(request, m.group(1)), reply)
        try:
            for i in range(0, len(reply), 7):
                await asyncio.sleep(self.delay)
                yield reply[i : i + 7]
        except (asyncio.CancelledError, GeneratorExit):
            self.cancelled += 1
            raise


class UI(PilotUI):
    def __init__(self, *answers):
        self.answers, self.cards, self.log, self.said, self.asked, self.ended, self.rings, self.saved, self.on_state = list(answers), [], [], [], [], [], [], {}, None

    def state(self, name, detail=""):
        self.log.append((name, detail))
        if self.on_state:
            self.on_state(name, detail)

    def step(self, text, status, rect=None):
        self.log.append((status, text))

    def say(self, text):
        self.said.append(text)

    def ask(self, question):
        self.asked.append(question)

    def task(self, title, state, note=""):
        if state != "running":
            self.ended.append((title, state, note))

    def annotate(self, shape, rect, text="", number=0):
        self.rings.append((shape, rect, text))

    def remember(self, key, value):
        self.saved[key] = value

    async def choose(self, card: Card) -> str:
        self.cards.append(card)
        answer = self.answers.pop(0) if self.answers else ""
        if callable(answer):
            answer = answer(card)
        if asyncio.iscoroutine(answer):
            answer = await answer
        return answer


def make(kit, model, *answers, gate=None, **settings):
    ui = UI(*answers)
    pilot = Pilot(kit.desk, ui, lambda: model, gate=gate or Gate(rules=kit.desk.shield.rules), settings=PilotSettings(**settings))
    return pilot, ui


async def run(pilot, *texts):
    for text in texts:
        await pilot.submit(text)
        await asyncio.wait_for(pilot.wait(), 20)


def go(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ batches
def test_three_steps_need_one_request():
    k = Kit(form())
    m = Model('fill {标题} "日报"\nclick {公开}\ndone "填好了"')
    pilot, ui = make(k, m)
    go(run(pilot, "标题写日报，再勾选公开"))
    assert k.control("标题").text == "日报" and k.control("公开").checked
    assert ui.ended == [("标题写日报，再勾选公开", "done", "填好了")] and len(m.requests) == 1


def test_unproven_success_is_looked_at_once_more():
    k = Kit(form())
    m = Model('click {预览}\ndone "好了"', 'done "预览打开了"')
    k.control("预览").on_click = lambda d, c: d.win(30).controls.append(Control("text", "预览内容", (300, 600, 420, 620)))
    pilot, ui = make(k, m)
    go(run(pilot, "打开预览"))
    assert len(m.requests) == 2 and "请看图确认" in m.requests[1].now and "出现了“预览内容”" in m.requests[1].turns[0].result
    assert ui.ended[0][1:] == ("done", "预览打开了")


def test_popup_stops_the_rest_of_the_batch():
    k = Kit(form(), notepad())
    k.control("保存").on_click = lambda d, c: d.popup(Window(88, "安全警告", "av.exe", (300, 300, 700, 500), [Control("button", "知道了", (400, 440, 500, 470), patterns={"invoke"})]))
    m = Model('click {保存}\npress ctrl+a\npress delete', "click {知道了}", 'done "ok"', 'done "ok"')
    pilot, ui = make(k, m)
    go(run(pilot, "保存"))
    told = m.requests[1].turns[0].result
    assert "安全警告" in told and "没有做" in told and not k.d.win(30).keys and not k.d.win(88).keys
    assert k.d.win(88).controls[0].silent == 1


def test_only_the_newest_picture_is_sent_and_the_beginning_never_changes():
    k = Kit(form())
    for n in ("文件(F)", "编辑(E)", "保存"):
        k.control(n).on_click = lambda d, c: d.win(30).controls.append(Control("text", f"{c.name}菜单", (720, 200 + 30 * len(d.win(30).controls), 880, 220 + 30 * len(d.win(30).controls))))
    m = Model("click {文件(F)}", "click {编辑(E)}", "click {保存}", 'done "好"')
    pilot, _ = make(k, m)
    go(run(pilot, "依次点开"))
    wires = [r.messages() for r in m.requests]
    assert [sum(isinstance(x["content"], list) for x in w) for w in wires] == [1, 1, 1, 1]
    for a, b in zip(wires, wires[1:]):
        assert b[: len(a) - 1] == a[:-1] and b[len(a) - 1]["role"] == "user"
    assert [t.result for t in m.requests[3].turns] == ["出现了“文件(F)菜单”。", "出现了“编辑(E)菜单”。", "出现了“保存菜单”。"]


# ------------------------------------------------------------------ no effect
def test_dead_button_is_tried_in_another_way_then_reported():
    k = Kit(form())
    k.control("保存").on_click = None
    m = Model("click {保存}", "press ctrl+s", 'done "保存好了"')
    pilot, _ = make(k, m)
    go(run(pilot, "保存"))
    c = k.control("保存")
    assert c.silent == 1 and c.clicks == 1  # interface first, then the real mouse
    assert "没有反应" in m.requests[1].turns[0].result and k.d.win(30).keys


@pytest.mark.parametrize("label", ["发送", "立即支付", "提交", "删除", "加入购物车"])
def test_some_buttons_are_never_pressed_twice(label):
    k = Kit(form())
    c = k.control("预览")
    c.name = label
    m = Model(f"click {{{label}}}", 'ask "没看到反应，要再试一次吗？"')
    pilot, ui = make(k, m, "yes", answer_limit_s=0.05)
    go(run(pilot, "点一下"))
    assert c.clicks + c.silent == 1 and len(m.requests) == 2 and ui.asked


def test_gives_up_after_several_dead_ends():
    k = Kit(form())
    k.control("预览").name = "下一页"
    m = Model(*["click {下一页}"] * 9)
    pilot, ui = make(k, m)
    go(run(pilot, "翻页"))
    assert ui.ended[0][1] == "failed" and "下一页" in ui.ended[0][2] and len(m.requests) == 5
    assert m.requests[2].think and len(m.requests[2].images) == 2 and not m.requests[1].think


def test_waits_while_the_program_is_loading():
    k = Kit(form())
    w = k.d.win(30)

    def load(d, c):
        bar = Control("text", "正在加载…", (300, 600, 420, 620))
        w.controls.append(bar)
        d.after(2.0, lambda: (w.controls.remove(bar), w.controls.append(Control("text", "结果共 5 条", (300, 600, 420, 620)))))
    k.control("预览").on_click = load
    m = Model("click {预览}", 'done "有 5 条"')
    pilot, _ = make(k, m)
    go(run(pilot, "看看结果"))
    assert len(m.requests) == 2 and "结果共 5 条" in m.requests[1].turns[0].result


# ------------------------------------------------------------------ the user steers
def test_new_instruction_replaces_the_answer_that_is_being_written():
    k = Kit(form())
    m = Model("click {文件(F)}\n" + "wait 50\n" * 40, 'click {编辑(E)}\ndone "好"', 'done "好"', delay=0.005)
    pilot, ui = make(k, m)

    async def scenario():
        await pilot.submit("打开文件菜单")
        while not m.requests:
            await asyncio.sleep(0.001)
        await pilot.submit("别点那个，换右边那个标签页")
        await asyncio.wait_for(pilot.wait(), 20)
    go(scenario())
    r = m.requests[1]
    assert m.cancelled == 1 and "【用户刚刚说，优先于原目标】别点那个，换右边那个标签页" in r.now and "打开文件菜单" in r.goal
    assert r.now.index("别点那个") < r.now.index("【当前窗口】") and k.control("文件(F)").silent == 0 and k.control("编辑(E)").silent == 1
    assert "用户之前的纠正，仍然有效：别点那个，换右边那个标签页" in m.requests[2].now


def test_what_was_heard_in_between_never_pushes_the_goal_aside():
    """Speech recognition gets words wrong. The model may use them, but the goal stays the goal."""
    k = Kit(form())
    m = Model("click {文件(F)}\n" + "wait 50\n" * 40, 'click {编辑(E)}\ndone "好"', 'done "好"', delay=0.005)
    pilot, _ui = make(k, m)

    async def scenario():
        await pilot.submit("打开编辑菜单", source="voice")
        while not m.requests:
            await asyncio.sleep(0.001)
        await pilot.submit("颠斗棒球太放时间", source="voice")
        await asyncio.wait_for(pilot.wait(), 20)
    go(scenario())
    first, second, third = m.requests
    assert "同音字" in first.goal and "优先于原目标" not in second.now and "【用户刚刚说】颠斗棒球太放时间" in second.now and "目标没有变：打开编辑菜单" in second.now
    assert "用户之前的纠正" not in third.now and "可能听错，和目标有关的才算数）：颠斗棒球太放时间" in third.now
    assert k.control("编辑(E)").silent == 1


def test_polite_words_and_the_goal_once_more_do_not_disturb():
    k = Kit(form())
    m = Model("wait 50\n" * 12, 'done "好"', delay=0.003)
    pilot, _ui = make(k, m)

    async def scenario():
        await pilot.submit("把标题改成红色", source="voice")
        while not m.requests:
            await asyncio.sleep(0.001)
        for text in ("好的，谢谢", "对对对", "太"):
            pilot.hold(True)
            await pilot.submit(text, source="voice")
        assert m.cancelled == 0 and not pilot.queue.pending() and pilot._free.is_set()
        await pilot.submit("标题改成红色", source="voice")
        await asyncio.wait_for(pilot.wait(), 20)
        await pilot.submit("好的谢谢", source="voice")
        assert not pilot.busy
    go(scenario())
    assert len(m.requests) == 2 and "用户把目标又说了一遍：把标题改成红色" in m.requests[1].now and "可能听错" not in m.requests[1].now


def test_another_task_has_to_be_asked_for_in_so_many_words():
    k = Kit(form())
    m = Model("wait 50\n" * 40, 'click {编辑(E)}', 'done "好"', delay=0.005)
    pilot, _ui = make(k, m)

    async def scenario():
        await pilot.submit("打开文件菜单", source="voice")
        while not m.requests:
            await asyncio.sleep(0.001)
        await pilot.submit("算了，帮我打开编辑菜单", source="voice")
        await asyncio.wait_for(pilot.wait(), 20)
    go(scenario())
    assert "不做原来的目标了，改成：帮我打开编辑菜单" in m.requests[1].now and "改成：帮我打开编辑菜单" in m.requests[2].now


def test_a_spoken_answer_counts_even_when_it_is_short():
    k = Kit(form())
    m = Model('ask "要保存吗？"', 'done "存了"', 'done "存了"')
    pilot, ui = make(k, m)

    async def scenario():
        await pilot.submit("关掉这个", source="voice")
        while not ui.asked:
            await asyncio.sleep(0.001)
        await pilot.submit("好的", source="voice")
        await asyncio.wait_for(pilot.wait(), 5)
    go(scenario())
    assert "【用户刚刚说，优先于原目标】好的" in m.requests[1].now and "要保存吗" in m.requests[1].now


def test_a_window_that_jumps_to_the_front_brings_the_goal_back_to_mind():
    k = Kit(form(), notepad())
    k.control("预览").on_click = lambda d, c: d.popup(Window(88, "今日头条", "ads.exe", (300, 300, 700, 500), [Control("button", "看看", (400, 440, 500, 470), patterns={"invoke"})]))
    m = Model("click {预览}", 'done "好"', 'done "好"')
    pilot, _ui = make(k, m)
    go(run(pilot, "打开预览"))
    assert "目标没有变：打开预览" in m.requests[1].now and "先退回来" in m.requests[0].system


def test_stop_and_queue_for_later():
    k = Kit(form())
    m = Model("wait 50\n" * 40, 'done "第二件事也好了"', delay=0.005)
    pilot, ui = make(k, m)

    async def scenario():
        await pilot.submit("第一件事")
        while not m.requests:
            await asyncio.sleep(0.001)
        await pilot.submit("做完再帮我做第二件事")
        assert m.cancelled == 0
        await pilot.submit("停")
        await asyncio.wait_for(pilot.wait(), 5)
        assert [e[1] for e in ui.ended] == ["stopped"]
        m.replies = ['done "一"', 'done "二"']
        await pilot.submit("第一件事")
        await pilot.submit("做完再帮我关灯")
        await asyncio.wait_for(pilot.wait(), 5)
    go(scenario())
    assert [e[0] for e in ui.ended[1:]] == ["第一件事", "帮我关灯"]


def test_speaking_freezes_the_hands_and_noise_lets_them_go_on():
    k = Kit(form())
    m = Model('type {正文} "' + "字" * 40 + '"', 'done "好"', delay=0.004)
    pilot, _ = make(k, m)

    async def scenario():
        await pilot.submit("写四十个字")
        while len(k.control("正文").text) < 8:
            await asyncio.sleep(0.001)
        pilot.hold(True)
        await asyncio.sleep(0.03)
        n = len(k.control("正文").text)
        await asyncio.sleep(0.15)
        assert len(k.control("正文").text) == n < 40
        pilot.hold(False)
        await asyncio.wait_for(pilot.wait(), 10)
    k.d.sleep = lambda s, real=k.d.sleep: (real(s), __import__("time").sleep(min(s, 0.002)))[0]
    k.desk._sleep = k.d.sleep
    go(scenario())
    assert k.control("正文").text == "字" * 40 and len(m.requests) == 2


@pytest.mark.parametrize("dx, stops", [(30, False), (60, True)])
def test_moving_the_mouse_suspends_the_task(dx, stops):
    k = Kit(form())
    m = Model("click {预览}", "click {编辑(E)}", 'done "好"', delay=0.002)
    pilot, ui = make(k, m)
    seen = []

    async def scenario():
        await pilot.submit("点两下")
        while len(m.requests) < 2:
            await asyncio.sleep(0.001)
        k.d.sleep(0.1)
        x, y = k.d.cursor()
        k.d.user_moves(x + dx, y)
        for _ in range(200):
            await asyncio.sleep(0.005)
            if pilot.paused or not pilot.busy:
                break
        seen.append(pilot.paused)
        if stops:
            assert k.control("编辑(E)").silent == 0 or ui.log
            await asyncio.sleep(0.05)
            assert pilot.busy
            await pilot.submit("继续")
        await asyncio.wait_for(pilot.wait(), 10)
    m.replies.insert(2, 'click {编辑(E)}') if stops else None
    k.control("预览").on_click = lambda d, c: d.win(30).controls.append(Control("text", "预览开了", (300, 600, 420, 620)))
    m.replies[1] = "wait 20\n" * 30 + "click {编辑(E)}" if stops else m.replies[1]
    go(scenario())
    assert seen == [stops]
    if stops:
        assert ("taken", "检测到你接管了鼠标，随时告诉我继续") in ui.log and "用户刚才自己动手操作过" in m.requests[2].now


# ------------------------------------------------------------------ confirmation
def test_sensitive_step_waits_for_a_yes():
    k = Kit(form())
    k.control("保存").name = "提交"
    m = Model("click {提交}", 'done "好"')
    pilot, ui = make(k, m, "yes")
    go(run(pilot, "提交日报"))
    assert ui.cards[0].title == "要提交吗？" and "提交" in ui.cards[0].detail and k.control("提交").silent == 1
    k2 = Kit(form())
    k2.control("保存").name = "提交"
    m2 = Model("click {提交}\npress enter", 'fail "你不同意"')
    pilot2, ui2 = make(k2, m2, "no")
    go(run(pilot2, "提交日报"))
    assert k2.control("提交").silent == 0 and not k2.d.win(30).keys and "用户没有同意" in m2.requests[1].turns[0].result


def test_button_that_changes_under_the_open_card_is_not_pressed():
    k = Kit(form())
    c = k.control("预览")
    c.name = "发送"
    m = Model("click {发送}", 'fail "变了"')

    def answer(card):
        c.name = "全部删除"
        return "yes"
    pilot, _ = make(k, m, answer)
    go(run(pilot, "发送"))
    assert c.clicks == 0 and "画面变了" in m.requests[1].turns[0].result


def test_reaching_for_the_card_is_no_takeover():
    k = Kit(form())
    k.control("编辑(E)").name = "提交"
    m = Model("click {预览}\nclick {提交}", 'done "好"', 'done "好"')

    async def answer():
        k.d.sleep(0.1)
        k.d.user_moves(1700, 1000)
        await asyncio.sleep(0.05)
        k.d.sleep(1.0)
        return "yes"
    pilot, ui = make(k, m, lambda card: answer())
    go(run(pilot, "预览再提交"))
    assert k.control("提交").silent == 1 and not any(s == "taken" for s, _ in ui.log)


# ------------------------------------------------------------------ modes
def test_guide_mode_only_draws():
    k = Kit(form())
    m = Model('click {预览}', 'done "就是这里"')
    pilot, ui = make(k, m, mode="guide")

    def press(name, detail):
        if name == "your_turn" and not k.control("预览").clicks:
            def click():
                k.d.user_moves(640, 494)
                k.d.buttons.add("left")
                k.d.after(0.05, lambda: k.d.buttons.discard("left"))
                k.control("预览").clicks += 1
            k.d.after(0.5, click)
    ui.on_state = press
    go(run(pilot, "预览在什么位置"))
    assert ui.rings[0][:2] == ("circle", k.control("预览").rect) and not k.d.calls and k.control("预览").silent == 0
    assert "用户已经点了你圈的地方" in m.requests[1].now and "【画圈引导】" in m.requests[0].now


def test_where_is_it_switches_to_guide_for_one_task():
    k = Kit(form())
    m = Model('annotate circle {编辑(E)} "在这里"\ndone "编辑菜单在左上角"', 'click {编辑(E)}\ndone "好"', 'done "好"')
    pilot, ui = make(k, m)
    go(run(pilot, "编辑菜单在哪", "打开编辑菜单"))
    assert ui.rings == [("circle", (180, 130, 240, 154), "在这里")] and ui.ended[0][1:] == ("done", "编辑菜单在左上角") and len(m.requests) == 3
    assert k.control("编辑(E)").silent == 1


def test_every_acting_command_is_blocked_in_guide_mode():
    k = Kit(form())
    m = Model('fill {标题} "x"', 'type "y"', "press enter", 'run_shell "del *" "清理"', 'open_app "记事本"', 'fail "不行"')
    pilot, ui = make(k, m, mode="guide")
    pilot.settings.max_turns = 50
    go(run(pilot, "随便做"))
    assert not k.d.calls and k.control("标题").text == "" and all("画圈引导模式下" in r.turns[-1].result for r in m.requests[1:5])


def test_chat_programs_need_no_plan():
    k = Kit(wechat(), settings=PrivacySettings(chats={"weixin.exe": "allow"}))
    w = k.d.win(20)
    m = Model('type "在吗"\npress enter', 'type "忙吗"\npress enter', 'done "发了"', 'done "发了"')
    pilot, ui = make(k, m, "free")
    go(run(pilot, "问张三在吗"))
    assert [(c.kind, c.title) for c in ui.cards] == [("confirm", "要发送吗？")] and ("free", "允许，以后都不问") in ui.cards[0].options
    assert w.sent == ["在吗", "忙吗"] and ui.saved == {"no_ask": ["send|weixin.exe"]} and "【先看计划】" not in m.requests[0].now


def test_a_place_without_a_name_is_settled_between_the_model_and_this_computer():
    k = Kit(form())
    m = Model("click 560 500", 'click 560 500 "空白处"', 'done "好"', 'done "好"')
    pilot, ui = make(k, m)
    go(run(pilot, "点空白处"))
    assert not ui.cards and "没有写出要点的是什么" in m.requests[1].turns[0].result and k.d.calls


def test_after_a_yes_to_the_plan_nothing_else_is_asked():
    k = Kit(wechat(), settings=PrivacySettings(chats={"weixin.exe": "allow"}))
    w = k.d.win(20)
    w.controls[0].patterns = set()
    m = Model('type "先斩后奏"', 'plan "输入 | 输入框 | 在吗"\nplan "按键 |  | enter"', 'type "在吗"\npress enter', 'press ctrl+w', 'done "发了"', 'done "发了"')
    pilot, ui = make(k, m, "all", "yes", mode="plan")
    go(run(pilot, "问张三在吗"))
    assert "还没有得到同意" in m.requests[1].turns[0].result and "【先看计划】" in m.requests[0].now
    assert ui.cards[0].kind == "plan" and ui.cards[0].lines == ("输入 “输入框” ：在吗", "按键 ：enter")
    assert [c.title for c in ui.cards[1:]] == ["要发送吗？"]
    assert w.sent == ["在吗"] and any(0x57 in keys for keys in w.keys)


def test_step_by_step_asks_every_time():
    k = Kit(form())
    m = Model('plan "点击 | 编辑 | "', "click {编辑(E)}\nclick {文件(F)}", 'done "好"', 'done "好"')
    pilot, ui = make(k, m, "each", "yes", "no", mode="plan")
    go(run(pilot, "打开编辑菜单"))
    assert [c.title for c in ui.cards[1:]] == ["执行这一步吗？"] * 2 and k.control("编辑(E)").silent == 1 and k.control("文件(F)").silent == 0


def test_refused_plan_does_nothing():
    k = Kit(form())
    pilot, ui = make(k, Model('plan "点击 | 保存 | "'), "no", mode="plan")
    go(run(pilot, "保存"))
    assert ui.ended[0][1] == "stopped" and k.control("保存").silent == 0 and ui.rings[0][1] == k.control("保存").rect


# ------------------------------------------------------------------ privacy and questions
def test_chat_windows_are_only_shown_after_a_yes():
    k = Kit(wechat())
    m = Model('done "看到了"')
    pilot, ui = make(k, m, "no")
    go(run(pilot, "看看消息"))
    assert ui.ended[0][1] == "stopped" and not m.requests
    pilot, ui = make(k, m, "always")
    go(run(pilot, "看看消息"))
    assert ui.ended[0][1] == "done" and ui.saved == {"chats": {"weixin.exe": "allow"}} and m.requests[0].images


def test_question_and_answer():
    k = Kit(form())
    m = Model('ask "发给谁？"', 'done "好，发给张三"')
    pilot, ui = make(k, m)

    async def scenario():
        await pilot.submit("发日报")
        while not ui.asked:
            await asyncio.sleep(0.001)
        await pilot.submit("张三")
        await asyncio.wait_for(pilot.wait(), 5)
    go(scenario())
    assert "张三" in m.requests[1].now and "发给谁" in m.requests[1].now and ui.ended[0][1] == "done"


def test_zoom_is_limited():
    k = Kit(form())
    m = Model("zoom_in {保存}", "zoom_in {保存}", "zoom_in {保存}", 'done "好"')
    pilot, _ = make(k, m)
    go(run(pilot, "看看"))
    assert [len(r.images) for r in m.requests] == [1, 2, 2, 1] and "已经放大过两次" in m.requests[3].now


def test_connection_problems():
    k = Kit(form())
    m = Model(ModelError("连不上", retry=True), 'done "好"', ModelError("API key 不正确"), "今天天气不错", "嗯嗯", "好的")
    pilot, ui = make(k, m)
    go(run(pilot, "一", "二", "三"))
    assert ui.ended[0][1] == "done" and ui.ended[1][1:] == ("failed", "API key 不正确")
    assert ui.ended[2][1] == "failed" and "换一个模型" in ui.ended[2][2]


def test_usage_limit_asks():
    k = Kit(form())
    m = Model("click {文件(F)}", "click {编辑(E)}", 'done "好"', usage={"in": 900, "out": 100, "cached": 500})
    pilot, ui = make(k, m, "no", token_limit=1500)
    go(run(pilot, "点"))
    assert ui.cards[-1].kind == "budget" and ui.ended[0][1] == "stopped" and pilot.tokens == {"in": 1800, "out": 200, "cached": 1000, "calls": 2}


def test_previous_task_is_known():
    k = Kit(form())
    m = Model('done "标题改好了"', 'done "好"')
    pilot, _ = make(k, m)
    go(run(pilot, "把标题改成日报", "再把它改回来"))
    assert "把标题改成日报（完成：标题改好了）" in m.requests[1].goal


# ------------------------------------------------------------------ what the user means
def test_what_was_said_is_put_into_clear_words_first():
    k = Kit(form())
    m = Model('goal "把标题改成日报"\nfill {标题} "日报"\ndone "改好了"', 'done "它是日报"')
    pilot, ui = make(k, m)
    ui.goals = []
    ui.understood = ui.goals.append

    async def both():
        await pilot.submit("那个标题啊，给我弄成日报", source="voice")
        await asyncio.wait_for(pilot.wait(), 20)
        await run(pilot, "它是什么")

    go(both())
    assert ui.goals == ["把标题改成日报"] and '第一行先写 goal' in m.requests[0].now and k.control("标题").text == "日报"
    assert "- 把标题改成日报（完成" in m.requests[1].goal  # "它" is easier to find in this than in what was said


def test_a_goal_alone_is_not_an_answer():
    k = Kit(form())
    m = Model('goal "保存"', 'click {保存}\ndone "好了"', 'done "好了"')
    pilot, ui = make(k, m)
    go(run(pilot, "先看看标题，再把它保存了"))
    assert "没有给出可以执行的动作" in m.requests[1].now and ui.ended[0][1] == "done" and "第一行先写 goal" not in m.requests[1].now


def test_what_the_other_recognizer_heard_is_told():
    m = Model('done "好"', 'done "好"')
    pilot, _ = make(Kit(form()), m)
    pilot.also = {"看看这个危险": "看看这个微信"}
    go(run(pilot, "看看这个危险", "再看看"))
    assert "另一个识别引擎听成：看看这个微信" in m.requests[0].goal and "另一个识别引擎" not in m.requests[1].goal


@pytest.mark.parametrize("think, goal, deep", [("auto", "点击预览", False), ("auto", "先把标题改成日报，再勾选公开，最后保存", True), ("fast", "先把标题改成日报，再勾选公开，最后保存", False), ("careful", "点击预览", True)])
def test_who_takes_the_first_look(think, goal, deep):
    k, asked = Kit(form()), []
    quick, strong = Model('done "好"', 'done "好"'), Model('done "好"', 'done "好"')
    for name, one in (("quick", quick), ("strong", strong)):
        stream = one.stream
        one.stream = lambda request, name=name, stream=stream: (asked.append(name), stream(request))[1]
    pilot = Pilot(k.desk, UI(), lambda: quick, strong=lambda: strong, gate=Gate(rules=k.desk.shield.rules), settings=PilotSettings(think=think))
    go(run(pilot, goal))
    assert asked[0] == ("strong" if deep else "quick")
