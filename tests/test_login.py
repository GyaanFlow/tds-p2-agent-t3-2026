"""Login robustness (fake Telegram client, nothing real is contacted): a console that drops mid-login leaves no
half-made session; PC login produces a session string; a not-logged-in session waits instead of crash-looping."""
from tests.test_all import run
import io
import os
import sys
import types

import pytest

import telethon.sync
from tdsagent.userbot import gateway


class FakeClient:
    behaviour = "ok"                     # ok | eof

    def __init__(self, session, api_id, api_hash):
        self.session = session
        if isinstance(session, str):     # Telethon creates the file as soon as the client exists
            open(session + ".session", "w").close()
        else:
            session.save = lambda: "FAKE-SESSION-STRING"

    def start(self, phone, code_callback, password):
        phone()
        code_callback()

    def get_me(self):
        return types.SimpleNamespace(first_name="Student")

    def disconnect(self):
        pass


def cfg(tmp_path):
    return types.SimpleNamespace(tg_session=str(tmp_path / "secrets" / "tg"), tg_api_id=1, tg_api_hash="h" * 32)


def test_file_login_success_moves_session_into_place(tmp_path, monkeypatch):
    monkeypatch.setattr(telethon.sync, "TelegramClient", FakeClient)
    monkeypatch.setattr(sys, "stdin", io.StringIO("+910000000000\n12345\n"))
    c = cfg(tmp_path)
    gateway.login(c)
    assert os.path.exists(c.tg_session + ".session")
    assert not os.path.exists(c.tg_session + ".login-tmp.session")


def test_dropped_console_leaves_no_session(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(telethon.sync, "TelegramClient", FakeClient)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))              # console closed: EOF at the phone prompt
    c = cfg(tmp_path)
    with pytest.raises(SystemExit) as e:
        gateway.login(c)
    assert "cannot take typed input" in str(e.value) and "login --string" in str(e.value)
    assert not os.path.exists(c.tg_session + ".session")             # the old bug: an empty file started a crash loop
    assert not os.path.exists(c.tg_session + ".login-tmp.session")


def test_string_login_copies_and_never_writes_a_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(telethon.sync, "TelegramClient", FakeClient)
    monkeypatch.setattr(sys, "stdin", io.StringIO("+910000000000\n12345\n"))
    copied = {}
    monkeypatch.setattr(gateway, "_to_clipboard", lambda t: copied.setdefault("t", t) is not None)
    c = cfg(tmp_path)
    gateway.login(c, as_string=True)
    out = capsys.readouterr().out
    assert copied["t"] == "FAKE-SESSION-STRING" and "FAKE-SESSION-STRING" not in out
    assert "TG_SESSION_STRING" in out and not os.path.exists(c.tg_session + ".session")


def test_not_logged_in_waits_instead_of_crashing(monkeypatch):
    from tdsagent.userbot import __main__ as m
    calls = {"run": 0}

    async def fake_run(cfg, db, agent, web=None):
        calls["run"] += 1
        if calls["run"] < 3:
            raise gateway.NotLoggedIn("no Telegram login yet")
        raise RuntimeError("network blip")                         # any other error: logged, retried, never a crash

    async def no_sleep(s):
        return None

    monkeypatch.setattr(m.gateway, "run", fake_run)
    c = types.SimpleNamespace(port=0)
    assert run(m.supervise(c, None, None, delay=0, sleep=no_sleep, max_rounds=4)) == 1
    assert calls["run"] == 4                                       # kept trying: no exit, no crash loop


def test_runtime_auth_key_duplicated_becomes_not_logged_in(tmp_path, monkeypatch):
    """The live failure: the login was killed WHILE running (two deploys at once). It must become a clean
    NotLoggedIn (supervisor waits, status page says so), and the client must be disconnected."""
    from telethon import errors
    from tdsagent.agent import Agent
    from tdsagent.db import DB
    from tests.test_all import ScriptedLLM, cfg as mkcfg
    state = {"disconnected": False}

    class Client:
        async def run_until_disconnected(self):
            raise errors.AuthKeyDuplicatedError(request=None)
        async def disconnect(self):
            state["disconnected"] = True
        def is_connected(self):
            return False

    class FakeGateway:
        def __init__(self, c):
            self.client = Client()
        async def start(self):
            pass
        async def common_groups(self):
            return []
        def wire(self, engine):
            pass
        async def notify(self, text):
            pass
        async def discovery_loop(self, engine):
            pass
        async def sweep_loop(self, engine):
            pass

    monkeypatch.setattr(gateway, "TelethonGateway", FakeGateway)
    c = mkcfg(tg_session=str(tmp_path / "s" / "tg"), port=0)
    try:
        run(gateway.run(c, DB(str(tmp_path / "d.db")), Agent(c, ScriptedLLM([]))))
        raise AssertionError("expected NotLoggedIn")
    except gateway.NotLoggedIn as e:
        assert "two places at once" in str(e) and "NEW session string" in str(e)
    assert state["disconnected"]
    lock = gateway._lock(c.tg_session + ".lock")                    # the lock was released
    lock.close()


def test_waiting_page_and_startup_delay(monkeypatch):
    from fastapi.testclient import TestClient
    from tdsagent.userbot import __main__ as m
    from tdsagent.userbot.web import Switch, create_waiting_app
    state = {"telegram": "login needed"}
    c = TestClient(Switch(create_waiting_app(state)))
    h = c.get("/healthz")
    assert h.status_code == 200 and h.json()["telegram"] == "login needed"
    assert "TG_SESSION_STRING" in c.get("/").text and c.get("/api/status").status_code == 404
    for k in ("START_DELAY", "RAILWAY_DEPLOYMENT_ID", "RAILWAY_ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    assert m.startup_delay() == 0
    monkeypatch.setenv("RAILWAY_DEPLOYMENT_ID", "x")
    assert m.startup_delay() == 25
    monkeypatch.setenv("START_DELAY", "5")
    assert m.startup_delay() == 5


def test_broken_session_string_is_a_clear_not_logged_in(tmp_path):
    c = cfg(tmp_path)
    c.tg_session_string = "1abc"                                  # only part of the string was pasted
    try:
        gateway.TelethonGateway(c)
        raise AssertionError("expected NotLoggedIn")
    except gateway.NotLoggedIn as e:
        assert "not a valid session string" in str(e)


def test_refused_login_is_not_logged_in(tmp_path, monkeypatch):
    from telethon import errors
    gw = gateway.TelethonGateway(cfg(tmp_path))

    class Client:
        async def connect(self):
            raise errors.AuthKeyDuplicatedError(request=None)
        async def disconnect(self):
            pass
    gw.client = Client()
    try:
        run(gw.start())
        raise AssertionError("expected NotLoggedIn")
    except gateway.NotLoggedIn as e:
        assert "two places at once" in str(e) and "NEW session string" in str(e)
