"""Regression tests for bugs found by the bug hunt (each failed before its fix)."""
import asyncio
import logging

import httpx

from tdsagent.agent import Agent
from tdsagent.config import ProviderSpec
from tdsagent.llm.client import LLMChain
from tdsagent.security import install_log_redaction
from tdsagent.userbot.engine import Incoming
from tests.test_all import ScriptedLLM, cfg, mk, msg, run
from tests.test_userbot import AWAKE, engine


def test_llm_bad_json_body_falls_through_and_never_wedges_breaker():
    def h(req):
        if "bad" in str(req.url):
            return httpx.Response(200, text="<html>gateway error</html>")
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})
    async def go():
        import tdsagent.llm.client as c
        c.backoff_delay = lambda *a, **k: 0
        ch = LLMChain([ProviderSpec("a", "http://bad", "k", "m"), ProviderSpec("b", "http://good", "k", "m")],
                      httpx.AsyncClient(transport=httpx.MockTransport(h)))
        assert (await ch.chat([{"role": "user", "content": "x"}])).provider == "b"
        # breaker half-open probe that dies on a malformed body must not leave it stuck forever
        br = ch.breakers["a"]
        br.state, br.opened_at = "open", -1e9
        await ch.chat([{"role": "user", "content": "x"}])
        assert br._probing is False
    run(go())


def test_personal_mode_creates_no_rows_for_strangers(tmp_path):
    async def go():
        bot, tg, db, _ = mk(tmp_path, mode="personal")
        for uid in (101, 102, 103):
            await bot.handle_update(msg(uid, "/start"))
        assert await db.get_user(101) is None and not tg.sent
    run(go())


def test_concurrent_duplicate_task_delivery_submits_once(tmp_path):
    async def go():
        from tdsagent.userbot.classify import parse_deadline
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM([]), now=parse_deadline(AWAKE) - 3000)
        m = Incoming(100, 55, AWAKE)
        await asyncio.gather(*[eng.on_message(m) for _ in range(5)])
        assert len(gw.sent) == 1
    run(go())


def test_final_answer_takes_only_the_answer_line():
    async def go():
        r = await Agent(cfg(adaptive=False), ScriptedLLM(["FINAL ANSWER: 42\nHope this helps! Roses are red", "OK"])).solve("q")
        assert r.answer == "42"
        r = await Agent(cfg(adaptive=False), ScriptedLLM(['FINAL ANSWER: {"a": [1,\n 2]}\nthanks', "OK"])).solve("q")
        assert r.answer == '{"a": [1,\n 2]}'
    run(go())


def test_logs_never_contain_bot_token():
    import io
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    root = logging.getLogger()
    root.addHandler(h)
    logging.getLogger("httpx").setLevel(logging.INFO)
    install_log_redaction()
    assert logging.getLogger("httpx").level >= logging.WARNING
    try:
        logging.getLogger("anything").warning("POST https://api.telegram.org/bot123456:%s/getUpdates", "A" * 35)
        logging.getLogger("x").error("key sk-%s here", "b" * 30)
    finally:
        root.removeHandler(h)
    out = buf.getvalue()
    assert "123456:" + "A" * 35 not in out and "sk-" + "b" * 30 not in out and "REDACTED" in out


def test_startup_survives_transient_telegram_failure(tmp_path):
    from fastapi.testclient import TestClient
    from tdsagent.app import create_app
    from tdsagent.telegram import TelegramError
    import tdsagent.app as appmod
    bot, *_ = mk(tmp_path)
    async def boom():
        raise TelegramError("deleteWebhook: network error ConnectError")
    bot.tg.delete_webhook = boom
    async def _ac(): pass
    bot.tg.aclose = _ac
    async def noop(b, stop):
        await asyncio.sleep(0)
    appmod.poll_loop = noop
    c = cfg()
    app = create_app(c)
    # inject our bot through the factory path
    import tdsagent.app as m2
    orig = (m2.Bot, m2.Telegram, m2.build_agent)
    try:
        m2.Telegram = lambda t: bot.tg
        m2.build_agent = lambda cf: (cf, bot.db, bot.agent)
        m2.Bot = lambda *a: bot
        with TestClient(app) as cl:
            assert cl.get("/healthz").status_code == 200
    finally:
        m2.Bot, m2.Telegram, m2.build_agent = orig


def test_end_to_end_real_http_llm_real_sandbox_real_loop(tmp_path):
    """No fakes inside the agent: a local OpenAI-compatible HTTP server, real LLMChain, real subprocess sandbox."""
    import json, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    replies = ["PLAN: sum 1..100.\n```python\nprint(sum(range(1, 101)))\n```",
               "Output was 5050.\nFINAL ANSWER: 5050\nthanks!", "OK"]
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body["messages"][-1]["content"])
            out = json.dumps({"choices": [{"message": {"content": replies[min(len(seen) - 1, 2)]}}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    async def go():
        spec = ProviderSpec("local", f"http://127.0.0.1:{srv.server_port}/v1", "k-local-123456", "m")
        c = cfg(adaptive=False)
        r = await Agent(c, LLMChain([spec])).solve("Sum of 1..100? integer")
        assert r.answer == "5050" and r.ok and r.steps == 2
        assert "5050" in seen[1] and "<observation>" in seen[1]          # real code ran, real output fed back
    try:
        run(go())
    finally:
        srv.shutdown()
