"""The step grammar: mark numbers, several steps per turn, and text that streams while it is written."""
from __future__ import annotations

import json
import random

import pytest

from skydive_agent.actions.step_parser import MAX_STEPS, StepParser, parse_step_line, parse_steps


def one(line: str):
    cmd = parse_step_line(line)
    assert cmd is not None, line
    return cmd.verb, cmd.args


@pytest.mark.parametrize("line, verb, args", [
    ("click @12", "click", {"target": 12}),
    ("click 12", "click", {"target": 12}),
    ("click [12]", "click", {"target": 12}),
    ("click #12", "click", {"target": 12}),
    ("click(@12)", "click", {"target": 12}),
    ("- click @12", "click", {"target": 12}),
    ("2. click @12", "click", {"target": 12}),
    ("`click @12`", "click", {"target": 12}),
    ("Click: @12", "click", {"target": 12}),
    ('click 512 300 "搜索图标"', "click", {"x": 512.0, "y": 300.0, "name": "搜索图标"}),
    ("click (512, 300)", "click", {"x": 512.0, "y": 300.0}),
    ("click @3 right", "right_click", {"target": 3}),
    ("click @3 middle", "click", {"target": 3, "button": "middle"}),
    ("double_click @7", "double_click", {"target": 7}),
    ("press enter", "press", {"keys": ["enter"], "times": 1}),
    ("press Ctrl+Shift+T", "press", {"keys": ["ctrl", "shift", "t"], "times": 1}),
    ("hotkey ctrl s", "press", {"keys": ["ctrl", "s"], "times": 1}),
    ("press ctrl++", "press", {"keys": ["ctrl", "+"], "times": 1}),
    ("press +", "press", {"keys": ["+"], "times": 1}),
    ("press down 3", "press", {"keys": ["down"], "times": 3}),
    ("press ctrl+1", "press", {"keys": ["ctrl", "1"], "times": 1}),
    ("press 1", "press", {"keys": ["1"], "times": 1}),
    ("press return", "press", {"keys": ["enter"], "times": 1}),
    ("scroll down", "scroll", {"dir": "down", "amount": 3}),
    ("scroll @5 down 10", "scroll", {"target": 5, "dir": "down", "amount": 10}),
    ("scroll 400 300 0 500", "scroll", {"x": 400.0, "y": 300.0, "dir": "down", "amount": 5}),
    ("scroll 400 300 0 -200", "scroll", {"x": 400.0, "y": 300.0, "dir": "up", "amount": 2}),
    ("drag @3 @9", "drag", {"from": {"target": 3}, "to": {"target": 9}}),
    ("drag @3 -> @9", "drag", {"from": {"target": 3}, "to": {"target": 9}}),
    ("drag 10 20 30 40", "drag", {"from": {"x": 10.0, "y": 20.0}, "to": {"x": 30.0, "y": 40.0}}),
    ("wait 800", "wait", {"ms": 800}),
    ("wait 800ms", "wait", {"ms": 800}),
    ("zoom_in @12", "zoom_in", {"target": 12}),
    ("zoom_in 400 300 100 200", "zoom_in", {"box": [100.0, 200.0, 400.0, 300.0]}),
    ("annotate circle @12", "annotate", {"target": 12, "shape": "circle"}),
    ('annotate arrow @12 "点这里"', "annotate", {"target": 12, "shape": "arrow", "text": "点这里"}),
    ('annotate bubble 500 300 "条件格式在这里"', "annotate", {"x": 500.0, "y": 300.0, "shape": "bubble", "text": "条件格式在这里"}),
    ("annotate circle 500 300 80 40", "annotate", {"x": 500.0, "y": 300.0, "shape": "circle", "w": 80.0, "h": 40.0}),
    ("circle @12", "annotate", {"target": 12, "shape": "circle"}),
    ("annotate clear", "annotate", {"shape": "clear"}),
    ('open_app "微信"', "open_app", {"text": "微信"}),
    ("open_url https://example.com/a?b=1#c", "open_url", {"text": "https://example.com/a?b=1#c"}),
    ('say "It\'s “done”"', "say", {"text": 'It\'s “done”'}),
    ("done", "done", {"text": ""}),
    ('done "已保存"', "done", {"text": "已保存"}),
    ('tool list_dir {"path": "下载"}', "tool", {"name": "list_dir", "params": {"path": "下载"}}),
    ("tool clipboard_read", "tool", {"name": "clipboard_read", "params": {}}),
    ('run_shell "ipconfig /all" "查看网络设置"', "run_shell", {"command": "ipconfig /all", "why": "查看网络设置"}),
    ('note "订单号 12345"', "note", {"text": "订单号 12345"}),
])
def test_single_lines(line, verb, args):
    assert one(line) == (verb, args)


@pytest.mark.parametrize("line", [
    "", "# comment", "```", "I will click the button", "clicking @12", "click", "click here", "press", "annotate star @3",
    "type @13", "tool", 'tool x {"a": }', "The type of file is pdf",
])
def test_lines_that_are_not_actions(line):
    assert parse_step_line(line) is None


@pytest.mark.parametrize("line, text", [
    (r'type "C:\new\table.txt"', r"C:\new\table.txt"),
    (r'type "C:\\new\\table.txt"', r"C:\new\table.txt"),
    (r'type "\\server\news\r"', r"\\server\news\r"),
    (r'type "\\\\server\\news"', r"\\server\news"),
    (r'type "看这里 D:\temp\notes 然后\n换行"', "看这里 D:\\temp\\notes 然后\n换行"),
    (r'type "第一行\n第二行\t尾"', "第一行\n第二行\t尾"),
    (r'type "他说\"你好\""', '他说"你好"'),
    ('type "他说"你好""', '他说"你好"'),
    ('type "他说“你好”，对吗？"', "他说“你好”，对吗？"),
    ("type “你好”", "你好"),
    ('type "it\'s ok"', "it's ok"),
    ("type 你好 world", "你好 world"),
    (r'type "C:\Users\"', "C:\\Users\\"),
    (r'type "^\d+\.\w*$"', r"^\d+\.\w*$"),
    (r'type "\\d+\\w"', r"\d+\w"),
    ('type "a # b @ c"', "a # b @ c"),
    ('type "  前后空格  "', "  前后空格  "),
    ('type "😀👨‍👩‍👧🇨🇳"', "😀👨‍👩‍👧🇨🇳"),
    ('type "`~!@#$%^&*()_+-=[]{}|;:,.<>/?"', "`~!@#$%^&*()_+-=[]{}|;:,.<>/?"),
])
def test_text_is_exact(line, text):
    assert one(line) == ("type", {"text": text})
    assert [c.args["text"] for c in parse_steps(line)] == [text]


def test_type_into_a_target():
    assert one('type @13 "报告"') == ("type", {"target": 13, "text": "报告"})
    assert one('fill @13 ""') == ("fill", {"target": 13, "text": ""})
    assert one('type 300 200 "报告"') == ("type", {"x": 300.0, "y": 200.0, "text": "报告"})
    assert one("type 12 个苹果") == ("type", {"text": "12 个苹果"})


def test_batch_and_limit():
    cmds = parse_steps('click @12\ntype "日报"\npress enter\nsay "好了"\ndone "ok"')
    assert [c.verb for c in cmds] == ["click", "type", "press", "say", "done"]
    parser = StepParser()
    events = parser.feed("\n".join(f"click @{i}" for i in range(1, 9)) + "\n") + parser.flush()
    assert [e.cmd.args["target"] for e in events] == [1, 2, 3, 4, 5]
    assert parser.overflow and parser.count == MAX_STEPS


def test_text_streams_before_the_line_is_complete():
    parser = StepParser()
    assert parser.feed("click @3\nty")[0].cmd.args == {"target": 3}
    first = parser.feed('pe @13 "今天')
    assert [e.kind for e in first] == ["type_start", "type_text"]
    assert first[0].cmd.args == {"target": 13} and first[1].text == "今天"
    assert parser.feed("下午")[0].text == "下午"
    rest = parser.feed('三点"\npress enter\n')
    assert [e.kind for e in rest] == ["type_text", "type_end", "cmd"]
    assert rest[1].cmd.args == {"target": 13, "text": "今天下午三点"}


def test_real_line_breaks_inside_quotes_stay_text_but_actions_do_not():
    cmds = parse_steps('type "第一行\n第二行\n- 要点"\npress enter')
    assert [(c.verb, c.args.get("text")) for c in cmds] == [("type", "第一行\n第二行\n- 要点"), ("press", None)]
    cmds = parse_steps('type "忘了右引号\nclick @4\n')
    assert [(c.verb, c.args) for c in cmds] == [("type", {"text": "忘了右引号"}), ("click", {"target": 4})]


@pytest.mark.parametrize("reply", [
    'click @12\ntype "日报"\npress enter',
    'type @3 "他说"你好"，路径 C:\\new\\a.txt\\n下一行"\nclick @9 "确定"\ndone "好"',
    'open_app "记事本"\nwait 300\ntype "第一行\n第二行 😀👨‍👩‍👧"\npress ctrl+s',
    '<think>先点 @1，再 type "x"</think>\nclick @2\ndone "ok"',
    '```\nclick @2\nfill @4 "a b"\n```',
    '[{"action":"click","target":12},{"action":"type","text":"日\\"报"},{"action":"press","keys":["enter"]}]',
    '```json\n{"actions": [{"type":"click","id":"@3"},{"action":"scroll","direction":"down","amount":2}]}\n```',
    '{"action":"click","target":1}\n{"action":"done","summary":"完成"}',
])
def test_any_chunking_gives_the_same_steps(reply):
    whole = [(c.verb, c.args) for c in parse_steps(reply)]
    assert whole
    rng = random.Random(7)
    for trial in range(60):
        parser, events, i = StepParser(), [], 0
        while i < len(reply):
            n = 1 if trial == 0 else rng.randint(1, 9)
            events += parser.feed(reply[i : i + n])
            i += n
        events += parser.flush()
        got = [(e.cmd.verb, e.cmd.args) for e in events if e.kind in ("cmd", "type_end")]
        assert got == whole
        # The pieces that streamed out add up to exactly the final text.
        text, ends = "", []
        for e in events:
            if e.kind == "type_start":
                text = ""
            elif e.kind == "type_text":
                text += e.text
            elif e.kind == "type_end":
                assert text == e.cmd.args["text"]


def test_json_steps_arrive_one_by_one():
    parser = StepParser()
    reply = json.dumps([{"action": "click", "target": 12}, {"action": "open_app", "app": "微信"}], ensure_ascii=False)
    cut = reply.index("}") + 1
    assert [e.cmd.args for e in parser.feed(reply[:cut])] == [{"target": 12}]
    assert [e.cmd.args for e in parser.feed(reply[cut:]) + parser.flush()] == [{"text": "微信"}]


def test_bad_line_is_reported_not_swallowed():
    parser = StepParser()
    events = parser.feed("click somewhere\n") + parser.flush()
    assert [(e.kind, e.text) for e in events] == [("bad", "click somewhere")]


@pytest.mark.parametrize("line, args", [
    ('folder "下载"', {"name": "folder", "params": {"name": "下载"}}), ("tool folder 下载", {"name": "folder", "params": {"name": "下载"}}), ('settings "蓝牙"', {"name": "settings", "params": {"page": "蓝牙"}}),
    ("close_window", {"name": "window", "params": {"do": "close"}}), ("minimize_window", {"name": "window", "params": {"do": "min"}}), ('tool window {"do":"max"}', {"name": "window", "params": {"do": "max"}}),
])
def test_a_tool_written_like_a_verb(line, args):
    cmd = parse_steps(line)[0]
    assert cmd.verb == "tool" and {k: cmd.args[k] for k in args} == args


def test_the_goal_is_a_line_that_does_not_count():
    steps = parse_steps('goal "打开微信"\n' + "\n".join(f"click @{i}" for i in range(1, 6)))
    assert steps[0].verb == "goal" and steps[0].args["text"] == "打开微信" and [s.verb for s in steps][1:] == ["click"] * 5
