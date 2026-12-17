"""Telethon adapter. Telethon is imported lazily so the rest of the project (and its tests) need not have it.

Allowlist: this process only ever talks to the task bot (send/click) and to your own status chat
(Saved Messages by default). It never reads or writes any other chat."""
from __future__ import annotations

import asyncio
import logging
import os

from .engine import Incoming, P2Engine

log = logging.getLogger("tg-user")


def _lock(path: str):
    """One running copy per session: two clients on one login corrupts it and double-answers."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    f = open(path, "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("Another copy is already running with this session. Stop it first.") from None
    return f


class TelethonGateway:
    def __init__(self, cfg):
        from telethon import TelegramClient   # lazy
        os.makedirs(os.path.dirname(cfg.tg_session) or ".", exist_ok=True)
        self.cfg = cfg
        self.client = TelegramClient(cfg.tg_session, cfg.tg_api_id, cfg.tg_api_hash)
        self.bot = None
        self.status = None
        self._last_games = 0.0

    async def start(self):
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise SystemExit("Not logged in. Run `python -m tdsagent.userbot login` in your own terminal first.")
        self.bot = await self.client.get_entity(self.cfg.bot_username)
        self.status = "me" if self.cfg.status_chat == "me" else await self.client.get_entity(
            int(self.cfg.status_chat) if self.cfg.status_chat.lstrip("-").isdigit() else self.cfg.status_chat)

    # Gateway protocol ----------------------------------------------------------------------
    async def send(self, text, reply_to=None):
        await self.client.send_message(self.bot, text, reply_to=reply_to)

    async def click(self, msg_id, button_text):
        msg = await self.client.get_messages(self.bot, ids=msg_id)
        if not msg or not msg.buttons:
            return False
        try:
            await msg.click(text=button_text)
            return True
        except Exception as e:                      # button gone / expired: not fatal
            log.info("click failed: %s", type(e).__name__)
            return False

    async def notify(self, text):
        try:
            await self.client.send_message(self.status, text)
        except Exception:
            log.exception("could not notify owner")

    # event wiring ------------------------------------------------------------------------------
    @staticmethod
    def _conv(m, edited=False):
        btns = [b.text for row in (m.buttons or []) for b in row]
        ts = m.date.timestamp() if getattr(m, "date", None) else 0.0
        return Incoming(m.chat_id, m.id, m.raw_text or "", btns, edited, bool(m.fwd_from), ts)

    async def recent(self, limit: int) -> list:
        msgs = await self.client.get_messages(self.bot, limit=limit)
        return [self._conv(m) for m in msgs if m is not None and not m.out]

    def wire(self, engine: P2Engine):
        from telethon import events
        conv = self._conv

        @self.client.on(events.NewMessage(chats=self.bot, incoming=True))
        async def _new(ev):
            await engine.on_message(conv(ev.message))

        @self.client.on(events.MessageEdited(chats=self.bot, incoming=True))
        async def _edit(ev):
            await engine.on_message(conv(ev.message, True))

        @self.client.on(events.NewMessage(chats=self.status, outgoing=True, pattern=r"^!"))
        async def _owner(ev):                         # only YOUR account can send outgoing messages here
            await engine.on_owner(ev.raw_text)

    async def sweep_loop(self, engine: P2Engine):
        await asyncio.sleep(3)
        reason = "startup"
        while True:
            try:
                await engine.sweep(reason)
            except Exception as e:
                log.warning("catch-up sweep failed: %r", e)
            reason = "periodic check"
            await asyncio.sleep(self.cfg.sweep_seconds)

    async def discovery_loop(self, engine: P2Engine):
        while True:
            try:
                if self.cfg.auto_open and not await engine.db.get_flag("paused"):
                    await self.send("/games")
            except Exception:
                log.exception("discovery failed")
            await asyncio.sleep(max(300, self.cfg.discovery_minutes * 60))


async def run(cfg, db, agent) -> None:
    lock = _lock(cfg.tg_session + ".lock")
    gw = TelethonGateway(cfg)
    await gw.start()
    engine = P2Engine(cfg, db, agent, gw)
    gw.wire(engine)
    await gw.notify("🟢 TDS P2 agent online. Commands: !help !status !stop !resume !list !send <key> !skip <key> !selftest")
    task = asyncio.create_task(gw.discovery_loop(engine))
    stask = asyncio.create_task(gw.sweep_loop(engine))
    try:
        await gw.client.run_until_disconnected()
    finally:
        task.cancel()
        stask.cancel()
        lock.close()


def login(cfg) -> None:
    """Interactive login in YOUR terminal. Codes/passwords are typed here and never pass through any chat or log."""
    from telethon.sync import TelegramClient
    os.makedirs(os.path.dirname(cfg.tg_session) or ".", exist_ok=True)
    with TelegramClient(cfg.tg_session, cfg.tg_api_id, cfg.tg_api_hash) as c:
        me = c.get_me()
        print(f"Logged in as {me.first_name}. Session saved to {cfg.tg_session}.session (keep it private, never share it).")
    try:
        os.chmod(cfg.tg_session + ".session", 0o600)
    except OSError:
        pass
