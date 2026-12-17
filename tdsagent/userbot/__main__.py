"""python -m tdsagent.userbot login   |   python -m tdsagent.userbot run"""
import asyncio
import logging
import os
import sys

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
        gateway.login(cfg)
        return 0
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    install_log_redaction()
    cfg, db, agent = build(cfg)
    asyncio.run(gateway.run(cfg, db, agent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
