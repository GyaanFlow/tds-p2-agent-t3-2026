"""Telethon adapter. Telethon is imported lazily so the rest of the project (and its tests) need not have it.

Allowlist: this process only ever talks to the task bot (send/click), to your P2 team group (found from the
groups you share with @tdsiitmbot, or bound with `!bindteam`), and to your own status chat (Saved Messages by
default). In the team group it handles the bot's tasks and matches teammates' messages only against the Agent
Relay fragment pattern. It never lists your chats and never reads or writes any other chat."""
from __future__ import annotations

import asyncio
import logging
import os
from urllib.parse import urlsplit

from .engine import Incoming, P2Engine
from .team import TeamMsg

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
        f.close()
        raise AlreadyRunning("Another copy is already running with this session on this machine.") from None
    return f


def _with_links(m) -> str:
    """The message text plus the addresses hidden behind words or buttons ("download here"), which raw text leaves out.
    Only web links: Telegram's own links (people, chats) are not data for a question."""
    text, found = m.raw_text or "", []
    try:
        for ent, label in m.get_entities_text():
            found.append((label, getattr(ent, "url", None)))
        for row in m.buttons or []:
            found += [(b.text, getattr(b, "url", None)) for b in row]
    except Exception:
        log.debug("could not read links", exc_info=True)
    out = []
    for label, url in found:
        host = (urlsplit(url).hostname or "").lower() if isinstance(url, str) and url.startswith(("http://", "https://")) else ""
        if host and host not in ("t.me", "telegram.me") and url not in text and not any(url in x for x in out):
            out.append(f"- {' '.join(str(label).split())[:80]}: {url}")
    return text + ("\n\nLinks in this message:\n" + "\n".join(out[:10]) if out else "")


class AlreadyRunning(Exception):
    """The session lock is held by another copy on the same machine/volume."""


# Telegram ended this login for good: waiting cannot fix it, only a NEW login (session string) can.
_REFUSED = ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError",
            "UserDeactivatedError", "UserDeactivatedBanError", "AuthKeyInvalidError")


def refused_reason(e: BaseException) -> str:
    name = type(e).__name__
    if name == "AuthKeyDuplicatedError":
        return ("Telegram ended this login because it was used from two places at once (for example the old and the "
                "new Railway deploy, or your PC and Railway). Make a NEW session string; see DEPLOY.md")
    return f"Telegram refused this login ({name}): it was ended in Devices or expired. Make a NEW session string"


class NotLoggedIn(Exception):
    """The session (file or TG_SESSION_STRING) exists but is not a completed login."""


class TelethonGateway:
    def __init__(self, cfg):
        from telethon import TelegramClient   # lazy
        os.makedirs(os.path.dirname(cfg.tg_session) or ".", exist_ok=True)
        self.cfg = cfg
        # never give up reconnecting (default is 5 tries, then the process would sit offline all night);
        # short flood waits are slept through by Telethon, longer ones are handled in send()
        session = cfg.tg_session
        if getattr(cfg, "tg_session_string", ""):          # TG_SESSION_STRING (made on your PC) beats the file
            from telethon.sessions import StringSession
            try:
                session = StringSession(cfg.tg_session_string.strip().strip('"\''))
            except ValueError:
                raise NotLoggedIn("TG_SESSION_STRING is not a valid session string (only part of it was pasted?)")
        self.client = TelegramClient(session, cfg.tg_api_id, cfg.tg_api_hash,
                                     connection_retries=-1, retry_delay=5, flood_sleep_threshold=120)
        self.bot = None
        self.status = None
        self._last_games = 0.0

    async def start(self):
        from telethon import errors
        refused = (errors.AuthKeyDuplicatedError, errors.AuthKeyUnregisteredError, errors.SessionRevokedError,
                   errors.SessionExpiredError, errors.UserDeactivatedError)
        try:
            await self.client.connect()
            ok = await self.client.is_user_authorized()
        except refused as e:                                # Telegram ended this login: waiting will not fix it
            await self.client.disconnect()
            raise NotLoggedIn(refused_reason(e))
        if not ok:
            await self.client.disconnect()
            raise NotLoggedIn("this login is no longer valid (ended in Telegram -> Devices?). Make a new one."
                              if getattr(self.cfg, "tg_session_string", "") else "")
        self.bot = await self.client.get_entity(self.cfg.bot_username)
        me = await self.client.get_me()                    # to find your own line in the bot's "Group answers" list
        first, last = getattr(me, "first_name", "") or "", getattr(me, "last_name", "") or ""
        self.my_names = [n for n in {f"{first} {last}".strip(), first, getattr(me, "username", "") or ""} if n]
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
        return Incoming(m.chat_id, m.id, _with_links(m), btns, edited, bool(m.fwd_from), ts,
                        getattr(m, "reply_to_msg_id", None))

    async def _read(self, peer, **kw) -> list:
        """Read messages, but never hang: a stuck connection would silently stop every periodic check."""
        return await asyncio.wait_for(self.client.get_messages(peer, **kw), 90)

    async def recent(self, limit: int, chat=None) -> list:
        if chat is None:
            msgs = await self._read(self.bot, limit=limit)
            return [self._conv(m) for m in msgs if m is not None and not m.out]
        msgs = await self._read(chat, limit=limit, from_user=self.bot)   # bot's messages only
        return [self._conv(m) for m in msgs if m is not None and not m.out and m.sender_id == self.bot.id]

    async def history(self, chat, limit: int) -> list:
        """Both sides of the bot DM (chat=None) or of a BOUND team group, newest first, as (role, text, ts, msg_id).
        role: "bot" (@tdsiitmbot), "me" (your account/agent) or "teammate". No names or user ids are returned."""
        msgs = await self._read(self.bot if chat is None else chat, limit=limit)
        out = []
        for m in msgs:
            if m is None or not (m.raw_text or "").strip():
                continue
            role = "me" if m.out else "bot" if m.sender_id == self.bot.id else "teammate"
            out.append((role, m.raw_text, m.date.timestamp() if getattr(m, "date", None) else 0.0, m.id))
        return out

    MAX_FILE = 20_000_000

    async def files(self, msg_id: int, chat=None) -> tuple[list, int]:
        """Files and photos of ONE question by the task bot (with the rest of its album) -> ([(name, bytes)], missing).
        Other people's files are never downloaded."""
        peer = self.bot if chat is None else chat
        m = await self._read(peer, ids=msg_id)
        mine = lambda x: x is not None and not x.out and (chat is None or x.sender_id == self.bot.id)
        if not mine(m):
            return [], 0
        msgs = [m]
        if getattr(m, "grouped_id", None):
            near = await self._read(peer, ids=list(range(max(1, msg_id - 9), msg_id + 10)))
            msgs = [x for x in near if mine(x) and x.grouped_id == m.grouped_id]
        out, missing, used = [], 0, set()
        for x in msgs[:10]:
            f = getattr(x, "file", None)
            if f is None or getattr(x, "web_preview", None) or getattr(x, "sticker", None):
                continue
            name = os.path.basename((f.name or "").replace("\\", "/")).lstrip("._") or f"file_{x.id}{f.ext or ''}"
            if name in used:
                name = f"{x.id}_{name}"
            data = None
            if (f.size or 0) <= self.MAX_FILE:
                try:
                    data = await asyncio.wait_for(x.download_media(file=bytes), 60)
                except Exception as e:
                    log.warning("attachment not downloaded: %s", type(e).__name__)
            if data:
                used.add(name)
                out.append((name, data))
            else:
                missing += 1
        return out, missing

    def _team_conv(self, m) -> TeamMsg:
        """A group message as data for the engine. `mentioned` is Telegram's own flag: you were tagged, or it replies to
        one of your messages. No names or user ids are passed on."""
        role = "me" if m.out else "bot" if m.sender_id == self.bot.id else "teammate"
        return TeamMsg(m.chat_id, m.id, m.raw_text or "", role, m.date.timestamp() if getattr(m, "date", None) else 0.0,
                       getattr(m, "reply_to_msg_id", None), role == "teammate" and bool(getattr(m, "mentioned", False)))

    async def team_log(self, chat, limit: int) -> list:
        """Recent messages of a BOUND team group (everyone's), newest first. Forwards are left out."""
        msgs = await self._read(chat, limit=limit)
        return [self._team_conv(m) for m in msgs if m is not None and m.raw_text and not m.fwd_from]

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

        def team_member_msg(ev) -> bool:               # teammates (or you) in a bound group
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
            if not ev.message.fwd_from:
                await engine.on_team_message(self._team_conv(ev.message))

        @self.client.on(events.MessageEdited(func=team_member_msg))
        async def _team_text_edit(ev):                 # a teammate corrected a typo in their fragment
            if not ev.message.fwd_from:
                await engine.on_team_message(self._team_conv(ev.message))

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


async def run(cfg, db, agent, web=None) -> None:
    """One connected session. Returns when Telegram disconnects; raises NotLoggedIn when the login is missing or was
    ended by Telegram (also DURING the run, e.g. AuthKeyDuplicatedError), so the supervisor can wait without crashing.
    web: a web.Switch to show this run's status page on (the supervisor owns the HTTP server)."""
    lock = _lock(cfg.tg_session + ".lock")
    try:
        gw = TelethonGateway(cfg)
        await gw.start()
    except BaseException:
        lock.close()
        raise
    engine = P2Engine(cfg, db, agent, gw)
    await engine.load_settings()
    await engine.load_teams()
    if not engine.teams:
        await engine.discover_from_common(await gw.common_groups())
    gw.wire(engine)
    web_task, web_note = _start_web(cfg, engine, gw, web)
    await gw.notify(web_note)
    await gw.notify("🟢 TDS P2 agent online. Commands: !help !status !stop !resume !list !send <key> !skip <key> !selftest\n"
                    "Before you sleep: send !selftest here (or /test_agent to the bot) and wait for 🧪✅ Live test PASSED.")
    try:
        ai = await engine.aipipe_line()
        if ai:
            await gw.notify(ai)
    except Exception:
        log.warning("AIPipe usage check failed", exc_info=False)
    task = asyncio.create_task(gw.discovery_loop(engine))
    stask = asyncio.create_task(gw.sweep_loop(engine))
    try:
        await gw.client.run_until_disconnected()
    except Exception as e:
        if type(e).__name__ in _REFUSED:
            raise NotLoggedIn(refused_reason(e)) from None
        raise
    finally:
        task.cancel()
        stask.cancel()
        if web_task:
            web_task.cancel()
        try:
            await asyncio.wait_for(gw.client.disconnect(), 10)    # release the login at once (never two copies)
        except Exception:
            pass
        lock.close()


def _start_web(cfg, engine, gw, switch=None):
    """Optional status page. No PORT (no web host) -> nothing starts and the agent runs as before.
    With a switch (from the supervisor) the already-running server just shows this run's app."""
    if not cfg.port:
        return None, "🌐 No web port: status page off (the agent does not need it)."
    from .web import MIN_TOKEN, create_status_app, serve
    app = create_status_app(engine, cfg, token=cfg.status_token, connected=gw.client.is_connected)
    if switch is not None:
        switch.app, task = app, None
    else:
        task = asyncio.create_task(serve(app, cfg.port))
    url = cfg.public_base_url or f"(no public domain yet; port {cfg.port})"
    if len(cfg.status_token) >= MIN_TOKEN:
        return task, f"🌐 Status page: {url}  (sign in with your STATUS_TOKEN; {url}/healthz is public)"
    if cfg.status_token:
        return task, f"🌐 STATUS_TOKEN is shorter than {MIN_TOKEN} characters, so the status page stays OFF. Only {url}/healthz works."
    return task, f"🌐 Only {url}/healthz is on. Set STATUS_TOKEN (24+ random characters) in Railway to enable the status page."


def _ask(prompt: str, secret: bool = False) -> str:
    """Prompt that fails with a clear message instead of a silent exit when the console cannot take typing."""
    import getpass
    import sys
    try:
        if secret:
            return getpass.getpass(prompt)
        print(prompt, end="", flush=True)
        line = sys.stdin.readline()
        if not line:
            raise EOFError
        return line.strip()
    except (EOFError, KeyboardInterrupt, OSError):
        raise SystemExit(
            "\nThis console cannot take typed input, so the login stopped here.\n"
            "Log in on YOUR PC instead:  python -m tdsagent.userbot login --string\n"
            "then put the copied text into the Railway variable TG_SESSION_STRING.") from None


def _to_clipboard(text: str) -> bool:
    import subprocess
    import sys
    cmds = [["clip"]] if sys.platform == "win32" else [["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]]
    for cmd in cmds:
        try:
            enc = "utf-16-le" if cmd == ["clip"] else "utf-8"
            subprocess.run(cmd, input=text.encode(enc), check=True, timeout=10, capture_output=True)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def _start(c) -> None:
    """Our prompts (clear errors) instead of Telethon's; `with TelegramClient` would run its own start() first."""
    c.start(phone=lambda: _ask("Phone number with country code (e.g. +91...): "),
            code_callback=lambda: _ask("Code from your Telegram app: "),
            password=lambda: _ask("2FA password (hidden): ", secret=True))


def login(cfg, as_string: bool = False) -> None:
    """Interactive login in YOUR terminal. Codes/passwords are typed here and never pass through any chat or log.

    as_string=True (run on your PC): the login becomes a session STRING copied to your clipboard, for the Railway
    variable TG_SESSION_STRING. Use it when the server console cannot take typing. The string is full access to your
    account: paste it only into Railway Variables, never into a chat, file in git, or screenshot."""
    from telethon.sync import TelegramClient
    try:
        asyncio.get_event_loop()
    except RuntimeError:                       # Python 3.14+: no loop is created for us any more
        asyncio.set_event_loop(asyncio.new_event_loop())
    if as_string:
        from telethon.sessions import StringSession
        c = TelegramClient(StringSession(), cfg.tg_api_id, cfg.tg_api_hash)
        try:
            _start(c)
            me = c.get_me()
            text = c.session.save()
        finally:
            c.disconnect()                     # never stay connected here: Railway will use this login
        print(f"Logged in as {me.first_name}.")
        if _to_clipboard(text):
            print("The session string is now on your CLIPBOARD (it is not printed here).\n"
                  "Railway -> your service -> Variables -> New Variable: name TG_SESSION_STRING, value: paste (Ctrl+V).\n"
                  "Then copy something else to clear your clipboard. Do NOT run the agent on this PC with it.")
        else:
            print("Could not reach the clipboard. Session string (full access to your account; paste it ONLY into "
                  "the Railway variable TG_SESSION_STRING, then clear this window):\n\n" + text + "\n")
        return
    os.makedirs(os.path.dirname(cfg.tg_session) or ".", exist_ok=True)
    tmp = cfg.tg_session + ".login-tmp"          # a dropped console never leaves a half-made session behind
    for leftover in (tmp + ".session", tmp + ".session-journal"):
        if os.path.exists(leftover):
            os.remove(leftover)
    ok = False
    try:
        c = TelegramClient(tmp, cfg.tg_api_id, cfg.tg_api_hash)
        try:
            _start(c)
            me = c.get_me()
        finally:
            c.disconnect()
        ok = True
    finally:
        if ok:
            os.replace(tmp + ".session", cfg.tg_session + ".session")
            try:
                os.chmod(cfg.tg_session + ".session", 0o600)
            except OSError:
                pass
        else:
            for leftover in (tmp + ".session", tmp + ".session-journal"):
                if os.path.exists(leftover):
                    os.remove(leftover)
    print(f"Logged in as {me.first_name}. Session saved to {cfg.tg_session}.session (keep it private, never share it).\n"
          "The agent picks it up within a minute.")
