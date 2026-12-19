"""Live-health features: /test_agent verdicts, watchdog, daily self-test, and fixes found while comparing with
other P2 agents (group feedback for teammates, agreement games, two questions in one message, relay reminder)."""
import datetime as dt

from tdsagent.userbot.classify import IST, classify, is_acceptance, is_rejection, split_tasks
from tdsagent.userbot.engine import Incoming
from tests.test_all import run
from tests.test_relay import BOT_DM, INCORRECT, NOW as RELAY_NOW, RELAY_DM, TEAM
from tests.test_userbot import engine

PRACTICE = """Agent test (0 marks). Write this exact line to a file without a newline:

Practice task 4VjGoHXho26dsvnU

Run git hash-object on the file. Send /test_agent HASH within 10 minutes. Replace HASH with the result."""


class Clock:
    def __init__(self, t): self.t = t
    def __call__(self): return self.t


def mk(tmp_path, t=None, **kw):
    t = t if t is not None else __import__("time").time()
    eng, gw, db = engine(tmp_path, **kw)
    clock = Clock(t)
    eng.now = clock
    return eng, gw, db, clock


def test_verdict_words():
    assert is_acceptance("Correct! Your agent works.") and is_acceptance("✅ Answer recorded")
    assert not is_acceptance("Incorrect. Retry.") and not is_acceptance("Submitted, not correct")
    assert is_rejection("Submitted, not correct") and is_rejection("Incorrect. ... Retry.")


def test_selftest_pass_is_reported(tmp_path):
    async def go():
        eng, gw, db, clock = mk(tmp_path)
        await eng.on_owner("!selftest")
        assert gw.sent[-1] == ("/test_agent", None) and "Live test started" in gw.notes[-1]
        await eng.on_message(Incoming(BOT_DM, 50, PRACTICE))                # practice task: exact git hash solver
        assert gw.sent[-1][0].startswith("/test_agent ") and len(gw.sent[-1][0].split()[1]) == 40
        clock.t += 4
        await eng.on_message(Incoming(BOT_DM, 52, "Correct. Your agent works."))
        assert "Live test PASSED" in gw.notes[-1] and "Sleep well" in gw.notes[-1]
        await eng.on_owner("!status")
        assert "Last live test: PASSED" in gw.notes[-1]
    run(go())


def test_user_typed_test_agent_on_phone_also_reports(tmp_path):
    async def go():                                                          # no !selftest: practice task just arrives
        eng, gw, db, clock = mk(tmp_path)
        await eng.on_message(Incoming(BOT_DM, 60, PRACTICE))
        await eng.on_message(Incoming(BOT_DM, 61, "❌ Wrong hash. Try again."))
        assert "Live test FAILED" in gw.notes[-1]
    run(go())


def test_watchdog_warns_when_bot_is_silent(tmp_path):
    async def go():
        eng, gw, db, clock = mk(tmp_path)
        await eng.on_owner("!selftest")
        clock.t += 200
        await eng.watchdog()
        assert "Live test FAILED" in gw.notes[-1] and "no practice task" in gw.notes[-1]
        await eng.on_message(Incoming(BOT_DM, 70, PRACTICE))                # task arrives, verdict never does
        clock.t += 200
        await eng.watchdog()
        assert "no verdict" in gw.notes[-1]
    run(go())


def test_daily_selftest_runs_once_a_day(tmp_path):
    async def go():
        day = dt.datetime(2026, 12, 18, 22, 59, tzinfo=IST).timestamp()
        eng, gw, db, clock = mk(tmp_path, t=day, selftest_daily="23:00")
        await eng.watchdog()
        assert gw.sent == []                                                 # not yet
        clock.t += 120
        await eng.watchdog()
        assert gw.sent == [("/test_agent", None)] and "daily check" in gw.notes[-1]
        clock.t += 120
        await eng.watchdog()
        assert len(gw.sent) == 1                                             # once per day
    run(go())


def test_within_minutes_counts_from_message_time(tmp_path):
    async def go():
        eng, gw, db, clock = mk(tmp_path)
        sent = clock.t - 30 * 60                                             # caught up 30 min after the bot sent it
        await eng.on_message(Incoming(BOT_DM, 90, PRACTICE, ts=sent))
        assert gw.sent == [] and "Too late" in gw.notes[-1]
        await eng.on_message(Incoming(BOT_DM, 91, PRACTICE, ts=clock.t - 60))  # 1 min old: still fine
        assert gw.sent and gw.sent[-1][0].startswith("/test_agent ")
    run(go())


def test_group_feedback_for_a_teammate_is_not_ours(tmp_path):
    async def go():
        eng, gw, db, clock = mk(tmp_path, t=RELAY_NOW)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(BOT_DM, 10, RELAY_DM))
        await eng.on_team_text(TEAM, "fragment 1 is AAAAAA111111, fragment 2 is BBBBBB222222")
        ours = 1000 + len(gw.sent)                                           # id of our /answer@ post
        before = len(gw.notes)
        await eng.on_message(Incoming(TEAM, 9000, INCORRECT, reply_to=4242))  # the bot answering a TEAMMATE
        assert len(gw.notes) == before
        await eng.on_message(Incoming(TEAM, 9001, "Correct! Relay recorded.", reply_to=ours))
        assert "Bot accepted 'Agent Relay'" in gw.notes[-1]
    run(go())


def test_agreement_game_is_always_a_draft(tmp_path):
    async def go():
        text = ("Split the Marks (1 mark)\nThe trio must agree on one split of 1 mark. Deadline: 19 Dec, 11:00 pm IST\n"
                "/answer split-abc123 VALUE\nReply to this message to submit to split-abc123.")
        p = classify(text)
        assert p.sub == "agreement"
        eng, gw, db, clock = mk(tmp_path, t=p.deadline - 3600, auto_guess=True, auto_team=True, auto_general=True)
        await eng.on_message(Incoming(BOT_DM, 80, text))
        assert gw.sent == [] and "Draft" in gw.notes[-1]
    run(go())


def test_two_questions_in_one_message_get_their_own_slugs():
    text = ("Two quick ones. Deadline: 19 Dec, 11:00 pm IST\n"
            "Q1: what is 2+2?\n/answer add-1111 VALUE\n"
            "Q2: what is 3*3?\n/answer mul-2222 VALUE")
    parts = split_tasks(text)
    assert len(parts) == 2
    a, b = classify(parts[0]), classify(parts[1])
    assert (a.kind, a.slug, b.kind, b.slug) == ("task", "add-1111", "task", "mul-2222")
    assert "2+2" in parts[0] and "3*3" not in parts[0] and "3*3" in parts[1]
    assert a.deadline and b.deadline
    assert split_tasks(RELAY_DM) == [RELAY_DM]                              # same slug twice is ONE question


def test_relay_reminder_once_before_deadline(tmp_path):
    async def go():
        eng, gw, db, clock = mk(tmp_path, t=RELAY_NOW)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(BOT_DM, 10, RELAY_DM))
        await eng.watchdog()
        n = len(gw.sent)                                                     # 3 h left: no reminder
        clock.t = classify(RELAY_DM).deadline - 1800
        await eng.watchdog()
        assert len(gw.sent) == n + 1 and "still waiting for fragment(s) 1, 2" in gw.sent[-1][0]
        await eng.on_team_text(TEAM, gw.sent[-1][0])                         # our own reminder is not a fragment
        await eng.watchdog()
        assert len(gw.sent) == n + 1                                         # only once
    run(go())
