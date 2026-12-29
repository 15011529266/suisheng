"""Which kind of program a window belongs to. Decides the operation mode and the privacy rule."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

CHAT_EXES = {"wechat.exe", "weixin.exe", "wechatappex.exe", "qq.exe", "tim.exe", "wxwork.exe", "dingtalk.exe", "feishu.exe", "lark.exe",
             "ms-teams.exe", "teams.exe", "slack.exe", "telegram.exe", "discord.exe", "whatsapp.exe", "skype.exe", "line.exe"}
PLAN_EXES = {"wechat.exe", "weixin.exe", "wechatappex.exe", "qq.exe", "tim.exe", "wxwork.exe", "dingtalk.exe", "feishu.exe", "lark.exe"}
BROWSER_EXES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "360se.exe", "360chrome.exe",
                "360chromex.exe", "qqbrowser.exe", "sogouexplorer.exe", "iexplore.exe", "liebao.exe", "maxthon.exe", "arc.exe"}
MAIL_EXES = {"outlook.exe", "olk.exe", "foxmail.exe", "thunderbird.exe", "hxoutlook.exe", "mailmaster.exe"}
VAULT_EXES = {"1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe", "dashlane.exe", "enpass.exe", "roboform.exe", "credentialuibroker.exe"}
TERMINAL_EXES = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "openconsole.exe", "putty.exe", "mintty.exe",
                 "mobaxterm.exe", "xshell.exe", "securecrt.exe", "tabby.exe", "wezterm-gui.exe", "alacritty.exe"}

_VAULT_TITLES = re.compile(r"1Password|Bitwarden|KeePass|LastPass|Dashlane|密码管理|密码库|已保存的密码|Windows 安全(?:中心)?凭据|Password Manager", re.I)
_BANK_TITLES = re.compile(
    r"网上银行|网银|手机银行|个人银行|企业银行|网银助手|支付宝|收银台|微信支付|财付通|银联|云闪付|(?:工商|建设|农业|中国|交通|招商|浦发|中信|光大|民生|兴业|平安|广发|华夏|邮储|邮政储蓄)银行"
    r"|Online Banking|PayPal|Alipay|证券交易|委托下单", re.I)
_BANK_HOSTS = (
    "icbc.com.cn", "ccb.com", "abchina.com", "boc.cn", "bankcomm.com", "cmbchina.com", "spdb.com.cn", "citicbank.com", "cebbank.com",
    "cmbc.com.cn", "cib.com.cn", "pingan.com", "bank.pingan.com", "cgbchina.com.cn", "hxb.com.cn", "psbc.com", "95516.com", "unionpay.com",
    "alipay.com", "pay.weixin.qq.com", "tenpay.com", "paypal.com", "stripe.com", "chase.com", "bankofamerica.com", "wellsfargo.com", "citi.com",
    "hsbc.com", "hsbc.com.cn", "hsbc.com.hk",
)
_WEB_CHAT_HOSTS = ("wx.qq.com", "web.whatsapp.com", "web.telegram.org", "discord.com", "app.slack.com", "teams.microsoft.com", "im.dingtalk.com",
                   "messenger.com", "work.weixin.qq.com", "mail.google.com", "outlook.live.com", "outlook.office.com", "mail.qq.com", "mail.163.com", "mail.126.com")


def host_of(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        return (urlsplit(raw if "://" in raw else "http://" + raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def host_in(host: str, names: tuple[str, ...] | list[str]) -> bool:
    return bool(host) and any(host == n or host.endswith("." + n) for n in names if n)


@dataclass
class AppRules:
    """User lists on top of the built-in ones. Entries are program names, title words or web hosts."""

    blocked: list[str] = field(default_factory=list)  # never shown to a cloud model
    intranet: list[str] = field(default_factory=list)  # guide mode, local model only
    plan: list[str] = field(default_factory=list)  # plan first
    trusted: list[str] = field(default_factory=list)  # the user lifted the built-in rule for these

    @staticmethod
    def _hit(entries: list[str], exe: str, title: str, host: str) -> bool:
        for raw in entries:
            e = raw.strip().lower()
            if not e:
                continue
            if e.endswith(".exe"):
                if exe == e:
                    return True
            elif "." in e and " " not in e and re.fullmatch(r"[\w.\-*:/]+", e):
                if host_in(host, [host_of(e).removeprefix("*.")]):
                    return True
            elif e in title.lower():
                return True
        return False

    def kind(self, exe: str = "", title: str = "", url: str = "") -> str:
        """vault | bank | intranet | blocked | chat | normal"""
        exe, host = (exe or "").lower(), host_of(url)
        if self._hit(self.blocked, exe, title, host):
            return "blocked"
        if self._hit(self.intranet, exe, title, host):
            return "intranet"
        if self._hit(self.trusted, exe, title, host):
            return "normal"
        if exe in VAULT_EXES or _VAULT_TITLES.search(title or ""):
            return "vault"
        if host_in(host, _BANK_HOSTS) or (_BANK_TITLES.search(title or "") and (exe in BROWSER_EXES or not exe or exe not in CHAT_EXES)):
            return "bank"
        if exe in CHAT_EXES or host_in(host, _WEB_CHAT_HOSTS):
            return "chat"
        return "normal"

    def mode_for(self, exe: str = "", title: str = "", url: str = "", *, url_known: bool = True) -> str:
        """The least permissive mode this window asks for: drive < plan < guide."""
        kind = self.kind(exe, title, url)
        if kind in ("bank", "intranet", "vault"):
            return "guide"
        if not url_known and (exe or "").lower() in BROWSER_EXES and any("." in e and not e.strip().lower().endswith(".exe") for e in self.intranet):
            return "guide"  # might be one of the internal sites, the address is not readable
        if (exe or "").lower() in PLAN_EXES or kind == "chat" or self._hit(self.plan, (exe or "").lower(), title, host_of(url)):
            return "plan"
        return "drive"


MODE_ORDER = {"drive": 0, "plan": 1, "guide": 2}


def stricter(a: str, b: str) -> str:
    return a if MODE_ORDER.get(a, 0) >= MODE_ORDER.get(b, 0) else b
