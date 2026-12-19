"""Things that go wrong at night: Telegram errors, missed messages, long AI outages, restarts, a paused agent, and the
owner answering by hand. None of them may lose an answer or send one twice."""
import types

from tdsagent.userbot.engine import Incoming, P2Engine
from tests.test_all import run
from tests.test_autonomy import GENERAL
from tests.test_teamwork import A1, B2, C3, DM, G0, NEW, RIGHT, RULES, SLUG, TEAM, WRONG, Chat, dm_relay, grp

KEY = f"slug:{SLUG}"


def break_send(c, times, match="/answer"):
    real, left = c.gw.send, [times]

    async def send(text, reply_to=None, chat=None):
        if match in text and left[0] > 0:
            left[0] -= 1
            raise ConnectionError("network down")
        return await real(text, reply_to=reply_to, chat=chat)
    c.gw.send = send


async def quiet(coro):
    """Telethon logs an exception of a handler and goes on: so do the tests."""
    try:
        await coro
    except ConnectionError:
        pass


def sent(c):
    return [s[0] for s in c.gw.sent]


# ---- Telegram fails at the moment of sending ------------------------------------------------------------
def test_relay_answer_that_could_not_be_sent_is_sent_later(tmp_path):
    async def go():
        c = Chat(tmp_path)
        await c.eng.bind_team(TEAM, "T")
        await c.dm(dm_relay(NEW, 3, C3))
        break_send(c, 1)
        await quiet(c.mate(f"Agent Relay ({NEW}): fragment 1 is {A1}, fragment 2 is {B2}"))
        assert c.answers == []
        await c.eng.sweep()
        assert c.answers == [RIGHT]
    run(go())


def test_question_answer_that_could_not_be_sent_is_sent_on_the_next_check(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True)], t=G0)
        break_send(c, 1)
        await quiet(c.dm(GENERAL))
        assert sent(c) == []
        c.clock["t"] += 120
        await c.eng.watchdog()
        assert sent(c) == [f"/answer {SLUG} 41"] and len(c.calls) == 1     # the same answer, no second solve
        await c.eng.watchdog()
        assert len(sent(c)) == 1
    run(go())


def test_failed_correction_is_not_forgotten(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True), ("42", 0.9, True)], t=G0)
        await c.dm(GENERAL)
        break_send(c, 1)
        await quiet(c.dm("Incorrect. Try again."))
        c.clock["t"] += 120
        await c.eng.watchdog()
        assert sent(c)[-1] == f"/answer {SLUG} 42"
    run(go())


def test_sending_gives_up_after_a_while(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True)], t=G0)
        break_send(c, 999)
        await quiet(c.dm(GENERAL))
        for _ in range(30):
            c.clock["t"] += 120
            await quiet(c.eng.watchdog())
        assert sum("could not send" in n.lower() for n in c.gw.notes) <= 10
    run(go())


# ---- my fragment must always reach the team ---------------------------------------------------------------
def test_fragment_is_shared_later_when_it_could_not_be_shared_at_once(tmp_path):
    async def go():
        c = Chat(tmp_path)
        await c.eng.bind_team(TEAM, "T")
        break_send(c, 1, "fragment 3")
        await quiet(c.dm(dm_relay(NEW, 3, C3)))
        assert not any(f"my fragment 3 is {C3}" in g for g in c.group)
        await c.eng.sweep()
        assert sum(f"my fragment 3 is {C3}" in g for g in c.group) == 1
        await c.eng.sweep()
        assert sum(f"my fragment 3 is {C3}" in g for g in c.group) == 1
    run(go())


def test_fragment_is_shared_after_resume_and_after_binding(tmp_path):
    async def go():
        c = Chat(tmp_path)
        await c.dm(dm_relay(NEW, 3, C3))                             # no group known yet
        assert c.group == []
        await c.eng.set_paused(True)
        await c.eng.bind_team(TEAM, "T")
        for _ in range(3):
            await c.eng.watchdog()
        assert c.group == [] and sum("Share it in your team group yourself" in n for n in c.gw.notes) <= 1
        await c.eng.set_paused(False)
        await c.eng.watchdog()
        assert sum(f"my fragment 3 is {C3}" in g for g in c.group) == 1
    run(go())


def test_group_relay_without_my_fragment_asks_the_bot_for_it(tmp_path):
    async def go():
        c = Chat(tmp_path)
        await c.eng.bind_team(TEAM, "T")
        await c.db.p2_put("open:Agent Relay", title="Agent Relay", status="opened")    # opened for an earlier relay today
        await c.bot(grp(NEW, RULES + f"\n/answer@tdsiitmbot {NEW} ANSWER"))
        assert sent(c).count("/games") == 1
        menu = "TDS 2026-09 Project 2\n\nAgent Relay · 1 mark\nOpen until 19 Dec"
        await c.eng.on_message(Incoming(DM, 5000, menu, ["Open Agent Relay"], ts=c.clock["t"]))
        assert c.gw.clicked == [(5000, "Open Agent Relay")]
        for _ in range(5):
            await c.eng.watchdog()
        assert sent(c).count("/games") == 1                            # no flood
    run(go())


# ---- long outage, missed messages, restart ------------------------------------------------------------------
def test_ai_down_for_hours_then_back(tmp_path):
    async def go():
        c = Chat(tmp_path, t=G0 - 8 * 3600)
        up = [False]

        async def solve(q, **k):
            if not up[0]:
                return types.SimpleNamespace(answer="error text", confidence=0.0, notes=["llm: all down"], ok=False)
            return types.SimpleNamespace(answer="41", confidence=0.9, notes=[], ok=True)
        c.eng.agent.solve = solve
        await c.dm(GENERAL)
        for i in range(5 * 30):                                         # 5 hours, a check every 2 minutes
            c.clock["t"] += 120
            await c.eng.watchdog()
        assert sent(c) == []
        up[0] = True
        for i in range(31):
            c.clock["t"] += 120
            await c.eng.watchdog()
        assert sent(c) == [f"/answer {SLUG} 41"]
        assert sum("still have no answer" in n for n in c.gw.notes) == 1   # told once, not every time
    run(go())


def test_message_that_was_never_pushed_is_found_although_a_later_one_was(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True)], t=G0)
        first = Incoming(DM, 200, "hello", ts=G0)
        c.gw.inbox = [first]
        await c.eng.sweep()
        missed, later = Incoming(DM, 201, GENERAL, ts=G0), Incoming(DM, 202, "a later notice", ts=G0)
        c.gw.inbox = [first, missed, later]
        await c.eng.on_message(later)                                  # only the later one was pushed to us
        await c.eng.sweep()
        assert sent(c) == [f"/answer {SLUG} 41"]
        await c.eng.sweep()
        assert len(sent(c)) == 1
    run(go())


def test_old_verdict_is_not_replayed_on_a_newer_answer_after_a_restart(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True), ("42", 0.9, True), ("43", 0.9, True)], t=G0)
        bad = f"Incorrect.\nReply to this message to submit to {SLUG}."
        box = [Incoming(DM, 200, "hello", ts=G0), Incoming(DM, 201, GENERAL, ts=G0), Incoming(DM, 202, bad, ts=G0)]
        c.gw.inbox = box[:1]
        await c.eng.sweep()
        await c.eng.on_message(box[1])
        await c.eng.on_message(box[2])
        assert sent(c) == [f"/answer {SLUG} 41", f"/answer {SLUG} 42"]
        c.gw.inbox = box
        e2 = P2Engine(c.eng.cfg, c.db, c.eng.agent, c.gw, clock=c.eng.now)
        await e2.sweep("startup")
        assert len(sent(c)) == 2
    run(go())


def test_restart_while_solving_continues_at_once(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True)], t=G0)
        await c.db.p2_put(KEY, chat_id=DM, msg_id=9, title="Rows", sub="general", status="processing", text=GENERAL,
                          deadline=G0 + 7200)
        e2 = P2Engine(c.eng.cfg, c.db, c.eng.agent, c.gw, clock=c.eng.now)
        await e2.watchdog()
        assert sent(c) == [f"/answer {SLUG} 41"]
    run(go())


# ---- one broken part must not stop the others -----------------------------------------------------------------
def test_one_failing_check_does_not_stop_the_rest(tmp_path):
    async def go():
        c = Chat(tmp_path)
        await c.eng.bind_team(TEAM, "T")
        await c.dm(dm_relay(NEW, 3, C3))

        async def boom(*a, **k):
            raise RuntimeError("x")
        c.eng._daily_selftest = boom
        c.gw.recent = boom                          # reading the bot chat fails as well
        c.put(f"Agent Relay ({NEW}): fragment 1 is {A1}, fragment 2 is {B2}")
        done = []

        async def digest():
            done.append(1)
        c.eng._daily_digest = digest
        await c.eng.sweep()
        assert c.answers == [RIGHT] and done == [1]
    run(go())


def test_quota_never_blocks_an_answer_close_to_the_deadline(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True)], t=G0 + 7200 - 900, group_msgs_per_hour=1)     # 15 min left
        await c.eng.bind_team(TEAM, "T")
        c.eng._group_posts[TEAM] = [c.clock["t"]] * 5
        await c.bot(GENERAL)
        assert c.answers == ["41"]
    run(go())


# ---- you answered by hand ----------------------------------------------------------------------------------------
def test_owner_answer_is_never_overwritten(tmp_path):
    async def go():
        c = Chat(tmp_path, [("41", 0.9, True), ("42", 0.9, True)], t=G0)

        async def history(chat, limit):
            return [("me", f"/answer {SLUG} 77", G0, 900), ("bot", GENERAL, G0, 899)] if chat is None else []
        c.gw.history = history
        await c.dm(GENERAL)
        row = await c.db.p2_get(KEY)
        assert sent(c) == [] and (row["status"], row["answer"]) == ("submitted", "77")
        await c.dm("Incorrect. Try again.\nReply to this message to submit to " + SLUG + ".")
        assert sent(c) == [f"/answer {SLUG} 42"] or sent(c) == [f"/answer {SLUG} 41"]    # but a wrong one is corrected
    run(go())


# ---- everything at once: random bad nights ------------------------------------------------------------------------
def test_random_bad_nights_always_end_with_the_right_answer(tmp_path):
    import random

    from tests.test_teamwork import O1, O2, old_relay

    async def night(seed):
        rnd = random.Random(seed)
        (tmp_path / str(seed)).mkdir()
        c = Chat(tmp_path / str(seed))
        await old_relay(c)
        real = c.gw.send

        async def send(text, reply_to=None, chat=None):
            if rnd.random() < 0.25:
                raise ConnectionError("down")
            return await real(text, reply_to=reply_to, chat=chat)
        c.gw.send = send
        inbox, judged = [], set()

        async def recent(limit, chat=None):
            if rnd.random() < 0.2:
                raise ConnectionError("down")
            if chat is None:
                return list(inbox)
            return [Incoming(TEAM, m.msg_id, m.text, ts=m.ts, reply_to=m.reply_to) for m in c.log if m.role == "bot"][-limit:]
        c.gw.recent = recent
        await c.eng.db.set_flag("mark", 1)
        await c.eng.db.set_flag(f"mark:{TEAM}", c.last_id)
        c.id += 1
        inbox.append(Incoming(DM, c.id, dm_relay(NEW, 3, C3), ts=c.clock["t"]))
        script = [(f"Agent Relay: my fragment 2 is {O2}", False), (f"Agent Relay ({NEW}): my fragment 1 is {A1}", False),
                  (f"@geetee wrong, for {NEW} my fragment 2 is {B2}, {O2} was from the old relay", True)]
        rnd.shuffle(script)
        for step in range(40):
            c.clock["t"] += 120
            if script and rnd.random() < 0.4:
                text, tag = script.pop()
                m = c.put(text, tag=tag)
                for _ in range(rnd.choice((0, 1, 2))):                  # lost, delivered, delivered twice
                    await quiet(c.eng.on_team_message(m))
            for m in [x for x in c.log if x.role == "me" and x.text.startswith("/answer@") and x.msg_id not in judged]:
                judged.add(m.msg_id)
                ok = m.text.endswith(RIGHT)
                v = c.put(grp(NEW, "Correct. 1/3 answers recorded." if ok else WRONG, me="Correct" if ok else
                              "Submitted, not correct"), "bot", reply_to=rnd.choice((m.msg_id, None)))
                if rnd.random() < 0.5:
                    await quiet(c.eng.on_message(Incoming(TEAM, v.msg_id, v.text, ts=v.ts, reply_to=v.reply_to)))
            if rnd.random() < 0.15:                                      # redeployed
                c.eng = P2Engine(c.eng.cfg, c.db, c.eng.agent, c.gw, clock=lambda: c.clock["t"])
                await c.eng.load_teams()
            await quiet(c.eng.sweep())
        assert c.answers and c.answers[-1] == RIGHT, (seed, c.answers)
        assert c.answers.count(RIGHT) == 1 and len(c.answers) <= 3, (seed, c.answers)
        assert not any(O1 in a for a in c.answers), (seed, c.answers)
        assert sum(f"my fragment 3 is {C3}" in g for g in c.group) == 1, seed

    async def go():
        for seed in range(25):
            await night(seed)
    run(go())
