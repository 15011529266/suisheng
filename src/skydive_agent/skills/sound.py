"""Names that sound alike: speech recognition often writes a different character with the same pronunciation."""
from __future__ import annotations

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
