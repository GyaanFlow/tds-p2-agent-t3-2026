"""Environment-driven settings. Nothing here is platform specific: Cloud Run,
Render, HF Spaces, Fly, a VPS or a laptop all just set env vars."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def load_dotenv(path: str | None = None) -> int:
    """Tiny .env reader (no dependency): KEY=VALUE, `export`, quotes, `# comments`. Real environment variables win.
    Forgiving on purpose: also reads `KEY: value` lines (how dashboards display variables) and UTF-16 files
    (what Windows PowerShell/Notepad may write)."""
    import re
    path = path or os.getenv("ENV_FILE", ".env")
    n = 0
    try:
        raw = open(path, "rb").read()
    except OSError:
        return 0
    found: dict[str, str] = {}
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:200] else raw.decode("utf-8-sig", "replace")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        if re.match(r"[A-Za-z_][A-Za-z0-9_]*\s*=", line):
            k, _, v = line.partition("=")
        elif re.match(r"[A-Za-z_][A-Za-z0-9_]*\s*:\s*\S", line):
            k, _, v = line.partition(":")
        else:
            continue
        k, v = k.strip(), v.strip()
        if v and v[0] in "\"'" and v.count(v[0]) >= 2:
            v = v[1:v.index(v[0], 1)]
        else:
            # `NAME=   # note` is an empty value, not the note itself (a half-filled .env.example must stay harmless)
            v = re.split(r"\s#|^#(?=\s|$)", v, maxsplit=1)[0].strip()
        if k and k.replace("_", "").isalnum() and v != "":
            found[k] = v                        # a name listed twice: the LAST value wins (usual .env rule)
    for k, v in found.items():
        if k not in os.environ:                 # real environment variables (Railway Variables) still win
            os.environ[k] = v
            n += 1
    return n


def check_admin_ids(value: str) -> None:
    bad = [p.strip() for p in (value or "").replace(";", ",").split(",") if p.strip() and not p.strip().lstrip("-").isdigit()]
    if bad:
        raise ValueError(f"ADMIN_IDS must be numeric Telegram ids (got {bad[0]!r}). Get yours from @userinfobot.")


def _ids(value: str) -> frozenset[int]:
    out = set()
    for part in (value or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return frozenset(out)


@dataclass
class ProviderSpec:
    name: str
    base_url: str
    api_key: str
    model: str
    kind: str = "openai"      # "openai" = chat-completions API; "anthropic" = Claude Messages API
    tier: str = "cheap"       # "cheap" answers first; "strong" is used to escalate uncertain answers


@dataclass
class Settings:
    bot_token: str = ""
    admin_ids: frozenset = frozenset()
    webhook_url: str = ""          # empty -> long polling (works anywhere, no public URL needed)
    webhook_secret: str = ""
    admin_api_key: str = ""        # bearer for /admin/* HTTP endpoints; empty disables them
    db_path: str = "data/agent.db"
    data_dir: str = "data"
    secret_key: str = ""           # encrypts per-user tokens at rest
    email_regex: str = r"^\d{2}[a-z]\d{7}@(ds|es)\.study\.iitm\.ac\.in$"
    auto_approve: bool = False     # False = SaaS gate: owner must approve each student
    daily_limit: int = 30
    max_concurrent_tasks: int = 4
    task_timeout: float = 150.0
    max_steps: int = 12
    understand: bool = False       # study the question (what is asked, exact answer form) before solving; on from the environment
    solve_seconds: float = 420.0   # P2 agent: time for one question (always cut to the question's own deadline)
    sc_samples: int = 1            # >1 enables self-consistency voting (costly)
    verify_pass: bool = True
    sandbox_cpu_s: int = 20
    sandbox_mem_mb: int = 1536
    sandbox_wall_s: float = 40.0
    max_upload_mb: int = 10
    mode: str = "saas"             # saas (owner-approved multi-user) | personal (admins only) | grader (one-reply JSON bot)
    reply_budget: float = 150.0    # grader mode: hard wall for the whole reply
    public_base_url: str = ""
    status_token: str = ""         # userbot status page on the public URL; "" = only /healthz
    port: int = 0                  # set by Railway/most hosts; 0 = no web server (the agent works without one)
    log_dir: str = "data/logs"
    log_ttl_days: int = 14
    memory_scope: str = "tenant"   # tenant | global | off
    sandbox_network: bool = False  # True lets agent code reach the internet (self-hosters; weaker isolation)
    profile_files: bool = True     # DS-STAR-style: summarise attached/downloaded data files before the model plans
    ctx_clear_chars: int = 40000   # clear OLD tool outputs once the transcript exceeds this (context engineering)
    adaptive: bool = True          # escalate to a 3-run vote only when the first answer is uncertain
    burst_per_min: int = 6
    bot_username: str = "tdsiitmbot"
    tg_api_id: int = 0
    tg_api_hash: str = ""
    tg_session: str = "secrets/tg"
    tg_session_string: str = ""    # TG_SESSION_STRING from `login --string` on your PC (beats the file)
    status_chat: str = "me"        # where the userbot reports and takes !commands ("me" = Saved Messages)
    auto_general: bool = True      # auto-submit general tool tasks
    auto_guess: bool = False       # guess/group tasks wait for your !send by default
    auto_team: bool = False        # answers inside a bound team group wait for your !send by default
    auto_relay: bool = True        # Agent Relay: share your fragment + submit the combined code automatically
    auto_bind_team: bool = True    # find the P2 team group by itself (groups shared with the bot + the menu's group name)
    selftest_daily: str = "23:00"  # "HH:MM" (IST): send /test_agent once a day and report PASS/FAIL ("" = off)
    verdict_wait: int = 180        # seconds to wait for the bot's verdict before warning you
    min_confidence: float = 0.6
    deadline_margin: float = 45.0
    # autonomy (P2 userbot): "full" = decides and submits by itself in the bot DM and the bound team group; only
    # critical items wait for you, and a draft you do not answer is sent by the agent before the deadline.
    # "assist" = the older draft-first behaviour driven by the AUTO_* flags.
    autonomy: str = "full"
    self_check: bool = True          # low confidence: a second independent solve must agree before trusting it
    fallback_minutes: float = 30.0   # an unanswered draft is sent at the latest this long before its deadline ...
    fallback_idle_minutes: float = 120.0  # ... or this long after it was made, whichever comes first
    auto_retry: int = 2              # after the bot rejects an answer: re-solve with its feedback, this many times
    group_msgs_per_hour: int = 8     # cap on the agent's own posts per team group per hour (no spam)
    agreement_rule: str = ""         # your standing rule for agreement games, e.g. "always pick 0.5"
    digest_daily: str = "08:00"      # "HH:MM" IST: morning summary of what the agent did ("" = off)
    history_messages: int = 80       # past messages of the chat (bot DM / team group) given to the solver as context
    history_teammates: bool = True   # include teammates' group messages in that context (anonymised, redacted)
    team_listen: bool = True         # a teammate tags you in the team group: re-check that answer, fix it, reply
    discovery_minutes: int = 30
    catchup_hours: float = 6.0      # on restart, replay bot messages missed within this window
    sweep_seconds: int = 120        # periodic re-read of the bot chat (Telegram only pushes to connected clients)
    sweep_limit: int = 15
    auto_open: bool = True
    github_token: str = ""
    github_auto_create: bool = True
    sandbox_env_pass: list = field(default_factory=list)   # env var NAMES whose values agent code may read (e.g. A_SITE_TOKENGN)
    providers: list = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        check_admin_ids(os.getenv("ADMIN_IDS", ""))
        s = cls(
            bot_token=os.getenv("BOT_TOKEN", ""),
            admin_ids=_ids(os.getenv("ADMIN_IDS", "")),
            webhook_url=os.getenv("WEBHOOK_URL", "").rstrip("/"),
            webhook_secret=os.getenv("WEBHOOK_SECRET", ""),
            admin_api_key=os.getenv("ADMIN_API_KEY", ""),
            db_path=os.getenv("DB_PATH", "data/agent.db"),
            data_dir=os.getenv("DATA_DIR", "data"),
            secret_key=os.getenv("SECRET_KEY", ""),
            email_regex=os.getenv("EMAIL_REGEX", cls.email_regex),
            auto_approve=os.getenv("AUTO_APPROVE", "0") == "1",
            daily_limit=_int("DAILY_LIMIT", 30),
            max_concurrent_tasks=_int("MAX_CONCURRENT_TASKS", 4),
            task_timeout=_float("TASK_TIMEOUT", 150.0),
            max_steps=_int("MAX_STEPS", 12),
            understand=os.getenv("UNDERSTAND", "1") != "0",
            solve_seconds=_float("SOLVE_SECONDS", _float("TASK_TIMEOUT", 420.0)),
            sc_samples=_int("SC_SAMPLES", 1),
            verify_pass=os.getenv("VERIFY_PASS", "1") != "0",
            sandbox_cpu_s=_int("SANDBOX_CPU_S", 20),
            sandbox_mem_mb=_int("SANDBOX_MEM_MB", 1536),
            sandbox_wall_s=_float("SANDBOX_WALL_S", 40.0),
            max_upload_mb=_int("MAX_UPLOAD_MB", 10),
            mode=os.getenv("MODE", "saas").lower(),
            reply_budget=_float("REPLY_BUDGET", 150.0),
            public_base_url=_public_url(),
            status_token=os.getenv("STATUS_TOKEN", "").strip(),
            port=_int("PORT", 0),
            log_dir=os.getenv("LOG_DIR", "data/logs"),
            log_ttl_days=_int("LOG_TTL_DAYS", 14),
            memory_scope=os.getenv("MEMORY_SCOPE", "tenant").lower(),
            sandbox_network=os.getenv("SANDBOX_NETWORK", "0") == "1",
            adaptive=os.getenv("ADAPTIVE", "1") != "0",
            profile_files=os.getenv("PROFILE_FILES", "1") != "0",
            ctx_clear_chars=_int("CTX_CLEAR_CHARS", 40000),
            burst_per_min=_int("BURST_PER_MIN", 6),
            bot_username=os.getenv("BOT_USERNAME", "tdsiitmbot").lstrip("@"),
            tg_api_id=_int("TG_API_ID", 0),
            tg_api_hash=os.getenv("TG_API_HASH", "").strip(),
            tg_session=os.getenv("TG_SESSION", "secrets/tg"),
            tg_session_string="".join(os.getenv("TG_SESSION_STRING", "").split()).strip("\"'"),   # forgive pasted quotes/line breaks
            status_chat=os.getenv("STATUS_CHAT", "me"),
            auto_general=os.getenv("AUTO_GENERAL", "1") == "1",
            auto_guess=os.getenv("AUTO_GUESS", "0") == "1",
            auto_team=os.getenv("AUTO_TEAM", "0") == "1",
            auto_relay=os.getenv("AUTO_RELAY", "1") == "1",
            auto_bind_team=os.getenv("AUTO_BIND_TEAM", "1") == "1",
            selftest_daily=os.getenv("SELFTEST_DAILY", "23:00").strip(),
            verdict_wait=max(60, _int("VERDICT_WAIT", 180)),
            min_confidence=_float("MIN_CONFIDENCE", 0.6),
            deadline_margin=_float("DEADLINE_MARGIN", 45.0),
            autonomy=(os.getenv("AUTONOMY", "full").strip().lower() if os.getenv("AUTONOMY", "full").strip().lower()
                      in ("full", "assist") else "full"),
            self_check=os.getenv("SELF_CHECK", "1") == "1",
            fallback_minutes=_float("FALLBACK_MINUTES", 30.0),
            fallback_idle_minutes=_float("FALLBACK_IDLE_MINUTES", 120.0),
            auto_retry=max(0, min(3, _int("AUTO_RETRY", 2))),
            group_msgs_per_hour=max(1, _int("GROUP_MSGS_PER_HOUR", 8)),
            agreement_rule=os.getenv("AGREEMENT_RULE", "").strip()[:200],
            digest_daily=os.getenv("DIGEST_DAILY", "08:00").strip(),
            history_messages=max(0, min(200, _int("HISTORY_MESSAGES", 80))),
            history_teammates=os.getenv("HISTORY_TEAMMATES", "1") == "1",
            team_listen=os.getenv("TEAM_LISTEN", "1") == "1",
            discovery_minutes=_int("DISCOVERY_MINUTES", 30),
            catchup_hours=float(os.getenv("CATCHUP_HOURS", "6") or 6),
            sweep_seconds=max(30, _int("SWEEP_SECONDS", 120)),
            sweep_limit=_int("SWEEP_LIMIT", 15),
            auto_open=os.getenv("AUTO_OPEN", "1") == "1",
            github_token=os.getenv("GITHUB_TOKEN", ""),
            github_auto_create=os.getenv("GITHUB_AUTO_CREATE", "1") == "1",
            sandbox_env_pass=[n.strip() for n in os.getenv("SANDBOX_ENV_PASS", "").split(",") if n.strip()],
        )
        s.providers = build_providers()
        return s


def _public_url() -> str:
    for k in ("PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL"):
        if os.getenv(k):
            return os.environ[k].rstrip("/")
    if os.getenv("RAILWAY_PUBLIC_DOMAIN"):
        return "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    return os.getenv("WEBHOOK_URL", "").rstrip("/")


def _pair(specs: list, name: str, base: str, key: str, cheap: str, strong: str, kind: str = "openai") -> None:
    """Add a provider's cheap model and (optionally) its strong model. Empty model = not added."""
    if cheap:
        specs.append(ProviderSpec(name, base, key, cheap, kind, "cheap"))
    if strong and strong != cheap:
        specs.append(ProviderSpec(f"{name}-strong", base, key, strong, kind, "strong"))


def build_providers() -> list[ProviderSpec]:
    """Server-funded provider chain. Any subset works.

    Every provider can have a cheap model (answers first, saves credit) and a strong model
    (used only to escalate an uncertain answer, or in /careful mode). With several keys set
    (e.g. GPT + Claude) they back each other up: a failing provider falls through to the next."""
    specs: list[ProviderSpec] = []
    if os.getenv("AIPIPE_TOKEN"):
        tok = os.environ["AIPIPE_TOKEN"]
        _pair(specs, "aipipe", os.getenv("AIPIPE_BASE", "https://aipipe.org/openai/v1"), tok,
              os.getenv("AIPIPE_MODEL", "gpt-5.4-mini"), os.getenv("AIPIPE_STRONG_MODEL", "gpt-5.4"))
        # the free weekly budget is limited: gpt-5.4-mini answers, gpt-5.4 is asked only when it is unsure
        # (gpt-4.1-nano / gpt-5-nano are retired by OpenAI and return 404 through AIPipe; checked 2026-12-18)
        # AIPipe's OpenRouter route reaches Claude and other non-OpenAI models with the same token
        _pair(specs, "aipipe-or", os.getenv("AIPIPE_OPENROUTER_BASE", "https://aipipe.org/openrouter/v1"), tok,
              os.getenv("AIPIPE_OPENROUTER_MODEL", ""), os.getenv("AIPIPE_OPENROUTER_STRONG_MODEL", ""))
    if os.getenv("OPENAI_API_KEY"):
        _pair(specs, "openai", os.getenv("OPENAI_BASE", "https://api.openai.com/v1"), os.environ["OPENAI_API_KEY"],
              os.getenv("OPENAI_MODEL", "gpt-5.4-mini"), os.getenv("OPENAI_STRONG_MODEL", "gpt-5.5"))
    if os.getenv("ANTHROPIC_API_KEY"):
        _pair(specs, "claude", os.getenv("ANTHROPIC_BASE", "https://api.anthropic.com"), os.environ["ANTHROPIC_API_KEY"],
              os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"), os.getenv("ANTHROPIC_STRONG_MODEL", "claude-opus-5-5"),
              kind="anthropic")
    if os.getenv("OPENROUTER_API_KEY"):
        specs.append(ProviderSpec("openrouter", os.getenv("OPENROUTER_BASE", "https://openrouter.ai/api/v1"),
                                  os.environ["OPENROUTER_API_KEY"],
                                  os.getenv("OPENROUTER_MODEL", "deepseek/deepseek-chat-v3.1:free")))
    if os.getenv("GEMINI_API_KEY"):
        specs.append(ProviderSpec("gemini", os.getenv("GEMINI_BASE",
                                  "https://generativelanguage.googleapis.com/v1beta/openai"),
                                  os.environ["GEMINI_API_KEY"], os.getenv("GEMINI_MODEL", "gemini-2.5-flash")))
    if os.getenv("GROQ_API_KEY"):
        specs.append(ProviderSpec("groq", os.getenv("GROQ_BASE", "https://api.groq.com/openai/v1"),
                                  os.environ["GROQ_API_KEY"], os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")))
    if os.getenv("CUSTOM_LLM_BASE") and os.getenv("CUSTOM_LLM_KEY"):
        specs.append(ProviderSpec("custom", os.environ["CUSTOM_LLM_BASE"], os.environ["CUSTOM_LLM_KEY"],
                                  os.getenv("CUSTOM_LLM_MODEL", "gpt-4o-mini")))
    out = []
    for sp in specs:                      # comma-separated keys = rotation pool (a capped key is skipped)
        keys = [k.strip() for k in sp.api_key.split(",") if k.strip()]
        for i, k in enumerate(keys):
            out.append(ProviderSpec(sp.name if i == 0 else f"{sp.name}#{i + 1}", sp.base_url, k, sp.model,
                                    sp.kind, sp.tier))
    order = [n.strip() for n in os.getenv("LLM_ORDER", "").split(",") if n.strip()]
    if order:                             # e.g. LLM_ORDER=claude,openai,aipipe  (unlisted providers keep their place after)
        rank = {n: i for i, n in enumerate(order)}
        out.sort(key=lambda s: rank.get(s.name.split("#")[0].removesuffix("-strong"), len(order)))
    return out
