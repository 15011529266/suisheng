"""A small HTTP server on this computer that plays the model providers."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable
from urllib.parse import parse_qsl


class Call:
    def __init__(self, method: str, path: str, headers: dict[str, str], raw: bytes, connection: int) -> None:
        self.method, self.path, self.headers, self.connection = method, path, headers, connection
        form = headers.get("content-type", "").startswith("application/x-www-form-urlencoded")
        self.body: dict[str, Any] = dict(parse_qsl(raw.decode())) if form else json.loads(raw) if raw else {}


class Server:
    """`answer(call)` returns (status, body) or a list of pieces: text is sent, numbers are seconds to wait, None drops the connection."""

    def __init__(self, answer: Callable[[Call], Any]) -> None:
        self.answer, self.calls, self.connections = answer, [], 0

    @property
    def asked(self) -> list[Call]:
        return [c for c in self.calls if c.method == "POST"]

    async def __aenter__(self) -> "Server":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._open: set[asyncio.StreamWriter] = set()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._server.close()
        for w in list(self._open):
            w.close()
        await asyncio.sleep(0)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        number = self.connections
        self._open.add(writer)
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                first, *rest = head.decode("latin-1").split("\r\n")
                method, path, _ = first.split(" ")
                headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in rest if line)}
                raw = await reader.readexactly(int(headers.get("content-length") or 0))
                call = Call(method, path, headers, raw, number)
                self.calls.append(call)
                out = self.answer(call) if method != "HEAD" else (404, {})
                if isinstance(out, tuple):
                    status, body = out
                    data = (body if isinstance(body, str) else json.dumps(body)).encode()
                    writer.write(f"HTTP/1.1 {status} X\r\ncontent-type: application/json\r\ncontent-length: {len(data)}\r\n\r\n".encode() + (b"" if method == "HEAD" else data))
                    await writer.drain()
                    continue
                if out[0] is None:
                    return
                kind = "application/x-ndjson" if path.startswith("/api/") else "text/event-stream"
                writer.write(f"HTTP/1.1 200 OK\r\ncontent-type: {kind}\r\ntransfer-encoding: chunked\r\n\r\n".encode())
                for piece in out:
                    if piece is None:
                        return
                    if isinstance(piece, (int, float)):
                        await writer.drain()
                        await asyncio.sleep(piece)
                        continue
                    data = piece.encode()
                    writer.write(b"%x\r\n%s\r\n" % (len(data), data))
                    await writer.drain()
                writer.write(b"0\r\n\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._open.discard(writer)
            writer.close()


# ------------------------------------------------------------------ what the providers send
def chat(*texts: str, usage: dict[str, Any] | None = None, finish: str = "stop", pause: float = 0.0, tail: float = 0.0, inside: bool = False) -> list[Any]:
    """OpenAI chat format. `inside` puts the usage into the choice, as Kimi does."""
    usage = usage or {"prompt_tokens": 1000, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 800}}
    out: list[Any] = []
    for t in texts:
        out += [_sse({"choices": [{"index": 0, "delta": {"content": t}, "finish_reason": None}]}), pause]
    last = {"index": 0, "delta": {}, "finish_reason": finish}
    out += [tail, _sse({"choices": [{**last, "usage": usage} if inside else last]})]
    if not inside:
        out.append(_sse({"choices": [], "usage": usage}))
    return [*out, "data: [DONE]\n\n"]


def _sse(data: dict[str, Any], event: str = "") -> str:
    return (f"event: {event}\n" if event else "") + f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def responses(*texts: str, end: str = "response.completed", why: str = "", error: str = "", pause: float = 0.0) -> list[Any]:
    """The Responses API of OpenAI."""
    out: list[Any] = [_sse({"type": "response.created", "response": {"id": "r"}}, "response.created")]
    for t in texts:
        out += [_sse({"type": "response.output_text.delta", "delta": t}, "response.output_text.delta"), pause]
    if error:
        return [*out, _sse({"type": "response.failed", "response": {"error": {"code": error, "message": "no"}}}, "response.failed")]
    usage = {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 800}, "output_tokens": 20}
    return [*out, _sse({"type": end, "response": {"id": "r", "usage": usage, "incomplete_details": {"reason": why} if why else None}}, end)]


def claude(*texts: str, stop: str = "end_turn", read: int = 0, wrote: int = 0, error: str = "") -> list[Any]:
    usage = {"input_tokens": 100, "output_tokens": 1, "cache_read_input_tokens": read, "cache_creation_input_tokens": wrote}
    start = {"id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}
    out = [_sse({"type": "message_start", "message": start}, "message_start"),
           _sse({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}, "content_block_start"),
           _sse({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "abc"}}, "content_block_delta"),
           _sse({"type": "content_block_stop", "index": 0}, "content_block_stop"),
           _sse({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}, "content_block_start")]
    out += [_sse({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": t}}, "content_block_delta") for t in texts]
    if error:
        return [*out, _sse({"type": "error", "error": {"type": error, "message": "busy"}}, "error")]
    return [*out, _sse({"type": "content_block_stop", "index": 1}, "content_block_stop"),
            _sse({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 30}}, "message_delta"),
            _sse({"type": "message_stop"}, "message_stop")]


def ollama(*texts: str, done: str = "stop", pause: float = 0.0) -> list[Any]:
    out: list[Any] = []
    for t in texts:
        out += [json.dumps({"message": {"role": "assistant", "content": t}, "done": False}, ensure_ascii=False) + "\n", pause]
    return [*out, json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": done, "prompt_eval_count": 1500, "eval_count": 12}) + "\n"]
