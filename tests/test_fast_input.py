"""Text input, clipboard loan, focus guard and takeover, on a simulated desktop."""
from __future__ import annotations

import random

import pytest
from fake_desktop import Control, FakeClipboard, FakeDesktop, Window, notepad, wechat

from skydive_agent.actions.clipboard import CF_UNICODETEXT, ClipboardLoan, encode_text, is_copyable
from skydive_agent.actions.fast_text import TextStream, TextWriter, bursts, target_kind, verify_insert
from skydive_agent.actions.focus_guard import FocusGuard, FocusLost
from skydive_agent.actions.takeover import TAKEOVER_MESSAGE, TakeoverMonitor
from skydive_agent.actions.win32 import VK_RETURN, Key, Mouse, text_events

SYMBOLS = "".join(chr(c) for c in range(32, 127))
SAMPLES = ["你好，世界", "Hello, World!", SYMBOLS, "“引号”‘单’——…《》【】￥", r"C:\new\table\readme.txt", "😀👨‍👩‍👧🇨🇳👍🏽é", " 前后空格 "]


def setup(window: Window, **kw):
    desk = FakeDesktop([window], **kw)
    guard = FocusGuard(desk)
    guard.arm()
    loan = ClipboardLoan(desk.board)
    return desk, guard, TextWriter(desk, guard, loan, sleep=desk.sleep), loan


# ------------------------------------------------------------------ writing
@pytest.mark.parametrize("text", SAMPLES)
@pytest.mark.parametrize("kind", ["normal", "terminal", "password", "editor", "chat"])
def test_every_character_arrives(text, kind):
    desk, _, writer, _ = setup(notepad())
    res = writer.write(text, kind=kind)
    assert res.ok and res.sent == len(text)
    assert desk.front().focus.text == text


def test_long_text_is_pasted_and_the_clipboard_comes_back():
    desk, _, writer, loan = setup(notepad())
    desk.board = FakeClipboard([(CF_UNICODETEXT, encode_text("用户原来复制的内容"))])
    loan.board = desk.board
    text = "第一行，今天开会。\n第二行\n" * 400
    res = writer.write(text)
    assert res.ok and res.method == "paste" and desk.front().focus.text == text
    assert desk.board.private  # kept out of the clipboard history
    assert len(desk.calls) == 1  # one chord, no typing
    writer.settle()
    assert desk.board.get_text() == "用户原来复制的内容"


def test_clipboard_that_cannot_be_restored_is_left_alone():
    desk, _, writer, loan = setup(notepad())
    desk.board = loan.board = FakeClipboard(restorable=False)
    before = desk.board.seq
    text = "很长的一段文字。" * 60 + "\n第二段"
    res = writer.write(text)
    assert res.ok and res.method == "keys" and desk.front().focus.text == text and desk.board.seq == before


def test_something_the_user_copied_meanwhile_is_not_overwritten():
    desk, _, writer, loan = setup(notepad())
    writer.write("第一行\n第二行")
    desk.board.put_text("用户刚复制的")
    writer.settle()
    assert desk.board.get_text() == "用户刚复制的"


@pytest.mark.parametrize("busy, watcher", [(0.8, 0), (0.0, 77)])
def test_the_clipboard_waits_for_a_busy_program(busy, watcher):
    """Ctrl+V only asks a program to paste. What it finds there later must still be the right text."""
    desk, _, writer, loan = setup(notepad())
    desk.front().busy, desk.watcher = busy, watcher
    desk.board.put_text("用户原来复制的内容")
    stream = TextStream(writer)
    for piece in ("第一行\n第二行", "\n\n  缩进的第四行", "\n最后一行"):
        assert stream.push(piece) is None
    assert stream.push("", final=True).ok
    writer.settle()  # too early for the last piece: it is given back later
    desk.sleep(1.0)
    assert desk.front().focus.text == "第一行\n第二行\n\n  缩进的第四行\n最后一行"
    writer.settle()
    assert desk.board.get_text() == "用户原来复制的内容"


def test_a_program_that_does_not_paste_at_all_is_noticed():
    desk, _, writer, _ = setup(notepad())
    desk.front().busy = 60.0
    stream = TextStream(writer)
    assert stream.push("第一行\n第二行\n第三行") is None
    res = stream.push("\n第四行", final=True)
    assert not res.ok and "没有收下" in res.error
    writer.settle(last=True)
    assert desk.board.get_text() == ""


@pytest.mark.parametrize("fmt, name, verdict", [
    (CF_UNICODETEXT, "", True), (2, "", None), (0xC001, "HTML Format", True), (0xC002, "Ole Private Data", None),
    (0xC003, "Embed Source", False), (0xC004, "Biff12", False), (14, "", False),
])
def test_which_formats_can_be_restored(fmt, name, verdict):
    assert is_copyable(fmt, name) is verdict


def test_partly_accepted_input_is_completed():
    desk, _, writer, _ = setup(notepad())
    rng, turn = random.Random(3), iter(range(10**6))
    desk.accept = lambda n: 0 if next(turn) % 3 == 0 else rng.randint(1, n)
    text = "".join(SAMPLES)
    assert writer.write(text).ok
    assert desk.front().focus.text == text


def test_refused_input_is_reported():
    desk, _, writer, _ = setup(notepad())
    desk.accept = lambda n: 0
    res = writer.write("abc")
    assert not res.ok and "0/" in res.error and desk.front().focus.text == ""


def test_bursts_keep_emoji_together():
    text = "👨‍👩‍👧" * 20 + "👍🏽" * 20 + "🇨🇳" * 20 + "e\u0301" * 40
    for size in (1, 7, 48):
        parts = bursts(text, size)
        assert "".join(parts) == text
        assert all(p[0] not in "\u200d\u0301" and not "\U0001f3fb" <= p[0] <= "\U0001f3ff" for p in parts)
    assert all(text_events(p) for p in bursts(text))


def test_multi_line_chat_text_never_sends():
    desk, _, writer, loan = setup(wechat())
    assert writer.write("第一行\n第二行", kind="chat").ok
    desk.board = loan.board = FakeClipboard(restorable=False)
    assert writer.write("\n第三行", kind="chat").method == "keys"  # Shift+Enter instead of Enter
    assert desk.front().sent == [] and desk.front().focus.text == "第一行\n第二行\n第三行"


def test_streamed_text_equals_the_whole():
    rng = random.Random(5)
    text = "今天下午三点开会。\n地点：C:\\new\\会议室 A\n\n参会人：😀👨‍👩‍👧、张三\n" * 6
    for kind in ("normal", "editor", "chat"):
        desk, _, writer, _ = setup(notepad())
        stream, i = TextStream(writer, kind=kind), 0
        while i < len(text):
            n = rng.randint(1, 12)
            assert stream.push(text[i : i + n]) is None
            i += n
        assert stream.push("", final=True).ok
        assert desk.front().focus.text == text


def test_streaming_starts_before_the_end():
    desk, _, writer, _ = setup(notepad())
    stream = TextStream(writer)
    stream.push("今天下午")
    assert desk.front().focus.text == "今天下午"


@pytest.mark.parametrize("exe, cls, kind", [
    ("notepad.exe", "Notepad", "normal"), ("windowsterminal.exe", "CASCADIA_HOSTING_WINDOW_CLASS", "terminal"),
    ("Code.exe", "Chrome_WidgetWin_1", "editor"), ("Weixin.exe", "Qt51514QWindowIcon", "chat"),
])
def test_target_kinds(exe, cls, kind):
    assert target_kind(exe, cls) == kind
    assert target_kind(exe, cls, password=True) == "password"


@pytest.mark.parametrize("before, after, text, verdict", [
    ("", "日报", "日报", "ok"), ("abc", "abc日报", "日报", "ok"), ("abc", "ab日报c", "日报", "ok"), ("", "日", "日报", "mismatch"),
    ("", "日报日报", "日报", "mismatch"), ("", None, "日报", "unknown"), ("", "a\r\nb", "a\nb", "ok"), ("", "日报\n", "日报", "ok"),
    (None, "xx日报", "日报", "ok"),
])
def test_verification(before, after, text, verdict):
    assert verify_insert(before, after, text) == verdict


# ------------------------------------------------------------------ stolen focus
def test_a_popup_stops_typing_before_the_next_burst():
    desk, _, writer, _ = setup(notepad())
    chat = wechat()

    def steal(d: FakeDesktop, events) -> None:
        if len(d.calls) == 2:
            d.popup(chat)

    desk.before_send.append(steal)
    res = writer.write("一二三四五六七八九十" * 15)
    assert not res.ok and isinstance(res.lost, FocusLost) and "微信" in res.error
    assert chat.sent == [] and len(chat.focus.text) <= 48  # at most the burst that was already on its way


def test_enter_is_never_sent_into_the_wrong_window():
    """1000 random popups: before the check, between check and key, in the middle of the text."""
    rng = random.Random(11)
    stray = 0
    for _ in range(1000):
        pad, chat = notepad(), wechat()
        desk, guard, writer, _ = setup(pad)
        moment = rng.randint(0, 6)

        def steal(d: FakeDesktop, events, moment=moment, chat=chat) -> None:
            if len(d.calls) == moment and chat not in d.stack:
                d.popup(chat)

        desk.before_send.append(steal)
        text = "".join(rng.choice("天地玄黄abc 123") for _ in range(rng.randint(1, 190)))
        res = writer.write(text)
        entered = writer.press([VK_RETURN], peer=True) if res.ok else None
        if chat.focus.text:
            stray += 1
            assert (res.lost or (entered and entered.lost)) is not None  # noticed and reported
        assert "\n" not in chat.focus.text
        if chat.sent:
            # Only possible when the popup wins the race inside the injection call itself.
            assert entered is not None and entered.ok and chat.sent == [""]
    assert stray > 0


def test_guard_messages_and_own_window():
    desk, guard, writer, _ = setup(notepad())
    bar = desk.popup(Window(99, "随声", "suisheng.exe", (0, 0, 100, 50)))
    guard.own_windows = lambda: [bar.hwnd]
    with pytest.raises(FocusLost) as err:
        guard.check_keys()
    assert err.value.own and "输入框" in str(err.value)
    desk.close(bar.hwnd)
    guard.check_keys()
    desk.close(10)
    with pytest.raises(FocusLost, match="已经关闭"):
        guard.check_keys()


def test_switching_the_chat_partner_is_noticed():
    chat = wechat(peer="张三")
    desk = FakeDesktop([chat])
    guard = FocusGuard(desk, peer_probe=lambda hwnd: getattr(desk.win(hwnd), "peer", None))
    guard.arm()
    writer = TextWriter(desk, guard)
    assert writer.write("你好", kind="chat").ok
    chat.peer = "公司大群"
    res = writer.press([VK_RETURN], peer=True)
    assert not res.ok and res.lost.reason == "peer" and chat.sent == []


def test_moving_the_focus_inside_the_window_is_noticed():
    pad = notepad()
    pad.controls.append(Control("edit", "查找", (110, 110, 300, 140)))
    desk, guard, writer, _ = setup(pad)
    pad.focus = pad.controls[1]
    res = writer.write("abc")
    assert not res.ok and res.lost.reason == "focus" and pad.controls[1].text == ""
    guard.refocus()
    assert writer.write("abc").ok and pad.controls[1].text == "abc"


def test_clicks_are_checked_against_the_window_on_top():
    desk, guard, _, _ = setup(notepad())
    guard.check_point(500, 400)
    menu = Window(11, "菜单", "notepad.exe", (300, 300, 400, 500), owner=10)
    desk.popup(menu)
    guard.check_point(350, 350)  # a menu of the same window is fine
    desk.close(11)
    desk.popup(wechat())
    with pytest.raises(FocusLost, match="挡在了"):
        guard.check_point(500, 400)


# ------------------------------------------------------------------ takeover
def monitor(scale: float = 1.0):
    desk = FakeDesktop([notepad()], scale=scale)
    hits: list = []
    mon = TakeoverMonitor(desk, hits.append, clock=desk.clock)
    with mon.program_input():
        desk.send([Mouse(500, 400)])
    desk.sleep(0.1)
    return desk, mon, hits


@pytest.mark.parametrize("scale, distance, taken", [(1.0, 30, False), (1.0, 40, False), (1.0, 41, True), (1.0, 50, True), (1.5, 50, False), (1.5, 61, True), (2.0, 79, False), (2.0, 81, True)])
def test_moving_the_mouse_takes_over(scale, distance, taken):
    desk, mon, hits = monitor(scale)
    desk.user_moves(500 + distance, 400)
    assert (mon.poll() is not None) is taken
    assert [h.message for h in hits] == ([TAKEOVER_MESSAGE] if taken else [])
    assert TAKEOVER_MESSAGE == "检测到你接管了鼠标，随时告诉我继续"


def test_small_moves_add_up_and_it_fires_once():
    desk, mon, hits = monitor()
    for step in (15, 30, 45, 200):
        desk.user_moves(500, 400 + step)
        mon.poll()
        desk.sleep(0.01)
    assert len(hits) == 1 and hits[0].kind == "mouse"
    mon.resume()
    assert mon.poll() is None
    desk.user_moves(500, 700)
    assert mon.poll() is not None


def test_our_own_moves_and_windows_moving_the_pointer_do_not_count():
    desk, mon, hits = monitor()
    with mon.program_input():
        desk.send([Mouse(900, 600)])
        assert mon.poll() is None
    desk.sleep(0.1)
    assert mon.poll() is None
    desk.sleep(1.0)
    desk.pos = (100, 100)  # "snap to default button": the pointer jumps without any input
    assert mon.poll() is None and hits == []


def test_background_work_is_not_interrupted_by_the_mouse():
    desk = FakeDesktop([notepad()])
    hits: list = []
    mon = TakeoverMonitor(desk, hits.append, clock=desk.clock)
    desk.user_moves(1500, 900)
    assert mon.poll() is None and mon.key_pressed(0x41) is None and hits == []


def test_typing_and_clicking_take_over_too():
    desk, mon, hits = monitor()
    assert mon.key_pressed(0x11) is None  # a modifier alone does not
    assert mon.key_pressed(0x41).kind == "keyboard"
    mon.resume()
    desk.sleep(0.1)
    desk.buttons.add("left")
    assert mon.poll().kind == "click"
    assert [h.kind for h in hits] == ["keyboard", "click"]


def test_typing_into_our_own_box_is_not_a_takeover():
    desk, mon, hits = monitor()
    mon._own_foreground = lambda: True
    assert mon.key_pressed(0x41) is None and hits == []


def test_keys_we_hold_are_released():
    desk, mon, _ = monitor()
    desk.send([Key(0x11), Mouse(button="left")])
    mon.held_keys.add(0x11)
    mon.held_buttons.add("left")
    desk.user_moves(900, 900)
    mon.poll()
    assert not desk.down and not desk.buttons


def test_first_foreground_action_waits_for_the_users_hands():
    desk = FakeDesktop([notepad()])
    mon = TakeoverMonitor(desk, lambda t: None, clock=desk.clock)
    desk.user_moves(10, 10)
    told: list = []
    assert mon.wait_hands_off(sleep=desk.sleep, on_wait=lambda: told.append(1))
    assert told == [1] and desk.idle_ms() >= 600

    def busy_sleep(s: float) -> None:
        desk.sleep(s)
        desk.user_moves(desk.pos[0] + 1, 10)

    desk.user_moves(20, 10)
    assert not mon.wait_hands_off(sleep=busy_sleep, timeout_s=2)
