"""What a saved routine looks like: a list of steps, each with its window, the thing in it, and the content.

Plain JSON in one file per routine, tied to no model. `{name}` in a text stands for a value that changes:
a date that is worked out anew, or something the user is asked for.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import MISSING, asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from ..actions.desk import APP_NAMES
from ..actions.locator import ZH_TYPES
from ..actions.marks import norm_name
from ..skills.sound import alike
from . import dates

VERSION = 1
KINDS = {"open", "url", "click", "double_click", "right_click", "fill", "type", "press", "drag", "scroll", "tool", "shell", "say", "you"}
ON_THINGS = {"click", "double_click", "right_click", "fill", "type"}
MAX_STEPS = 200
_KEY_NAMES = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win", "enter": "回车", "escape": "Esc", "tab": "Tab", "space": "空格", "delete": "Delete", "backspace": "退格", "up": "↑", "down": "↓",
              "left": "←", "right": "→", "pageup": "PageUp", "pagedown": "PageDown", "home": "Home", "end": "End"}
_HOLE = re.compile(r"\{([^{}\n]{1,20})\}")


class ScriptError(ValueError):
    """Something the user should read."""


@dataclass(frozen=True)
class Place:
    """The window of a step."""

    exe: str = ""
    title: str = ""
    cls: str = ""
    host: str = ""  # web site, for browsers

    @property
    def app(self) -> str:
        return APP_NAMES.get(self.exe, self.exe.removesuffix(".exe"))


@dataclass(frozen=True)
class Thing:
    """A control, as it can be found again."""

    type: str = ""
    name: str = ""
    aid: str = ""  # id given by the program
    path: tuple[str, ...] = ()  # names of what it is in, from the inside out
    nth: int = 0  # among those with the same type and name
    of: int = 1

    @property
    def label(self) -> str:
        return f"“{self.name}”" if self.name else ZH_TYPES.get(self.type, "控件")


@dataclass(frozen=True)
class Act:
    """One step."""

    do: str
    text: str = ""  # content, address, program, command, sentence
    place: Place | None = None
    what: Thing | None = None
    to: Thing | None = None  # end of a drag
    keys: tuple[str, ...] = ()
    times: int = 1
    tool: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    state: bool | None = None  # what a checkbox is meant to be afterwards
    wait: bool = False  # open: the step before brings the window up
    pause: float = 0.0  # seconds the user waited before this step
    note: str = ""  # something to clear up before the routine is complete

    def line(self, values: Mapping[str, str] | None = None) -> str:
        """The step in words."""
        text = fill_in(self.text, values) if values is not None else self.text
        what = fill_in(self.what.label, values) if self.what and values is not None else self.what.label if self.what else ""
        short = text if len(text) <= 60 else text[:60] + "…"
        keys = "+".join(_KEY_NAMES.get(k, k.upper()) for k in self.keys) + (f" {self.times} 次" if self.times > 1 else "")
        verb = {"click": "点", "double_click": "双击", "right_click": "右键点"}.get(self.do)
        if verb:
            return f"{verb}{what}" + ("" if self.state is None else "，勾上" if self.state else "，取消勾选")
        return {
            "open": f"{'等' if self.wait else '打开'} {text}{'打开' if self.wait else ''}", "url": f"打开网页 {short}", "fill": f"在{what}填入“{short}”", "type": f"在{what}后面接着写“{short}”",
            "press": f"按 {keys}", "drag": f"把{what}拖到{self.to.label if self.to else ''}", "scroll": f"滚动{ {'up': '上', 'left': '左', 'right': '右'}.get(self.text, '下') }",
            "tool": f"使用工具 {self.tool}{'：' + short if short else ''}", "shell": f"运行命令 {short}", "say": short, "you": f"由你来做：{short}",
        }[self.do]


@dataclass(frozen=True)
class Var:
    """A value that is different every time."""

    name: str
    kind: str = "ask"  # ask | date
    value: str = ""  # ask: what it was last time
    form: str = ""  # date: YYYY-MM-DD …
    days: int = 0
    months: int = 0

    def today(self, day: dt.date) -> str:
        return dates.write(dates.shifted(day, self.days, self.months), self.form or "YYYY-MM-DD")


@dataclass
class Script:
    name: str = ""
    steps: list[Act] = field(default_factory=list)
    about: str = ""
    values: list[Var] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)  # saying one of these starts it
    free: bool = False  # starts without the question
    made: float = field(default_factory=time.time)
    used: float = 0.0
    id: str = ""  # name of the file

    def holes(self) -> list[str]:
        """Names in curly brackets that stand for a value, in order of appearance."""
        known = {v.name for v in self.values}
        out: dict[str, None] = {}
        for a in self.steps:
            for text in _texts(a):
                out.update(dict.fromkeys(n for n in _HOLE.findall(text) if n in known))
        return list(out)

    def lines(self, values: Mapping[str, str] | None = None) -> list[str]:
        return [a.line(values) for a in self.steps]

    @property
    def spoken(self) -> bool:
        """A shortcut: nothing but sentences."""
        return bool(self.steps) and all(a.do == "say" for a in self.steps)

    @property
    def open_questions(self) -> list[int]:
        return [i for i, a in enumerate(self.steps) if a.note]


# --------------------------------------------------------------------------- values
def fill_in(text: str, values: Mapping[str, str] | None) -> str:
    return _HOLE.sub(lambda m: values.get(m.group(1), m.group(0)), text) if values and "{" in text else text


def _deep(x: Any, change: Any) -> Any:
    if isinstance(x, str):
        return change(x)
    if isinstance(x, dict):
        return {k: _deep(v, change) for k, v in x.items()}
    return [_deep(v, change) for v in x] if isinstance(x, (list, tuple)) else x


def _changed(a: Act, change: Any) -> Act:
    """The step with every text in it changed."""
    what, to, place = a.what, a.to, a.place
    return replace(
        a, text=change(a.text), params=_deep(a.params, change), what=replace(what, name=change(what.name), path=tuple(change(p) for p in what.path)) if what else None,
        to=replace(to, name=change(to.name)) if to else None, place=replace(place, title=change(place.title)) if place else None)


def filled(a: Act, values: Mapping[str, str]) -> Act:
    return _changed(a, lambda s: fill_in(s, values))


def _texts(a: Act) -> list[str]:
    out: list[str] = []
    _changed(a, lambda s: (out.append(s), s)[1])
    return out


def with_value(steps: Iterable[Act], literal: str, name: str) -> list[Act]:
    """`literal` becomes `{name}` everywhere."""
    return [_changed(a, lambda s: s.replace(literal, f"{{{name}}}")) for a in steps] if literal else list(steps)


def without_value(steps: Iterable[Act], name: str, literal: str) -> list[Act]:
    return [_changed(a, lambda s: s.replace(f"{{{name}}}", literal)) for a in steps]


def with_dates(script: Script, day: dt.date | None = None) -> Script:
    """Today's date in a text was meant as "the date of the day"."""
    day = day or dt.date.today()
    values = list(script.values)

    def change(text: str) -> str:
        for start, end, form, days, months in reversed(dates.find(text, day)):
            v = next((v for v in values if v.kind == "date" and (v.form, v.days, v.months) == (form, days, months)), None)
            if v is None:
                base = dates.name_for(days, months, form)
                name = next(n for n in (base, *(f"{base}{i}" for i in range(2, 99))) if all(n != v.name for v in values))
                v = Var(name, "date", "", form, days, months)
                values.append(v)
            text = f"{text[:start]}{{{v.name}}}{text[end:]}"
        return text

    # An address is opened as it was, and a sentence keeps its words.
    steps = [_changed(a, change) if a.do not in ("url", "say", "you", "shell") else a for a in script.steps]
    return replace(script, steps=steps, values=values)


# --------------------------------------------------------------------------- JSON
def _slim(obj: Any) -> dict[str, Any]:
    """Only what differs from the default."""
    out: dict[str, Any] = {}
    for f in fields(obj):
        v = getattr(obj, f.name)
        default = f.default if f.default is not MISSING else f.default_factory() if f.default_factory is not MISSING else MISSING
        if v != default and f.name != "id":
            out[f.name] = _slim(v) if hasattr(v, "__dataclass_fields__") else [_slim(x) if hasattr(x, "__dataclass_fields__") else x for x in v] if isinstance(v, (list, tuple)) else v
    return out


def dump(script: Script) -> str:
    return json.dumps({"version": VERSION, **_slim(script)}, ensure_ascii=False, indent=1)


def _take(cls: Any, raw: Any) -> Any:
    """Build a dataclass from what a file says; what does not fit is an error."""
    if not isinstance(raw, dict):
        raise ScriptError("格式不对")
    blank, args = {f.name: f for f in fields(cls)}, {}
    for k, v in raw.items():
        f = blank.get(k)
        if f is None:
            continue
        like = f.default if f.default is not MISSING else f.default_factory() if f.default_factory is not MISSING else ""
        if k == "place":
            v = _take(Place, v)
        elif k in ("what", "to"):
            v = _take(Thing, v)
        elif k == "steps":
            v = [_take(Act, x) for x in v]
        elif k == "values":
            v = [_take(Var, x) for x in v]
        elif isinstance(like, tuple):
            v = tuple(str(x) for x in v)
        elif isinstance(like, list):
            v = [str(x) for x in v]
        elif k == "state":
            v = v if isinstance(v, bool) else None
        elif isinstance(like, bool):
            v = v is True
        elif isinstance(like, (int, float)):
            v = type(like)(v)
        elif isinstance(like, str):
            v = str(v)
        elif isinstance(like, dict) and not isinstance(v, dict):
            v = {}
        args[k] = v
    return cls(**args)


def load(text: str) -> Script:
    try:
        raw = json.loads(text)
        if not isinstance(raw, dict) or int(raw.get("version") or 0) > VERSION:
            raise ScriptError("这是更新版本的随声存的流程")
        raw.pop("version", None)
        script = _take(Script, raw)
    except ScriptError:
        raise
    except (ValueError, TypeError) as exc:
        raise ScriptError(f"文件读不出来：{exc}") from None
    check(script)
    return script


def check(script: Script) -> None:
    if not script.name.strip():
        raise ScriptError("给流程起个名字")
    if len(script.name) > 40:
        raise ScriptError("名字太长了，最多 40 个字")
    if not script.steps:
        raise ScriptError("还没有步骤")
    if len(script.steps) > MAX_STEPS:
        raise ScriptError(f"步骤太多，最多 {MAX_STEPS} 步")
    for n, a in enumerate(script.steps, 1):
        if a.do not in KINDS:
            raise ScriptError(f"第 {n} 步不认识：{a.do}")
        if (a.do in ("click", "double_click", "right_click", "drag") and a.what is None) or (a.do == "drag" and a.to is None) or (a.do == "press" and not a.keys) or (a.do == "tool" and not a.tool):
            raise ScriptError(f"第 {n} 步不完整")


# --------------------------------------------------------------------------- the folder
class Library:
    """All routines of this computer."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._lock = threading.Lock()
        self._all: dict[str, Script] | None = None
        self.broken: list[str] = []

    def all(self) -> list[Script]:
        with self._lock:
            if self._all is None:
                self._all, self.broken = {}, []
                for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else ():
                    try:
                        s = load(path.read_text("utf-8"))
                    except (OSError, ScriptError) as exc:
                        self.broken.append(path.name)
                        print(f"[SuiSheng] Routine {path.name} left out: {exc}", flush=True)
                        continue
                    s.id = path.stem
                    self._all[s.id] = s
            return sorted(self._all.values(), key=lambda s: -max(s.used, s.made))

    def get(self, sid: str) -> Script | None:
        return next((s for s in self.all() if s.id == sid), None)

    def save(self, script: Script) -> Script:
        """New, or in place of the one with the same id."""
        script = replace(script, name=script.name.strip(), about=script.about.strip(), phrases=[p.strip() for p in script.phrases if p.strip()])
        check(script)
        for other in self.all():
            if other.id != script.id:
                if norm_name(other.name) == norm_name(script.name):
                    raise ScriptError(f"已经有一个叫“{other.name}”的了，换个名字")
                if same := next((p for p in script.phrases if any(norm_name(p) == norm_name(q) for q in (*other.phrases, other.name))), ""):
                    raise ScriptError(f"“{same}”已经用在“{other.name}”上了")
        if not script.id:
            base = re.sub(r"[^\w\-]+", "_", script.name).strip("_.")[:40] or "flow"
            if re.fullmatch(r"(?i)con|prn|aux|nul|(?:com|lpt)\d", base):
                base += "_"
            script.id = next(n for n in (base, *(f"{base}_{i}" for i in range(2, 9999))) if not (self.folder / f"{n}.json").exists())
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{script.id}.json"
        tmp = path.with_suffix(".tmp")
        with self._lock:
            tmp.write_text(dump(script), "utf-8")
            os.replace(tmp, path)
            assert self._all is not None
            self._all[script.id] = script
        return script

    def delete(self, sid: str) -> None:
        with self._lock:
            (self.folder / f"{Path(sid).name}.json").unlink(missing_ok=True)
            if self._all is not None:
                self._all.pop(sid, None)

    def named(self, name: str) -> Script | None:
        """By its name, also when the recognizer heard something that sounds the same."""
        return self._best(name, lambda s: (s.name,))

    def called(self, sentence: str) -> Script | None:
        """The one this sentence starts, if any."""
        return self._best(sentence, lambda s: (s.name, *s.phrases))

    def _best(self, text: str, words: Any) -> Script | None:
        rated = sorted(((max(alike(text, w) for w in words(s)), s) for s in self.all()), key=lambda t: -t[0])
        return rated[0][1] if rated and rated[0][0] >= 0.94 and (len(rated) < 2 or rated[1][0] < rated[0][0]) else None


__all__ = ["Act", "KINDS", "Library", "Place", "Script", "ScriptError", "Thing", "Var", "asdict", "check", "dump", "fill_in", "filled", "load", "with_dates", "with_value", "without_value"]
