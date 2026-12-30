"""Screen pixels, fast: grab, notice changes, and tell when the picture has settled.

`Grabber` returns BGRA arrays in physical pixels. It uses DXGI duplication (dxcam) where possible,
and plain GDI otherwise. A window that is covered by others is copied on its own.
`SettleDetector` is pure logic: it decides from a series of pictures whether anything changed, whether
the change is over, and which parts never stop moving (video, spinners, a blinking caret).
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

import numpy as np

from . import com

Rect = tuple[int, int, int, int]
BLOCK = 16


def clip(r: Rect, to: Rect) -> Rect:
    l, t = max(r[0], to[0]), max(r[1], to[1])
    return l, t, max(l, min(r[2], to[2])), max(t, min(r[3], to[3]))


def area(r: Rect) -> int:
    return max(0, r[2] - r[0]) * max(0, r[3] - r[1])


class Pixels(Protocol):
    def grab(self, rect: Rect) -> np.ndarray: ...
    def window(self, hwnd: int, rect: Rect) -> np.ndarray | None: ...


# --------------------------------------------------------------------------- change detection
def luma(img: np.ndarray, step: int = 2) -> np.ndarray:
    """Small grey picture for comparisons (green carries most of the brightness)."""
    s = img[::step, ::step]
    return s if s.ndim == 2 else ((s[..., 1].astype(np.uint16) * 2 + s[..., 0] + s[..., 2]) >> 2).astype(np.uint8)


def block_diff(a: np.ndarray, b: np.ndarray, *, block: int = BLOCK, step: int = 2, level: int = 18) -> np.ndarray:
    """Per block: how many sampled pixels differ clearly between two `luma` pictures."""
    n = max(1, block // step)
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    d = np.abs(a[:h, :w].astype(np.int16) - b[:h, :w]) > level
    ph, pw = -h % n, -w % n
    if ph or pw:
        d = np.pad(d, ((0, ph), (0, pw)))
    return d.reshape(d.shape[0] // n, n, d.shape[1] // n, n).sum(axis=(1, 3))


def changed_blocks(a: np.ndarray, b: np.ndarray, *, step: int = 2) -> np.ndarray:
    return block_diff(a, b, step=step) >= 3


def is_caret(a: np.ndarray, b: np.ndarray, *, step: int = 2, level: int = 18) -> bool:
    """True when the only difference is a thin upright line (or nothing)."""
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    d = np.abs(a[:h, :w].astype(np.int16) - b[:h, :w]) > level
    if not d.any():
        return True
    ys, xs = np.nonzero(d)
    return (xs.max() - xs.min() + 1) * step <= 4 and (ys.max() - ys.min() + 1) * step <= 80


@dataclass(frozen=True)
class Settle:
    changed: bool  # something differs from the picture before the action
    stable: bool  # quiet long enough
    ms: float  # how long the wait took
    moving: float = 0.0  # share of the area that never stops moving
    boxes: tuple[Rect, ...] = ()  # changed areas, relative to the watched rectangle


class SettleDetector:
    """Feed pictures of one area; `stable` turns true once it has been quiet for `stable_s`."""

    RESTLESS_CHANGES = 4
    RESTLESS_SPAN_S = 0.35

    def __init__(self, before: np.ndarray, now: float, *, stable_s: float = 0.2, step: int = 2) -> None:
        self.before, self.prev, self.step, self.stable_s = before, before, step, stable_s
        self.start = now
        shape = changed_blocks(before, before, step=step).shape
        self.count = np.zeros(shape, np.int16)
        self.first = np.full(shape, np.inf)
        self.last = np.full(shape, -np.inf)
        self.last_move = -np.inf
        self.resized = False

    def feed(self, frame: np.ndarray | None, now: float) -> None:
        """`None` means the capture reported that nothing changed."""
        if frame is None:
            return
        if frame.shape != self.prev.shape:
            self.prev, self.resized, self.last_move = frame, True, now
            shape = changed_blocks(frame, frame, step=self.step).shape
            self.count, self.first, self.last = np.zeros(shape, np.int16), np.full(shape, np.inf), np.full(shape, -np.inf)
            return
        moved = changed_blocks(self.prev, frame, step=self.step)
        if moved.any() and not (moved.sum() <= 6 and is_caret(self.prev, frame, step=self.step)):
            self.count[moved] += 1
            self.first[moved] = np.minimum(self.first[moved], now)
            self.last[moved] = now
            if (moved & ~self.restless(now)).any():
                self.last_move = now
        self.prev = frame

    def restless(self, now: float) -> np.ndarray:
        """Blocks that keep changing: many changes over a longer time and still going."""
        return (self.count >= self.RESTLESS_CHANGES) & (self.last - self.first >= self.RESTLESS_SPAN_S) & (now - self.last < 0.6)

    def quiet_s(self, now: float) -> float:
        return now - max(self.last_move, self.start)

    def moved(self) -> bool:
        return self.last_move > -np.inf

    def stable(self, now: float) -> bool:
        return self.moved() and self.quiet_s(now) >= self.stable_s

    def result(self, now: float) -> Settle:
        boxes: tuple[Rect, ...] = ()
        if self.resized:
            changed = True
        else:
            diff = changed_blocks(self.before, self.prev, step=self.step)
            changed = bool(diff.any()) and not is_caret(self.before, self.prev, step=self.step)
            boxes = tuple(boxes_of(diff)) if changed else ()
        return Settle(changed, self.stable(now), (now - self.start) * 1000, float(self.restless(now).mean()), boxes)


def boxes_of(mask: np.ndarray, *, block: int = BLOCK, limit: int = 12) -> list[Rect]:
    """Bounding boxes of neighbouring changed blocks, largest first."""
    grid, out = mask.copy(), []
    ys, xs = np.nonzero(grid)
    for y0, x0 in zip(ys, xs):
        if not grid[y0, x0]:
            continue
        stack, x1, y1, x2, y2 = [(y0, x0)], x0, y0, x0, y0
        grid[y0, x0] = False
        while stack:
            y, x = stack.pop()
            x1, y1, x2, y2 = min(x1, x), min(y1, y), max(x2, x), max(y2, y)
            ny, nx = slice(max(0, y - 2), y + 3), slice(max(0, x - 2), x + 3)
            for dy, dx in zip(*np.nonzero(grid[ny, nx])):
                p = (dy + ny.start, dx + nx.start)
                grid[p] = False
                stack.append(p)
        out.append((int(x1) * block, int(y1) * block, int(x2 + 1) * block, int(y2 + 1) * block))
    return sorted(out, key=area, reverse=True)[:limit]


def wait_settled(
    pixels: Pixels, rect: Rect, before: np.ndarray, *, stable_s: float = 0.2, react_s: float = 0.6, max_s: float = 1.5,
    done: Callable[[], bool] = lambda: False, cancelled: Callable[[], bool] = lambda: False, on_quiet: Callable[[], None] = lambda: None,
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep, poll_s: float = 0.02,
) -> Settle:
    """Wait until the area has reacted and calmed down.

    `done` lets the caller stop early once it has proof of success; `react_s` bounds the wait for a
    first reaction; `max_s` bounds everything. `on_quiet` runs a little before the end of each quiet
    spell, so that the controls can be read while the last milliseconds pass.
    """
    det = SettleDetector(before, clock(), stable_s=stable_s)
    told = -1.0
    while True:
        now = clock()
        if cancelled() or now - det.start >= max_s:
            break
        try:
            det.feed(luma(pixels.grab(rect)), clock())
        except OSError:
            pass
        now = clock()
        if det.moved() and det.last_move != told and det.quiet_s(now) >= 0.06:
            told = det.last_move
            on_quiet()
        if det.stable(now) or done() or (not det.moved() and now - det.start >= react_s):
            break
        sleep(max(0.0, poll_s - (clock() - now)))
    return det.result(clock())


# --------------------------------------------------------------------------- capture back ends
class Gdi:
    """BitBlt and PrintWindow. Works everywhere, also over remote desktop."""

    def __init__(self) -> None:
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        g = self._g = ctypes.WinDLL("gdi32", use_last_error=True)
        I, H = ctypes.c_int, wintypes.HANDLE
        for dll, name, res, args in (
            (u, "GetDC", H, [wintypes.HWND]), (u, "ReleaseDC", I, [wintypes.HWND, H]), (u, "PrintWindow", wintypes.BOOL, [wintypes.HWND, H, wintypes.UINT]),
            (u, "GetWindowRect", wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]), (u, "IsIconic", wintypes.BOOL, [wintypes.HWND]),
            (g, "CreateCompatibleDC", H, [H]), (g, "DeleteDC", wintypes.BOOL, [H]), (g, "SelectObject", H, [H, H]), (g, "DeleteObject", wintypes.BOOL, [H]),
            (g, "BitBlt", wintypes.BOOL, [H, I, I, I, I, H, I, I, wintypes.DWORD]),
            (g, "CreateDIBSection", H, [H, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), H, wintypes.DWORD]),
        ):
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, args

    def _draw(self, w: int, h: int, paint: Callable[[Any, Any], bool]) -> np.ndarray:
        header = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | 32 << 16)
        screen = self._u.GetDC(None)
        dc = self._g.CreateCompatibleDC(screen)
        bits = ctypes.c_void_p()
        bmp = self._g.CreateDIBSection(dc, header, 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp:
                raise OSError("CreateDIBSection failed")
            old = self._g.SelectObject(dc, bmp)
            ok = paint(dc, screen)
            data = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_uint8)), (h, w, 4)).copy() if ok else None
            self._g.SelectObject(dc, old)
        finally:
            if bmp:
                self._g.DeleteObject(bmp)
            self._g.DeleteDC(dc)
            self._u.ReleaseDC(None, screen)
        if data is None:
            raise OSError("屏幕暂时抓不到（可能锁屏了，或正在显示系统安全窗口）")
        return data

    def grab(self, rect: Rect) -> np.ndarray:
        l, t, r, b = rect
        return self._draw(r - l, b - t, lambda dc, screen: bool(self._g.BitBlt(dc, 0, 0, r - l, b - t, screen, l, t, 0x40CC0020)))

    def window(self, hwnd: int, rect: Rect) -> np.ndarray | None:
        """Picture of one window even when others cover it. None when Windows cannot provide it."""
        if self._u.IsIconic(hwnd):
            return None
        o = wintypes.RECT()
        self._u.GetWindowRect(hwnd, ctypes.byref(o))
        w, h = o.right - o.left, o.bottom - o.top
        if w <= 0 or h <= 0:
            return None
        try:
            img = self._draw(w, h, lambda dc, _s: bool(self._u.PrintWindow(hwnd, dc, 2)))  # PW_RENDERFULLCONTENT
        except OSError:
            return None
        l, t, r, b = clip(rect, (o.left, o.top, o.right, o.bottom))
        img = img[t - o.top : b - o.top, l - o.left : r - o.left]
        return img if img.size and img[..., :3].any() else None


class Dxgi:
    """dxcam cameras, one per display. `None` from the library means "nothing new": the last picture is still right."""

    def __init__(self, backend: str = "dxgi") -> None:
        com.join()  # the library loads comtypes
        import dxcam

        self.backend, self._cams, self._last = backend, [], {}
        info = dxcam.output_info()
        for line in info.splitlines():
            if line.startswith("Device["):
                d, o = int(line.split("[")[1].split("]")[0]), int(line.split("Output[")[1].split("]")[0])
                cam = dxcam.create(device_idx=d, output_idx=o, output_color="BGRA", backend=backend, processor_backend="numpy")  # type: ignore[arg-type]
                box = cam._output.desc.DesktopCoordinates  # noqa: SLF001 - the public API has no desktop position
                self._cams.append(((box.left, box.top, box.right, box.bottom), cam))
        if not self._cams:
            raise OSError("no display output")

    def grab(self, rect: Rect) -> np.ndarray | None:
        for i, (box, cam) in enumerate(self._cams):
            if box[0] <= rect[0] and box[1] <= rect[1] and rect[2] <= box[2] and rect[3] <= box[3]:
                frame = cam.grab(copy=True, new_frame_only=True)
                if frame is not None:
                    self._last[i] = frame
                elif i not in self._last:
                    return None
                full = self._last[i]
                if full.shape[:2] != (box[3] - box[1], box[2] - box[0]):
                    raise OSError("display mode changed")
                l, t, r, b = rect
                return full[t - box[1] : b - box[1], l - box[0] : r - box[0]].copy()
        return None

    def close(self) -> None:
        for _box, cam in self._cams:
            cam.release()


class Trials:
    """A broken graphics driver can end the whole program. A note written before each first try, and removed after it,
    tells the next start which way of capturing did that. It is tried again after a week."""

    def __init__(self, folder: Path | None, *, days: float = 7.0) -> None:
        self._folder, self._days = folder, days

    def _note(self, name: str) -> Path | None:
        return self._folder / f"capture-{name}.trying" if self._folder else None

    def fatal(self, name: str) -> bool:
        note = self._note(name)
        try:
            return note is not None and time.time() - note.stat().st_mtime < self._days * 86400
        except OSError:
            return False

    @contextmanager
    def of(self, name: str) -> Iterator[None]:
        note = self._note(name)
        try:
            if note is not None:
                note.write_text("", encoding="utf-8")
        except OSError:
            note = None
        try:
            yield
        finally:
            if note is not None:
                note.unlink(missing_ok=True)


class Grabber:
    """Picks the fastest capture that works on this computer and falls back when it stops working.

    Windows Graphics Capture is left out on purpose. It keeps only two pictures, so the first one after a pause shows
    the screen as it was when the pause began. It is no faster than GDI, and it draws a yellow frame around the screen.
    """

    ORDER = ("dxgi", "gdi")

    def __init__(self, prefer: str = "", notes: Path | None = None) -> None:
        if sys.platform != "win32":
            raise OSError("screen capture needs Windows")
        self.gdi = Gdi()
        self._lock = threading.Lock()
        self._fast: Dxgi | None = None
        self._black = 0
        self.name = "gdi"
        self._todo = [b for b in self.ORDER if b != "gdi"]
        want = (prefer or os.environ.get("SUISHENG_CAPTURE", "")).lower()
        if want == "gdi":
            self._todo = []
        elif want in self._todo:
            self._todo = [want]
        self._retry_at = 0.0
        self._trials = Trials(notes)

    def _next(self) -> None:
        """Try the next faster back end; remember the ones that do not work here."""
        while self._todo and self._fast is None:
            name = self._todo[0]
            if self._trials.fatal(name):
                print(f"[SuiSheng] Screen capture '{name}' brought the program down before, not used", flush=True)
                self._todo.pop(0)
                continue
            try:
                with self._trials.of(name):
                    fast = Dxgi(name)
                    fast.grab((0, 0, 64, 64))
                self._fast, self.name = fast, name
                return
            except Exception as exc:  # noqa: BLE001 - drivers fail in many ways
                print(f"[SuiSheng] Screen capture '{name}' is not available: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                self._todo.pop(0)
        if self._fast is None:
            self.name = "gdi"

    def warm_up(self) -> str:
        with self._lock:
            self._next()
        return self.name

    def grab(self, rect: Rect) -> np.ndarray:
        with self._lock:
            if self._fast is None and self._todo:
                self._next()
            if self._fast is not None:
                try:
                    img = self._fast.grab(rect)
                    if img is not None and (img[::16, ::16, :3].any() or self._really_black(rect)):
                        return img
                except Exception as exc:  # noqa: BLE001
                    print(f"[SuiSheng] Screen capture '{self.name}' stopped: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                    self._drop()
        return self.gdi.grab(rect)

    def _really_black(self, rect: Rect) -> bool:
        """Hybrid laptops sometimes deliver black pictures; compare with GDI before trusting one."""
        if self.gdi.grab(rect)[::16, ::16, :3].any():
            self._black += 1
            if self._black >= 3:
                self._drop()
            return False
        return True

    def _drop(self) -> None:
        fast, self._fast = self._fast, None
        if self._todo:
            self._todo.pop(0)
        try:
            if fast is not None:
                fast.close()
        except Exception:  # noqa: BLE001
            pass

    def window(self, hwnd: int, rect: Rect) -> np.ndarray | None:
        return self.gdi.window(hwnd, rect)

    def close(self) -> None:
        with self._lock:
            if self._fast is not None:
                self._fast.close()
                self._fast = None
            self._todo = []
