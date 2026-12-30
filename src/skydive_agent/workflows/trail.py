"""From things that were done, by the user or by the model, to the steps of a routine."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ..actions.locator import Control
from ..actions.marks import norm_name
from ..actions.win32 import WindowInfo
from ..safety.apps import BROWSER_EXES, AppRules, host_of
from ..safety.privacy import find_numbers
from ..skills.sites import safe_url
from ..types import ActionCommand
from .script import Act, Place, Script, Thing, Var

HIDDEN_KINDS = frozenset({"vault", "bank", "blocked"})  # what happens there is never written down
# These only told the model something.
_READERS = {"files", "find", "clip_read", "apps", "excel_read", "excel_calc", "word_read", "web_read", "web_tabs", "undo", "excel_undo", "word_undo", "flow"}
_ADDRESS_BAR = re.compile(r"地址和?搜索栏|地址栏|搜索或输入|输入网址|address and search|address bar|search (?:or|with)", re.I)
_TOKEN = re.compile(r"\[(卡号|证件号)\d{1,3}\]")
PASSWORD = "输入密码"
UNNAMED = "这里没有认出名字，写一句话说明点什么，到时由 AI 看屏幕来做"
UNREAD = "这里打了字，但读不出内容，请补上"


@dataclass(frozen=True)
class Trace:
    """One thing the program did during a task."""

    cmd: ActionCommand
    window: WindowInfo
    url: str = ""
    control: Control | None = None
    controls: tuple[Control, ...] = ()
    path: tuple[str, ...] = ()
    end: Control | None = None  # of a drag
    note: str = ""  # what a tool said


def place(w: WindowInfo, url: str = "") -> Place:
    cls = w.cls if w.cls.startswith("#") else re.split(r"[\d\[{(:]", w.cls, maxsplit=1)[0]  # some programs put a new number into it every time
    return Place(w.exe, w.title, cls, host_of(url) if w.exe in BROWSER_EXES else "")


def thing(c: Control, controls: Sequence[Control] = (), path: tuple[str, ...] = ()) -> Thing:
    same = [x for x in controls if x.type == c.type and norm_name(x.name) == norm_name(c.name)]
    nth = next((i for i, x in enumerate(same) if x.rect == c.rect), 0)
    return Thing(c.type, c.name, "" if c.aid.isdigit() else c.aid, path, nth if len(same) > 1 else 0, max(1, len(same)))


def _written(verb: str, text: str, p: Place, t: Thing, before: str) -> Act:
    return Act("fill" if verb == "fill" or not before.strip() else "type", text, p, t)


def steps_of(traces: Iterable[Trace], rules: AppRules) -> list[Act]:
    """The steps of a finished task, as far as they changed something."""
    out: list[Act] = []
    for t in traces:
        verb, a, c = t.cmd.verb, t.cmd.args, t.control
        text = str(a.get("text") or "")
        if verb == "open_app":
            out.append(Act("open", text))
        elif verb == "open_url":
            out.append(Act("url", text))
        elif verb == "run_shell":
            out.append(Act("shell", str(a.get("command") or "")))
        elif verb == "tool":
            name = str(a.get("name") or "")
            if name.startswith("web_") and name not in _READERS:
                out.append(Act("say", f"用后台浏览器：{t.note}"))
            elif name not in _READERS:
                out.append(Act("tool", _short(a.get("params")), tool=name, params=dict(a.get("params") or {})))
        elif rules.kind(t.window.exe, t.window.title, t.url) in HIDDEN_KINDS:
            out.append(Act("you", f"在“{t.window.label}”里的操作"))
        elif c is not None and c.password:
            out.append(Act("you", PASSWORD))
        else:
            p = place(t.window, t.url)
            what = thing(c, t.controls, t.path) if c is not None and (c.name or c.editable or c.aid) else None
            if verb in ("click", "double_click", "right_click"):
                if what is not None:
                    out.append(Act(verb, place=p, what=what, state=None if c is None or c.checked is None or verb != "click" else not c.checked))
                else:
                    named = str(a.get("name") or "")
                    out.append(Act("say", f"{ {'click': '点一下', 'double_click': '双击', 'right_click': '右键点'}[verb] }“{named}”" if named else "", p, note="" if named else UNNAMED))
            elif verb in ("type", "fill"):
                out.append(_written(verb, text, p, what or Thing("edit"), c.value if c is not None else ""))
            elif verb == "press":
                out.append(Act("press", place=p, what=what, keys=tuple(map(str, a.get("keys") or ())), times=int(a.get("times") or 1)))
            elif verb == "drag" and what is not None and t.end is not None and t.end.name:
                out.append(Act("drag", place=p, what=what, to=thing(t.end, t.controls)))
    return out


def _short(params: Any) -> str:
    return "，".join(str(v)[:30] for v in params.values() if isinstance(v, (str, int, float)))[:60] if isinstance(params, dict) else ""


def is_address_bar(a: Act) -> bool:
    return a.place is not None and a.place.exe in BROWSER_EXES and a.what is not None and a.what.type in ("edit", "combobox") and bool(_ADDRESS_BAR.search(a.what.name))


def _same_box(a: Act, b: Act) -> bool:
    return a.what is not None and b.what is not None and (a.what.type, a.what.name, a.what.aid, a.what.path) == (b.what.type, b.what.name, b.what.aid, b.what.path) and (a.place and a.place.exe) == (b.place and b.place.exe)


def tidy(steps: Iterable[Act]) -> list[Act]:
    """Leave out what is not needed to do the same again."""
    out: list[Act] = []
    for a in steps:
        last = out[-1] if out else None
        if last is not None:
            if a.do in ("fill", "type") and a.what and last.do == "click" and _same_box(a, last):
                out.pop()  # filling in puts the caret there by itself
            elif a.do == "fill" and last.do == "press" and last.keys == ("ctrl", "a"):
                out.pop()
            elif a.do == "fill" and last.do == "fill" and a.what and (a.what.name or a.what.aid) and _same_box(a, last):
                out.pop()  # filled in twice, the last one counts
            elif a.do == "you" and last.do == "you" and a.text == last.text:
                continue
            elif a.do == "press" and a.keys == ("enter",) and last.do == "fill" and is_address_bar(last) and (url := _address(last.text)):
                out[-1] = Act("url", url, pause=last.pause)
                continue
            elif a.do == "press" and last.do == "press" and a.keys == last.keys and a.place == last.place and a.keys[-1] in ("up", "down", "left", "right", "tab", "pageup", "pagedown") and a.pause < 1:
                out[-1] = replace(last, times=last.times + a.times)
                continue
        out.append(a)
    while out and out[-1].do == "open":
        if len(out) == 1:
            break
        out.pop()
    # The tab key only moved to a box that is found by its name anyway.
    return [a for i, a in enumerate(out) if not (a.do == "press" and a.keys[-1] == "tab" and set(a.keys) <= {"tab", "shift"} and i + 1 < len(out) and out[i + 1].what is not None)]


def _address(text: str) -> str:
    s = text.strip()
    return safe_url(s) if s and not re.search(r"\s", s) and re.match(r"(?:https?://)?[\w\-]+(?:\.[\w\-]+)+(?::\d+)?(?:[/?#]|$)|https?://", s, re.I) else ""


def without_secrets(script: Script) -> Script:
    """Card and ID numbers are asked for every time instead of being written into the file."""
    values, steps = list(script.values), []

    def name_of(kind: str) -> str:
        if all(v.name != kind for v in values):
            values.append(Var(kind))
        return f"{{{kind}}}"

    for a in script.steps:
        if a.do in ("fill", "type", "say"):
            text = _TOKEN.sub(lambda m: name_of(m[1]), a.text)
            for start, end, kind in reversed(find_numbers(text)):
                text = text[:start] + name_of(kind) + text[end:]
            a = replace(a, text=text)
        steps.append(a)
    return replace(script, steps=steps, values=values)


# --------------------------------------------------------------------------- finding it again
def _count_free(name: str) -> str:
    return norm_name(re.sub(r"\s*[(（\[]?\d+[)）\]]?\s*", "", name))


_TEXTLIKE = {"text", "button", "link", "listitem", "menuitem", "tab", "custom", "image", "group", "treeitem", "cell"}


def _type_fits(want: str, c: Control) -> bool:
    return c.type == want or (c.src == "ocr" and want in _TEXTLIKE) or (want == "text" and c.type in _TEXTLIKE) or {want, c.type} <= {"edit", "document", "combobox"}


def find(what: Thing, controls: Sequence[Control], path_of: Callable[[Control], tuple[str, ...]] = lambda c: ()) -> tuple[Control | None, str]:
    """The one control this step is about, or why there is none."""
    fits = [c for c in controls if _type_fits(what.type, c)]
    name = norm_name(what.name)
    if name:
        hits = [c for c in fits if norm_name(c.name) == name]
        if not hits and what.aid:
            hits = [c for c in fits if c.aid == what.aid and c.type == what.type]
        if not hits and _count_free(what.name):  # 收件箱 (3)
            hits = [c for c in fits if _count_free(c.name) == _count_free(what.name)]
    elif what.aid:
        hits = [c for c in fits if c.aid == what.aid]
    else:
        hits = [c for c in fits if not norm_name(c.name) and c.type == what.type]
        if not hits and what.of == 1:
            hits = [c for c in fits if c.type == what.type]  # the only input box
    if len(hits) > 1:
        exact = [c for c in hits if c.type == what.type]
        hits = exact or hits
    if len(hits) > 1 and what.aid:
        hits = [c for c in hits if c.aid == what.aid] or hits
    if len(hits) > 1 and what.path:
        rated = [(_common(what.path, path_of(c)), c) for c in hits[:12]]
        best = max(n for n, _ in rated)
        if best and sum(n == best for n, _ in rated) == 1:
            hits = [c for n, c in rated if n == best]
    if len(hits) > 1 and len(hits) == what.of:
        hits = [hits[what.nth]] if what.nth < len(hits) else hits
    if len(hits) == 1:
        return hits[0], ""
    return None, f"有 {len(hits)} 个{what.label}，分不清是哪一个" if hits else f"没有找到{what.label}"


def _common(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    n = 0
    for x, y in zip(a, b):
        if norm_name(x) != norm_name(y):
            break
        n += 1
    return n


def fitting(p: Place, windows: Iterable[WindowInfo]) -> list[WindowInfo]:
    """Windows this place may mean, best first."""
    rated = []
    for i, w in enumerate(windows):
        if w.exe != p.exe:
            continue
        same_title, here = w.title == p.title, place(w)
        if p.cls and here.cls != p.cls and not same_title and "#32770" in (p.cls + w.cls):
            continue  # a dialog is not the main window
        score = 4.0 * same_title + 1.0 * (here.cls == p.cls) + _alike(p.title, w.title) - i / 1000
        if w.cls == "#32770" and not same_title and _alike(p.title, w.title) < 0.6:
            continue
        rated.append((score, w))
    return [w for _, w in sorted(rated, key=lambda t: -t[0])]


def _alike(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


__all__ = ["HIDDEN_KINDS", "PASSWORD", "Trace", "UNNAMED", "UNREAD", "find", "fitting", "is_address_bar", "place", "steps_of", "thing", "tidy", "without_secrets"]
