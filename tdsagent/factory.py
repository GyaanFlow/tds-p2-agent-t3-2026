"""One place that assembles the agent so every entry point (bot, userbot) behaves the same."""
import os

from .agent import Agent
from .config import Settings
from .db import DB
from .githubgw import GitHubGateway
from .llm import LLMChain


def build(cfg: Settings | None = None):
    cfg = cfg or Settings.from_env()
    db = DB(cfg.db_path)
    known = [os.environ[n] for n in cfg.sandbox_env_pass if os.environ.get(n)] + [cfg.bot_token]
    gh = GitHubGateway(cfg.github_token, db, allow_create=cfg.github_auto_create, known_secrets=known) if cfg.github_token else None
    return cfg, db, Agent(cfg, LLMChain(cfg.providers), github=gh)
