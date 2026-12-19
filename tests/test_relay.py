"""Agent Relay (P2 team fragments) and automatic team-group discovery, built from the formats seen live
(names removed, fragment values replaced)."""
from tdsagent.userbot.classify import classify
from tdsagent.userbot.engine import Incoming
from tests.test_all import run
from tests.test_userbot import engine

TEAM, OTHER = -6000000001, -6000000002
BOT_DM = 777

RELAY_DM = """Each of the three members must open this question in a private chat with me, share their own numbered fragment with their P2 group, then each submit all three fragments in numerical order here. Format: 1st-2nd-3rd. All three must answer correctly in the same trio before the deadline. You can earn at most 1 mark in total for Agent Relay. Deadline: 17 Dec, 06:00 am IST.

Your fragment 3: CCCCCC333333
Share it with your group, not your sign-in details.

Group answers:
Member A: No answer yet
Member B: No answer yet
Member C: No answer yet
In your P2 group: /open@tdsiitmbot relay-d7d8c9650f
/answer@tdsiitmbot relay-d7d8c9650f FRAGMENTS
GA6: open https://exam.example/ga6 for the chart challenge."""

RELAY_GROUP = """Each of the three members must open this question in a private chat with me, share their own numbered fragment with their P2 group, then each submit all three fragments in numerical order here. Format: 1st-2nd-3rd. All three must answer correctly in the same trio before the deadline. You can earn at most 1 mark in total for Agent Relay. Deadline: 17 Dec, 06:00 am IST.

Group answers:
Member A: No answer yet
/answer@tdsiitmbot relay-d7d8c9650f ANSWER

Group: 3/3 confirmed · Registered

Reply to this message to submit to relay-d7d8c9650f. [*]"""

INCORRECT = """Incorrect. Send the three 12-character fragments in numerical order. Retry.

Group answers:
Member A: Submitted, not correct

Group: 3/3 confirmed · Registered

Reply to this message to submit to relay-d7d8c9650f. [*]"""

MENU = """TDS 2026-09 Project 2

Total marks earned: 0.627

P2 group: Team Falcon · Registered

Form a Group · 0 marks
Completed · Your group: Team Falcon · Registered"""

NOW = classify(RELAY_DM).deadline - 3 * 3600
ANSWER = "/answer@tdsiitmbot relay-d7d8c9650f AAAAAA111111-BBBBBB222222-CCCCCC333333"


# ---- classifier on the real formats ---------------------------------------------------------------
def test_classifier_reads_both_relay_messages():
    dm, grp = classify(RELAY_DM, ["Open Agent Relay"]), classify(RELAY_GROUP)
    assert (dm.kind, dm.sub, dm.slug, dm.fragment, dm.parts) == ("task", "relay", "relay-d7d8c9650f", (3, "CCCCCC333333"), 3)
    assert (grp.kind, grp.sub, grp.slug, grp.fragment) == ("task", "relay", "relay-d7d8c9650f", None)
    assert classify("x\n/answer@tdsiitmbot quiz-1234 X\nReply to this message to submit to quiz-1234.").slug == "quiz-1234"
    assert classify(INCORRECT).kind != "task"                    # feedback, not a new task


# ---- the full relay ---------------------------------------------------------------------------------
def test_relay_shares_fragment_collects_teammates_and_submits(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "Team Falcon")
        await eng.on_message(Incoming(BOT_DM, 10, RELAY_DM, ["Open Agent Relay"]))
        assert gw.sent[0] == ("/open@tdsiitmbot relay-d7d8c9650f", None, TEAM)       # nobody opened it in the group yet
        assert gw.sent[1] == ("Agent Relay (relay-d7d8c9650f): my fragment 3 is CCCCCC333333. Please post yours here the same way (1, 2).",
                              None, TEAM)                                            # plain post, never a reply
        await eng.on_team_text(TEAM, "Agent Relay: my fragment 1 is aaaaaa111111. Please share yours")
        assert len(gw.sent) == 2                                                     # still waiting for fragment 2
        await eng.on_team_text(TEAM, "fragment 2: BBBBBB222222")
        assert gw.sent[-1] == (ANSWER, None, TEAM)
        assert (await db.p2_get("relay:relay-d7d8c9650f"))["status"] == "submitted"
        await eng.on_team_text(TEAM, "fragment 2: DDDDDD444444")                    # after submitting: no resubmission
        assert gw.sent[-1] == (ANSWER, None, TEAM) and len(gw.sent) == 3
    run(go())


def test_fragments_posted_before_we_arrived_are_caught_up(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "Team Falcon")
        gw.team_chat = ["Agent Relay: my fragment 1 is AAAAAA111111", "my fragment 2 is BBBBBB222222. waiting for 3"]
        await eng.on_message(Incoming(TEAM, 500, RELAY_GROUP))                     # the group copy arrives first
        await eng.on_message(Incoming(BOT_DM, 11, RELAY_DM))
        assert ("/open@tdsiitmbot relay-d7d8c9650f", None, TEAM) not in gw.sent      # already open in the group
        assert gw.sent[-1] == (ANSWER, None, TEAM)
    run(go())


def test_bad_fragments_are_ignored_and_latest_correction_wins(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(BOT_DM, 12, RELAY_DM))
        await eng.on_team_text(TEAM, "fragment 3 is FFFFFF999999")       # claims OUR number: ignored
        await eng.on_team_text(TEAM, "fragment 1 is ABC123")              # wrong length: ignored
        await eng.on_team_text(TEAM, "fragment 7 is AAAAAA111111")        # out of range: ignored
        await eng.on_team_text(OTHER, "fragment 1 is AAAAAA111111")       # another group: ignored
        await eng.on_team_text(TEAM, "fragment 1 is EEEEEE000000")        # typo...
        await eng.on_team_text(TEAM, "sorry, fragment 1 is AAAAAA111111")  # ...corrected
        await eng.on_team_text(TEAM, "fragment 2 is BBBBBB222222")
        assert gw.sent[-1] == (ANSWER, None, TEAM)
    run(go())


def test_no_team_group_means_nothing_is_posted(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.on_message(Incoming(BOT_DM, 13, RELAY_DM))
        assert gw.sent == [] and "no team group is bound" in gw.notes[-1] and "CCCCCC333333" in gw.notes[-1]
    run(go())


def test_auto_relay_off_drafts_then_send(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW, auto_relay=False)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(BOT_DM, 14, RELAY_DM))
        assert gw.sent == [] and "Share it in your team group yourself" in gw.notes[-1]
        await eng.on_team_text(TEAM, "fragment 1 is AAAAAA111111 and fragment 2 is BBBBBB222222")
        assert gw.sent == [] and "!send relay:relay-d7d8c9650f" in gw.notes[-1]
        await eng.on_owner("!send relay:relay-d7d8c9650f")
        assert gw.sent[-1] == (ANSWER, None, TEAM)
    run(go())


def test_relay_after_deadline_does_nothing(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=classify(RELAY_DM).deadline + 60)
        await eng.bind_team(TEAM, "T")
        await eng.on_message(Incoming(BOT_DM, 15, RELAY_DM))
        assert gw.sent == [] and "too late" in gw.notes[-1]
    run(go())


# ---- automatic team discovery -----------------------------------------------------------------------
def test_discovery_single_shared_group(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.discover_from_common([(TEAM, "Whatever Name")])
        assert eng.teams == {TEAM: "Whatever Name"} and "Found your P2 team group" in gw.notes[-1]
    run(go())


def test_discovery_uses_menu_group_name_when_several(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.on_message(Incoming(BOT_DM, 20, MENU))                 # learns "Team Falcon"
        assert await eng.expected_team() == "Team Falcon"
        await eng.discover_from_common([(OTHER, "TDS doubts"), (TEAM, "Team Falcon")])
        assert eng.teams == {TEAM: "Team Falcon"}
    run(go())


def test_discovery_ambiguous_asks_owner(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.discover_from_common([(OTHER, "A"), (TEAM, "B")])
        assert eng.teams == {} and "!bindteam" in gw.notes[-1]
    run(go())


def test_live_discovery_needs_p2_marker_and_matching_name(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.on_message(Incoming(BOT_DM, 21, MENU))
        assert not await eng.discover_live(OTHER, "Random group", RELAY_GROUP)   # wrong name
        assert not await eng.discover_live(TEAM, "Team Falcon", "hello everyone")  # no P2 marker
        assert await eng.discover_live(TEAM, "Team Falcon", RELAY_GROUP)
        assert eng.is_team(TEAM)
    run(go())


def test_unbound_group_is_never_auto_bound_again(tmp_path):
    async def go():
        eng, gw, db = engine(tmp_path, now=NOW)
        await eng.discover_from_common([(TEAM, "T")])
        await eng.on_owner(f"!unbindteam {TEAM}")
        await eng.discover_from_common([(TEAM, "T")])
        assert not await eng.discover_live(TEAM, "T", RELAY_GROUP)
        assert eng.teams == {}
        await eng.bind_team(TEAM, "T")                                    # an explicit !bindteam still works
        assert eng.is_team(TEAM)
    run(go())
