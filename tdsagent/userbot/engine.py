"""P2 userbot decision engine, independent of Telethon (a Gateway is injected, so it is fully testable).

Safety model (default-deny):
  * only messages from @tdsiitmbot reach it (the gateway enforces sender, non-outgoing, non-forwarded)
  * only a message with an explicit submission instruction is a task; menus/notices never trigger a reply
  * one submission per question key (the bot allows few answer changes/day), crash-safe state in SQLite
  * guess/group tasks and low-confidence answers become DRAFTS: you confirm with `!send <key>` (Saved Messages)
  * team groups: only a group YOU bound with `!bindteam`, only messages from @tdsiitmbot there, drafts by default
  * nothing is ever posted anywhere except the task bot, your bound team groups (and your own Saved Messages)
  * secrets are scanned before anything is sent"""
from __future__ import annotations

import asyncio
import json
import os
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

from .. import solvers
from ..security import find_secrets, redact
import datetime as dt

from .classify import (FRAGMENT_LINE, IST, Parsed, classify, is_acceptance, is_open_status, is_rejection,
                       parse_deadline, split_tasks)

log = logging.getLogger("p2")
GUESS_PREFIX = ("This is a numeric estimation/forecasting question. Build at least two simple independent models from the "
                "numbers given (e.g. a trend/ratio model and a base-rate model). Respect natural ceilings (a count cannot jump far "
                "above the last observed population), adjust for incentives (an early-answer reward shrinks the late share), "
                "state the range of the models, and answer with the central, most likely value as a bare number in the "
                "requested format. Question:\n\n")

_EDIT_TAIL = re.compile(r"\s*\|?\s*edited\s*$", re.I)


def _same_question(a: str, b: str) -> bool:
    norm = lambda t: " ".join(_EDIT_TAIL.sub("", t or "").split()).lower()
    return norm(a) == norm(b)


@dataclass
class Incoming:
    chat_id: int
    msg_id: int
    text: str
    buttons: list = field(default_factory=list)
    edited: bool = False
    forwarded: bool = False
    ts: float = 0.0               # message time (epoch), 0 if unknown
    reply_to: int | None = None   # id of the message this one replies to (the bot's verdicts reply to the answer)


class Gateway(Protocol):
    # chat=None means the @tdsiitmbot private chat; otherwise a bound team group id
    async def send(self, text: str, reply_to: int | None = None, chat: int | None = None) -> None: ...
    async def click(self, msg_id: int, button_text: str) -> bool: ...
    async def notify(self, text: str) -> None: ...
    async def recent(self, limit: int, chat: int | None = None) -> list: ...   # newest bot messages (catch-up)


class P2Engine:
    def __init__(self, cfg, db, agent, gw, *, clock=time.time):
        self.cfg, self.db, self.agent, self.gw, self.now = cfg, db, agent, gw, clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._seen: set[tuple[int, int]] = set()     # (chat_id, msg_id): message ids are per chat
        self.teams: dict[int, str] = {}              # bound team groups: chat_id -> title
        self._ours: set[tuple[int, int]] = set()     # (group, msg_id) we posted: a bot reply to one is OUR verdict
        self._verdict: dict[int, dict] = {}          # chat (0 = bot DM) -> submission still waiting for a verdict
        self._selftest_at = 0.0                      # when we last asked for /test_agent (0 = not waiting)

    async def say(self, text: str) -> None:
        await self.gw.notify(redact(text, self.agent._known_secrets())[:3500])

    async def _post(self, text: str, chat: int | None = None, reply_to: int | None = None):
        mid = await self.gw.send(text, reply_to=reply_to, chat=chat)
        if chat is not None and isinstance(mid, int):
            self._ours.add((chat, mid))
            if len(self._ours) > 300:
                self._ours = set(sorted(self._ours, key=lambda x: x[1])[-150:])
        return mid

    # ---- live health: verdicts, /test_agent, daily self-test -----------------------------
    def _expect_verdict(self, chat: int | None, key: str, title: str, test: bool) -> None:
        self._verdict[chat or 0] = {"key": key, "title": title, "t": self.now(), "test": test}

    async def start_selftest(self, reason: str = "you asked") -> None:
        self._selftest_at = self.now()
        await self.gw.send("/test_agent")
        await self.say(f"🧪 Live test started ({reason}): sent /test_agent to @{self.cfg.bot_username}. "
                       f"I will solve the practice task and tell you the bot's verdict.")

    async def _record_test(self, passed: bool, detail: str) -> None:
        stamp = dt.datetime.fromtimestamp(self.now(), IST).strftime("%d %b %H:%M IST")
        await self.db.p2_put("meta:selftest", title=f"{'PASSED' if passed else 'FAILED'} {stamp}", status="meta")
        if passed:
            await self.say(f"🧪✅ Live test PASSED ({detail}). The agent is online, solving and submitting. Sleep well.")
        else:
            await self.say(f"🧪❌ Live test FAILED: {detail}\nCheck the Railway logs, or send !selftest again.")

    async def watchdog(self) -> None:
        """Runs with every sweep: verdicts that never came, a test that got no task, the daily test, relay reminders."""
        now = self.now()
        for slot, v in list(self._verdict.items()):
            if now - v["t"] >= self.cfg.verdict_wait:
                self._verdict.pop(slot, None)
                if v["test"]:
                    await self._record_test(False, f"no verdict from the bot {int(now - v['t'])}s after submitting.")
                else:
                    await self.say(f"⚠️ No verdict from the bot yet for '{v['title']}' [{v['key']}]. Check it in Telegram.")
        if self._selftest_at and now - self._selftest_at >= self.cfg.verdict_wait:
            self._selftest_at = 0.0
            await self._record_test(False, "the bot sent no practice task after /test_agent (bot down, or my "
                                           "messages are not reaching it).")
        await self._daily_selftest()
        await self._relay_reminders()
        await self._aipipe_watch()

    async def aipipe_line(self) -> str:
        tok = os.getenv("AIPIPE_TOKEN", "").strip()
        if not tok:
            return ""
        from ..llm import aipipe
        bad = aipipe.token_shape(tok)
        if bad:
            return f"AIPipe: ❌ {bad}"
        line = aipipe.describe(await aipipe.usage(tok))
        exp = aipipe.expiry_note(tok, self.now())
        return f"{line}\n{exp}" if exp else line

    async def _aipipe_watch(self) -> None:
        """Every 6 h: warn (at most twice a day) when the AIPipe budget is nearly used up or the token is refused,
        so a student relying on the free budget knows before a task fails at night."""
        if not os.getenv("AIPIPE_TOKEN") or self.now() - getattr(self, "_aipipe_checked", 0) < 6 * 3600:
            return
        self._aipipe_checked = self.now()
        line = await self.aipipe_line()
        if ("❌" in line or "⚠️" in line or "EXPIRED" in line or "expires in" in line) and \
                self.now() - await self.db.get_flag("aipipe_warned") > 12 * 3600:
            await self.db.set_flag("aipipe_warned", int(self.now()))
            await self.say(line)

    async def _daily_selftest(self) -> None:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", self.cfg.selftest_daily or "")
        if not m or await self.db.get_flag("paused"):
            return
        now = dt.datetime.fromtimestamp(self.now(), IST)
        today = int(now.strftime("%Y%m%d"))
        due = now.replace(hour=int(m[1]) % 24, minute=int(m[2]) % 60, second=0, microsecond=0)
        if now >= due and await self.db.get_flag("selftest_day") != today:
            await self.db.set_flag("selftest_day", today)
            await self.start_selftest(f"daily check at {self.cfg.selftest_daily} IST")

    # ---- team groups (bound by the owner) --------------------------------------------
    async def load_teams(self) -> None:
        self.teams = await self.db.team_list()

    def is_team(self, chat_id: int) -> bool:
        return chat_id in self.teams

    async def bind_team(self, chat_id: int, title: str, bot_present: bool = True, auto: bool = False) -> None:
        await self.db.team_put(chat_id, title)
        await self.db.set_flag(f"teamblock:{chat_id}", 0)          # an explicit bind lifts an earlier unbind
        self.teams[chat_id] = title
        warn = "" if bot_present else "\n⚠️ @tdsiitmbot does not seem to be a member of that group."
        how = "Found your P2 team group" if auto else "Bound team group"
        await self.say(f"👥 {how} '{title}'. I act there on @tdsiitmbot's tasks; teammates' messages are only checked for "
                       f"Agent Relay fragment lines. Answers to other team tasks come here as drafts first"
                       f"{'' if not self.cfg.auto_team else ' (AUTO_TEAM=1: sent directly)'}. "
                       f"Wrong group? `!unbindteam {chat_id}` here, then !bindteam inside the right one.{warn}")

    async def unbind_team(self, chat_id: int) -> None:
        title = self.teams.pop(chat_id, None)
        removed = await self.db.team_remove(chat_id)
        await self.db.set_flag(f"teamblock:{chat_id}", 1)          # never auto-bind it again
        await self.say(f"🚫 Unbound team group '{title or chat_id}'." if removed or title else "That group was not bound.")

    # ---- automatic team discovery (no command needed) ---------------------------------
    # Signals, strongest first: the group's name in the bot's private menu ("P2 group: <name> · Registered"),
    # the groups you share with @tdsiitmbot (Telegram "groups in common": never a scan of your chats), and
    # P2 markers in a message the bot itself posts in a group. A group you unbound is never re-bound.
    _P2_GROUP = re.compile(r"(?:P2 group|Your group):\s*(.+?)\s*·", re.I)
    _P2_MARK = re.compile(r"Project 2|Group:\s*\d+/\d+\s+confirmed|/answer@\w+\s+[a-z0-9-]+|Split the Marks", re.I)

    async def expected_team(self) -> str:
        row = await self.db.p2_get("meta:p2group")
        return (row or {}).get("title") or ""

    async def note_menu(self, text: str) -> None:
        m = self._P2_GROUP.search(text or "")
        if m and m[1].strip() != await self.expected_team():
            await self.db.p2_put("meta:p2group", title=m[1].strip(), status="meta")

    async def _blocked(self, chat_id: int) -> bool:
        return bool(await self.db.get_flag(f"teamblock:{chat_id}"))

    async def discover_from_common(self, groups: list[tuple[int, str]]) -> None:
        """Startup: groups shared with the bot. One group, or one whose name matches the menu -> bind it."""
        if not self.cfg.auto_bind_team or self.teams:
            return
        groups = [(cid, t) for cid, t in groups if not await self._blocked(cid)]
        want = (await self.expected_team()).lower()
        pick = [g for g in groups if want and g[1].strip().lower() == want] or (groups if len(groups) == 1 else [])
        if len(pick) == 1:
            return await self.bind_team(pick[0][0], pick[0][1], True, auto=True)
        if len(groups) > 1:
            await self.say("👥 You share several groups with @tdsiitmbot (" + ", ".join(t for _, t in groups[:5]) +
                           "). Type !bindteam inside your P2 team group so I know which one.")

    async def discover_live(self, chat_id: int, title: str, text: str) -> bool:
        """The bot posted in a group that is not bound yet. Bind it only if it is clearly the P2 group."""
        if not self.cfg.auto_bind_team or self.is_team(chat_id) or await self._blocked(chat_id):
            return False
        if not self._P2_MARK.search(text or ""):
            return False                                   # the bot in some other group: ignore
        want = (await self.expected_team()).lower()
        if want and title.strip().lower() != want:
            return False                                   # menu says your P2 group has another name
        if self.teams and not want:
            return False                                   # already have one and nothing confirms a second
        await self.bind_team(chat_id, title, True, auto=True)
        return True

    def _mark(self, chat_id: int) -> str:
        return f"mark:{chat_id}" if self.is_team(chat_id) else "mark"

    # ---- bot messages ---------------------------------------------------------
    async def on_message(self, m: Incoming) -> None:
        sk = (m.chat_id, m.msg_id)
        if not m.edited:
            if sk in self._seen:                        # live push and sweep can both deliver the same message
                return
            self._seen.add(sk)
            if len(self._seen) > 500:
                self._seen = set(sorted(self._seen, key=lambda x: x[1])[-250:])
        try:
            await self._dispatch(m)
        finally:
            flag = self._mark(m.chat_id)
            if not m.edited and m.msg_id > await self.db.get_flag(flag):
                await self.db.set_flag(flag, m.msg_id)            # high-water mark per chat: never moves backwards

    async def sweep(self, reason: str = "periodic") -> int:
        """Catch-up (idea from the Atul Pandey P2 kit): Telegram only pushes to a connected client, so read the bot chat
        (and each bound team group) on start and every few minutes and handle newer messages we never saw. Idempotent:
        the engine submits at most once per task key. The first ever run of a chat starts from NOW and replays nothing."""
        n = await self._sweep_chat(None)
        for cid in list(self.teams):
            n += await self._sweep_chat(cid)
            await self._relay_scan(cid)                  # fragments teammates posted while we were offline
        if n:
            await self.say(f"🔁 Caught up {n} bot message(s) that arrived while I was not listening ({reason}).")
        try:
            await self.watchdog()
        except Exception:
            log.exception("watchdog failed")
        return n

    async def _sweep_chat(self, chat: int | None) -> int:
        msgs = await (self.gw.recent(self.cfg.sweep_limit) if chat is None else self.gw.recent(self.cfg.sweep_limit, chat))
        msgs = sorted(msgs, key=lambda x: x.msg_id)
        if not msgs:
            return 0
        flag = "mark" if chat is None else f"mark:{chat}"
        mark = await self.db.get_flag(flag)
        if mark == 0:
            await self.db.set_flag(flag, msgs[-1].msg_id)
            return 0
        n, cutoff = 0, self.now() - self.cfg.catchup_hours * 3600
        for m in msgs:
            if m.msg_id <= mark or (m.chat_id, m.msg_id) in self._seen:
                continue
            if m.ts and m.ts < cutoff:
                self._seen.add((m.chat_id, m.msg_id))
                await self.db.set_flag(flag, max(m.msg_id, await self.db.get_flag(flag)))
                continue
            n += 1
            await self.on_message(m)
        return n

    async def _dispatch(self, m: Incoming) -> None:
        if m.forwarded:
            return
        if not self.is_team(m.chat_id):
            await self.note_menu(m.text)                 # remember "P2 group: <name>" for team discovery
        p = classify(m.text, m.buttons)
        self._anchor(p, m)
        if p.kind == "task" and p.sub == "relay":
            return await self._relay(m, p)
        if p.kind == "task":
            if p.command == "/test_agent":
                self._selftest_at = 0.0                  # the practice task arrived: the bot heard us
            parts = split_tasks(m.text) if p.command == "/answer" else [m.text]
            if len(parts) > 1:                           # two questions in one message: each with its own slug
                for t in parts:
                    q = classify(t, m.buttons)
                    self._anchor(q, m)
                    if q.kind == "task" and q.slug:
                        await self._task(m, q)
                return
            return await self._task(m, p)
        if self.is_team(m.chat_id) and p.kind != "notice":
            return                                       # never click menus/buttons inside a team group
        if p.kind in ("menu", "open_prompt"):
            return await self._open_policy(m, p)
        await self._feedback(m)

    @staticmethod
    def _anchor(p: Parsed, m: Incoming) -> None:
        """Deadlines are counted from when the BOT sent the message, not when we read it: a "within 10 minutes" task
        caught up 30 minutes late is already expired, and "Deadline: 17 Dec" gets its year from the message date."""
        if p.kind == "task" and m.ts:
            d = parse_deadline(p.text, dt.datetime.fromtimestamp(m.ts, IST))
            if d:
                p.deadline = d

    async def _task(self, m: Incoming, p: Parsed) -> None:
        key = p.key(m.chat_id, m.msg_id)
        async with self._locks.setdefault(key, asyncio.Lock()):      # duplicate/edit events for one task run one at a time
            await self._task_locked(m, p, key)

    async def _task_locked(self, m: Incoming, p: Parsed, key: str) -> None:
        old = await self.db.p2_get(key)
        revised = bool(old and m.edited and old["status"] in ("submitted", "awaiting_owner", "skipped")
                       and not _same_question(old["text"], m.text))
        if old and not revised and old["status"] in ("processing", "submitted", "awaiting_owner", "skipped", "expired"):
            return                                           # once only: never spend a second answer change
        if await self.db.get_flag("paused"):
            await self.db.p2_put(key, chat_id=m.chat_id, msg_id=m.msg_id, title=p.title, sub=p.sub, status="awaiting_owner",
                                 draft="", text=m.text, deadline=p.deadline)
            return await self.say(f"⏸ Paused. Task '{p.title}' [{key}] arrived; use !resume then !retry {key}.")
        await self.db.p2_put(key, chat_id=m.chat_id, msg_id=m.msg_id, title=p.title, sub=p.sub, status="processing",
                             text=m.text, deadline=p.deadline)
        budget = min(self.cfg.task_timeout, 300.0)
        if p.deadline:
            left = p.deadline - self.now() - self.cfg.deadline_margin
            if left < 20:
                await self.db.p2_put(key, status="expired")
                return await self.say(f"⌛ Too late for '{p.title}' [{key}] (deadline passed or <20s left).")
            budget = min(budget, left)
        try:
            value, conf, notes, ok = await self._solve(p, budget)
        except Exception:
            log.exception("solve crashed")
            await self.db.p2_put(key, status="error")
            return await self.say(f"⚠️ Solver crashed on '{p.title}' [{key}]. Please look at it yourself.")
        value = " ".join(str(value).split())
        team = self.is_team(m.chat_id)
        needs_owner = (not ok or conf < self.cfg.min_confidence or find_secrets(value)
                       or (p.sub in ("guess", "group") and not self.cfg.auto_guess)
                       or (p.sub == "general" and not self.cfg.auto_general)
                       or (team and not self.cfg.auto_team)  # answering in front of teammates: owner decides
                       or p.sub == "agreement"                # Split-the-Marks style: never on our own, whatever the flags
                       or revised)                            # an EDITED question: owner decides (a resubmission costs one of the daily changes)
        where = f" in team group '{self.teams[m.chat_id]}'" if team else ""
        if needs_owner:
            await self.db.p2_put(key, status="awaiting_owner", draft=value)
            edit_note = "✏️ The bot EDITED this question; my earlier answer may be stale. " if revised else ""
            return await self.say(f"{edit_note}✋ Draft for '{p.title}' [{key}]{where} ({p.sub}, confidence {conf:.2f}): {value}\n"
                                  f"{'; '.join(notes[:2])}\nReply here with `!send {key}` to submit, or `!skip {key}`.")
        await self._submit(key, value, p.command, p.slug, m.msg_id, p.title, conf, chat=m.chat_id if team else None)

    async def _solve(self, p: Parsed, budget: float):
        hit = solvers.try_solve(p.text)
        if hit and hit[0] == "gitblob":
            return hit[1], 1.0, ["exact solver"], True
        q = (GUESS_PREFIX if p.sub == "guess" else "") + p.text
        hints = await self.db.search_lessons(p.text, 0, self.cfg.memory_scope)
        res = await self.agent.solve(q, budget=budget, hints=hints)
        if hints:
            await self.db.lesson_outcome([h["id"] for h in hints if "id" in h], res.ok and res.confidence >= 0.8)
        return res.answer, res.confidence, res.notes, res.ok

    async def _submit(self, key, value, command, slug, reply_to, title, conf=1.0, chat=None) -> None:
        if command == "/answer":
            # in a group the bot's own template is /answer@<bot>; a bare reply there would also count as an answer
            text = f"/answer@{self.cfg.bot_username} {slug} {value}" if chat is not None else f"/answer {slug} {value}"
        else:
            text = f"/test_agent {value}"
        if find_secrets(text):
            await self.db.p2_put(key, status="awaiting_owner", draft="[withheld]")
            return await self.say(f"🛑 Refused to send '{title}': it looked like a secret.")
        if chat is not None and not self.is_team(chat):
            return await self.say(f"🛑 Not sending '{title}': that group is no longer bound.")
        await self._post(text, chat=chat, reply_to=None if chat is not None else reply_to)
        await self.db.p2_put(key, status="submitted", answer=value)
        self._expect_verdict(chat, key, title, command == "/test_agent")
        where = f" in team group '{self.teams[chat]}'" if chat is not None else ""
        await self.say(f"✅ Submitted '{title}' [{key}]{where}: {value} (confidence {conf:.2f})")

    # ---- Agent Relay (team fragments, fully deterministic: no LLM) ------------------------
    # Observed live: each member gets "Your fragment N: XXXX" privately, shares it in the P2 group, then everyone
    # submits "/answer@tdsiitmbot <slug> 1st-2nd-3rd" in the group. A REPLY to the bot's group message counts as an
    # answer, so the fragment is posted as a plain message, never as a reply.
    async def _relay_load(self, key: str):
        row = await self.db.p2_get(key)
        st = json.loads(row["text"]) if row and row.get("text") else None
        return row, st

    async def _relay_save(self, key: str, st: dict, **f) -> None:
        await self.db.p2_put(key, text=json.dumps(st), sub="relay", **f)

    async def _relay(self, m: Incoming, p: Parsed) -> None:
        key = f"relay:{p.slug}"
        async with self._locks.setdefault(key, asyncio.Lock()):
            row, st = await self._relay_load(key)
            if row and row["status"] in ("submitted", "expired", "skipped"):
                return
            st = st or {"slug": p.slug, "frags": {}, "parts": p.parts, "shared": False, "opened": False}
            in_group = self.is_team(m.chat_id)
            team = m.chat_id if in_group else (row["chat_id"] if row and self.is_team(row["chat_id"] or 0)
                                               else next(iter(self.teams), None))
            if in_group:
                st["group_msg"] = m.msg_id
            if p.fragment:
                st["own"] = list(p.fragment)
                st["frags"][str(p.fragment[0])] = p.fragment[1]
            if p.deadline and p.deadline - self.now() < 20:
                await self._relay_save(key, st, title=p.title, status="expired", deadline=p.deadline, chat_id=team or 0)
                return await self.say(f"⌛ Agent Relay [{key}] arrived too late (deadline passed).")
            await self._relay_save(key, st, title=p.title, status="collecting", deadline=p.deadline,
                                   chat_id=team or 0, msg_id=m.msg_id)
            if team is None:
                if p.fragment:
                    await self.say(f"👥 Agent Relay [{key}]: your fragment {p.fragment[0]} is {p.fragment[1]}, but no team "
                                   "group is bound. Type !bindteam inside your P2 group, then !retry is not needed: "
                                   "I will share it when the next relay message arrives, or share it yourself.")
                return
            if p.fragment and not st["shared"]:
                await self._relay_share(key, st, team)
        await self._relay_scan(team)                         # teammates may have shared before we were told
        await self._relay_check(key)

    async def _relay_share(self, key: str, st: dict, team: int) -> None:
        n, v = st["own"]
        if await self.db.get_flag("paused") or not self.cfg.auto_relay:
            return await self.say(f"✋ Agent Relay [{key}]: your fragment {n} is {v}. Share it in your team group yourself "
                                  f"(AUTO_RELAY is off or I am paused).")
        if not st.get("group_msg") and not st.get("opened"):
            await self._post(f"/open@{self.cfg.bot_username} {st['slug']}", chat=team)
            st["opened"] = True
        missing = self._missing(st)
        ask = f" Please post yours here the same way ({', '.join(missing)})." if missing else ""
        await self._post(f"Agent Relay: my fragment {n} is {v}.{ask}", chat=team)    # plain message, NOT a reply
        st["shared"] = True
        await self._relay_save(key, st)
        await self.say(f"📤 Agent Relay: shared your fragment {n} in '{self.teams.get(team, 'team group')}'.")

    async def on_team_text(self, chat_id: int, text: str) -> None:
        """A non-bot message in a BOUND team group. Only fragment lines matter, only while a relay is open;
        the text is matched by a regex here and never stored, logged or sent to an LLM."""
        if not self.is_team(chat_id):
            return
        hits = FRAGMENT_LINE.findall(text or "")
        if not hits:
            return
        for row in await self.db.p2_list("collecting", 5):           # newest open relay for this group
            if row["sub"] != "relay" or row["chat_id"] != chat_id:
                continue
            key = row["key"]
            async with self._locks.setdefault(key, asyncio.Lock()):
                row, st = await self._relay_load(key)
                if not st or row["status"] != "collecting":
                    return
                own = st.get("own")
                width = len(own[1]) if own else None
                changed = False
                for n, v in hits:
                    n, v = int(n), v.upper()
                    if not 1 <= n <= st["parts"] or (width and len(v) != width) or (own and n == own[0]):
                        continue                                       # out of range, wrong size, or OUR number
                    if st["frags"].get(str(n)) != v:
                        st["frags"][str(n)], changed = v, True         # latest post wins (teammates correct typos)
                if changed:
                    await self._relay_save(key, st)
            if changed:
                await self._relay_check(key)
            return

    async def _relay_scan(self, team: int | None) -> None:
        reader = getattr(self.gw, "team_texts", None)
        if team is None or reader is None:
            return
        for text in reversed(await reader(team, 40)):                   # oldest first, so newer posts win
            await self.on_team_text(team, text)

    async def _relay_check(self, key: str) -> None:
        async with self._locks.setdefault(key, asyncio.Lock()):
            row, st = await self._relay_load(key)
            if not st or row["status"] != "collecting" or len(st["frags"]) < st["parts"]:
                return
            if any(str(i) not in st["frags"] for i in range(1, st["parts"] + 1)):
                return
            answer = "-".join(st["frags"][str(i)] for i in range(1, st["parts"] + 1))
            if not self.cfg.auto_relay or await self.db.get_flag("paused"):
                await self.db.p2_put(key, status="awaiting_owner", draft=answer)
                return await self.say(f"✋ Agent Relay [{key}] has all fragments: {answer}\n`!send {key}` to submit in the group.")
        await self._relay_submit(key, answer)

    async def _relay_submit(self, key: str, answer: str) -> None:
        row, st = await self._relay_load(key)
        team = row["chat_id"] if row else None
        if not team or not self.is_team(team):
            return await self.say(f"🛑 Not sending Agent Relay [{key}]: no bound team group.")
        if row["deadline"] and row["deadline"] < self.now():
            await self.db.p2_put(key, status="expired")
            return await self.say(f"⌛ Agent Relay [{key}]: deadline passed before all fragments arrived.")
        await self._post(f"/answer@{self.cfg.bot_username} {st['slug']} {answer}", chat=team)
        await self.db.p2_put(key, status="submitted", answer=answer)
        self._expect_verdict(team, key, "Agent Relay", False)
        await self.say(f"✅ Agent Relay submitted in '{self.teams.get(team, 'team group')}': {answer}\n"
                       f"Your teammates can see it there too; all three must submit before the deadline.")

    @staticmethod
    def _missing(st: dict) -> list[str]:
        return [str(i) for i in range(1, st["parts"] + 1) if str(i) not in st["frags"]]

    async def _relay_reminders(self) -> None:
        """Once per relay, when under an hour is left and fragments are still missing: one nudge in the group."""
        for row in await self.db.p2_list("collecting", 5):
            if row["sub"] != "relay" or not row["deadline"] or not self.is_team(row["chat_id"] or 0):
                continue
            left = row["deadline"] - self.now()
            if not 0 < left <= 3600:
                continue
            _, st = await self._relay_load(row["key"])
            if not st or st.get("reminded") or not st.get("shared") or not self.cfg.auto_relay:
                continue
            missing = self._missing(st)
            if not missing or await self.db.get_flag("paused"):
                continue
            await self._post(f"Agent Relay {st['slug']}: still waiting for fragment(s) {', '.join(missing)}; "
                             f"about {int(left // 60)} min left. Post them as 'my fragment N is XXXX'.", chat=row["chat_id"])
            st["reminded"] = True
            await self._relay_save(row["key"], st)
            await self.say(f"⏰ Agent Relay [{row['key']}]: reminded the group; still missing {', '.join(missing)}.")

    # ---- menus / open prompts -----------------------------------------------------
    async def _open_policy(self, m: Incoming, p: Parsed) -> None:
        if not self.cfg.auto_open or await self.db.get_flag("paused"):
            return
        for b in m.buttons:
            if not b.lower().startswith("open "):
                continue
            title = b[5:].strip()
            status = p.menu.get(title, "")
            if status and not is_open_status(status):
                continue                                    # already attempted/graded/closed: protect it
            rec = await self.db.p2_get(f"open:{title}")
            if rec and self.now() - rec["updated"] < 6 * 3600:
                continue
            await self.db.p2_put(f"open:{title}", title=title, status="opened")
            if await self.gw.click(m.msg_id, b):
                await self.say(f"📂 Opened '{title}'")

    async def _feedback(self, m: Incoming) -> None:
        team = self.is_team(m.chat_id)
        if team and (m.chat_id, m.reply_to) not in self._ours:
            return                         # in the group the bot also answers teammates: only a reply to OUR post is ours
        bad, good = is_rejection(m.text), is_acceptance(m.text)
        pend = self._verdict.get(m.chat_id if team else 0)
        if pend and (bad or good):
            self._verdict.pop(m.chat_id if team else 0, None)
            secs = int(self.now() - pend["t"])
            if pend["test"]:
                return await self._record_test(good, f"bot said: {' '.join(m.text.split())[:160]} ({secs}s)"
                                               if good else f"the bot replied: {m.text[:300]}")
            if good:
                return await self.say(f"✔️ Bot accepted '{pend['title']}' [{pend['key']}] ({secs}s).")
            return await self.say(f"❌ Bot feedback on '{pend['title']}' [{pend['key']}]: {m.text[:300]}\n"
                                  f"I will not resubmit automatically (answer changes are limited). "
                                  f"`!retry {pend['key']}` to try again.")
        if not bad:
            return
        for q in await self.db.p2_list("submitted", 15):
            slug = q["key"].split(":", 1)[-1] if q["key"].startswith(("slug:", "relay:")) else None
            if slug and slug in m.text.lower():
                return await self.say(f"❌ Bot feedback on '{q['title']}' [{q['key']}]: {m.text[:300]}\n"
                                      f"I will not resubmit automatically (answer changes are limited). `!retry {q['key']}` to try again.")

    # ---- owner commands (your Saved Messages) -----------------------------------------
    async def on_owner(self, text: str) -> None:
        cmd, _, arg = text.strip().partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        if cmd == "!help":
            return await self.say("!status !stop !resume !list !send <key> !skip <key> !retry <key> !selftest !games !teams "
                                  "!unbindteam <id>\n!selftest (or /test_agent sent to the bot yourself) = live test: "
                                  "I solve the practice task and report 🧪✅ PASSED or 🧪❌ FAILED.\n"
                                  "In your team group: type !bindteam (or !unbindteam) once.")
        if cmd == "!status":
            aw = len(await self.db.p2_list("awaiting_owner")); sub = len(await self.db.p2_list("submitted"))
            paused = "PAUSED" if await self.db.get_flag("paused") else "running"
            last = ((await self.db.p2_get("meta:selftest")) or {}).get("title") or "never (send !selftest)"
            daily = f", daily at {self.cfg.selftest_daily} IST" if self.cfg.selftest_daily else ""
            ai = await self.aipipe_line()
            return await self.say(f"Status: {paused}. Submitted: {sub}. Awaiting you: {aw}. Team groups: {len(self.teams)}. "
                                  f"Last live test: {last}{daily}. Providers: {self.agent.llm.health()}"
                                  + (f"\n{ai}" if ai else ""))
        if cmd == "!teams":
            return await self.say("\n".join(f"{cid}: {t}" for cid, t in self.teams.items())
                                  or "No team group bound. Type !bindteam inside your P2 team group.")
        if cmd == "!unbindteam":
            if not arg.lstrip("-").isdigit():
                return await self.say("Usage: !unbindteam <id from !teams>")
            return await self.unbind_team(int(arg))
        if cmd == "!stop":
            await self.db.set_flag("paused", 1); return await self.say("⏸ Paused. Nothing will be opened or sent.")
        if cmd == "!resume":
            await self.db.set_flag("paused", 0); return await self.say("▶️ Resumed.")
        if cmd == "!list":
            rows = await self.db.p2_list("awaiting_owner")
            return await self.say("\n".join(f"{r['key']}: {r['title']} -> {r['draft']}" for r in rows) or "Nothing waiting.")
        if cmd == "!selftest":
            return await self.start_selftest()
        if cmd == "!games":
            await self.gw.send("/games"); return
        q = await self.db.p2_get(arg) if arg else None
        if cmd in ("!send", "!skip", "!retry") and not q:
            return await self.say("Unknown key. Use !list.")
        if cmd == "!skip":
            await self.db.p2_put(arg, status="skipped"); return await self.say(f"Skipped {arg}.")
        if cmd == "!send":
            if q["status"] != "awaiting_owner" or not q["draft"]:
                return await self.say("Nothing drafted for that key.")
            if arg.startswith("relay:"):
                return await self._relay_submit(arg, q["draft"])
            command = "/answer" if arg.startswith("slug:") else "/test_agent"
            slug = arg.split(":", 1)[1] if arg.startswith("slug:") else None
            # group ids are negative: a draft from a group goes back to that group, or nowhere if it was unbound
            chat = q["chat_id"] if (q["chat_id"] or 0) < 0 else None
            return await self._submit(arg, q["draft"], command, slug, q["msg_id"], q["title"], chat=chat)
        if cmd == "!retry":
            if arg.startswith("relay:"):
                return await self.say("Agent Relay retries itself as fragments arrive; check !list.")
            if not q["text"]:
                return await self.say("No stored task text for that key.")
            await self.db.p2_put(arg, status="new")
            return await self._dispatch(Incoming(q["chat_id"], q["msg_id"], q["text"]))   # explicit owner retry bypasses the duplicate filter
        await self.say("Unknown command. !help")
