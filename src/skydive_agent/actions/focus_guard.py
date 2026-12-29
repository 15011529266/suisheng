"""Never type blind: every key press and click is checked against the window the model looked at.

Taking a screenshot records the anchor (foreground window, focused control, chat partner). Right before
each key press the same facts are read again. If anything differs, nothing is pressed, the rest of the
batch is dropped and the caller looks at the screen again.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .win32 import WindowInfo


@dataclass(frozen=True)
class Anchor:
    hwnd: int
    title: str = ""
    exe: str = ""
    pid: int = 0
    focus: int = 0  # child window with the keyboard focus; 0 when the app draws its own controls
    peer: Any = None  # fingerprint of the chat header, so switching to another contact is noticed


class FocusLost(Exception):
    """The keyboard or the click would have gone somewhere else."""

    def __init__(self, expected: Anchor, actual: WindowInfo | None, *, reason: str = "window", own: bool = False) -> None:
        self.expected, self.actual, self.reason, self.own = expected, actual, reason, own
        self.sent = 0
        super().__init__(self.describe())

    def describe(self) -> str:
        want = f"“{self.expected.title or self.expected.exe}”"
        got = f"“{self.actual.label}”" if self.actual else "别的窗口"
        if self.own:
            return "你正在随声的输入框里打字，按键已停下"
        return {
            "peer": f"{want} 里的聊天对象变了",
            "focus": f"{want} 里正在输入的位置变了",
            "covered": f"{got} 挡在了 {want} 前面",
            "closed": f"{want} 已经关闭",
        }.get(self.reason, f"{got} 弹到了前面，不再是 {want}")


@dataclass
class FocusGuard:
    api: Any
    own_windows: Callable[[], Iterable[int]] = lambda: ()
    peer_probe: Callable[[int], Any] | None = None  # returns the chat header fingerprint, or None
    same_peer: Callable[[Any, Any], bool] = lambda a, b: a == b
    anchor: Anchor | None = None
    checks: int = field(default=0, init=False)

    def arm(self, hwnd: int | None = None) -> Anchor | None:
        """Take the current (or given) window as the one all following input is meant for."""
        h = hwnd or self.api.foreground_hwnd()
        if not h:
            self.anchor = None
            return None
        w = self.api.info(h)
        self.anchor = Anchor(
            hwnd=h, title=w.title, exe=w.exe, pid=w.pid, focus=self.api.focus_hwnd(h),
            peer=self.peer_probe(h) if self.peer_probe else None,
        )
        return self.anchor

    def adopt(self, anchor: Anchor | None) -> None:
        self.anchor = anchor

    def refocus(self) -> None:
        """Accept the control that has the focus now (after our own click moved it)."""
        if self.anchor:
            self.anchor = Anchor(**{**self.anchor.__dict__, "focus": self.api.focus_hwnd(self.anchor.hwnd)})

    def lost(self, actual_hwnd: int, reason: str = "window") -> FocusLost:
        """Describe what is in the way instead of the anchored window."""
        assert self.anchor is not None
        own = actual_hwnd in set(self.own_windows())
        info = self.api.info(actual_hwnd) if actual_hwnd else None
        if not self.api.is_window(self.anchor.hwnd):
            reason = "closed"
        return FocusLost(self.anchor, info, reason=reason, own=own)

    def check_keys(self, *, control: bool = False, peer: bool = False) -> None:
        """Call immediately before injecting keys. Raises `FocusLost` instead of letting them go astray."""
        self.checks += 1
        a = self.anchor
        if a is None:
            raise FocusLost(Anchor(0, title="目标窗口"), self.api.foreground())
        fg = self.api.foreground_hwnd()
        if fg != a.hwnd:
            raise self.lost(fg, "window")
        if control and a.focus and self.api.focus_hwnd(a.hwnd) != a.focus:
            raise self.lost(fg, "focus")
        if peer and a.peer is not None and self.peer_probe is not None:
            now = self.peer_probe(a.hwnd)
            if now is not None and not self.same_peer(a.peer, now):
                raise self.lost(fg, "peer")

    def check_point(self, x: int, y: int, *, expected_root: int = 0) -> None:
        """Call immediately before a click: the topmost window there must be the one that was seen."""
        self.checks += 1
        a = self.anchor
        if a is None:
            raise FocusLost(Anchor(0, title="目标窗口"), self.api.foreground())
        root = self.api.root_at(x, y)
        want = expected_root or a.hwnd
        if root == want:
            return
        # Drop-down lists and menus are separate windows that belong to the same program.
        if not expected_root and root and self.api.root_owner(root) == self.api.root_owner(a.hwnd):
            return
        raise self.lost(root, "covered")
