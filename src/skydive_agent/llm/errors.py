"""What went wrong with a model, in words the user can act on."""
from __future__ import annotations

import json
import re
from typing import Any


class ModelError(RuntimeError):
    """A model could not be used. The message is written for the user."""

    def __init__(self, message: str, *, retry: bool = False) -> None:
        super().__init__(message)
        self.retry = retry


# (what the provider wrote, what to tell the user, worth another try)
_SAYS: tuple[tuple[str, str, bool], ...] = (
    (r"sharing_usage_limit", "ChatGPT 套餐这段时间的用量用完了。过一会儿再试，或者到 ChatGPT 的设置里看看还剩多少", False),
    (r"sharing(_v2)?_user_not_eligible", "这个 ChatGPT 账号的套餐不能用在别的软件里，请换一个账号或换一家模型", False),
    (r"sharing(_v2)?_(usage|user)_unavailable", "ChatGPT 暂时查不到你的套餐，请稍后再试", True),
    (r"sharing(_v2)?_(invalid_user|client_not_enabled)|scope_not_authorized|invalid_authorization_context", "ChatGPT 没有认可这次登录，请到设置里退出后重新登录", False),
    (r"sharing(_v2)?_(route|unsupported)", "用 ChatGPT 套餐时不支持这个请求，请换一个模型", False),
    (r"arrearage|overdue|insufficient[_ -]?(balance|quota|credit|funds)|exceeded_current_quota|good standing|credit balance|spend(ing)?[_ ]limit|billing|余额|欠费",
     "{vendor} 的账户余额不足或到了额度上限，请充值后再试", False),
    (r"model_?not_?open|not activated|not been activated|activate the model|未开通", "{vendor} 的模型 {model} 还没有开通，请先到它的控制台开通", False),
    (r"unsupported_country|(country|region)[^.]{0,40}not (supported|available)|not (supported|available)[^.]{0,40}(country|region)", "{vendor} 不支持你现在的网络所在地区", False),
    (r"data[_ ]?inspection|sensitive ?content|content[_ ]?(filter|exists risk|policy)|risk[_ ]?control|inappropriate|high risk", "{vendor} 的内容审核拦下了这一步，没有回答", False),
    (r"(image|vision|multi-?modal|图片|图像)[^.。]{0,80}(not support|unsupported|unknown variant|不支持)|(not support|unsupported|unknown variant|不支持)[^.。]{0,80}(image|vision|multi-?modal|图片|图像)",
     "{model} 不能看图，请换一个能看图的模型", False),
    (r"context[_ ](length|window)|maximum context|prompt is too long|input.{0,20}too long|too many (input )?tokens", "内容太长，超过了 {model} 的上限", False),
    (r"retention", "这个模型要求账户允许保留数据 30 天，你的账户关掉了，请换一个模型或到控制台打开", False),
)
_STATUS: dict[int, tuple[str, bool]] = {
    400: ("{vendor} 不接受这次请求", False),
    401: ("API key 不对或已经失效，请到设置里检查", False),
    402: ("{vendor} 的账户余额不足，请充值后再试", False),
    403: ("这个 API key 没有权限使用 {model}，或者 {vendor} 拒绝了你现在的网络", False),
    404: ("{vendor} 没有 {model} 这个模型，或者接口地址不对", False),
    408: ("{vendor} 回应超时", True),
    413: ("图片太大，{vendor} 没有接收", False),
    429: ("{vendor} 说请求太频繁，或者额度用完了，请稍后再试", True),
}


def details(body: str) -> tuple[str, str]:
    """Error code and message from the usual error shapes."""
    try:
        data: Any = json.loads(body)
    except ValueError:
        return "", re.sub(r"<[^>]+>|\s+", " ", body).strip()[:300]
    if isinstance(data, list) and data:
        data = data[0]
    err = data.get("error", data) if isinstance(data, dict) else data
    if not isinstance(err, dict):
        return "", str(err)[:1000]
    code = err.get("code") or err.get("type") or (data.get("code") if isinstance(data, dict) else "") or ""
    return str(code), str(err.get("message") or err.get("msg") or "")[:1000]


def explain(status: int, body: str, *, vendor: str, model: str) -> ModelError:
    """Turn an HTTP error into one sentence. The provider's own text may repeat the key, so only its code is shown."""
    code, message = details(body)
    text, retry = _STATUS.get(status) or (("{vendor} 暂时不可用，请稍后再试", True) if status >= 500 else ("{vendor} 返回了错误", False))
    if status != 401:
        said = f"{code} {message}".lower()
        for pattern, say, again in _SAYS:
            if re.search(pattern, said):
                text, retry = say, again
                break
    tag = f"{status} {code}".strip() if re.fullmatch(r"[\w.\-]{1,60}", code) else str(status)
    return ModelError(f"{text.format(vendor=vendor, model=model)}（错误 {tag}）", retry=retry)


def offline(vendor: str) -> ModelError:
    return ModelError(f"连不上 {vendor}，请检查网络或代理", retry=True)


def silent(vendor: str) -> ModelError:
    return ModelError(f"{vendor} 太久没有回应", retry=True)


__all__ = ["ModelError", "details", "explain", "offline", "silent"]
