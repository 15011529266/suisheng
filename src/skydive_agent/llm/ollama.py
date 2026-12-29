"""Models that run on this computer through Ollama. Nothing leaves the machine and nothing costs money."""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx

from ..actions.marks import Camera
from ..safety.privacy import Shield
from .compatible import LOOPBACK
from .errors import ModelError, details, silent
from .vision import Reply, VisionModel

HOME = "http://127.0.0.1:11434"
KEEP = "30m"
# Name, download size in GB, video memory in GB it needs together with its context.
CHOICES: tuple[tuple[str, float, float], ...] = (("qwen3-vl:8b-instruct", 6.1, 9.0), ("qwen3-vl:4b-instruct", 3.3, 5.5), ("qwen3-vl:2b-instruct", 1.9, 3.5))
NOT_RUNNING = "Ollama 没有运行。请先安装并打开 Ollama，再试一次"


@dataclass(frozen=True)
class Installed:
    name: str
    gb: float
    params: str = ""


def clean_host(url: str) -> str:
    url = url.strip().rstrip("/") or HOME
    url = url if "://" in url else f"http://{url}"
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    host = "127.0.0.1" if host in ("0.0.0.0", "localhost") else f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host}:{parts.port or 11434}"


def recommend(vram_gb: float) -> str:
    """The largest model that fits. Without a graphics card even the smallest one is slow."""
    return next((name for name, _, need in CHOICES if vram_gb >= need), CHOICES[-1][0])


def video_memory_gb() -> float:
    """Dedicated memory of the largest graphics card, from the driver's registry entry; 0 when unknown."""
    if sys.platform != "win32":
        return 0.0
    import winreg

    best = 0
    root = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    for i in range(12):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{root}\{i:04d}") as key:
                size, _ = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")
                best = max(best, int(size) if isinstance(size, int) else int.from_bytes(size, "little"))
        except OSError:
            continue
    return round(best / 2**30, 1)


class Ollama:
    """The server itself: what is installed, downloads, what is loaded."""

    def __init__(self, host: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.host = clean_host(host)
        self.http = httpx.AsyncClient(
            base_url=self.host, trust_env=False, timeout=httpx.Timeout(180.0, connect=2.0), limits=httpx.Limits(keepalive_expiry=100.0), transport=transport)

    @property
    def here(self) -> bool:
        return (urlsplit(self.host).hostname or "") in LOOPBACK

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.TransportError as exc:
            raise ModelError(NOT_RUNNING) from exc
        if r.status_code != 200:
            raise self.problem(r.status_code, r.text, str((kw.get("json") or {}).get("model") or ""))
        return dict(r.json())

    @staticmethod
    def problem(status: int, body: str, model: str) -> ModelError:
        _, message = details(body)
        low = message.lower()
        if status == 404 or "not found" in low:
            return ModelError(f"还没有下载本地模型 {model}，请到设置里点“下载”")
        if "memory" in low or "vram" in low:
            return ModelError(f"内存或显存不够，{model} 装不进去，请换一个小一点的模型")
        if re.search(r"image|vision|multimodal", low):
            return ModelError(f"{model} 不能看图，请换一个能看图的模型")
        return ModelError(f"Ollama 出错了：{message[:200] or status}", retry=status >= 500)

    async def version(self) -> str:
        return str((await self._call("GET", "/api/version", timeout=3.0)).get("version") or "")

    async def installed(self) -> list[Installed]:
        """Models stored on this computer. Entries that only forward to a cloud service are left out."""
        rows = (await self._call("GET", "/api/tags", timeout=5.0)).get("models") or []
        return [Installed(str(m.get("name")), round(float(m.get("size") or 0) / 1e9, 1), str((m.get("details") or {}).get("parameter_size") or ""))
                for m in rows if not m.get("remote_host") and not m.get("remote_model") and not _cloud(str(m.get("name")))]

    async def is_remote(self, model: str) -> bool:
        """Some entries look local but are answered by a cloud service."""
        info = await self._call("POST", "/api/show", json={"model": model}, timeout=10.0)
        return bool(info.get("remote_host") or info.get("remote_model")) or _cloud(model)

    async def on_gpu(self, model: str) -> float | None:
        """Share of the loaded model that sits in video memory, None when it is not loaded."""
        for m in (await self._call("GET", "/api/ps", timeout=5.0)).get("models") or []:
            if str(m.get("name")) in (model, f"{model}:latest") and m.get("size"):
                return float(m.get("size_vram") or 0) / float(m["size"])
        return None

    async def pull(self, model: str) -> AsyncIterator[tuple[str, float]]:
        """Download a model. Yields what is happening and the share that is done, 0..1."""
        parts: dict[str, tuple[int, int]] = {}
        try:
            async with self.http.stream("POST", "/api/pull", json={"model": model, "stream": True}, timeout=httpx.Timeout(None, connect=2.0)) as r:
                if r.status_code != 200:
                    raise self.problem(r.status_code, (await r.aread()).decode("utf-8", "replace"), model)
                async for line in r.aiter_lines():
                    data = json.loads(line) if line.strip() else {}
                    if data.get("error"):
                        raise ModelError(f"下载 {model} 失败：{str(data['error'])[:200]}", retry=True)
                    if data.get("total"):
                        parts[str(data.get("digest"))] = (int(data.get("completed") or 0), int(data["total"]))
                    total = sum(t for _, t in parts.values())
                    yield str(data.get("status") or ""), sum(c for c, _ in parts.values()) / total if total else 0.0
        except httpx.TransportError as exc:
            raise ModelError(NOT_RUNNING if isinstance(exc, httpx.ConnectError) else f"下载 {model} 时断开了，再点一次会接着下载", retry=True) from exc

    async def aclose(self) -> None:
        await self.http.aclose()


def _cloud(name: str) -> bool:
    return name.rsplit(":", 1)[-1].endswith("cloud")


class OllamaModel(VisionModel):
    grace_s = 0.0  # an answer nobody needs would only keep the graphics card busy

    def __init__(self, model: str, *, host: str = "", num_ctx: int = 8192, camera: Camera | None = None, shield: Shield | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.server = Ollama(host, transport=transport)
        super().__init__("本地模型", model, local=self.server.here and not _cloud(model), camera=camera or Camera(max_edge=1280, normalized=True, multiple=32), shield=shield)
        self.num_ctx = num_ctx
        self._checked = False
        self._used = -1e9  # loading takes long, so the first warm-up always counts

    # ------------------------------------------------------------------ asking
    def body(self, request: Any) -> dict[str, Any]:
        """One message with the goal, the latest steps and the picture; the beginning stays the same from step to step."""
        text = "\n\n".join((*request.story(keep=12), request.now))
        user: dict[str, Any] = {"role": "user", "content": text}
        if request.images:
            user["images"] = [s.base64() for s in request.images]
        return {"model": self.model, "messages": [{"role": "system", "content": request.system}, user], "stream": True, "think": False, "keep_alive": KEEP,
                "options": {"num_ctx": self.num_ctx, "temperature": 0, "num_predict": min(4096, request.max_tokens)}}

    async def _sure_it_is_local(self) -> None:
        """Pictures for a local model are not blacked out, so they must not travel any further."""
        if self._checked or not self.local:
            return
        if await self.server.is_remote(self.model):
            self.local = False
            raise ModelError(f"{self.model} 其实在 Ollama 的云端运行，画面会离开这台电脑，所以没有发送。请换一个下载到本机的模型")
        self._checked = True

    async def _read(self, request: Any, reply: Reply) -> AsyncIterator[str]:
        await self._sure_it_is_local()
        try:
            async with self.server.http.stream("POST", "/api/chat", json=self.body(request)) as r:
                if r.status_code != 200:
                    raise self.server.problem(r.status_code, (await r.aread()).decode("utf-8", "replace"), self.model)
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise self.server.problem(500, line, self.model)
                    yield str((data.get("message") or {}).get("content") or "")
                    if data.get("done"):
                        reply.finish = str(data.get("done_reason") or "")
                        reply.usage = {"in": int(data.get("prompt_eval_count") or 0), "out": int(data.get("eval_count") or 0), "cached": 0}
        except httpx.ReadTimeout as exc:
            raise silent(self.vendor) from exc
        except httpx.ConnectError as exc:
            raise ModelError(NOT_RUNNING) from exc
        except httpx.TransportError as exc:
            raise ModelError("和 Ollama 的连接断了", retry=True) from exc

    async def _knock(self) -> None:
        """Load the model into video memory with the same context size, otherwise the first request loads it again."""
        await self.server.http.post("/api/chat", json={"model": self.model, "messages": [], "keep_alive": KEEP, "options": {"num_ctx": self.num_ctx}})

    async def _close(self) -> None:
        await self.server.aclose()


__all__ = ["CHOICES", "Installed", "Ollama", "OllamaModel", "clean_host", "recommend", "video_memory_gb"]
