"""Decides for every single action: do it, ask first, or refuse.

All models, shortcuts, tools, batches and background actions pass through `Gate.decide`. Speed never
skips it. Payments, deletions and shell commands are asked about at every level. For some of the others the
user can say on the card that there is no need to ask again.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..types import ActionCommand
from .apps import BROWSER_EXES, CHAT_EXES, MAIL_EXES, TERMINAL_EXES, AppRules, host_of
from .commands import explain, forbidden

ALWAYS_ASK = frozenset({"pay", "delete", "shell", "process"})
LASTING = {"send": "发送", "submit": "提交", "files": "改动文件", "office": "改 Office 文件", "clipboard": "看剪贴板"}  # "do not ask again" may be offered
_EVERYWHERE = {"files", "office", "clipboard"}  # and holds for all of them, not for one program or site
READ_ONLY = frozenset({"say", "ask", "note", "done", "fail", "escalate", "plan", "next", "wait", "zoom_in", "annotate", "noop"})
_TITLES = {
    "send": "要发送吗？", "pay": "要付款吗？", "delete": "要删除吗？", "submit": "要提交吗？", "install": "要安装或运行吗？", "account": "要改动账号吗？",
    "share": "要分享出去吗？", "shell": "要运行这条命令吗？", "tool": "要使用这个工具吗？", "step": "要执行这一步吗？",
    "files": "要改动这些文件吗？", "process": "要结束这个程序吗？", "url": "要打开这个网址吗？", "clipboard": "可以让 AI 看剪贴板里的内容吗？",
    "tabs": "可以让 AI 看你日常浏览器里打开的网页吗？", "office": "要改这个文件吗？",
}

# Order matters: the most serious meaning wins.
_NAME_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pay", re.compile(
        r"支付|付款|付钱|转账|汇款|充值|提现|打赏|赞赏|立即购买|马上抢|下单|提交订单|确认订单|结算|去结账|还款|买入|卖出|开通会员|续费|发红包|塞钱|收银台"
        r"|\b(?:pay|purchase|check ?out|place order|buy(?: now)?|transfer|donate|subscribe|withdraw|top up)\b", re.I)),
    ("delete", re.compile(
        r"删除|清空|清除|移除|抹掉|格式化|卸载|丢弃|不保存|永久|粉碎|销毁|注销账|解散|退群|退出群|拉黑|重置|还原出厂|恢复出厂|放弃更改|覆盖|替换目标"
        r"|\b(?:delete|remove|erase|wipe|format|uninstall|discard|don'?t save|empty (?:recycle|trash)|reset|overwrite|drop|purge|destroy|revert)\b", re.I)),
    ("send", re.compile(
        r"发送|发出|群发|发布|发表|发帖|发微博|发朋友圈|投稿|立即发|确认发|转发|回复评论|开始直播|^发$|^回复$|^评论$"
        r"|\b(?:send|post|publish|tweet|reply(?: all)?|forward|broadcast|go live|share now)\b", re.I)),
    ("submit", re.compile(
        r"提交|报名|确认申请|申请|签署|签字|签约|授权|同意并|确认办理|审批|批准|驳回|通过审核|预订|预约|确认预|投票|交卷|完成注册"
        r"|\b(?:submit|apply now|authorize|grant|approve|reject|sign (?:up|contract)|book now|reserve|register|confirm (?:order|booking))\b", re.I)),
    ("install", re.compile(r"立即安装|安装$|^安装|运行此文件|仍要运行|启用宏|启用内容|允许此应用|\b(?:install|run anyway|enable content|enable macros|allow access)\b", re.I)),
    ("account", re.compile(r"退出登录|切换账号|修改密码|更改密码|重置密码|解绑|绑定手机|\b(?:log ?out|sign ?out|change password|reset password|unlink)\b", re.I)),
    ("share", re.compile(r"共享屏幕|开始共享|公开链接|任何人可|邀请成员|\b(?:share screen|anyone with the link|make public|invite)\b", re.I)),
)
_NOT_SENSITIVE = re.compile(
    r"发送到桌面|已发送|发送记录|发送时间|发件箱|发件人|发布时间|发布日期|发布会|发表于|未发送|支付方式设置|付款记录|转账记录|申请记录|最近删除|已删除|删除线|下单时间|定时发送设置"
    r"|\b(?:sent items|deleted items|recently deleted|sender)\b", re.I)
_MESSAGE_FIELD = re.compile(r"消息|评论|回复|聊天|发言|说点什么|留言|弹幕|message|comment|reply|chat|tweet|what'?s happening", re.I)
_CLICK_VERBS = {"click", "double_click", "right_click", "middle_click"}
_NON_ACTION_TYPES = {"edit", "document", "text", "slider", "scrollbar", "list", "tree", "table", "image", "pane", "window"}


def sensitivity(name: str) -> str:
    """Category of a button by its label, "" when harmless."""
    s = re.sub(r"\s+", " ", (name or "").strip())
    if not s or len(s) > 40 or _NOT_SENSITIVE.search(s):
        return ""  # long text is content, not a button label
    return next((cat for cat, rx in _NAME_RULES if rx.search(s)), "")


@dataclass(frozen=True)
class Target:
    """What the action would hit, as recognised on this computer (never as claimed by the model)."""

    name: str = ""
    type: str = ""
    known: bool = True  # False: a bare coordinate where nothing could be identified
    password: bool = False


@dataclass(frozen=True)
class Scene:
    exe: str = ""
    title: str = ""
    url: str = ""
    focus: Target = Target()
    peer: str = ""  # chat partner
    typed: str = ""  # text entered into the focused box during this task
    elements: int = 0


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | ask | deny
    category: str = ""
    title: str = ""
    detail: str = ""
    reason: str = ""
    button_only: bool = False  # voice and Enter must not approve this
    rememberable: bool = False  # "allow for the rest of this task" may be offered
    lines: tuple[str, ...] = ()  # what exactly would happen, one line each
    scope: str | None = None  # what "for the rest of this task" is limited to: a program, a site, a file
    always: str = ""  # the tool for which "from now on" may be offered
    place: str = ""  # program or site for which "do not ask again" would hold

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"

    @property
    def lasting(self) -> bool:
        return self.category in LASTING and not self.always and bool(self.place or self.category in _EVERYWHERE)


ALLOW = Decision("allow")


@dataclass
class Gate:
    level: str = "smart"  # smart | every | never
    rules: AppRules = field(default_factory=AppRules)
    remembered: set[str] = field(default_factory=set)
    free: set[str] = field(default_factory=set)  # what the user does not want to be asked about any more

    def new_task(self) -> None:
        self.remembered.clear()

    def remember(self, category: str, scene: Scene) -> None:
        self.remembered.add(f"{category}|{scene.exe}")

    @staticmethod
    def key(category: str, place: str = "") -> str:
        return category if category in _EVERYWHERE else f"{category}|{place.lower()}"

    def set_free(self, category: str, place: str = "") -> None:
        if category in LASTING:
            self.free.add(self.key(category, place))

    def is_free(self, category: str, place: str = "") -> bool:
        return self.level != "every" and category in LASTING and self.key(category, place) in self.free

    def ask(self, category: str, detail: str, scene: Scene = Scene(), *, title: str = "", lines: tuple[str, ...] = ()) -> Decision:
        """The question for a category, unless the user has already answered it for this task."""
        exe = scene.exe.lower()
        place = host_of(scene.url) if exe in BROWSER_EXES else exe  # a browser is many places
        if category not in ALWAYS_ASK and (f"{category}|{scene.exe}" in self.remembered or self.is_free(category, place)):
            return ALLOW
        return Decision("ask", category, title or _TITLES[category], detail, button_only=category in ALWAYS_ASK,
                        rememberable=category in ("step", "tool", "clipboard", "tabs", "office"), lines=lines, scope=scene.exe, place=place)

    # -- modes
    def mode_block(self, cmd: ActionCommand, mode: str, *, approved: bool = False) -> str:
        """Reason why the mode forbids this action outright, or ""."""
        if cmd.verb in READ_ONLY or mode == "drive" or (mode == "plan" and approved):
            return ""
        return "画圈引导模式下不动鼠标键盘，请改用 annotate 圈出位置" if mode == "guide" else "计划还没有得到同意，先用 plan 列出步骤"

    # -- one action
    def decide(self, cmd: ActionCommand, target: Target, scene: Scene) -> Decision:
        category, detail = self.categorize(cmd, target, scene)
        if category == "unknown":
            # Asking the user about every place without a name would never end. The model has to say what is there, and that was judged.
            if self.level != "never" and not cmd.args.get("name"):
                return Decision("deny", category, reason='没有写出要点的是什么。请写成 click x y "名字" 再来一次')
            category = detail = ""
        if self.level == "every" and cmd.verb not in READ_ONLY and cmd.verb not in ("scroll", "move"):
            category, detail = category or "step", detail or describe(cmd, target, scene)
        if not category or (self.level == "never" and category not in ALWAYS_ASK):
            return ALLOW
        if category == "shell":
            if bad := forbidden(detail):
                return Decision("deny", category, reason=f"这条命令{bad}，软件不会执行")
            why = str(cmd.args.get("why") or "")
            return self.ask(category, detail, scene, lines=(*((f"AI 的说明：{why}",) if why else ()), *explain(detail)))
        return self.ask(category, detail, scene)

    def categorize(self, cmd: ActionCommand, target: Target, scene: Scene) -> tuple[str, str]:
        verb, args, exe = cmd.verb, cmd.args, scene.exe.lower()
        if verb in READ_ONLY or verb in ("scroll", "move", "open_app", "open_url"):
            return "", ""
        if verb == "run_shell":
            return "shell", str(args.get("command") or "")
        if verb == "tool":
            return "", ""  # each tool carries its own rule, see skills/router.py
        where = " · ".join(x for x in (scene.title or scene.exe, scene.peer) if x)
        if verb in _CLICK_VERBS:
            if verb == "right_click":
                return "", ""  # opens a menu; choosing an entry is checked again
            if not target.known:
                claimed = str(args.get("name") or "")
                return sensitivity(claimed) or "unknown", f"{where}：{claimed}（按 AI 的说法，这里读不到名字）"
            cat = sensitivity(target.name)
            if cat and target.type in _NON_ACTION_TYPES and cat not in ("pay", "delete"):
                cat = ""
            if cat == "send" and scene.typed:
                return cat, f"{where}：{_clip(scene.typed)}"
            return (cat, f"{where}：{target.name}") if cat else ("", "")
        if verb == "drag":
            return "", ""
        keys = [k for k in args.get("keys") or []] if verb == "press" else []
        text = str(args.get("text") or "") if verb in ("type", "fill") else ""
        if exe in TERMINAL_EXES:
            if (verb == "press" and keys and keys[-1] == "enter") or (verb in ("type", "fill") and "\n" in text):
                return "shell", (scene.typed + text).strip() or "终端里当前这一行"
            return "", ""
        if verb == "press" and keys:
            return self._keys(keys, target, scene, where)
        return "", ""

    def _keys(self, keys: list[str], target: Target, scene: Scene, where: str) -> tuple[str, str]:
        exe, last, focus = scene.exe.lower(), keys[-1], scene.focus
        editing = focus.type in ("edit", "document", "combobox")
        if last == "enter":
            chatting = exe in CHAT_EXES or self.rules.kind(exe, scene.title, scene.url) == "chat"
            if chatting and "shift" not in keys:
                return "send", f"{where}：{_clip(scene.typed) or '输入框里的内容'}"
            if exe in MAIL_EXES and "ctrl" in keys:
                return "send", f"{where}：{_clip(scene.typed) or '这封邮件'}"
            if editing and _MESSAGE_FIELD.search(focus.name) and "shift" not in keys:
                return "send", f"{where}：{_clip(scene.typed) or focus.name}"
            if not editing and focus.known and (cat := sensitivity(focus.name)):
                return cat, f"{where}：{focus.name}"
            if exe in BROWSER_EXES and "ctrl" in keys:
                return "submit", f"{where}：{_clip(scene.typed) or '网页表单'}"
            return "", ""
        if last == "space" and not editing and focus.known and (cat := sensitivity(focus.name)):
            return cat, f"{where}：{focus.name}"
        if last == "delete" and not editing:
            return "delete", f"{where}：{focus.name or '选中的内容'}" + ("（不进回收站）" if "shift" in keys else "")
        if last == "d" and "ctrl" in keys and exe == "explorer.exe" and not editing:
            return "delete", f"{where}：{focus.name or '选中的内容'}"
        return "", ""


def _clip(text: str, n: int = 200) -> str:
    s = (text or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def describe(cmd: ActionCommand, target: Target, scene: Scene) -> str:
    """One plain Chinese sentence for an action, for cards, logs and history."""
    a, verb = cmd.args, cmd.verb
    name = f"“{target.name}”" if target.name else (f"“{a['name']}”" if a.get("name") else f"({a.get('x')}, {a.get('y')})" if "x" in a else "当前位置")
    text = _clip(str(a.get("text") or ""), 60)
    return {
        "click": f"点击{name}", "double_click": f"双击{name}", "right_click": f"右键点击{name}", "middle_click": f"中键点击{name}", "move": f"把鼠标移到{name}",
        "type": f"输入“{text}”", "fill": f"在{name}填入“{text}”", "press": f"按 {'+'.join(map(str, a.get('keys') or []))}" + (f" {a['times']} 次" if a.get("times", 1) > 1 else ""),
        "scroll": f"滚动{ {'down': '下', 'up': '上', 'left': '左', 'right': '右'}.get(str(a.get('dir')), '') }", "drag": "拖动", "wait": "等待", "zoom_in": f"放大{name}",
        "open_app": f"打开 {text}", "open_url": f"打开网页 {text}", "run_shell": f"运行命令 {_clip(str(a.get('command') or ''), 120)}",
        "tool": f"使用工具 {a.get('name', '')}", "annotate": f"圈出{name}",
    }.get(verb, verb + (f" “{text}”" if text else ""))


def scene_from(window: Any, **kw: Any) -> Scene:
    return Scene(exe=getattr(window, "exe", ""), title=getattr(window, "title", ""), **kw)
