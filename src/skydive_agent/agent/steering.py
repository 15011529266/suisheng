"""Instructions that arrive while a task is running.

Voice and typed text go through one thread-safe queue. The running loop picks new entries up at once:
a correction is placed at the top of the very next request, the original goal and the progress stay.

What was heard may have been heard wrong, so spoken words never replace the goal unless the user says so.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from ..skills.sound import pinyin

_EDGE = " \t\r\n。，,.!！?？~～、…\"“”'"
_POLITE = re.compile(r"^(?:(?:那个|嗯+|啊+|呃+|哎+|诶+|喂|好的?|行|ok|okay)[，,。 ]*)+(?=.)", re.I)
_STOP = re.compile(
    r"^(?:你?(?:先|快|赶紧|立刻|马上)?(?:停+|停下来?|停止|停住|停手|住手|取消|中止|终止|打住|撤|别动了?|别弄了|别做了|别点了|不要动|不要做了|不用了|不用做了|不要了|算了|够了)"
    r"(?:吧|啊|呀|了|一下|任务|操作|执行|当前任务|这个任务)*|stop(?: it| now)?|cancel|abort|halt|never ?mind)$", re.I)
_PAUSE = re.compile(r"^(?:先?暂停(?:一下|下)?|先?等(?:一)?下|等等|等一等|稍等(?:一下)?|先别(?:动|点|弄|急)|慢着|hold on|wait|pause)(?:吧|啊|呀)*$", re.I)
_RESUME = re.compile(
    r"^(?:(?:好了?|可以了?|行了?)?[，, ]*(?:你?(?:接着|继续)(?:吧|啊|做|弄|来|执行|操作|任务|刚才的(?:任务)?|干|完成)*|恢复(?:任务|执行)?|(?:你)?来吧)"
    r"|可以了|好了|go on|continue|resume|carry on|keep going)$", re.I)
_AFTER = re.compile(
    r"^(?:等?(?:你)?(?:这个|当前|这边|现在的)?(?:任务)?(?:做|弄|搞|忙|处理|办|干|完成|结束)(?:完)?(?:这个|任务)?(?:了)?(?:之后|以后|后|完)?[，, ]*(?:再|就|然后)"
    r"|(?:这个)?(?:任务)?完成(?:了)?(?:之后|以后|后)[，, ]*(?:再|就)?|(?:下一个|下个)任务(?:是|：|:)?|after (?:that|this),? ?(?:then )?)\s*(?=\S)", re.I)
_REPLACE = re.compile(
    r"^(?:算了|不用了|不要了|停|停下|取消|别弄了|别做了|换个任务|换一个任务|不做这个了|别做这个了|新任务|重新来|never ?mind)[，,。：:；; ]+(?:还是|改成|改为|你|就)?[，, ]*(?=\S{2,})", re.I)
_ACK = re.compile(
    r"^(?:(?:嗯|哦|啊|好|对|行|是|成|可以|没错|不错|没问题|知道|明白|谢谢你?|辛苦|真棒|棒|太好|很好|厉害|ok|okay|yes|yeah|thanks?(?: you)?|nice|good|great)(?:的|啊|吧|呀|了|啦|呢|嘛|哦)*[，,、。 ]*)+$", re.I)
_OBJECTS = re.compile(r"[错不别改换等停]")


def tidy(text: str) -> str:
    return (text or "").strip(_EDGE)


def classify(text: str) -> tuple[str, str]:
    """Return (kind, payload). Kinds: stop, pause, resume, after, replace, correct."""
    raw = (text or "").strip()
    s = tidy(raw)
    core = tidy(_POLITE.sub("", s)) or s
    for candidate in (s, core):
        if _STOP.match(candidate) or re.fullmatch(r"(?:停[，,、 ]*){2,}", candidate):
            return "stop", ""
        if _PAUSE.match(candidate):
            return "pause", ""
        if _RESUME.match(candidate):
            return "resume", ""
    if m := _AFTER.match(core):
        return "after", core[m.end() :]
    if m := _REPLACE.match(core):
        return "replace", core[m.end() :]
    return "correct", raw


def says_nothing(text: str) -> bool:
    """"好的", "谢谢", or a single syllable such as a cough is turned into: no reason to do anything differently."""
    s = tidy(text)
    return bool(_ACK.match(s)) or len(pinyin(s)) < 2


def half_heard(text: str) -> bool:
    """Too short to be a new wish, and not an objection either."""
    s = tidy(text)
    return len(pinyin(s)) <= 3 and not _OBJECTS.search(s)


def says_again(text: str, goal: str) -> bool:
    """Is this the goal once more, or a part of it? Only the very same sounds count: 四点 and 十点 are different wishes."""
    a, b = pinyin(tidy(text)), pinyin(tidy(goal))
    return len(a) >= 3 and any(b[i : i + len(a)] == a for i in range(len(b) - len(a) + 1))


@dataclass(frozen=True)
class Instruction:
    text: str
    kind: str
    source: str = "text"  # voice | text | ui
    ts: float = field(default_factory=time.time)


class SteeringQueue:
    """The `instruction_queue`: any thread may put, the task loop drains."""

    def __init__(self, on_put: Callable[[Instruction], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._now: deque[Instruction] = deque()
        self._later: deque[Instruction] = deque()
        self._on_put = on_put

    def put(self, text: str, *, source: str = "text") -> Instruction | None:
        if not tidy(text):
            return None
        kind, payload = classify(text)
        item = Instruction(payload, kind, source)
        with self._lock:
            (self._later if kind == "after" else self._now).append(item)
        if self._on_put is not None:
            self._on_put(item)
        return item

    def push(self, item: Instruction) -> None:
        with self._lock:
            self._now.append(item)
        if self._on_put is not None:
            self._on_put(item)

    def drain(self) -> list[Instruction]:
        """Everything that has to reach the model now, oldest first."""
        with self._lock:
            items, self._now = list(self._now), deque()
        return items

    def line_up(self, text: str, source: str = "text") -> None:
        """Run this as the next task of its own."""
        with self._lock:
            self._later.appendleft(Instruction(text, "after", source))

    def defer(self) -> bool:
        """What was said while a shortcut ran is the next task, not a correction. Was there anything?"""
        with self._lock:
            waiting = [i for i in self._now if i.kind in ("correct", "replace", "more")]
            self._now = deque(i for i in self._now if i not in waiting)
            self._later.extendleft(reversed(waiting))
        return bool(waiting)

    def pending(self) -> bool:
        with self._lock:
            return bool(self._now)

    def wish(self) -> bool:
        """Does the user want something else? "Go on" and "stop" have done their work already."""
        with self._lock:
            return any(i.kind in ("correct", "replace", "more") for i in self._now)

    def next_task(self) -> Instruction | None:
        with self._lock:
            return self._later.popleft() if self._later else None

    def later(self) -> list[str]:
        with self._lock:
            return [i.text for i in self._later]

    def clear(self) -> None:
        with self._lock:
            self._now.clear()
            self._later.clear()
