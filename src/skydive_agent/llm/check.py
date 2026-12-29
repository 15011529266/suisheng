"""The "test connection" button: can this model see, pick a number, point at a place, and how fast is it?

The question uses the same rules and format as real work. The answer also tells whether the model counts
in pixels or in thousandths, which the providers rarely document.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace

from PIL import Image, ImageDraw

from ..actions.marks import Shot, encode, font
from ..actions.step_parser import StepParser
from ..agent.dialogue import Request, system_prompt
from .catalog import ModelSettings, create_model
from .errors import ModelError
from .vision import VisionModel

SIZE = (1200, 640)
SPOT = (900, 448)  # different in pixels, thousandths and fractions, and off the centre in both directions
BUTTON = 7
GOAL = "用户的目标：先点“保存”按钮，再点红色五角星。五角星没有编号，用坐标点它的正中心。"
NOW = f'【当前窗口】测试\n附图：当前窗口 {SIZE[0]}×{SIZE[1]}\n控件：\n@4 按钮 取消\n@{BUTTON} 按钮 保存\n下一步（两行，先编号后坐标，例如 click 100 200 "红色五角星"）：'


@dataclass
class Report:
    ok: bool = False
    lines: list[str] = field(default_factory=list)  # for the user, each starts with ✓ or ✗
    first_ms: float = 0.0
    total_ms: float = 0.0
    error_px: float | None = None
    coords: str = ""  # pixel | thousand
    base_url: str = ""  # set when the key belongs to another site of the provider


def picture() -> bytes:
    img = Image.new("RGB", SIZE, "#f4f5f7")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, SIZE[0], 40), fill="#dfe3e8")
    for no, x, word, color in ((4, 120, "CANCEL", "#8a94a3"), (BUTTON, 340, "SAVE", "#1b6ca8")):
        d.rectangle((x, 120, x + 160, 170), fill=color)
        d.text((x + 80, 145), word, fill="white", font=font(20), anchor="mm")
        d.rectangle((x, 100, x + 20, 118), fill="#d7263d")
        d.text((x + 10, 109), str(no), fill="white", font=font(13), anchor="mm")
    points = [(SPOT[0] + (26 if i % 2 == 0 else 11) * math.sin(i * math.pi / 5), SPOT[1] - (26 if i % 2 == 0 else 11) * math.cos(i * math.pi / 5)) for i in range(10)]
    d.polygon(points, fill="#e00000")
    return encode(img, 90)


async def _ask(model: VisionModel, jpeg: bytes, thousand: bool, report: Report) -> tuple[bool, float | None, str]:
    """One round: did it pick the right number, how far off was the point, and in which unit."""
    shot = Shot("window", jpeg, SIZE, (0, 0, *SIZE))
    parser, cmds = StepParser(), []
    start = time.perf_counter()
    async for piece in model.stream(Request(system_prompt(normalized=thousand), GOAL, (), NOW, (shot,), max_tokens=2048)):
        cmds += [e.cmd for e in parser.feed(piece) if e.cmd is not None]
    cmds += [e.cmd for e in parser.flush() if e.cmd is not None]
    report.first_ms, report.total_ms = model.last_ttft_ms or 0.0, (time.perf_counter() - start) * 1000
    numbered = any(c.verb == "click" and c.args.get("target") == BUTTON for c in cmds)
    best: tuple[float, str] | None = None
    for c in cmds:
        if c.verb == "click" and c.args.get("x") is not None and c.args.get("y") is not None:
            for unit in ("thousand", "pixel"):
                off = math.dist(shot.to_screen(c.args["x"], c.args["y"], normalized=unit == "thousand"), SPOT)
                if best is None or off < best[0]:
                    best = (off, unit)
    return numbered, best[0] if best else None, best[1] if best else ""


async def check(model: VisionModel) -> Report:
    report, jpeg = Report(), model.shield.seal(picture())
    guess = model.camera.normalized
    try:
        numbered, off, unit = await _ask(model, jpeg, guess, report)
        if off is None or off > 12:  # maybe it counts the other way, whatever it was asked for
            again = await _ask(model, jpeg, not guess, report)
            numbered = numbered or again[0]
            if again[1] is not None and (off is None or again[1] < off):
                off, unit = again[1], again[2]
    except ModelError as exc:
        report.lines = [f"✗ {exc}"]
        return report
    report.error_px, report.coords = off, unit if off is not None and off <= 40 else ""
    report.lines = [
        "✓ 能连上，能看图" if numbered or report.coords else "✗ 能连上，但没有看懂测试图片",
        "✓ 会选编号" if numbered else "✗ 没有选对编号",
        f"✓ 会指位置，误差 {off:.0f} 像素" if report.coords else "✗ 指不准位置，没有名字的图标可能点不中",
        f"用时：{report.first_ms / 1000:.1f} 秒开始回答，{report.total_ms / 1000:.1f} 秒答完"]
    report.ok = numbered
    if report.coords:
        model.camera = replace(model.camera, normalized=report.coords == "thousand")
    return report


async def check_settings(settings: ModelSettings, **test: object) -> Report:
    """Test the model the user typed in; when the key is refused, also try the provider's other site."""
    sites = [settings.base_url] if settings.base_url else [url for _, url in settings.info.sites] or [""]
    report = Report()
    for url in sites:
        try:
            model = create_model(replace(settings, base_url=url), **test)
        except ModelError as exc:
            return Report(lines=[f"✗ {exc}"])
        try:
            report = await check(model)
        finally:
            await model.aclose()
        if report.ok or not any("401" in line for line in report.lines):
            report.base_url = url if url != settings.info.base_url and not settings.base_url else ""
            if report.base_url:
                report.lines.append("这个 key 属于国际站，已经换成国际站的接口地址")
            return report
    return report


__all__ = ["Report", "check", "check_settings", "picture"]
