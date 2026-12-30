"""SuiSheng's own windows on a real Windows: they leave the keyboard alone, let clicks through and stay out of pictures.

Runs in the same way as test_real_desktop.py. The engine behind the windows is the simulated one of the other tests.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

import pytest

if sys.platform != "win32" or not os.environ.get("SUISHENG_REAL"):
    pytest.skip("only on real Windows, with SUISHENG_REAL=1", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "windows"), str(ROOT / "tests"), str(ROOT / "windows")]

import tkinter as tk  # noqa: E402

import canvas as canvas_module  # noqa: E402
import look as lk  # noqa: E402
import numpy as np  # noqa: E402
import suisheng  # noqa: E402
from real import Form, build, somebody  # noqa: E402
from test_app import Program  # noqa: E402
from test_real_desktop import OUT, note  # noqa: E402

from skydive_agent.app import startup  # noqa: E402
from skydive_agent.app.engine import Entry  # noqa: E402
from skydive_agent.app.settings import Settings  # noqa: E402

u32 = ctypes.windll.user32


class Stage:
    """Our program in this process, the test window in another one."""

    def __init__(self, folder: Path, monkeypatch) -> None:
        build(folder)
        self.root = suisheng.window()
        self.root.withdraw()
        s = Settings()
        s.theme = "light"
        self.prog = Program(folder / "data", monkeypatch, settings=s)
        self.app = suisheng.App(self.root, engine=self.prog.engine)
        self.app.events = self.prog.events
        self.bad: list[object] = []
        self.app._trouble = lambda *a: self.bad.append(a[1])  # type: ignore[method-assign]
        self.root.report_callback_exception = self.app._trouble
        self.form = Form(folder, "form", 40, 40)
        self.app.pump()
        self.spin(0.6)
        self.front()

    def spin(self, seconds: float = 0.3) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.004)

    def front(self) -> None:
        self.prog_front = u32.SetForegroundWindow(self.form.hwnd)
        self.spin(0.3)
        assert u32.GetForegroundWindow() == self.form.hwnd

    def click(self, x: float, y: float) -> None:
        u32.SetCursorPos(int(x), int(y))
        u32.mouse_event(2, 0, 0, 0, 0)
        self.spin(0.08)
        u32.mouse_event(4, 0, 0, 0, 0)
        self.spin(0.3)

    def middle(self, w: tk.Misc) -> tuple[int, int]:
        return w.winfo_rootx() + w.winfo_width() // 2, w.winfo_rooty() + w.winfo_height() // 2

    def in_front(self) -> bool:
        return u32.GetForegroundWindow() == self.form.hwnd

    def place(self, name: str) -> tuple[int, int, int, int]:
        """Where a button of the test window is on the screen."""
        x, y, w, h = {"保存": (100, 390, 90, 32), "发送": (600, 390, 90, 32), "没反应": (400, 390, 90, 32)}[name]
        p = (ctypes.c_long * 2)(x, y)
        u32.ClientToScreen(self.form.hwnd, p)
        return p[0], p[1], p[0] + w, p[1] + h


@pytest.fixture
def stage(tmp_path, monkeypatch):
    s = Stage(tmp_path, monkeypatch)
    yield s
    s.form.close()
    s.app.quit()
    assert not s.bad, s.bad


def test_the_bar_leaves_the_keyboard_where_it_is(stage):
    b = stage.app.bar
    stage.click(*stage.middle(b.mic_btn))
    assert stage.prog.mic.is_open and stage.in_front(), "microphone button"
    stage.click(*stage.middle(b.mode_btn))
    assert b._menu is not None and stage.in_front(), "menu"
    stage.click(*stage.place("没反应")[:2])
    assert b._menu is None and stage.in_front()
    stage.app.cards.answer("这是回答")
    stage.spin(0.6)
    assert stage.in_front(), "card"
    stage.click(*stage.middle(b.holder))
    assert b.typing and not stage.in_front(), "the input box is the only place that takes it"
    b.box.insert(0, "音量调到 40%")
    b._submit()
    stage.spin(0.6)
    assert stage.prog.system.volume == 40


def test_clicks_pass_through_the_drawings(stage):
    box = stage.place("保存")
    stage.app.canvas.add("circle", box, "点这里", 1, stage.form.hwnd)
    stage.app.canvas.numbers([(1, box)], stage.form.hwnd)
    stage.spin(0.6)
    assert stage.in_front()
    stage.click((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    assert ("click", "保存", "") in stage.form.events()
    n = len(stage.form.events("click"))
    stage.app.canvas.add("circle", stage.place("发送"), "", 2, stage.form.hwnd)
    stage.spin(0.5)
    points = canvas_module.loop_points(stage.place("没反应"), -10)  # a line right across the button
    stage.app.canvas.add("circle", tuple(v + d for v, d in zip(stage.place("没反应"), (12, 12, -12, -12))), "", 3, stage.form.hwnd)
    stage.spin(0.5)
    stage.click(*points[10])
    assert len(stage.form.events("click")) == n + 1


def test_drawings_and_bar_are_not_in_pictures(stage):
    import mss

    from skydive_agent.actions.screen_feed import Dxgi, Gdi

    stage.app.bar.hide()
    stage.spin(0.4)
    rect = stage.place("保存")
    area = (rect[0] - 30, rect[1] - 40, rect[2] + 200, rect[3] + 120)

    def shot() -> dict[str, np.ndarray]:
        out = {"gdi": Gdi().grab(area)}
        for name in ("dxgi", "winrt"):  # the second one is what programs that record the screen use
            try:
                cam = Dxgi(name)
                end = time.monotonic() + 2
                while (img := cam.grab(area)) is None and time.monotonic() < end:
                    stage.spin(0.05)
                if img is not None:
                    out[name] = img
                cam.close()
            except Exception as exc:  # noqa: BLE001
                note(f"截屏方式 {name} 不能用：{type(exc).__name__}")
        with mss.MSS() as sct:
            out["mss"] = np.asarray(sct.grab(dict(left=area[0], top=area[1], width=area[2] - area[0], height=area[3] - area[1])))
        return out

    before = shot()
    stage.app.bar.show()
    stage.app.canvas.add("circle", rect, "点这里", 1, stage.form.hwnd)
    stage.app.canvas.add("highlight", rect, "", 0, stage.form.hwnd)
    stage.spin(0.8)
    assert stage.app.canvas.kept_out and stage.app.bar.win.kept_out
    after = shot()
    for name in before:
        if name in after:
            diff = float(np.abs(before[name][..., :3].astype(int) - after[name][..., :3].astype(int)).mean())
            note(f"画了圈以后，{name} 截图的变化：{diff:.3f}")
            assert diff < 0.5, name
    # the same with drawings that may be recorded: now they have to be there
    stage.app.canvas.set_hidden(False)
    stage.spin(0.4)
    from PIL import Image

    img = Gdi().grab((0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)))
    Image.fromarray(img[..., [2, 1, 0]]).save(OUT / "画圈.png")
    assert float(np.abs(before["gdi"][..., :3].astype(int) - Gdi().grab(area)[..., :3].astype(int)).mean()) > 1


def test_a_circle_follows_the_window(stage):
    ink = stage.app.canvas
    ink.add("circle", stage.place("保存"), "", 1, stage.form.hwnd)
    stage.spin(0.5)
    c, tag = ink._layers["ink"].c, ink.marks[0].tag
    at = c.bbox(tag)
    u32.SetWindowPos(stage.form.hwnd, 0, 100, 90, 0, 0, 0x15)
    stage.spin(0.4)
    now = c.bbox(tag)
    assert (now[0] - at[0], now[1] - at[1]) == (60, 50)
    u32.ShowWindow(stage.form.hwnd, 6)
    stage.spin(0.4)
    assert c.itemcget(c.find_withtag(tag)[0], "state") == "hidden"


def test_the_bar_makes_way_for_a_film_and_not_for_a_maximized_window(stage):
    bar = stage.app.bar
    wait = lambda what, s=4.0: next((True for _ in range(int(s / 0.1)) if (stage.spin(0.1), what())[1]), False)  # noqa: E731
    film = somebody("import tkinter as tk; r = tk.Tk(); r.overrideredirect(True); r.title('film'); r.configure(bg='black'); r.geometry(f'{r.winfo_screenwidth()}x{r.winfo_screenheight()}+0+0'); r.after(9000, r.destroy); r.mainloop()")
    try:
        assert wait(lambda: u32.FindWindowW(None, "film"), 6)
        hwnd = u32.FindWindowW(None, "film")
        u32.SetForegroundWindow(hwnd)
        assert wait(lambda: not bar.win.winfo_viewable()), f"in front: {u32.GetForegroundWindow()}, film: {hwnd}, {lk.window_rect(hwnd)}"
        stage.app.does("mic")
        assert wait(lambda: bar.win.winfo_viewable() and bar.mic == "on")
        stage.app.does("mic")
        assert wait(lambda: not bar.win.winfo_viewable())
    finally:
        film.kill()
        film.wait()
    assert wait(lambda: bar.win.winfo_viewable())
    stage.front()
    u32.ShowWindow(stage.form.hwnd, 3)
    stage.spin(1.2)
    assert bar.win.winfo_viewable() and not lk.screen_taken(bar.rect())


def test_the_small_bar_opens_under_the_pointer_and_leaves_the_keyboard_alone(stage):
    bar = stage.app.bar
    u32.SetCursorPos(5, 5)
    stage.prog.engine.history = [Entry("以前做过")]
    bar._busy_at -= 60
    bar._over_at -= 60
    stage.spin(0.5)
    left, top, right, bottom = lk.window_rect(lk.handle(bar.win))
    assert bar.small and right - left < stage.app.look.sp(70), (left, right)
    stage.click(*stage.middle(bar.mic_btn))
    assert not bar.small and stage.prog.mic.is_open and stage.in_front()
    now = lk.window_rect(lk.handle(bar.win))
    u32.SetCursorPos(5, 5)
    assert now[0] == left and now[2] - now[0] > stage.app.look.sp(500)


def test_opening_together_with_windows(monkeypatch, tmp_path):
    import winreg

    exe = tmp_path / "随 声" / "SuiSheng.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setattr(startup, "NAME", "SuiShengTest")
    monkeypatch.setenv("SUISHENG_EXE", str(exe))
    assert not startup.is_on()
    try:
        assert startup.switch(True) and startup.is_on()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup._RUN) as key:
            assert winreg.QueryValueEx(key, "SuiShengTest")[0] == f'"{exe}" --quiet'
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, startup._ALLOWED) as key:  # switched off in the Task Manager
            winreg.SetValueEx(key, "SuiShengTest", 0, winreg.REG_BINARY, bytes([3, *[0] * 11]))
        assert not startup.is_on()
        assert startup.switch(True)
    finally:
        assert not startup.switch(False)


def test_only_one_copy_runs():
    a, b = suisheng.OneCopy("SuiShengTest"), suisheng.OneCopy("SuiShengTest")
    b.call()
    assert a.first and not b.first and a.called() and not a.called()


def test_the_look_of_it(stage):
    """A picture for people to look at. Our windows are let into it for once."""
    from PIL import Image

    stage.app.cards.answer("条件格式在“开始”选项卡里，已经圈出来了。")
    stage.app.canvas.set_hidden(False)
    stage.app.canvas.add("circle", stage.place("保存"), "点这里保存", 1, stage.form.hwnd)
    stage.app.canvas.add("arrow", stage.place("发送"), "最后点发送", 2, stage.form.hwnd)
    stage.spin(0.8)
    for w in stage.root.winfo_children():
        if isinstance(w, tk.Toplevel):
            u32.SetWindowDisplayAffinity(lk.handle(w), 0)
    stage.spin(0.3)
    from skydive_agent.actions.screen_feed import Gdi

    img = Gdi().grab((0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)))
    Image.fromarray(img[..., [2, 1, 0]]).save(OUT / "界面.png")
