"""What every model that drives the main loop has in common.

A model turns one `Request` into text that arrives in pieces. The answer is read by a task of its own:
the loop often has what it needs before the provider is finished, and reading the last few bytes keeps
the connection open for the next step and the token count complete.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, AsyncIterator

from ..actions.marks import Camera
from ..safety.privacy import PrivacyError, Shield
from .errors import ModelError, silent

log = logging.getLogger("suisheng.llm")
IDLE_S = 30.0  # after this much silence a connection may be gone and is worth opening early
_END = object()


@lru_cache(maxsize=1)
def tls() -> ssl.SSLContext:
    """The certificates of Windows (company networks add their own) plus the usual public ones."""
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


@dataclass
class Reply:
    """What is known about one answer besides its text."""

    usage: dict[str, int] = field(default_factory=dict)  # in, out, cached
    finish: str = ""  # "length" when the answer was cut off
    chars: int = 0


class VisionModel:
    """One configured model. Subclasses implement `_read`."""

    grace_s = 0.8  # how long an answer nobody waits for may still be read

    def __init__(self, vendor: str, model: str, *, local: bool = False, camera: Camera | None = None, shield: Shield | None = None) -> None:
        self.vendor, self.model, self.local = vendor, model, local
        self.camera = camera or Camera()
        self.shield = shield or Shield()  # without the shared one no picture counts as checked, so none gets out
        self.last_usage: dict[str, int] = {}
        self.last_finish = ""
        self.last_ttft_ms: float | None = None
        self._late: dict[str, int] = {}
        self._before = 0  # input size of the last answered request, the best guess for an aborted one
        self._used = 0.0
        self._tasks: set[asyncio.Task[Any]] = set()

    @property
    def name(self) -> str:
        return f"{self.vendor} {self.model}".strip()

    # ------------------------------------------------------------------ for subclasses
    def _read(self, request: Any, reply: Reply) -> AsyncIterator[str | None]:
        """Yield the text. `None` means: the answer is complete, what follows only frees the connection."""
        raise NotImplementedError

    async def _knock(self) -> None:
        """Open a connection without asking anything."""

    async def _close(self) -> None:
        pass

    # ------------------------------------------------------------------ for the main loop
    async def stream(self, request: Any) -> AsyncIterator[str]:
        self.last_usage, self.last_finish, self.last_ttft_ms = {}, "", None
        try:
            request = self.shield.clear(request, provider=self.name, local=self.local)
        except PrivacyError as exc:
            raise ModelError(str(exc)) from exc
        reply, box = Reply(), asyncio.Queue[Any]()
        started = time.perf_counter()
        task = asyncio.create_task(self._pump(request, reply, box))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        whole = False
        try:
            while (item := await box.get()) is not _END:
                if isinstance(item, ModelError):
                    whole = True
                    raise item
                if self.last_ttft_ms is None:
                    self.last_ttft_ms = (time.perf_counter() - started) * 1000
                yield item
            whole = True
        finally:
            self._used = time.monotonic()
            if whole:
                self.last_finish = reply.finish
                self._count(reply.usage)
                self.last_usage, self._late = self._late, {}
            else:
                task.add_done_callback(lambda _t: self._count(reply.usage or {"in": self._before, "out": reply.chars // 2}))
            if whole or self.grace_s > 0:
                asyncio.get_running_loop().call_later(self.grace_s or 1.0, task.cancel)
            else:
                task.cancel()

    def _count(self, usage: dict[str, int]) -> None:
        self._before = usage.get("in") or self._before
        for k, v in usage.items():
            self._late[k] = self._late.get(k, 0) + int(v or 0)

    async def _pump(self, request: Any, reply: Reply, box: asyncio.Queue[Any]) -> None:
        try:
            async for text in self._read(request, reply):
                if text is None:
                    box.put_nowait(_END)
                elif text:
                    reply.chars += len(text)
                    box.put_nowait(text)
            box.put_nowait(_END)
        except ModelError as exc:
            box.put_nowait(exc)
        except Exception as exc:  # noqa: BLE001 - whatever a library throws, the user gets one sentence
            log.warning("%s: %s: %s", self.vendor, type(exc).__name__, exc)
            box.put_nowait(self._translate(exc))

    def _translate(self, exc: Exception) -> ModelError:
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            return silent(self.vendor)
        return ModelError(f"{self.vendor} 的回答读不出来（{type(exc).__name__}）", retry=True)

    async def warm_up(self) -> None:
        """Called when the user starts to speak: have a connection ready when the sentence is over."""
        if time.monotonic() - self._used < IDLE_S:
            return
        self._used = time.monotonic()
        try:
            await self._knock()
        except Exception as exc:  # noqa: BLE001 - only a head start, the request itself reports problems
            log.debug("warm-up of %s failed: %s", self.vendor, exc)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._close()


__all__ = ["IDLE_S", "Reply", "VisionModel", "tls"]
