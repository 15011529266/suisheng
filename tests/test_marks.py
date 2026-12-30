"""Numbered controls, text recognition merging, close-ups and coordinate conversion."""
from __future__ import annotations

import io
import random
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from skydive_agent.actions.locator import Control, Locator, Scan, is_window_button, readable
from skydive_agent.actions.marks import Camera, Mark, Shot, choose, dense_area, find_by_name, grow, list_marks, merge, similarity
from skydive_agent.actions.ocr import Reader, TextLine, join_words, split_line

WIN = (100, 50, 1100, 850)


def btn(name, x, y, w=80, h=24, kind="button", **kw):
    return Control(kind, name, (x, y, x + w, y + h), can=frozenset({"invoke"}), **kw)


def test_reading_order_and_duplicates():
    items = [btn("确定", 700, 700), btn("取消", 800, 702), btn("文件(F)", 110, 80), btn("文件(F)", 111, 81, 78, 22, "text"), btn("姓名", 300, 300, 200, 24, "edit")]
    marks = choose(items, WIN)
    assert [(m.id, m.name) for m in marks] == [(1, "文件(F)"), (2, "姓名"), (3, "确定"), (4, "取消")]


def test_limit_keeps_the_useful_ones():
    cells = [Control("cell", f"格{i}", (110 + i % 20 * 45, 200 + i // 20 * 20, 150 + i % 20 * 45, 218 + i // 20 * 20)) for i in range(400)]
    marks = choose([*cells, btn("保存", 900, 800), btn("搜索", 200, 100, kind="edit")], WIN)
    assert len(marks) == 80 and {"保存", "搜索"} <= {m.name for m in marks} and [m.id for m in marks] == list(range(1, 81))


def test_columns_of_a_file_list_do_not_use_up_the_numbers():
    """The Explorer of Windows 11: every file is an entry with four boxes in it that can only be read."""
    files = []
    for i in range(24):
        y = 170 + i * 28
        files.append(Control("listitem", f"文件夹{i}", (270, y, 860, y + 28), can=frozenset({"invoke", "select"})))
        files += [Control("edit", n, (x, y + 2, x + w, y + 26), value=v, readonly=True) for n, v, x, w in (("名称", f"文件夹{i}", 295, 230), ("修改日期", "2026/12/30", 530, 140), ("类型", "文件夹", 675, 118), ("大小", " ", 795, 60))]
    tools = [btn(n, 110 + i * 90, 100) for i, n in enumerate(("新建", "剪切", "复制", "粘贴", "排序", "查看"))]
    places = [Control("treeitem", n, (110, 200 + i * 32, 240, 228 + i * 32), can=frozenset({"select"})) for i, n in enumerate(("主文件夹", "桌面", "下载", "文档", "图片"))]
    alone = Control("edit", "版本号", (900, 700, 1000, 724), value="1.0", readonly=True)
    files += [Control("edit", "名称", (295, 172 + i * 28, 525, 196 + i * 28), value=f"文件夹{i}") for i in range(24)]  # may be changed, but only after F2
    bar = [Control(kind, n, (868, y, 885, y + h), can=frozenset({"invoke"})) for kind, n, y, h in (("button", "上一行", 165, 17), ("thumb", "位置", 182, 200), ("button", "下一页", 382, 400), ("button", "下一行", 782, 17))]
    marks = choose([*files, *tools, *places, *bar, alone], WIN)
    names = [m.name for m in marks]
    assert len(names) == 24 + 6 + 5 + 1 and not {"名称", "修改日期", "类型", "大小"} & set(names) and not alone.editable
    assert choose([replace(files[1], readonly=False, focused=True), files[0]], WIN)[1].control.editable  # being renamed


def test_what_is_in_a_closed_list_box_gets_no_number_of_its_own():
    box = Control("combobox", "缩放", (400, 300, 600, 340), can=frozenset({"expand"}))
    chosen, below = Control("listitem", "100%", (416, 310, 540, 330)), Control("listitem", "125%", (400, 345, 600, 375))
    slider = Control("thumb", "音量", (700, 300, 712, 324))
    assert [m.name for m in choose([box, chosen, below, slider, btn("确定", 900, 700)], WIN)] == ["缩放", "音量", "125%", "确定"]


def test_window_buttons_do_not_make_a_window_readable():
    chrome = [btn(n, 1000 + i * 30, 52, 28, 28) for i, n in enumerate(("最小化", "最大化", "关闭"))]
    assert all(is_window_button(c, WIN) for c in chrome)
    assert not readable(chrome + [btn("x", 300, 300)] * 2, WIN)
    corner = [btn(f"工具{i}", 110 + i * 30, 90, 24, 24) for i in range(8)]
    assert not readable(chrome + corner, WIN)  # all of it in one strip at the top
    spread = [btn(f"b{i}", 120 + i * 180, 120 + i * 140) for i in range(5)]
    assert readable(spread, WIN)


def test_text_fills_the_gaps_only():
    lines = [TextLine("确定", (705, 703, 760, 720)), TextLine("张三", (120, 200, 160, 216)), TextLine("·", (1, 1, 3, 3))]
    items = merge([btn("确定", 700, 700)], lines, WIN)
    assert [(c.name, c.src) for c in items] == [("确定", "uia"), ("张三", "ocr")]


def test_words():
    r = lambda x, w=14: (x, 10, x + w, 24)  # noqa: E731
    assert join_words([("你", r(0)), ("好", r(15)), ("Hello", r(30, 40)), ("World", r(80, 40))]) == "你好Hello World"
    parts = split_line([("文", r(0)), ("件", r(15)), ("编", r(60)), ("辑", r(75))])
    assert [p.text for p in parts] == ["文件", "编辑"] and parts[1].rect == (60, 10, 89, 24)


class CountingEngine:
    name = "test"

    def __init__(self):
        self.areas = []

    def read(self, img):
        self.areas.append(img.shape[0])
        # one "line" per dark row block
        rows = np.nonzero((img[..., 0] < 100).any(axis=1))[0]
        out, start = [], None
        for i, y in enumerate(rows):
            start = y if start is None else start
            if i + 1 == len(rows) or rows[i + 1] != y + 1:
                xs = np.nonzero((img[start : y + 1, :, 0] < 100).any(axis=0))[0]
                out.append(TextLine(f"w{xs.max() - xs.min() + 1}", (int(xs.min()), int(start), int(xs.max()) + 1, int(y) + 1)))
                start = None
        return out


def test_only_changed_bands_are_read_again():
    img = np.full((800, 600, 4), 255, np.uint8)
    for i in range(20):
        img[20 + i * 38 : 34 + i * 38, 30 : 130 + i * 10] = 0
    eng = CountingEngine()
    rd = Reader(eng)
    first = rd.read(img, 1)
    assert len(first) == 20 and rd.read(img, 1) is first and eng.areas == [800]
    img[20 + 5 * 38 : 34 + 5 * 38, 30:500] = 0
    second = rd.read(img, 1)
    assert sum(eng.areas[1:]) < 120 and second == eng.read(img)


# ------------------------------------------------------------------ pictures and coordinates
@pytest.mark.parametrize("normalized", [False, True])
@pytest.mark.parametrize("size, rect", [((1568, 882), (0, 0, 3840, 2160)), ((1200, 800), (-1920, 100, -720, 900)), ((1024, 640), (50, 60, 370, 260))])
def test_coordinates_come_back_within_one_pixel_of_the_picture(size, rect, normalized):
    shot, rng = Shot("window", b"", size, rect), random.Random(1)
    unit = max((rect[2] - rect[0]) / (1000 if normalized else size[0]), (rect[3] - rect[1]) / (1000 if normalized else size[1]))
    for _ in range(500):
        x, y = rng.randrange(rect[0], rect[2]), rng.randrange(rect[1], rect[3])
        bx, by = shot.to_screen(*shot.from_screen(x, y, normalized=normalized), normalized=normalized)
        assert abs(bx - x) <= unit / 2 + 1 and abs(by - y) <= unit / 2 + 1
    assert shot.to_screen(99999, 99999) == (rect[2] - 1, rect[3] - 1)


def screen():
    img = np.full((800, 1000, 4), 245, np.uint8)
    img[650:674, 600:680] = (200, 120, 40, 255)
    return img


def test_pictures():
    marks = [Mark(1, btn("确定", 700, 700)), Mark(2, btn("左上", 100, 50))]
    shot = Camera(max_edge=500).window(screen(), WIN, marks)
    im = Image.open(io.BytesIO(shot.jpeg))
    assert im.size == shot.size == (500, 400) and shot.rect == WIN
    zoom = Camera().zoom(screen(), WIN, grow((700, 700, 780, 724), WIN), marks)
    assert zoom.size[0] == 1024 and Image.open(io.BytesIO(zoom.jpeg)).size == zoom.size
    cx, cy = zoom.from_screen(740, 712)
    assert Image.open(io.BytesIO(zoom.jpeg)).getpixel((cx, cy))[2] > 120  # the button is where the numbers say
    assert zoom.to_screen(cx, cy) in {(739 + i, 711 + j) for i in range(3) for j in range(3)}


def test_grow_stays_inside():
    for box in ((100, 50, 110, 60), (1090, 840, 1100, 850), (0, 0, 5000, 5000)):
        g = grow(box, WIN)
        assert g[0] >= WIN[0] and g[1] >= WIN[1] and g[2] <= WIN[2] and g[3] <= WIN[3] and g[2] - g[0] >= 320


def test_dense_toolbar_gets_a_close_up():
    marks = [Mark(i, btn(f"t{i}", 110 + i % 10 * 22, 60 + i // 10 * 18, 20, 16)) for i in range(40)]
    assert dense_area(marks, WIN, 1.0) is None
    a = dense_area(marks, WIN, 0.5)
    assert a is not None and a[0] <= 110 and a[1] <= 60
    assert dense_area([Mark(1, btn("大", 200, 200, 200, 60))], WIN, 0.5) is None


# ------------------------------------------------------------------ names
@pytest.mark.parametrize("want, have, low, high", [("保存", "保存(S)", 0.99, 1), ("保存", "另存为", 0, 0.6), ("设置", "打开设置", 0.7, 1), ("发送", "发送给朋友", 0.7, 0.9), ("Save", "save", 1, 1), ("", "x", 0, 0)])
def test_similarity(want, have, low, high):
    assert low <= similarity(want, have) <= high


def test_find_by_name_near_a_point():
    items = [btn("删除", 200, 200), btn("删除", 200, 600), btn("取消", 210, 230)]
    assert [c.rect[1] for _, c in find_by_name(items, "删除")] == [200, 600]
    near = find_by_name(items, "删除", near=(240, 640), radius=40)
    assert [c.rect[1] for _, c in near] == [600]
    assert not find_by_name(items, "删除", near=(240, 700), radius=40)


def test_legend():
    text = list_marks([Mark(1, btn("姓名", 0, 0, kind="edit", value="张三", focused=True)), Mark(2, Control("edit", "", (0, 0, 9, 9), password=True)),
                       Mark(3, Control("checkbox", "记住我", (0, 0, 9, 9), checked=False))])
    assert text == '@1 输入框 姓名 = "张三" [正在输入]\n@2 输入框 (密码框) [密码]\n@3 复选框 记住我 [未勾选]'


# ------------------------------------------------------------------ locator threads
class FakeUia:
    delay = 0.0

    def scan(self, hwnd, exe=""):
        import time
        time.sleep(self.delay)
        return Scan((btn(f"w{hwnd}", 1, 1),), at=time.monotonic())

    def focused(self):
        raise OSError("gone")


def test_slow_scan_falls_back_to_the_last_result():
    loc = Locator(FakeUia)
    assert loc.scan(7).controls[0].name == "w7"
    FakeUia.delay = 0.3
    try:
        late = loc.scan(7, budget_s=0.02)
        assert not late.complete and late.controls[0].name == "w7"
        assert loc.scan(7, budget_s=2).complete  # the running scan is picked up
        assert loc.scan(8, budget_s=0.02).controls == ()
    finally:
        FakeUia.delay = 0.0
    assert loc.focused() is None
