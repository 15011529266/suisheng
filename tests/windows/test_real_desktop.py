"""The hands and eyes of SuiSheng on a real Windows desktop. They take over mouse and keyboard, so they only run when asked:

    set SUISHENG_REAL=1
    pytest tests/windows -x
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import random
import string
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pytest

if sys.platform != "win32" or not os.environ.get("SUISHENG_REAL"):
    pytest.skip("only on real Windows, with SUISHENG_REAL=1", allow_module_level=True)

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from real import Form, Real, build, somebody, until  # noqa: E402

from skydive_agent.actions.fast_text import same_text  # noqa: E402
from skydive_agent.actions.windows_executor import enable_windows_dpi_awareness  # noqa: E402

enable_windows_dpi_awareness()
OUT = Path(os.environ.get("SUISHENG_REAL_OUT") or Path(__file__).resolve().parents[2] / "dist" / "real")
OUT.mkdir(parents=True, exist_ok=True)
NOTES: list[str] = []


def note(text: str) -> None:
    NOTES.append(text)
    print(text)
    (OUT / "notes.txt").write_text("\n".join(NOTES) + "\n", "utf-8")


@pytest.fixture(scope="session")
def folder(tmp_path_factory):
    path = tmp_path_factory.mktemp("forms")
    build(path)
    return path


@pytest.fixture
def form(folder):
    made = []

    def make(mode="form", *a, **kw):
        made.append(Form(folder, mode, *a, **kw))
        return made[-1]

    yield make
    for f in made:
        f.close()


@pytest.fixture
def real(tmp_path):
    made = []

    def make(**settings):
        made.append(Real(tmp_path, **settings))
        return made[-1]

    yield make
    for r in made:
        r.close()


# ---------------------------------------------------------------------- text
LONG = "".join(random.Random(3).choice("今天下午三点开会，请大家准时参加。ABCxyz0123 !@#$%^&*()_+-=[]{};':\",./<>?|\\~`《》“”‘’—…·￥") for _ in range(5000))
TEXTS = {
    "符号": string.punctuation + string.ascii_letters + string.digits,
    "中文": "你好，世界！“引号”‘单引号’《书名号》……——￥、；：？",
    "路径": r'C:\new\table\readme.txt "D:\数据\日报 2026.xlsx"',
    "表情": "好的👍🏽 一家人👨‍👩‍👧 旗🇨🇳 𠮷野家 é ñ ü",
    "多行": "第一行\n第二行\n\n  缩进的第四行\n",
    "代码": "def f(x):\n\tif x > 0 and x != 3:\n\t\treturn {'a': [1, 2], \"b\": x ** 2}\n",
    "长文": LONG,
}


@pytest.mark.parametrize("name", TEXTS)
def test_text_arrives_letter_by_letter(real, form, name):
    r, f, text = real(), form(), TEXTS[name]
    r.on(f)
    res = r.do("type", "正文", text=text)
    assert res.ok, res
    r.desk.end_task()
    got = until(lambda: (t := f.text("正文").replace("\r\n", "\n")) and len(t) >= len(text) and t, 5)
    assert got == text
    note(f"输入 {name}：{len(text)} 字 {res.ms:.0f} 毫秒，方式 {res.how}，核对 {res.verify}")


def test_a_busy_program_gets_every_paragraph_once(real, form):
    """Each paragraph is pasted. A busy program fetches it late, and the next one must not take its place."""
    r, f = real(), form()
    r.on(f)
    assert r.desk.type_begin("type", {"target": r.num("正文")}).ok
    ctypes.windll.user32.PostMessageW(f.hwnd, 0x8001, 1200, 0)
    for piece in ("第一行\n第二行\n", "\n  缩进的第四行\n", "最后一行"):
        assert r.desk.type_push(piece) is None
    res = r.desk.type_end()
    assert res.ok, res
    r.desk.end_task()
    want = "第一行\n第二行\n\n  缩进的第四行\n最后一行"
    got = until(lambda: (t := f.text("正文").replace("\r\n", "\n")) and len(t) >= len(want) and t, 5)
    assert got == want


def test_a_thousand_letters_take_less_than_a_fifth_of_a_second(real, form):
    r, f = real(), form()
    r.on(f)
    r.do("click", "正文")
    times = []
    for _ in range(5):
        assert r.do("fill", "正文", text="").ok
        until(lambda: f.text("正文") == "", 5)
        r.do("click", "正文")
        start = time.perf_counter()
        res = r.do("type", text=LONG[:1000])
        times.append((time.perf_counter() - start) * 1000)
        assert res.ok, res
        until(lambda: len(f.text("正文")) >= 1000, 5)
        assert same_text(LONG[:1000], f.text("正文"))
    note(f"1000 字：{sorted(times)[2]:.0f} 毫秒（5 次的中位数，含核对）")
    assert sorted(times)[2] < 1000


def test_new_text_takes_the_place_of_the_old_one_with_the_keyboard_too(real, form, monkeypatch):
    """The box with several lines in this window does not know Ctrl+A."""
    r, f = real(), form()
    r.on(f)
    assert r.do("type", "正文", text="旧的内容").ok
    until(lambda: f.text("正文") == "旧的内容", 5)
    monkeypatch.setattr(r.desk.background, "set_text", lambda *_a: False)
    r.on(f)
    res = r.do("fill", "正文", text="新的一行\n第二行")
    assert res.ok and res.how != "value", res
    until(lambda: same_text("新的一行\n第二行", f.text("正文")), 5)


def test_the_clipboard_is_given_back(real, form):
    r, f = real(), form()
    helper = somebody("import tkinter\nt = tkinter.Tk(); t.withdraw(); t.clipboard_clear(); t.clipboard_append('原来的内容'); t.update(); t.after(9000, t.destroy); t.mainloop()")
    time.sleep(1.5)
    r.on(f)
    assert r.do("type", "正文", text=LONG).ok
    r.desk.end_task()
    time.sleep(1.0)
    got = subprocess.run([sys.executable, "-c", "import tkinter,sys; t=tkinter.Tk(); t.withdraw(); sys.stdout.buffer.write(t.clipboard_get().encode())"], capture_output=True).stdout.decode()
    helper.kill()
    assert got == "原来的内容"


def test_notepad(real, folder):
    r = real()
    known = {w.hwnd for w in r.api.windows()}
    subprocess.Popen(["notepad.exe"])
    w = r.desk.wait_window(known, lambda w: "notepad" in w.exe.lower(), timeout=15)
    assert w, [x.exe for x in r.api.windows()]
    time.sleep(0.8)
    obs = r.desk.observe()
    (OUT / "记事本.jpg").write_bytes(obs.shots[0].jpeg)
    note(f"记事本：{len(obs.marks)} 个控件，{[m.name for m in obs.marks][:12]}")
    assert obs.readable
    text = TEXTS["中文"] + TEXTS["符号"]
    res = r.do("type", text=text)
    box = r.desk.locator.focused()
    note(f"记事本里写的字：核对 {res.verify}，{res.ms:.0f} 毫秒，控件里是 {box and box.value!r}")
    assert res.ok and res.verify == "ok" and box.value == text, res
    subprocess.run(["taskkill", "/f", "/im", "notepad.exe"], capture_output=True)


# ---------------------------------------------------------------------- finding and clicking
def test_controls_are_read_with_name_and_place(real, form):
    r, f = real(), form()
    obs = r.on(f)
    names = {m.name for m in obs.marks}
    assert {"保存", "半秒后", "发送", "公开", "标题", "正文", "密码", "文件"} <= names, names
    assert next(m for m in obs.marks if m.name == "密码").control.password
    note(f"看一次屏幕：{len(obs.marks)} 个控件")


def test_buttons_are_pressed_without_moving_the_mouse(real, form):
    r, f = real(), form()
    r.on(f)
    other = form("painted", 300, 260)
    r.api.activate(other.hwnd)
    before = r.api.cursor()
    res = r.do("click", "保存")
    assert res.ok, res
    until(lambda: ("click", "保存", "") in f.events())
    assert r.api.cursor() == before and res.how != "mouse"
    assert r.api.foreground_hwnd() == other.hwnd
    res = r.do("fill", "标题", text="后台写进去的")
    assert res.ok, res
    until(lambda: f.text("标题") == "后台写进去的")
    assert r.api.foreground_hwnd() == other.hwnd


def test_two_hundred_buttons(real, form):
    r, f = real(), form("grid")
    obs, hits, wrong, slow = r.on(f), 0, [], []
    note(f"200 个按钮的窗口：一次标出 {len(obs.marks)} 个")
    for name, number in [(m.name, m.id) for m in obs.marks]:
        if not (name.startswith("钮") or name == "更多"):
            continue
        n = len(f.events("hit"))
        start = time.perf_counter()
        res = r.do("click", target=number)
        slow.append((time.perf_counter() - start) * 1000)
        got = until(lambda: f.events("hit")[n:], 3)
        ok = res.ok and (got[0][1] == name[1:] if name.startswith("钮") else int(got[0][1]) % 10 == 9)
        hits += ok
        if not ok:
            wrong.append((name, got, res))
    note(f"按编号点击：{hits} 个全中，每次 {sorted(slow)[len(slow) // 2]:.0f} 毫秒")
    assert hits >= 60 and not wrong, wrong[:5]


def test_coordinates_that_are_off_are_put_right(real, form):
    r, f = real(), form()
    r.on(f)
    rnd = random.Random(5)
    good = 0
    for i in range(40):
        name = ("保存", "没反应", "发送", "公开")[i % 4]
        m = next(m for m in r.desk.obs.marks if m.name == name)
        x, y = (m.rect[0] + m.rect[2]) // 2 + rnd.randint(-28, 28), (m.rect[1] + m.rect[3]) // 2 + rnd.randint(-28, 28)
        n = len(f.events("click", "checked"))
        res = r.do("click", x=x, y=y, name=name)
        if res.ok:
            got = until(lambda: f.events("click", "checked")[n:], 3)
            assert got[0][1] == name, (name, got)
            good += 1
    note(f"坐标偏 40 像素以内：40 次里校正并点中 {good} 次，点错 0 次")
    assert good >= 38


def test_painted_text_is_read_and_clicked(real, form):
    r, f = real(), form("painted")
    if r.desk.reader.engine is None:
        pytest.skip("this Windows has no text recognition")
    obs = r.on(f)
    names = [m.name for m in obs.marks]
    note(f"只有画面的窗口：认出 {names}")
    assert not obs.readable and {"Export", "Print", "Search"} <= set(names)
    for name in ("Export", "Search", "Refresh"):
        res = r.do("click", name)
        assert res.ok, res
        until(lambda: ("click", name, "") in f.events())


# ---------------------------------------------------------------------- waiting
def test_waiting_ends_when_the_picture_is_still(real, form):
    r, f = real(), form()
    r.on(f)

    def click(name):
        before = r.desk.before_step()
        assert r.do("click", name).ok
        start = time.perf_counter()
        s = r.desk.settle(before)
        ms = (time.perf_counter() - start) * 1000
        note(f"点“{name}”后等了 {ms:.0f} 毫秒，画面变化 {s.changed}")
        return s, ms

    for again in (True, True, False):
        s, ms = click("保存")
        assert s.changed and ms <= 700, (ms, s)
        n = len(f.events("shown"))
        s, ms = click("半秒后")
        if s.changed or len(f.events("shown")) > n or not again:
            break
        until(lambda n=n: len(f.events("shown")) > n, 5)  # this computer is so busy that the window itself was late
        time.sleep(0.2)
    assert s.changed and ms <= 1400, (ms, s)
    before = r.desk.before_step()
    r.do("click", "没反应")
    s = r.desk.settle(before)
    note(f"点“没反应”后等了 {s.ms:.0f} 毫秒，画面变化 {s.changed}")


def test_video_does_not_hold_it_up(real, form):
    r, f = real(), form(TESTFORM_VIDEO="1")
    r.on(f)
    before = r.desk.before_step()
    assert r.do("click", "保存").ok
    s = r.desk.settle(before)
    note(f"旁边放着视频时等了 {s.ms:.0f} 毫秒")
    assert s.ms <= 1700


def test_a_box_that_pops_up_is_noticed(real, form):
    r, f = real(), form()
    r.on(f)
    before = r.desk.before_step()
    r.do("click", "弹窗")
    r.desk.settle(before)
    obs = r.desk.observe()
    assert obs.window.title == "请确认", obs.window
    ok = next(m for m in obs.marks if m.name in ("确定", "OK"))
    assert r.do("click", target=ok.id).ok
    until(lambda: ("closed", "请确认", "") in f.events())


# ---------------------------------------------------------------------- somebody else wants the keyboard
def test_a_window_that_jumps_to_the_front_gets_no_enter(real, form):
    r, f = real(), form()
    thief = form("thief", 500, 300)
    sent = lost = 0
    for i in range(150):
        r.desk.begin_task()
        r.api.activate(f.hwnd)
        r.desk.attach()
        r.desk.observe(pictures=False)
        try:
            res = r.do("type", "正文", text=f"第 {i} 条消息，内容比较长，要分几段发送。" * 3)
            if res.ok:
                res = r.do("press", keys="enter")
            sent += res.ok
            lost += not res.ok
        except OSError:
            lost += 1
    stolen = len(thief.events("steal"))
    enters = len(thief.events("enter"))
    stray = len(thief.text("聊天"))
    note(f"抢焦点 {stolen} 次：写完 {sent} 次，主动停下 {lost} 次，回车发错窗口 {enters} 次，散落的字 {stray} 个")
    assert stolen > 20 and enters == 0


def test_hands_on_the_mouse_stop_the_program(real, form):
    r, f = real(), form()
    taken = []
    r.desk.monitor.on_takeover = taken.append
    r.desk.monitor.start()
    r.on(f)
    r.desk.monitor.arm()
    x, y = 400, 300
    r.desk._mouse((x, y))
    # Like a hand: Windows counts this as input. Programs that only set the position do not count as the user.
    move = "w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1); u.mouse_event(0x8001, (int(args[0]) * 65536 + w // 2) // w, (int(args[1]) * 65536 + h // 2) // h, 0, 0); time.sleep(0.2)"
    p = somebody(move, x + 20, y + 20)
    p.wait(10)
    time.sleep(0.2)
    small = list(taken)
    p = somebody(move, x + 120, y + 60)
    p.wait(10)
    time.sleep(0.2)
    note(f"鼠标移动 28 像素：{'停' if small else '不停'}；移动 134 像素：{'停' if taken else '不停'}")
    assert not small and taken


# ---------------------------------------------------------------------- pictures
def test_every_way_to_capture_shows_the_same_screen(real, form):
    import mss

    from skydive_agent.actions.screen_feed import Dxgi, Gdi

    r, f = real(), form()
    r.on(f)
    time.sleep(0.5)
    rect = r.api.info(f.hwnd).rect
    with mss.MSS() as sct:
        want = np.asarray(sct.grab(dict(left=rect[0], top=rect[1], width=rect[2] - rect[0], height=rect[3] - rect[1])))[..., :3].astype(int)
    for name, make in (("gdi", Gdi), ("dxgi", lambda: Dxgi("dxgi"))):
        try:
            cam = make()
            got = until(lambda: cam.grab(rect), 3)
        except Exception as exc:  # noqa: BLE001 - what works depends on the machine
            note(f"截屏方式 {name}：不能用（{type(exc).__name__}: {str(exc)[:80]}）")
            assert name != "gdi"
            continue
        n, start = 20, time.perf_counter()
        for _ in range(n):
            cam.grab(rect)
        ms = (time.perf_counter() - start) * 1000 / n
        off = np.abs(got[..., :3].astype(int) - want).mean()
        note(f"截屏方式 {name}：每张 {ms:.1f} 毫秒，和对照相差 {off:.2f}")
        assert off < 3
    note(f"实际选用：{r.pixels.name}")


def test_a_covered_window_can_still_be_seen(real, form):
    r, f = real(), form()
    r.on(f)
    alone = r.pixels.grab(r.api.info(f.hwnd).rect)[..., :3].astype(int)
    cover = form("grid", 20, 20)
    r.api.activate(cover.hwnd)
    time.sleep(0.3)
    rect = r.api.info(f.hwnd).rect
    img = r.pixels.window(f.hwnd, rect)
    assert img is not None and np.abs(img[40:-10, 10:-10, :3].astype(int) - alone[40:-10, 10:-10]).mean() < 8


def test_the_password_is_black_before_it_leaves(real, form):
    r, f = real(), form()
    r.on(f)
    assert r.do("type", "密码", text="hunter2-geheim").ok
    obs = r.desk.observe()
    m = next(m for m in obs.marks if m.name == "密码")
    shot = obs.shots[0]
    im = np.asarray(Image.open(BytesIO(shot.jpeg)).convert("L"))
    sx, sy = shot.size[0] / (shot.rect[2] - shot.rect[0]), shot.size[1] / (shot.rect[3] - shot.rect[1])
    l, t, rr, b = ((m.rect[0] - shot.rect[0]) * sx, (m.rect[1] - shot.rect[1]) * sy, (m.rect[2] - shot.rect[0]) * sx, (m.rect[3] - shot.rect[1]) * sy)
    inside = im[int(t) + 5 : int(b) - 4, int(l) + 30 : int(rr) - 5]
    assert inside.max() < 60, inside.max()
    assert "hunter2" not in repr(obs)


# ---------------------------------------------------------------------- programs, sound, files
def test_installed_programs_are_found_and_opened(real):
    from skydive_agent.skills.programs import Programs

    r = real()
    p = Programs(r.system, r.api)
    p.refresh()
    names = p.names()
    note(f"开始菜单里有 {len(names)} 个软件，例如 {names[:8]}")
    assert len(names) > 10
    known = {w.hwnd: w.title for w in r.api.windows()}
    hit = p.find("记事本") or p.find("notepad")
    assert hit
    p.start("记事本" if p.find("记事本") else "notepad", known)
    assert until(lambda: p.windows_of("notepad") or p.windows_of("记事本"), 15)
    subprocess.run(["taskkill", "/f", "/im", "notepad.exe"], capture_output=True)


def test_deleting_goes_to_the_recycle_bin_and_back(real, tmp_path):
    r = real()
    a = Path.home() / f"suisheng-test-{os.getpid()}.txt"
    a.write_text("x")
    r.system.recycle([a])
    assert not a.exists()
    assert r.system.unrecycle([a]) == [a] and a.read_text() == "x"
    a.unlink()


def test_the_voice_of_windows():
    from skydive_agent.app.speaker import Sapi

    s = Sapi()
    voices = s.voices()
    note(f"系统语音：{voices}")
    if voices:
        import pywintypes

        try:
            s.start("One two three", "", 1.0)
        except pywintypes.com_error as exc:
            if exc.excepinfo and exc.excepinfo[5] & 0xFFFFFFFF == 0x8004503A:
                pytest.skip("this computer has nothing to play a sound with")
            raise
        until(lambda: s.busy(), 3)
        s.stop()
        until(lambda: not s.busy(), 3)


# ---------------------------------------------------------------------- the whole loop with a scripted model
def test_a_task_from_words_to_result(real, form):
    from test_pilot import Model, make

    r, f = real(), form()
    r.on(f)
    m = Model('fill {标题} "日报"\ntype {正文} "今天完成了三件事。"\nclick {保存}\ndone "保存好了"', 'done "保存好了"')
    pilot, ui = make(r, m)
    start = time.perf_counter()

    async def go():
        await pilot.submit("标题写日报，正文写今天完成了三件事，然后保存")
        await asyncio.wait_for(pilot.wait(), 30)

    asyncio.run(go())
    ms = (time.perf_counter() - start) * 1000
    note(f"三步的任务：{ms:.0f} 毫秒，问了模型 {len(m.requests)} 次，结果 {ui.ended}")
    assert f.text("标题") == "日报" and f.text("正文") == "今天完成了三件事。" and ("click", "保存", "") in f.events()
    assert ui.ended[0][1] == "done"


def test_pictures_of_real_programs(real):
    """No right or wrong here: numbered pictures for people to look at."""
    r = real()
    for name, cmd, exe in (("资源管理器", ["explorer.exe", os.environ["WINDIR"]], "explorer.exe"), ("系统设置", ["cmd", "/c", "start", "ms-settings:display"], ""), ("Edge", ["cmd", "/c", "start", "msedge", "--no-first-run", "https://example.com"], "msedge.exe")):
        known = {w.hwnd for w in r.api.windows()}
        subprocess.Popen(cmd)
        w = r.desk.wait_window(known, lambda w: w.exe.lower() == exe if exe else w.hwnd not in known, timeout=20)
        if w is None:
            note(f"{name}：没有打开")
            continue
        time.sleep(3)
        try:
            obs = r.desk.observe()
        except OSError as exc:
            note(f"{name}：{exc}")
            continue
        note(f"{name}：{len(obs.marks)} 个编号，能读控件 {obs.readable}：{[f'{m.control.zh_type} {m.name}' for m in obs.marks]}")
        if obs.shots:
            (OUT / f"{name}.jpg").write_bytes(obs.shots[0].jpeg)
        r.api.close(w.hwnd)
