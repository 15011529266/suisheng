"""The providers the user can choose from: address, models, and how to get a quick answer from each.

Checked against the providers' documentation in December 2026. Everything here is only a default; the
user can type another address or model name.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from ..actions.marks import Camera
from ..config import sanitize_api_token
from ..safety.privacy import Shield
from .compatible import CompatibleModel, Dialect, clean_base, is_loopback
from .errors import ModelError
from .vision import VisionModel


@dataclass(frozen=True)
class Vendor:
    id: str
    title: str  # in the settings
    short: str  # in messages: "可以把画面发给 … 吗"
    kind: str  # compatible | claude | chatgpt | ollama
    fast: str = ""
    strong: str = ""  # used when the fast one is stuck
    models: tuple[str, ...] = ()
    sites: tuple[tuple[str, str], ...] = ()  # name, address; a key belongs to one of them
    key_page: str = ""
    dialect: Dialect = field(default_factory=Dialect)
    camera: Camera = field(default_factory=Camera)
    note: str = ""

    @property
    def base_url(self) -> str:
        return self.sites[0][1] if self.sites else ""


THOUSAND = Camera(normalized=True)
_OFF = {"thinking": {"type": "disabled"}}

VENDORS: dict[str, Vendor] = {v.id: v for v in (
    Vendor(
        "qwen", "通义千问（阿里云百炼）", "通义千问", "compatible", "qwen3.8-flash", "qwen4-max",
        ("qwen3.8-flash", "qwen4-35b-a3b", "qwen3.7-plus", "qwen3.7-flash", "qwen3.8-max", "qwen4-max"),
        (("中国站", "https://dashscope.aliyuncs.com/compatible-mode/v1"), ("国际站", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")),
        "https://bailian.console.aliyun.com/cn-beijing/?tab=app#/api-key",
        Dialect(({"enable_thinking": False}, {"reasoning_effort": "none"}), ({"enable_thinking": True, "thinking_budget": 2048}, {"reasoning_effort": "low"}), 0.0),
        Camera(normalized=True, multiple=32)),
    Vendor(
        "doubao", "豆包（火山方舟）", "豆包", "compatible", "doubao-seed-2-1-lite-260915", "doubao-seed-evolving",
        ("doubao-seed-2-1-lite-260915", "doubao-seed-2-2-turbo-261215", "doubao-seed-2-1-pro-260915", "doubao-seed-evolving"),
        (("中国站", "https://ark.cn-beijing.volces.com/api/v3"),), "https://www.volcengine.com/docs/82379/1541594",
        Dialect((_OFF, {"reasoning_effort": "none"}), ({"thinking": {"type": "enabled"}, "reasoning_effort": "low"}, {"thinking": {"type": "enabled"}}), 0.0, detail="high"),
        THOUSAND, "用之前要先在方舟控制台的“开通管理”里开通这个模型"),
    Vendor(
        # Pictures are only read with thinking switched off, so there is no more careful setting.
        "deepseek", "DeepSeek", "DeepSeek", "compatible", "deepseek-flash", "deepseek-flash", ("deepseek-flash",), (("官网", "https://api.deepseek.com/v1"),),
        "https://platform.deepseek.com/api_keys", Dialect((_OFF, {"reasoning_effort": "none"}), (_OFF, {"reasoning_effort": "none"})), THOUSAND),
    Vendor(
        # The K3 models always think, and the temperature is fixed.
        "kimi", "Kimi（月之暗面）", "Kimi", "compatible", "kimi-k3.2-flash", "kimi-k3.1-pro", ("kimi-k3.2-flash", "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed"),
        (("中国站", "https://api.moonshot.cn/v1"), ("国际站", "https://api.moonshot.ai/v1")), "https://platform.kimi.com/docs/get-api-key",
        Dialect(({"reasoning_effort": "low"}, _OFF), ({"reasoning_effort": "high"}, {}), cache_key=True), THOUSAND),
    Vendor(
        "claude", "Claude（Anthropic）", "Claude", "claude", "claude-opus-5-6", "claude-opus-5-6", ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"),
        (("官网", "https://api.anthropic.com"),), "https://platform.claude.com/settings/keys",
        note="Opus 5.6 要求账户允许保留数据 30 天。它拒绝回答时，会由官方自动换备用模型重答"),
    Vendor(
        # Which models a plan may use is asked after the sign-in; these are the ones to look for first.
        "chatgpt", "ChatGPT（用会员账号登录）", "ChatGPT", "chatgpt", "gpt-6-luna", "gpt-6.1-terra", ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"),
        note="用量算在你的 ChatGPT 套餐里。登录在浏览器里完成，随声拿不到你的密码和聊天记录"),
    Vendor(
        "openai", "OpenAI（API key）", "OpenAI", "compatible", "gpt-6-luna", "gpt-6.1-terra", ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"),
        (("官网", "https://api.openai.com/v1"),), "https://platform.openai.com/api-keys",
        Dialect(({"reasoning_effort": "none"}, {"reasoning_effort": "low"}, {"reasoning_effort": "minimal"}), ({"reasoning_effort": "medium"}, {}), detail="high",
                max_field="max_completion_tokens", cache_key=True)),
    Vendor("ollama", "本地模型（Ollama）", "本地模型", "ollama", "qwen3-vl:4b-instruct", "qwen3-vl:4b-instruct",
           ("qwen3-vl:8b-instruct", "qwen3-vl:4b-instruct", "qwen3-vl:2b-instruct", "qwen3.5:9b", "qwen3.5:4b"), key_page="https://ollama.com/download",
           note="免费，画面不离开电脑。没有独立显卡时会很慢"),
    Vendor("custom", "其他（OpenAI 兼容接口）", "自定义接口", "compatible", dialect=Dialect(({"reasoning_effort": "none"}, {}), ({"reasoning_effort": "low"}, {}), 0.0),
           note="填接口地址、模型名和 key"),
)}


@dataclass
class ModelSettings:
    """One model the user has set up."""

    vendor: str = "qwen"
    model: str = ""
    strong: str = ""
    base_url: str = ""
    key: str = field(default="", repr=False)
    on_this_pc: bool = False  # custom address only: the user says nothing is forwarded from there
    coords: dict[str, str] = field(default_factory=dict)  # model -> "pixel" | "thousand", measured by the connection test
    num_ctx: int = 8192

    @property
    def info(self) -> Vendor:
        return VENDORS.get(self.vendor) or VENDORS["custom"]

    def ready(self) -> str:
        """Empty when the settings are complete, otherwise what is missing."""
        v = self.info
        if v.kind in ("ollama", "chatgpt"):
            return ""
        if not (self.base_url or v.base_url):
            return "还没有填接口地址"
        if not (self.model or v.fast):
            return "还没有填模型名"
        if not self.key and v.id != "custom":
            return f"还没有填 {v.short} 的 API key"
        return ""


def create_model(settings: ModelSettings, *, strong: bool = False, shield: Shield | None = None, account: Any = None, **test: Any) -> VisionModel:
    """Build the client for these settings. `strong` picks the model that helps out when the first one is stuck. `account`: the sign-in for ChatGPT."""
    v = settings.info
    if missing := settings.ready():
        raise ModelError(f"{missing}，请到设置里补上")
    model = (settings.model or v.fast).strip()
    if strong:
        model = (settings.strong or (v.strong if not settings.model or settings.model == v.fast else "") or model).strip()
    unit = settings.coords.get(model)
    camera = replace(v.camera, normalized=unit == "thousand") if unit else replace(v.camera)
    key = sanitize_api_token(settings.key)
    if v.kind == "claude":
        from .claude import ClaudeModel  # the SDK takes a moment to load

        return ClaudeModel(model, key=key, base_url=settings.base_url.strip(), camera=camera, shield=shield, **test)
    if v.kind == "chatgpt":
        from .chatgpt import ChatGPTModel

        if account is None or not account.ready:
            raise ModelError("还没有登录 ChatGPT，请到设置里登录")
        return ChatGPTModel(model, account, camera=camera, shield=shield, **test)
    if v.kind == "ollama":
        from .ollama import OllamaModel

        local = OllamaModel(model, host=settings.base_url, num_ctx=settings.num_ctx, shield=shield, **test)
        if unit:
            local.camera = replace(local.camera, normalized=unit == "thousand")
        return local
    base = clean_base(settings.base_url or v.base_url)
    return CompatibleModel(v.short, model, base_url=base, key=key, dialect=v.dialect, camera=camera, local=settings.on_this_pc and is_loopback(base), shield=shield, **test)


__all__ = ["ModelSettings", "VENDORS", "Vendor", "create_model"]
