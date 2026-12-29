"""Claude through the official SDK.

Every step is a new conversation: a summary of what was done and the current picture. The 5.6 models
check that earlier turns were not edited, and replacing old pictures by text would be such an edit.
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import anthropic
import httpx2  # the SDK's own HTTP library

from ..actions.marks import Camera
from ..safety.privacy import Shield
from .errors import ModelError, explain, offline, silent
from .vision import Reply, VisionModel, tls

HOME = "https://api.anthropic.com"  # named here so that a variable set for another program cannot redirect the key
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CACHE = {"type": "ephemeral"}
MAX_TOKENS = 16_000  # thinking counts towards it


class ClaudeModel(VisionModel):
    def __init__(self, model: str = "claude-opus-5-6", *, key: str, base_url: str = "", camera: Camera | None = None, vendor: str = "Claude",
                 shield: Shield | None = None, http_client: Any = None) -> None:
        # Pixels, and small enough that the picture is never resized on the way: 28 px per token, 4784 tokens.
        super().__init__(vendor, model, camera=camera or Camera(max_edge=1568), shield=shield)
        self._http = http_client or anthropic.DefaultAsyncHttpxClient(
            timeout=httpx2.Timeout(120.0, connect=8.0), limits=httpx2.Limits(max_keepalive_connections=4, keepalive_expiry=100.0), verify=tls())
        self._client = anthropic.AsyncAnthropic(api_key=key, base_url=base_url or HOME, http_client=self._http, max_retries=1)
        self._haiku = model.startswith("claude-haiku")
        self._fallbacks = not self._haiku  # Haiku has no substitute on the server

    # ------------------------------------------------------------------ asking
    def params(self, request: Any) -> dict[str, Any]:
        """The history is one text block per step, so the cached beginning grows by one block at a time."""
        blocks: list[dict[str, Any]] = [{"type": "text", "text": t} for t in request.story()]
        blocks[-1]["cache_control"] = CACHE
        for shot in request.images:
            blocks.append({
                "type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": shot.base64()},
                "transformations": {"oversized_image": "error"}})  # a silent resize would shift every coordinate
        blocks.append({"type": "text", "text": request.now or "下一步："})
        out: dict[str, Any] = {
            "model": self.model, "max_tokens": max(MAX_TOKENS, request.max_tokens), "system": [{"type": "text", "text": request.system, "cache_control": CACHE}],
            "messages": [{"role": "user", "content": blocks}], "output_config": {"effort": "high" if request.think else "low"}}
        if self._haiku and not request.think:
            out["thinking"] = {"type": "disabled"}
        if self._fallbacks:
            out.update(fallbacks="default", betas=[FALLBACK_BETA])
        return out

    async def _read(self, request: Any, reply: Reply) -> AsyncIterator[str]:
        try:
            async with self._client.beta.messages.stream(**self.params(request)) as stream:
                async for text in stream.text_stream:
                    yield text
                final = await stream.get_final_message()
        except anthropic.APITimeoutError as exc:
            raise silent(self.vendor) from exc
        except anthropic.APIConnectionError as exc:
            raise offline(self.vendor) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code == 200:  # the stream itself reported a problem
                raise ModelError(f"{self.vendor} 中途出错了，请稍后再试（错误 {exc.type or '未知'}）", retry=True) from exc
            raise explain(exc.status_code, exc.body if isinstance(exc.body, str) else json.dumps(exc.body, default=str), vendor=self.vendor, model=self.model) from exc
        u = final.usage
        read, wrote = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        reply.usage = {"in": u.input_tokens + read + wrote, "out": u.output_tokens, "cached": read}
        if final.stop_reason == "refusal":
            raise ModelError(f"{self.vendor} 的安全检查没有通过这一步，它拒绝回答。可以换个说法，或者换一个模型")
        reply.finish = "length" if final.stop_reason in ("max_tokens", "model_context_window_exceeded") else "stop"

    async def _knock(self) -> None:
        await self._http.head(self._client.base_url, timeout=5.0)

    async def _close(self) -> None:
        await self._client.close()


__all__ = ["ClaudeModel"]
