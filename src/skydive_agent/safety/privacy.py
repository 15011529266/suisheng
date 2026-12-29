"""The only way out: every picture and every text for a cloud model passes through `Shield`.

* Pictures are blacked out where they show password boxes, card and ID numbers, black-listed windows
  and windows that are not being worked on. Only pictures sealed here may be sent.
* Texts get the same treatment. Card and ID numbers become placeholders such as ``[卡号1]``; the real
  value stays on this computer and is put back when the model asks to type the placeholder.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Iterable

import numpy as np

from .apps import AppRules

Rect = tuple[int, int, int, int]


class PrivacyError(RuntimeError):
    """Something that was not cleared was about to leave this computer."""


# ------------------------------------------------------------------ numbers
_DIGITS = re.compile(r"(?<![\dA-Za-z.])\d(?:[ \-\u00a0\u2009]?\d){11,19}[Xx]?(?![\dA-Za-z]|\.\d)")
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def cn_id_ok(s: str) -> bool:
    if len(s) != 18 or not s[:17].isdigit():
        return False
    month, day = int(s[10:12]), int(s[12:14])
    if not (1900 <= int(s[6:10]) <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return False
    return "10X98765432"[sum(int(c) * w for c, w in zip(s, _ID_WEIGHTS)) % 11] == s[17].upper()


def find_numbers(text: str) -> list[tuple[int, int, str]]:
    """(start, end, kind) of every bank card and Chinese ID number."""
    out: list[tuple[int, int, str]] = []
    for m in _DIGITS.finditer(text or ""):
        raw = re.sub(r"\D(?<![Xx])", "", m.group(0))
        if cn_id_ok(raw):
            out.append((m.start(), m.end(), "证件号"))
            continue
        digits = raw.rstrip("Xx")
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and luhn_ok(digits):
            end = m.end() - (len(raw) - len(digits))
            out.append((m.start(), end, "卡号"))
    return out


class Vault:
    """Placeholders for sensitive numbers, valid until the program ends. Never written to disk."""

    _TOKEN = re.compile(r"[\[【〔]\s*(卡号|证件号)\s*(\d{1,3})\s*[\]】〕]")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_value: dict[str, str] = {}
        self._by_token: dict[str, str] = {}

    def mask(self, text: str) -> str:
        hits = find_numbers(text)
        if not hits:
            return text
        out, pos = [], 0
        with self._lock:
            for a, b, kind in hits:
                raw = text[a:b]
                key = re.sub(r"[ \-\u00a0\u2009]", "", raw).upper()
                token = self._by_value.get(key)
                if token is None:
                    token = f"[{kind}{sum(1 for t in self._by_token if t.startswith('[' + kind)) + 1}]"
                    self._by_value[key], self._by_token[token] = token, raw
                out += (text[pos:a], token)
                pos = b
        return "".join(out) + text[pos:]

    def restore(self, text: str) -> str:
        with self._lock:
            return self._TOKEN.sub(lambda m: self._by_token.get(f"[{m.group(1)}{m.group(2)}]", m.group(0)), text) if self._by_token else text


# ------------------------------------------------------------------ settings and shield
@dataclass
class PrivacySettings:
    mask_passwords: bool = True
    mask_numbers: bool = True
    mask_other_windows: bool = True
    # exe -> "allow" | "never"; chats that are not listed are asked about once.
    chats: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Sent:
    """What left this computer, for the "what was sent" window. Kept in memory only."""

    ts: float
    provider: str
    text: str
    images: tuple[bytes, ...]


class Shield:
    def __init__(self, settings: PrivacySettings | None = None, rules: AppRules | None = None) -> None:
        self.settings, self.rules = settings or PrivacySettings(), rules or AppRules()
        self.vault = Vault()
        self._sealed: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()
        self._passes: set[str] = set()
        self.sent: deque[Sent] = deque(maxlen=20)

    # -- windows
    def window_policy(self, exe: str, title: str = "", url: str = "", *, local: bool = False) -> str:
        """send | black | ask. A local model may see everything."""
        if local:
            return "send"
        kind, exe = self.rules.kind(exe, title, url), (exe or "").lower()
        if kind == "normal" or exe in self._passes:
            return "send"
        if kind == "chat":
            return {"allow": "send", "never": "black"}.get(self.settings.chats.get(exe, ""), "ask")
        return "black"

    def allow_for_task(self, exe: str) -> None:
        self._passes.add((exe or "").lower())

    def end_task(self) -> None:
        self._passes.clear()

    # -- text
    def text(self, s: str) -> str:
        return self.vault.mask(s) if self.settings.mask_numbers else s

    def restore(self, s: str) -> str:
        return self.vault.restore(s)

    # -- pictures
    def number_rects(self, items: Iterable[Any]) -> list[Rect]:
        """Areas that show card or ID numbers. Items have `text`, `rect` and optionally `words` (text, rect)."""
        if not self.settings.mask_numbers:
            return []
        out: list[Rect] = []
        for it in items:
            text, words = it.text, list(getattr(it, "words", ()) or ())
            hits = find_numbers(text)
            if not hits:
                continue
            if not words:
                out.append(it.rect)
                continue
            pos = 0
            for w_text, w_rect in words:
                at = text.find(w_text, pos)
                if at < 0:
                    out.append(it.rect)
                    break
                pos = at + len(w_text)
                if any(a < pos and b > at for a, b, _ in hits):
                    out.append(w_rect)
        return out

    @staticmethod
    def paint(img: np.ndarray, rects: Iterable[Rect], origin: tuple[int, int] = (0, 0), *, pad: int = 2) -> int:
        """Black out screen rectangles in an image whose top left corner is `origin`. Works in place."""
        h, w = img.shape[:2]
        n = 0
        for l, t, r, b in rects:
            x1, y1 = max(0, l - origin[0] - pad), max(0, t - origin[1] - pad)
            x2, y2 = min(w, r - origin[0] + pad), min(h, b - origin[1] + pad)
            if x2 > x1 and y2 > y1:
                img[y1:y2, x1:x2] = 0
                n += 1
        return n

    def seal(self, jpeg: bytes) -> bytes:
        """Mark a finished picture as cleared for the cloud."""
        with self._lock:
            self._sealed[hashlib.sha256(jpeg).hexdigest()] = None
            while len(self._sealed) > 400:
                self._sealed.popitem(last=False)
        return jpeg

    def is_sealed(self, jpeg: bytes) -> bool:
        with self._lock:
            return hashlib.sha256(jpeg).hexdigest() in self._sealed

    # -- the exit
    def outbound(self, messages: list[dict[str, Any]], *, provider: str = "", local: bool = False) -> list[dict[str, Any]]:
        """Return a cleared copy of the request, or refuse it. Every provider calls this last."""
        if local:
            return messages
        out: list[dict[str, Any]] = []
        texts: list[str] = []
        images: list[bytes] = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, str):
                content = self.text(content)
                texts.append(f"[{msg.get('role')}] {content}")
            elif isinstance(content, list):
                parts = []
                for p in content:
                    if p.get("type") == "text":
                        p = {**p, "text": self.text(p.get("text") or "")}
                        texts.append(f"[{msg.get('role')}] {p['text']}")
                    elif p.get("type") == "image_url":
                        raw = _data_url_bytes((p.get("image_url") or {}).get("url") or "")
                        if raw is None or not self.is_sealed(raw):
                            raise PrivacyError("有一张没有经过隐私处理的截图，已拦下，没有发出")
                        images.append(raw)
                    parts.append(p)
                content = parts
            out.append({**msg, "content": content})
        self.sent.append(Sent(time.time(), provider, "\n\n".join(texts[-3:]), tuple(images)))
        return out


def _data_url_bytes(url: str) -> bytes | None:
    head, _, body = url.partition(",")
    if not head.startswith("data:") or not head.endswith(";base64"):
        return None
    try:
        return base64.b64decode(body, validate=True)
    except ValueError:
        return None


def data_url(jpeg: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64,{base64.b64encode(jpeg).decode('ascii')}"
