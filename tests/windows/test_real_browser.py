"""Chrome or Edge behind the scenes on a real desktop: the window in front must stay in front the whole time."""
from __future__ import annotations

import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

if sys.platform != "win32" or not os.environ.get("SUISHENG_REAL"):
    pytest.skip("only on real Windows, with SUISHENG_REAL=1", allow_module_level=True)

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]

from real import Form, build, until  # noqa: E402

from skydive_agent.actions.browser import Browser, Step, installed_browser  # noqa: E402
from skydive_agent.actions.win32 import Win32  # noqa: E402

PAGE = """<meta charset=utf-8><title>报名</title><form action="/sent"><label>姓名 <input name=who></label><button>交表</button></form>
<button type=button onclick="alert('存好了');document.title='存了'">保存</button><button type=button onclick="window.open('/sent')">新窗口</button>"""


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((PAGE if self.path == "/" else "<meta charset=utf-8><title>收到</title><p>谢谢</p>").encode())

    def log_message(self, *_): ...


def test_a_form_is_filled_in_while_the_user_keeps_the_window(tmp_path):
    assert installed_browser(), "Chrome or Edge should be here"
    build(tmp_path)
    form, api = Form(tmp_path), Win32()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser, seen, over = Browser(tmp_path / "browser"), set(), threading.Event()
    try:
        api.activate(form.hwnd)
        until(lambda: api.foreground_hwnd() == form.hwnd, 5)

        def watch():
            while not over.is_set():
                seen.add(api.foreground_hwnd())
                time.sleep(0.005)

        watcher = threading.Thread(target=watch)
        watcher.start()
        page = browser.open(f"http://127.0.0.1:{server.server_port}/", lambda: False)

        def number(name):
            return next(i.id for i in browser.page.items.values() if i.name == name)

        assert page.title == "报名"
        did, page = browser.act([Step("click", number("保存"))], browser.page.items, lambda: False)
        assert not did.trouble and page.title == "存了"
        browser.act([Step("click", number("新窗口"))], browser.page.items, lambda: False)
        assert browser.page.title == "收到"
        browser.open(f"http://127.0.0.1:{server.server_port}/", lambda: False)
        did, page = browser.act([Step("fill", number("姓名"), "李四"), Step("click", number("交表"))], browser.page.items, lambda: False)
        assert not did.trouble and page.title == "收到" and "who=%E6%9D%8E%E5%9B%9B" in page.url
        over.set()
        watcher.join()
        strangers = {api.info(h).label for h in seen - {form.hwnd, 0}}
        assert not strangers, f"in front for a moment: {strangers}"
    finally:
        over.set()
        browser.close()
        form.close()
        server.shutdown()
