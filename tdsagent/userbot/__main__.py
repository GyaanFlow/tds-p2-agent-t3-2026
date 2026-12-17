"""python -m tdsagent.userbot login [--string]   |   python -m tdsagent.userbot run"""
import asyncio
import logging
import os
import sys
import time

from ..config import Settings
from ..factory import build
from ..security import install_log_redaction
from . import gateway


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
    install_log_redaction()
    cfg, db, agent = build(cfg)
    waited = 0
    while True:                       # not logged in yet: wait instead of crash-looping (Railway gives up after 10)
        try:
            asyncio.run(gateway.run(cfg, db, agent))
            return 0
        except gateway.NotLoggedIn as e:
            if waited % 600 == 0:
                why = f" ({e})" if str(e) else ""
                logging.getLogger("tg-user").warning(
                    "Telegram session is not logged in%s. Fix: on your PC run `python -m tdsagent.userbot login --string` "
                    "and put the result in the variable TG_SESSION_STRING (replace the old value), or `railway ssh` then "
                    "`/app/docker/entrypoint.sh login`. Checking again every 60 s.", why)
            time.sleep(60)
            waited += 60


if __name__ == "__main__":
    sys.exit(main())
