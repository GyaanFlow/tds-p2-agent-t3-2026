"""P2 team groups: bound by the owner, only @tdsiitmbot's messages handled, drafts by default."""
from tdsagent.agent import Agent
from tdsagent.userbot.engine import Incoming, P2Engine
from tests.test_all import ScriptedLLM, cfg, run
from tdsagent.userbot.classify import classify
from tests.test_userbot import AWAKE, MENU, FakeGW, engine

NOW = classify(AWAKE).deadline - 3600     # an hour before the sample task's deadline

TEAM = -1001234567890
BOT_DM = 777


def test_team_task_is_a_draft_then_sent_into_the_group(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "TDS P2 Team 42")
        assert "Bound team group 'TDS P2 Team 42'" in gw.notes[-1]
        await eng.on_message(Incoming(TEAM, 55, AWAKE))
        assert gw.sent == []                                     # nothing posted in front of teammates
        assert "team group 'TDS P2 Team 42'" in gw.notes[-1] and "!send slug:awake-b043e95f54" in gw.notes[-1]
        await eng.on_owner("!send slug:awake-b043e95f54")
        text, reply_to, chat = gw.sent[-1]
        # in a group: the bot's own /answer@bot template, and NOT a reply (a reply also counts as an answer there)
        assert chat == TEAM and reply_to is None and text.startswith("/answer@tdsiitmbot awake-b043e95f54 ")
    run(go())


def test_auto_team_sends_directly_and_dm_tasks_unchanged(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW, auto_team=True)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(TEAM, 9, AWAKE))
        assert gw.sent[-1][2] == TEAM and gw.sent[-1][1] is None
    run(go())


def test_no_button_clicks_inside_team_group(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(TEAM, 3, MENU, ["Open Split the Marks"]))
        assert gw.clicked == [] and gw.sent == []
    run(go())


def test_catch_up_marks_are_per_chat(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "T")
        await db.set_flag("mark", 100)
        await eng.on_message(Incoming(TEAM, 90000, "just a notice"))   # group ids are a separate sequence
        assert await db.get_flag("mark") == 100 and await db.get_flag(f"mark:{TEAM}") == 90000
        gw.inbox = [Incoming(BOT_DM, 101, "notice")]
        gw.team_inbox = [Incoming(TEAM, 90001, "notice")]
        await eng.sweep("test")
        assert await db.get_flag("mark") == 101 and await db.get_flag(f"mark:{TEAM}") == 90001
    run(go())


def test_unbind_blocks_sending_and_binding_persists(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(TEAM, 55, AWAKE))
        c = cfg()
        eng2 = P2Engine(c, db, Agent(c, ScriptedLLM(["FINAL ANSWER: 7"])), FakeGW())
        await eng2.load_teams()
        assert eng2.teams == {TEAM: "T"}                         # survives a restart
        await eng.on_owner(f"!unbindteam {TEAM}")
        assert "Unbound" in gw.notes[-1] and not eng.is_team(TEAM)
        await eng.on_owner("!send slug:awake-b043e95f54")
        assert gw.sent == []                                     # never sent to a group that is no longer bound
        await eng.on_owner("!teams")
        assert "No team group bound" in gw.notes[-1]
    run(go())
