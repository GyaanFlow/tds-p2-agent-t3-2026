"""Telethon adapter. Telethon is imported lazily so the rest of the project (and its tests) need not have it.

Allowlist: this process only ever talks to the task bot (send/click), to your P2 team group (found from the
groups you share with @tdsiitmbot, or bound with `!bindteam`), and to your own status chat (Saved Messages by
default). In the team group it handles the bot's tasks and matches teammates' messages only against the Agent
Relay fragment pattern. It never lists your chats and never reads or writes any other chat."""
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
        # never give up reconnecting (default is 5 tries, then the process would sit offline all night);
        # short flood waits are slept through by Telethon, longer ones are handled in send()
        self.client = TelegramClient(cfg.tg_session, cfg.tg_api_id, cfg.tg_api_hash,
                                     connection_retries=-1, retry_delay=5, flood_sleep_threshold=120)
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
    async def send(self, text, reply_to=None, chat=None):
        """Returns the sent message id. One retry after a Telegram flood wait of up to 5 minutes."""
        from telethon.errors import FloodWaitError
        peer = chat if chat is not None else self.bot
        for attempt in (1, 2):
            try:
                msg = await self.client.send_message(peer, text, reply_to=reply_to)
                return getattr(msg, "id", None)
            except FloodWaitError as e:
                if attempt == 2 or e.seconds > 300:
                    raise
                log.warning("flood wait %ss before sending; retrying once", e.seconds)
                await asyncio.sleep(e.seconds + 1)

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
        return Incoming(m.chat_id, m.id, m.raw_text or "", btns, edited, bool(m.fwd_from), ts,
                        getattr(m, "reply_to_msg_id", None))

    async def recent(self, limit: int, chat=None) -> list:
        if chat is None:
            msgs = await self.client.get_messages(self.bot, limit=limit)
            return [self._conv(m) for m in msgs if m is not None and not m.out]
        msgs = await self.client.get_messages(chat, limit=limit, from_user=self.bot)   # bot's messages only
        return [self._conv(m) for m in msgs if m is not None and not m.out and m.sender_id == self.bot.id]

    async def team_texts(self, chat, limit: int) -> list:
        """Recent non-bot message texts in a BOUND team group, newest first (Agent Relay fragment catch-up)."""
        msgs = await self.client.get_messages(chat, limit=limit)
        return [m.raw_text for m in msgs if m is not None and m.sender_id != self.bot.id and m.raw_text]

    async def common_groups(self) -> list:
        """Groups you share with the task bot (Telegram 'groups in common'): no scan of your other chats."""
        from telethon import functions, utils
        try:
            res = await self.client(functions.messages.GetCommonChatsRequest(user_id=self.bot, max_id=0, limit=50))
        except Exception as e:
            log.info("common chats lookup failed: %s", type(e).__name__)
            return []
        return [(utils.get_peer_id(c), getattr(c, "title", "") or "group") for c in res.chats
                if not getattr(c, "left", False) and not getattr(c, "broadcast", False)]

    def wire(self, engine: P2Engine):
        from telethon import events
        conv, bot_id = self._conv, self.bot.id

        def team_bot_msg(ev) -> bool:                  # cheap filter: everything else in groups is dropped unread
            return ev.chat_id in engine.teams and ev.sender_id == bot_id and not ev.out

        def unbound_bot_msg(ev) -> bool:               # the task bot posting in a group we have not bound yet
            return ev.is_group and ev.sender_id == bot_id and ev.chat_id not in engine.teams

        def team_member_msg(ev) -> bool:               # teammates (or you) in a bound group: fragment lines only
            return (ev.chat_id in engine.teams and ev.sender_id != bot_id
                    and not (ev.raw_text or "").lstrip().startswith("!"))

        @self.client.on(events.NewMessage(chats=self.bot, incoming=True))
        async def _new(ev):
            await engine.on_message(conv(ev.message))

        @self.client.on(events.MessageEdited(chats=self.bot, incoming=True))
        async def _edit(ev):
            await engine.on_message(conv(ev.message, True))

        @self.client.on(events.NewMessage(incoming=True, func=team_bot_msg))
        async def _team_new(ev):
            await engine.on_message(conv(ev.message))

        @self.client.on(events.MessageEdited(incoming=True, func=team_bot_msg))
        async def _team_edit(ev):
            await engine.on_message(conv(ev.message, True))

        @self.client.on(events.NewMessage(incoming=True, func=unbound_bot_msg))
        async def _discover(ev):
            chat = await ev.get_chat()
            if await engine.discover_live(ev.chat_id, getattr(chat, "title", "") or "group", ev.raw_text or ""):
                await engine.on_message(conv(ev.message))       # handle the message that revealed the group

        @self.client.on(events.NewMessage(func=team_member_msg))
        async def _team_text(ev):
            await engine.on_team_text(ev.chat_id, ev.raw_text or "")

        @self.client.on(events.NewMessage(outgoing=True, pattern=r"(?i)^!(un)?bindteam\s*$"))
        async def _bind(ev):                           # only YOUR account sends outgoing messages
            if not ev.is_group:
                return
            try:
                await ev.delete()                      # keep the team chat clean
            except Exception:
                pass
            if ev.raw_text.lower().startswith("!unbind"):
                return await engine.unbind_team(ev.chat_id)
            chat = await ev.get_chat()
            present = True
            try:
                await self.client.get_permissions(ev.chat_id, self.bot)
            except Exception:
                present = False
            await engine.bind_team(ev.chat_id, getattr(chat, "title", None) or "team group", present)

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
    await engine.load_teams()
    if not engine.teams:
        await engine.discover_from_common(await gw.common_groups())
    gw.wire(engine)
    web_task, web_note = _start_web(cfg, engine, gw)
    await gw.notify(web_note)
    await gw.notify("🟢 TDS P2 agent online. Commands: !help !status !stop !resume !list !send <key> !skip <key> !selftest\n"
                    "Before you sleep: send !selftest here (or /test_agent to the bot) and wait for 🧪✅ Live test PASSED.")
    task = asyncio.create_task(gw.discovery_loop(engine))
    stask = asyncio.create_task(gw.sweep_loop(engine))
    try:
        await gw.client.run_until_disconnected()
    finally:
        task.cancel()
        stask.cancel()
        if web_task:
            web_task.cancel()
        lock.close()


def _start_web(cfg, engine, gw):
    """Optional status page. No PORT (no web host) -> nothing starts and the agent runs as before."""
    if not cfg.port:
        return None, "🌐 No web port: status page off (the agent does not need it)."
    from .web import MIN_TOKEN, create_status_app, serve
    app = create_status_app(engine, cfg, token=cfg.status_token, connected=gw.client.is_connected)
    task = asyncio.create_task(serve(app, cfg.port))
    url = cfg.public_base_url or f"(no public domain yet; port {cfg.port})"
    if len(cfg.status_token) >= MIN_TOKEN:
        return task, f"🌐 Status page: {url}  (sign in with your STATUS_TOKEN; {url}/healthz is public)"
    if cfg.status_token:
        return task, f"🌐 STATUS_TOKEN is shorter than {MIN_TOKEN} characters, so the status page stays OFF. Only {url}/healthz works."
    return task, f"🌐 Only {url}/healthz is on. Set STATUS_TOKEN (24+ random characters) in Railway to enable the status page."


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
