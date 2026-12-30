"""Put text into the focused input box at once: Chinese, letters, symbols, emoji, long passages.

* Short single-line text goes out in one injected burst, independent of the active input method.
* Long or multi-line text is pasted; the user's clipboard is restored afterwards.
* Terminals and password boxes get single characters.
* Enter is never part of a text burst. The focus guard runs before every burst.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .clipboard import ClipboardLoan
from .focus_guard import FocusGuard, FocusLost
from .win32 import VK_CONTROL, VK_RETURN, VK_SHIFT, VK_TAB, Key, chord_events, text_events, utf16_units

BURST_UNITS = 48  # the guard runs between bursts, so this bounds what a stolen focus could receive
PASTE_FROM = 200
RESTORE_AFTER_S = 0.35
FETCH_S = 4.0  # how long a busy program may take to fetch one pasted text before the next one is offered

TERMINAL_CLASSES = {"consolewindowclass", "cascadia_hosting_window_class", "mintty", "putty", "virtualconsoleclass"}
TERMINAL_EXES = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "openconsole.exe", "putty.exe",
                 "mintty.exe", "mobaxterm.exe", "xshell.exe", "securecrt.exe", "tabby.exe", "wezterm-gui.exe", "alacritty.exe"}
EDITOR_EXES = {"code.exe", "cursor.exe", "devenv.exe", "idea64.exe", "pycharm64.exe", "webstorm64.exe", "goland64.exe", "clion64.exe",
               "rider64.exe", "studio64.exe", "sublime_text.exe", "notepad++.exe", "hbuilderx.exe", "eclipse.exe"}
CHAT_EXES = {"wechat.exe", "weixin.exe", "qq.exe", "tim.exe", "wxwork.exe", "dingtalk.exe", "feishu.exe", "lark.exe", "ms-teams.exe",
             "teams.exe", "slack.exe", "telegram.exe", "discord.exe", "whatsapp.exe", "skype.exe"}


def target_kind(exe: str = "", cls: str = "", *, password: bool = False) -> str:
    """How text has to be delivered: password, terminal, editor, chat or normal."""
    if password:
        return "password"
    if cls.lower() in TERMINAL_CLASSES or exe.lower() in TERMINAL_EXES:
        return "terminal"
    if exe.lower() in EDITOR_EXES:
        return "editor"  # typing "(" there would add a second bracket
    return "chat" if exe.lower() in CHAT_EXES else "normal"


@dataclass
class WriteResult:
    ok: bool
    method: str = "keys"  # keys | paste | chars
    sent: int = 0  # characters that reached the right window
    error: str = ""
    lost: FocusLost | None = None


class PartialSend(OSError):
    pass


def _is_joiner(ch: str) -> bool:
    return ch in "\u200d\ufe0e\ufe0f\u20e3" or "\U0001f3fb" <= ch <= "\U0001f3ff" or "\u0300" <= ch <= "\u036f"


def bursts(text: str, size: int = BURST_UNITS) -> list[str]:
    """Cut text into bursts without separating emoji sequences or combining marks."""
    out: list[str] = []
    cur, units = "", 0
    for i, ch in enumerate(text):
        n = 2 if ord(ch) > 0xFFFF else 1
        glued = _is_joiner(ch) or (i > 0 and text[i - 1] == "\u200d") or (
            "\U0001f1e6" <= ch <= "\U0001f1ff" and cur[-1:] >= "\U0001f1e6" and cur[-1:] <= "\U0001f1ff")
        if cur and units + n > size and not glued:
            out.append(cur)
            cur, units = "", 0
        cur, units = cur + ch, units + n
    return out + [cur] if cur else out


class TextWriter:
    def __init__(self, api: Any, guard: FocusGuard, loan: ClipboardLoan | None = None, *, cancelled: Callable[[], bool] = lambda: False,
                 sleep: Callable[[float], None] = time.sleep, before_send: Callable[[], None] = lambda: None) -> None:
        self.api, self.guard, self.loan = api, guard, loan
        self.cancelled, self._sleep, self._before_send = cancelled, sleep, before_send
        self._restore_timer: threading.Timer | None = None
        self._asked = 0  # the program that was told to paste
        self._tries = 0

    # -- low level
    def send_all(self, events: list[Any]) -> None:
        """Inject every event; when Windows takes only some of them, continue from the first missing one."""
        done, stalled = 0, 0
        while done < len(events):
            self._before_send()
            n = self.api.send(events[done:])
            if n <= 0:
                stalled += 1
                if stalled >= 5:
                    raise PartialSend(f"Windows 只收下了 {done}/{len(events)} 个按键")
                self._sleep(0.01)
                continue
            stalled = 0
            done += n

    def _burst(self, text: str) -> None:
        if self.cancelled():
            raise InterruptedError("已停下")
        self.guard.check_keys(control=True)
        self.send_all(text_events(text))

    def _paste(self, text: str) -> bool:
        if self.loan is None:
            return False
        self._cancel_restore()
        try:
            # The keys only ask the program to paste. Until it has done so, the clipboard has to stay as it is.
            if not self.fetched(FETCH_S):
                raise PartialSend("软件没有收下刚才粘贴的内容")
            if self.loan.active and self.loan.reader != self._asked:
                self._sleep(0.2)  # a program that watches the clipboard was quicker, or it is not known who it was
            if not self.loan.lend(text):
                return False
            if self.cancelled():
                raise InterruptedError("已停下")
            self.guard.check_keys(control=True)
            self._asked, self._tries = self.guard.anchor.pid if self.guard.anchor else 0, 0
            self.send_all(chord_events([VK_CONTROL, 0x56]))
        finally:
            self._schedule_restore()
        return True

    def fetched(self, wait_s: float = 0.0) -> bool:
        """Whether the text that was pasted last has been read."""
        waited = 0.0
        while self.loan is not None and self.loan.active and self.loan.reader is None:
            if waited >= wait_s:
                return False
            if self.cancelled():
                raise InterruptedError("已停下")
            self._sleep(0.01)
            waited += 0.01
        return True

    def _schedule_restore(self) -> None:
        self._cancel_restore()
        timer = threading.Timer(RESTORE_AFTER_S, self.settle)
        timer.daemon = True
        self._restore_timer = timer
        timer.start()

    def _cancel_restore(self) -> None:
        timer, self._restore_timer = self._restore_timer, None
        if timer is not None:
            timer.cancel()

    def settle(self, *, last: bool = False) -> None:
        """Give the clipboard back (called by the timer, and when the work is over). A slow program gets a little longer."""
        if self.loan is None or not self.loan.active:
            return
        who = self.loan.reader
        if not last and self._tries < (14 if who is None else 1 if who != self._asked else 0):
            self._tries += 1
            self._schedule_restore()
            return
        self.loan.give_back()

    def _newline(self, kind: str) -> None:
        """A line break without the clipboard. In chats plain Enter would send the message."""
        self.guard.check_keys(control=True, peer=kind == "chat")
        self.send_all(chord_events([VK_SHIFT, VK_RETURN] if kind == "chat" else [VK_RETURN]))

    # -- public
    def write(self, text: str, *, kind: str = "normal") -> WriteResult:
        """Insert `text` at the caret. Stops at once when the focus moves; `sent` counts what arrived before."""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        sent, method = 0, "keys"
        try:
            if not text:
                return WriteResult(True)
            if kind in ("password", "terminal"):
                method = "chars"
                for ch in bursts(text, 1):
                    if ch in "\n\t":
                        self.guard.check_keys(control=True)
                        self.send_all(chord_events([VK_RETURN if ch == "\n" else VK_TAB]))
                    else:
                        self._burst(ch)
                    sent += len(ch)
                return WriteResult(True, method, sent)
            multi = "\n" in text or "\t" in text
            if (multi or kind == "editor" or len(utf16_units(text)) >= PASTE_FROM) and self._paste(text):
                return WriteResult(True, "paste", len(text))
            for i, line in enumerate(text.split("\n")):
                if i:
                    self._newline(kind)
                    sent += 1
                for part in bursts(line):
                    self._burst(part)
                    sent += len(part)
            return WriteResult(True, method, sent)
        except FocusLost as exc:
            exc.sent = sent
            return WriteResult(False, method, sent, str(exc), exc)
        except (PartialSend, InterruptedError) as exc:
            return WriteResult(False, method, sent, str(exc))

    def press(self, vks: list[int], *, times: int = 1, peer: bool = False) -> WriteResult:
        """One key or chord, checked right before each repetition."""
        done = 0
        try:
            for _ in range(times):
                if self.cancelled():
                    raise InterruptedError("已停下")
                self.guard.check_keys(peer=peer)
                self.send_all(chord_events(vks))
                done += 1
            return WriteResult(True, "keys", done)
        except FocusLost as exc:
            exc.sent = done
            return WriteResult(False, "keys", done, str(exc), exc)
        except (PartialSend, InterruptedError) as exc:
            return WriteResult(False, "keys", done, str(exc))
        finally:
            self.release(vks)

    def release(self, vks: list[int]) -> None:
        """Make sure no key we pressed stays down after an error."""
        stuck = [vk for vk in vks if vk in (0x10, 0x11, 0x12, 0x5B) and self.api.is_down(vk)]
        if stuck:
            self.api.send([Key(vk, up=True) for vk in stuck])


class TextStream:
    """Writes text while the model is still producing it."""

    def __init__(self, writer: TextWriter, *, kind: str = "normal") -> None:
        self.writer, self.kind = writer, kind
        self.text = ""  # everything received
        self.sent = 0  # characters delivered
        self.result: WriteResult | None = None

    def push(self, piece: str, *, final: bool = False) -> WriteResult | None:
        """Returns a result only when something went wrong or the stream is finished."""
        self.text += piece
        if self.result is not None:
            return self.result
        ready = self._ready(final)
        if ready:
            res = self.writer.write(ready, kind=self.kind)
            self.sent += res.sent
            if not res.ok:
                self.result = res
                return res
        if final:
            self.result = WriteResult(True, "stream", self.sent)
            return self.result
        return None

    def _ready(self, final: bool) -> str:
        rest = self.text[self.sent :]
        if final or not rest:
            return rest
        # Keep a trailing line break and unfinished emoji back until the next piece shows what follows.
        cut = len(rest)
        while cut > 0 and (rest[cut - 1] in "\n\t" or _is_joiner(rest[cut - 1]) or ord(rest[cut - 1]) > 0xFFFF):
            cut -= 1
        if self.kind == "editor" or "\n" in rest[:cut]:
            nl = rest.rfind("\n", 0, cut)
            cut = nl if nl > 0 else (0 if self.kind == "editor" and cut < PASTE_FROM else cut)
        return rest[:cut]


def same_text(expected: str, actual: str) -> bool:
    """Compare what was sent with what an input box reports."""
    def norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return norm(expected) == norm(actual)


def verify_insert(before: str | None, after: str | None, text: str) -> str:
    """"ok", "mismatch" or "unknown" after inserting `text` into a box that held `before`."""
    if after is None:
        return "unknown"
    def norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    a, t = norm(after), norm(text)
    if before is None:
        return "ok" if t in a else "mismatch"
    b = norm(before)
    if len(a) != len(b) + len(t) and not (t in a and len(a) <= len(b) + len(t)):
        # A trailing line break that rich editors always report must not count as an error.
        return "ok" if a.rstrip("\n") == (b.rstrip("\n") + t).rstrip("\n") or (not b.strip() and a.strip() == t.strip()) else "mismatch"
    return "ok" if t in a else "mismatch"
