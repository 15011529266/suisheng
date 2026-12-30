"""The page where tools from outside are connected."""
from __future__ import annotations

import json
import sys

import pytest
import test_ui  # noqa: F401 - puts windows/ on the path
from test_outside import SCRIPT, local
from test_ui import lk, root, ui  # noqa: F401 - fixtures

import pages
from skydive_agent.app.settings import Settings
from skydive_agent.skills.outside import Server


@pytest.fixture
def asked(monkeypatch):
    seen = []
    monkeypatch.setattr(pages.messagebox, "askokcancel", lambda title, text, **kw: (seen.append(text), True)[1])
    return seen


def test_add_a_tool_look_at_it_and_drop_it(ui, asked):  # noqa: F811
    u = ui()
    u.app.open("settings", "outside")
    page = u.app.pages["settings"]
    assert "已经接上的" not in u.texts(page.win)
    u.click("添加", page.win)
    assert "请粘贴工具网站给的配置" in u.texts(page.win) and asked == []
    page._new_config.box.insert("1.0", f'{{"mcpServers": {{\n  "notes": {{"command": {json.dumps(sys.executable)}, "args": [{json.dumps(str(SCRIPT))}],\n "env": {{"A": "b"}} }}\n}} }}')
    u.click("添加", page.win)
    assert "会在你的电脑上运行" in asked[0] and str(SCRIPT) in asked[0]
    assert page._new_config.get() == []  # ready for the next one
    u.until(lambda: "能用，8 个工具" in u.texts(page.win))
    page._new_name.set("半截")
    u.click("看看有哪些工具", page.win)
    text = u.texts(page.win)
    assert "add_note" in text and "Write a new note." in text and "每次都问" in text and page._new_name.get() == "半截"
    server = page.s.outside[0]
    page._always(server, next(t for t in page._tool_state["notes"].tools if t.name == "search"), True)
    u.until(lambda: "search" in u.app.engine.settings.outside[0].always)
    page._new_config.box.insert("1.0", "npx notes")
    page._new_name.set("Notes")
    u.click("添加", page.win)
    assert "已经有一个叫“Notes”的了" in u.texts(page.win) and len(asked) == 1
    u.click("移除", page.win)
    u.until(lambda: u.app.engine.settings.outside == [])
    assert "已经接上的" not in u.texts(page.win) and u.app.engine.outside_states() == {}


def test_what_went_wrong_is_said_and_can_be_tried_again(ui):  # noqa: F811
    s = Settings()
    s.outside, s.use = [local("坏的", "--fail"), Server("地图", url="https://map.example.com/mcp")], "local"
    u = ui(settings=s)
    u.app.open("settings", "outside")
    page = u.app.pages["settings"]
    u.until(lambda: "Cannot find module 'notes'" in u.texts(page.win))
    assert "“只用本地”时不连网上的工具" in u.texts(page.win) and "网上的 map.example.com" in u.texts(page.win)
    seen = []
    again = u.app.engine.skills.outside.again
    u.app.engine.skills.outside.again = lambda name, login=False: (seen.append((name, login)), again(name, login=login))[1]
    u.click("重新连接", page.win)
    u.until(lambda: seen == [("坏的", False)] and u.app.engine.outside_states()["坏的"].state == "failed")
    page.refresh(Settings())
    assert "已经接上的" not in u.texts(page.win)
