"""When is the screen settled? Checked with synthetic pictures and a simulated clock."""
from __future__ import annotations

import os
import time

import numpy as np
import pytest

from skydive_agent.actions.screen_feed import SettleDetector, boxes_of, changed_blocks, is_caret, luma, wait_settled

RECT = (0, 0, 640, 480)


class Scene:
    """A screen whose content is a function of time."""

    def __init__(self, draw) -> None:
        self.now, self.draw, self.grabs = 0.0, draw, 0

    def grab(self, rect):
        self.grabs += 1
        img = np.full((480, 640, 4), 240, np.uint8)
        self.draw(img, self.now)
        return img

    def clock(self):
        return self.now

    def sleep(self, s):
        self.now += s

    def run(self, **kw):
        before = luma(self.grab(RECT))
        return wait_settled(self, RECT, before, clock=self.clock, sleep=self.sleep, **kw)


def appears(at, box=(100, 100, 300, 200)):
    def draw(img, t):
        if t >= at:
            img[box[1] : box[3], box[0] : box[2]] = 30
    return draw


@pytest.mark.parametrize("at", [0.03, 0.1, 0.5])
def test_goes_on_200_ms_after_the_change(at):
    s = Scene(appears(at))
    r = s.run()
    assert r.changed and r.stable and at + 0.19 <= s.now <= at + 0.26
    assert r.boxes and r.boxes[0][0] <= 100 and r.boxes[0][2] >= 300


def test_animation_is_waited_out():
    def draw(img, t):
        x = int(min(t, 0.4) * 1000)
        img[100:200, x : x + 60] = 20
    s = Scene(draw)
    r = s.run()
    assert r.changed and r.stable and 0.58 <= s.now <= 0.68


def test_no_reaction_ends_after_the_reaction_time():
    s = Scene(lambda img, t: None)
    r = s.run(react_s=0.6)
    assert not r.changed and not r.stable and 0.6 <= s.now <= 0.63


def test_video_in_one_corner_is_ignored():
    def draw(img, t):
        rng = np.random.default_rng(int(t * 1000))
        img[300:460, 400:620, :3] = rng.integers(0, 255, (160, 220, 3))
        if t >= 0.1:
            img[20:60, 20:300] = 10
    s = Scene(draw)
    r = s.run()
    assert r.changed and r.stable and s.now < 1.0 and r.moving > 0


def test_video_everywhere_stops_at_the_limit():
    def draw(img, t):
        img[..., :3] = np.random.default_rng(int(t * 1000)).integers(0, 255, img[..., :3].shape)
    s = Scene(draw)
    s.run(max_s=1.5)
    assert s.now <= 1.55


@pytest.mark.parametrize("width", [1, 2])
def test_blinking_caret_is_not_a_change(width):
    def draw(img, t):
        if int(t / 0.05) % 2:
            img[200:220, 300 : 300 + width] = 0
    s = Scene(draw)
    r = s.run()
    assert not r.changed and 0.6 <= s.now <= 0.63


def test_one_typed_letter_is_a_change():
    a = luma(Scene(lambda i, t: None).grab(RECT))
    img = np.full((480, 640, 4), 240, np.uint8)
    img[200:214, 300:310:2] = 0
    img[200:203, 300:310] = 0
    assert not is_caret(a, luma(img)) and changed_blocks(a, luma(img)).any()


def test_proof_of_success_ends_the_wait_at_once():
    s = Scene(appears(0.3))
    s.run(done=lambda: s.now >= 0.06)
    assert s.now <= 0.1


def test_slow_page():
    s = Scene(appears(3.0))
    r = s.run(react_s=5, max_s=6)
    assert r.changed and r.stable and 3.19 <= s.now <= 3.26


def test_resized_window_counts_as_change():
    a, b = np.zeros((10, 10), np.uint8), np.zeros((20, 10), np.uint8)
    d = SettleDetector(a, 0.0)
    d.feed(b, 0.1)
    assert d.result(0.2).changed and not d.stable(0.2) and d.stable(0.31)


def test_boxes():
    m = np.zeros((20, 20), bool)
    m[2:4, 2:5] = m[10, 10] = True
    assert boxes_of(m) == [(32, 32, 80, 64), (160, 160, 176, 176)]


def test_luma_is_the_real_brightness():
    img = np.zeros((1, 4, 4), np.uint8)
    img[0, :, :3] = [(255, 255, 255), (0, 128, 0), (0, 127, 0), (10, 200, 30)]
    assert luma(img, 1).tolist() == [[255, 64, 63, 110]]


# --------------------------------------------------------------------------- drivers that end the whole program
def test_a_capture_that_ended_the_program_is_skipped_next_time(tmp_path, monkeypatch):
    from skydive_agent.actions import screen_feed as sf

    made: list[str] = []
    deadly = True

    class Camera:
        def __init__(self, backend: str) -> None:
            made.append(backend)
            assert (tmp_path / f"capture-{backend}.trying").exists(), "the note comes before the risk"
            if deadly:
                raise KeyboardInterrupt  # stands for a crash: nothing below runs normally

        def grab(self, rect):
            return None

    class Gdi:
        def grab(self, rect):
            return np.zeros((rect[3] - rect[1], rect[2] - rect[0], 4), np.uint8)

    monkeypatch.setattr(sf.sys, "platform", "win32")
    monkeypatch.setattr(sf, "Gdi", Gdi)
    monkeypatch.setattr(sf, "Dxgi", Camera)
    with pytest.raises(KeyboardInterrupt):
        sf.Grabber(notes=tmp_path).warm_up()
    (tmp_path / "capture-dxgi.trying").write_text("")  # a real crash leaves it behind
    made.clear()
    assert sf.Grabber(notes=tmp_path).warm_up() == "gdi"
    assert made == []

    old = time.time() - 8 * 86400
    os.utime(tmp_path / "capture-dxgi.trying", (old, old))
    made.clear()
    with pytest.raises(KeyboardInterrupt):
        sf.Grabber(notes=tmp_path).warm_up()
    assert made == ["dxgi"], "after a week it gets another chance"

    deadly = False
    (tmp_path / "capture-dxgi.trying").unlink(missing_ok=True)
    assert sf.Grabber(notes=tmp_path).warm_up() == "dxgi"
    assert not (tmp_path / "capture-dxgi.trying").exists()


def test_an_ordinary_failure_leaves_no_note(tmp_path, monkeypatch):
    from skydive_agent.actions import screen_feed as sf

    class Camera:
        def __init__(self, backend: str) -> None:
            if backend == "dxgi":
                raise OSError("not on this laptop")

        def grab(self, rect):
            raise OSError("no picture")

    monkeypatch.setattr(sf.sys, "platform", "win32")
    monkeypatch.setattr(sf, "Gdi", lambda: object())
    monkeypatch.setattr(sf, "Dxgi", Camera)
    g = sf.Grabber(notes=tmp_path)
    assert g.warm_up() == "gdi"
    assert g._fast is None  # noqa: SLF001 - a camera that gave no picture is not kept
    assert not list(tmp_path.iterdir())
