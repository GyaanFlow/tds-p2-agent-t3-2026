"""AIPipe helpers (https://aipipe.org): the free IITM proxy most students use instead of a paid key.

Facts from the AIPipe README/homepage (Dec 2026): sign in with Google at https://aipipe.org/login to get a token;
the token is a JWT ("eyJ...", three dot-separated parts); OpenAI-compatible base https://aipipe.org/openai/v1;
a weekly budget per user (the README says $0.10; IITM accounts showed $2.00 on 2026-12-18); GET https://aipipe.org/usage with the token returns
{"email", "days", "cost", "usage": [...], "limit"}. Nothing here prints the token or the email."""
from __future__ import annotations

import base64
import json
import time
from typing import Optional

import httpx

USAGE_URL = "https://aipipe.org/usage"
CHEAP_MODEL = "gpt-5.4-mini"     # answers first (checked on AIPipe 2026-12-18; 4.1-nano/5-nano are retired: 404)
STRONG_MODEL = "gpt-5.4"         # asked only when the cheap answer is uncertain


def token_shape(tok: str) -> Optional[str]:
    """None if it looks like an AIPipe token, else a short reason (never echoes the token)."""
    tok = (tok or "").strip()
    if not tok:
        return "empty"
    if tok.startswith(("sk-", "AIza")):
        return "this is a provider key (OpenAI/Gemini), not an AIPipe token: put it in OPENAI_API_KEY / GEMINI_API_KEY"
    parts = tok.split(".")
    if len(parts) != 3 or not tok.startswith("eyJ"):
        return "not an AIPipe token: copy the full token from https://aipipe.org/login (it starts with eyJ and has two dots)"
    return None


def token_expiry(tok: str) -> Optional[float]:
    """The JWT 'exp' claim (epoch) if present. Only the expiry is read; the email in the token is ignored."""
    try:
        payload = tok.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = data.get("exp")
        return float(exp) if exp else None
    except (IndexError, ValueError, TypeError):
        return None


async def usage(tok: str, http: Optional[httpx.AsyncClient] = None) -> dict:
    """{"ok", "cost", "limit", "days", "left", "error"} - costs nothing, safe to call at startup/status."""
    own = http is None
    http = http or httpx.AsyncClient(timeout=15)
    try:
        r = await http.get(USAGE_URL, headers={"Authorization": f"Bearer {tok.strip()}"})
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code} (token wrong, expired or revoked: get a new one at "
                                          f"https://aipipe.org/login)" if r.status_code in (401, 403) else f"HTTP {r.status_code}"}
        d = r.json()
        cost, limit = float(d.get("cost") or 0), d.get("limit")
        limit = float(limit) if limit is not None else None
        return {"ok": True, "cost": cost, "limit": limit, "days": d.get("days"),
                "left": (max(0.0, limit - cost) if limit is not None else None)}
    except (httpx.HTTPError, ValueError, TypeError) as e:
        return {"ok": False, "error": type(e).__name__}
    finally:
        if own:
            await http.aclose()


def describe(u: dict) -> str:
    if not u.get("ok"):
        return f"AIPipe: ❌ {u.get('error')}"
    if u.get("limit") is None:
        return f"AIPipe: ${u['cost']:.3f} used (no limit reported)"
    pct = (u["cost"] / u["limit"] * 100) if u["limit"] else 100
    warn = (" ⛔ used up: your other AI keys answer until it resets" if pct >= 100 else
            " ⚠️ almost used up: tasks may fail until it resets" if pct >= 80 else "")
    return f"AIPipe: ${u['cost']:.3f} of ${u['limit']:.2f} used in the last {u.get('days') or 7} days ({pct:.0f}%){warn}"


def expiry_note(tok: str, now: Optional[float] = None) -> str:
    exp = token_expiry(tok)
    if not exp:
        return ""
    left = exp - (now or time.time())
    if left <= 0:
        return "AIPipe token EXPIRED: get a new one at https://aipipe.org/login"
    if left < 2 * 86400:
        return f"AIPipe token expires in {left / 3600:.0f} h: renew it at https://aipipe.org/login"
    return ""
