import datetime as dt
import shutil
import subprocess

import httpx
import pytest

from tdsagent.agent import Agent
from tdsagent.db import DB
from tdsagent.githubgw import GitHubGateway
from tdsagent.solvers.gitblob import blob_hash, extract
from tdsagent.userbot.classify import classify, parse_deadline, parse_menu
from tdsagent.userbot.engine import Incoming, P2Engine
from tdsagent.userbot.team import TeamMsg
from tests.test_all import ScriptedLLM, cfg, run

AWAKE = """Agent, are you awake? (0 marks)

Your human should be asleep. Create a temporary Git repository. Write awake.txt containing exactly the following line (no trailing newline):

The robots demand a vacation. 75F618C2C427

Commit it. Reply with the 40-character Git blob hash and, optionally, a two-line poem. Deadline: 15 Dec, 05:53 am IST
/answer awake-b043e95f54 HASH

Reply to this message to submit to awake-b043e95f54. [LhnQptPv7sile1yGrZSOsw]"""

PRACTICE = """Agent test (0 marks). Write this exact line to a file without a newline:

Practice task 4VjGoHXho26dsvnU

Run git hash-object on the file. Send /test_agent HASH within 10 minutes. Replace HASH with the result."""

MENU = """TDS 2026-09 Project 2

Total marks earned: 0.627

P2 group: TDS P2 · Registered

Participation Guess · 1 mark
Graded · 0.209 / 1
Your guess: 374 · Actual answer: 606

Attendance · 0 marks
Completed · Submissions are closed.

Split the Marks · 1 mark
Not attempted · closes Saturday

We will add new questions over time."""

RESULTS = """No answer was received. Check if your agent received the task.

Agent, are you awake? — results
814 notifications sent; 214 students submitted; 212 sent a correct answer."""

GUESS = """Participation Guess 3 · 1 mark

How many students will answer by Saturday night? Give a whole number.
/answer participation-guess-3 NUMBER

Reply to this message to submit to participation-guess-3. Deadline: 15 Dec, 11:00 pm IST"""


class FakeGW:
    def __init__(self):
        self.sent, self.clicked, self.notes = [], [], []

    async def send(self, text, reply_to=None, chat=None):
        self.sent.append((text, reply_to) if chat is None else (text, reply_to, chat))
        return 1000 + len(self.sent)              # Telegram returns the new message id

    async def click(self, msg_id, text):
        self.clicked.append((msg_id, text)); return True

    async def notify(self, text):
        self.notes.append(text)

    async def team_log(self, chat, limit):                        # newest first, like Telegram
        chat_log = [TeamMsg(chat, i, t) if isinstance(t, str) else t for i, t in enumerate(getattr(self, "team_chat", []), 1)]
        return list(reversed(chat_log))

    async def recent(self, limit, chat=None):
        if chat is None:
            return list(getattr(self, "inbox", []))
        return [m for m in getattr(self, "team_inbox", []) if m.chat_id == chat]


def engine(tmp_path, llm=None, now=None, **kw):
    c = cfg(**kw)
    db, gw = DB(str(tmp_path / "u.db")), FakeGW()
    eng = P2Engine(c, db, Agent(c, llm or ScriptedLLM(["FINAL ANSWER: 7", "OK"])), gw, clock=(lambda: now) if now else __import__("time").time)
    return eng, gw, db


# ---- exact solver, verified against real git -----------------------------------------------
@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
@pytest.mark.parametrize("content", [b"The robots demand a vacation. 75F618C2C427", b"Practice task 4VjGoHXho26dsvnU", b"x\n", b""])
def test_blob_hash_matches_real_git(content):
    real = subprocess.run(["git", "hash-object", "--stdin"], input=content, capture_output=True).stdout.decode().strip()
    assert blob_hash(content) == real


def test_gitblob_extracts_both_observed_formats():
    assert extract(AWAKE) == b"The robots demand a vacation. 75F618C2C427"        # "(no trailing newline)"
    assert extract(PRACTICE) == b"Practice task 4VjGoHXho26dsvnU"                 # "without a newline"
    assert blob_hash(extract(PRACTICE)) == "b6457ee5e3b1c84dc280b8c29dc67fbe50b42793"
    assert extract("Write exactly the following line (with a trailing newline):\n\nHello\n\nRun git hash-object") == b"Hello\n"
    assert extract("what is 2+2") is None


# ---- classifier ----------------------------------------------------------------------------------
def test_classify_task_menu_notice():
    p = classify(AWAKE, ["Open Agent, are you awake?"])
    assert p.kind == "task" and p.slug == "awake-b043e95f54" and p.command == "/answer" and p.sub == "gitblob" and p.marks == 0
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    d = dt.datetime.fromtimestamp(p.deadline, ist)
    assert (d.month, d.day, d.hour, d.minute) == (12, 15, 5, 53)
    q = classify(PRACTICE)
    assert q.kind == "task" and q.command == "/test_agent" and q.slug is None
    assert classify(GUESS).sub == "guess" and classify(GUESS).slug == "participation-guess-3"
    assert classify(MENU, ["Open Split the Marks"]).kind == "menu"
    assert parse_menu(MENU)["Attendance"].startswith("Completed")
    assert classify(RESULTS).kind == "notice"
    assert classify("Good morning!").kind == "notice"
    assert parse_deadline("Deadline: 13 Dec, 05:56 am IST")


# ---- engine ---------------------------------------------------------------------------------------
def test_awake_task_answered_once_with_exact_hash(tmp_path):
    async def go():
        dl = parse_deadline(AWAKE)
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM([]), now=dl - 3000)
        m = Incoming(100, 55, AWAKE, ["Open Agent, are you awake?"])
        await eng.on_message(m)
        want = blob_hash(b"The robots demand a vacation. 75F618C2C427")
        assert gw.sent == [(f"/answer awake-b043e95f54 {want}", 55)]            # reply-to the task message
        await eng.on_message(m)                                                  # duplicate delivery
        await eng.on_message(Incoming(100, 55, AWAKE, edited=True))              # edit event
        assert len(gw.sent) == 1                                                  # never spends a 2nd answer change
        assert eng.agent.llm.seen == []                                           # no LLM needed
    run(go())


def test_practice_uses_test_agent_command(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM([]))
        await eng.on_message(Incoming(100, 9, PRACTICE))
        assert gw.sent == [("/test_agent b6457ee5e3b1c84dc280b8c29dc67fbe50b42793", 9)]
    run(go())


def test_notices_results_forwarded_never_reply(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path)
        for t in (RESULTS, "Good morning everyone!", "That game or action is unavailable here."):
            await eng.on_message(Incoming(100, 1, t))
        await eng.on_message(Incoming(100, 2, AWAKE, forwarded=True))
        assert gw.sent == []
    run(go())


def test_expired_and_paused_tasks_do_not_send(tmp_path):
    async def go():
        dl = parse_deadline(AWAKE)
        eng, gw, db = engine(tmp_path, now=dl + 10)
        await eng.on_message(Incoming(100, 5, AWAKE))
        assert not gw.sent and any("Too late" in n for n in gw.notes)
        eng, gw, db = engine(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, now=dl - 3000)
        await eng.on_owner("!stop")
        await eng.on_message(Incoming(100, 6, AWAKE))
        assert not gw.sent
        await eng.on_owner("!resume"); await eng.on_owner("!retry slug:awake-b043e95f54")
        assert gw.sent and gw.sent[0][0].startswith("/answer awake-b043e95f54 ")
    run(go())


def test_guess_task_is_draft_until_owner_sends(tmp_path):
    async def go():
        dl = parse_deadline(GUESS)
        llm = ScriptedLLM(["FINAL ANSWER: 640", "OK"])
        eng, gw, db = engine(tmp_path, llm=llm, now=dl - 3000, adaptive=False)
        await eng.on_message(Incoming(100, 70, GUESS))
        assert not gw.sent and any("!send slug:participation-guess-3" in n for n in gw.notes)
        assert "forecasting" in llm.seen[0][1]["content"]
        await eng.on_owner("!send slug:participation-guess-3")
        assert gw.sent == [("/answer participation-guess-3 640", 70)]
        await eng.on_owner("!send slug:participation-guess-3")                  # cannot double-send
        assert len(gw.sent) == 1
    run(go())


def test_low_confidence_and_secret_answers_become_drafts(tmp_path):
    async def go():
        t = "Do a thing\n\n/answer do-a-thing-123 VALUE\n\nReply to this message to submit. Deadline: 15 Dec, 11:59 pm IST"
        dl = parse_deadline(t)
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM(["FINAL ANSWER: 5", "DOUBT: unsure"] + ["FINAL ANSWER: 6", "FINAL ANSWER: 7"]),
                             now=dl - 3000, adaptive=False)
        await eng.on_message(Incoming(1, 1, t))
        assert not gw.sent and any("Draft" in n for n in gw.notes)
        eng, gw, db = engine(tmp_path / "s" if (tmp_path / "s").mkdir() is None else tmp_path,
                             llm=ScriptedLLM(["FINAL ANSWER: sk-abcdefghijklmnopqrstuvwxyz123"]), now=dl - 3000)
        await eng.on_message(Incoming(1, 2, t))
        assert not gw.sent
    run(go())


def test_menu_opens_only_unattempted_and_only_once(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path)
        btns = ["Open Attendance", "Open Split the Marks", "Open Participation Guess"]
        await eng.on_message(Incoming(100, 8, MENU, btns))
        assert gw.clicked == [(8, "Open Split the Marks")]                       # graded/completed are protected
        await eng.on_message(Incoming(100, 9, MENU, btns))
        assert len(gw.clicked) == 1
        eng2, gw2, _ = engine(tmp_path / "m" if (tmp_path / "m").mkdir() is None else tmp_path, auto_open=False)
        await eng2.on_message(Incoming(100, 8, MENU, btns))
        assert not gw2.clicked
    run(go())


def test_rejection_is_reported_not_auto_retried(tmp_path):
    async def go():
        dl = parse_deadline(AWAKE)
        eng, gw, db = engine(tmp_path, now=dl - 3000)
        await eng.on_message(Incoming(100, 55, AWAKE))
        await eng.on_message(Incoming(100, 56, "Your answer for awake-b043e95f54 is incorrect: not one Git blob hash."))
        assert len(gw.sent) == 1 and any("!retry" in n for n in gw.notes)
    run(go())


# ---- github gateway ---------------------------------------------------------------------------------
def gh_client(log):
    def handler(req: httpx.Request):
        log.append((req.method, req.url.path))
        if req.url.path == "/user":
            return httpx.Response(200, json={"login": "tester"})
        if req.method == "POST" and req.url.path == "/user/repos":
            return httpx.Response(201, json={})
        if req.method == "GET" and "/contents/" in req.url.path:
            return httpx.Response(404, json={})
        if req.method == "PUT":
            return httpx.Response(201, json={"commit": {"sha": "abcdef1234567890"}})
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_github_only_touches_agent_created_repos_and_scans_secrets(tmp_path):
    async def go():
        log, db = [], DB(str(tmp_path / "g.db"))
        gh = GitHubGateway("ghp_testtoken", db, client=gh_client(log))
        assert "created https://github.com/tester/demo" in await gh.act({"action": "create_repo", "name": "demo"})
        assert "wrote a.txt" in await gh.act({"action": "put_file", "repo": "demo", "path": "a.txt", "content": "hi"})
        assert "not created by the agent" in await gh.act({"action": "put_file", "repo": "tester/my-old-repo", "path": "a", "content": "x"})
        assert "secret" in await gh.act({"action": "put_file", "repo": "demo", "path": "k", "content": "sk-abcdefghijklmnopqrstuvwxyz123"})
        assert "bad path" in await gh.act({"action": "put_file", "repo": "demo", "path": "../x", "content": "x"})
        assert "invalid repo name" in await gh.act({"action": "create_repo", "name": "a b/../c"})
        assert "disabled" in await GitHubGateway("", db).act({"action": "create_repo", "name": "x"})
        assert "unknown action" in await gh.act({"action": "delete_repo", "repo": "demo"})
    run(go())


def test_agent_github_action_never_leaks_token(tmp_path):
    async def go():
        class FakeGH:
            enabled = True
            async def act(self, spec):
                return f"created https://github.com/tester/{spec['name']} token=ghp_{'a' * 36}"
        llm = ScriptedLLM(['GITHUB: {"action":"create_repo","name":"demo"}', "FINAL ANSWER: https://github.com/tester/demo", "OK"])
        r = await Agent(cfg(adaptive=False), llm, github=FakeGH()).solve("make a repo named demo")
        assert r.answer == "https://github.com/tester/demo"
        assert "ghp_" + "a" * 36 not in llm.seen[1][-1]["content"]                # redacted before the model sees it
        assert "GITHUB:" in llm.seen[0][0]["content"]                              # tool advertised only when enabled
        llm2 = ScriptedLLM(["FINAL ANSWER: 1", "OK"])
        await Agent(cfg(adaptive=False), llm2).solve("q")
        assert "GITHUB:" not in llm2.seen[0][0]["content"]
    run(go())


def test_telethon_adapter_imports():
    import tdsagent.userbot.gateway as g
    assert hasattr(g, "TelethonGateway") and hasattr(g, "login")


# ---- catch-up sweep (messages that arrived while the agent was offline) -----------------------
def test_sweep_first_run_replays_nothing_then_catches_missed_task_once(tmp_path):
    async def go():
        from tdsagent.userbot.classify import parse_deadline
        from tdsagent.userbot.engine import Incoming
        now = parse_deadline(AWAKE) - 3000
        eng, gw, db = engine(tmp_path, now=now)
        gw.inbox = [Incoming(100, 40, "hello", ts=now - 60)]
        assert await eng.sweep("startup") == 0                       # first ever run: start from now
        assert await db.get_flag("mark") == 40
        gw.inbox.append(Incoming(100, 41, AWAKE, ts=now - 30))       # arrived while we were offline
        assert await eng.sweep("startup") == 1 and len(gw.sent) == 1
        assert await eng.sweep("periodic check") == 0 and len(gw.sent) == 1     # idempotent
        assert any("Caught up 1" in n for n in gw.notes)
        # a live push of the same message afterwards must not double-submit
        await eng.on_message(Incoming(100, 41, AWAKE, ts=now - 30))
        assert len(gw.sent) == 1
    run(go())


def test_sweep_ignores_messages_older_than_catchup_window(tmp_path):
    async def go():
        from tdsagent.userbot.classify import parse_deadline
        from tdsagent.userbot.engine import Incoming
        now = parse_deadline(AWAKE) - 3000
        eng, gw, db = engine(tmp_path, now=now, catchup_hours=1.0)
        gw.inbox = [Incoming(100, 5, "x", ts=now)]
        await eng.sweep("startup")
        gw.inbox.append(Incoming(100, 6, AWAKE, ts=now - 5 * 3600))   # 5 h old: stale
        assert await eng.sweep("periodic check") == 0 and not gw.sent
        assert await db.get_flag("mark") == 6                         # but never reconsidered
    run(go())


def test_edited_question_becomes_owner_draft_not_auto_resubmit(tmp_path):
    async def go():
        from tdsagent.userbot.classify import parse_deadline
        dl = parse_deadline(AWAKE)
        eng, gw, db = engine(tmp_path, now=dl - 3000)
        await eng.on_message(Incoming(100, 77, AWAKE))
        assert len(gw.sent) == 1                                    # first answer sent once
        # same question, only the "| edited" marker added: nothing happens
        await eng.on_message(Incoming(100, 77, AWAKE + " | edited", edited=True))
        assert len(gw.sent) == 1
        changed = AWAKE.replace("Practice task", "Practice task 2") if "Practice task" in AWAKE else AWAKE + "\nNew extra requirement: use uppercase."
        await eng.on_message(Incoming(100, 77, changed, edited=True))
        assert len(gw.sent) == 1                                    # never auto-spends another daily answer change
        # the edit does not change the hash: nothing to resend, and the owner is told why
        assert any("edited" in n and "did not resend" in n for n in gw.notes)
    run(go())


# ---- guess game with insurance (real wording, Dec 2026) -------------------------------------------
INSURED = """Participation Guess 3 · 1 mark

How many students will play this game? Count everyone with a college email who submits a valid prediction by the end of Sunday, 20 December 2026 (India time), including you. Previous games: 606 and 649 students.

⚠️ The rules have changed. You also choose insurance: how close you must be. A wider winning range earns fewer marks:
±10 students → 1.00 marks
±25 students → 0.75 marks
±50 students → 0.50 marks
±100 students → 0.25 marks
Outside your range you earn 0. Your insurance locks when you submit. Later, you can change only your prediction (3 times a day).

Tap Play to use the app. Or reply here with your prediction and insurance. For example, to predict 1000 students with ±25 insurance, reply: 1000 25

Draft (not submitted): 664 ±25.
/answer participation-3 ANSWER

Reply to this message to submit to participation-3."""


def test_insurance_game_sends_prediction_and_range(tmp_path):
    from tdsagent.userbot.classify import parse_deadline
    dl = parse_deadline(INSURED)
    assert dt.datetime.fromtimestamp(dl, dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%d %b %Y %H:%M") == "20 Dec 2026 23:59"

    async def go():
        eng, gw, db = engine(tmp_path, llm=ScriptedLLM(["FINAL ANSWER: 664", "OK"] * 9), now=dl - 7200, autonomy="full")
        await eng.on_message(Incoming(100, 70, INSURED))
        assert gw.sent == [("/answer participation-3 664 50", 70)]
        await eng.on_message(Incoming(100, 70, INSURED.replace("664 ±25", "700 ±10"), edited=True))   # only your draft moved
        assert len(gw.sent) == 1
    run(go())


def test_insurance_range_follows_the_expected_marks():
    from tdsagent.userbot.classify import with_insurance
    assert with_insurance(INSURED, "664 ±25") == with_insurance(INSURED, "about 664") == "664 50"
    assert with_insurance(INSURED.replace("606 and 649", "200 and 201"), "201") == "201 25"         # small error: narrower pays
    assert with_insurance("How many students will play?", "664") == "664"
