"""A cloud model and a model on this computer working together: who answers the next question.

The cloud model plans and handles what is hard. Its plan is carried out here: by name when the target can
be found without doubt, by the local model otherwise. Windows that must not leave this computer are only
shown to the local model. A local model that is slower than the cloud, or that failed the test picture,
is only used where there is no other way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

TEAM_RULE = """
9. 你有一个本机助手。后面几步已经能确定时，在最后用 next 逐行写出来，最多 6 行，格式是 next "动作 | 目标的名字 | 内容"。动作只用：点击、双击、右键、输入、填写、按键、滚动、打开软件、打开网页。名字照屏幕上的写。助手会在新画面里找到目标照着做，画面和你预料的不一样时再回来问你。做完这些目标就达成时，最后一行写 next "完成 |  | 告诉用户的结果"。例如：
click @4
next "点击 | 导出 | "
next "填写 | 文件名 | 日报"
next "按键 |  | enter"
没有把握就不要写 next。"""

ONE_STEP = "【现在只做这一步】{step}。做完就停，不要做别的。找不到目标或者不确定就输出 fail \"原因\"。"
HIDDEN = ("wait 100", "（这几步的画面不发给云端，由本地 AI 完成了。）")

# One or two things in one window. Anything longer is planned in the cloud first.
_LONG = re.compile(r"然后|接着|之后|随后|最后|再(?!见|次)|并且?|同时|分别|依次|每[个一条张]|所有|全部|整理|汇总|总结|统计|对比|比较|分析|翻译|写(?:一)?[篇封份段]|回复|安排|计划|检查|如果|直到|then|every|\ball\b|and", re.I)
UNKNOWN_MS = 1500.0  # what a cloud model usually needs, until it has been measured
SLACK = 1.25


def simple(goal: str) -> bool:
    return len(goal) <= 24 and not _LONG.search(goal) and not re.search(r"[，,；;。\n].*\S", goal)


@dataclass
class Crew:
    """The models of the current settings. Without a helper it is just the chosen model and its stronger version."""

    main: Any
    strong: Any
    helper: Any = None  # runs on this computer
    ms: dict[str, float] = field(default_factory=dict)  # how long one answer takes; negative: failed the test

    def __post_init__(self) -> None:
        if self.helper is not None and (not self.helper.local or self.main.local):
            self.helper = None  # nothing to gain, or not really on this computer

    @property
    def models(self) -> list[Any]:
        return list({id(m): m for m in (self.main, self.strong, self.helper) if m is not None}.values())

    def note(self, model: Any, ms: float) -> None:
        """Measured during real work; newer answers count more."""
        old = self.ms.get(model.name)
        if old is None or old >= 0:
            self.ms[model.name] = ms if old is None else old * 0.7 + ms * 0.3

    @property
    def quick(self) -> bool:
        """The helper is good and fast enough for work the user is waiting for."""
        if self.helper is None:
            return False
        mine = self.ms.get(self.helper.name, -1.0)
        return 0 < mine <= max(self.ms.get(self.main.name, UNKNOWN_MS), 400.0) * SLACK


__all__ = ["Crew", "HIDDEN", "ONE_STEP", "TEAM_RULE", "simple"]
