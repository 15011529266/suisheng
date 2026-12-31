"""Streaming parser for the step grammar: one action per line, targets are mark numbers (`@12`).

The model may return up to `MAX_STEPS` lines per turn::

    click @12
    type @13 "日报"
    press enter

Lines are handed out as soon as they are complete, and the text of `type` / `fill` is handed out
while it is still being generated, so it shows up in the input box without waiting for the end.
A JSON array of actions is understood as well (`[{"action": "click", "target": 12}, ...]`).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..types import ActionCommand

MAX_STEPS = 5

TEXT_VERBS = frozenset({"type", "fill"})
_STRING_VERBS = frozenset({"open_app", "open_url", "say", "ask", "note", "done", "fail", "escalate", "plan", "next", "goal"})
_POINTER_VERBS = frozenset({"click", "double_click", "right_click", "middle_click", "move"})
_FREE_VERBS = frozenset({"say", "note", "plan", "next", "goal", "done", "fail", "noop"})  # do not count towards MAX_STEPS
_SHAPES = frozenset({"circle", "arrow", "bubble", "highlight", "number"})
_VERB_ALIASES = {
    "reply": "say", "answer": "say", "speak": "say", "tell": "say",
    "tap": "click", "left_click": "click", "dblclick": "double_click", "doubleclick": "double_click",
    "rightclick": "right_click", "hover": "move", "mouse_move": "move",
    "input": "type", "write": "type", "type_text": "type", "set_value": "fill", "set_text": "fill",
    "key": "press", "keypress": "press", "hotkey": "press", "shortcut": "press",
    "zoom": "zoom_in", "launch": "open_app", "open": "open_app", "goto": "open_url", "navigate": "open_url",
    "finish": "done", "finished": "done", "complete": "done", "give_up": "fail", "sleep": "wait",
    "remember": "note", "understand": "goal", "understood": "goal", "intent": "goal", "question": "ask", "shell": "run_shell", "run_bash": "run_shell", "bash": "run_shell",
}
VERBS = frozenset(
    TEXT_VERBS | _STRING_VERBS | _POINTER_VERBS
    | {"press", "scroll", "drag", "wait", "zoom_in", "annotate", "tool", "run_shell", "noop"}
)

# Smaller models write a tool like a verb: `folder "下载"`, `close_window`. The value goes to the parameter that matters.
_TOOL_VERBS = {"folder": "name", "settings": "page", "find": "name", "open_file": "path", "files": "in", "window": "do", "media": "key", "volume": "", "brightness": "", "rename": "", "mkdir": "path",
               "trash": "", "undo": "", "apps": "find", "clip_read": "", "clip_write": "text", "end_app": "name"}
_WINDOW_VERB = re.compile(r"^(close|min|max|minimi[sz]e|maximi[sz]e|restore)_?(?:window|app)$")

_QUOTES = {'"': '"', "“": "”", "'": "'", "‘": "’", "「": "」", "『": "』"}
_PREFIX_RE = re.compile(r"^(?:[-*•>]+\s+|\d{1,2}[.)、]\s*|`+)")
_HEAD_RE = re.compile(r"\s*([A-Za-z_]+)([\s:：(]*)")
_MARK_RE = re.compile(r"^(?:[@#]\s*(\d{1,3})|\[[@#]?(\d{1,3})\])$")
_NUM_RE = re.compile(r"^[(\[]?\s*-?\d+(?:\.\d+)?\s*[)\],，]?$")
_THINK_OPEN, _THINK_CLOSE = "<think>", "</think>"
_PATH_TOKEN_RE = re.compile(r"(?:^|[^A-Za-z])[A-Za-z]:(?:\\|$)|^\\\\|^%[A-Za-z_]+%|^\.{1,2}(?:\\|$)")
_TOKEN_BREAK = set(" \t\r\n\"'<>|,;，。；（）()“”")
_KEY_ALIASES = {
    "return": "enter", "回车": "enter", "esc": "escape", "del": "delete", "ins": "insert", "pgup": "pageup",
    "pgdn": "pagedown", "pgdown": "pagedown", "page_up": "pageup", "page_down": "pagedown", "control": "ctrl",
    "windows": "win", "cmd": "win", "command": "win", "option": "alt", "spacebar": "space", "arrowup": "up",
    "arrowdown": "down", "arrowleft": "left", "arrowright": "right", "bksp": "backspace", "back_space": "backspace",
}


@dataclass(frozen=True)
class StepEvent:
    """`cmd` carries a complete action; `type_*` events stream the text of one `type`/`fill` action."""

    kind: str  # "cmd" | "type_start" | "type_text" | "type_end" | "bad"
    cmd: ActionCommand | None = None
    text: str = ""


# --------------------------------------------------------------------------- text
class TextUnescaper:
    r"""Incremental `\n`, `\t`, `\"` decoding that leaves Windows paths such as `C:\new` alone."""

    def __init__(self) -> None:
        self._token = ""

    def _note(self, ch: str) -> str:
        self._token = "" if ch in _TOKEN_BREAK else (self._token + ch)[-260:]
        return ch

    @property
    def in_path(self) -> bool:
        return bool(_PATH_TOKEN_RE.search(self._token))

    def unc_prefix(self, buf: str, i: int, *, final: bool) -> bool | None:
        r"""True when `buf[i:]` is an unescaped network path (`\\server\share`), None while undecided."""
        if self._token or not buf.startswith("\\\\", i):
            return False
        m = re.match(r"[\w.\-]*", buf[i + 2 :])
        name, rest = m.group(0), buf[i + 2 + m.end() :]
        if not rest or rest == "\\":
            return False if final else None
        return bool(name) and rest[0] == "\\" and rest[1] != "\\"

    def literal(self, text: str) -> str:
        return "".join(self._note(ch) for ch in text)

    def plain(self, ch: str) -> str:
        return self._note(ch)

    def escaped(self, ch: str, quote: str) -> str:
        """Decode a backslash followed by `ch`."""
        if ch == "\\":
            return self._note("\\")
        if ch == quote or ch in "\"'":
            return self._note(ch)
        if ch in "ntr" and not self.in_path:
            return "" if ch == "r" else self._note("\n" if ch == "n" else "\t")
        if ch == "/" and not self.in_path:
            return self._note("/")
        return self._note("\\") + self._note(ch)


def unquote(raw: str) -> str:
    """Decode one complete, possibly quoted, argument. Inner quotes need no escaping."""
    s = raw.strip()
    if len(s) >= 2 and s[0] in _QUOTES and s[-1] == _QUOTES[s[0]]:
        quote, body = s[-1], s[1:-1]
    elif s[:1] in _QUOTES:  # the model forgot the closing quote
        quote, body = _QUOTES[s[0]], s[1:]
    else:
        return s
    dec, out, i = TextUnescaper(), [], 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            unc = dec.unc_prefix(body, i, final=True)
            out.append(dec.literal("\\\\") if unc else dec.escaped(body[i + 1], quote))
            i += 2
            continue
        out.append(dec.plain(ch))
        i += 1
    return "".join(out)


# --------------------------------------------------------------------------- one line
def _tokens(body: str) -> list[str]:
    """Split on blanks and commas, keeping quoted strings and JSON objects whole."""
    out: list[str] = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch in " \t,，;；":
            i += 1
            continue
        if ch in _QUOTES:
            close, j = _QUOTES[ch], i + 1
            while j < n and not (body[j] == close and body[j - 1] != "\\"):
                j += 1
            out.append(body[i : min(n, j + 1)])
            i = j + 1
            continue
        if ch == "{":
            out.append(body[i:])
            break
        j = i
        while j < n and body[j] not in " \t,，;；" and (body[j] not in _QUOTES or body[j] == "'"):
            j += 1
        out.append(body[i:j])
        i = max(j, i + 1)
    return out


def _mark(tok: str) -> int | None:
    m = _MARK_RE.match(tok)
    return int(m.group(1) or m.group(2)) if m else None


def _num(tok: str) -> float | None:
    return float(tok.strip("()[],， ")) if _NUM_RE.match(tok) else None


def _is_text(tok: str) -> bool:
    return tok[:1] in _QUOTES


def parse_keys(raw: str) -> list[str]:
    """`ctrl+shift+t` -> ["ctrl", "shift", "t"]; `ctrl++` keeps the plus key."""
    s = raw.strip().strip("\"'“”")
    if not s:
        return []
    if s == "+":
        return ["+"]
    plus = s.endswith("++")
    parts = [p for p in re.split(r"\s*\+\s*|\s+", s[:-1] if plus else s) if p]
    if plus:
        parts.append("+")
    return [_KEY_ALIASES.get(p.lower(), p.lower() if len(p) > 1 or p.isascii() else p) for p in parts]


def _take_target(toks: list[str], *, bare_mark: bool = True) -> tuple[dict[str, Any], list[str]] | None:
    """Read `@12`, `12` or `X Y` from the front of `toks`."""
    if not toks:
        return None
    if (m := _mark(toks[0])) is not None:
        return {"target": m}, toks[1:]
    x = _num(toks[0])
    if x is None:
        return None
    y = _num(toks[1]) if len(toks) > 1 else None
    if y is not None:
        return {"x": x, "y": y}, toks[2:]
    if bare_mark and x == int(x) and 0 < x < 1000:
        return {"target": int(x)}, toks[1:]
    return None


def _name_from(toks: list[str]) -> str:
    return next((unquote(t) for t in toks if _is_text(t)), "").strip()


def _build(verb: str, body: str, raw: str) -> ActionCommand | None:
    body = body.strip()
    if verb in _STRING_VERBS:
        text = unquote(body)
        if not text and verb not in ("done", "fail", "escalate"):
            return None
        return ActionCommand(verb, {"text": text}, raw)
    if verb == "run_shell":
        toks = _tokens(body)
        if len(toks) >= 1 and _is_text(toks[0]):
            return ActionCommand(verb, {"command": unquote(toks[0]), "why": _name_from(toks[1:])}, raw)
        return ActionCommand(verb, {"command": body, "why": ""}, raw) if body else None
    if verb == "tool":
        head, _, rest = body.partition(" ")
        head = head.strip("\"'")
        if not re.fullmatch(r"[^\W\d][\w.\-]*", head):
            return None
        params: dict[str, Any] = {}
        if (key := _TOOL_VERBS.get(head)) and rest.strip() and rest.lstrip()[0] != "{":
            params = {key: unquote(rest)}
        elif rest.strip():
            try:
                obj = json.loads(rest.strip())
            except json.JSONDecodeError:
                return None
            if not isinstance(obj, dict):
                return None
            params = obj
        return ActionCommand(verb, {"name": head, "params": params}, raw)

    toks = _tokens(re.sub(r"^@\s+(?=\d)", "@", body))
    if verb == "noop":
        return ActionCommand(verb, {}, raw)
    if verb == "wait":
        ms = next((v for t in toks if (v := _num(re.sub(r"ms$", "", t, flags=re.I))) is not None), 500.0)
        return ActionCommand(verb, {"ms": int(max(50, min(10_000, ms)))}, raw)
    if verb == "press":
        times = 1
        if len(toks) >= 2 and (v := _num(toks[-1])) is not None and (v > 1 or len(toks) == 2) and not re.fullmatch(r"\d", toks[0]):
            if "+" not in body.rsplit(toks[-1], 1)[0].strip()[-1:]:
                times, body = int(max(1, min(50, v))), body.rsplit(toks[-1], 1)[0]
        keys = parse_keys(body)
        return ActionCommand(verb, {"keys": keys, "times": times}, raw) if keys else None
    if verb == "scroll":
        args: dict[str, Any] = {}
        got = _take_target(toks, bare_mark=False)
        if got is not None:
            args, toks = got
        words = [t.lower() for t in toks]
        nums = [v for t in toks if (v := _num(t)) is not None]
        direction = next((w for w in words if w in ("up", "down", "left", "right", "top", "bottom")), "")
        if not direction and len(nums) >= 2:  # `scroll X Y DX DY` in pixels
            dx, dy = nums[0], nums[1]
            direction = ("down" if dy > 0 else "up") if dy else ("right" if dx > 0 else "left")
            nums = [max(1.0, abs(dy or dx) / 100.0)]
        if not direction:
            return None
        args.update(dir=direction, amount=int(max(1, min(50, nums[0] if nums else 3))))
        return ActionCommand(verb, args, raw)
    if verb == "drag":
        a = _take_target(toks, bare_mark=False)
        b = _take_target([t for t in a[1] if t not in ("->", "→", "to")], bare_mark=False) if a else None
        if not a or not b:
            return None
        return ActionCommand(verb, {"from": a[0], "to": b[0]}, raw)
    if verb == "zoom_in":
        nums = [v for t in toks if (v := _num(t)) is not None]
        if toks and (m := _mark(toks[0])) is not None:
            return ActionCommand(verb, {"target": m}, raw)
        if len(nums) >= 4:
            x1, y1, x2, y2 = nums[:4]
            return ActionCommand(verb, {"box": [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]}, raw)
        got = _take_target(toks)
        return ActionCommand(verb, got[0], raw) if got else None
    if verb == "annotate":
        shape = toks[0].lower() if toks else ""
        if shape in ("clear", "none"):
            return ActionCommand(verb, {"shape": "clear"}, raw)
        if shape not in _SHAPES:
            return None
        got = _take_target(toks[1:])
        if got is None:
            return None
        args, rest = got
        size = [v for t in rest if (v := _num(t)) is not None]
        args["shape"] = shape
        if len(size) >= 2:
            args["w"], args["h"] = size[0], size[1]
        if text := _name_from(rest):
            args["text"] = text
        return ActionCommand(verb, args, raw)
    if verb in _POINTER_VERBS:
        got = _take_target(toks)
        if got is None:
            return None
        args, rest = got
        if name := _name_from(rest):
            args["name"] = name
        if verb == "middle_click":
            return ActionCommand("click", {**args, "button": "middle"}, raw)
        if verb == "click" and (b := next((t.lower() for t in rest if t.lower() in ("left", "right", "middle")), "")):
            if b == "right":
                return ActionCommand("right_click", args, raw)
            if b == "middle":
                args["button"] = b
        return ActionCommand(verb, args, raw)
    return None


def _clean(line: str) -> str:
    s = line.strip()
    s = _PREFIX_RE.sub("", s).strip()
    while s.endswith("`"):
        s = s[:-1].rstrip()
    return s


def split_verb(line: str) -> tuple[str, str] | None:
    """Return (verb, rest) when `line` starts with a known verb."""
    m = _HEAD_RE.match(line)
    if not m:
        return None
    word, sep, rest = m.group(1).lower(), m.group(2), line[m.end():]
    if rest and not sep and rest[0] not in _QUOTES and rest[0] not in "@#[":
        return None  # e.g. `click了按钮`
    if "(" in sep and rest.rstrip().endswith(")"):
        rest = rest.rstrip()[:-1]
    if word in _SHAPES and word != "number":  # `circle @12` is shorthand for `annotate circle @12`
        return "annotate", f"{word} {rest}"
    verb = _VERB_ALIASES.get(word, word)
    if verb not in VERBS and word in _TOOL_VERBS:
        return "tool", f"{word} {rest}"
    if verb not in VERBS and (m := _WINDOW_VERB.match(word)):
        return "tool", f'window {{"do":"{m.group(1)[:3] if m.group(1).startswith("m") else m.group(1)}"}}'
    return (verb, rest) if verb in VERBS else None


def parse_step_line(line: str) -> ActionCommand | None:
    s = _clean(line)
    if not s or s.startswith(("#", "//")):
        return None
    hit = split_verb(s)
    if hit is None:
        return None
    verb, rest = hit
    if verb in TEXT_VERBS:
        head = _text_head(rest)
        if head is None:
            return None
        args, body = head
        text = unquote(body)
        return ActionCommand(verb, {**args, "text": text}, s) if text or verb == "fill" else None
    return _build(verb, rest, s)


def _text_head(rest: str) -> tuple[dict[str, Any], str] | None:
    """Split `@13 "text"` into its target and the still-encoded text."""
    s = rest.lstrip()
    m = re.match(r"[@#\[](\d{1,3})\]?\s*", s)
    if m:
        return {"target": int(m.group(1))}, s[m.end():]
    m = re.match(r"(\d+(?:\.\d+)?)[\s,，]+(\d+(?:\.\d+)?)\s+(?=[\"“「『])", s)
    if m:
        return {"x": float(m.group(1)), "y": float(m.group(2))}, s[m.end():]
    return {}, s


# --------------------------------------------------------------------------- JSON
def command_from_json(obj: Any) -> ActionCommand | None:
    if not isinstance(obj, dict):
        return None
    d = {str(k).lower(): v for k, v in obj.items()}
    word = next((str(d[k]).strip().lower() for k in ("action", "verb", "op", "name") if isinstance(d.get(k), str)), "")
    if not word and str(d.get("type", "")).lower() in (VERBS | set(_VERB_ALIASES)):
        word = str(d.pop("type")).lower()
    verb = _VERB_ALIASES.get(word, word)
    raw = json.dumps(obj, ensure_ascii=False)
    if verb in _SHAPES:
        d["shape"], verb = verb, "annotate"
    if verb not in VERBS:
        return None
    args: dict[str, Any] = {}
    tgt = next((d[k] for k in ("target", "mark", "id", "element", "index") if d.get(k) is not None), None)
    if isinstance(tgt, bool):
        tgt = None
    if isinstance(tgt, (int, float)):
        args["target"] = int(tgt)
    elif isinstance(tgt, str) and (m := re.fullmatch(r"[@#\[]?\s*(\d{1,3})\]?", tgt.strip())):
        args["target"] = int(m.group(1))
    if "target" not in args:
        pos = d.get("position") or d.get("coordinate") or d.get("point")
        if isinstance(pos, (list, tuple)) and len(pos) >= 2:
            d.setdefault("x", pos[0])
            d.setdefault("y", pos[1])
        if isinstance(d.get("x"), (int, float)) and isinstance(d.get("y"), (int, float)):
            args["x"], args["y"] = float(d["x"]), float(d["y"])
    text = next((str(d[k]) for k in ("text", "value", "content", "message", "app", "url", "summary", "reason") if d.get(k) is not None), "")
    if verb in TEXT_VERBS:
        return ActionCommand(verb, {**args, "text": text}, raw) if text or verb == "fill" else None
    if verb in _STRING_VERBS:
        return ActionCommand(verb, {"text": text}, raw) if text or verb in ("done", "fail", "escalate") else None
    if verb in _POINTER_VERBS:
        if not args:
            return None
        if isinstance(name := d.get("label") or d.get("name") or d.get("text"), str) and name.lower() != word:
            args["name"] = name
        return ActionCommand(verb, args, raw)
    if verb == "press":
        keys = d.get("keys") or d.get("key") or text
        klist = [k for part in keys for k in parse_keys(str(part))] if isinstance(keys, list) else parse_keys(str(keys))
        return ActionCommand(verb, {"keys": klist, "times": int(d.get("times") or 1)}, raw) if klist else None
    if verb == "scroll":
        direction = str(d.get("dir") or d.get("direction") or "down").lower()
        return ActionCommand(verb, {**args, "dir": direction, "amount": int(d.get("amount") or 3)}, raw)
    if verb == "wait":
        return ActionCommand(verb, {"ms": int(max(50, min(10_000, float(d.get("ms") or d.get("duration") or 500))))}, raw)
    if verb == "zoom_in":
        box = d.get("box") or d.get("region")
        if isinstance(box, (list, tuple)) and len(box) >= 4:
            return ActionCommand(verb, {"box": [float(v) for v in box[:4]]}, raw)
        return ActionCommand(verb, args, raw) if args else None
    if verb == "annotate":
        shape = str(d.get("shape") or "circle").lower()
        if shape == "clear":
            return ActionCommand(verb, {"shape": "clear"}, raw)
        if shape not in _SHAPES or not args:
            return None
        return ActionCommand(verb, {**args, "shape": shape, **({"text": text} if text else {})}, raw)
    if verb == "drag":
        a, b = command_from_json({"action": "move", "target": d.get("from")}), command_from_json({"action": "move", "target": d.get("to")})
        return ActionCommand(verb, {"from": a.args, "to": b.args}, raw) if a and b else None
    if verb == "run_shell":
        cmd = str(d.get("command") or text)
        return ActionCommand(verb, {"command": cmd, "why": str(d.get("why") or d.get("description") or "")}, raw) if cmd else None
    if verb == "tool":
        name = str(d.get("tool") or d.get("tool_name") or "")
        params = d.get("params") or d.get("args") or d.get("arguments") or {}
        return ActionCommand(verb, {"name": name, "params": params}, raw) if name and isinstance(params, dict) else None
    return ActionCommand(verb, args, raw)


class _JsonObjects:
    """Pull complete `{...}` objects out of a growing JSON array, whatever wraps it."""

    def __init__(self) -> None:
        self.buf = ""
        self._pos = 0

    def feed(self, chunk: str) -> list[Any]:
        self.buf += chunk
        out: list[Any] = []
        while (start := self.buf.find("{", self._pos)) >= 0:
            # Step into the wrapper of `{"actions": [ ... ]}`.
            wrap = re.match(r'\{\s*"(?:actions|steps)"\s*:\s*\[', self.buf[start:])
            if wrap:
                self._pos = start + wrap.end()
                continue
            end = self._match(start)
            if end is None:
                break
            try:
                out.append(json.loads(self.buf[start:end]))
            except json.JSONDecodeError:
                pass
            self._pos = end
        return out

    def _match(self, start: int) -> int | None:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(self.buf)):
            ch = self.buf[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return i + 1
        return None


# --------------------------------------------------------------------------- stream
class StepParser:
    """Feed model output in, get `StepEvent`s out as early as possible."""

    def __init__(self, *, max_steps: int = MAX_STEPS) -> None:
        self.max_steps = max_steps
        self.count = 0
        self.overflow = False
        self._buf = ""
        self._started = False
        self._in_think = False
        self._json: _JsonObjects | None = None
        # state of a `type`/`fill` line whose text is streaming
        self._verb = ""
        self._args: dict[str, Any] = {}
        self._quote = ""
        self._dec = TextUnescaper()
        self._text: list[str] = []
        self._raw_head = ""

    # -- public
    def feed(self, chunk: str) -> list[StepEvent]:
        self._buf += chunk
        return self._pump(final=False)

    def flush(self) -> list[StepEvent]:
        return self._pump(final=True)

    # -- internals
    def _emit(self, out: list[StepEvent], cmd: ActionCommand | None) -> None:
        if cmd is None:
            return
        if cmd.verb not in _FREE_VERBS:
            if self.count >= self.max_steps:
                self.overflow = True
                return
            self.count += 1
        out.append(StepEvent("cmd", cmd))

    def _pump(self, *, final: bool) -> list[StepEvent]:
        out: list[StepEvent] = []
        while True:
            if self._in_think:
                end = self._buf.find(_THINK_CLOSE)
                if end < 0:
                    self._buf = "" if final else self._buf[-len(_THINK_CLOSE):]
                    return out
                self._buf = self._buf[end + len(_THINK_CLOSE):]
                self._in_think = False
                continue
            if self._verb:
                if not self._pump_text(out, final=final):
                    return out
                continue
            if not self._started:
                head = self._buf.lstrip()
                if head.startswith("```"):  # opening fence such as ```json
                    nl = head.find("\n")
                    if nl < 0 and not final:
                        return out
                    self._buf = head[nl + 1:] if nl >= 0 else ""
                    head = self._buf.lstrip()
                if not head or (not final and any(len(head) < len(w) and w.startswith(head) for w in (_THINK_OPEN, "```"))):
                    return out
                if head.startswith(_THINK_OPEN):
                    self._buf = head[len(_THINK_OPEN):]
                    self._in_think = True
                    continue
                self._started = True
                if head[0] in "[{" and not re.match(r"\[\d{1,3}\]", head):
                    self._json = _JsonObjects()
            if self._json is not None:
                objs = self._json.feed(self._buf)
                self._buf = ""
                for obj in objs:
                    self._emit(out, command_from_json(obj))
                return out
            # A `type` line starts streaming as soon as its opening quote is visible.
            line_end = self._buf.find("\n")
            line = self._buf if line_end < 0 else self._buf[:line_end]
            if self._begin_text(out, line, complete=line_end >= 0 or final):
                continue
            if line_end < 0:
                if final and line.strip():
                    self._buf = ""
                    self._line(out, line)
                return out
            self._buf = self._buf[line_end + 1:]
            self._line(out, line)

    def _line(self, out: list[StepEvent], line: str) -> None:
        s = _clean(line)
        if s.startswith("<") and _THINK_OPEN in s:
            self._in_think = _THINK_CLOSE not in s
            return
        if s[:1] == "{" and s[-1:] == "}":
            try:
                self._emit(out, command_from_json(json.loads(s)))
                return
            except json.JSONDecodeError:
                pass
        cmd = parse_step_line(line)
        if cmd is not None:
            self._emit(out, cmd)
        elif s and not s.startswith(("#", "//", "```")) and split_verb(s) is not None:
            out.append(StepEvent("bad", text=s[:200]))

    def _begin_text(self, out: list[StepEvent], line: str, *, complete: bool) -> bool:
        s = _PREFIX_RE.sub("", line.lstrip())
        hit = split_verb(s)
        if hit is None or hit[0] not in TEXT_VERBS:
            return False
        verb, rest = hit
        head = _text_head(rest)
        if head is None:
            return False
        args, body = head
        if not body or body[0] not in _QUOTES:
            return False  # unquoted text: wait for the whole line
        if not complete and not args and re.match(r"^\s*[\d@#\[]", rest):
            return False
        if self.count >= self.max_steps:
            self.overflow = True
            return False
        consumed = len(line) - len(body) + 1
        self._verb, self._args, self._quote = verb, args, _QUOTES[body[0]]
        self._dec, self._text = TextUnescaper(), []
        self._raw_head = line[:consumed].strip()
        self._buf = self._buf[consumed:]
        self.count += 1
        out.append(StepEvent("type_start", ActionCommand(verb, dict(args), self._raw_head)))
        return True

    def _finish_text(self, out: list[StepEvent]) -> None:
        text = "".join(self._text)
        out.append(StepEvent("type_end", ActionCommand(self._verb, {**self._args, "text": text}, f"{self._raw_head}{text}{self._quote}")))
        self._verb = ""

    def _pump_text(self, out: list[StepEvent], *, final: bool) -> bool:
        """Decode streamed text. Returns True once the closing quote was consumed."""
        buf, i, n, piece = self._buf, 0, len(self._buf), []
        closed = False
        while i < n:
            ch = buf[i]
            if ch == "\\":
                if i + 1 >= n:
                    if final:
                        piece.append(self._dec.plain("\\"))
                        i += 1
                    break
                nxt = buf[i + 1]
                unc = self._dec.unc_prefix(buf, i, final=final)
                if unc is None:
                    break
                if unc:
                    piece.append(self._dec.literal("\\\\"))
                    i += 2
                    continue
                if nxt == self._quote and self._dec.in_path:
                    # `"C:\Users\"`: the quote closes the string when nothing follows it on the line.
                    tail = self._after_quote(buf, i + 2, final)
                    if tail is None:
                        break
                    if tail >= 0:
                        piece.append(self._dec.plain("\\"))
                        i, closed = tail, True
                        break
                piece.append(self._dec.escaped(nxt, self._quote))
                i += 2
                continue
            if ch == self._quote:
                tail = self._after_quote(buf, i + 1, final)
                if tail is None:
                    break
                if tail >= 0:
                    i, closed = tail, True
                    break
                piece.append(self._dec.plain(ch))  # an inner quote the model did not escape
                i += 1
                continue
            if ch == "\n":
                verdict = self._newline_ends_text(buf, i + 1, final)
                if verdict is None:
                    break
                if verdict:
                    i, closed = i + 1, True
                    break
            piece.append(self._dec.plain(ch))
            i += 1
        self._buf = buf[i:]
        if piece:
            text = "".join(piece)
            self._text.append(text)
            out.append(StepEvent("type_text", text=text))
        if not closed and final:
            closed = True
            self._buf = ""
        if closed:
            self._finish_text(out)
        return closed

    @staticmethod
    def _after_quote(buf: str, i: int, final: bool) -> int | None:
        """Index after the line break when a quote at `i - 1` ends the line, -1 when it is an inner quote."""
        j = i
        while j < len(buf) and buf[j] in " \t\r`)":
            j += 1
        if j >= len(buf):
            return j if final else None
        if buf[j] == "\n":
            return j + 1
        if buf[j] == "#":  # trailing comment
            nl = buf.find("\n", j)
            if nl < 0:
                return len(buf) if final else None
            return nl + 1
        return -1

    @staticmethod
    def _newline_ends_text(buf: str, i: int, final: bool) -> bool | None:
        """A raw line break inside quotes is text, unless the next line is clearly another action."""
        nl = buf.find("\n", i)
        nxt = buf[i:] if nl < 0 else buf[i:nl]
        word = re.match(r"\s*([A-Za-z_]+)", nxt)
        if word is None:
            return False if (nxt.strip() or nl >= 0 or final) else None
        if nl < 0 and not final and len(nxt) < 24 and not re.search(r"[\s\"@]", nxt.strip()):
            return None
        verb = _VERB_ALIASES.get(word.group(1).lower(), word.group(1).lower())
        if verb not in VERBS:
            return False
        rest = nxt[word.end():].strip()
        if not rest and nl < 0 and not final:
            return None
        looks_like_action = (
            rest[:1] in "@\"“" and bool(rest)
            or (verb == "press" and bool(re.fullmatch(r"[\w+]+(?:\s+\d+)?", rest)))
            or (verb in _POINTER_VERBS and bool(re.match(r"\d", rest)))
            or (verb in ("wait", "scroll", "done", "noop") and bool(re.fullmatch(r"[\w\s]*", rest)))
        )
        if not looks_like_action and nl < 0 and not final and len(rest) < 3:
            return None
        return looks_like_action


def parse_steps(text: str, *, max_steps: int = MAX_STEPS) -> list[ActionCommand]:
    """Parse a complete reply in one go."""
    parser = StepParser(max_steps=max_steps)
    events = parser.feed(text) + parser.flush()
    return [e.cmd for e in events if e.kind in ("cmd", "type_end") and e.cmd is not None]
