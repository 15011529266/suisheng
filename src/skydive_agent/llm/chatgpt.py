"""ChatGPT with the user's own plan, through OpenAI's "Sign in with ChatGPT".

The user signs in with the browser; this program never sees the password. What it gets is a token that is
valid for an hour and another one to renew it, both encrypted on the disk. Questions then go to the ordinary
Responses address and count against the plan.

OpenAI offers this for open-source programs and for personal projects that run on the user's own computer:
https://developers.openai.com/siwc/token-sharing-open-source
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ..actions.marks import Camera
from ..safety.privacy import Shield
from .errors import ModelError, details, explain, offline, silent
from .vision import Reply, VisionModel, tls

NAME = "ChatGPT"
ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
NEW_APP = "dynamic_agent_client"  # only for the very first sign-in; the answer brings the id to use from then on
USE_PLAN = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {USE_PLAN}"
PORT, BACK = 1455, "/auth/callback"
EARLY_S = 300.0  # a token this close to its end is renewed first
WAIT_S = 600.0  # for the user in the browser
AGAIN = "ChatGPT 的登录已经失效，请到设置里重新登录"
OVER = {"invalid_grant", "invalid_client", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}
PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>随声</title><style>body{{font:17px "Microsoft YaHei UI",system-ui;max-width:32rem;margin:20vh auto;padding:24px;color:#1f2328}}h1{{font-size:26px}}</style>
<h1>{title}</h1><p>{text}</p><script>{script}</script></html>"""
SCRIPT = 'history.replaceState(null,"","/done")'  # the address holds the one-time code


@dataclass
class Login:
    """What is remembered about the sign-in."""

    client_id: str = ""  # given to this program by OpenAI
    host_id: str = ""
    email: str = ""
    subject: str = ""
    access: str = field(default="", repr=False)
    refresh: str = field(default="", repr=False)
    until: float = 0.0
    models: list[str] = field(default_factory=list)


class Account:
    """The sign-in and its tokens. One per program; everything runs on the engine's loop."""

    def __init__(self, path: Path | None = None, box: Any = None, *, issuer: str = ISSUER, api: str = API, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.path, self.box, self.issuer, self.api = path, box, issuer, api
        self.login = self._load()
        self._transport = transport
        self._lock = asyncio.Lock()
        self._places: dict[str, str] = {}
        self._stop: asyncio.Event | None = None
        self._refused = False  # the user signed in but did not allow using the plan

    @property
    def ready(self) -> bool:
        return bool(self.login.refresh or self.login.access and self.login.until > time.time())

    # ------------------------------------------------------------------ on the disk
    def _load(self) -> Login:
        try:
            raw = json.loads(self.box.unlock(self.path.read_text("utf-8"))) if self.path and self.box else {}
            known = {k: v for k, v in raw.items() if isinstance(v, type(getattr(Login(), k, None)))}
            return Login(**known)
        except (OSError, ValueError, TypeError, AttributeError):
            return Login()

    def _save(self) -> None:
        if self.path is None or self.box is None:
            return
        sealed = self.box.lock(json.dumps(asdict(self.login), ensure_ascii=False))
        if not sealed:
            return  # no safe place on this system: the sign-in lasts until the program ends
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(sealed, "utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ talking to the sign-in service
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), verify=tls() if self.issuer.startswith("https") else False, transport=self._transport,
                                 headers={"User-Agent": "SuiSheng", "Accept": "application/json"})

    async def _where(self, http: httpx.AsyncClient) -> dict[str, str]:
        """The addresses of the service, published by itself and only believed when they are its own."""
        if not self._places:
            try:
                data = (await http.get(f"{self.issuer}/.well-known/openid-configuration")).raise_for_status().json()
                places = {k: str(data[k]) for k in ("authorization_endpoint", "token_endpoint", "revocation_endpoint") if k in data}
                home = urlsplit(self.issuer)
                fine = data.get("issuer") == self.issuer and {"authorization_endpoint", "token_endpoint"} <= places.keys() and all(
                    (urlsplit(p).scheme, urlsplit(p).netloc) == (home.scheme, home.netloc) for p in places.values())
            except httpx.TransportError as exc:
                raise offline(NAME) from exc
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                raise ModelError("ChatGPT 的登录服务现在用不了，请稍后再试", retry=True) from exc
            if not fine:
                raise ModelError("ChatGPT 的登录服务返回了不对的地址，没有继续")
            self._places = places
        return self._places

    async def _tokens(self, http: httpx.AsyncClient, form: Mapping[str, str]) -> dict[str, Any]:
        where = await self._where(http)
        try:
            r = await http.post(where["token_endpoint"], data={**form, "resource": API})
        except httpx.TransportError as exc:
            raise offline(NAME) from exc
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code != 200 or not isinstance(data, dict):
            code = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), str) else details(r.text)[0]
            if code in OVER:
                raise _Over(AGAIN)
            tag = code if re.fullmatch(r"[\w.\-]{1,60}", code or "") else str(r.status_code)
            raise ModelError(f"ChatGPT 登录没有成功（错误 {tag}）", retry=r.status_code >= 500)
        return data

    def _take(self, data: Mapping[str, Any], granted: str) -> None:
        access, life = data.get("access_token"), data.get("expires_in")
        if USE_PLAN not in str(data.get("scope") or granted).split():
            raise ModelError("登录了，但没有允许随声使用你的 ChatGPT 套餐。请再登录一次，并在网页上同意")
        if not isinstance(access, str) or not access or not isinstance(life, (int, float)) or life <= 0 or str(data.get("token_type", "")).lower() != "bearer":
            raise ModelError("ChatGPT 的登录服务回答不完整，请再试一次")
        self.login.access, self.login.until = access, time.time() + float(life)
        self.login.refresh = str(data.get("refresh_token") or self.login.refresh)

    # ------------------------------------------------------------------ signing in
    async def sign_in(self, browser: Callable[[str], Awaitable[Any]]) -> Login:
        """Open the browser and wait until the user is done there."""
        self.cancel()
        stop = self._stop = asyncio.Event()
        state, nonce, proof = (secrets.token_urlsafe(32) for _ in range(3))
        old = self.login
        answer: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()
        server, port = await _listen(state, answer)
        try:
            async with self._client() as http:
                where = await self._where(http)
                back = f"http://127.0.0.1:{port}{BACK}"
                host = old.host_id or f"urn:uuid:{uuid.uuid4()}"
                ask = {
                    "client_id": old.client_id or NEW_APP, "response_type": "code", "redirect_uri": back, "scope": SCOPES, "resource": API, "state": state, "nonce": nonce,
                    "code_challenge_method": "S256", "code_challenge": _b64(hashlib.sha256(proof.encode()).digest()), "ext_agent_host_id": host}
                ask |= {"login_hint": old.email} if old.email else {}
                ask |= {} if old.client_id else {"agent_name_hint": "SuiSheng"}
                ask |= {"prompt": "consent"} if self._refused else {}
                await browser(f"{where['authorization_endpoint']}?{urlencode(ask)}")
                waiting = asyncio.ensure_future(stop.wait())
                await asyncio.wait({answer, waiting}, timeout=WAIT_S, return_when=asyncio.FIRST_COMPLETED)
                waiting.cancel()
                if not answer.done():
                    raise ModelError("已经取消登录" if stop.is_set() else "等了 10 分钟没有等到登录结果，请再点一次")
                got = answer.result()
                if "error" in got:
                    raise ModelError("登录没有完成" if got["error"] == "access_denied" else f"ChatGPT 登录没有成功（错误 {got['error']}）")
                client = got.get("client_id") or old.client_id
                if not re.fullmatch(r"[\w\-]{1,200}", client) or client == NEW_APP or old.client_id and client != old.client_id:
                    raise ModelError("ChatGPT 没有给随声分配编号，请再登录一次")
                self.login.client_id, self.login.host_id = client, host
                self._save()  # known from now on, even if the next step fails
                try:
                    data = await self._tokens(http, {"grant_type": "authorization_code", "client_id": client, "code": got["code"], "code_verifier": proof, "redirect_uri": back})
                except _Over as exc:
                    self.login.client_id = ""  # maybe the id itself is no longer accepted; the next try asks for a new one
                    self._save()
                    raise ModelError("ChatGPT 没有接受这次登录，请再登录一次") from exc
                who = _claims(str(data.get("id_token") or ""), self.issuer, client, nonce)
                self._refused = USE_PLAN not in str(data.get("scope")).split()
                self._take(data, "")
                self.login.email, self.login.subject, self.login.models = str(who.get("email") or ""), str(who["sub"]), []
                self._save()
                return self.login
        finally:
            server.close()
            self._stop = None

    def cancel(self) -> None:
        if self._stop is not None:
            self._stop.set()

    async def sign_out(self) -> None:
        """Forget the tokens here and tell OpenAI that they are no longer valid."""
        old, self.login = self.login, Login(client_id=self.login.client_id, host_id=self.login.host_id)
        self._save()
        if not old.refresh:
            return
        try:
            async with self._client() as http:
                if place := (await self._where(http)).get("revocation_endpoint"):
                    r = await http.post(place, data={"token": old.refresh, "token_type_hint": "refresh_token", "client_id": old.client_id}, timeout=10.0)
                    if r.status_code == 200:
                        return
        except (ModelError, httpx.HTTPError):
            pass
        raise ModelError("这台电脑上的登录已经清掉，但没能通知 ChatGPT。可以到 ChatGPT 的设置里断开随声")

    # ------------------------------------------------------------------ using it
    async def token(self, refused: str = "") -> str:
        """A token that is still good. `refused`: one that was not accepted although it should have been."""
        async with self._lock:
            renew = bool(refused) and self.login.access == refused  # otherwise somebody else has just renewed it
            if not self.ready:
                raise ModelError(AGAIN if self.login.email else "还没有登录 ChatGPT，请到设置里登录")
            if not renew and self.login.until - time.time() > EARLY_S:
                return self.login.access
            if not self.login.refresh:
                return self.login.access
            async with self._client() as http:
                try:
                    data = await self._tokens(http, {"grant_type": "refresh_token", "client_id": self.login.client_id, "refresh_token": self.login.refresh})
                except _Over:
                    self.login.access = self.login.refresh = ""
                    self._save()
                    raise
                except ModelError:
                    if not renew and self.login.until > time.time() + 5:
                        return self.login.access  # still valid for a moment, try again next time
                    raise
            self._take(data, USE_PLAN)
            self._save()  # the old one is used up
            return self.login.access

    async def fetch_models(self) -> list[str]:
        """The models this plan may use, best first as OpenAI lists them."""
        async with self._client() as http:
            refused = ""
            for _ in range(2):
                token = refused = await self.token(refused)
                try:
                    r = await http.get(f"{self.api}/models", headers={"Authorization": f"Bearer {token}"})
                except httpx.TransportError as exc:
                    raise offline(NAME) from exc
                if r.status_code != 401:
                    break
        if r.status_code != 200:
            raise explain(r.status_code, r.text, vendor=NAME, model="")
        try:
            found = [m for m in r.json()["models"] if isinstance(m, dict) and isinstance(m.get("slug"), str) and m.get("visibility", "list") == "list"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelError("ChatGPT 的模型清单读不出来", retry=True) from exc
        self.login.models = [m["slug"] for m in found if "image" in (m.get("input_modalities") or ["image"])]
        self._save()
        return self.login.models


class _Over(ModelError):
    """This sign-in can not be renewed any more."""


def pick(models: list[str], wanted: tuple[str, ...]) -> str:
    """The first wanted model the plan offers, or something close to it."""
    for w in wanted:
        if w in models:
            return w
    for w in wanted:
        kind = w.rsplit("-", 1)[-1]  # luna, terra, sol
        if near := [m for m in models if m.endswith(f"-{kind}")]:
            return near[0]
    return models[0] if models else wanted[0]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _claims(token: str, issuer: str, client: str, nonce: str) -> dict[str, Any]:
    """Who signed in. The token comes straight from the service over TLS, which stands in for checking its signature (OpenID Connect Core 3.1.3.7)."""
    try:
        part = token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        aud = c["aud"] if isinstance(c["aud"], list) else [c["aud"]]
        if c["iss"] == issuer and client in aud and float(c["exp"]) > time.time() - 60 and hmac.compare_digest(str(c.get("nonce")), nonce) and c.get("sub"):
            return dict(c)
    except (IndexError, KeyError, TypeError, ValueError):
        pass
    raise ModelError("没能确认登录的是哪个 ChatGPT 账号，请再登录一次")


async def _listen(state: str, answer: asyncio.Future[dict[str, str]]) -> tuple[asyncio.Server, int]:
    """Wait on this computer for the browser to come back with the one-time code."""
    port = PORT

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)).decode("latin-1").split("\r\n")
            method, target, _ = head[0].split(" ")
            host = next((h.partition(":")[2].strip() for h in head[1:] if h.lower().startswith("host:")), "")
            url = urlsplit(target)
            asked = parse_qs(url.query)
            status, title, text = 404, "没有这个页面", ""
            if method == "GET" and host == f"127.0.0.1:{port}" and url.path == BACK and not answer.done():
                said = asked.get("state", [])
                if len(said) != 1 or not hmac.compare_digest(said[0].encode(), state.encode()):
                    status, title, text = 400, "这不是随声正在等的登录", "请回到刚打开的那个登录网页。"
                elif "error" in asked or len(asked.get("code", [])) != 1:
                    code = asked.get("error", ["no_code"])[0]
                    answer.set_result({"error": code if re.fullmatch(r"[\w.\-]{1,60}", code) else "unknown"})
                    status, title, text = 200, "没有登录", "可以关掉这个网页，回到随声再试一次。"
                else:
                    answer.set_result({"code": asked["code"][0], "client_id": asked.get("client_id", [""])[0]})
                    status, title, text = 200, "可以回到随声了", "随声正在确认登录，这个网页可以关掉。"
            body = PAGE.format(title=title, text=text, script=SCRIPT).encode()
            allow = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
            writer.write((f"HTTP/1.1 {status} OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                          f"Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{allow}'; frame-ancestors 'none'\r\nConnection: close\r\n\r\n").encode() + body)
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError, ValueError):
            pass
        finally:
            writer.close()

    try:
        server = await asyncio.start_server(serve, "127.0.0.1", PORT)
    except OSError:  # taken, e.g. by another program that signs in the same way
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
    return server, port


# ------------------------------------------------------------------ asking
class ChatGPTModel(VisionModel):
    """The plan accepts fewer settings than an API key does: no length limit, no temperature, nothing stored, always streamed."""

    EFFORT = {False: ("none", "low", ""), True: ("medium", "")}

    def __init__(self, model: str, account: Account, *, camera: Camera | None = None, shield: Shield | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(NAME, model, camera=camera, shield=shield)
        self.account = account
        self._level = {False: 0, True: 0}
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=8.0, write=30.0, pool=5.0), limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=100.0),
            verify=tls() if account.api.startswith("https") else False, transport=transport, headers={"User-Agent": "SuiSheng"})

    def body(self, request: Any) -> dict[str, Any]:
        head, *rest = request.messages(detail="high")
        effort = self.EFFORT[request.think][self._level[request.think]]
        return {"model": self.model, "instructions": head["content"], "input": [_item(m) for m in rest], "store": False, "stream": True, **({"reasoning": {"effort": effort}} if effort else {})}

    async def _read(self, request: Any, reply: Reply) -> AsyncIterator[str | None]:
        fresh, refused = True, ""
        for _ in range(6):
            token = await self.account.token(refused)
            try:
                async with self._http.stream("POST", f"{self.account.api}/responses", json=self.body(request), headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}) as r:
                    if r.status_code != 200:
                        text = (await r.aread())[:6000].decode("utf-8", "replace")
                        if r.status_code == 401:
                            if not refused:
                                refused = token
                                continue
                            raise ModelError("ChatGPT 没有认可这次登录，请到设置里退出后重新登录（错误 401）")
                        if r.status_code in (400, 422) and re.search(r"effort|reasoning", text) and self._level[request.think] + 1 < len(self.EFFORT[request.think]):
                            self._level[request.think] += 1
                            continue
                        raise explain(r.status_code, text, vendor=self.vendor, model=self.model)
                    async for piece in self._answer(r, reply, request.max_tokens * 4):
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

    async def _answer(self, r: httpx.Response, reply: Reply, room: int) -> AsyncIterator[str | None]:
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            try:
                data = json.loads(line[5:])
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "response.output_text.delta":
                yield str(data.get("delta") or "")
                if reply.chars > room:
                    reply.finish = "length"
                    return
            elif kind == "response.refusal.done":
                raise ModelError(f"{self.vendor} 拒绝了这一步。可以换个说法，或者换一个模型")
            elif kind in ("response.completed", "response.incomplete"):
                whole = data.get("response") or {}
                u = whole.get("usage") or {}
                reply.usage = {"in": int(u.get("input_tokens") or 0), "out": int(u.get("output_tokens") or 0), "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)}
                why = (whole.get("incomplete_details") or {}).get("reason")
                if why == "content_filter":
                    raise explain(400, json.dumps({"error": {"code": "content_filter"}}), vendor=self.vendor, model=self.model)
                reply.finish = "length" if kind == "response.incomplete" else "stop"
                yield None
            elif kind in ("response.failed", "error"):
                err = (data.get("response") or {}).get("error") or data.get("error") or data
                raise explain(500, json.dumps({"error": err}, default=str), vendor=self.vendor, model=self.model)
        if not reply.finish:
            raise ModelError(f"{self.vendor} 的连接中途断了", retry=True)

    async def _knock(self) -> None:
        await self.account.token()
        await self._http.head(f"{self.account.api}/models", timeout=5.0)

    async def _close(self) -> None:
        await self._http.aclose()


def _item(message: Mapping[str, Any]) -> dict[str, Any]:
    """From the chat format to the one of the Responses API."""
    content = message["content"]
    if isinstance(content, str):
        return {"role": message["role"], "content": content}
    parts = [{"type": "input_text", "text": c["text"]} if c["type"] == "text" else {"type": "input_image", **c["image_url"], "image_url": c["image_url"]["url"]} for c in content]
    return {"role": message["role"], "content": [{k: v for k, v in p.items() if k != "url"} for p in parts]}


__all__ = ["Account", "ChatGPTModel", "Login", "pick"]
