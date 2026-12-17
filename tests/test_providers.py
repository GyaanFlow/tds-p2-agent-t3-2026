"""GPT / Claude / AIPipe providers, cheap-first tiers with strong escalation, user key detection,
GitHub Pages deploy action. Claude goes through the real `anthropic` SDK over a mock transport."""
import json

import httpx
import httpx2
import pytest

import tdsagent.llm.client as client_mod
from tdsagent.agent import Agent, Result
from tdsagent.bot import user_spec
from tdsagent.config import ProviderSpec, build_providers
from tdsagent.db import DB
from tdsagent.githubgw import GitHubGateway
from tdsagent.llm import LLMChain
from tdsagent.llm.anthropic_adapter import ClaudeAdapter, convert
from tdsagent.llm.client import _limits
from tdsagent.security import find_secrets
from tests.test_all import cfg, run

PROVIDER_ENV = ["AIPIPE_TOKEN", "AIPIPE_MODEL", "AIPIPE_STRONG_MODEL", "AIPIPE_OPENROUTER_MODEL",
                "AIPIPE_OPENROUTER_STRONG_MODEL", "OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_STRONG_MODEL",
                "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_STRONG_MODEL", "OPENROUTER_API_KEY",
                "GEMINI_API_KEY", "GROQ_API_KEY", "CUSTOM_LLM_BASE", "CUSTOM_LLM_KEY", "LLM_ORDER", "LLM_ROUTING",
                "ANTHROPIC_EFFORT", "ANTHROPIC_FALLBACK", "ANTHROPIC_MIN_TOKENS"]


@pytest.fixture
def env(monkeypatch):
    for k in PROVIDER_ENV:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


# ---- configuration ---------------------------------------------------------------------------

def test_gpt_claude_aipipe_with_cheap_and_strong_tiers(env):
    env.setenv("AIPIPE_TOKEN", "eyJ-aipipe")
    env.setenv("AIPIPE_OPENROUTER_MODEL", "anthropic/claude-haiku")
    env.setenv("OPENAI_API_KEY", "sk-proj-a,sk-proj-b")         # two keys = rotation pool
    env.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    specs = {s.name: s for s in build_providers()}
    assert set(specs) == {"aipipe", "aipipe-strong", "aipipe-or", "openai", "openai#2", "openai-strong", "openai-strong#2",
                          "claude", "claude-strong"}
    assert specs["aipipe-or"].base_url == "https://aipipe.org/openrouter/v1"
    assert specs["claude"].kind == specs["claude-strong"].kind == "anthropic"
    assert (specs["claude"].model, specs["claude-strong"].model) == ("claude-haiku-5-5", "claude-opus-5-5")
    assert specs["claude"].tier == "cheap" and specs["claude-strong"].tier == "strong"
    assert specs["openai#2"].api_key == "sk-proj-b" and specs["openai#2"].tier == "cheap"
    assert specs["openai"].base_url == "https://api.openai.com/v1" and specs["openai"].kind == "openai"


def test_llm_order_and_disabled_strong_model(env):
    env.setenv("OPENAI_API_KEY", "sk-a")
    env.setenv("ANTHROPIC_API_KEY", "sk-ant-b")
    env.setenv("OPENAI_STRONG_MODEL", "")                        # empty = no strong model for this provider
    env.setenv("LLM_ORDER", "claude,openai")
    names = [s.name for s in build_providers()]
    assert names == ["claude", "claude-strong", "openai"]


def test_chain_orders_cheap_first_and_strong_first():
    specs = [ProviderSpec("a-strong", "u", "k", "m", tier="strong"), ProviderSpec("a", "u", "k", "m"),
             ProviderSpec("b", "u", "k", "m")]
    ch = LLMChain(specs)
    assert [s.name for s in ch.ordered("cheap")] == ["a", "b", "a-strong"]   # strong only as last resort
    assert [s.name for s in ch.ordered("strong")] == ["a-strong", "a", "b"]
    assert ch.has_strong and not LLMChain(specs[1:]).has_strong


def test_reasoning_models_get_max_completion_tokens():
    assert _limits(ProviderSpec("o", "u", "k", "gpt-5-mini"), 2000, 0.2) == {"max_completion_tokens": 8000}
    assert _limits(ProviderSpec("o", "u", "k", "openai/o4-mini"), 2000, 0.2) == {"max_completion_tokens": 8000}
    assert _limits(ProviderSpec("o", "u", "k", "gpt-4.1-mini"), 2000, 0.2) == {"max_tokens": 2000, "temperature": 0.2}


def test_user_key_shape_picks_provider():
    servers = [ProviderSpec("claude", "https://api.anthropic.com", "k", "claude-haiku-5-5", "anthropic")]
    assert user_spec("sk-ant-api03-zzz", servers).kind == "anthropic"
    o = user_spec("sk-proj-zzz", servers)
    assert o.kind == "openai" and o.base_url == "https://api.openai.com/v1"
    a = user_spec("eyJhbGciOi.x.y", servers)
    assert a.base_url.startswith("https://aipipe.org") and a.kind == "openai"


def test_fine_grained_github_token_is_redacted():
    assert find_secrets("token github_pat_" + "A1b2" * 10)


# ---- Claude message translation -----------------------------------------------------------------

def test_convert_system_images_and_trailing_assistant():
    msgs = [{"role": "system", "content": "SYS"},
            {"role": "user", "content": [{"type": "text", "text": "look"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
                                         {"type": "image_url", "image_url": {"url": "https://x.org/a.jpg"}},
                                         {"type": "image_url", "image_url": {"url": "data:image/tiff;base64,QUJD"}}]},
            {"role": "assistant", "content": "thinking out loud"}]
    system, out = convert(msgs)
    assert system == "SYS"
    blocks = out[0]["content"]
    assert blocks[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    assert blocks[2] == {"type": "image", "source": {"type": "url", "url": "https://x.org/a.jpg"}}
    assert blocks[3]["type"] == "text" and "tiff" in blocks[3]["text"]
    assert out[-1]["role"] == "user"                              # no assistant prefill sent


# ---- Claude over the real SDK --------------------------------------------------------------------

def _claude(handler):
    ad = ClaudeAdapter()
    import anthropic
    ad._clients[("sk-ant-test", "https://api.anthropic.com")] = anthropic.AsyncAnthropic(
        api_key="sk-ant-test", max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    return ad


def _msg(text="42", stop="end_turn", **extra):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "m",
            "content": [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": text}],
            "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}, **extra}


def test_claude_request_shape_and_fallback(env):
    seen = []

    def h(req):
        seen.append((req, json.loads(req.content)))
        return httpx2.Response(200, json=_msg())
    ad = _claude(h)
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "q"}]
    st, text, _ = run(ad.send("sk-ant-test", "https://api.anthropic.com", "claude-opus-5-5", msgs, 2000))
    assert (st, text) == (200, "42")                              # thinking block skipped
    req, body = seen[0]
    assert req.url.path == "/v1/messages"
    assert "sk-ant-test" in (req.headers.get("x-api-key", "") + req.headers.get("authorization", ""))
    assert "anthropic-version" in req.headers and "server-side-fallback" in req.headers.get("anthropic-beta", "")
    assert body["system"] == "SYS" and body["fallbacks"] == "default"
    assert body["max_tokens"] == 16000 and "temperature" not in body
    assert body["output_config"] == {"effort": "medium"}
    run(ad.send("sk-ant-test", "https://api.anthropic.com", "claude-haiku-5-5", msgs, 2000))
    assert "fallbacks" not in seen[1][1] and "anthropic-beta" not in seen[1][0].headers   # haiku: plain endpoint


def test_claude_errors_map_to_chain_statuses(env):
    codes = iter([429, 529, 401])

    def h(req):
        c = next(codes)
        return httpx2.Response(c, json={"type": "error", "error": {"type": "x", "message": f"e{c}"}})
    ad = _claude(h)
    args = ("sk-ant-test", "https://api.anthropic.com", "claude-haiku-5-5", [{"role": "user", "content": "q"}], 100)
    assert run(ad.send(*args))[0] == 429
    assert run(ad.send(*args))[0] == 529
    assert run(ad.send(*args))[0] == 401

    ad2 = _claude(lambda req: httpx2.Response(200, json=_msg("", stop="refusal", stop_details={"type": "refusal", "category": "cyber"})))
    st, text, detail = run(ad2.send(*args))
    assert st == 422 and text is None and "cyber" in detail


def test_claude_overloaded_falls_through_to_gpt(env, monkeypatch):
    monkeypatch.setattr(client_mod, "backoff_delay", lambda *a, **k: 0)
    ad = _claude(lambda req: httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}))
    gpt = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "from gpt"}}]})))
    ch = LLMChain([ProviderSpec("claude", "https://api.anthropic.com", "sk-ant-test", "claude-haiku-5-5", "anthropic"),
                   ProviderSpec("openai", "https://api.openai.com/v1", "sk-x", "gpt-4.1-mini")], gpt)
    ch._claude = ad
    rep = run(ch.chat([{"role": "user", "content": "q"}]))
    assert rep.provider == "openai" and rep.text == "from gpt"


# ---- cheap-first answer, strong-model escalation ----------------------------------------------

def _agent_with(strong_answer):
    class L:
        specs, available, has_strong = [], True, True
    a = Agent(cfg(), L())
    tiers = []

    async def fake_batch(n, root, offset, deadline, progress, ctx):
        tiers.append(ctx["tier"])
        return [Result(strong_answer, "agent", provider="claude-strong", model="claude-opus-5-5", confidence=0.85)]
    a._batch = fake_batch
    return a, tiers


def test_strong_model_agreement_raises_confidence():
    a, tiers = _agent_with("5050")
    best = Result("5050", "agent", confidence=0.6)
    out = run(a._escalate_strong(best, "/tmp/x", 1e18, {"tier": "cheap"}, None))
    assert tiers == ["strong"] and out is best and out.confidence >= 0.9 and "agreed" in out.method


def test_strong_model_disagreement_wins():
    a, _ = _agent_with("5051")
    out = run(a._escalate_strong(Result("5050", "agent", confidence=0.6), "/tmp/x", 1e18, {"tier": "cheap"}, None))
    assert out.answer == "5051" and out.method == "agent+strong" and any("overrode" in n for n in out.notes)


# ---- GitHub Pages deploy -------------------------------------------------------------------------

def test_enable_pages_only_on_agent_repos(tmp_path):
    calls = []

    def h(req):
        calls.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        if req.url.path == "/user":
            return httpx.Response(200, json={"login": "Tester"})
        if req.method == "POST" and req.url.path == "/user/repos":
            return httpx.Response(201, json={})
        if req.method == "POST" and req.url.path == "/repos/Tester/site/pages":
            return httpx.Response(201, json={"html_url": "https://tester.github.io/site/"})
        if req.method == "GET" and req.url.path == "/repos/Tester/site/pages":
            return httpx.Response(200, json={"status": "built", "html_url": "https://tester.github.io/site/"})
        return httpx.Response(404)

    async def go():
        gh = GitHubGateway("github_pat_x", DB(str(tmp_path / "g.db")), client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
        await gh.act({"action": "create_repo", "name": "site"})
        out = await gh.act({"action": "enable_pages", "repo": "site", "branch": "main", "path": "/"})
        assert "enabled: https://tester.github.io/site/" in out
        body = next(c[2] for c in calls if c[1].endswith("/pages") and c[0] == "POST")
        assert body == {"build_type": "legacy", "source": {"branch": "main", "path": "/"}}
        assert "status=built" in await gh.act({"action": "pages_status", "repo": "site"})
        assert "not created by the agent" in await gh.act({"action": "enable_pages", "repo": "Tester/mine"})
    run(go())
