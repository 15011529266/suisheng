"""Providers that speak the OpenAI chat format: Qwen, Doubao, DeepSeek, Kimi, OpenAI and anything similar.

Each of them switches "thinking" off in its own way, and a wrong parameter is either an error or, worse,
silently ignored and slow. The right one comes from the catalogue; when a server objects to a parameter,
the request is repeated without it and the client remembers.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping
from urllib.parse import urlsplit

import httpx

from ..actions.marks import Camera
from ..safety.privacy import Shield
from .errors import ModelError, explain, offline, silent
from .vision import Reply, VisionModel, tls

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
Knobs = Mapping[str, Any]


@dataclass(frozen=True)
class Dialect:
    """How one provider wants to be asked. `quick` and `careful` are tried from left to right."""

    quick: tuple[Knobs, ...] = ({},)  # answer at once, no thinking
    careful: tuple[Knobs, ...] = ({},)  # the loop is stuck, take a moment
    temperature: float | None = None  # None: the provider fixes it
    detail: str = ""  # image detail, where the default would shrink the picture
    max_field: str = "max_tokens"
    cache_key: bool = False  # sends one random key per run so that requests reach the same cache


def clean_base(url: str) -> str:
    """Accept what people paste: with or without scheme, /v1 or the full path."""
    url = url.strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        host = url.split("/")[0].rsplit(":", 1)[0].strip("[]")
        url = ("http://" if host in LOOPBACK or re.fullmatch(r"[\d.]+", host) else "https://") + url
    url = re.sub(r"/(chat/completions|completions|responses|models)$", "", url)
    return url if urlsplit(url).path.strip("/") else url + "/v1"


def is_loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in LOOPBACK


class CompatibleModel(VisionModel):
    def __init__(self, vendor: str, model: str, *, base_url: str, key: str = "", dialect: Dialect | None = None, camera: Camera | None = None, local: bool = False,
                 shield: Shield | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(vendor, model, local=local, camera=camera, shield=shield)
        self.base, self.dialect = clean_base(base_url), dialect or Dialect()
        self._key, self._run = key, uuid.uuid4().hex
        self._level = {False: 0, True: 0}  # which entry of quick/careful works
        self._without: set[str] = set()
        self._max_field, self._max_cap = self.dialect.max_field, 0
        near = is_loopback(self.base)
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=8.0, write=30.0, pool=5.0), limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=100.0),
            trust_env=not near, verify=tls() if self.base.startswith("https") else False, transport=transport,
            headers={"User-Agent": "SuiSheng"})

    # ------------------------------------------------------------------ asking
    def _knobs(self, think: bool) -> Knobs:
        options = self.dialect.careful if think else self.dialect.quick
        return options[min(self._level[think], len(options) - 1)] if self._level[think] < len(options) else {}

    def body(self, request: Any) -> dict[str, Any]:
        d = self.dialect
        out: dict[str, Any] = {
            "model": self.model, "messages": request.messages(detail="" if "detail" in self._without else d.detail), "stream": True,
            "stream_options": {"include_usage": True}, self._max_field: min(request.max_tokens, self._max_cap or request.max_tokens), **self._knobs(request.think)}
        if d.temperature is not None:
            out["temperature"] = d.temperature
        if d.cache_key:
            out["prompt_cache_key"] = self._run
        return {k: v for k, v in out.items() if k not in self._without}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    async def _read(self, request: Any, reply: Reply) -> AsyncIterator[str | None]:
        fresh = True  # a kept connection may have died unnoticed; that costs one immediate second try
        for _ in range(6):
            body = self.body(request)
            try:
                async with self._http.stream("POST", f"{self.base}/chat/completions", json=body, headers=self._headers()) as r:
                    if r.status_code != 200:
                        text = (await r.aread())[:6000].decode("utf-8", "replace")
                        if r.status_code in (400, 422) and self._adapt(text, body, request.think):
                            continue
                        raise explain(r.status_code, text, vendor=self.vendor, model=self.model)
                    async for piece in self._answer(r, reply):
                        fresh = False
                        yield piece
                    return
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as exc:
                if not fresh or reply.usage:
                    raise ModelError(f"{self.vendor} 的连接中途断了", retry=True) from exc
                fresh = False
            except httpx.ReadTimeout as exc:
                raise silent(self.vendor) from exc
            except httpx.TransportError as exc:
                raise offline(self.vendor) from exc
        raise ModelError(f"{self.vendor} 不接受这次请求的参数")

    async def _answer(self, r: httpx.Response, reply: Reply) -> AsyncIterator[str | None]:
        if "text/event-stream" not in r.headers.get("content-type", "text/event-stream"):
            data = json.loads(await r.aread())  # a server without streaming
            self._usage(data, reply)
            for c in data.get("choices") or ():
                reply.finish = c.get("finish_reason") or ""
                yield str((c.get("message") or {}).get("content") or "")
            return
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                yield None  # reading on to the very end, otherwise the connection would be thrown away
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("error"):
                raise explain(int(_number(data["error"], "status", "code") or 500), raw, vendor=self.vendor, model=self.model)
            self._usage(data, reply)
            for c in data.get("choices") or ():
                self._usage(c, reply)
                if text := (c.get("delta") or {}).get("content"):
                    yield text
                reply.finish = c.get("finish_reason") or reply.finish

    @staticmethod
    def _usage(data: Mapping[str, Any], reply: Reply) -> None:
        u = data.get("usage")
        if not isinstance(u, Mapping):
            return
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or u.get("prompt_cache_hit_tokens") or u.get("cached_tokens") or 0
        reply.usage = {"in": int(u.get("prompt_tokens") or 0), "out": int(u.get("completion_tokens") or 0), "cached": int(cached)}

    # ------------------------------------------------------------------ parameters a server does not know
    def _adapt(self, text: str, body: Mapping[str, Any], think: bool) -> bool:
        low = text.lower()
        knobs = self._knobs(think)
        if knobs and any(re.search(rf"\b{k}\b", low) for k in knobs):
            self._level[think] += 1
            return True
        if self._max_field in low:
            other = "max_completion_tokens" if self._max_field == "max_tokens" else "max_tokens"
            if other in low and "instead" in low:
                self._max_field = other
                return True
            if (cap := int(body.get(self._max_field) or 0)) > 1024:
                self._max_cap = max(1024, cap // 2)
                return True
        for key in ("temperature", "stream_options", "prompt_cache_key", "detail"):
            if key in low and key not in self._without and (key in body or key == "detail" and self.dialect.detail):
                self._without.add(key)
                return True
        return False

    async def _knock(self) -> None:
        # No key and no question: this only opens the connection.
        await self._http.head(f"{self.base}/models", timeout=5.0)

    async def _close(self) -> None:
        await self._http.aclose()


def _number(data: Any, *keys: str) -> int:
    for k in keys:
        v = data.get(k) if isinstance(data, Mapping) else None
        if isinstance(v, int) or isinstance(v, str) and v.isdigit():
            return int(v)
    return 0


__all__ = ["CompatibleModel", "Dialect", "clean_base", "is_loopback"]
