"""Steps that the cloud model announced for the next pictures, carried out here when there is no doubt what they mean."""
from __future__ import annotations

import re

from ..actions.desk import Observation
from ..actions.marks import INTERACTIVE, similarity
from ..actions.step_parser import parse_steps
from ..types import ActionCommand

MAX_AHEAD = 7
_VERBS = {
    "点击": "click", "单击": "click", "点": "click", "选择": "click", "选中": "click", "勾选": "click", "双击": "double_click", "右键": "right_click", "右击": "right_click", "右键点击": "right_click",
    "输入": "type", "填写": "fill", "填入": "fill", "按键": "press", "按": "press", "快捷键": "press", "滚动": "scroll", "打开软件": "open_app", "打开网页": "open_url", "完成": "done"}
_SURE = 0.97


def parts(line: str) -> tuple[str, str, str]:
    a, b, c = [p.strip() for p in (line.split("|", 2) + ["", ""])[:3]]
    return a, b.strip("“”\"'"), c


def quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def to_command(line: str, obs: Observation) -> ActionCommand | None:
    """The one thing this line can mean in this window, or None when a model has to look."""
    word, goal, content = parts(line)
    verb = _VERBS.get(word)
    if verb is None or obs.policy != "send":
        return None
    said = ""
    if verb == "done":
        said = f"done {quote(content or goal)}"
    elif verb in ("open_app", "open_url"):
        said = f"{verb} {quote(goal or content)}" if goal or content else ""
    elif verb == "press":
        said = f"press {content or goal}"
    elif verb == "scroll":
        m = re.search(r"上|下|左|右|顶|底|up|down|left|right", content or goal)
        said = f"scroll { {'上': 'up', '下': 'down', '左': 'left', '右': 'right', '顶': 'top', '底': 'bottom'}.get(m[0], m[0]) }" if m else ""
    elif not goal:
        if verb == "type" and content and obs.focus is not None and obs.focus.editable and not obs.focus.password:
            said = f"type {quote(content)}"
    else:
        hits = [m for m in obs.marks if similarity(goal, m.name) >= _SURE and (m.control.editable if verb in ("type", "fill") else m.type in INTERACTIVE or m.control.can)]
        alike = [c for c in obs.controls if similarity(goal, c.name) >= _SURE and c.type in INTERACTIVE and (c.editable or verb not in ("type", "fill"))]
        if len(hits) == 1 and len(alike) <= 1 and hits[0].control.enabled and not hits[0].control.password and (content or verb not in ("type", "fill")):
            said = f"{verb} @{hits[0].id}" + (f" {quote(content)}" if verb in ("type", "fill") else "")
    cmds = parse_steps(said) if said else []
    return cmds[0] if len(cmds) == 1 and cmds[0].verb == verb else None


__all__ = ["MAX_AHEAD", "parts", "quote", "to_command"]
