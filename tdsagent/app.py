"""FastAPI host: health probes, Telegram webhook OR long-polling (auto), small admin API."""
from __future__ import annotations

import asyncio
import hmac
import re
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse

from .bot import Bot
from .config import Settings
from .factory import build as build_agent
from . import runlog
from .security import Vault, install_log_redaction
from .telegram import Telegram, TelegramError

log = logging.getLogger("app")


async def poll_loop(bot: Bot, stop: asyncio.Event) -> None:
    off = await bot.db.get_offset()
    delay = 1.0
    while not stop.is_set():
        try:
            for u in await bot.tg.get_updates(off, 40):
                off = u["update_id"] + 1
                bot.spawn(bot.handle_update(u))
            await bot.db.set_offset(off)
            delay = 1.0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("poll error %s; retry in %.0fs", type(e).__name__, delay)
            await asyncio.sleep(delay)
            delay = min(30.0, delay * 2)


async def ensure_webhook(bot: Bot, cfg: Settings, stop: asyncio.Event) -> None:
    """Register the webhook, retrying with backoff: a transient network error must not leave the bot deaf."""
    delay = 2.0
    while not stop.is_set():
        try:
            await bot.tg.set_webhook(f"{cfg.webhook_url}/tg/{cfg.webhook_secret}", cfg.webhook_secret)
            log.info("webhook registered")
            return
        except TelegramError as e:
            if "unauthorized" in str(e).lower():
                log.error("Telegram rejected BOT_TOKEN; webhook not registered")
                return
            log.warning("setWebhook failed (%s); retry in %.0fs", e, delay)
            await asyncio.sleep(delay)
            delay = min(60.0, delay * 2)


def create_app(cfg: Settings | None = None, *, bot: Bot | None = None) -> FastAPI:
    cfg = cfg or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
        if bot is None:
            if not cfg.bot_token:
                raise RuntimeError("BOT_TOKEN is required")
            if not re.fullmatch(r"\d{6,12}:[A-Za-z0-9_-]{30,}", cfg.bot_token):
                raise RuntimeError("BOT_TOKEN does not look like a BotFather token (expected 123456:ABC-...)")
            if not cfg.admin_ids:
                raise RuntimeError("ADMIN_IDS is required (your Telegram numeric id)")
            if not cfg.providers:
                log.warning("No LLM provider key is set (AIPIPE_TOKEN, OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, "
                            "GROQ_API_KEY, OPENROUTER_API_KEY or CUSTOM_LLM_*): the bot will start but cannot solve anything")
            os.makedirs(cfg.data_dir, exist_ok=True)
            tg = Telegram(cfg.bot_token)
            _, db, agent = build_agent(cfg)          # same assembly as the userbot: includes the GitHub gateway
            if agent.github:
                log.info("GitHub gateway enabled (GITHUB_TOKEN set)")
            b = Bot(cfg, db, tg, agent, Vault(cfg.secret_key))
        else:
            b = bot
        install_log_redaction()
        try:
            await b.db.prune_lessons()
        except Exception:
            log.warning("lesson pruning failed", exc_info=True)
        runlog.prune(cfg.log_dir, cfg.log_ttl_days)
        app.state.bot, app.state.stop, app.state.poller = b, asyncio.Event(), None
        if bot is None:
            if cfg.webhook_url:
                if not cfg.webhook_secret:
                    raise RuntimeError("WEBHOOK_SECRET is required with WEBHOOK_URL")
                app.state.poller = asyncio.create_task(ensure_webhook(b, cfg, app.state.stop))
            else:
                try:
                    await b.tg.delete_webhook()
                except TelegramError as e:
                    if "unauthorized" in str(e).lower():
                        raise RuntimeError("Telegram rejected BOT_TOKEN (Unauthorized). Check the token from @BotFather.") from None
                    log.warning("deleteWebhook failed (%s); polling will keep retrying", e)
                app.state.poller = asyncio.create_task(poll_loop(b, app.state.stop))
        log.info("started: providers=%s mode=%s", [p.name for p in b.agent.llm.specs],
                 "webhook" if cfg.webhook_url else "polling")
        yield
        app.state.stop.set()
        if app.state.poller:
            app.state.poller.cancel()
        await b.drain()
        if bot is None:
            await b.tg.aclose()
            b.db.close()

    app = FastAPI(title="TDS Agent", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/readyz")
    async def readyz(request: Request):
        b: Bot = request.app.state.bot
        return {"ok": b.agent.llm.available, "providers": b.agent.llm.health()}

    @app.post("/tg/{secret}")
    async def webhook(secret: str, request: Request, x_telegram_bot_api_secret_token: str = Header(default="")):
        ws = cfg.webhook_secret.encode()
        if not ws or not (hmac.compare_digest(secret.encode(), ws) and hmac.compare_digest(x_telegram_bot_api_secret_token.encode(), ws)):
            raise HTTPException(status_code=404)
        raw = await request.body()
        if len(raw) > 1_000_000:
            raise HTTPException(status_code=413)
        try:
            update = json.loads(raw)
        except ValueError:
            raise HTTPException(status_code=400) from None
        if not isinstance(update, dict):
            raise HTTPException(status_code=400)
        request.app.state.bot.spawn(request.app.state.bot.handle_update(update))
        return {"ok": True}

    @app.get("/logs/{name}")
    async def get_log(name: str):
        p = runlog.path_for(cfg.log_dir, name[:-6] if name.endswith(".jsonl") else name)
        if not p or not os.path.isfile(p):
            raise HTTPException(status_code=404)
        return FileResponse(p, media_type="text/plain; charset=utf-8")

    @app.get("/admin/stats")
    async def admin_stats(request: Request, authorization: str = Header(default="")):
        if not cfg.admin_api_key or not hmac.compare_digest(authorization.encode(), f"Bearer {cfg.admin_api_key}".encode()):
            raise HTTPException(status_code=404)
        b: Bot = request.app.state.bot
        return {**await b.db.stats(), "providers": b.agent.llm.health()}

    return app


def app_factory() -> FastAPI:  # uvicorn --factory tdsagent.app:app_factory
    return create_app()
