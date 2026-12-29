"""Dictation: what was said goes to the caret, with spoken symbols and line breaks converted.

Everything here runs on this computer; neither the sound nor the text leaves it.
"""
from __future__ import annotations

import re

_START = re.compile(r"^(?:开始|打开|进入)(?:语音)?(?:听写|语音输入|输入模式|打字模式)(?:模式)?[。.!！]?$|^start dictation$", re.I)
_STOP = re.compile(r"^(?:停止|结束|退出|关闭)(?:语音)?(?:听写|语音输入|输入模式|打字模式)(?:模式)?[。.!！]?$|^听写(?:结束|完毕)[。.!！]?$|^stop dictation$", re.I)
_TYPE = re.compile(r"^(?:请|帮我|给我)?(?:在(?:这里|光标处))?(?:输入|打字|打上|键入|敲入)(?:文字|内容|一下)?[，,：: ]*(?P<text>.+)$", re.S)
# "输入法", "输入框" and so on are not commands.
_NOT_TYPE = re.compile(r"^(?:法|框|栏|设备|源|信号|电压|密码错|不了|有误|错误)")

SYMBOLS: tuple[tuple[str, str], ...] = (
    ("另起一段", "\n\n"), ("新段落", "\n\n"), ("换行", "\n"), ("回车换行", "\n"), ("另起一行", "\n"), ("空一行", "\n\n"), ("空格", " "), ("制表符", "\t"),
    ("省略号", "……"), ("破折号", "——"), ("感叹号", "！"), ("叹号", "！"), ("问号", "？"), ("句号", "。"), ("逗号", "，"), ("顿号", "、"), ("冒号", "："), ("分号", "；"),
    ("左双引号", "“"), ("右双引号", "”"), ("左引号", "“"), ("右引号", "”"), ("左括号", "（"), ("右括号", "）"), ("左书名号", "《"), ("右书名号", "》"),
    ("左方括号", "["), ("右方括号", "]"), ("左大括号", "{"), ("右大括号", "}"), ("左尖括号", "<"), ("右尖括号", ">"),
    ("艾特", "@"), ("小老鼠", "@"), ("at符号", "@"), ("井号", "#"), ("美元符号", "$"), ("人民币符号", "￥"), ("百分号", "%"), ("星号", "*"), ("与符号", "&"), ("和符号", "&"),
    ("加号", "+"), ("减号", "-"), ("等号", "="), ("下划线", "_"), ("中划线", "-"), ("连字符", "-"), ("反斜杠", "\\"), ("斜杠", "/"), ("竖线", "|"), ("波浪号", "~"), ("英文句号", "."),
    ("英文逗号", ","), ("英文冒号", ":"), ("英文点", "."), ("脱字符", "^"), ("反引号", "`"),
)
_SYMBOL_RE = re.compile("|".join(re.escape(k) for k, _ in sorted(SYMBOLS, key=lambda kv: -len(kv[0]))), re.I)
_VALUE = {k.lower(): v for k, v in SYMBOLS}
_CASED = re.compile(r"(大写|小写)(?:字母)?\s*((?:[A-Za-z](?![a-z])[\s,，、。]*)+)")
_PUNCT = "，。！？、；：,.!?;: "
_SPOKEN_ONLY = re.compile(r"^[，。！？、；：,.!?;:\s]*$")


def is_start(text: str) -> bool:
    return bool(_START.match(text.strip()))


def is_stop(text: str) -> bool:
    return bool(_STOP.match(text.strip()))


def command(text: str) -> str | None:
    """The part to write when the sentence is "输入 …", else None."""
    m = _TYPE.match(text.strip())
    if not m or _NOT_TYPE.match(m.group("text")):
        return None
    body = m.group("text").strip()
    quoted = re.fullmatch(r"[“\"「](.*)[”\"」]", body, re.S)
    return quoted.group(1) if quoted else body


def spoken(text: str) -> str:
    """Turn spoken symbols into characters: "你好逗号世界" -> "你好，世界"."""
    s = text.strip()
    s = _CASED.sub(lambda m: "".join(ch.upper() if m.group(1) == "大写" else ch.lower() for ch in m.group(2) if ch.isalpha()), s)
    out, pos, converted = "", 0, False
    for m in _SYMBOL_RE.finditer(s):
        if _mentions(s, m.start(), m.end()):
            continue
        # The recogniser often puts its own comma around a spoken symbol; only one of them is wanted.
        value = _VALUE[m.group(0).lower()]
        out = (out + s[pos : m.start()]).rstrip("，、；,; " if "\n" in value else _PUNCT) + value
        pos = m.end()
        while pos < len(s) and s[pos] in _PUNCT:
            pos += 1
        converted = True
    out += s[pos:]
    return out if converted or out != text.strip() else text.strip()


def _mentions(s: str, a: int, b: int) -> bool:
    """ "加个逗号", "这个句号" talk about the symbol instead of dictating it."""
    return bool(re.search(r"(?:一个|这个|那个|个|把|的|用|加|改成|换成|叫)$", s[max(0, a - 2) : a])) and not _SPOKEN_ONLY.match(s[:a])


def sentence(text: str, *, first: bool = True) -> str:
    """One finished phrase in dictation mode."""
    s = spoken(text)
    # A single short word does not want the full stop that the recogniser adds.
    if re.fullmatch(r"[^\s，。！？,.!?]{1,8}[。.]", s) and first:
        s = s[:-1]
    return s
