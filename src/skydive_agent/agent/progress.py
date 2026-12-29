"""Did the last steps have an effect? Decided on this computer by comparing before and after."""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from ..actions.desk import ActResult, Observation, app_name
from ..actions.screen_feed import Rect, changed_blocks, is_caret
from ..safety.gate import sensitivity
from ..types import ActionCommand

POINTER = {"click", "double_click", "right_click", "middle_click"}
EFFECT = POINTER | {"press", "type", "fill", "scroll", "drag", "open_app", "open_url", "tool", "run_shell"}
# Doing these twice is not the same as doing them once.
_COUNTS = re.compile(r"加入|添加|增加|新增|新建|创建|插入|点赞|关注|收藏|投票|复制|粘贴|下一|上一|播放|暂停|开关|切换|打开|关闭|^[+＋\-－×]$|\b(?:add|new|create|insert|like|follow|vote|copy|paste|next|prev|play|pause|toggle|open|close)\b", re.I)
_CLOCK = re.compile(r"^[\d\s:：./年月日时分秒%,，\-]+$")


@dataclass(frozen=True)
class Step:
    """One executed (or refused) action."""

    cmd: ActionCommand
    text: str  # plain description, e.g. 点击“保存”
    ok: bool = True
    note: str = ""
    result: ActResult | None = None
    category: str = ""  # send, pay, ... when the gate found one

    @property
    def sure(self) -> bool:
        return self.ok and (self.result is None or self.result.verify == "ok")


@dataclass(frozen=True)
class Verdict:
    kind: str  # ok | nothing | loading | popup | switched
    text: str = ""

    @property
    def stuck(self) -> bool:
        return self.kind == "nothing"


def _new_texts(before: Observation, after: Observation) -> list[str]:
    out = [t for t in after.texts - before.texts if 1 < len(t.strip()) <= 40 and not _CLOCK.match(t)]
    first = {m.name[:80]: i for i, m in enumerate(after.marks)}
    return sorted(out, key=lambda t: (first.get(t, 999), len(t)))


def _same_picture(before: Observation, after: Observation, around: Rect | None = None) -> bool:
    a, b = before.luma, after.luma
    if a is None or b is None or a.shape != b.shape:
        return False
    if around is not None:
        ox, oy = max(after.window.rect[0], 0), max(after.window.rect[1], 0)
        l, t, r, bt = ((around[0] - ox) // 2 - 20, (around[1] - oy) // 2 - 20, (around[2] - ox) // 2 + 20, (around[3] - oy) // 2 + 20)
        a, b = a[max(0, t) : max(0, bt), max(0, l) : max(0, r)], b[max(0, t) : max(0, bt), max(0, l) : max(0, r)]
        if not a.size:
            return True
    return not changed_blocks(a, b).any() or is_caret(a, b)


def judge(before: Observation, after: Observation, steps: list[Step]) -> Verdict:
    acted = [s for s in steps if s.ok and s.cmd.verb in EFFECT]
    if before.window.hwnd != after.window.hwnd:
        name = f"“{after.window.title}”" if after.policy == "send" and after.window.title else f"{app_name(after.window)}的窗口"
        family = before.window.pid == after.window.pid and after.window.pid
        if family or any(s.cmd.verb in ("open_app", "open_url") for s in acted):
            return Verdict("ok", f"现在是{name}")
        return Verdict("switched", f"{name}到了前面")
    if not acted:
        return Verdict("ok")
    if after.loading and (not before.loading or _same_picture(before, after)):
        return Verdict("loading", "还在加载")
    news = _new_texts(before, after) if after.policy == "send" else []
    gone = len(before.texts - after.texts)
    if news:
        return Verdict("ok", "出现了" + "、".join(f"“{t}”" for t in news[:4]) + ("等" if len(news) > 4 else ""))
    if any(s.sure for s in acted):
        return Verdict("ok")
    values = [f"“{b.name or b.control.zh_type}”变成“{b.control.value[:40]}”" for a in before.marks for b in after.marks
              if b.name == a.name and b.type == a.type and b.control.value != a.control.value and b.rect == a.rect]
    if values:
        return Verdict("ok", "、".join(values[:2]))
    if _same_picture(before, after):
        return Verdict("nothing", "画面没有任何变化")
    target = acted[-1].result.rect if acted[-1].result else None
    if gone:
        return Verdict("ok", f"有 {gone} 处内容消失了" if gone > 1 else "有一处内容消失了")
    if target is not None and after.luma is not None and before.luma is not None and before.luma.shape == after.luma.shape:
        share = float(np.mean(changed_blocks(before.luma, after.luma)))
        if share < 0.004 and _same_picture(before, after, target):
            return Verdict("nothing", "目标附近没有变化")
    return Verdict("ok", "画面有变化")


def may_repeat(step: Step) -> bool:
    """Whether a click without visible effect may be tried once more without asking the model."""
    name = step.result.name if step.result else ""
    return step.ok and step.cmd.verb in ("click", "double_click") and not step.category and bool(name) and not sensitivity(name) and not _COUNTS.search(name)


def signature(steps: list[Step]) -> str:
    """Same actions as before? Used to notice going round in circles."""
    return "|".join(f"{s.cmd.verb}:{(s.result.name if s.result else '') or s.cmd.args}" for s in steps if s.cmd.verb in EFFECT)
