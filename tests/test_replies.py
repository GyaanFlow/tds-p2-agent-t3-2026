"""Understand the question first; then read the bot's reply and correct the answer."""
import json

import pytest

from tdsagent import brief
from tdsagent.agent import Agent
from tdsagent.userbot.classify import parse_deadline
from tdsagent.userbot.engine import Incoming
from tdsagent.userbot.replies import kind_of

from .test_all import ScriptedLLM, cfg, run
from .test_autonomy import GENERAL, TEAM, full
from .test_userbot import INSURED

KEY, DM = "slug:rows-abc123", 100
T = parse_deadline(GENERAL) - 7200
NOTE = json.dumps({"asks": "predict the number of players", "form": "PREDICTION INSURANCE", "parts": 2, "example": "1000 25",
                   "rules": ["NEW: choose insurance"], "plan": "trend"})


# ---- understand first --------------------------------------------------------------------------------
def test_question_is_studied_before_solving_and_the_form_is_checked():
    llm = ScriptedLLM([NOTE, "FINAL ANSWER: 664", "FIX: 664 50"])
    r = run(Agent(cfg(adaptive=False, understand=True), llm).solve(INSURED))
    assert r.answer == "664 50"
    assert "<brief>" in llm.seen[1][1]["content"] and "NEW: choose insurance" in llm.seen[1][1]["content"]
    assert "needs 2 values" in llm.seen[2][1]["content"]


def test_incomplete_answer_is_not_trusted():
    r = run(Agent(cfg(adaptive=False, understand=True), ScriptedLLM([NOTE, "FINAL ANSWER: 664", "OK"])).solve(INSURED))
    assert r.confidence <= 0.4 and any("needs 2 values" in n for n in r.notes)


@pytest.mark.parametrize("bad", ["sorry", "[1]", "{}", '{"asks": 5, "parts": "two", "rules": "x"}'])
def test_a_useless_brief_never_stops_the_solver(bad):
    r = run(Agent(cfg(adaptive=False, understand=True), ScriptedLLM([bad, "FINAL ANSWER: 7", "OK"])).solve("q"))
    assert r.answer == "7" and r.ok


def test_one_value_with_spaces_is_not_a_form_problem():
    b = brief.parse(json.dumps({"asks": "name", "form": "full name", "parts": 1, "example": "Ada Lovelace"}))
    assert b.problems("Ada") == [] and brief.parse(NOTE).problems("664 50") == []


# ---- read the reply -------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,kind", [
    ("Correct.", "good"), ("Incorrect. Try again.", "bad"), ("Wrong format? No: the value is wrong.", "bad"),
    ("Invalid answer. Reply with your prediction and insurance, for example: 1000 25", "form"),
    ("Please include insurance: 10, 25, 50 or 100.", "form"), ("Choose an insurance.", "form"),
    ("Your answer must be two numbers.", "form"), ("Expected a whole number.", "form"), ("Missing insurance", "form"),
    ("Could not read your answer. Use /answer participation-3 PREDICTION INSURANCE", "form"),
    ("Draft saved (not submitted): 664. Choose your insurance.", "form"),
    ("Submitted: 664 ±50. You can change your prediction 3 times a day.", "received"), ("Your prediction was saved.", "received"),
    ("Submissions are closed.", "final"), ("You have no changes left today.", "final"), ("See you at the live session", "")])
def test_reply_kinds(text, kind):
    assert kind_of(text) == kind


async def answered(tmp_path, answers, **kw):
    eng, gw, db, clock, calls = full(tmp_path, answers, T, **kw)
    await eng.on_message(Incoming(DM, 75, GENERAL))
    return eng, gw, db, clock, calls


def sent(gw):
    return [s[0] for s in gw.sent]


def test_wrong_form_is_corrected_with_the_bots_words(tmp_path):
    async def go():
        eng, gw, db, _, calls = await answered(tmp_path, [("41", .9, True), ("41 rows", .9, True)])
        await eng.on_message(Incoming(DM, 90, "Your answer must include the unit.", reply_to=1001))
        assert sent(gw) == ["/answer rows-abc123 41", "/answer rows-abc123 41 rows"]
        assert "must include the unit" in calls[-1]["user_hint"] and "'41'" in calls[-1]["user_hint"]
        assert not calls[-1]["rejected"]                                 # the value itself was never called wrong
        await eng.on_message(Incoming(DM, 91, "Correct.", reply_to=1002))
        assert await db.get_flag(f"verdict:{KEY}") == 1
    run(go())


def test_reply_that_looks_like_a_question_is_still_read(tmp_path):
    async def go():
        eng, gw, *_ = await answered(tmp_path, [("41", .9, True), ("41 rows", .9, True)])
        await eng.on_message(Incoming(DM, 90, "Could not read that. Use /answer rows-abc123 VALUE UNIT\n\nReply to this message to "
                                              "submit to rows-abc123.", reply_to=1001))
        assert sent(gw)[-1] == "/answer rows-abc123 41 rows"
    run(go())


def test_form_corrections_stop_after_three(tmp_path):
    async def go():
        eng, gw, db, *_ = await answered(tmp_path, [(f"v{i}", .9, True) for i in range(9)])
        for i in range(6):
            await eng.on_message(Incoming(DM, 90 + i, "Your answer must be different.", reply_to=1000 + len(gw.sent)))
        assert len(gw.sent) == 4 and "!edit" in gw.notes[-1]
    run(go())


def test_form_is_corrected_later_if_the_ai_was_down(tmp_path):
    async def go():
        eng, gw, db, clock, _ = await answered(tmp_path, [("41", .9, True), ("41 rows", .9, True)])
        good = eng.agent.solve

        async def down(q, **k):
            raise RuntimeError("down")
        eng.agent.solve = down
        await eng.on_message(Incoming(DM, 90, "Missing unit", reply_to=1001))
        assert len(gw.sent) == 1 and await db.get_flag(f"form:{KEY}") == 0
        eng.agent.solve = good
        clock["t"] += 1300
        await eng.watchdog()
        assert sent(gw)[-1] == "/answer rows-abc123 41 rows"
    run(go())


def test_recorded_and_closed_replies_change_nothing(tmp_path):
    async def go():
        eng, gw, db, clock, _ = await answered(tmp_path, [("41", .9, True), ("42", .9, True)])
        await eng.on_message(Incoming(DM, 90, "Submitted: 41.", reply_to=1001))
        assert len(gw.sent) == 1 and "📨" in gw.notes[-1]
        clock["t"] += 400
        await eng.watchdog()
        assert not any("No verdict" in n for n in gw.notes)
    run(go())


def test_unlinked_message_is_only_acted_on_if_the_model_says_it_is_a_reply(tmp_path):
    async def go(word, n):
        eng, gw, *_ = await answered(tmp_path / word, [("41", .9, True), ("41 rows", .9, True)])
        eng.agent.llm = ScriptedLLM([word])
        await eng.on_message(Incoming(DM, 90, "Please choose a team name before Friday."))
        assert len(gw.sent) == n
    for word, n in (("OTHER", 1), ("FORMAT", 2)):
        (tmp_path / word).mkdir()
        run(go(word, n))


def test_group_reply_about_the_form(tmp_path):
    async def go():
        eng, gw, db, _, _ = full(tmp_path, [("41", .9, True), ("41 rows", .9, True)], T)
        await eng.bind_team(TEAM, "Team Falcon")
        await eng.on_message(Incoming(TEAM, 75, GENERAL))
        await eng.on_message(Incoming(TEAM, 90, "Missing unit", reply_to=5))          # a reply to a teammate
        assert len(gw.sent) == 1
        await eng.on_message(Incoming(TEAM, 91, "Missing unit", reply_to=1001))
        assert gw.sent[-1][0] == "/answer@tdsiitmbot rows-abc123 41 rows"
    run(go())


def test_bot_showing_my_submission_in_the_question_is_no_new_question(tmp_path):
    async def go():
        eng, gw, *_ = await answered(tmp_path, [("41", .9, True), ("42", .9, True)])
        await eng.on_message(Incoming(DM, 75, GENERAL.replace("/answer", "Submitted: 41\n/answer"), edited=True))
        assert len(gw.sent) == 1
    run(go())
