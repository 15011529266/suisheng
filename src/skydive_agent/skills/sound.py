"""Names that sound alike: speech recognition often writes a different character with the same pronunciation."""
from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher
from functools import lru_cache

from ..actions.marks import norm_name, similarity

_LETTERS = str.maketrans({"零": "0", "〇": "0", "一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"})
# Pairs that many speakers (and microphones) do not tell apart.
_SOFT = (("zh", "z"), ("ch", "c"), ("sh", "s"), ("ang", "an"), ("eng", "en"), ("ing", "in"), ("l", "n"))


@lru_cache(maxsize=4096)
def pinyin(text: str) -> tuple[str, ...]:
    try:
        from pypinyin import lazy_pinyin
    except ImportError:
        return tuple(text)
    return tuple(lazy_pinyin(norm_name(text), errors=lambda s: list(s)))


def soft(syllables: tuple[str, ...]) -> str:
    s = " ".join(syllables)
    for a, b in _SOFT:
        s = s.replace(a, b)
    return s


def alike(want: str, have: str) -> float:
    """0..1. Written similarity, or a little less when only the sound agrees."""
    plain = similarity(want, have)
    if plain >= 0.95 or not want or not have:
        return plain
    a, b = pinyin(want), pinyin(have)
    if not a or not b:
        return plain
    if a == b:
        return max(plain, 0.94)
    sa, sb = soft(a), soft(b)
    if sa == sb:
        return max(plain, 0.9)
    if len(a) >= 2 and len(b) > len(a) and f" {sa} " in f" {sb} ":
        return max(plain, 0.72 + 0.15 * len(a) / len(b))
    return max(plain, 0.75 * SequenceMatcher(None, sa, sb).ratio())


def number(text: str) -> int | None:
    """30, ３０, 三十, 百分之五十, 一百 -> int"""
    s = (text or "").strip().replace("百分之", "").replace("两", "二").rstrip("%％")
    if s.isdigit():
        return int(s)
    if not s or any(c not in "零〇一二三四五六七八九十百半" for c in s):
        return None
    if s in ("半", "一半"):
        return 50
    total, rest = 0, s
    if "百" in rest:
        head, _, rest = rest.partition("百")
        total += 100 * int((head or "一").translate(_LETTERS))
        rest = rest.lstrip("零")
    if "十" in rest:
        head, _, rest = rest.partition("十")
        total += 10 * int((head or "一").translate(_LETTERS))
    return total + int(rest.translate(_LETTERS)) if rest else total


# ------------------------------------------------------------------ what a recognizer writes for something that sounds the same
_ORDERS = ("打开", "关闭", "关掉", "切换到", "切换", "搜索", "搜一下", "查一下", "播放", "暂停", "输入", "点击", "双击", "右键", "复制", "粘贴", "撤销", "保存", "最小化", "最大化", "全选", "截图", "截屏",
           "删除", "刷新", "返回", "滚动", "往下", "往上", "向下", "向上", "停止", "取消", "静音", "运行", "启动", "退出", "回到", "放大", "缩小", "调大", "调小", "调到", "翻译")
_NOT_AN_ORDER = re.compile(r"大开(?:眼界|杀戒|大合|口|脑洞|方便)|(?:想|响)起来")
_IN_SETTINGS = re.compile(r"设[治智制志质至][理里礼](?=的|面)")
_STARTS = re.compile(r"(?:^|[，,。；;！!？?、]\s*|然后|接着|随声[，, ]*|帮我|帮忙|给我|麻烦|请你?|你先|先)(?=[\u4e00-\u9fff]{2})")


def as_order(text: str) -> str:
    """ "大开微信" -> "打开微信": where an order begins, a word that sounds exactly like one is that one."""
    text = _IN_SETTINGS.sub("设置里", text)
    out, by_sound = text, _order_sounds()
    for m in _STARTS.finditer(text):
        i = m.end()
        if _NOT_AN_ORDER.match(out, i):
            continue
        for n in (3, 2):
            part = out[i : i + n]
            word = by_sound.get(pinyin(part)) if len(part) == n and all("\u4e00" <= c <= "\u9fff" for c in part) else None
            if word:
                out = out[:i] + word + out[i + n :]  # same length, so the other places stay where they are
                break
    return out


@lru_cache(maxsize=1)
def _order_sounds() -> dict[tuple[str, ...], str]:
    return {pinyin(w): w for w in _ORDERS}


_INITIAL = re.compile(r"^(?:zh|ch|sh|[bpmfdtnlgkhjqxzcsryw])")


@lru_cache(maxsize=8192)
def _close(a: str, b: str) -> float:
    if a == b:
        return 1.0
    x, y = soft((a,)), soft((b,))
    if x == y:
        return 0.9
    i, j = _INITIAL.match(x), _INITIAL.match(y)
    head, tail = (i[0] if i else "") == (j[0] if j else ""), x[i.end() if i else 0 :] == y[j.end() if j else 0 :]
    return 0.6 if head and x[len(i[0]) if i else 0 :][:1] == y[len(j[0]) if j else 0 :][:1] else 0.5 if tail and len(x) > 1 else 0.3 if head else 0.0


def names_near(text: str, names: Iterable[str], *, most: int = 3, at_least: float = 0.68) -> list[str]:
    """Names from a list that sound like some part of the sentence, the closest first. A recognizer that is told about them gets them right."""
    heard, found = pinyin(text), {}
    for name in names:
        want = pinyin(name)
        n = len(want)
        if n < 2 or n > len(heard) or n > 12:
            continue
        best = max(sum(map(_close, want, heard[i : i + n])) / n for i in range(len(heard) - n + 1))
        if best >= at_least + (0.1 if n == 2 else 0.0):
            found[name] = best + n / 100  # the longer one says more
    return sorted(found, key=lambda k: -found[k])[:most]
