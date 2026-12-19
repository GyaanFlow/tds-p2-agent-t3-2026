"""Round 5 (see RESEARCH.md): hard questions. Each test names the way the older agent went wrong."""
import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace as NS

import httpx
import pytest

from tdsagent.agent import Agent, Result, is_no_answer
from tdsagent.config import ProviderSpec
from tdsagent.llm.client import AllProvidersFailed, LLMChain, Reply, effort_for, search_text
from tdsagent.profile import PROFILE_CODE
from tdsagent.sandbox import ExecResult, run_python
from tdsagent.userbot.classify import parse_deadline
from tdsagent.userbot.engine import Incoming
from tdsagent.userbot.gateway import TelethonGateway, _with_links

from .test_all import ScriptedLLM, cfg, run
from .test_autonomy import GENERAL
from .test_userbot import engine

KEY = "slug:rows-abc123"
T0 = parse_deadline(GENERAL) - 7200


def oai(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def chain(handler, *specs):
    return LLMChain(list(specs), httpx.AsyncClient(transport=httpx.MockTransport(handler)))


MINI = ProviderSpec("openai", "https://api.openai.com/v1", "k-1", "gpt-5.4-mini")
BIG = ProviderSpec("openai-strong", "https://api.openai.com/v1", "k-1", "gpt-5.5", tier="strong")


class Tiered:
    """Different scripted replies for the cheap and the strong model."""
    available, has_strong, specs = True, True, []

    def __init__(self, cheap, strong):
        self.r, self.calls = {"cheap": list(cheap), "strong": list(strong)}, []

    async def chat(self, messages, *, tier="cheap", **kw):
        self.calls.append((tier, messages))
        return Reply(self.r[tier].pop(0), tier, tier)


async def prints(code, wd, **kw):
    return ExecResult(code.split("#")[-1].strip() + "\n", "", 0, False, "process")


# ---- models think ---------------------------------------------------------------------------------
def test_gpt5_models_are_told_to_think(monkeypatch):
    for k in ("LLM_EFFORT", "LLM_STRONG_EFFORT"):
        monkeypatch.delenv(k, raising=False)
    seen = []

    def h(req):
        seen.append(json.loads(req.content)); return oai("hi")
    ch = chain(h, MINI, BIG)
    run(ch.chat([{"role": "user", "content": "q"}]))
    run(ch.chat([{"role": "user", "content": "q"}], tier="strong"))
    run(ch.chat([{"role": "user", "content": "q"}], max_tokens=300))
    assert [(s["model"], s["reasoning_effort"]) for s in seen] == [
        ("gpt-5.4-mini", "medium"), ("gpt-5.5", "high"), ("gpt-5.4-mini", "low")]
    assert seen[1]["max_completion_tokens"] >= 25000


def test_effort_setting_is_forgiving(monkeypatch):
    monkeypatch.setenv("LLM_EFFORT", "default"); assert effort_for("cheap", 2000) == ""
    monkeypatch.setenv("LLM_EFFORT", "lots"); assert effort_for("cheap", 2000) == "medium"


def test_model_without_reasoning_setting_still_answers_and_is_remembered():
    seen = []

    def h(req):
        b = json.loads(req.content); seen.append("reasoning_effort" in b)
        return httpx.Response(400, json={"error": "Unsupported parameter: reasoning_effort"}) if seen[-1] else oai("ok")
    ch = chain(h, MINI)
    assert run(ch.chat([{"role": "user", "content": "q"}])).text == "ok"
    assert run(ch.chat([{"role": "user", "content": "q"}])).text == "ok"
    assert seen == [True, False, False]


def test_a_call_never_runs_past_the_deadline():
    waits = []

    def h(req):
        waits.append(req.extensions["timeout"]["read"]); raise httpx.ReadTimeout("slow")
    with pytest.raises(AllProvidersFailed):
        run(chain(h, MINI).chat([{"role": "user", "content": "q"}], deadline=time.monotonic() + 6))
    assert all(w <= 6.1 for w in waits) and waits


# ---- web search -------------------------------------------------------------------------------------
RESP = {"output": [{"type": "web_search_call"}, {"type": "message", "content": [
    {"type": "output_text", "text": "Found 42.", "annotations": [{"type": "url_citation", "url": "https://a.example/x"}]}]}]}


def test_search_uses_the_responses_api_and_falls_back():
    urls = []

    def h(req):
        urls.append(str(req.url)); body = json.loads(req.content)
        assert body["tools"][0]["type"] == "web_search"
        return httpx.Response(500, text="no") if "aipipe" in str(req.url) else httpx.Response(200, json=RESP)
    ch = chain(h, ProviderSpec("aipipe", "https://aipipe.org/openai/v1", "k-2", "gpt-5.4-mini"), MINI)
    assert ch.can_search and "Sources: https://a.example/x" in run(ch.web_search("x"))
    assert urls == ["https://aipipe.org/openai/v1/responses", "https://api.openai.com/v1/responses"]
    assert search_text({}) == ""


def test_search_is_off_without_a_provider_or_by_setting(monkeypatch):
    assert not chain(lambda r: oai(""), ProviderSpec("groq", "u", "k", "llama")).can_search
    monkeypatch.setenv("WEB_SEARCH", "0")
    assert not chain(lambda r: oai(""), MINI).can_search


def test_claude_search_collects_sources():
    from tdsagent.llm.anthropic_adapter import ClaudeAdapter
    ad, got = ClaudeAdapter(), {}

    async def create(**kw):
        got.update(kw)
        return NS(content=[NS(type="server_tool_use"), NS(type="text", text="It is 7.", citations=[NS(url="https://b.example")])])
    ad._client = lambda k, b: NS(messages=NS(create=create))
    assert run(ad.search("k", "", "claude-haiku-5-5", "q", 20)) == (200, "It is 7.\nSources: https://b.example", "")
    assert got["tools"][0]["name"] == "web_search"


def test_solver_searches_but_never_with_personal_data():
    class S(ScriptedLLM):
        can_search, asked = True, []

        async def web_search(self, q, deadline=None):
            self.asked.append(q); return "The value is 42. Sources: https://a.example"
    llm = S(["SEARCH: who is 99f0000000@ds.example.ac.in", "SEARCH: call 98765 43210", "SEARCH: value of x 2026-12-19", "FINAL ANSWER: 42", "OK"])
    r = run(Agent(cfg(adaptive=False), llm).solve("what is x?"))
    assert r.answer == "42" and llm.asked == ["value of x 2026-12-19"]
    assert "SEARCH:" in llm.seen[0][0]["content"] and "blocked" in llm.seen[1][-1]["content"]


# ---- two answers: evidence decides -------------------------------------------------------------------
CODE = "```python\n# {}\n```"


def solve2(cheap, strong):
    llm = Tiered(cheap, strong)
    return run(Agent(cfg(), llm, runner=prints).solve("how many rows?")), llm


def test_judge_can_keep_the_first_answer():
    r, llm = solve2([CODE.format(5), "FINAL ANSWER: 5", "DOUBT: hm"],
                    [CODE.format(6), "FINAL ANSWER: 6", "... BEST: 1", "... BEST: 2"])
    assert r.answer == "5" and r.method == "agent+judged" and r.confidence == 0.7
    judge = llm.calls[-1][1][1]["content"]
    assert "answer: 5" in judge and "answer: 6" in judge and "<solver2>" in judge


def test_judge_that_always_picks_a_position_is_not_believed():
    r, _ = solve2([CODE.format(5), "FINAL ANSWER: 5", "DOUBT: hm"],
                  [CODE.format(6), "FINAL ANSWER: 6", "BEST: 1", "BEST: 1"])
    assert r.answer == "6" and r.confidence <= 0.55          # a coin flip must not look like a sure answer


def test_cheap_model_giving_up_wakes_the_strong_one():
    r, llm = solve2(["FINAL ANSWER: UNKNOWN", "OK"], [CODE.format(9), "FINAL ANSWER: 9"])
    assert r.ok and r.answer == "9" and "strong" in r.method


def test_critic_cannot_replace_a_computed_value_but_may_fix_its_format():
    def go(critic):
        llm = ScriptedLLM([CODE.format("5050"), "FINAL ANSWER: 5050", critic])
        return run(Agent(cfg(adaptive=False), llm, runner=prints).solve("sum?"))
    r = go("FIX: 5151")
    assert r.answer == "5050" and r.confidence <= 0.5
    assert go("FIX: 5,050").answer == "5050"


def test_critic_sees_what_the_code_printed():
    llm = ScriptedLLM([CODE.format("5050"), "FINAL ANSWER: 5050", "OK"])
    run(Agent(cfg(adaptive=False), llm, runner=prints).solve("sum?"))
    assert "<tool_output>\n5050" in llm.seen[-1][1]["content"]


# ---- long work -------------------------------------------------------------------------------------------
def test_long_page_is_saved_whole(tmp_path):
    seen = {}

    async def fetcher(url):
        return "[HTTP 200]\n" + "x" * 9000 + "NEEDLE"

    async def runner(code, wd, **kw):
        seen["page"] = open(f"{wd}/page_1.txt", encoding="utf-8").read()
        return ExecResult("3\n", "", 0, False, "process")
    llm = ScriptedLLM(["FETCH: https://a.example/doc", CODE.format("read"), "FINAL ANSWER: 3", "OK"])
    run(Agent(cfg(adaptive=False), llm, runner=runner, fetcher=fetcher).solve("q"))
    assert seen["page"].endswith("NEEDLE") and "page_1.txt" in llm.seen[1][-1]["content"]


def test_slow_model_ends_in_an_answer_not_in_providers_down():
    class Slow(ScriptedLLM):
        async def chat(self, messages, *, deadline=None, **kw):
            if len(self.seen) == 1:
                self.seen.append(messages)
                await asyncio.sleep(max(0, deadline - time.monotonic()) + 0.01)
                raise AllProvidersFailed("deadline")
            return await super().chat(messages)
    r = run(Agent(cfg(adaptive=False), Slow([CODE.format(8), "FINAL ANSWER: 8", "OK"]), runner=prints).solve("q", budget=2))
    assert r.ok and r.answer == "8"


def test_profile_shows_docs_and_databases(tmp_path):
    (tmp_path / "manual.md").write_text("# Manual\nA 'late' row means delay > 3 days.", encoding="utf-8")
    c = sqlite3.connect(tmp_path / "shop.db"); c.execute("create table orders(id, amount)"); c.execute("insert into orders values(1,2)")
    c.commit(); c.close()
    out = run(run_python(PROFILE_CODE, str(tmp_path), isolation="process")).stdout
    assert "delay > 3 days" in out and "table orders, 1 rows, columns ['id', 'amount']" in out


# ---- in Telegram -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,no", [("UNKNOWN", 1), ("unknown - no data given", 1), ("", 1), ("0", 0), ("None", 0),
                                     ("I could not reach a verified answer in the time/step budget.", 1), ("unknown_7", 0)])
def test_is_no_answer(text, no):
    assert is_no_answer(text) == bool(no)


@pytest.mark.parametrize("replies,kw", [(["FINAL ANSWER: UNKNOWN"] * 9, {}), (["thinking..."] * 40, {"max_steps": 2})])
def test_no_answer_is_never_sent_or_drafted(tmp_path, replies, kw):
    async def go():
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM(replies), now=T0, autonomy="full", **kw)
        await eng.on_message(Incoming(100, 75, GENERAL))
        assert gw.sent == [] and not (await db.p2_get(KEY))["draft"]
    run(go())


def test_old_error_draft_is_not_sent(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=T0, autonomy="full")
        await db.p2_put(KEY, chat_id=100, msg_id=75, title="Rows", status="awaiting_owner", text=GENERAL,
                        draft="I could not reach a verified answer in the time/step budget.")
        assert "Not sent" in await eng.send_draft(KEY, by="agent")
        assert gw.sent == [] and not (await db.p2_get(KEY))["draft"]
    run(go())


def test_attached_file_reaches_the_solver(tmp_path):
    async def go():
        llm = ScriptedLLM([CODE.format("print(open('d.csv').read())"), "FINAL ANSWER: 2", "OK"])
        eng, gw, db = engine(tmp_path, llm=llm, now=T0, autonomy="full")
        asked = []

        async def files(mid, chat=None):
            asked.append((mid, chat)); return [("d.csv", b"a\n1\n2\n")], 0
        gw.files = files
        await eng.on_message(Incoming(100, 75, GENERAL))
        assert asked == [(75, None)] and "Attached files: d.csv" in llm.seen[0][1]["content"]
    run(go())


def test_unreadable_attachment_is_not_answered_confidently(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM(["FINAL ANSWER: 2", "OK"] * 9), now=T0, autonomy="full")

        async def files(mid, chat=None):
            return [], 1
        gw.files = files
        await eng.on_message(Incoming(100, 75, GENERAL))
        assert gw.sent == [] and (await db.p2_get(KEY))["status"] == "awaiting_owner"
    run(go())


def test_only_proven_methods_are_learned(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM([CODE.format("print(7)"), "FINAL ANSWER: 7", "OK"]), now=T0, autonomy="full")
        eng.agent.runner = prints
        await eng.on_message(Incoming(100, 75, GENERAL))
        assert gw.sent and not await db.search_lessons(GENERAL, 0, "tenant")
        await eng._on_verdict(KEY, "Rows", "good", "Correct", 3)
        hits = await db.search_lessons(GENERAL, 0, "tenant")
        assert len(hits) == 1 and "print(7)" in hits[0]["code"]
    run(go())


def msg(**kw):
    base = dict(id=75, chat_id=-5, raw_text="Use this file", buttons=None, out=False, sender_id=1, grouped_id=None, file=None,
                web_preview=None, sticker=None, get_entities_text=lambda: [])
    return NS(**{**base, **kw})


def test_hidden_links_are_read_but_people_are_not():
    m = msg(get_entities_text=lambda: [(NS(url="https://data.example/d.csv"), "this file"), (NS(url="tg://user?id=5"), "Someone"),
                                       (NS(), "bold")], buttons=[[NS(text="Docs", url="https://docs.example"), NS(text="Open x")]])
    t = _with_links(m)
    assert "- this file: https://data.example/d.csv" in t and "- Docs: https://docs.example" in t and "tg://" not in t
    assert _with_links(msg()) == "Use this file"


def test_gateway_downloads_only_the_bots_files():
    async def dl(file):
        return b"data"
    f = lambda name, size=4: NS(name=name, ext=".csv", size=size)
    log = [msg(id=75, grouped_id=9, file=f("../a.csv"), download_media=dl), msg(id=76, grouped_id=9, file=f("b.csv", 10**9), download_media=dl),
           msg(id=77, grouped_id=9, sender_id=2, file=f("other.csv"), download_media=dl)]
    gw = TelethonGateway.__new__(TelethonGateway)
    gw.bot = NS(id=1)

    async def read(peer, ids):
        return log if isinstance(ids, list) else next(m for m in log if m.id == ids)
    gw._read = read
    assert run(gw.files(75, -5)) == ([("a.csv", b"data")], 1)
    assert run(gw.files(77, -5)) == ([], 0)


def test_runs_that_all_disagree_are_compared():
    a = Agent(cfg(), Tiered([], ["BEST: 2", "BEST: 1"]))
    runs = [Result("5", "agent", confidence=0.5), Result("6", "agent", confidence=0.5)]
    r = run(a._settle("q", runs, runs[0], time.monotonic() + 99, None))
    assert r.answer == "6" and 0.65 <= r.confidence <= 0.7
