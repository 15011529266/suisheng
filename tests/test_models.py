"""The model clients against a server on this computer: requests, streaming, connections, errors, calibration."""
from __future__ import annotations

import asyncio
import json
import re
import time

import pytest
from fake_models import Call, Server, chat, claude, ollama

from skydive_agent.actions.marks import Camera, Shot
from skydive_agent.agent.dialogue import Request, Turn
from skydive_agent.llm import check as checking
from skydive_agent.llm.catalog import VENDORS, ModelSettings, create_model
from skydive_agent.llm.chatgpt import Account
from skydive_agent.llm.claude import ClaudeModel
from skydive_agent.llm.compatible import CompatibleModel, Dialect, clean_base, is_loopback
from skydive_agent.llm.errors import ModelError, explain
from skydive_agent.llm.ollama import CHOICES, Ollama, OllamaModel, clean_host, recommend
from skydive_agent.safety.privacy import Shield

KEY = "sk-secret-0123456789"
JPEG = b"\xff\xd8 not a real picture"


def ask(shield: Shield | None = None, *, turns=(), think=False, now="下一步：", images=True, **kw) -> Request:
    shot = Shot("window", JPEG, (1200, 800), (0, 0, 1200, 800))
    if shield is not None:
        shield.seal(JPEG)
    return Request("规则", "用户的目标：保存", tuple(turns), now, (shot,) if images else (), think, **kw)


async def read(model, request) -> str:
    return "".join([piece async for piece in model.stream(request)])


def go(answer, build, use):
    """Run `use(model, server)` with `build(url, shield)` talking to a server that replies with `answer`."""
    async def main():
        async with Server(answer) as server:
            shield = Shield()
            model = build(server.url, shield)
            try:
                return await asyncio.wait_for(use(model, server, shield), 15)
            finally:
                await model.aclose()
    return asyncio.run(main())


def compatible(dialect: Dialect | None = None, **kw):
    return lambda url, shield: CompatibleModel("某家", "m-1", base_url=url, key=KEY, dialect=dialect, shield=shield, **kw)


# ------------------------------------------------------------------ addresses
@pytest.mark.parametrize("typed, base", [
    ("https://api.deepseek.com", "https://api.deepseek.com/v1"),
    ("https://api.deepseek.com/v1/", "https://api.deepseek.com/v1"),
    ("api.moonshot.cn/v1/chat/completions", "https://api.moonshot.cn/v1"),
    ("https://ark.cn-beijing.volces.com/api/v3/chat/completions", "https://ark.cn-beijing.volces.com/api/v3"),
    ("localhost:8000", "http://localhost:8000/v1"),
    ("192.168.1.5:3000", "http://192.168.1.5:3000/v1"),
    ("  ", ""),
])
def test_pasted_addresses_are_understood(typed, base):
    assert clean_base(typed) == base


def test_only_this_computer_counts_as_local():
    assert is_loopback("http://127.0.0.1:8000/v1") and is_loopback("http://localhost/v1") and is_loopback("http://[::1]:1/v1")
    assert not is_loopback("http://192.168.1.5/v1") and not is_loopback("https://localhost.evil.com/v1")


# ------------------------------------------------------------------ what each provider gets
WANTED = {
    "qwen": ({"enable_thinking": False, "temperature": 0.0, "max_tokens": 8192}, {"enable_thinking": True, "thinking_budget": 2048}, None),
    "doubao": ({"thinking": {"type": "disabled"}, "temperature": 0.0}, {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}, "high"),
    "deepseek": ({"thinking": {"type": "disabled"}}, {"thinking": {"type": "disabled"}}, None),
    "kimi": ({"reasoning_effort": "low"}, {"reasoning_effort": "high"}, None),
    "openai": ({"reasoning_effort": "none", "max_completion_tokens": 8192}, {"reasoning_effort": "medium"}, "high"),
}


@pytest.mark.parametrize("vendor", WANTED)
def test_every_provider_is_asked_in_its_own_way(vendor):
    quick, careful, detail = WANTED[vendor]

    async def use(model, server, shield):
        await read(model, ask(shield, turns=[Turn("click @3", "点了“保存”")]))
        await read(model, ask(shield, think=True))
        return server.asked
    first, second = go(lambda c: chat("done"), lambda url, shield: create_model(ModelSettings(vendor, key=KEY, base_url=url), shield=shield), use)
    assert first.path == "/v1/chat/completions" and first.headers["authorization"] == f"Bearer {KEY}" and first.headers["user-agent"] == "SuiSheng"
    assert quick.items() <= first.body.items() and careful.items() <= second.body.items()
    assert first.body["model"] == VENDORS[vendor].fast and first.body["stream"] is True and first.body["stream_options"] == {"include_usage": True}
    assert ("temperature" in first.body) == (vendor in ("qwen", "doubao"))
    assert [m["role"] for m in first.body["messages"]] == ["system", "user", "assistant", "user"]
    image = first.body["messages"][-1]["content"][1]["image_url"]
    assert image["url"].startswith("data:image/jpeg;base64,") and image.get("detail") == detail
    assert not {k for k in ("user", "metadata") if k in first.body}


def test_catalogue_is_complete():
    account = Account()
    account.login.refresh = "r"
    for v in VENDORS.values():
        s = ModelSettings(v.id, model="" if v.fast else "x", key=KEY, base_url="" if v.sites or v.kind == "ollama" else "http://127.0.0.1:1")
        for strong in (False, True):
            m = create_model(s, strong=strong, account=account)
            assert m.model == ((v.strong if strong else v.fast) or "x") and m.camera.normalized == (v.kind != "claude" and v.id not in ("openai", "chatgpt", "custom"))
            asyncio.run(m.aclose())
        assert v.kind == "ollama" or v.id == "custom" or v.fast in v.models and v.strong in v.models and (v.kind == "chatgpt" or v.key_page.startswith("https://"))


def test_strong_model_follows_the_choice_of_the_user():
    def strong(**kw):
        m = create_model(ModelSettings("qwen", key=KEY, **kw), strong=True)
        asyncio.run(m.aclose())
        return m.model
    assert strong() == strong(model="qwen3.8-flash") == "qwen4-max"
    assert strong(model="qwen3.7-flash") == "qwen3.7-flash"  # never something more expensive than was picked
    assert strong(model="qwen3.7-flash", strong="qwen3.8-max") == "qwen3.8-max"


def test_missing_settings_are_named():
    for s, word in ((ModelSettings("qwen"), "通义千问 的 API key"), (ModelSettings("custom"), "接口地址"), (ModelSettings("custom", base_url="http://x"), "模型名")):
        with pytest.raises(ModelError, match=word):
            create_model(s)
    assert KEY not in repr(ModelSettings("qwen", key=KEY))


# ------------------------------------------------------------------ streaming
def test_text_arrives_in_pieces_with_the_token_count():
    async def use(model, server, shield):
        times, start = [], time.perf_counter()
        async for piece in model.stream(ask(shield)):
            times.append((piece, time.perf_counter() - start))
        return times, model.last_usage, model.last_finish, model.last_ttft_ms
    times, usage, finish, first = go(lambda c: chat("click @1\n", "done", pause=0.1), compatible(), use)
    assert [t for t, _ in times] == ["click @1\n", "done"] and times[1][1] - times[0][1] > 0.05
    assert usage == {"in": 1000, "out": 20, "cached": 800} and finish == "stop" and 0 < first < times[1][1] * 1000


@pytest.mark.parametrize("usage, inside, cached", [
    ({"prompt_tokens": 9, "completion_tokens": 1, "prompt_cache_hit_tokens": 7}, False, 7),  # DeepSeek
    ({"prompt_tokens": 9, "completion_tokens": 1, "cached_tokens": 5}, True, 5),  # Kimi
    ({"prompt_tokens": 9, "completion_tokens": 1, "prompt_tokens_details": None}, False, 0),
])
def test_cached_tokens_are_found_in_every_spelling(usage, inside, cached):
    async def use(model, server, shield):
        await read(model, ask(shield))
        return model.last_usage
    assert go(lambda c: chat("x", usage=usage, inside=inside), compatible(), use) == {"in": 9, "out": 1, "cached": cached}


def test_connection_survives_an_answer_that_nobody_reads_to_the_end():
    async def use(model, server, shield):
        async for _ in model.stream(ask(shield)):
            break
        early = dict(model.last_usage)
        await asyncio.sleep(0.2)
        text = await read(model, ask(shield))
        return early, text, model.last_usage, server.connections
    early, text, usage, connections = go(lambda c: chat("done", " …", tail=0.05), compatible(), use)
    assert early == {} and text == "done …" and connections == 1
    assert usage == {"in": 2000, "out": 40, "cached": 1600}  # the first request is counted as well


@pytest.mark.parametrize("vendor, reply", [("qwen", chat), ("claude", claude), ("ollama", ollama)])
def test_one_connection_serves_all_steps(vendor, reply):
    async def use(model, server, shield):
        for _ in range(4):
            await read(model, ask(shield))
            await asyncio.sleep(0.02)
        return server.connections
    assert go(local(lambda c: reply("a", "b")), lambda url, shield: create_model(ModelSettings(vendor, key=KEY, base_url=url), shield=shield), use) == 1


def test_a_slow_goodbye_does_not_hold_up_the_loop():
    async def use(model, server, shield):
        start = time.perf_counter()
        text = await read(model, ask(shield))
        return text, time.perf_counter() - start, model.last_usage["in"]
    text, took, tokens = go(lambda c: [*chat("done"), 3.0], compatible(), use)
    assert text == "done" and took < 0.5 and tokens == 1000


def test_endless_answer_is_cut_off_and_its_cost_is_estimated():
    async def use(model, server, shield):
        model.grace_s = 0.1
        await read(model, ask(shield))
        async for _ in model.stream(ask(shield)):
            break
        await asyncio.sleep(0.3)
        open_tasks = len(model._tasks)
        await read(model, ask(shield))
        return open_tasks, model.last_usage
    replies = [chat("a"), chat("abcdefgh", tail=9), chat("c")]
    open_tasks, usage = go(lambda c: replies.pop(0), compatible(), use)
    assert open_tasks == 0 and usage == {"in": 2000, "out": 24, "cached": 800}


def test_cut_off_answer_is_reported():
    async def use(model, server, shield):
        await read(model, ask(shield))
        return model.last_finish
    assert go(lambda c: chat("type", finish="length"), compatible(), use) == "length"


def test_server_without_streaming():
    reply = {"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

    async def use(model, server, shield):
        return await read(model, ask(shield)), model.last_usage
    assert go(lambda c: (200, reply), compatible(), use) == ("done", {"in": 5, "out": 1, "cached": 0})


def test_warm_up_sends_neither_key_nor_question():
    async def use(model, server, shield):
        await model.warm_up()
        await model.warm_up()
        await read(model, ask(shield))
        await model.warm_up()
        return server.calls, server.connections
    calls, connections = go(lambda c: chat("done"), compatible(), use)
    assert [c.method for c in calls] == ["HEAD", "POST"] and "authorization" not in calls[0].headers and connections == 1


# ------------------------------------------------------------------ parameters
def refuse(*names, text="Unsupported parameter: '{}'"):
    """A server that knows nothing about some parameters."""
    def answer(call: Call):
        for n in names:
            if n in call.body or n == "detail" and '"detail"' in json.dumps(call.body["messages"]):
                return 400, {"error": {"code": "invalid_parameter", "message": text.format(n)}}
        return chat("done")
    return answer


def test_unknown_parameters_are_dropped_once_and_for_all():
    d = Dialect(({"enable_thinking": False}, {"reasoning_effort": "none"}, {}), temperature=0.0, detail="high", cache_key=True)

    async def use(model, server, shield):
        await read(model, ask(shield))
        n = len(server.asked)
        await read(model, ask(shield))
        return n, server.asked
    n, calls = go(refuse("enable_thinking", "temperature", "detail"), compatible(d), use)
    assert n == 4 and len(calls) == 5 and calls[-1].body["reasoning_effort"] == "none" and "temperature" not in calls[-1].body
    assert calls[-1].body["prompt_cache_key"]


def test_output_limit_adapts():
    def answer(call):
        if "max_tokens" in call.body:
            return 400, {"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}}
        if call.body["max_completion_tokens"] > 4096:
            return 400, {"error": {"message": "max_completion_tokens is too large, at most 4096"}}
        return chat("done")

    async def use(model, server, shield):
        await read(model, ask(shield))
        return server.asked[-1].body["max_completion_tokens"]
    assert go(answer, compatible(), use) == 4096


def test_a_refusal_for_other_reasons_is_not_repeated():
    async def use(model, server, shield):
        with pytest.raises(ModelError, match="不接受这次请求"):
            await read(model, ask(shield))
        return len(server.asked)
    assert go(lambda c: (400, {"error": {"message": "bad request"}}), compatible(), use) == 1


# ------------------------------------------------------------------ errors
@pytest.mark.parametrize("status, body, words, retry", [
    (401, {"error": {"message": f"Incorrect API key provided: {KEY}", "code": "invalid_api_key"}}, "API key 不对", False),
    (402, {"error": {"message": "Insufficient Balance"}}, "余额不足", False),
    (400, {"error": {"code": "Arrearage", "message": "Access denied, please make sure your account is in good standing."}}, "余额不足", False),
    (429, {"error": {"type": "exceeded_current_quota_error", "message": "Your account is suspended, please check your plan and billing"}}, "余额不足", False),
    (429, {"error": {"code": "rate_limit_exceeded", "message": "Too many requests"}}, "太频繁", True),
    (404, {"error": {"code": "ModelNotOpen", "message": "Your account has not activated the model"}}, "还没有开通", False),
    (404, {"error": {"code": "model_not_found", "message": "no such model"}}, "没有 m-1 这个模型", False),
    (403, {"error": {"code": "unsupported_country_region_territory", "message": "Country, region, or territory not supported"}}, "所在地区", False),
    (400, {"error": {"code": "data_inspection_failed", "message": "Input data may contain inappropriate content."}}, "内容审核", False),
    (400, {"error": {"message": "unknown variant `image_url`, expected `text`"}}, "不能看图", False),
    (400, {"error": {"message": "This model's maximum context length is 32768 tokens"}}, "太长", False),
    (503, "<html><body>Bad gateway</body></html>", "暂时不可用", True),
])
def test_errors_become_one_clear_sentence_without_the_key(status, body, words, retry):
    err = explain(status, body if isinstance(body, str) else json.dumps(body), vendor="某家", model="m-1")
    assert words in str(err) and err.retry is retry and KEY not in str(err) and str(status) in str(err)


def test_error_inside_the_stream():
    async def use(model, server, shield):
        with pytest.raises(ModelError, match="太频繁") as e:
            await read(model, ask(shield))
        return e.value.retry
    assert go(lambda c: ['data: {"error": {"code": "429", "message": "Too many requests"}}\n\n'], compatible(), use) is True


def test_dead_connection_is_replaced_at_once():
    replies = [[None], chat("done")]

    async def use(model, server, shield):
        return await read(model, ask(shield)), len(server.asked)
    assert go(lambda c: replies.pop(0), compatible(), use) == ("done", 2)


def test_break_in_the_middle_is_not_repeated_silently():
    async def use(model, server, shield):
        got = []
        with pytest.raises(ModelError, match="断了") as e:
            async for piece in model.stream(ask(shield)):
                got.append(piece)
        return got, e.value.retry, len(server.asked)
    assert go(lambda c: [*chat("click @1\n")[:1], 0.05, None], compatible(), use) == (["click @1\n"], True, 1)


def test_nobody_answers():
    async def main():
        shield = Shield()
        for model, words in ((CompatibleModel("某家", "m", base_url="http://127.0.0.1:9", shield=shield), "连不上 某家"), (OllamaModel("qwen3-vl:4b-instruct", host="127.0.0.1:9", shield=shield), "Ollama 没有运行")):
            with pytest.raises(ModelError, match=words):
                await read(model, ask(shield))
            await model.warm_up()  # never raises
            await model.aclose()
    asyncio.run(main())


# ------------------------------------------------------------------ privacy
@pytest.mark.parametrize("build", [compatible(), lambda url, s: ClaudeModel(key=KEY, base_url=url, shield=s)], ids=["compatible", "claude"])
def test_unchecked_picture_never_leaves(build):
    async def use(model, server, shield):
        with pytest.raises(ModelError, match="没有经过隐私处理"):
            await read(model, ask())
        return len(server.calls)
    assert go(lambda c: chat("x"), build, use) == 0


def test_numbers_in_texts_are_replaced_everywhere():
    card = "6222021234567890128"
    from skydive_agent.safety.privacy import luhn_ok
    card = next(card[:-1] + d for d in "0123456789" if luhn_ok(card[:-1] + d))

    async def use(model, server, shield):
        request = ask(shield, turns=[Turn(f'type "{card}"', f"输入框是 {card}")], now=f"@3 文字 {card}")
        await read(model, request)
        return json.dumps(server.asked[0].body, ensure_ascii=False), shield.sent[-1]
    body, sent = go(lambda c: chat("done"), compatible(), use)
    assert card not in body and body.count("[卡号1]") == 3 and card not in sent.text and sent.images == (JPEG,) and sent.provider == "某家 m-1"


# ------------------------------------------------------------------ Claude
def sdk(model="claude-opus-5-6"):
    return lambda url, shield: ClaudeModel(model, key=KEY, base_url=url, shield=shield)


def test_claude_request_and_answer():
    async def use(model, server, shield):
        text = await read(model, ask(shield, turns=[Turn("click @3", "点了“保存”"), Turn("press enter", "没有变化")]))
        first = dict(model.last_usage), model.last_finish
        await read(model, ask(shield, think=True))
        return text, first, server.asked
    text, (usage, finish), (a, b) = go(lambda c: claude("click ", "@1", read=900, wrote=50), sdk(), use)
    assert text == "click @1" and usage == {"in": 1050, "out": 30, "cached": 900} and finish == "stop"
    assert a.path.startswith("/v1/messages") and a.headers["authorization"] == f"Bearer {KEY}" and "server-side-fallback-2026-07-01" in a.headers["anthropic-beta"]
    body = a.body
    assert body["output_config"] == {"effort": "low"} and b.body["output_config"] == {"effort": "high"} and body["fallbacks"] == "default" and "thinking" not in body
    assert not {"temperature", "top_p", "tool_choice"} & body.keys() and len(body["messages"]) == 1
    blocks = body["messages"][0]["content"]
    assert [x["type"] for x in blocks] == ["text", "text", "text", "image", "text"]
    assert [("cache_control" in x) for x in blocks] == [False, False, True, False, False] and "cache_control" in body["system"][0]
    assert blocks[1]["text"].startswith("已经做过的：\n1. click @3") and blocks[2]["text"].startswith("2. press enter")
    assert blocks[3]["transformations"] == {"oversized_image": "error"}


def test_claude_history_only_grows():
    turns = [Turn(f"click @{i}", f"第 {i} 步") for i in range(1, 5)]
    stories = [ask(turns=turns[:n]).story() for n in range(5)]
    for before, after in zip(stories, stories[1:]):
        assert after[: len(before)] == before


def test_haiku_does_without_thinking_and_substitute():
    async def use(model, server, shield):
        await read(model, ask(shield))
        return server.asked[0]
    call = go(lambda c: claude("done"), sdk("claude-haiku-5-5"), use)
    assert call.body["thinking"] == {"type": "disabled"} and "fallbacks" not in call.body and "server-side" not in call.headers.get("anthropic-beta", "")


@pytest.mark.parametrize("reply, words, retry", [
    (claude("I", stop="refusal"), "拒绝回答", False),
    (claude("click", error="overloaded_error"), "中途出错", True),
    ((401, {"type": "error", "error": {"type": "authentication_error", "message": f"invalid x-api-key {KEY}"}}), "API key 不对", False),
    ((400, {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}}), "余额不足", False),
    ((400, {"type": "error", "error": {"type": "invalid_request_error", "message": "This model requires 30-day data retention"}}), "保留数据 30 天", False),
])
def test_claude_problems(reply, words, retry):
    async def use(model, server, shield):
        with pytest.raises(ModelError, match=words) as e:
            await read(model, ask(shield))
        return e.value
    err = go(lambda c: reply, sdk(), use)
    assert err.retry is retry and KEY not in str(err)


def test_claude_reports_a_cut_off_answer():
    async def use(model, server, shield):
        await read(model, ask(shield))
        return model.last_finish
    assert go(lambda c: claude("type", stop="max_tokens"), sdk(), use) == "length"


# ------------------------------------------------------------------ Ollama
def local(answer, *, show=None, tags=(), ps=()):
    def reply(call: Call):
        return {
            "/api/show": (200, show or {"capabilities": ["vision"]}), "/api/tags": (200, {"models": list(tags)}), "/api/ps": (200, {"models": list(ps)}),
            "/api/version": (200, {"version": "0.40.0"})}.get(call.path) or (answer(call) if callable(answer) else answer)
    return reply


def on_ollama(model="qwen3-vl:4b-instruct"):
    return lambda url, shield: OllamaModel(model, host=url, shield=shield)


def test_ollama_request_and_answer():
    async def use(model, server, shield):
        turns = [Turn(f"click @{i}", f"第 {i} 步") for i in range(1, 16)]
        text = await read(model, ask(turns=turns))  # a picture that was not blacked out is fine: it stays here
        await read(model, ask())
        return text, model, server.asked
    text, model, calls = go(local(ollama("click ", "@2")), on_ollama(), use)
    assert text == "click @2" and model.local and model.last_usage == {"in": 1500, "out": 12, "cached": 0}
    assert [c.path for c in calls] == ["/api/show", "/api/chat", "/api/chat"]
    body = calls[1].body
    assert body["think"] is False and body["options"]["temperature"] == 0 and body["options"]["num_ctx"] == 8192 and body["keep_alive"] == "30m"
    system, user = body["messages"]
    assert system["role"] == "system" and user["images"] and not user["images"][0].startswith("data:")
    assert user["content"].startswith("用户的目标：保存") and "前面还做过 3 步" in user["content"] and "15. click @15" in user["content"] and "\n3. " not in user["content"]


@pytest.mark.parametrize("name, show", [("qwen3-vl:235b-instruct", {"remote_host": "https://ollama.com", "remote_model": "x"}), ("my-model", {"remote_model": "x"})])
def test_cloud_model_behind_ollama_is_not_local(name, show):
    async def use(model, server, shield):
        with pytest.raises(ModelError, match="离开这台电脑"):
            await read(model, ask())
        return model.local, [c.path for c in server.asked]
    assert go(local(ollama("x"), show=show), on_ollama(name), use) == (False, ["/api/show"])


def test_names_and_addresses_that_leave_the_computer():
    assert not OllamaModel("gpt-oss:120b-cloud").local and not OllamaModel("m", host="192.168.1.9").local and OllamaModel("m", host="localhost").local
    assert clean_host("") == clean_host("localhost:11434") == clean_host("http://0.0.0.0:11434/") == "http://127.0.0.1:11434" and clean_host("192.168.1.9") == "http://192.168.1.9:11434"


def test_ollama_loads_the_model_with_the_same_context():
    async def use(model, server, shield):
        await model.warm_up()
        return server.asked[0].body
    body = go(local((200, {"done": True})), on_ollama(), use)
    assert body["messages"] == [] and body["options"]["num_ctx"] == 8192


@pytest.mark.parametrize("status, text, words", [
    (404, "model 'x' not found", "还没有下载"), (500, "model requires more system memory (9.1 GiB) than is available", "装不进去"), (400, "this model is missing data required for image input", "不能看图")])
def test_ollama_problems(status, text, words):
    async def use(model, server, shield):
        with pytest.raises(ModelError, match=words):
            await read(model, ask())
    go(local((status, {"error": text})), on_ollama(), use)


def test_ollama_housekeeping():
    tags = [{"name": "qwen3-vl:4b-instruct", "size": 3_300_000_000, "details": {"parameter_size": "4.4B"}}, {"name": "big:cloud", "size": 300}, {"name": "far", "size": 300, "remote_host": "https://ollama.com"}]
    ps = [{"name": "qwen3-vl:4b-instruct", "size": 4000, "size_vram": 1000}]
    pull = [json.dumps(x) + "\n" for x in (
        {"status": "pulling manifest"}, {"status": "pulling a", "digest": "a", "total": 75, "completed": 30}, {"status": "pulling b", "digest": "b", "total": 25},
        {"status": "pulling a", "digest": "a", "total": 75, "completed": 75}, {"status": "pulling b", "digest": "b", "total": 25, "completed": 25}, {"status": "success"})]

    async def main():
        async with Server(local(pull, tags=tags, ps=ps)) as server:
            o = Ollama(server.url)
            try:
                steps = [x async for x in o.pull("qwen3-vl:4b-instruct")]
                return await o.version(), await o.installed(), await o.on_gpu("qwen3-vl:4b-instruct"), await o.on_gpu("other"), steps
            finally:
                await o.aclose()
    version, installed, share, other, steps = asyncio.run(main())
    assert version == "0.40.0" and [(m.name, m.gb, m.params) for m in installed] == [("qwen3-vl:4b-instruct", 3.3, "4.4B")] and share == 0.25 and other is None
    assert steps[-1] == ("success", 1.0) and [round(p, 2) for _, p in steps] == [0.0, 0.4, 0.3, 0.75, 1.0, 1.0]


def test_failed_download_is_reported():
    async def main():
        async with Server(local(['{"error": "pull model manifest: file does not exist"}\n'])) as server:
            o = Ollama(server.url)
            with pytest.raises(ModelError, match="下载 nope 失败"):
                [x async for x in o.pull("nope")]
            await o.aclose()
    asyncio.run(main())


def test_recommendation_by_video_memory():
    assert [recommend(g) for g in (0, 4, 6, 8, 12, 24)] == [CHOICES[2][0], CHOICES[2][0], CHOICES[1][0], CHOICES[1][0], CHOICES[0][0], CHOICES[0][0]]


# ------------------------------------------------------------------ connection test
def looks(*, unit, number=7, error=(0, 0)):
    """A model that sees the test picture and answers in its own unit, whatever it is told."""
    x, y = checking.SPOT[0] + error[0], checking.SPOT[1] + error[1]
    w, h = checking.SIZE
    x, y = {"pixel": (x, y), "thousand": (x * 1000 / w, y * 1000 / h), "fraction": (x / w, y / h)}[unit]

    def answer(call: Call):
        return chat(f"click @{number}\n", f'click {x:.4g} {y:.4g} "红色五角星"\n')
    return answer


@pytest.mark.parametrize("vendor", ["qwen", "openai"])
@pytest.mark.parametrize("unit, coords", [("pixel", "pixel"), ("thousand", "thousand"), ("fraction", "thousand")])
def test_connection_test_finds_out_how_a_model_counts(vendor, unit, coords):
    async def main():
        async with Server(looks(unit=unit, error=(4, -3))) as server:
            s = ModelSettings(vendor, key=KEY, base_url=server.url)
            report = await checking.check_settings(s)
            s.coords[VENDORS[vendor].fast] = report.coords
            model = create_model(s)
            await model.aclose()
            return report, model.camera.normalized
    report, normalized = asyncio.run(main())
    assert report.ok and report.coords == coords and normalized == (coords == "thousand") and report.error_px < 7, report
    assert report.lines[0] == "✓ 能连上，能看图" and any("误差" in x for x in report.lines)


def test_connection_test_tells_what_does_not_work():
    async def main(answer):
        async with Server(answer) as server:
            return await checking.check_settings(ModelSettings("qwen", key=KEY, base_url=server.url))
    blind = asyncio.run(main(lambda c: chat("我看不到图片")))
    assert not blind.ok and "没有看懂" in blind.lines[0]
    wrong = asyncio.run(main(looks(unit="thousand", number=4)))
    assert not wrong.ok and wrong.lines[1].startswith("✗") and wrong.coords == "thousand"
    off = asyncio.run(main(looks(unit="thousand", error=(200, 90))))
    assert off.ok and off.coords == "" and "指不准" in off.lines[2]
    key = asyncio.run(main(lambda c: (401, {"error": {"message": "no"}})))
    assert not key.ok and key.lines == ["✗ API key 不对或已经失效，请到设置里检查（错误 401）"]


def test_key_of_the_international_site_is_recognised(monkeypatch):
    async def main():
        async with Server(lambda c: (401, {"error": {"message": "bad key"}})) as home, Server(looks(unit="thousand")) as abroad:
            from dataclasses import replace
            monkeypatch.setitem(VENDORS, "kimi", replace(VENDORS["kimi"], sites=(("中国站", home.url + "/v1"), ("国际站", abroad.url + "/v1"))))
            return await checking.check_settings(ModelSettings("kimi", key=KEY)), abroad.url + "/v1"
    report, url = asyncio.run(main())
    assert report.ok and report.base_url == url and "国际站" in report.lines[-1]


def test_test_picture_shows_what_the_question_mentions():
    import io

    from PIL import Image
    img = Image.open(io.BytesIO(checking.picture()))
    assert img.size == checking.SIZE and img.getpixel(checking.SPOT)[0] > 180 > 90 > img.getpixel(checking.SPOT)[1]
    assert re.search(r"@7 按钮 保存", checking.NOW)


# ------------------------------------------------------------------ with the main loop
@pytest.mark.parametrize("vendor, reply", [("qwen", chat), ("claude", claude), ("ollama", ollama)])
def test_a_whole_task_through_a_real_connection(vendor, reply):
    from test_desk import Kit, form
    from test_pilot import UI, Model

    from skydive_agent.agent.pilot import Pilot
    from skydive_agent.safety.gate import Gate

    k = Kit(form())
    seen: list[Call] = []

    def answer(call: Call):
        if not call.body["messages"]:
            return 200, {"done": True}  # only loading the model
        seen.append(call)
        text = json.dumps(call.body, ensure_ascii=False).replace("\\n", "\n")
        number = Model.number(type("R", (), {"now": text}), "标题") if len(seen) == 1 else ""
        return reply(f'fill @{number} "日', '报"\n') if len(seen) == 1 else reply('done "填好了"')

    async def main():
        async with Server(local(answer) if vendor == "ollama" else answer) as server:
            model = create_model(ModelSettings(vendor, key=KEY, base_url=server.url), shield=k.desk.shield)
            ui = UI()
            pilot = Pilot(k.desk, ui, lambda: model, gate=Gate(rules=k.desk.shield.rules))
            await pilot.prepare()
            await pilot.submit("标题写日报")
            await asyncio.wait_for(pilot.wait(), 20)
            await model.aclose()
            return ui, pilot, server
    ui, pilot, server = asyncio.run(main())
    assert k.control("标题").text == "日报" and ui.ended == [("标题写日报", "done", "填好了")], ui.log
    assert len(seen) == 2 and pilot.tokens["in"] > 0 and server.connections <= 2
