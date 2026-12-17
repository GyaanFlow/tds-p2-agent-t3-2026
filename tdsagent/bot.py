"""Telegram front end: onboarding with detail verification, owner approval gate, quotas, solving."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict, defaultdict, deque
from typing import Optional

from .agent import Agent
from .config import ProviderSpec, Settings
from .db import DB
from .grader import GraderHandler
from .security import Vault, find_secrets
from .telegram import Telegram, TelegramError

log = logging.getLogger("bot")

HELP = ("Send me a TDS question (text, or a file with a caption) and I'll solve and verify it with code.\n\n"
        "/careful <question>  - 3 independent runs + majority vote (slower, more reliable)\n"
        "/status  - your access and today's usage\n"
        "/history - your last answers\n"
        "/wrong [hint]  - tell me my last answer was wrong; I retry with a different method\n"
        "/token <key>  - optional: use your own AIPipe token, OpenAI key or Claude key (stored encrypted; your message is deleted)\n"
        "/forgettoken  - delete it\n\n"
        "I give you an answer to check and submit yourself; I never act on your behalf elsewhere.")
ADMIN_HELP = ("\n\nAdmin: /pending /approve <id> /reject <id> /block <id> /unblock <id> "
              "/limit <id> <n> /stats /health /broadcast <text>")


def user_spec(tok: str, providers: list[ProviderSpec]) -> ProviderSpec:
    """A student's own key, by its shape: sk-ant-... = Claude, sk-... = OpenAI, anything else = AIPipe."""
    def pick(name: str, base: str, model: str) -> tuple[str, str]:
        p = next((p for p in providers if p.name == name), None)
        return (p.base_url, p.model) if p else (base, model)
    if tok.startswith("sk-ant-"):
        base, model = pick("claude", "https://api.anthropic.com", "claude-haiku-5-5")
        return ProviderSpec("user", base, tok, model, "anthropic")
    if tok.startswith("sk-") and not tok.startswith("sk-or-"):
        base, model = pick("openai", "https://api.openai.com/v1", "gpt-5.4-mini")
        return ProviderSpec("user", base, tok, model)
    base, model = pick("aipipe", "https://aipipe.org/openai/v1", "gpt-5.4-mini")
    return ProviderSpec("user", base, tok, model)


class Bot:
    def __init__(self, cfg: Settings, db: DB, tg: Telegram, agent: Agent, vault: Vault):
        self.cfg, self.db, self.tg, self.agent, self.vault = cfg, db, tg, agent, vault
        self.sem = asyncio.Semaphore(cfg.max_concurrent_tasks)
        self.busy: set[int] = set()
        self.seen: OrderedDict[int, None] = OrderedDict()
        self.jobs: set[asyncio.Task] = set()
        self.email_rx = re.compile(cfg.email_regex, re.I)
        self.grader = GraderHandler(self)
        self.recent: dict[int, deque] = defaultdict(deque)

    # ---- entry ---------------------------------------------------------
    async def handle_update(self, u: dict) -> None:
        uid = u.get("update_id")
        if uid is not None:
            if uid in self.seen:
                return
            self.seen[uid] = None
            while len(self.seen) > 2000:
                self.seen.popitem(last=False)
        try:
            if "callback_query" in u:
                await self._callback(u["callback_query"])
            elif "message" in u:
                await self._message(u["message"])
        except Exception:
            log.exception("update failed")

    def spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.jobs.add(t)
        t.add_done_callback(self.jobs.discard)

    def is_admin(self, uid: int) -> bool:
        return uid in self.cfg.admin_ids

    # ---- messages ------------------------------------------------------
    async def _message(self, m: dict) -> None:
        if self.cfg.mode == "grader":
            return await self.grader.handle(m)          # one-reply JSON contract, no onboarding
        chat = m["chat"]
        if chat.get("type") != "private":
            return                                  # DMs only: no group leakage, no spam surface
        uid = m["from"]["id"]
        if m["from"].get("is_bot"):
            return
        if self.cfg.mode == "personal" and not self.is_admin(uid):
            return                                      # private instance: silent, and no DB row for strangers
        text = (m.get("text") or m.get("caption") or "").strip()
        user = await self.db.upsert_user(uid, m["from"].get("username") or "")
        if self.is_admin(uid) and user["status"] != "active":
            user = await self.db.upsert_user(uid, status="active", name=user.get("name") or "admin")
        st = user["status"]
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""
        arg = arg.strip()

        if cmd == "/start" or cmd == "/help":
            return await self._start(uid, user, cmd)
        if st == "blocked":
            return
        if st in ("new", "need_name") and not cmd:
            return await self._onboard(uid, user, text)
        if st in ("new", "need_name"):
            return await self.tg.send(uid, "Let's finish registration first. " + self._prompt_for(st))
        if st == "pending":
            return await self.tg.send(uid, "⏳ Your request is waiting for the owner's approval. You'll get a message here.")
        if st == "rejected":
            return await self.tg.send(uid, "Your access request was not approved. Contact the owner if this is a mistake.")
        # active from here
        if cmd and self.is_admin(uid) and await self._admin_cmd(uid, cmd, arg):
            return
        if cmd == "/status":
            return await self._status(uid, user)
        if cmd == "/history":
            return await self._history(uid)
        if cmd == "/token":
            return await self._set_token(uid, m, arg)
        if cmd == "/forgettoken":
            await self.db.upsert_user(uid, token_enc=None)
            return await self.tg.send(uid, "Your stored token was deleted.")
        if cmd == "/wrong":
            return await self._wrong(uid, user, arg)
        careful = cmd == "/careful"
        if cmd and not careful:
            return await self.tg.send(uid, "Unknown command.\n\n" + HELP)
        question = arg if careful else text
        doc = m.get("document")
        if not question and not doc:
            return await self.tg.send(uid, "Send the question as text, or attach a file with the question as caption.")
        await self._queue_solve(uid, user, question, doc, careful)

    def _prompt_for(self, st: str) -> str:
        return ("Please send your IITM student email (e.g. 22f1000001@ds.study.iitm.ac.in)." if st == "new"
                else "Please send your full name.")

    async def _start(self, uid: int, user: dict, cmd: str) -> None:
        if user["status"] == "active":
            return await self.tg.send(uid, HELP + (ADMIN_HELP if self.is_admin(uid) else ""))
        if user["status"] == "blocked":
            return
        if user["status"] in ("new", "need_name"):
            return await self.tg.send(uid, "👋 This is a private TDS solver. Access is by owner approval.\n" + self._prompt_for(user["status"]))
        await self.tg.send(uid, f"Status: {user['status']}.")

    async def _onboard(self, uid: int, user: dict, text: str) -> None:
        if user["status"] == "new":
            email = text.strip().lower()
            if not self.email_rx.match(email):
                return await self.tg.send(uid, "That doesn't look like a valid IITM student email. Try again.")
            owner = await self.db.email_owner(email)
            if owner and owner != uid:
                await self.db.audit(uid, "email_conflict", email)
                return await self.tg.send(uid, "That email is already registered to another Telegram account. Contact the owner.")
            await self.db.upsert_user(uid, email=email, status="need_name")
            return await self.tg.send(uid, "Thanks. Now your full name?")
        name = re.sub(r"\s+", " ", text)[:80]
        if len(name) < 2 or find_secrets(name):
            return await self.tg.send(uid, "Please send your full name.")
        await self.db.upsert_user(uid, name=name)
        if self.cfg.auto_approve:
            await self.db.upsert_user(uid, status="active", approved_at=time.time(), approved_by=0)
            return await self.tg.send(uid, "✅ You're in. " + HELP)
        user = await self.db.upsert_user(uid, status="pending")
        await self.tg.send(uid, "✅ Details received. The owner must approve your access; I'll message you here.")
        await self._notify_admins(user)

    async def _notify_admins(self, user: dict) -> None:
        txt = (f"🆕 Access request\nName: {user['name']}\nEmail: {user['email']}\n"
               f"Telegram: @{user.get('username') or '-'} (id {user['tg_id']})")
        kb = {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": f"ap:{user['tg_id']}"},
                                   {"text": "❌ Reject", "callback_data": f"rj:{user['tg_id']}"}]]}
        for a in self.cfg.admin_ids:
            await self.tg.send(a, txt, reply_markup=kb)

    # ---- admin ---------------------------------------------------------
    async def _callback(self, cb: dict) -> None:
        uid = cb["from"]["id"]
        if not self.is_admin(uid):
            return await self.tg.answer_cb(cb["id"], "Not allowed")
        action, _, tid = (cb.get("data") or "").partition(":")
        if action in ("ap", "rj") and tid.isdigit():
            msg = await self._decide(uid, int(tid), action == "ap")
            await self.tg.answer_cb(cb["id"], msg)
            m = cb.get("message")
            if m:
                await self.tg.edit(m["chat"]["id"], m["message_id"], f"{m.get('text', '')}\n\n→ {msg}")

    async def _decide(self, admin: int, tid: int, approve: bool) -> str:
        u = await self.db.get_user(tid)
        if not u:
            return "unknown user"
        status = "active" if approve else "rejected"
        await self.db.upsert_user(tid, status=status, approved_by=admin, approved_at=time.time())
        await self.db.audit(admin, "approve" if approve else "reject", str(tid))
        await self.tg.send(tid, "🎉 You're approved!\n\n" + HELP if approve else "Your access request was not approved.")
        return f"{'Approved' if approve else 'Rejected'} {u.get('name') or tid}"

    async def _admin_cmd(self, uid: int, cmd: str, arg: str) -> bool:
        if cmd == "/pending":
            rows = await self.db.users_by_status("pending")
            await self.tg.send(uid, "\n".join(f"{r['tg_id']}  {r['name']}  {r['email']}" for r in rows) or "No pending requests.")
        elif cmd in ("/approve", "/reject") and arg.isdigit():
            await self.tg.send(uid, await self._decide(uid, int(arg), cmd == "/approve"))
        elif cmd in ("/block", "/unblock") and arg.isdigit():
            await self.db.upsert_user(int(arg), status="blocked" if cmd == "/block" else "active")
            await self.db.audit(uid, cmd[1:], arg)
            await self.tg.send(uid, f"{cmd[1:]} done for {arg}")
        elif cmd == "/limit":
            parts = arg.split()
            if len(parts) == 2 and all(p.isdigit() for p in parts):
                await self.db.upsert_user(int(parts[0]), daily_limit=int(parts[1]))
                await self.tg.send(uid, "Limit updated.")
            else:
                await self.tg.send(uid, "Usage: /limit <id> <n>")
        elif cmd == "/stats":
            await self.tg.send(uid, "\n".join(f"{k}: {v}" for k, v in (await self.db.stats()).items()))
        elif cmd == "/health":
            await self.tg.send(uid, f"providers: {self.agent.llm.health()}\nbusy users: {len(self.busy)}")
        elif cmd == "/broadcast" and arg:
            n = 0
            for u in await self.db.users_by_status("active"):
                await self.tg.send(u["tg_id"], "📢 " + arg)
                n += 1
            await self.tg.send(uid, f"Sent to {n} users.")
        else:
            return False
        return True

    # ---- user commands -------------------------------------------------
    async def _limit_for(self, user: dict) -> Optional[int]:
        if self.is_admin(user["tg_id"]):
            return None
        return user.get("daily_limit") or self.cfg.daily_limit

    async def _status(self, uid: int, user: dict) -> None:
        lim = await self._limit_for(user)
        used = await self.db.used_today(uid)
        tok = "yes" if user.get("token_enc") else "no"
        await self.tg.send(uid, f"Access: {user['status']}\nToday: {used}/{lim if lim else '∞'}\nOwn token stored: {tok}")

    async def _history(self, uid: int) -> None:
        rows = await self.db.recent_tasks(uid)
        await self.tg.send(uid, "\n\n".join(f"#{r['id']} [{r['status']}] {(r['question'] or '')[:80]!r}\n→ {(r['answer'] or '')[:150]}"
                                            for r in rows) or "No history yet.")

    async def _set_token(self, uid: int, m: dict, arg: str) -> None:
        await self.tg.delete(uid, m["message_id"])        # remove the secret from the chat
        if not arg:
            return await self.tg.send(uid, "Usage: /token <your AIPipe token, OpenAI key or Claude key>")
        if not self.vault.enabled:
            return await self.tg.send(uid, "Storing tokens is disabled on this server (no SECRET_KEY).")
        await self.db.upsert_user(uid, token_enc=self.vault.seal(arg))
        await self.tg.send(uid, "🔐 Token saved (encrypted). I deleted your message. Use /forgettoken to remove it.")

    # ---- solving -------------------------------------------------------
    async def _wrong(self, uid: int, user: dict, hint: str) -> None:
        rows = [r for r in await self.db.recent_tasks(uid, 3) if r["status"] == "done"]
        if not rows:
            return await self.tg.send(uid, "Nothing to retry yet.")
        last = rows[0]
        await self.db.mark_lesson_bad(last["id"])
        await self.db.audit(uid, "wrong", str(last["id"]))
        await self._queue_solve(uid, user, last["question"], None, True, rejected=[last["answer"] or ""], user_hint=hint)

    async def _queue_solve(self, uid, user, question, doc, careful, rejected=None, user_hint="") -> None:
        now = time.monotonic()
        win = self.recent[uid]
        while win and now - win[0] > 60:
            win.popleft()
        if len(win) >= self.cfg.burst_per_min and not self.is_admin(uid):
            return await self.tg.send(uid, "Slow down a little: too many requests in a minute.")
        win.append(now)
        if uid in self.busy:
            return await self.tg.send(uid, "I'm still working on your previous question. One at a time please.")
        lim = await self._limit_for(user)
        if lim is not None and await self.db.used_today(uid) >= lim:
            return await self.tg.send(uid, f"Daily limit of {lim} questions reached. Resets at 00:00 UTC.")
        files = []
        if doc:
            if doc.get("file_size", 0) > self.cfg.max_upload_mb << 20:
                return await self.tg.send(uid, f"File too large (max {self.cfg.max_upload_mb} MB).")
            try:
                data = await self.tg.download(doc["file_id"], self.cfg.max_upload_mb << 20)
            except TelegramError:
                return await self.tg.send(uid, "Couldn't download that file. Try again.")
            files.append((doc.get("file_name") or "upload.bin", data))
        self.busy.add(uid)
        await self.db.bump_usage(uid)
        self.spawn(self._solve_job(uid, user, question or "Solve the task described in the attached file.", files, careful,
                                   rejected or [], user_hint))

    async def _solve_job(self, uid, user, question, files, careful, rejected=(), user_hint="") -> None:
        tid = await self.db.add_task(uid, question)
        t0 = time.monotonic()
        status_msg = await self.tg.send(uid, "⏳ Working on it…")
        last_edit = [0.0]

        async def progress(s: str) -> None:
            if status_msg and time.monotonic() - last_edit[0] > 2.5:
                last_edit[0] = time.monotonic()
                await self.tg.edit(uid, status_msg["message_id"], f"⏳ {s}")
        try:
            user_specs = []
            tok = self.vault.open(user.get("token_enc"))
            if tok:
                user_specs.append(user_spec(tok, self.cfg.providers))
            hints = await self.db.search_lessons(question, uid, self.cfg.memory_scope)
            async with self.sem:
                res = await asyncio.wait_for(
                    self.agent.solve(question, files, user_specs=user_specs, progress=progress, careful=careful,
                                     hints=hints, rejected=list(rejected), user_hint=user_hint),
                    self.cfg.task_timeout + 60)
            ms = int((time.monotonic() - t0) * 1000)
            if hints:                                                  # utility accounting for the lessons that were shown
                await self.db.lesson_outcome([h["id"] for h in hints if "id" in h], res.ok and res.confidence >= 0.8)
            await self.db.finish_task(tid, answer=res.answer[:4000], status="done" if res.ok else "failed",
                                      method=res.method, model=f"{res.provider}/{res.model}", steps=res.steps, ms=ms)
            if not res.ok:
                await self.db.refund_usage(uid)
            elif res.method.startswith("agent") and res.confidence >= 0.8 and res.code and self.cfg.memory_scope != "off":
                await self.db.add_lesson(uid, tid, question, res.code)       # experience memory (code approach only)
            await self.tg.send(uid, self._format(res, ms))
        except asyncio.TimeoutError:
            await self.db.finish_task(tid, status="timeout")
            await self.db.refund_usage(uid)
            await self.tg.send(uid, "⌛ That took too long and was stopped. Your quota was refunded.")
        except Exception:
            log.exception("solve job crashed")
            await self.db.finish_task(tid, status="error")
            await self.db.refund_usage(uid)
            await self.tg.send(uid, "⚠️ Something went wrong on my side. Quota refunded; please retry.")
        finally:
            self.busy.discard(uid)
            if status_msg:
                await self.tg.delete(uid, status_msg["message_id"])

    @staticmethod
    def _format(res, ms: int) -> str:
        if not res.ok:
            return f"❌ {res.answer}"
        flag = "" if res.confidence >= 0.8 else "\n⚠️ Lower confidence: double-check before submitting."
        meta = f"{res.method} · {res.steps} steps · {ms / 1000:.1f}s"
        notes = ("\n" + "; ".join(res.notes[:3])) if res.notes and res.confidence < 0.8 else ""
        return f"✅ Answer:\n{res.answer}{flag}{notes}\n\n({meta})"

    async def drain(self, timeout: float = 20.0) -> None:
        if self.jobs:
            await asyncio.wait(self.jobs, timeout=timeout)
