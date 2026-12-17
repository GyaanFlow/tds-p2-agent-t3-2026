"""P2 userbot decision engine, independent of Telethon (a Gateway is injected, so it is fully testable).

Safety model (default-deny):
  * only messages from @tdsiitmbot reach it (the gateway enforces sender, non-outgoing, non-forwarded)
  * only a message with an explicit submission instruction is a task; menus/notices never trigger a reply
  * one submission per question key (the bot allows few answer changes/day), crash-safe state in SQLite
  * guess/group tasks and low-confidence answers become DRAFTS: you confirm with `!send <key>` (Saved Messages)
  * nothing is ever posted anywhere except the task bot (and your own Saved Messages/status chat)
  * secrets are scanned before anything is sent"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

from .. import solvers
from ..security import find_secrets, redact
from .classify import Parsed, classify, is_open_status, is_rejection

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


class Gateway(Protocol):
    async def send(self, text: str, reply_to: int | None = None) -> None: ...
    async def click(self, msg_id: int, button_text: str) -> bool: ...
    async def notify(self, text: str) -> None: ...
    async def recent(self, limit: int) -> list: ...      # newest bot messages as Incoming (for catch-up)


class P2Engine:
    def __init__(self, cfg, db, agent, gw, *, clock=time.time):
        self.cfg, self.db, self.agent, self.gw, self.now = cfg, db, agent, gw, clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._seen: set[int] = set()

    async def say(self, text: str) -> None:
        await self.gw.notify(redact(text, self.agent._known_secrets())[:3500])

    # ---- bot messages ---------------------------------------------------------
    async def on_message(self, m: Incoming) -> None:
        if not m.edited:
            if m.msg_id in self._seen:                  # live push and sweep can both deliver the same message
                return
            self._seen.add(m.msg_id)
            if len(self._seen) > 500:
                self._seen = set(sorted(self._seen)[-250:])
        try:
            await self._dispatch(m)
        finally:
            if not m.edited and m.msg_id > await self.db.get_flag("mark"):
                await self.db.set_flag("mark", m.msg_id)           # high-water mark: never moves backwards

    async def sweep(self, reason: str = "periodic") -> int:
        """Catch-up (idea from the Atul Pandey P2 kit): Telegram only pushes to a connected client, so read the bot chat
        on start and every few minutes and handle newer messages we never saw. Idempotent: the engine already
        submits at most once per task key. The first ever run starts from NOW and replays nothing."""
        msgs = sorted(await self.gw.recent(self.cfg.sweep_limit), key=lambda x: x.msg_id)
        if not msgs:
            return 0
        mark = await self.db.get_flag("mark")
        if mark == 0:
            await self.db.set_flag("mark", msgs[-1].msg_id)
            return 0
        n, cutoff = 0, self.now() - self.cfg.catchup_hours * 3600
        for m in msgs:
            if m.msg_id <= mark or m.msg_id in self._seen:
                continue
            if m.ts and m.ts < cutoff:
                self._seen.add(m.msg_id)
                await self.db.set_flag("mark", max(m.msg_id, await self.db.get_flag("mark")))
                continue
            n += 1
            await self.on_message(m)
        if n:
            await self.say(f"🔁 Caught up {n} bot message(s) that arrived while I was not listening ({reason}).")
        return n

    async def _dispatch(self, m: Incoming) -> None:
        if m.forwarded:
            return
        p = classify(m.text, m.buttons)
        if p.kind == "task":
            return await self._task(m, p)
        if p.kind in ("menu", "open_prompt"):
            return await self._open_policy(m, p)
        await self._feedback(m)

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
        needs_owner = (not ok or conf < self.cfg.min_confidence or find_secrets(value)
                       or (p.sub in ("guess", "group") and not self.cfg.auto_guess)
                       or (p.sub == "general" and not self.cfg.auto_general)
                       or revised)                            # an EDITED question: owner decides (a resubmission costs one of the daily changes)
        if needs_owner:
            await self.db.p2_put(key, status="awaiting_owner", draft=value)
            edit_note = "✏️ The bot EDITED this question; my earlier answer may be stale. " if revised else ""
            return await self.say(f"{edit_note}✋ Draft for '{p.title}' [{key}] ({p.sub}, confidence {conf:.2f}): {value}\n"
                                  f"{'; '.join(notes[:2])}\nReply here with `!send {key}` to submit, or `!skip {key}`.")
        await self._submit(key, value, p.command, p.slug, m.msg_id, p.title, conf)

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

    async def _submit(self, key, value, command, slug, reply_to, title, conf=1.0) -> None:
        text = f"/answer {slug} {value}" if command == "/answer" else f"/test_agent {value}"
        if find_secrets(text):
            await self.db.p2_put(key, status="awaiting_owner", draft="[withheld]")
            return await self.say(f"🛑 Refused to send '{title}': it looked like a secret.")
        await self.gw.send(text, reply_to=reply_to)
        await self.db.p2_put(key, status="submitted", answer=value)
        await self.say(f"✅ Submitted '{title}' [{key}]: {value} (confidence {conf:.2f})")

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
        if not is_rejection(m.text):
            return
        for q in await self.db.p2_list("submitted", 15):
            slug = q["key"].split(":", 1)[-1] if q["key"].startswith("slug:") else None
            if slug and slug in m.text.lower():
                return await self.say(f"❌ Bot feedback on '{q['title']}' [{q['key']}]: {m.text[:300]}\n"
                                      f"I will not resubmit automatically (answer changes are limited). `!retry {q['key']}` to try again.")

    # ---- owner commands (your Saved Messages) -----------------------------------------
    async def on_owner(self, text: str) -> None:
        cmd, _, arg = text.strip().partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        if cmd == "!help":
            return await self.say("!status !stop !resume !list !send <key> !skip <key> !retry <key> !selftest !games")
        if cmd == "!status":
            aw = len(await self.db.p2_list("awaiting_owner")); sub = len(await self.db.p2_list("submitted"))
            paused = "PAUSED" if await self.db.get_flag("paused") else "running"
            return await self.say(f"Status: {paused}. Submitted: {sub}. Awaiting you: {aw}. Providers: {self.agent.llm.health()}")
        if cmd == "!stop":
            await self.db.set_flag("paused", 1); return await self.say("⏸ Paused. Nothing will be opened or sent.")
        if cmd == "!resume":
            await self.db.set_flag("paused", 0); return await self.say("▶️ Resumed.")
        if cmd == "!list":
            rows = await self.db.p2_list("awaiting_owner")
            return await self.say("\n".join(f"{r['key']}: {r['title']} -> {r['draft']}" for r in rows) or "Nothing waiting.")
        if cmd == "!selftest":
            await self.gw.send("/test_agent"); return await self.say("Sent /test_agent; waiting for the practice task.")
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
            command = "/answer" if arg.startswith("slug:") else "/test_agent"
            slug = arg.split(":", 1)[1] if arg.startswith("slug:") else None
            return await self._submit(arg, q["draft"], command, slug, q["msg_id"], q["title"])
        if cmd == "!retry":
            if not q["text"]:
                return await self.say("No stored task text for that key.")
            await self.db.p2_put(arg, status="new")
            return await self._dispatch(Incoming(q["chat_id"], q["msg_id"], q["text"]))   # explicit owner retry bypasses the duplicate filter
        await self.say("Unknown command. !help")
