"""Check the keys in .env against the real services. Prints only OK / FAIL and short reasons, NEVER a value.

    python scripts/check_env.py

Telegram is only format-checked here: logging in from this PC would start a second copy next to Railway."""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tdsagent.config import Settings          # noqa: E402  (loads .env)
from tdsagent.llm.client import LLMChain       # noqa: E402
from tdsagent.security import redact           # noqa: E402

SECRET_NAMES = ("TG_API_HASH", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AIPIPE_TOKEN", "GITHUB_TOKEN")
results: list[bool] = []


def say(ok, name, detail=""):
    results.append(bool(ok) or ok is None)
    mark = "OK  " if ok else ("--  " if ok is None else "FAIL")
    print(f"[{mark}] {name}{': ' + detail if detail else ''}")


def clean(text: str) -> str:
    known = [os.environ.get(n, "") for n in SECRET_NAMES if os.environ.get(n)]
    return redact(str(text), known)[:200]


def check_formats():
    tid, th = os.getenv("TG_API_ID", "").strip(), os.getenv("TG_API_HASH", "").strip()
    say(tid.isdigit(), "TG_API_ID", "digits" if tid.isdigit() else ("empty" if not tid else "must be only digits"))
    say(bool(re.fullmatch(r"[0-9a-f]{32}", th)), "TG_API_HASH",
        "32 hex characters" if re.fullmatch(r"[0-9a-f]{32}", th) else ("empty" if not th else "must be 32 characters 0-9 a-f"))
    for name, pat, hint in [("OPENAI_API_KEY", r"sk-[A-Za-z0-9_\-]{20,}", "starts with sk-"),
                            ("ANTHROPIC_API_KEY", r"sk-ant-[A-Za-z0-9_\-]{20,}", "starts with sk-ant-"),
                            ("GITHUB_TOKEN", r"(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})", "starts with ghp_ or github_pat_")]:
        v = os.getenv(name, "").strip()
        if v:
            say(bool(re.fullmatch(pat, v)), f"{name} format", "looks right" if re.fullmatch(pat, v) else f"expected: {hint}")
        if v != os.getenv(name, ""):
            say(False, name, "has spaces around the value: remove them")
    st = os.getenv("SELFTEST_DAILY", "").strip()
    if st:
        say(bool(re.fullmatch(r"\d{1,2}:\d{2}", st)), "SELFTEST_DAILY", "HH:MM" if re.fullmatch(r"\d{1,2}:\d{2}", st) else "use HH:MM, e.g. 23:00")
    say(os.getenv("APP_ROLE", "") == "userbot", "APP_ROLE", "userbot" if os.getenv("APP_ROLE") == "userbot" else "should be userbot")


async def check_aipipe():
    tok = os.getenv("AIPIPE_TOKEN", "").strip()
    if not tok:
        return say(None, "AIPIPE_TOKEN", "not set (optional; free for IITM students at https://aipipe.org/login)")
    from tdsagent.llm import aipipe
    bad = aipipe.token_shape(tok)
    if bad:
        return say(False, "AIPIPE_TOKEN", bad)
    exp = aipipe.expiry_note(tok)
    if exp:
        say("EXPIRED" not in exp, "AIPIPE_TOKEN expiry", exp)
    u = await aipipe.usage(tok)
    say(u.get("ok") and (u.get("left") is None or u["left"] > 0.005), "AIPIPE_TOKEN budget", aipipe.describe(u))


async def check_llms(cfg):
    if not cfg.providers:
        return say(False, "AI providers", "no key set (OPENAI_API_KEY / ANTHROPIC_API_KEY / AIPIPE_TOKEN)")
    chain = LLMChain(cfg.providers)
    msg = [{"role": "user", "content": "Reply with exactly: OK"}]
    for spec in cfg.providers:                    # every provider AND tier, so wrong model ids show up too
        label = f"LLM {spec.name} [{spec.tier}] {spec.model}"
        try:
            text = await asyncio.wait_for(chain._one(spec, msg, 50, 0.0), 90)
            say(bool(text and text.strip()), label, f"answered {clean(text.strip()[:20])!r}")
        except Exception as e:
            say(False, label, clean(f"{type(e).__name__}: {e}"))


async def check_github(token: str):
    if not token:
        return say(None, "GITHUB_TOKEN", "not set (optional)")
    import httpx
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://api.github.com/user", headers={"Authorization": f"Bearer {token}",
                                                                 "Accept": "application/vnd.github+json"})
    if r.status_code != 200:
        return say(False, "GITHUB_TOKEN", f"HTTP {r.status_code} (revoked, expired or mistyped)")
    scopes = r.headers.get("x-oauth-scopes")
    login = r.json().get("login", "?")
    if scopes is None:                             # fine-grained tokens report no scopes header
        return say(True, "GITHUB_TOKEN", f"valid fine-grained token for account {login} (check its permissions: "
                                         "Administration, Contents, Pages read/write)")
    have = {s.strip() for s in scopes.split(",") if s.strip()}
    ok = bool(have & {"public_repo", "repo"})
    say(ok, "GITHUB_TOKEN", f"account {login}, scopes: {', '.join(sorted(have)) or 'none'}"
                            + ("" if ok else " -> needs public_repo"))
    if "repo" in have or "delete_repo" in have or "admin:org" in have:
        print("       note: this token has more power than needed; public_repo (+ workflow) is enough")


async def main():
    if not os.path.exists(".env"):
        print("No .env in this folder. Run this from the tds-agent folder.")
        return 2
    cfg = Settings.from_env()
    check_formats()
    await check_aipipe()
    await check_llms(cfg)
    await check_github(cfg.github_token)
    print("\nTelegram login is NOT tested here on purpose: Railway already runs your agent; a second copy would clash.")
    bad = results.count(False)
    print("ALL OK" if not bad else f"{bad} problem(s) above")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
