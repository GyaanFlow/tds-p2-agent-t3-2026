"""python -m tdsagent.userbot login [--string]   |   python -m tdsagent.userbot run"""
import asyncio
import logging
import os
import signal
import sys

from ..config import Settings
from ..factory import build
from ..security import install_log_redaction
from . import gateway

log = logging.getLogger("tg-user")


def startup_delay() -> float:
    """On Railway a redeploy starts the NEW copy before the OLD one has stopped. Two copies on one Telegram login get
    it killed for good (AuthKeyDuplicatedError). So on Railway wait a little before connecting; START_DELAY overrides."""
    raw = os.getenv("START_DELAY", "")
    if raw.strip():
        try:
            return max(0.0, min(600.0, float(raw)))
        except ValueError:
            pass
    return 25.0 if os.getenv("RAILWAY_DEPLOYMENT_ID") or os.getenv("RAILWAY_ENVIRONMENT") else 0.0


async def supervise(cfg, db, agent, *, delay: float | None = None, sleep=asyncio.sleep, max_rounds: int = 0) -> int:
    """Keeps the agent up for the life of the process: waits for a login instead of crash-looping, reconnects after a
    network drop, never lets one copy linger (SIGTERM disconnects at once), and keeps /healthz answering throughout."""
    state = {"telegram": "starting"}
    switch = server = None
    if cfg.port:
        from .web import Switch, create_waiting_app, serve
        waiting = create_waiting_app(state)
        switch = Switch(waiting)
        server = asyncio.create_task(serve(switch, cfg.port))
    stop = asyncio.Event()
    try:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
    except (NotImplementedError, RuntimeError, AttributeError, ValueError):
        pass                                             # Windows: Ctrl+C still raises KeyboardInterrupt

    async def pause(seconds: float) -> bool:
        """Sleep unless asked to stop; True = stop requested."""
        if seconds <= 0:
            return stop.is_set()
        t = asyncio.create_task(stop.wait())
        await asyncio.wait({t, asyncio.create_task(sleep(seconds))}, return_when=asyncio.FIRST_COMPLETED)
        t.cancel()
        return stop.is_set()

    delay = startup_delay() if delay is None else delay
    if delay:
        log.info("Waiting %.0f s before connecting so a previous deploy can stop first (one login, one copy).", delay)
    rounds, backoff, waited, last_reason = 0, 5.0, 0, ""
    try:
        if await pause(delay):
            return 0
        while not stop.is_set():
            rounds += 1
            run = asyncio.create_task(gateway.run(cfg, db, agent, web=switch))
            halt = asyncio.create_task(stop.wait())
            await asyncio.wait({run, halt}, return_when=asyncio.FIRST_COMPLETED)
            halt.cancel()
            if stop.is_set():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
                log.info("Stopped: Telegram disconnected cleanly.")
                return 0
            exc = run.exception()
            if switch is not None:
                switch.app = waiting
            if isinstance(exc, gateway.NotLoggedIn):
                state["telegram"] = "login needed"
                reason = str(exc) or "no Telegram login yet"
                if reason != last_reason or waited % 600 == 0:
                    log.warning("Telegram session is not logged in (%s). Fix: on your PC run "
                                "`python make_session.py` (DEPLOY.md step 5) and put the result in the variable "
                                "TG_SESSION_STRING (replace the old value). Checking again every 60 s.", reason)
                last_reason = reason
                waited += 60
                wait = 60.0
            elif isinstance(exc, gateway.AlreadyRunning):
                state["telegram"] = "reconnecting"
                log.warning("%s Waiting 60 s.", exc)
                wait = 60.0
            elif exc is None:
                state["telegram"] = "reconnecting"
                log.warning("Telegram disconnected; reconnecting in 5 s.")
                backoff, wait = 5.0, 5.0
            else:
                state["telegram"] = "reconnecting"
                log.error("Agent stopped with %s: %s. Restarting in %.0f s.", type(exc).__name__, exc, backoff,
                          exc_info=exc)
                wait, backoff = backoff, min(300.0, backoff * 2)
            if max_rounds and rounds >= max_rounds:
                return 1
            if await pause(wait):
                return 0
        return 0
    finally:
        if server:
            server.cancel()


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    cfg = Settings.from_env()
    if not (cfg.tg_api_id and cfg.tg_api_hash):
        print("Set TG_API_ID and TG_API_HASH (from https://my.telegram.org) in your .env first.")
        return 2
    if cmd == "login":
        gateway.login(cfg, as_string="--string" in sys.argv[2:])
        return 0
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(os.getenv("TELETHON_LOG_LEVEL", "WARNING"))   # no connect/disconnect spam
    install_log_redaction()
    cfg, db, agent = build(cfg)
    try:
        return asyncio.run(supervise(cfg, db, agent))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
