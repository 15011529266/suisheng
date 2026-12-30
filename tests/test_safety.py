"""Steering queue, confirmation gate, app rules and the privacy shield."""
from __future__ import annotations

import io
import threading

import numpy as np
import pytest
from PIL import Image

from skydive_agent.actions.marks import Shot
from skydive_agent.actions.step_parser import parse_steps
from skydive_agent.agent.dialogue import Request, Turn
from skydive_agent.agent.steering import half_heard, says_again, says_nothing
from skydive_agent.agent.steering import SteeringQueue, classify
from skydive_agent.safety.apps import AppRules, stricter
from skydive_agent.safety.gate import Gate, Scene, Target, describe, sensitivity
from skydive_agent.safety.privacy import PrivacyError, PrivacySettings, Shield, cn_id_ok, find_numbers, luhn_ok

CARD = "6222 0212 3456 7890 128"
CARD_OK = next(f"622202123456789012{d}" for d in range(10) if luhn_ok(f"622202123456789012{d}"))
ID_OK = next(f"11010519900307231{c}" for c in "0123456789X" if cn_id_ok(f"11010519900307231{c}"))


# ------------------------------------------------------------------ steering
@pytest.mark.parametrize("text, kind", [
    ("停", "stop"), ("停停停", "stop"), ("停下来", "stop"), ("快停下！", "stop"), ("取消吧", "stop"), ("别动了", "stop"), ("算了", "stop"), ("stop", "stop"),
    ("暂停一下", "pause"), ("等一下", "pause"), ("先别点", "pause"), ("wait", "pause"),
    ("继续", "resume"), ("好了，继续吧", "resume"), ("接着做", "resume"), ("你继续", "resume"), ("可以了", "resume"), ("continue", "resume"),
    ("别点那个，换右边那个标签页", "correct"), ("继续往下翻", "correct"), ("停止按钮在右边", "correct"), ("取消勾选第二项", "correct"), ("等一下加载完再点", "correct"),
    ("把声音关掉", "correct"),
])
def test_classify(text, kind):
    assert classify(text)[0] == kind


@pytest.mark.parametrize("text, kind, payload", [
    ("做完再帮我打开微信", "after", "帮我打开微信"), ("等这个弄完之后就把文件发给张三", "after", "把文件发给张三"), ("完成后再关掉窗口", "after", "关掉窗口"),
    ("算了，帮我打开微信", "replace", "帮我打开微信"), ("不做这个了，还是查一下天气吧", "replace", "查一下天气吧"),
])
def test_follow_up_and_replacement(text, kind, payload):
    assert classify(text) == (kind, payload)


@pytest.mark.parametrize("text, nothing, short", [
    ("好的，谢谢", True, False), ("对对对", True, True), ("嗯好的", True, True), ("太", True, True), ("ok", True, True), ("太棒了", False, True), ("棒球", False, True),
    ("换一个", False, False), ("不是他", False, False), ("错了", False, False), ("标题用红色", False, False), ("好的，把标题改成红色", False, False), ("行高调到二十", False, False),
])
def test_sounds_that_are_no_wish(text, nothing, short):
    assert (says_nothing(text), half_heard(text)) == (nothing, short)


def test_the_goal_once_more():
    goal = "打开微信，给张三发消息说下午四点开会"
    assert says_again("给张三发消息", goal) and says_again("给章三发消息。", goal) and says_again(goal, goal)
    assert not says_again("给李四发消息", goal) and not says_again("说下午十点开会", goal) and not says_again("微信", goal) and not says_again("打开微信给李四", goal)


def test_queue_is_thread_safe_and_ordered():
    seen: list = []
    q = SteeringQueue(seen.append)
    threads = [threading.Thread(target=lambda i=i: [q.put(f"第{i}组{j}") for j in range(50)]) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    items = q.drain()
    assert len(items) == len(seen) == 400 and not q.pending() and q.drain() == []
    for i in range(8):
        assert [x.text for x in items if x.text.startswith(f"第{i}组")] == [f"第{i}组{j}" for j in range(50)]
    q.put("做完再关机")
    assert q.drain() == [] and q.later() == ["关机"] and q.next_task().text == "关机" and q.next_task() is None


# ------------------------------------------------------------------ gate
@pytest.mark.parametrize("name, cat", [
    ("发送", "send"), ("发送(S)", "send"), ("Send", "send"), ("发布评论", "send"), ("立即支付", "pay"), ("Place order", "pay"), ("转账", "pay"), ("发红包", "pay"),
    ("删除", "delete"), ("永久删除", "delete"), ("清空回收站", "delete"), ("不保存(N)", "delete"), ("Don't Save", "delete"), ("提交", "submit"), ("Submit", "submit"),
    ("安装", "install"), ("退出登录", "account"),
    ("保存", ""), ("确定", ""), ("取消", ""), ("打开", ""), ("已发送", ""), ("最近删除", ""), ("发件人", ""), ("付款记录", ""), ("下一步", ""), ("搜索", ""),
    ("这是一段很长的正文，里面提到了删除和发送，但它只是一段文字内容，不是一个按钮的名字，所以不该被拦下来", ""),
])
def test_button_names(name, cat):
    assert sensitivity(name) == cat


NOTE = Scene("notepad.exe", "无标题 - 记事本", focus=Target("文本编辑器", "edit"))
CHAT = Scene("weixin.exe", "微信", focus=Target("", "edit"), peer="张三", typed="今天三点开会")
SHELL = Scene("windowsterminal.exe", "PowerShell", typed="rm -r build")


def ask(line: str, scene: Scene = NOTE, target: Target = Target("", "", True), level: str = "smart"):
    return Gate(level).decide(parse_steps(line)[0], target, scene)


@pytest.mark.parametrize("line, scene, target, cat", [
    ("click @1", NOTE, Target("保存", "button"), ""),
    ("click @1", NOTE, Target("删除", "button"), "delete"),
    ('click 10 20 "设置图标"', NOTE, Target(known=False), ""),
    ('click 10 20 "发送"', NOTE, Target(known=False), "send"),
    ('click 10 20 "立即支付"', NOTE, Target(known=False), "pay"),
    ("click @1", CHAT, Target("发送(S)", "button"), "send"),
    ("press enter", CHAT, Target(), "send"),
    ("press shift+enter", CHAT, Target(), ""),
    ("press enter", NOTE, Target(), ""),
    ("press enter", Scene("chrome.exe", "帖子", focus=Target("写评论…", "edit"), typed="顶"), Target(), "send"),
    ("press enter", Scene("chrome.exe", "百度一下", focus=Target("搜索", "edit"), typed="天气"), Target(), ""),
    ("press enter", Scene("app.exe", "确认", focus=Target("立即支付", "button")), Target(), "pay"),
    ("press delete", Scene("explorer.exe", "下载", focus=Target("报告.docx", "listitem")), Target(), "delete"),
    ("press delete", NOTE, Target(), ""),
    ("press enter", SHELL, Target(), "shell"),
    ('type "dir\\n"', SHELL, Target(), "shell"),
    ('type "dir"', SHELL, Target(), ""),
    ('run_shell "ipconfig"', NOTE, Target(), "shell"),
    ('type "你好"', CHAT, Target(), ""),
    ("scroll down 3", NOTE, Target(), ""),
    ("right_click @1", NOTE, Target("删除", "listitem"), ""),
])
def test_smart_level(line, scene, target, cat):
    d = ask(line, scene, target)
    assert (d.verdict, d.category) == (("ask", cat) if cat else ("allow", ""))


def test_card_text_says_what_and_to_whom():
    d = ask("press enter", CHAT)
    assert "张三" in d.detail and "今天三点开会" in d.detail and d.title == "要发送吗？"
    assert ask('run_shell "ipconfig /all"').detail == "ipconfig /all"


def test_levels():
    pay, send = Target("立即支付", "button"), Target("发送", "button")
    for level in ("smart", "every", "never"):
        assert ask("click @1", target=pay, level=level).verdict == "ask"
        assert ask('run_shell "dir"', level=level).button_only
        assert ask("press enter", SHELL, level=level).category == "shell"
    assert ask("click @1", target=send, level="never").allowed
    assert ask("click @1", target=Target("保存", "button"), level="every").category == "step"


def test_remembering_never_covers_payments():
    g = Gate("every")
    click = parse_steps("click 1 2")[0]
    assert g.decide(click, Target("保存", "button"), NOTE).rememberable
    g.remember("step", NOTE)
    assert g.decide(click, Target("保存", "button"), NOTE).allowed
    assert not g.decide(click, Target("保存", "button"), CHAT).allowed  # another program
    g.remember("pay", NOTE)
    assert not g.decide(click, Target("付款", "button"), NOTE).allowed
    g.new_task()
    assert not g.decide(click, Target("保存", "button"), NOTE).allowed


def test_a_place_without_a_name_goes_back_to_the_model():
    """Nobody is asked about it. With a name, the name decides."""
    d = ask("click 10 20", target=Target(known=False))
    assert d.verdict == "deny" and "名字" in d.reason
    assert ask("click 10 20", target=Target(known=False), level="never").allowed
    assert ask('click 10 20 "图标"', target=Target(known=False), level="every").category == "step"


def test_do_not_ask_again_holds_for_one_program_or_site():
    g, enter, click = Gate(), parse_steps("press enter")[0], parse_steps("click @1")[0]
    first = g.decide(enter, Target(), CHAT)
    assert first.lasting and first.place == "weixin.exe"
    g.set_free(first.category, first.place)
    assert g.decide(enter, Target(), CHAT).allowed and g.free == {"send|weixin.exe"}
    g.new_task()
    assert g.decide(enter, Target(), CHAT).allowed
    assert not g.decide(enter, Target(), Scene("qq.exe", "QQ", focus=Target("", "edit"), peer="张三", typed="你好")).allowed
    g.level = "every"
    assert not g.decide(enter, Target(), CHAT).allowed
    g.level, send = "smart", Target("发送", "button")
    a, b, blind = (Scene("chrome.exe", "x", url=u) for u in ("https://a.com/1", "https://b.com/1", ""))
    g.set_free("send", g.decide(click, send, a).place)
    assert g.decide(click, send, a).allowed and not g.decide(click, send, b).allowed
    assert not g.decide(click, send, blind).lasting  # which site would it be for?


@pytest.mark.parametrize("name", ["付款", "删除", "安装", "退出登录"])
def test_what_is_never_waved_through(name):
    g = Gate()
    d = g.decide(parse_steps("click @1")[0], Target(name, "button"), NOTE)
    g.set_free(d.category, "notepad.exe")
    assert d.verdict == "ask" and not d.lasting and not g.free


@pytest.mark.parametrize("line", ["click @1", 'type "x"', "press enter", 'run_shell "dir"', 'open_app "微信"', "scroll down 1", "drag 1 1 2 2", 'tool files.move {"a":1}', 'fill @1 "x"'])
def test_modes_block_everything_that_touches_the_computer(line):
    g, cmd = Gate("never"), parse_steps(line)[0]
    assert g.mode_block(cmd, "guide") and g.mode_block(cmd, "guide", approved=True)
    assert g.mode_block(cmd, "plan") and not g.mode_block(cmd, "plan", approved=True)
    assert not g.mode_block(cmd, "drive")


def test_modes_allow_looking_and_talking():
    g = Gate()
    for line in ("annotate circle @1", 'say "好"', "zoom_in @3", "wait 200", 'done "好了"', 'plan "点击 | 发送"'):
        assert not g.mode_block(parse_steps(line)[0], "guide") and not g.mode_block(parse_steps(line)[0], "plan")


def test_describe():
    assert describe(parse_steps("click @1")[0], Target("保存"), NOTE) == "点击“保存”"
    assert describe(parse_steps("press ctrl+s")[0], Target(), NOTE) == "按 ctrl+s"


# ------------------------------------------------------------------ apps
@pytest.mark.parametrize("exe, title, url, kind, mode", [
    ("notepad.exe", "密码.txt - 记事本", "", "normal", "drive"), ("weixin.exe", "微信", "", "chat", "drive"), ("keepassxc.exe", "x", "", "vault", "guide"),
    ("chrome.exe", "个人网上银行", "", "bank", "guide"), ("chrome.exe", "首页", "https://my.icbc.com.cn/login", "bank", "guide"),
    ("chrome.exe", "首页", "https://notaicbc.com.cn.evil.com", "normal", "drive"), ("msedge.exe", "WhatsApp", "web.whatsapp.com", "chat", "drive"),
    ("chrome.exe", "OA", "http://oa.corp.local/x", "intranet", "guide"), ("chrome.exe", "工资单 - 人事", "", "intranet", "guide"), ("foo.exe", "x", "", "blocked", "drive"),
])
def test_app_kinds(exe, title, url, kind, mode):
    r = AppRules(blocked=["foo.exe"], intranet=["corp.local", "人事"])
    assert (r.kind(exe, title, url), r.mode_for(exe, title, url)) == (kind, mode)


def test_modes_only_get_stricter():
    assert stricter("drive", "guide") == "guide" and stricter("guide", "drive") == "guide" and stricter("plan", "drive") == "plan"


# ------------------------------------------------------------------ privacy
def test_numbers():
    assert luhn_ok("4111111111111111") and cn_id_ok(ID_OK)
    text = f"卡号 4111 1111 1111 1111，证件 {ID_OK}，电话 13800138000，订单 20261229001234567，金额 1234567.89"
    assert [text[a:b] for a, b, _ in find_numbers(text)] == ["4111 1111 1111 1111", ID_OK]
    assert find_numbers("0000 0000 0000 0000") == []


def test_vault_puts_the_number_back():
    s = Shield()
    masked = s.text(f"把 {CARD_OK} 填进去，再填 {ID_OK}，再填 {CARD_OK}")
    assert masked == "把 [卡号1] 填进去，再填 [证件号1]，再填 [卡号1]"
    assert s.restore("[卡号1]/【证件号1】/[卡号9]") == f"{CARD_OK}/{ID_OK}/[卡号9]"


class Line:
    def __init__(self, text, rect, words=()):
        self.text, self.rect, self.words = text, rect, words


def test_number_areas():
    s = Shield()
    words = [("卡号", (0, 0, 20, 10)), ("4111", (25, 0, 45, 10)), ("1111", (50, 0, 70, 10)), ("1111", (75, 0, 95, 10)), ("1111", (100, 0, 120, 10)), ("元", (130, 0, 140, 10))]
    assert s.number_rects([Line("卡号 4111 1111 1111 1111 元", (0, 0, 140, 10), words)]) == [w[1] for w in words[1:5]]
    assert s.number_rects([Line(CARD_OK, (5, 5, 50, 9)), Line("你好", (0, 0, 1, 1))]) == [(5, 5, 50, 9)]


def jpeg(color: int = 200) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(np.full((40, 60, 3), color, np.uint8)).save(buf, "JPEG")
    return buf.getvalue()


def test_only_sealed_pictures_leave():
    s, img = Shield(), jpeg()

    def request(picture, text="你好"):
        return Request("规则", "目标", (Turn(f'type "{text}"', text),), text, (Shot("window", picture, (10, 10), (0, 0, 10, 10)),))
    with pytest.raises(PrivacyError):
        s.clear(request(img))
    assert not s.sent
    s.seal(img)
    out = s.clear(request(img, f"卡号 {CARD_OK}"), provider="qwen")
    assert CARD_OK not in str(out.messages()) and "[卡号1]" in out.now and "[卡号1]" in out.turns[0].actions and out.images[0].jpeg == img
    assert s.sent[-1].provider == "qwen" and s.sent[-1].images == (img,) and CARD_OK not in s.sent[-1].text
    assert CARD_OK in s.clear(request(jpeg(9), CARD_OK), local=True).now and len(s.sent) == 1


def test_painting():
    img = np.full((100, 200, 3), 255, np.uint8)
    assert Shield.paint(img, [(110, 60, 150, 80), (900, 900, 950, 950)], (100, 50)) == 1
    assert img[15, 20].tolist() == [0, 0, 0] and img[50, 100].tolist() == [255, 255, 255]


def test_window_policy():
    s = Shield(PrivacySettings(chats={"qq.exe": "never", "weixin.exe": "allow"}), AppRules(blocked=["秘密项目"]))
    assert s.window_policy("notepad.exe", "a") == "send"
    assert s.window_policy("weixin.exe", "微信") == "send" and s.window_policy("qq.exe") == "black" and s.window_policy("dingtalk.exe") == "ask"
    assert s.window_policy("winword.exe", "秘密项目.docx") == "black" and s.window_policy("winword.exe", "秘密项目.docx", local=True) == "send"
    assert s.window_policy("chrome.exe", "网上银行") == "black"
    s.allow_for_task("dingtalk.exe")
    assert s.window_policy("dingtalk.exe") == "send"
    s.end_task()
    assert s.window_policy("dingtalk.exe") == "ask"
