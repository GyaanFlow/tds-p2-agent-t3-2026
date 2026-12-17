"""Userbot status page: public health only, token-gated data and actions, no leaks, optional (no PORT = no server)."""
import asyncio

from fastapi.testclient import TestClient

from tdsagent.userbot import gateway
from tdsagent.userbot.web import Guard, create_status_app
from tests.test_all import run
from tests.test_userbot import engine

TOKEN = "t" * 20 + "SECRETTOKENxyz123"           # 37 chars, fake
HOST = "agent.example.up.railway.app"


def client(tmp_path, token=TOKEN, **kw):
    eng, gw, db = engine(tmp_path, **kw)
    run(db.p2_put("slug:demo-1", title="Demo task", sub="general", status="submitted", answer="42",
                  text="FULL QUESTION TEXT with sk-ant-" + "x" * 30))
    app = create_status_app(eng, eng.cfg, token=token, connected=lambda: True)
    return TestClient(app, base_url=f"https://{HOST}"), eng, gw, db


def test_healthz_is_public_and_minimal(tmp_path):
    c, *_ = client(tmp_path)
    r = c.get("/healthz")
    assert r.status_code == 200 and set(r.json()) == {"ok", "telegram", "uptime_s"}
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'none'" in r.headers["content-security-policy"]


def test_protected_routes_need_the_token(tmp_path):
    c, *_ = client(tmp_path)
    assert c.get("/api/status").status_code == 401
    assert c.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    body = r.text
    assert r.json()["recent"][0]["answer"] == "42"
    assert TOKEN not in body and "FULL QUESTION TEXT" not in body and "sk-ant-" not in body


def test_no_token_means_only_healthz(tmp_path):
    c, *_ = client(tmp_path, token="")
    assert c.get("/healthz").status_code == 200
    assert c.get("/api/status", headers={"Authorization": "Bearer anything"}).status_code == 404
    assert c.post("/api/selftest").status_code == 404
    c2, *_ = client(tmp_path / "b", token="short-token")           # under 24 chars: treated as no token
    assert c2.get("/api/status", headers={"Authorization": "Bearer short-token"}).status_code == 404


def test_browser_login_cookie_and_csrf(tmp_path):
    c, eng, gw, db = client(tmp_path)
    same = {"Origin": f"https://{HOST}"}
    assert c.post("/login", data={"token": TOKEN}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/login", data={"token": TOKEN}, headers={"Origin": "null"}).status_code == 403
    # regression: "no-referrer" made real browsers send Origin: null on our own forms -> every sign-in was a 403
    assert c.get("/").headers["referrer-policy"] == "same-origin"
    r = c.post("/login", data={"token": TOKEN}, headers=same, follow_redirects=False)
    assert r.status_code == 303 and TOKEN not in r.headers.get("set-cookie", "")
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    page = c.get("/")
    assert "Recent tasks" in page.text and "Demo task" in page.text
    assert c.post("/api/pause", headers={"Origin": "https://evil.example"}).status_code == 403   # CSRF refused
    assert c.post("/api/pause", headers=same, follow_redirects=False).status_code == 303
    assert run(db.get_flag("paused")) == 1
    c.post("/logout", headers=same)
    assert "Sign in" in c.get("/").text


def test_actions_with_bearer(tmp_path):
    c, eng, gw, db = client(tmp_path)
    h = {"Authorization": f"Bearer {TOKEN}"}
    r = c.post("/api/selftest", headers=h)
    assert r.status_code == 200 and gw.sent[-1] == ("/test_agent", None)
    assert c.post("/api/sweep", headers=h).json()["ok"]
    assert c.post("/api/resume", headers=h).json()["message"] == "Resumed."


def test_bruteforce_is_rate_limited(tmp_path):
    c, *_ = client(tmp_path)
    for _ in range(5):
        c.get("/api/status", headers={"Authorization": "Bearer nope", "X-Real-IP": "1.2.3.4"})
    blocked = c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}", "X-Real-IP": "1.2.3.4"})
    assert blocked.status_code == 429                                   # even the right token waits
    ok = c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}", "X-Real-IP": "5.6.7.8"})
    assert ok.status_code == 200


def test_guard_window_and_global_cap():
    t = [0.0]
    g = Guard(per_client=5, total=30, window=600, clock=lambda: t[0])
    for i in range(30):
        g.fail(f"ip{i}")
    assert g.blocked("someone-new")                                     # global cap stops spoofed-IP floods
    t[0] = 601
    assert not g.blocked("someone-new")


def test_no_port_means_no_server(tmp_path):
    eng, gw, db = engine(tmp_path)
    eng.cfg.port = 0
    task, note = gateway._start_web(eng.cfg, eng, gw)
    assert task is None and "status page off" in note


def test_port_without_token_serves_only_health(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path)
        eng.cfg.port, eng.cfg.status_token, eng.cfg.public_base_url = 18765, "", "https://x.up.railway.app"
        gw.client = type("C", (), {"is_connected": staticmethod(lambda: True)})()
        task, note = gateway._start_web(eng.cfg, eng, gw)
        assert "https://x.up.railway.app/healthz" in note and "Set STATUS_TOKEN" in note
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    run(go())
