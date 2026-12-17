"""MODE=grader: the contract of a grader-facing bot (cf. the TDS P1 telegram-bot reference).

Invariants (each silently zeroes a question if broken):
  * exactly ONE outbound message per inbound message, on every path including every exception
  * the reply is one bare JSON object (no fence, no prose, no progress/typing/ack messages)
  * the whole exchange shares one budget; we answer inside REPLY_BUDGET, never later
  * an over-long reply (>4096 chars) is replaced by a valid fallback object
  * history is cleared after each answered question so questions never leak into each other"""
from __future__ import annotations

import asyncio
import logging

from . import shape
from .runlog import RunLog

log = logging.getLogger("grader")
CONTEXT_REPLY = '{"status": "context_received"}'
HISTORY_TTL = 3600.0


class GraderHandler:
    def __init__(self, bot):
        self.bot = bot
        self.locks: dict[int, asyncio.Lock] = {}

    async def handle(self, m: dict) -> None:
        if m["chat"].get("type") != "private" or m["from"].get("is_bot"):
            return
        cid = m["chat"]["id"]
        text = (m.get("text") or m.get("caption") or "").strip()
        if not text:
            return
        async with self.locks.setdefault(cid, asyncio.Lock()):      # keep multi-turn replies ordered
            reply, tpl, url = None, None, ""
            try:
                reply, tpl, url = await self._compute(cid, text)
            except Exception:
                log.exception("grader compute crashed")
            if not reply or len(reply) > 4000:
                reply = shape.fallback(tpl, url) if tpl else CONTEXT_REPLY
            await self._send_once(cid, reply)

    async def _compute(self, cid: int, text: str):
        b, cfg = self.bot, self.bot.cfg
        tpl = shape.extract_template(text)
        if not tpl:                                  # context turn: remember it, answer with valid JSON
            hist = await b.db.get_history(cid, HISTORY_TTL)
            await b.db.set_history(cid, hist + [text])
            return CONTEXT_REPLY, None, ""
        rl = RunLog(cfg.log_dir, b.agent._known_secrets())
        url = rl.url(cfg.public_base_url) if shape.wants_log_url(tpl) else ""
        rl.write("question", chat=cid, text=text[:4000])
        hist = await b.db.get_history(cid, HISTORY_TTL)
        full = "\n\n".join(hist + [text])
        try:
            res = await asyncio.wait_for(
                b.agent.solve(full, template=tpl, runlog=rl, budget=cfg.reply_budget * 0.88,
                              hints=await b.db.search_lessons(full, cid, cfg.memory_scope)),
                cfg.reply_budget)
            reply, probs = shape.build_reply(res.answer if res.ok else "", tpl, url)
            rl.write("reply", reply=reply, problems=probs, confidence=res.confidence)
        except asyncio.TimeoutError:
            rl.write("timeout")
            reply = shape.fallback(tpl, url)
        await b.db.clear_history(cid)
        return reply, tpl, url

    async def _send_once(self, cid: int, reply: str) -> None:
        try:
            await self.bot.tg.call("sendMessage", chat_id=cid, text=reply)
        except Exception:
            log.exception("could not send grader reply")
