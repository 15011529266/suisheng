"""Signing in with a ChatGPT account and asking on the user's plan, against a server on this computer."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
import pytest
from fake_models import Call, Server, responses
from test_models import JPEG, ask, read

from skydive_agent.llm import chatgpt
from skydive_agent.llm.catalog import ModelSettings, create_model
from skydive_agent.llm.chatgpt import Account, ChatGPTModel, pick
from skydive_agent.llm.errors import ModelError
from skydive_agent.safety.privacy import Shield


class Box:
    persistent = True

    def lock(self, plain):
        return "x:" + base64.b64encode(plain.encode()).decode()

    def unlock(self, sealed):
        return base64.b64decode(sealed.removeprefix("x:")).decode()


class OpenAI:
    """The sign-in service and the model behind it."""

    def __init__(self):
        self.tokens, self.valid, self.nonce, self.challenge = 0, "", "", ""
        self.scope, self.claims, self.life = chatgpt.SCOPES, {}, 3600
        self.reply = lambda call: responses("click ", "@12\n")
        self.refuse, self.revoked, self.endpoints = "", [], {}
        self.models = ["gpt-6.1-sol", "gpt-6-luna", "gpt-6.1-terra"]

    def __call__(self, call: Call):
        path = call.path.split("?")[0]
        base = f"http://{call.headers['host']}"
        if path == "/.well-known/openid-configuration":
            return 200, {"issuer": base, "authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token", "revocation_endpoint": f"{base}/revoke", **self.endpoints}
        if path == "/token":
            if self.refuse:
                return 400, {"error": self.refuse}
            if call.body["grant_type"] == "authorization_code":
                proof = base64.urlsafe_b64encode(hashlib.sha256(call.body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                assert proof == self.challenge and call.body["code"] == "one-time"
            self.tokens += 1
            self.valid = f"access-{self.tokens}"
            claims = {"iss": base, "aud": call.body["client_id"], "exp": time.time() + 3600, "nonce": self.nonce, "sub": "u1", "email": "li@example.com", **self.claims}
            token = ".".join(base64.urlsafe_b64encode(json.dumps(x).encode()).rstrip(b"=").decode() for x in ({"alg": "RS256"}, claims, "sig"))
            return 200, {"access_token": self.valid, "token_type": "Bearer", "expires_in": self.life, "refresh_token": f"refresh-{self.tokens}", "scope": self.scope, "id_token": token}
        if path == "/revoke":
            self.revoked.append(call.body["token"])
            return 200, {}
        if call.headers.get("authorization") != f"Bearer {self.valid}":
            return 401, {"error": {"code": "invalid_token"}}
        if path == "/v1/models":
            return 200, {"models": [{"slug": m, "display_name": m, "visibility": "list"} for m in self.models] + [{"slug": "hidden", "visibility": "hide"}]}
        return self.reply(call)

    def browser(self, back=None):
        """The user signs in. `back` changes what the browser returns with."""
        async def open_(url):
            self.asked = dict(parse_qsl(urlsplit(url).query))
            self.nonce, self.challenge = self.asked["nonce"], self.asked["code_challenge"]
            told = {"state": self.asked["state"], "code": "one-time", "client_id": "oaiapp_7", **(back or {})}

            async def come_back():
                async with httpx.AsyncClient(trust_env=False) as http:
                    self.page = await http.get(self.asked["redirect_uri"], params={k: v for k, v in told.items() if v is not None})
            self.coming = asyncio.ensure_future(come_back())
        return open_


def go(use, *, tmp_path=None, service=None):
    service = service or OpenAI()

    async def main():
        async with Server(service) as server:
            account = Account(tmp_path / "chatgpt.bin" if tmp_path else None, Box(), issuer=server.url, api=server.url + "/v1")
            return await asyncio.wait_for(use(service, account, server), 15)
    return asyncio.run(main())


def signed_in(account, service, life=3600.0):
    service.tokens, service.valid = 1, "access-1"
    account.login.client_id, account.login.access, account.login.refresh, account.login.until, account.login.email = "oaiapp_7", "access-1", "refresh-1", time.time() + life, "li@example.com"
    return account


# ------------------------------------------------------------------ signing in
def test_first_sign_in_registers_and_later_ones_use_the_same_id(tmp_path):
    async def use(s, account, server):
        login = await account.sign_in(s.browser())
        await s.coming
        first = s.asked
        assert first["client_id"] == "dynamic_agent_client" and first["agent_name_hint"] == "SuiSheng" and first["ext_agent_host_id"].startswith("urn:uuid:")
        assert first["redirect_uri"].startswith("http://127.0.0.1:") and first["code_challenge_method"] == "S256" and first["resource"] == "https://api.openai.com/v1" and "login_hint" not in first
        assert login.email == "li@example.com" and login.client_id == "oaiapp_7" and account.ready
        assert s.page.status_code == 200 and "可以回到随声了" in s.page.text and s.page.headers["cache-control"] == "no-store" and "one-time" not in s.page.text
        await account.sign_in(s.browser({"client_id": None}))
        assert s.asked["client_id"] == "oaiapp_7" and s.asked["ext_agent_host_id"] == first["ext_agent_host_id"] and s.asked["state"] != first["state"] and s.asked["login_hint"] == "li@example.com"
        await s.coming
        again = Account(account.path, Box(), issuer=server.url, api=account.api)
        assert again.login == account.login and await again.token() == "access-2"
        assert b"access-2" not in account.path.read_bytes() and b"example.com" not in account.path.read_bytes()
    go(use, tmp_path=tmp_path)


def test_only_the_expected_browser_can_answer():
    async def use(s, account, server):
        work = asyncio.ensure_future(account.sign_in(s.browser({"state": "somebody else"})))
        while not hasattr(s, "page"):
            await asyncio.sleep(0.01)
        assert s.page.status_code == 400 and not work.done()
        back = s.asked["redirect_uri"]
        async with httpx.AsyncClient(trust_env=False) as http:
            right = {"state": s.asked["state"], "code": "one-time", "client_id": "oaiapp_7"}
            assert (await http.get(back.replace("/auth/callback", "/other"), params=right)).status_code == 404
            assert (await http.get(back, params=right, headers={"Host": "evil.example"})).status_code == 404
            assert (await http.post(back, params=right)).status_code == 404
            assert not work.done()
            await http.get(back, params=right)
        await work
        with pytest.raises(httpx.TransportError):  # nobody listens any more
            async with httpx.AsyncClient(trust_env=False) as http:
                await http.get(back)
    go(use)


@pytest.mark.parametrize("back, change, words", [
    ({"code": None, "error": "access_denied"}, {}, "登录没有完成"),
    ({"client_id": None}, {}, "没有给随声分配编号"),
    ({"client_id": "dynamic_agent_client"}, {}, "没有给随声分配编号"),
    ({}, {"scope": "openid profile email"}, "没有允许随声使用"),
    ({}, {"claims": {"nonce": "old"}}, "哪个 ChatGPT 账号"),
    ({}, {"claims": {"aud": "other"}}, "哪个 ChatGPT 账号"),
    ({}, {"claims": {"iss": "https://evil.example"}}, "哪个 ChatGPT 账号"),
    ({}, {"claims": {"exp": 5}}, "哪个 ChatGPT 账号"),
    ({}, {"endpoints": {"token_endpoint": "https://evil.example/token"}}, "不对的地址"),
    ({}, {"refuse": "invalid_grant"}, "再登录一次"),
])
def test_a_failed_sign_in_says_why_and_leaves_nothing(back, change, words):
    async def use(s, account, server):
        for k, v in change.items():
            setattr(s, k, v)
        with pytest.raises(ModelError, match=words):
            await account.sign_in(s.browser(back))
        assert not account.ready and not account.login.access
        if "scope" in change:
            s.scope = chatgpt.SCOPES
            await account.sign_in(s.browser({"client_id": None}))
            assert s.asked["prompt"] == "consent" and account.ready
    go(use)


def test_sign_in_can_be_cancelled_and_restarted(monkeypatch):
    async def use(s, account, server):
        async def nothing(url): ...
        first = asyncio.ensure_future(account.sign_in(nothing))
        await asyncio.sleep(0.1)
        account.cancel()
        with pytest.raises(ModelError, match="取消"):
            await first
        monkeypatch.setattr(chatgpt, "WAIT_S", 0.1)
        with pytest.raises(ModelError, match="没有等到"):
            await account.sign_in(nothing)
        monkeypatch.setattr(chatgpt, "WAIT_S", 10)
        taken = await asyncio.start_server(lambda r, w: None, "127.0.0.1", chatgpt.PORT)  # another program waits there
        await account.sign_in(s.browser())
        assert urlsplit(s.asked["redirect_uri"]).port != chatgpt.PORT and account.ready
        taken.close()
    go(use)


def test_signing_out_forgets_the_tokens_and_tells_the_service(tmp_path):
    async def use(s, account, server):
        signed_in(account, s)
        await account.sign_out()
        assert s.revoked == ["refresh-1"] and not account.ready and account.login.client_id == "oaiapp_7" and not account.login.email
        assert not Account(account.path, Box()).ready
        signed_in(account, s)
        account._places = {}
        s.endpoints = {"revocation_endpoint": "https://evil.example/revoke"}
        with pytest.raises(ModelError, match="没能通知"):
            await account.sign_out()
        assert not account.ready
    go(use, tmp_path=tmp_path)


# ------------------------------------------------------------------ tokens
def test_a_token_is_renewed_once_before_it_ends(tmp_path):
    async def use(s, account, server):
        signed_in(account, s, life=100)
        got = await asyncio.gather(*(account.token() for _ in range(5)))
        assert set(got) == {"access-2"} and s.tokens == 2 and account.login.refresh == "refresh-2"
        assert Account(account.path, Box()).login.refresh == "refresh-2"
    go(use, tmp_path=tmp_path)


def test_a_sign_in_that_ended_asks_for_a_new_one():
    async def use(s, account, server):
        signed_in(account, s, life=100)
        s.refuse = "refresh_token_expired"
        with pytest.raises(ModelError, match="重新登录"):
            await account.token()
        assert not account.ready
        with pytest.raises(ModelError, match="重新登录"):
            await account.token()
        fresh = Account(None, None)
        with pytest.raises(ModelError, match="还没有登录"):
            await fresh.token()
        with pytest.raises(ModelError, match="还没有登录"):
            create_model(ModelSettings("chatgpt"), account=fresh)
    go(use)


def test_a_short_outage_does_not_end_the_sign_in():
    async def use(s, account, server):
        signed_in(account, s, life=100)
        s.refuse = "temporarily_unavailable"
        assert await account.token() == "access-1" and account.ready
        account.login.until = 0
        with pytest.raises(ModelError):
            await account.token()
        assert account.login.refresh == "refresh-1"
    go(use)


# ------------------------------------------------------------------ asking
def model(account, shield, name="gpt-6-luna"):
    return ChatGPTModel(name, account, shield=shield)


def test_request_and_answer():
    async def use(s, account, server):
        shield = Shield()
        m = model(signed_in(account, s), shield)
        from skydive_agent.agent.dialogue import Turn

        assert await read(m, ask(shield, turns=[Turn("click @1", "点了“文件”。")])) == "click @12\n"
        call = server.asked[-1]
        assert call.path == "/v1/responses" and set(call.body) == {"model", "instructions", "input", "store", "stream", "reasoning"}
        assert call.body["store"] is False and call.body["stream"] is True and call.body["instructions"] == "规则" and call.body["reasoning"] == {"effort": "none"}
        first, second, last = call.body["input"]
        assert first == {"role": "user", "content": "用户的目标：保存"} and second == {"role": "assistant", "content": "click @1"}
        assert last["content"][0]["type"] == "input_text" and "下一步" in last["content"][0]["text"]
        assert last["content"][1] == {"type": "input_image", "detail": "high", "image_url": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()}
        assert m.last_usage == {"in": 1000, "out": 20, "cached": 800} and m.last_finish == "stop" and m.last_ttft_ms and m.name == "ChatGPT gpt-6-luna" and not m.local
        with pytest.raises(ModelError):  # a picture that did not go through the privacy check
            await read(model(account, Shield()), ask())
        await m.aclose()
    go(use)


def test_the_thinking_level_adapts_and_a_refused_token_is_renewed():
    async def use(s, account, server):
        shield = Shield()
        m = model(signed_in(account, s), shield)
        s.reply = lambda c: (400, {"error": {"message": "Unsupported value: 'none'", "param": "reasoning.effort"}}) if c.body["reasoning"]["effort"] == "none" else responses("ok")
        s.valid = "access-revoked"
        assert await read(m, ask(shield)) == "ok" and s.tokens == 2
        assert await read(m, ask(shield, think=True)) == "ok"
        asked = [c.body["reasoning"]["effort"] for c in server.asked if c.path == "/v1/responses"]
        assert asked == ["none", "none", "low", "medium"]
        assert await read(m, ask(shield)) == "ok" and server.asked[-1].body["reasoning"]["effort"] == "low"
        await m.aclose()
    go(use)


@pytest.mark.parametrize("reply, words, retry", [
    (lambda c: (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "x"}}), "用量用完了", False),
    (lambda c: (403, {"error": {"code": "subscription_sharing_user_not_eligible"}}), "套餐不能用在别的软件里", False),
    (lambda c: (503, {"detail": {"code": "subscription_sharing_usage_unavailable"}}), "暂时", True),
    (lambda c: (404, {"error": {"code": "model_not_found"}}), "没有 gpt-6-luna 这个模型", False),
    (lambda c: responses("click", error="server_error"), "暂时不可用", True),
    (lambda c: responses("cl", end="response.incomplete", why="content_filter"), "内容审核", False),
    (lambda c: responses("cl")[:-1], "中途断了", True),
])
def test_problems_are_explained(reply, words, retry):
    async def use(s, account, server):
        shield = Shield()
        m = model(signed_in(account, s), shield)
        s.reply = reply
        with pytest.raises(ModelError, match=words) as e:
            await read(m, ask(shield))
        assert e.value.retry is retry and "access-" not in str(e.value)
        await m.aclose()
    go(use)


def test_an_endless_answer_is_cut_off_here():
    async def use(s, account, server):
        shield = Shield()
        m = model(signed_in(account, s), shield)
        s.reply = lambda c: responses(*["很长的话" * 20] * 40, pause=0.001)
        text = await read(m, ask(shield, max_tokens=100))
        assert 400 < len(text) < 800 and m.last_finish == "length"
        s.reply = lambda c: responses("ab", end="response.incomplete", why="max_output_tokens")
        assert await read(m, ask(shield)) == "ab" and m.last_finish == "length"
        await m.aclose()
    go(use)


def test_models_of_the_plan():
    async def use(s, account, server):
        signed_in(account, s)
        s.valid = "something newer"
        assert await account.fetch_models() == ["gpt-6.1-sol", "gpt-6-luna", "gpt-6.1-terra"] and account.login.models[1] == "gpt-6-luna"
    go(use)
    assert pick(["gpt-6-luna", "x"], ("gpt-6-luna",)) == "gpt-6-luna" and pick(["gpt-7-sol", "gpt-7-luna"], ("gpt-6-luna",)) == "gpt-7-luna" and pick(["a"], ("b",)) == "a" and pick([], ("b",)) == "b"


def test_address_parts():
    assert parse_qs("a=1&a=2") == {"a": ["1", "2"]}  # the listener relies on seeing doubled values


# ------------------------------------------------------------------ in the program
def test_sign_in_from_the_engine(tmp_path, monkeypatch):
    from skydive_agent.app.settings import Settings, VendorChoice
    from test_app import Program

    s = Settings(vendor="chatgpt")
    s.vendors["chatgpt"] = VendorChoice(model="gpt-5-old", strong="gpt-6.1-terra")
    monkeypatch.setattr(engine_module(), "create_model", create_model)
    service = OpenAI()

    async def start():
        server = Server(service)
        await server.__aenter__()
        return server

    p = Program(tmp_path, monkeypatch, settings=s, model=False)
    e = p.engine
    try:
        monkeypatch.setattr(engine_module(), "create_model", create_model)
        p.do(e._make_models)
        assert e._models is None and "还没有登录" in e._no_model
        server = p.do(start)
        e.account.issuer, e.account.api = server.url, server.url + "/v1"
        monkeypatch.setattr(engine_module().webbrowser, "open", lambda url: asyncio.run_coroutine_threadsafe(service.browser()(url), e._loop).result(5))
        assert p.do(e.chatgpt_sign_in) == "li@example.com"
        c = e.settings.vendors["chatgpt"]
        assert (c.model, c.strong) == ("gpt-6-luna", "gpt-6.1-terra") and [m.model for m in e._models] == ["gpt-6-luna", "gpt-6.1-terra"]
        assert "access-1" not in e.store.path.read_text("utf-8")
        p.do(e.chatgpt_sign_out)
        assert e._models is None and service.revoked == ["refresh-1"]
    finally:
        e.close()


def engine_module():
    import skydive_agent.app.engine as module

    return module
