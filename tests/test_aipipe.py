"""Students with only a free AIPipe token: token checks, budget reading, cheap defaults, refused-key cooldown.
Fake tokens and a mock HTTP server only."""
import base64
import json
import time

import httpx

from tdsagent.config import ProviderSpec, build_providers
from tdsagent.llm import aipipe
from tdsagent.llm.client import LLMChain
from tests.test_all import run


def jwt(payload: dict) -> str:
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b({'alg': 'HS256'})}.{b(payload)}.c2lnbmF0dXJl"


def test_token_shape():
    assert aipipe.token_shape(jwt({"email": "x@y"})) is None
    assert "not an AIPipe token" in aipipe.token_shape("A" * 93)                 # the real mistake we saw
    assert "provider key" in aipipe.token_shape("sk-" + "a" * 40)
    assert aipipe.token_shape("") == "empty"


def test_expiry_reads_only_exp():
    now = time.time()
    assert aipipe.expiry_note(jwt({"email": "s@ds.study.iitm.ac.in", "exp": now - 10}), now).startswith("AIPipe token EXPIRED")
    assert "expires in" in aipipe.expiry_note(jwt({"exp": now + 3600}), now)
    assert aipipe.expiry_note(jwt({"exp": now + 30 * 86400}), now) == ""
    assert aipipe.expiry_note(jwt({}), now) == ""                                # no exp claim: nothing to say


def test_usage_and_describe():
    def handler(req):
        assert req.url.path == "/usage" and req.headers["authorization"].startswith("Bearer ")
        return httpx.Response(200, json={"email": "s@x", "days": 7, "cost": 0.085, "usage": [], "limit": 0.1})
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            u = await aipipe.usage(jwt({}), http)
        assert u["ok"] and abs(u["left"] - 0.015) < 1e-9
        d = aipipe.describe(u)
        assert "85%" in d and "almost used up" in d and "s@x" not in d          # never shows the email
    run(go())


def test_usage_refused_token():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401))) as http:
            u = await aipipe.usage("bad", http)
        assert not u["ok"] and "aipipe.org/login" in u["error"]
    run(go())


def test_aipipe_only_student_gets_cheap_then_strong(monkeypatch):
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY",
              "AIPIPE_MODEL", "AIPIPE_STRONG_MODEL", "LLM_ORDER", "CUSTOM_LLM_BASE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AIPIPE_TOKEN", jwt({}))
    specs = [(s.name, s.tier, s.model) for s in build_providers()]
    assert ("aipipe", "cheap", "gpt-5.4-mini") in specs and ("aipipe-strong", "strong", "gpt-5.4") in specs


def test_refused_key_is_skipped_then_retried(monkeypatch):
    calls = []

    def handler(req):
        key = req.headers["authorization"].split()[-1]
        calls.append(key)
        if key == "dead":
            return httpx.Response(401, json={"message": "Bearer token is invalid"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        chain = LLMChain([ProviderSpec("aipipe", "https://a/v1", "dead", "m"),
                          ProviderSpec("openai", "https://b/v1", "good", "m")], http=http)
        msg = [{"role": "user", "content": "x"}]
        assert (await chain.chat(msg)).text == "hi" and calls == ["dead", "good"]
        assert "key refused: 401" in chain.health()["aipipe"]["state"]
        calls.clear()
        assert (await chain.chat(msg)).text == "hi" and calls == ["good"]          # refused key skipped for 30 min
        chain.rejected["aipipe"] = (time.time() - 1, "old")
        calls.clear()
        await chain.chat(msg)
        assert calls[0] == "dead"                                                  # tried again after the cooldown
        await http.aclose()
    run(go())


def test_all_keys_refused_still_tries_them():
    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
        chain = LLMChain([ProviderSpec("aipipe", "https://a/v1", "dead", "m")], http=http)
        chain.rejected["aipipe"] = (time.time() + 999, "401")
        assert [s.name for s in chain.ordered()] == ["aipipe"]                     # never an empty provider list
        await http.aclose()
    run(go())


def test_used_up_budget_falls_through_at_once_and_is_remembered():
    """AIPipe's weekly budget runs out at night: the next provider answers straight away (no slow retries),
    and AIPipe is not asked again on every task for the next hour."""
    calls = []

    def handler(req):
        key = req.headers["authorization"].split()[-1]
        calls.append(key)
        if key == "pipe":
            return httpx.Response(429, json={"message": "Usage $2.01 / $2.00 in 7 days exceeded"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        chain = LLMChain([ProviderSpec("aipipe", "https://a/v1", "pipe", "m"),
                          ProviderSpec("openai", "https://b/v1", "key", "m")], http=http)
        msg = [{"role": "user", "content": "x"}]
        t0 = time.monotonic()
        assert (await chain.chat(msg)).provider == "openai" and calls == ["pipe", "key"]
        assert time.monotonic() - t0 < 1.0                                    # no backoff retries on a used-up budget
        assert "budget/quota used up" in chain.health()["aipipe"]["state"]
        calls.clear()
        await chain.chat(msg)
        assert calls == ["key"]
        await http.aclose()
    run(go())


def test_plain_rate_limit_is_still_retried():
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        if n["c"] == 1:
            return httpx.Response(429, json={"message": "slow down"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        chain = LLMChain([ProviderSpec("aipipe", "https://a/v1", "pipe", "m")], http=http)
        assert (await chain.chat([{"role": "user", "content": "x"}])).provider == "aipipe"
        await http.aclose()
    run(go())


def test_describe_says_used_up():
    from tdsagent.llm.aipipe import describe
    assert "used up: your other AI keys answer" in describe({"ok": True, "cost": 2.1, "limit": 2.0, "days": 7})
