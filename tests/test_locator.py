"""The thread-safe front of UI Automation."""
from __future__ import annotations

import time

from skydive_agent.actions.locator import Control, Locator, Scan


class Uia:
    def __init__(self):
        self.n, self.slow = 0, 0.0

    def scan(self, hwnd, exe=""):
        self.n += 1
        time.sleep(self.slow)
        return Scan((Control("button", f"{hwnd}-{self.n}", (0, 0, 9, 9)),), url=f"https://{self.n}.example/")


def test_a_slow_program_is_shown_as_it_was_last_and_not_as_it_was_first():
    u = Uia()
    loc = Locator(lambda: u)
    for n in (1, 2, 3):
        assert loc.scan(7, since=time.monotonic()).url == f"https://{n}.example/"
    loc.scan(8)
    u.slow = 0.3
    late = loc.scan(7, since=time.monotonic(), budget_s=0.02)
    assert not late.complete and late.controls[0].name == "7-3"
