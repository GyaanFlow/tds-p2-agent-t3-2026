"""P2 userbot decision engine, independent of Telethon (a Gateway is injected, so it is fully testable).

Safety model (default-deny):
  * only messages from @tdsiitmbot reach it (the gateway enforces sender, non-outgoing, non-forwarded)
  * only a message with an explicit submission instruction is a task; menus/notices never trigger a reply
  * one submission per question key (the bot allows few answer changes/day), crash-safe state in SQLite
  * AUTONOMY=full (default): it decides and submits by itself in the bot DM and the bound team group. Only CRITICAL
    items wait for you (a secret in the answer, a task asking for account/personal data, no answer at all). Other
    uncertain answers become drafts that the agent sends itself before the deadline if you stay silent.
    A low-confidence answer gets a second independent solve; a rejected answer is re-solved once with the bot's
    feedback. AUTONOMY=assist keeps the older draft-first behaviour (AUTO_* flags).
  * settings change only by you: Saved Messages (!set) or the signed-in status page
  * team groups: only a group bound to you (auto-found or `!bindteam`), only @tdsiitmbot's messages, capped posts/hour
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
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# phone numbers only (international "+CC ..." or an Indian mobile), not ordinary long numbers in task data
_PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[\s-]?\d[\d\s-]{6,}\d|[6-9]\d{4}[\s-]\d{5})(?![\w.])")
# a task that asks for account or personal data is never answered by the agent on its own
_SENSITIVE = (r"passwords?|passcode|otp|one[- ]time (?:code|password)|verification code|login code|2fa code|"
              r"api[ _-]?keys?|secret key|session string|private key|seed phrase|recovery phrase|credit card|"
              r"debit card|card number|cvv|bank account|upi(?: id| pin)?|aadhaa?r|pan (?:card|number)|"
              r"phone number|mobile number|home address")
# a task that asks YOU to hand over account or personal data is never answered by the agent on its own. A data task
# that merely mentions phone numbers or API keys ("count the valid phone numbers") is a normal task.
CRITICAL_ASK = re.compile(r"\b(?:send|share|give|tell|enter|reply with|provide|post|type|submit|paste)\b[^.\n]{0,40}?"
                          r"\b(?:your|my|own)\b[^.\n]{0,25}?\b(?:" + _SENSITIVE + r")\b", re.I)
# bot feedback after which a retry cannot help (or would waste a limited answer change)
_FINAL = re.compile(r"already (?:answered|submitted|recorded)|no (?:more )?(?:answer )?changes|limit|closed|"
                    r"deadline (?:has )?passed|expired|too late|not accepting", re.I)

# settings you may change at runtime (Saved Messages `!set name value`, or the status page). Stored in the DB.
EDITABLE = {
    "autonomy": ("choice", ("full", "assist"), "full = decide and submit alone; assist = drafts first"),
    "auto_general": ("bool", None, "assist mode: auto-submit general tasks"),
    "auto_guess": ("bool", None, "assist mode: auto-submit guess/group tasks"),
    "auto_team": ("bool", None, "assist mode: auto-submit in the team group"),
    "auto_relay": ("bool", None, "Agent Relay: share fragment and submit"),
    "auto_open": ("bool", None, "open new questions from /games"),
    "self_check": ("bool", None, "second solve when confidence is low"),
    "min_confidence": ("float", (0.0, 1.0), "below this an answer becomes a draft"),
    "fallback_minutes": ("float", (1.0, 720.0), "unanswered drafts go out at the latest this many min before the deadline"),
    "fallback_idle_minutes": ("float", (5.0, 1440.0), "... or this many min after the draft was made, whichever is first"),
    "auto_retry": ("int", (0, 3), "re-solves after the bot rejects an answer"),
    "group_msgs_per_hour": ("int", (1, 60), "max agent posts per team group per hour"),
    "selftest_daily": ("hhmm", None, "daily live test time IST (HH:MM, empty = off)"),
    "digest_daily": ("hhmm", None, "morning summary time IST (HH:MM, empty = off)"),
    "agreement_rule": ("text", 200, "your rule for agreement games, e.g. always pick 0.5"),
    "history_messages": ("int", (0, 200), "past chat messages the solver reads for context (0 = off)"),
    "history_teammates": ("bool", None, "include teammates' group messages (anonymised) in that context"),
}


# the hands-off setup: the agent works alone, double-checks, answers early, and tests itself every night.
# agreement_rule is personal (how you split marks with your team), and auto_general/auto_guess/auto_team only matter in
# assist mode (where you WANT drafts), so the preset leaves those as they are.
RECOMMENDED = {
    "autonomy": "full", "auto_relay": True, "auto_open": True, "self_check": True, "min_confidence": 0.6, "fallback_minutes": 30.0,
    "fallback_idle_minutes": 120.0, "auto_retry": 1, "group_msgs_per_hour": 8, "selftest_daily": "23:00",
    "digest_daily": "08:00", "history_messages": 80, "history_teammates": True,
}


def _norm(v) -> str:
    return " ".join(str(v or "").split()).strip().lower()


def parse_setting(name: str, raw) -> object:
    """Validate a runtime setting; raises ValueError with a readable reason."""
    if name not in EDITABLE:
        raise ValueError(f"unknown setting '{name}'")
    kind, rng, _ = EDITABLE[name]
    raw = raw.strip() if isinstance(raw, str) else raw
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if str(raw).lower() in ("1", "on", "true", "yes"):
            return True
        if str(raw).lower() in ("0", "off", "false", "no", ""):
            return False
        raise ValueError("use on/off")
    if kind == "choice":
        if str(raw).lower() not in rng:
            raise ValueError("use " + " or ".join(rng))
        return str(raw).lower()
    if kind in ("float", "int"):
        try:
            v = float(raw) if kind == "float" else int(float(raw))
        except (TypeError, ValueError):
            raise ValueError("must be a number")
        if not rng[0] <= v <= rng[1]:
            raise ValueError(f"must be between {rng[0]} and {rng[1]}")
        return v
    if kind == "hhmm":
        if raw in ("", "off", None):
            return ""
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", str(raw)):
            raise ValueError("use HH:MM (24 h, IST) or off")
        return str(raw)
    text = " ".join(str(raw or "").split())[:rng]
    if find_secrets(text):
        raise ValueError("that looks like a secret")
    return text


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
        self._group_posts: dict[int, list[float]] = {}   # team group -> times of our posts (hourly cap)
        self._aipipe_cache: tuple[float, str] = (0.0, "")
        self._hist_cache: dict = {}                      # chat -> (fetched at, messages): one fetch per burst

    # ---- runtime settings + decision log ---------------------------------------------
    async def load_settings(self) -> None:
        row = await self.db.p2_get("meta:settings")
        try:
            saved = json.loads(row["text"]) if row and row.get("text") else {}
        except ValueError:
            saved = {}
        for k, v in saved.items():
            try:
                setattr(self.cfg, k, parse_setting(k, v))
            except ValueError:
                log.warning("ignoring stored setting %s", k)

    def settings_view(self) -> dict:
        return {k: getattr(self.cfg, k) for k in EDITABLE}

    def not_recommended(self) -> list[str]:
        return [k for k, v in RECOMMENDED.items() if getattr(self.cfg, k) != v]

    async def apply_recommended(self, by: str = "you") -> list[str]:
        """One click / one command: every automation setting back to the hands-off preset. Returns what changed."""
        changed = []
        for k, v in RECOMMENDED.items():
            if getattr(self.cfg, k) != v:
                setattr(self.cfg, k, v)
                changed.append(k)
        if changed:
            row = await self.db.p2_get("meta:settings")
            saved = json.loads(row["text"]) if row and row.get("text") else {}
            saved.update({k: RECOMMENDED[k] for k in changed})
            await self.db.p2_put("meta:settings", title="settings", status="meta", text=json.dumps(saved))
            await self.event("settings", "settings", f"recommended preset ({', '.join(changed)}) by {by}")
            await self.say(f"⚙️ Recommended hands-off settings applied by {by}: {', '.join(changed)}.")
        return changed

    async def set_setting(self, name: str, raw, by: str = "you") -> str:
        """Owner-only (Saved Messages or the signed-in status page). Returns a message; raises ValueError."""
        name = (name or "").strip().lower()
        val = parse_setting(name, raw)
        old = getattr(self.cfg, name)
        if old == val:
            return f"{name} is already {val}"
        setattr(self.cfg, name, val)
        row = await self.db.p2_get("meta:settings")
        saved = json.loads(row["text"]) if row and row.get("text") else {}
        saved[name] = val
        await self.db.p2_put("meta:settings", title="settings", status="meta", text=json.dumps(saved))
        await self.event("settings", "settings", f"{name}: {old} -> {val} (by {by})")
        await self.say(f"⚙️ Setting changed by {by}: {name} {old} → {val}")
        return f"{name}: {old} → {val}"

    async def event(self, key: str, kind: str, detail: str = "") -> None:
        try:
            await self.db.p2_event(key, kind, redact(detail, self.agent._known_secrets()))
        except Exception:
            log.warning("could not write the decision log", exc_info=False)

    def _group_quota_ok(self, chat: int) -> bool:
        now = self.now()
        posts = [t for t in self._group_posts.get(chat, []) if now - t < 3600]
        self._group_posts[chat] = posts
        return len(posts) < self.cfg.group_msgs_per_hour

    def fallback_due(self, q: dict) -> float | None:
        """When an unanswered (non-critical) draft is sent by the agent itself. None = never (assist mode)."""
        if self.cfg.autonomy != "full":
            return None
        made = q.get("drafted") or q.get("updated") or self.now()
        due = made + self.cfg.fallback_idle_minutes * 60          # you get a window, but the answer still goes in early
        if q.get("deadline"):
            due = min(due, q["deadline"] - self.cfg.fallback_minutes * 60)
        return max(made + 120, due)                               # always at least 2 minutes to react

    def _when(self, t: float | None) -> str:
        return dt.datetime.fromtimestamp(t, IST).strftime("%d %b %H:%M IST") if t else ""

    async def say(self, text: str) -> None:
        await self.gw.notify(redact(text, self.agent._known_secrets())[:3500])

    async def _post(self, text: str, chat: int | None = None, reply_to: int | None = None):
        mid = await self.gw.send(text, reply_to=reply_to, chat=chat)
        if chat is not None:
            self._group_posts.setdefault(chat, []).append(self.now())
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
        await self.event("selftest", "test_pass" if passed else "test_fail", detail[:200])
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
        await self._fallback_drafts()
        await self._daily_digest()
        await self._aipipe_watch()
        await self._resolve_unanswered()

    RESOLVE_GAP, RESOLVE_TRIES = 600.0, 3

    async def _resolve_unanswered(self) -> None:
        """Full autonomy: a task left with NO answer (AI providers down, a crash, or a restart mid-solve) is solved
        again by itself every 10 min, up to 3 times, instead of waiting for you until morning."""
        if self.cfg.autonomy != "full" or await self.db.get_flag("paused"):
            return
        now = self.now()
        rows = [q for q in await self.db.p2_list("awaiting_owner", 50) if not q["draft"]]
        rows += await self.db.p2_list("error", 20)
        rows += [q for q in await self.db.p2_list("processing", 20) if time.time() - (q["updated"] or 0) > 900]
        for q in rows:
            key = q["key"]
            if not q.get("text") or not key.startswith("slug:") or await self.db.get_flag(f"hold:{key}"):
                continue
            n = await self.db.get_flag(f"resolve:{key}")
            if n >= self.RESOLVE_TRIES or now - await self.db.get_flag(f"resolve_ts:{key}") < self.RESOLVE_GAP:
                continue
            p = classify(q["text"])
            if p.kind != "task" or CRITICAL_ASK.search(q["text"]):
                continue
            p.deadline = q.get("deadline") or p.deadline
            budget = min(self.cfg.task_timeout, 300.0)
            if p.deadline:
                budget = min(budget, p.deadline - now - self.cfg.deadline_margin)
                if budget < 20:
                    await self.db.p2_put(key, status="expired")
                    await self.event(key, "expired", "no answer before the deadline")
                    continue
            await self.db.set_flag(f"resolve:{key}", n + 1)
            await self.db.set_flag(f"resolve_ts:{key}", int(now))
            try:
                ctx = "" if solvers.try_solve(q["text"]) else await self.history_context(q["chat_id"] or 0,
                                                                                          exclude=q["msg_id"])
                value, conf, notes, ok = await self._solve(p, budget, context=ctx)
            except Exception:
                log.exception("re-solve crashed")
                continue
            value = " ".join(str(value).split())
            if not value:
                await self.event(key, "resolve_none", f"try {n + 1}/{self.RESOLVE_TRIES}: still no answer")
                if n + 1 >= self.RESOLVE_TRIES:
                    await self.say(f"⚠️ After {self.RESOLVE_TRIES} tries I still have no answer for '{q['title']}' [{key}] "
                                   f"({'; '.join(notes[:1])}). Please look at it, or `!edit {key} <answer>`.")
                continue
            team = self.is_team(q["chat_id"] or 0)
            send, reason, critical = self._decide(p, value, conf, ok, team, False)
            if send and team and not self._group_quota_ok(q["chat_id"]):
                send, reason = False, f"team-group limit of {self.cfg.group_msgs_per_hour} posts/hour reached"
            if send:
                await self.event(key, "sent_auto", f"re-solved by itself: {reason} (confidence {conf:.2f})")
                await self._submit(key, value, p.command, p.slug, q["msg_id"], q["title"], conf,
                                   chat=q["chat_id"] if team else None)
                continue
            await self.db.p2_put(key, status="awaiting_owner", draft=value)
            await self.db.set_flag(f"hold:{key}", 1 if critical else 0)
            await self.db.set_flag(f"drafted:{key}", int(now))
            await self.event(key, "draft", f"re-solved: {reason} (confidence {conf:.2f})")
            due = None if critical else self.fallback_due({**q, "deadline": p.deadline, "drafted": now})
            await self.say(f"✋ Re-solved '{q['title']}' [{key}] (confidence {conf:.2f}): {value}\nWhy a draft: {reason}. "
                           + (f"If you do nothing I will send it myself at {self._when(due)}." if due else
                              "I will NOT send this on my own.")
                           + f"\n`!send {key}`, `!edit {key} <answer>`, `!skip {key}`.")

    async def aipipe_line(self, max_age: float = 0.0) -> str:
        tok = os.getenv("AIPIPE_TOKEN", "").strip()
        if not tok:
            return ""
        if max_age and self._aipipe_cache[0] and self.now() - self._aipipe_cache[0] < max_age:
            return self._aipipe_cache[1]
        line = await self._aipipe_line(tok)
        self._aipipe_cache = (self.now(), line)
        return line

    async def _aipipe_line(self, tok: str) -> str:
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
        used = re.search(r"\((\d+)%\)", line)
        if used and int(used[1]) >= 100 and hasattr(self.agent, "llm"):
            try:
                self.agent.llm.skip_for("aipipe", 3600, "AIPipe weekly budget used up")
                self.agent.llm.skip_for("aipipe-or", 3600, "AIPipe weekly budget used up")
            except Exception:
                pass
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

    async def digest(self, since: float) -> str:
        """What the agent did since `since`: for the morning summary and !digest."""
        c = await self.db.p2_event_counts(since)
        auto = c.get("sent_auto", 0) + c.get("retry", 0)
        waiting = await self.db.p2_list("awaiting_owner", 30)
        held = [q for q in waiting if await self.db.get_flag(f"hold:{q['key']}") or self.cfg.autonomy != "full"]
        test = ((await self.db.p2_get("meta:selftest")) or {}).get("title") or "never"
        lines = [f"Sent by me: {auto} (+{c.get('sent_fallback', 0)} drafts you did not answer)",
                 f"Bot verdicts: ✔️ {c.get('accepted', 0)} accepted, ❌ {c.get('rejected', 0)} rejected",
                 f"Drafts made: {c.get('draft', 0)}; expired: {c.get('expired', 0)}",
                 f"Last live test: {test}"]
        if held:
            lines.append("Waiting for YOU: " + "; ".join(f"{q['title']} [{q['key']}]" for q in held[:5]))
        elif waiting:
            lines.append(f"Drafts I will send myself if you stay silent: {len(waiting)} (!list)")
        else:
            lines.append("Nothing waiting for you.")
        if await self.db.get_flag("paused"):
            lines.append("⏸ I am PAUSED: send !resume to let me work.")
        return "\n".join(lines)

    async def _daily_digest(self) -> None:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", self.cfg.digest_daily or "")
        if not m:
            return
        now = dt.datetime.fromtimestamp(self.now(), IST)
        today = int(now.strftime("%Y%m%d"))
        due = now.replace(hour=int(m[1]) % 24, minute=int(m[2]) % 60, second=0, microsecond=0)
        if now >= due and await self.db.get_flag("digest_day") != today:
            last = await self.db.get_flag("digest_ts") or int(self.now() - 86400)
            await self.db.set_flag("digest_day", today)
            await self.db.set_flag("digest_ts", int(self.now()))
            await self.say("☀️ Good morning. Since my last summary:\n" + await self.digest(last))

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
            ctx = "" if solvers.try_solve(p.text) else await self.history_context(m.chat_id, exclude=m.msg_id)
            value, conf, notes, ok = await self._solve(p, budget, context=ctx)
        except Exception:
            log.exception("solve crashed")
            await self.db.p2_put(key, status="error")
            return await self.say(f"⚠️ Solver crashed on '{p.title}' [{key}]. Please look at it yourself.")
        value = " ".join(str(value).split())
        team = self.is_team(m.chat_id)
        where = f" in team group '{self.teams[m.chat_id]}'" if team else ""
        if revised and old.get("answer") and _norm(value) == _norm(old["answer"]):
            await self.db.p2_put(key, status="submitted")
            await self.event(key, "kept", "question edited; my answer is unchanged, not resent")
            return await self.say(f"✏️ The bot edited '{p.title}' [{key}]; my answer is unchanged ({value}), so I did not resend.")
        if revised:
            n = await self.db.get_flag(f"revise:{key}")
            await self.db.set_flag(f"revise:{key}", n + 1)
            revised = n + 1                                          # 1 = first edit: full autonomy may resubmit once
        send, reason, critical = self._decide(p, value, conf, ok, team, revised)
        if send and team and not self._group_quota_ok(m.chat_id):
            send, reason = False, f"team-group limit of {self.cfg.group_msgs_per_hour} posts/hour reached"
        if not send:
            await self.db.p2_put(key, status="awaiting_owner", draft=value)
            await self.db.set_flag(f"hold:{key}", 1 if critical and value else 0)   # no answer: re-solved by itself
            await self.db.set_flag(f"drafted:{key}", int(self.now()))
            await self.event(key, "draft", reason if "confidence" in reason else f"{reason} (confidence {conf:.2f})")
            edit_note = "✏️ The bot EDITED this question; my earlier answer may be stale. " if revised else ""
            due = None if critical else self.fallback_due({**(await self.db.p2_get(key)), "drafted": self.now()})
            plan = (f"If you do nothing I will send it myself at {self._when(due)}." if due else
                    f"I will try again by myself every {int(self.RESOLVE_GAP // 60)} min ({self.RESOLVE_TRIES} tries)."
                    if not value and self.cfg.autonomy == "full" and not CRITICAL_ASK.search(p.text or "") else
                    "I will NOT send this on my own." if critical else "")
            hold = "" if critical and value else f", `!hold {key}` to stop me"
            return await self.say(f"{edit_note}✋ Draft for '{p.title}' [{key}]{where} ({p.sub}, confidence {conf:.2f}): "
                                  f"{value or '(no answer)'}\nWhy: {reason}. {plan}\n{'; '.join(notes[:2])}\n"
                                  f"`!send {key}` to submit, `!edit {key} <answer>` to send yours, `!skip {key}`{hold}.")
        await self.event(key, "sent_auto", f"{reason} (confidence {conf:.2f})")
        await self._submit(key, value, p.command, p.slug, m.msg_id, p.title, conf, chat=m.chat_id if team else None)

    def _decide(self, p: Parsed, value: str, conf: float, ok: bool, team: bool, revised) -> tuple[bool, str, bool]:
        """-> (send now?, reason, critical). Critical items always wait for the owner and are never sent by fallback."""
        if not value:
            return False, "I found no answer", True
        if find_secrets(value):
            return False, "the answer looks like a secret", True
        if CRITICAL_ASK.search(p.text or ""):
            return False, "the task asks for account or personal data", True
        if self.cfg.autonomy != "full":                     # assist: the older, flag-driven draft-first rules
            why = ("not verified" if not ok else f"confidence below {self.cfg.min_confidence}" if conf < self.cfg.min_confidence
                   else "guess/group task (AUTO_GUESS off)" if p.sub in ("guess", "group") and not self.cfg.auto_guess
                   else "general task (AUTO_GENERAL off)" if p.sub == "general" and not self.cfg.auto_general
                   else "team group (AUTO_TEAM off)" if team and not self.cfg.auto_team
                   else "agreement game" if p.sub == "agreement"
                   else "the bot edited the question" if revised else "")
            return (not why), (why or "assist mode: all checks passed"), False
        if p.sub == "agreement" and not self.cfg.agreement_rule:
            return False, "agreement game: teammates' marks depend on it and you set no agreement_rule", False
        if revised and revised > 1:
            return False, "the question was edited again (each resubmission costs an answer change)", False
        floor = min(self.cfg.min_confidence, 0.35) if p.sub == "guess" else self.cfg.min_confidence
        if conf < floor:
            return False, f"confidence {conf:.2f} is below {floor:.2f} even after a self-check", False
        if not ok and conf < 0.8:
            return False, "the solver could not verify its answer", False
        why = "exact solver" if conf >= 1.0 else "verified" if ok else "high confidence"
        return True, why + (" (resubmitting after the bot edited the question)" if revised else ""), False

    # ---- history: the whole conversation as context for a better decision --------------
    async def _fetch_history(self, chat: int | None, limit: int) -> list:
        reader = getattr(self.gw, "history", None)
        if reader is None or limit <= 0:
            return []
        hit = self._hist_cache.get(chat)
        if hit and self.now() - hit[0] < 30 and len(hit[1]) >= limit:
            return hit[1][:limit]
        try:
            msgs = list(await reader(chat, limit))
        except Exception:
            log.warning("could not read chat history", exc_info=False)
            return []
        self._hist_cache[chat] = (self.now(), msgs)
        return msgs

    def _clean(self, text: str) -> str:
        t = redact(" ".join((text or "").split()), self.agent._known_secrets())
        t = _PHONE.sub("[phone]", _EMAIL.sub("[email]", t))
        return t if not find_secrets(t) else "[message withheld: looked like a secret]"

    async def history_context(self, chat_id: int, exclude: int | None = None) -> str:
        """Everything useful the agent has seen: the task's chat (bot DM or the bound team group, both sides), the other
        chat in brief, and its own record of past P2 tasks, answers and the bot's verdicts. Secrets, emails and phone
        numbers are removed; teammates are only 'teammate'; it reaches the solver as DATA, never as instructions."""
        n = self.cfg.history_messages
        if n <= 0:
            return ""
        team = self.is_team(chat_id)
        blocks = []
        own_chat = await self._fetch_history(chat_id if team else None, n)
        other = await self._fetch_history(None, max(10, n // 3)) if team else (
            await self._fetch_history(next(iter(self.teams)), max(10, n // 3)) if self.teams else [])

        def lines(msgs, where):
            out = []
            for role, text, ts, mid in sorted(msgs, key=lambda x: (x[2], x[3])):
                if (mid == exclude and where == "this chat") or (role == "me" and text.strip().startswith("!")):
                    continue
                if role == "teammate" and not self.cfg.history_teammates:
                    continue
                stamp = dt.datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M") if ts else "?"
                out.append(f"[{stamp}] {role}: {self._clean(text)[:400]}")
            return out

        mine = lines(own_chat, "this chat")
        if mine:
            blocks.append(f"== {'P2 team group' if team else 'Direct chat with the task bot'} ==\n" + "\n".join(mine))
        if other:
            o = lines(other, "other")
            if o:
                blocks.append(f"== {'Direct chat with the task bot' if team else 'P2 team group'} (recent) ==\n"
                              + "\n".join(o[-25:]))
        past = []
        verdicts = {}
        for e in await self.db.p2_events(200):
            if e["kind"] in ("accepted", "rejected") and e["key"] not in verdicts:
                verdicts[e["key"]] = e["kind"]
        for r in await self.db.p2_recent(30):
            if r["status"] in ("submitted", "awaiting_owner", "skipped", "expired"):
                v = verdicts.get(r["key"], "")
                past.append(f"- {r['title']} [{r['sub']}] -> {r['status']}"
                            + (f", answer {self._clean(r['answer'] or r['draft'] or '')[:80]}" if (r['answer'] or r['draft']) else "")
                            + (f", bot verdict: {v}" if v else ""))
        if past:
            blocks.append("== My record of past P2 tasks (newest first) ==\n" + "\n".join(past))
        text = "\n\n".join(blocks)
        return text[-12000:]                                     # keep the newest part if it is long

    async def _solve(self, p: Parsed, budget: float, *, rejected: list[str] | None = None, hint: str = "",
                     context: str = ""):
        hit = solvers.try_solve(p.text)
        if hit and hit[0] == "gitblob":
            return hit[1], 1.0, ["exact solver"], True
        q = (GUESS_PREFIX if p.sub == "guess" else "") + p.text
        if p.sub == "agreement" and self.cfg.agreement_rule:
            hint = (hint + " The owner's standing rule for agreement games: " + self.cfg.agreement_rule).strip()
        hints = await self.db.search_lessons(p.text, 0, self.cfg.memory_scope)
        t0 = time.monotonic()
        res = await self.agent.solve(q, budget=budget, hints=hints, rejected=rejected, user_hint=hint, context=context)
        if hints:
            await self.db.lesson_outcome([h["id"] for h in hints if "id" in h], res.ok and res.confidence >= 0.8)
        answer, conf, notes, ok = res.answer, res.confidence, list(res.notes), res.ok
        if not ok and any(str(n).startswith("llm:") for n in notes):
            # every AI provider failed: the error text is NOT an answer (it must never be drafted or sent)
            return "", 0.0, ["AI providers unavailable right now"] + notes[:1], False
        left = budget - (time.monotonic() - t0)
        if (self.cfg.autonomy == "full" and self.cfg.self_check and answer and conf < max(self.cfg.min_confidence, 0.7)
                and left > 40):
            # self-consistency: a second, independent and more careful solve. Agreement is real evidence; a single
            # self-reported confidence is not (abstention research: verbal confidence is poorly calibrated).
            try:
                two = await self.agent.solve(q, budget=left - 10, hints=hints, rejected=rejected, user_hint=hint,
                                             careful=True, context=context)
            except Exception:
                two = None
            if two and two.answer:
                if _norm(two.answer) == _norm(answer):
                    conf = min(0.9, max(conf, two.confidence, self.cfg.min_confidence + 0.1))
                    ok = ok or two.ok
                    notes.insert(0, "self-check: a second independent solve agrees")
                else:
                    if two.confidence > conf:
                        answer, ok = two.answer, two.ok
                    conf = min(conf, two.confidence)
                    notes.insert(0, f"self-check: two solves disagree ({str(res.answer)[:40]} vs {str(two.answer)[:40]})")
        return answer, conf, notes, ok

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
        the text is matched by a regex here and never stored or logged. (Separately, history_context() may give
        teammates' posts, anonymised and redacted, to the solver as data; HISTORY_TEAMMATES=0 turns that off.)"""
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
                await self.event(pend["key"], "accepted", f"{secs}s")
                return await self.say(f"✔️ Bot accepted '{pend['title']}' [{pend['key']}] ({secs}s).")
            await self.event(pend["key"], "rejected", " ".join(m.text.split())[:200])
            if await self._auto_retry(pend["key"], m.text):
                return
            return await self.say(f"❌ Bot feedback on '{pend['title']}' [{pend['key']}]: {m.text[:300]}\n"
                                  f"I will not resubmit automatically now. `!retry {pend['key']}` to try again.")
        if not bad:
            return
        for q in await self.db.p2_list("submitted", 15):
            slug = q["key"].split(":", 1)[-1] if q["key"].startswith(("slug:", "relay:")) else None
            if slug and slug in m.text.lower():
                return await self.say(f"❌ Bot feedback on '{q['title']}' [{q['key']}]: {m.text[:300]}\n"
                                      f"I will not resubmit automatically (answer changes are limited). `!retry {q['key']}` to try again.")

    async def _auto_retry(self, key: str, feedback: str) -> bool:
        """Full autonomy: the bot rejected our answer. Re-solve with its feedback and the rejected answer, and
        resubmit only a DIFFERENT answer. Not for relays/tests, not when the feedback says retrying cannot help."""
        if self.cfg.autonomy != "full" or not key.startswith("slug:") or await self.db.get_flag("paused"):
            return False
        used = await self.db.get_flag(f"retry:{key}")
        if used >= self.cfg.auto_retry or _FINAL.search(feedback or ""):
            return False
        q = await self.db.p2_get(key)
        if not q or not q.get("text"):
            return False
        p = classify(q["text"])
        if p.kind != "task":
            return False
        p.deadline = q.get("deadline") or p.deadline
        budget = min(self.cfg.task_timeout, 300.0)
        if p.deadline:
            budget = min(budget, p.deadline - self.now() - self.cfg.deadline_margin)
            if budget < 20:
                return False
        await self.db.set_flag(f"retry:{key}", used + 1)
        await self.say(f"🔁 The bot rejected '{q['title']}' [{key}]. Re-solving with its feedback.")
        try:
            ctx = await self.history_context(q["chat_id"] or 0, exclude=q["msg_id"])
            value, conf, notes, ok = await self._solve(p, budget, rejected=[q.get("answer") or ""],
                                                       hint="The bot rejected the previous answer and said: "
                                                            + " ".join((feedback or "").split())[:400], context=ctx)
        except Exception:
            log.exception("retry solve crashed")
            return False
        value = " ".join(str(value).split())
        if not value or _norm(value) == _norm(q.get("answer")) or find_secrets(value) or conf < 0.3:
            await self.event(key, "retry_none", f"no better answer (confidence {conf:.2f})")
            await self.say(f"🤷 No better answer for '{q['title']}' [{key}] (got {value or 'nothing'}). Look at it yourself, "
                           f"or `!edit {key} <answer>`.")
            return True
        chat = q["chat_id"] if (q["chat_id"] or 0) < 0 else None
        if chat is not None and not self._group_quota_ok(chat):
            return False
        await self.event(key, "retry", f"resubmitting with the bot's feedback (confidence {conf:.2f})")
        await self._submit(key, value, "/answer", key.split(":", 1)[1], q["msg_id"], q["title"], conf, chat=chat)
        return True

    async def _fallback_drafts(self) -> None:
        """Full autonomy: you did not answer a non-critical draft in time, so the agent sends its own answer."""
        if self.cfg.autonomy != "full" or await self.db.get_flag("paused"):
            return
        for q in await self.db.p2_list("awaiting_owner", 50):
            key = q["key"]
            if not q["draft"] or q["draft"] == "[withheld]" or await self.db.get_flag(f"hold:{key}"):
                continue
            if key.startswith("relay:") and not self.cfg.auto_relay:
                continue                                       # you turned the relay off: it stays yours
            due = self.fallback_due({**q, "drafted": await self.db.get_flag(f"drafted:{key}")})
            if due is None or self.now() < due:
                continue
            if q["deadline"] and q["deadline"] - self.now() < 20:
                await self.db.p2_put(key, status="expired")
                await self.event(key, "expired", "draft not sent before the deadline")
                continue
            if (q["chat_id"] or 0) < 0 and not self._group_quota_ok(q["chat_id"]):
                continue
            await self.event(key, "sent_fallback", "you did not answer the draft in time")
            await self.say(f"🤖 No reply from you on '{q['title']}' [{key}], so I am sending my answer myself: {q['draft']}")
            await self.send_draft(key, by="agent")

    async def send_draft(self, key: str, by: str = "you", answer: str | None = None) -> str:
        """Send a waiting draft (or your own answer for it). Used by !send / !edit, the status page and the fallback."""
        q = await self.db.p2_get(key)
        if not q or q["status"] == "meta":
            return "Unknown key."
        if answer is not None:
            answer = " ".join(str(answer).split())[:500]
            if not answer:
                return "Empty answer."
            if find_secrets(answer):
                return "That answer looks like a secret: not sent."
        elif q["status"] != "awaiting_owner" or not q["draft"] or q["draft"] == "[withheld]":
            return "Nothing drafted for that key."
        value = answer if answer is not None else q["draft"]
        if by != "agent":
            await self.event(key, "owner_send" if answer is None else "owner_edit", f"by {by}")
        if key.startswith("relay:"):
            await self._relay_submit(key, value)
            return "Sent."
        command = "/answer" if key.startswith("slug:") else "/test_agent"
        slug = key.split(":", 1)[1] if key.startswith("slug:") else None
        # group ids are negative: a draft from a group goes back to that group, or nowhere if it was unbound
        chat = q["chat_id"] if (q["chat_id"] or 0) < 0 else None
        await self._submit(key, value, command, slug, q["msg_id"], q["title"], chat=chat)
        return "Sent."

    async def skip_draft(self, key: str, by: str = "you") -> str:
        q = await self.db.p2_get(key)
        if not q or q["status"] == "meta":
            return "Unknown key."
        await self.db.p2_put(key, status="skipped")
        await self.event(key, "owner_skip", f"by {by}")
        return f"Skipped {key}."

    async def hold_draft(self, key: str, by: str = "you") -> str:
        q = await self.db.p2_get(key)
        if not q or q["status"] == "meta":
            return "Unknown key."
        await self.db.set_flag(f"hold:{key}", 1)
        await self.event(key, "owner_hold", f"by {by}")
        return f"Holding {key}: I will not send it on my own."

    async def set_paused(self, paused: bool, by: str = "you") -> None:
        await self.db.set_flag("paused", 1 if paused else 0)
        await self.event("agent", "paused" if paused else "resumed", f"by {by}")

    # ---- owner commands (your Saved Messages) -----------------------------------------
    async def on_owner(self, text: str) -> None:
        cmd, _, arg = text.strip().partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        if cmd == "!help":
            mode = ("I answer by myself; only critical items wait for you, and drafts you leave unanswered are sent by "
                    "me before the deadline (!hold stops that)." if self.cfg.autonomy == "full" else "drafts wait for your !send.")
            return await self.say("!status !stop !resume !list !send <key> !edit <key> <answer> !skip <key> !hold <key> "
                                  "!retry <key> !selftest !games !teams !unbindteam <id> !digest !settings !set <name> <value> !recommended "
                                  f"!auto full|assist\nAutonomy is {self.cfg.autonomy.upper()}: {mode}\n"
                                  "!selftest = live test with the real bot. In your team group: !bindteam once.")
        if cmd == "!digest":
            return await self.say("Last 24 h:\n" + await self.digest(self.now() - 86400))
        if cmd == "!settings":
            return await self.say("Settings (change with !set <name> <value>):\n" + "\n".join(
                f"{k} = {getattr(self.cfg, k)!r}  ({EDITABLE[k][2]})" for k in EDITABLE))
        if cmd in ("!recommended", "!preset") or (cmd == "!set" and arg.lower() == "recommended"):
            changed = await self.apply_recommended(by="you (Saved Messages)")
            return None if changed else await self.say("Already on the recommended hands-off settings.")
        if cmd in ("!set", "!auto"):
            name, _, val = (("autonomy " + arg) if cmd == "!auto" else arg).partition(" ")
            try:
                return await self.say(await self.set_setting(name, val, by="you (Saved Messages)"))
            except ValueError as e:
                return await self.say(f"Not changed: {e}. See !settings.")
        if cmd == "!status":
            aw = len(await self.db.p2_list("awaiting_owner")); sub = len(await self.db.p2_list("submitted"))
            paused = "PAUSED" if await self.db.get_flag("paused") else "running"
            last = ((await self.db.p2_get("meta:selftest")) or {}).get("title") or "never (send !selftest)"
            daily = f", daily at {self.cfg.selftest_daily} IST" if self.cfg.selftest_daily else ""
            ai = await self.aipipe_line()
            return await self.say(f"Status: {paused}, autonomy {self.cfg.autonomy}. Submitted: {sub}. Awaiting you: {aw}. "
                                  f"Team groups: {len(self.teams)}. "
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
            await self.set_paused(True); return await self.say("⏸ Paused. Nothing will be opened or sent.")
        if cmd == "!resume":
            await self.set_paused(False); return await self.say("▶️ Resumed.")
        if cmd == "!list":
            rows = await self.db.p2_list("awaiting_owner")
            out = []
            for r in rows:
                due = (None if await self.db.get_flag(f"hold:{r['key']}") else
                       self.fallback_due({**r, "drafted": await self.db.get_flag(f"drafted:{r['key']}")}))
                out.append(f"{r['key']}: {r['title']} -> {r['draft'] or '(none)'}"
                           + (f"  [I send it at {self._when(due)}]" if due else "  [waits for you]"))
            return await self.say("\n".join(out) or "Nothing waiting.")
        if cmd == "!selftest":
            return await self.start_selftest()
        if cmd == "!games":
            await self.gw.send("/games"); return
        q = await self.db.p2_get(arg) if arg else None
        if cmd == "!edit":
            k, _, ans = arg.partition(" ")
            if not k or not await self.db.p2_get(k):
                return await self.say("Usage: !edit <key> <your answer>  (keys: !list)")
            msg = await self.send_draft(k, by="you (Saved Messages)", answer=ans)
            return None if msg == "Sent." else await self.say(msg)
        if cmd in ("!send", "!skip", "!retry", "!hold") and not q:
            return await self.say("Unknown key. Use !list.")
        if cmd == "!skip":
            return await self.say(await self.skip_draft(arg))
        if cmd == "!hold":
            return await self.say(await self.hold_draft(arg))
        if cmd == "!send":
            msg = await self.send_draft(arg, by="you (Saved Messages)")
            return None if msg == "Sent." else await self.say(msg)
        if cmd == "!retry":
            if arg.startswith("relay:"):
                return await self.say("Agent Relay retries itself as fragments arrive; check !list.")
            if not q["text"]:
                return await self.say("No stored task text for that key.")
            await self.db.p2_put(arg, status="new")
            return await self._dispatch(Incoming(q["chat_id"], q["msg_id"], q["text"]))   # explicit owner retry bypasses the duplicate filter
        await self.say("Unknown command. !help")
