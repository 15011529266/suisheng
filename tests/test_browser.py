"""The browser behind the scenes: a real Chromium, driven through the private pipe, on pages from this computer."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from skydive_agent.actions import browser as web
from skydive_agent.actions.browser import Browser, BrowserError, Item, Page, Step, read_steps

EXE = next((p for p in (os.environ.get("SUISHENG_BROWSER", ""), "/opt/pw-browsers/chromium", *(shutil.which(n) or "" for n in ("google-chrome", "chromium", "chromium-browser"))) if p and os.path.exists(p)), "")
if sys.platform == "win32":
    EXE = web.installed_browser()
needs_browser = pytest.mark.skipif(not EXE, reason="needs Chrome, Edge or Chromium")
ARGS = [*(["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []), *([] if sys.platform == "win32" or os.environ.get("DISPLAY") else ["--headless=new"])]
WINDOWS = sys.platform == "win32" or bool(os.environ.get("DISPLAY") and shutil.which("openbox") and shutil.which("Xvfb"))  # somebody can minimize a window

FORM = """<title>请假申请</title><h1>请假单</h1><p>请在 [3 按钮 下班前 填写。<span style="display:none">看不见的字</span></p>
<form action="/sent"><label>姓名 <input name=who></label>
<table><tr><td>部门</td><td><select name=dept><option value="">请选择<option value=1>销售部<option value=2>技术部</select></td></tr><tr><th>天数</th><td><input name=days type=number></td></tr></table>
<label><input type=checkbox name=agree style="opacity:0;position:absolute"><span>同意规定</span></label>
<input type=date name=day aria-label=日期><textarea name=why placeholder=原因></textarea><input type=password name=pw placeholder=密码><button>提交申请</button><button type=button disabled>打印</button></form>
<div contenteditable aria-label=备注></div><div style="cursor:pointer" onclick="document.title='点到了'">更多选项</div>
<a href="/next">下一页</a> <a href="/next" target=_blank>新窗口打开</a><button onclick="document.title=confirm('确定删除这一条？')?'删了':'没删'">删除</button><button onclick="alert('保存成功');document.title='存好了'">保存草稿</button>
<iframe srcdoc="<p>框里的字</p><button onclick='parent.document.title=&quot;框里点到了&quot;'>框里的按钮</button>"></iframe>"""
LATE = """<title>慢</title><button onclick="fetch('/slow').then(r=>r.text()).then(t=>{out.textContent=t})">查询</button><p id=out></p><div style="height:3000px"></div><p id=end></p>
<script>addEventListener('scroll',()=>{if(scrollY>1500)end.textContent='滚出来的内容'})</script>"""
SEARCH = """<title>找</title><form action="/found"><input name=q placeholder=搜索><button>搜一下</button></form><input id=c placeholder=写评论><input id=t maxlength=3 aria-label=短>
<dialog id=d>要不要登录？<button>以后再说</button></dialog><button id=under>底下的</button><div id=cover style="position:fixed;inset:0;display:none">遮罩</div>
<script>location.hash=='#d'&&d.showModal();location.hash=='#c'&&(cover.style.display='block')</script>"""


class Site(BaseHTTPRequestHandler):
    seen: list[str] = []

    def do_GET(self):
        self.seen.append(self.path)
        path = urlsplit(self.path).path
        if path == "/slow":
            time.sleep(0.7)
        body = {"/": FORM, "/late": LATE, "/search": SEARCH, "/slow": "查到 42 条", "/next": "<title>下一页</title><p>第二页</p>", "/found": "<title>结果</title><p>找到 3 个</p>", "/sent": "<title>已提交</title><p>收到了</p>",
                "/long": "<title>长</title>" + "".join(f"<p>第 {i} 段，讲的是第 {i} 件事。</p>" for i in range(900))}.get(path, "")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_): ...


@pytest.fixture(scope="module", autouse=True)
def screen(tmp_path_factory):
    """A screen of its own with a window manager, because nobody else could minimize a window."""
    if not WINDOWS or sys.platform == "win32":
        yield
        return
    read, write = os.pipe()
    x = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", "1400x1000x24", "-nolisten", "tcp"], pass_fds=(write,), stderr=subprocess.DEVNULL)
    os.close(write)
    with os.fdopen(read) as f:
        mine = ":" + f.readline().strip()
    before, os.environ["DISPLAY"] = os.environ.get("DISPLAY", ""), mine
    ready = tmp_path_factory.mktemp("wm") / "ready"
    wm = subprocess.Popen(["openbox", "--startup", f"touch {ready}"], stderr=subprocess.DEVNULL)
    end = time.monotonic() + 10
    while not ready.exists() and time.monotonic() < end:
        time.sleep(0.02)
    yield
    os.environ["DISPLAY"] = before
    for proc in (wm, x):
        proc.terminate()
        proc.wait(5)


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    b = Browser(tmp_path_factory.mktemp("browser"), find=lambda: EXE, args=ARGS)
    yield b
    b.close()


def number(page: Page, name: str, kind: str = "") -> int:
    return next(i.id for i in page.items.values() if name in i.name and (not kind or i.kind == kind))


def act(b: Browser, *steps, page: Page | None = None):
    """Steps by name. The window has to stay where it is."""
    page = page or b.page
    try:
        return b.act([Step(s[0], number(page, s[1]) if s[0] in ("click", "fill", "select", "check", "hover") else 0, *([s[2]] if len(s) > 2 and s[0] != "check" else [s[1]] if s[0] in ("press", "wait", "scroll") else []),
                       **({"on": s[2]} if s[0] == "check" else {})) for s in steps], page.items)
    finally:
        assert not WINDOWS or down(b)


def down(b: Browser) -> bool:
    return b._call("Browser.getWindowForTarget", {"targetId": b._target}, page=False)["bounds"]["windowState"] == "minimized"


@needs_browser
def test_a_page_as_text(shared, site):
    p = shared.open(site + "/")
    assert not WINDOWS or down(shared)
    text = p.show()
    assert p.title == "请假申请" and "# 请假单" in text and "看不见的字" not in text and "请在 (3 按钮 下班前 填写" in text
    kinds = {i.name: i.kind for i in p.items.values()}
    assert kinds["姓名"] == kinds["天数"] == kinds["日期"] == kinds["原因"] == kinds["备注"] == "输入框" and kinds["部门"] == "下拉框" and kinds["同意规定"] == "勾选" and kinds["密码"] == "密码框"
    assert kinds["提交申请"] == "按钮" and kinds["下一页"] == "链接" and kinds["更多选项"] == "可点" and kinds["框里的按钮"] == "按钮"
    assert "可选：请选择/销售部/技术部" in text and '"打印"，不能用' in text and p.login and "web_show" in text and "框里的字" in text
    by = {i.name: i for i in p.items.values()}
    assert by["提交申请"].sends == by["姓名"].sends == "form" and not by["保存草稿"].sends and by["下一页"].link.endswith("/next")
    assert number(shared.read(), "提交申请") == number(p, "提交申请")


@needs_browser
def test_a_form_is_filled_and_sent(shared, site):
    shared.open(site + "/")
    did, p = act(shared, ("fill", "姓名", "张三 & “李四”"), ("select", "部门", "技术部"), ("fill", "天数", "2"), ("check", "同意规定", True), ("fill", "日期", "2027-01-05"), ("fill", "原因", "第一行\n第二行"), ("fill", "备注", "你好😀"), ("fill", "密码", "abc"))
    assert not did.trouble and len(did.done) == 8 and "abc" not in "".join(did.done)
    v = {i.name: i.value for i in p.items.values()}
    assert (v["姓名"], v["部门"], v["天数"], v["同意规定"], v["日期"], v["备注"], v["密码"]) == ("张三 & “李四”", "技术部", "2", "已选", "2027-01-05", "你好😀", "（已填）") and "abc" not in p.show()
    did, p = act(shared, ("fill", "姓名", "王五"), ("check", "同意规定", True), ("click", "提交申请"))
    assert not did.trouble and "本来就选中" in did.done[1] and p.title == "已提交" and "收到了" in p.show()
    sent = parse_qs(urlsplit(next(x for x in reversed(Site.seen) if x.startswith("/sent"))).query)
    assert sent["who"] == ["王五"] and sent["dept"] == ["2"] and sent["agree"] == ["on"] and sent["why"] == ["第一行\r\n第二行"]


@needs_browser
def test_steps_stop_when_the_page_is_another_one(shared, site):
    shared.open(site + "/")
    did, p = act(shared, ("click", "下一页"), ("click", "提交申请"))
    assert did.done == ("点了“下一页”",) and "网页换了" in did.trouble and p.title == "下一页"
    did, p = act(shared, ("back", ""))
    assert p.title == "请假申请" and not did.trouble
    did, p = act(shared, ("click", "新窗口打开"))
    assert p.title == "下一页" and "新的标签页" in did.done[-1] and len(shared.tabs()) == 2
    p = shared.switch(next(t[0] for t in shared.tabs() if t[1] == "请假申请"))
    did, p = act(shared, ("click", "更多选项"))
    assert p.title == "点到了"
    did, p = act(shared, ("click", "框里的按钮"))
    assert p.title == "框里点到了"


@needs_browser
def test_questions_of_the_page_are_passed_on(shared, site):
    shared.open(site + "/")
    did, p = act(shared, ("click", "删除"), ("click", "提交申请"))
    assert did.asked == shared.asked == "确定删除这一条？" and "网页要先确认" in did.trouble and p.title == "没删" and not did.done
    n = number(p, "删除")
    did, p = shared.act([Step("click", n, answer="ok")], p.items)
    assert p.title == "删了" and not did.asked and not did.trouble
    did, p = act(shared, ("click", "保存草稿"))
    assert p.title == "存好了" and "网页提示：保存成功" in did.done and not did.trouble
    did, p = act(shared, ("click", "删除"))
    assert did.asked  # the answer was for one step only


@needs_browser
def test_waits_for_what_a_click_brings(shared, site):
    shared.open(site + "/late")
    did, p = act(shared, ("click", "查询"))
    assert "查到 42 条" in p.show() and p.more
    did, p = act(shared, ("scroll", "bottom"))
    assert "滚出来的内容" in p.show()
    did, p = act(shared, ("wait", "查到"))
    assert did.done == ("出现了“查到”",)


@needs_browser
def test_covered_renamed_and_missing_elements_are_left_alone(shared, site):
    p = shared.open(site + "/search#c")
    did, _ = act(shared, ("click", "底下的"))
    assert "被“遮罩”挡住了" in did.trouble
    p = shared.open(site + "/search")
    n = number(p, "底下的")
    did, _ = shared.act([Step("click", n)], {n: Item(n, "按钮", "付款")})
    assert "变成了“底下的”" in did.trouble
    did, _ = shared.act([Step("click", 999)], p.items)
    assert "没有 [999]" in did.trouble
    did, _ = act(shared, ("fill", "短", "12345"))
    assert "现在是“123”" in did.trouble
    p = shared.open(site + "/search?x=1#d")
    assert p.show().splitlines()[2] == "【弹出框】" and "以后再说" in p.show()
    by = {i.name: i for i in p.items.values()}
    assert by["搜索"].sends == by["搜一下"].sends == "search"
    shared.open(site + "/search")
    did, p = act(shared, ("fill", "搜索", "手机"), ("press", "enter"))
    assert p.title == "结果" and unquote(Site.seen[-1].replace("favicon.ico", "")) != "" and any(unquote(x) == "/found?q=手机" for x in Site.seen)


@needs_browser
def test_long_pages_come_in_parts(shared, site):
    p = shared.open(site + "/long")
    first = p.show()
    assert len(first) < web.VIEW + 300 and '{"from":6000}' in first and "第 0 段" in first
    assert "第 0 段" not in p.show(start=6000) and p.show(start=6000).count("\n") > 50
    found = p.show(find="第 777 件")
    assert "第 777 段" in found and "第 700 段" not in found
    assert "没有找到" in p.show(find="没有的词")


@needs_browser
def test_window_comes_up_when_it_is_asked_for(tmp_path, site):
    b = Browser(tmp_path / "b", find=lambda: EXE, args=ARGS)
    try:
        b.open(site + "/")
        b.show()
        assert not WINDOWS or not down(b)
        assert b.act([Step("click", number(b.page, "更多选项"))], b.page.items)[1].title == "点到了" and (not WINDOWS or not down(b))
    finally:
        b.close()


@needs_browser
def test_cancelling_and_losing_the_browser(tmp_path, site):
    exe = EXE
    if sys.platform != "win32":  # like the starter of Chrome on Linux: a helper keeps the pipes open after the browser has gone
        exe = str(tmp_path / "chrome")
        Path(exe).write_text(f'#!/bin/sh\nsleep 6 &\nexec "{EXE}" "$@"\n')
        os.chmod(exe, 0o755)
    b = Browser(tmp_path / "b", find=lambda: exe, args=ARGS)
    with pytest.raises(BrowserError, match="先用 web_open"):
        b.read()
    try:
        b.open(site + "/late")
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        t0 = time.monotonic()
        with pytest.raises(BrowserError, match="停下了"):
            b.act([Step("wait", text="永远不会出现")], {}, stop.is_set)
        assert time.monotonic() - t0 < 1.5
        with pytest.raises(BrowserError, match="没有这个网站|没有联网|打不开"):
            b.open("http://no-such-name.invalid/")
        b._wire.proc.kill()
        b._wire.proc.wait()
        assert not b.running
        with pytest.raises(BrowserError):
            b.read()
        assert b.open(site + "/next").title == "下一页"  # starts again by itself
        proc = b._wire.proc
        b.close()
        assert proc.poll() is not None and not b.running
    finally:
        b.close()


@needs_browser
def test_everyday_browser_through_its_own_connection(tmp_path, site):
    """Stands for the Chrome of the user: running already, with other tabs, reachable on the address it wrote down."""
    folder = tmp_path / "user"
    proc = subprocess.Popen([EXE, f"--user-data-dir={folder}", "--remote-debugging-port=0", "--no-first-run", *ARGS, site + "/next"], stderr=subprocess.DEVNULL)
    b = Browser(tmp_path / "own", find=lambda: EXE, args=ARGS, everyday=folder)
    b.daily = True
    try:
        end = time.monotonic() + 20
        while not (folder / "DevToolsActivePort").exists() and time.monotonic() < end:
            time.sleep(0.05)
        p = b.open(site + "/")
        assert p.title == "请假申请" and {t[1] for t in b.tabs()} >= {"下一页", "请假申请"}
        b.close()
        assert proc.poll() is None  # the browser of the user goes on
    finally:
        proc.terminate()
        proc.wait(10)
    b.everyday = tmp_path / "nothing"
    with pytest.raises(BrowserError, match="chrome://inspect"):
        b.open(site + "/")


# ------------------------------------------------------------------ without a browser
def test_steps_are_read_strictly():
    assert read_steps([["fill", 5, "张三"], ["click", "@7"], ["check", 9, False], ["press"], {"do": "select", "id": 8, "text": "北京"}]) == [Step("fill", 5, "张三"), Step("click", 7), Step("check", 9, on=False), Step("press", 0, "enter"), Step("select", 8, "北京")]
    assert read_steps(["click", 3]) == [Step("click", 3)]
    assert read_steps([["click", 3, "ok"], ["press", "enter", "ok"]]) == [Step("click", 3, answer="ok"), Step("press", 0, "enter", answer="ok")]
    for bad in (None, [], "click", [["fill", 5]], [["click", "提交"]], [["eval", "x"]]):
        with pytest.raises(BrowserError):
            read_steps(bad)


def test_no_browser_installed(tmp_path):
    b = Browser(tmp_path, find=lambda: "")
    assert not b.available()
    with pytest.raises(BrowserError, match="没有找到 Chrome 或 Edge"):
        b.open("https://example.com")
