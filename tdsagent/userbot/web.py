"""Status page and control room for the userbot, on Railway's auto URL (or any host that sets PORT).

The agent never depends on it: no PORT, no domain, or a crash here, and the Telegram agent runs exactly the same.

Routes
  GET  /healthz          public: {"ok", "telegram", "uptime_s"} only. Safe for uptime monitors.
  GET  /                 login form, or the dashboard once signed in  (?live=1 refreshes every 20 s, ?f=<status> filters)
  POST /login, /logout   browser sign-in with STATUS_TOKEN (cookie holds an HMAC, never the token)
  GET  /api/status       JSON: health, autonomy, drafts, relays, decision log, 7-day stats, settings
  POST /api/selftest     live /test_agent run                    } need STATUS_TOKEN:
  POST /api/sweep        re-read missed bot messages now         } "Authorization: Bearer <token>"
  POST /api/games        ask the bot for /games now              } or the sign-in cookie
  POST /api/pause|resume same as !stop / !resume                 }
  POST /api/draft        key + op=send|edit|skip|hold (+ answer)  } owner decisions on waiting drafts
  POST /api/settings     name=value pairs (whitelisted, validated) } owner-only settings; Saved Messages is told

Security
  * Without STATUS_TOKEN (>= 24 chars) every protected route returns 404: only /healthz exists.
  * Constant-time token check; 5 failed attempts per client per 10 min -> 429 (and 30 in total -> 429 for all).
  * Cookie: HttpOnly, Secure, SameSite=Strict; POSTs also need a same-origin Origin/Referer (CSRF).
  * Output never contains keys, tokens, the session, phone numbers or task/message texts; everything is redacted.
  * Bodies are capped at 8 KB; settings are whitelisted and validated; answers are secret-scanned before sending.
  * No JavaScript, no CORS, no docs/openapi, strict security headers."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import html
import json
import logging
import time
from collections import defaultdict, deque
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..security import redact

log = logging.getLogger("p2.web")
COOKIE = "p2s"
MIN_TOKEN = 24
MAX_BODY = 8192
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
_HEADERS = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",   # no-referrer makes browsers send Origin: null on POST
    "Cache-Control": "no-store", "Permissions-Policy": "interest-cohort=()",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "Strict-Transport-Security": "max-age=31536000",
}
_PROVIDER = {"closed": "healthy", "open": "failing, cooling off", "half": "testing again", "half_open": "testing again"}
_FLASH = {"selftest": "Live test started: the result appears here and in Saved Messages within ~3 min.",
          "sweep": "Checked for missed messages.", "games": "Asked the bot for /games.", "pause": "Paused.",
          "resume": "Resumed.", "send": "Draft sent.", "edit": "Your answer was sent.", "skip": "Draft skipped.",
          "hold": "Held: the agent will not send it on its own.", "settings": "Settings saved.",
          "nochange": "Nothing changed.", "preset": "Recommended hands-off settings applied.",
          "preset_same": "Already on the recommended hands-off settings.", "bad": "That did not work (unknown key, or nothing to send)."}
_KIND = {"sent_auto": "🤖 sent by itself", "sent_fallback": "🤖 sent (you were silent)", "draft": "✋ draft",
         "accepted": "✔️ accepted", "rejected": "❌ rejected", "form": "📝 wrong form", "received": "📨 recorded", "final": "🔒 closed", "retry": "🔁 retried", "retry_none": "🤷 no better answer",
         "owner_send": "👤 you sent", "owner_edit": "👤 you edited", "owner_skip": "👤 you skipped",
         "owner_hold": "👤 you held", "settings": "⚙️ settings", "paused": "⏸ paused", "resumed": "▶️ resumed",
         "test_pass": "🧪 test passed", "test_fail": "🧪 test failed", "kept": "✏️ kept answer", "expired": "⌛ expired"}


class Guard:
    """Failed-login limiter: per client and overall, sliding 10-minute window."""
    def __init__(self, per_client: int = 5, total: int = 30, window: float = 600.0, clock=time.time):
        self.per_client, self.total, self.window, self.now = per_client, total, window, clock
        self.fails: dict[str, deque] = defaultdict(deque)
        self.all: deque = deque()

    def _trim(self, q: deque) -> None:
        while q and self.now() - q[0] > self.window:
            q.popleft()

    def blocked(self, client: str) -> bool:
        self._trim(self.all)
        self._trim(self.fails[client])
        return len(self.fails[client]) >= self.per_client or len(self.all) >= self.total

    def fail(self, client: str) -> None:
        t = self.now()
        self.fails[client].append(t)
        self.all.append(t)
        if len(self.fails) > 2000:                       # bound memory under a flood of distinct clients
            self.fails = defaultdict(deque, list(self.fails.items())[-500:])


def _client(req: Request) -> str:
    """The client as the platform's proxy saw it. The FIRST X-Forwarded-For entry is whatever the caller wrote, so
    use X-Real-IP (set by Railway's edge) or the LAST hop; the global limit caps any spoofing anyway."""
    real = req.headers.get("x-real-ip", "").strip()
    fwd = [p.strip() for p in req.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return (real or (fwd[-1] if fwd else (req.client.host if req.client else "?")))[:64]


async def _form(req: Request) -> dict:
    """urlencoded form or JSON body, capped; values are strings (first value wins)."""
    raw = (await req.body())[:MAX_BODY]
    if "application/json" in req.headers.get("content-type", ""):
        try:
            data = json.loads(raw or b"{}")
            return {str(k): v for k, v in data.items()} if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items()}


def _ist(t) -> str:
    return dt.datetime.fromtimestamp(t, IST).strftime("%d %b %H:%M") if t else ""


def create_status_app(engine, cfg, *, token: str, connected=lambda: True, started: float | None = None,
                      clock=time.time) -> FastAPI:
    token = token if len(token or "") >= MIN_TOKEN else ""
    started = started or clock()
    guard = Guard(clock=clock)
    cookie_val = hmac.new(token.encode(), b"p2-status-session-v1", hashlib.sha256).hexdigest() if token else ""
    secrets = lambda: [token] + list(engine.agent._known_secrets())

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(req: Request, call_next):
        resp = await call_next(req)
        for k, v in _HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    def authed(req: Request) -> bool:
        if not token:
            return False
        auth = req.headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and hmac.compare_digest(auth[7:].strip().encode(), token.encode()):
            return True
        c = req.cookies.get(COOKIE, "")
        return bool(c) and hmac.compare_digest(c.encode(), cookie_val.encode())

    def same_origin(req: Request) -> bool:
        if req.headers.get("authorization"):             # API clients (curl) send the token: no cookie, no CSRF
            return True
        src = req.headers.get("origin") or req.headers.get("referer") or ""
        host = req.headers.get("x-forwarded-host") or req.headers.get("host") or ""
        return bool(host) and src.split("://", 1)[-1].split("/", 1)[0] == host

    def deny(req: Request) -> Response:
        if not token:
            return Response(status_code=404)
        guard.fail(_client(req))
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    async def gate(req: Request, post: bool = False) -> Response | None:
        if not token:
            return Response(status_code=404)
        if guard.blocked(_client(req)):
            return JSONResponse({"error": "too many attempts, wait 10 minutes"}, status_code=429)
        if not authed(req):
            return deny(req)
        if post and not same_origin(req):
            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        return None

    def wants_json(req: Request) -> bool:
        return "application/json" in req.headers.get("accept", "") or bool(req.headers.get("authorization"))

    def done(req: Request, flash: str, ok: bool = True, message: str = "", extra: str = ""):
        if wants_json(req):
            return JSONResponse({"ok": ok, "message": message or _FLASH.get(flash, flash)}, status_code=200 if ok else 400)
        return RedirectResponse(f"/?m={flash}{extra}", status_code=303)

    async def status() -> dict:
        db, now = engine.db, clock()
        last = ((await db.p2_get("meta:selftest")) or {}).get("title") or "never"
        recent = []
        for r in await db.p2_recent(25):
            recent.append({"key": r["key"], "title": r["title"], "type": r["sub"], "status": r["status"],
                           "answer": r["answer"] or r["draft"] or "", "deadline": r["deadline"],
                           "updated": r["updated"]})
        drafts = []
        for q in await db.p2_list("awaiting_owner", 30):
            held = bool(await db.get_flag(f"hold:{q['key']}"))
            due = None if held else engine.fallback_due({**q, "drafted": await db.get_flag(f"drafted:{q['key']}")})
            drafts.append({"key": q["key"], "title": q["title"], "type": q["sub"], "draft": q["draft"] or "",
                           "deadline": q["deadline"], "auto_send_at": due, "waits_for_you": held or due is None})
        relays = []
        for q in await db.p2_list("collecting", 5) + await db.p2_list("submitted", 30):
            if q["sub"] != "relay" or (q["deadline"] and q["deadline"] < now):
                continue
            try:
                st = json.loads(q["text"] or "{}")
            except ValueError:
                st = {}
            parts = int(st.get("parts") or 0)
            have = sorted(int(k) for k in (st.get("frags") or {}))
            relays.append({"key": q["key"], "deadline": q["deadline"], "parts": parts, "have": have,
                           "missing": [i for i in range(1, parts + 1) if i not in have], "shared": bool(st.get("shared")),
                           "group": engine.teams.get(q["chat_id"] or 0, ""),
                           "state": ("correct" if st.get("done") == "good" else "wrong, correcting" if st.get("mine") == "bad"
                                     else "sent, waiting for the bot" if q["status"] == "submitted" else "collecting")})
        week = await db.p2_event_counts(now - 7 * 86400)
        auto = week.get("sent_auto", 0) + week.get("sent_fallback", 0) + week.get("retry", 0)
        owner = sum(week.get(k, 0) for k in ("owner_send", "owner_edit", "owner_skip", "owner_hold"))
        verdicts = week.get("accepted", 0) + week.get("rejected", 0)
        stats = {"sent_by_agent": auto, "sent_after_silence": week.get("sent_fallback", 0), "drafts": week.get("draft", 0),
                 "owner_actions": owner, "accepted": week.get("accepted", 0), "rejected": week.get("rejected", 0),
                 "retries": week.get("retry", 0),
                 "acceptance_rate": round(week.get("accepted", 0) / verdicts, 2) if verdicts else None,
                 "needed_you_rate": round(owner / (auto + owner), 2) if (auto + owner) else None}
        events = [{"ts": e["ts"], "key": e["key"], "kind": e["kind"], "detail": e["detail"]}
                  for e in await db.p2_events(40)]
        prov = {}
        for k, v in engine.agent.llm.health().items():
            state = str(v.get("state"))
            prov[k] = _PROVIDER.get(state, state)
        try:
            ai = await engine.aipipe_line(max_age=600)
        except Exception:
            ai = ""
        data = {
            "running": not await db.get_flag("paused"),
            "autonomy": cfg.autonomy,
            "telegram": "connected" if connected() else "disconnected",
            "uptime_s": int(now - started),
            "last_live_test": last,
            "daily_test": cfg.selftest_daily or "off",
            "team_groups": list(engine.teams.values()),
            "tasks": await db.p2_counts(),
            "drafts": drafts,
            "relays": relays,
            "recent": recent,
            "events": events,
            "stats_7d": stats,
            "providers": prov,
            "aipipe": ai,
            "settings": engine.settings_view(),
            "not_recommended": engine.not_recommended(),
        }
        return _scrub(data, secrets())

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "telegram": "connected" if connected() else "disconnected",
                "uptime_s": int(clock() - started)}

    @app.get("/api/status")
    async def api_status(req: Request):
        return await gate(req) or JSONResponse(await status())

    async def action(req: Request, what: str):
        bad = await gate(req, post=True)
        if bad:
            return bad
        if what == "selftest":
            await engine.start_selftest("from the status page")
        elif what == "sweep":
            n = await engine.sweep("status page")
            return done(req, "sweep", message=f"Checked for missed bot messages: {n} handled.")
        elif what == "games":
            await engine.gw.send("/games")
        elif what in ("pause", "resume"):
            await engine.set_paused(what == "pause", by="status page")
            await engine.say("⏸ Paused from the status page." if what == "pause" else "▶️ Resumed from the status page.")
        else:
            return Response(status_code=404)
        return done(req, what)

    def _route(n: str):
        async def endpoint(req: Request):
            return await action(req, n)
        return endpoint

    for name in ("selftest", "sweep", "games", "pause", "resume"):
        app.add_api_route(f"/api/{name}", _route(name), methods=["POST"])

    @app.post("/api/draft")
    async def draft(req: Request):
        bad = await gate(req, post=True)
        if bad:
            return bad
        f = await _form(req)
        key, op = str(f.get("key", ""))[:120], str(f.get("op", ""))
        q = await engine.db.p2_get(key) if key else None
        if not q or q["status"] == "meta" or op not in ("send", "edit", "skip", "hold"):
            return done(req, "bad", ok=False)
        if op == "send":
            msg = await engine.send_draft(key, by="status page")
        elif op == "edit":
            msg = await engine.send_draft(key, by="status page", answer=str(f.get("answer", "")))
        elif op == "skip":
            msg = await engine.skip_draft(key, by="status page")
        else:
            msg = await engine.hold_draft(key, by="status page")
        ok = not msg.startswith(("Nothing", "Unknown", "Empty", "That answer"))
        return done(req, op if ok else "bad", ok=ok, message=msg)

    @app.post("/api/settings")
    async def settings(req: Request):
        bad = await gate(req, post=True)
        if bad:
            return bad
        from .engine import EDITABLE
        f = await _form(req)
        if f.get("preset") == "recommended":
            changed = await engine.apply_recommended(by="status page")
            if wants_json(req):
                return JSONResponse({"ok": True, "changed": changed, "invalid": []})
            return RedirectResponse(f"/?m={'preset' if changed else 'preset_same'}", status_code=303)
        changed, errors = [], []
        for name in EDITABLE:
            if name not in f:
                continue
            try:
                msg = await engine.set_setting(name, f[name], by="status page")
                if "→" in msg:
                    changed.append(name)
            except ValueError:
                errors.append(name)
        if wants_json(req):
            return JSONResponse({"ok": not errors, "changed": changed, "invalid": errors}, status_code=200 if not errors else 400)
        flash = "settings" if changed else "nochange"
        return RedirectResponse(f"/?m={flash}" + (f"&e={','.join(errors)}" if errors else "") + "#settings", status_code=303)

    @app.post("/login")
    async def login(req: Request):
        if not token:
            return Response(status_code=404)
        if guard.blocked(_client(req)):
            return HTMLResponse(_page("Too many attempts. Wait 10 minutes."), status_code=429)
        if not same_origin(req):
            return Response(status_code=403)
        given = str((await _form(req)).get("token", "")).strip()
        if not hmac.compare_digest(given.encode(), token.encode()):
            guard.fail(_client(req))
            return HTMLResponse(_page(_login_form("Wrong token.")), status_code=401)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, cookie_val, max_age=7 * 86400, httponly=True, secure=True, samesite="strict")
        return resp

    @app.post("/logout")
    async def logout(req: Request):
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/")
    async def home(req: Request):
        if not token:
            return HTMLResponse(_page("<p>TDS P2 agent. Status page is off (set STATUS_TOKEN to enable). "
                                      "<a href='/healthz'>/healthz</a></p>"))
        if not authed(req):
            return HTMLResponse(_page(_login_form()))
        from .engine import EDITABLE
        qp = req.query_params
        bad_names = [n for n in qp.get("e", "").split(",") if n in EDITABLE]
        live = qp.get("live") == "1"
        return HTMLResponse(_page(_dashboard(await status(), qp.get("m", ""), qp.get("f", ""), bad_names, live, EDITABLE),
                                  refresh=live))

    return app


class Switch:
    """ASGI app that forwards to whichever app is current: the 'waiting' page while there is no Telegram login,
    the real status page while the agent runs. One HTTP server for the whole life of the process."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


def create_waiting_app(state: dict, *, started: float | None = None, clock=time.time) -> FastAPI:
    """Shown while the agent cannot run (no login yet, login ended by Telegram, reconnecting). Public and minimal:
    /healthz says so (still 200, so the platform keeps this deploy), / says what to do. No secrets, no reason text
    beyond a fixed category."""
    started = started or clock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(req: Request, call_next):
        resp = await call_next(req)
        for k, v in _HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "telegram": state.get("telegram", "starting"), "uptime_s": int(clock() - started)}

    @app.get("/")
    async def home():
        what = {"login needed": "Telegram login needed. Make a new session string "
                                "(DEPLOY.md step 5) and put it in the Railway variable "
                                "TG_SESSION_STRING. Railway restarts the agent by itself.",
                "starting": "Starting up: connecting to Telegram in a few seconds.",
                "reconnecting": "Telegram connection lost: reconnecting by itself."}.get(state.get("telegram"), "Starting.")
        return HTMLResponse(_page(f"<h1>TDS P2 agent</h1><div class='card'><p>{html.escape(what)}</p>"
                                  "<p class='mut'>This page refreshes every 20 s.</p></div>", refresh=True))

    return app


def _scrub(obj, secrets):
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, secrets) for v in obj]
    if isinstance(obj, str):
        return redact(obj, [s for s in secrets if s])[:300]
    return obj


_CSS = (
    ":root{--bg:#f6f7f9;--card:#fff;--fg:#1d1f23;--mut:#666b75;--line:#e3e5e9;--ok:#137333;--bad:#b3261e;--warn:#8a5a00;"
    "--acc:#2156d6}"
    "@media(prefers-color-scheme:dark){:root{--bg:#121417;--card:#1b1e23;--fg:#e8eaed;--mut:#9aa0a6;--line:#2c3036;"
    "--ok:#5bb974;--bad:#f28b82;--warn:#fdd663;--acc:#8ab4f8}}"
    "*{box-sizing:border-box}body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);"
    "color:var(--fg);max-width:1100px;margin:0 auto;padding:16px}"
    "h1{font-size:20px;margin:4px 0 12px}h2{font-size:16px;margin:0 0 10px}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-bottom:12px}"
    ".card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:12px}"
    ".k{color:var(--mut);font-size:12px}.v{font-size:18px;font-weight:600}.ok{color:var(--ok)}.bad{color:var(--bad)}"
    ".warn{color:var(--warn)}.mut{color:var(--mut)}table{border-collapse:collapse;width:100%}"
    "td,th{border-bottom:1px solid var(--line);padding:6px;text-align:left;font-size:13px;vertical-align:top}"
    "th{color:var(--mut);font-weight:500}code{background:var(--bg);padding:1px 5px;border-radius:4px;word-break:break-all}"
    "button,select,input{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:6px;"
    "padding:5px 10px}button{cursor:pointer}button.p{background:var(--acc);color:#fff;border-color:var(--acc)}"
    "form{display:inline}.row{display:flex;flex-wrap:wrap;gap:6px;align-items:center}"
    ".flash{background:var(--card);border-left:4px solid var(--ok);padding:8px 12px;margin-bottom:12px}"
    ".flash.e{border-color:var(--bad)}.pill{display:inline-block;padding:1px 8px;border-radius:99px;border:1px solid var(--line);"
    "font-size:12px}a{color:var(--acc)}details summary{cursor:pointer;font-weight:600}"
    ".set{display:grid;grid-template-columns:minmax(150px,220px) minmax(120px,200px) 1fr;gap:6px 10px;align-items:center}"
    "@media(max-width:640px){.set{grid-template-columns:1fr}td,th{font-size:12px}}"
)


def _page(body: str, refresh: bool = False) -> str:
    meta = "<meta http-equiv='refresh' content='20'>" if refresh else ""
    return ("<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<meta name='robots' content='noindex'>{meta}<title>TDS P2 agent</title><style>{_CSS}</style></head>"
            "<body>" + body + "</body></html>")


def _login_form(err: str = "") -> str:
    e = f"<p class='bad'>{html.escape(err)}</p>" if err else ""
    return ("<h1>TDS P2 agent</h1><div class='card'>" + e + "<form method='post' action='/login'>"
            "<input type='password' name='token' placeholder='STATUS_TOKEN' autocomplete='current-password' "
            "style='width:320px;max-width:100%'> <button class='p'>Sign in</button></form>"
            "<p class='mut'><a href='/healthz'>/healthz</a> is public.</p></div>")


def _dashboard(s: dict, flash: str, filt: str, bad_names: list, live: bool, editable: dict) -> str:
    esc = lambda v: html.escape(str(v if v is not None else ""))
    now = time.time()

    def card(k, v, cls=""):
        return f"<div class='card'><div class='k'>{esc(k)}</div><div class='v {cls}'>{v}</div></div>"

    def left(t):
        if not t:
            return ""
        d = int(t - now)
        if d <= 0:
            return "passed"
        return f"{d // 86400}d {d % 86400 // 3600}h" if d >= 86400 else f"{d // 3600}h {d % 3600 // 60}m"

    def post(action, label, cls="", fields=None):
        hidden = "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in (fields or {}).items())
        return f"<form method='post' action='{action}'>{hidden}<button class='{cls}'>{label}</button></form>"

    up = s["uptime_s"]
    out = [f"<div class='row' style='justify-content:space-between'><h1>TDS P2 agent</h1><div class='row'>"
           f"<a href='/?live={'0' if live else '1'}'>{'⏹ stop auto-refresh' if live else '⟳ auto-refresh'}</a>"
           f"{post('/logout', 'Sign out')}</div></div>"]
    if flash in _FLASH:
        out.append(f"<div class='flash'>{esc(_FLASH[flash])}</div>")
    if bad_names:
        out.append(f"<div class='flash e'>Not saved (invalid value): {esc(', '.join(bad_names))}</div>")

    auto = s["autonomy"] == "full"
    test = s["last_live_test"]
    out.append("<div class='grid'>"
               + card("Agent", "running" if s["running"] else "PAUSED", "ok" if s["running"] else "bad")
               + card("Telegram", esc(s["telegram"]), "ok" if s["telegram"] == "connected" else "bad")
               + card("Autonomy", "FULL (acts alone)" if auto else "ASSIST (drafts first)", "ok" if auto else "warn")
               + card("Last live test", esc(test), "ok" if test.startswith("PASSED") else "bad" if test.startswith("FAILED") else "")
               + card("Waiting for you", str(sum(1 for d in s["drafts"] if d["waits_for_you"])),
                      "warn" if any(d["waits_for_you"] for d in s["drafts"]) else "ok")
               + card("Uptime", f"{up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m")
               + card("Settings", "recommended ✓" if not s["not_recommended"] else f"custom ({len(s['not_recommended'])} differ)",
                      "ok" if not s["not_recommended"] else "warn")
               + "</div>")
    if s["not_recommended"]:
        out.append("<div class='flash e'>Some automation settings differ from the hands-off recommendation ("
                   f"{esc(', '.join(s['not_recommended']))}). "
                   + post("/api/settings", "✨ Use recommended settings", "p", {"preset": "recommended"}) + "</div>")

    out.append("<div class='card'><div class='row'>"
               + post("/api/selftest", "🧪 Run live test", "p") + post("/api/sweep", "🔁 Check missed messages")
               + post("/api/games", "🎮 Refresh /games")
               + (post("/api/pause", "⏸ Pause agent") if s["running"] else post("/api/resume", "▶️ Resume agent", "p"))
               + post("/api/settings", "Switch to ASSIST" if auto else "Switch to FULL autonomy",
                      "" if auto else "p", {"autonomy": "assist" if auto else "full"})
               + f"</div><p class='mut' style='margin:8px 0 0'>Daily live test: "
               f"{esc(s['daily_test']) + ' IST' if s['daily_test'] != 'off' else 'off'} · "
               f"Morning summary: {esc(s['settings'].get('digest_daily') or 'off')} · Team group: "
               f"{esc(', '.join(s['team_groups']) or 'not found yet')} · Tasks: "
               f"{esc(', '.join(f'{k} {v}' for k, v in s['tasks'].items()) or 'none')}</p></div>")

    # drafts: the only things that may need you
    rows = []
    for d in s["drafts"]:
        when = ("<b class='warn'>waits for you</b>" if d["waits_for_you"]
                else f"agent sends it at <b>{esc(_ist(d['auto_send_at']))}</b> ({esc(left(d['auto_send_at']))})")
        rows.append(
            f"<tr><td>{esc(d['title'])}<br><small class='mut'>{esc(d['key'])} · {esc(d['type'])}</small></td>"
            f"<td>{esc(_ist(d['deadline'])) or '-'}<br><small class='mut'>{esc(left(d['deadline']))}</small></td>"
            f"<td>{when}</td><td><form method='post' action='/api/draft' class='row'>"
            f"<input type='hidden' name='key' value='{esc(d['key'])}'>"
            f"<input name='answer' value='{esc(d['draft'])}' maxlength='500' style='min-width:140px'>"
            f"<button class='p' name='op' value='send' title='send the agent draft'>Send draft</button>"
            f"<button name='op' value='edit' title='send what is in the box'>Send my edit</button>"
            f"<button name='op' value='hold'>Hold</button><button name='op' value='skip'>Skip</button></form></td></tr>")
    out.append("<div class='card'><h2>✋ Drafts</h2>" + (
        "<table><tr><th>Task</th><th>Deadline (IST)</th><th>What happens</th><th>Your decision</th></tr>"
        + "".join(rows) + "</table>" if rows else "<p class='mut'>Nothing waiting. The agent is handling everything.</p>")
        + "</div>")

    if s["relays"]:
        rel = "".join(
            f"<tr><td>{esc(r['key'])}</td><td>{esc(r['group'])}</td><td>{len(r['have'])}/{r['parts']}"
            f"{' · missing ' + esc(', '.join(map(str, r['missing']))) if r['missing'] else ''}</td>"
            f"<td>{'yes' if r['shared'] else 'not yet'}</td><td>{esc(_ist(r['deadline']))} ({esc(left(r['deadline']))})</td>"
            f"<td>{esc(r['state'])}</td></tr>"
            for r in s["relays"])
        out.append("<div class='card'><h2>👥 Agent Relay in progress</h2><table><tr><th>Relay</th><th>Group</th>"
                   "<th>Fragments</th><th>Mine shared</th><th>Deadline</th><th>My answer</th></tr>" + rel + "</table></div>")

    st = s["stats_7d"]
    pct = lambda v: "-" if v is None else f"{round(v * 100)}%"
    out.append("<div class='grid'>" + card("Sent by agent (7 d)", st["sent_by_agent"])
               + card("Sent while you were silent", st["sent_after_silence"])
               + card("Accepted / rejected", f"{st['accepted']} / {st['rejected']}")
               + card("Acceptance rate", pct(st["acceptance_rate"]))
               + card("Needed you", pct(st["needed_you_rate"])) + card("Auto-retries", st["retries"]) + "</div>")

    prov = " ".join(f"<span class='pill'>{esc(k)}: <span class='{'ok' if v == 'healthy' else 'bad'}'>{esc(v)}</span></span>"
                    for k, v in s["providers"].items()) or "none"
    out.append(f"<div class='card'><h2>🧠 AI providers</h2><div class='row'>{prov}</div>"
               + (f"<p style='margin:8px 0 0'>{esc(s['aipipe'])}</p>" if s["aipipe"] else "") + "</div>")

    ev = "".join(f"<tr><td>{esc(_ist(e['ts']))}</td><td>{esc(_KIND.get(e['kind'], e['kind']))}</td>"
                 f"<td><small>{esc(e['key'])}</small></td><td>{esc(e['detail'])}</td></tr>" for e in s["events"])
    out.append("<div class='card'><h2>🧾 Decision log</h2>" + (
        "<table><tr><th>When (IST)</th><th>What</th><th>Task</th><th>Why</th></tr>" + ev + "</table>"
        if ev else "<p class='mut'>No decisions yet.</p>") + "</div>")

    statuses = sorted({r["status"] for r in s["recent"]})
    links = " ".join(f"<a href='/?f={esc(x)}'>{esc(x)}</a>" for x in statuses)
    rec = [r for r in s["recent"] if not filt or r["status"] == filt]
    trows = "".join(
        f"<tr><td>{esc(r['title'])}<br><small class='mut'>{esc(r['key'])}</small></td><td>{esc(r['type'])}</td>"
        f"<td>{esc(r['status'])}</td><td><code>{esc(r['answer'])[:80]}</code></td>"
        f"<td>{esc(_ist(r['updated']))}</td></tr>" for r in rec) or "<tr><td colspan=5>No tasks yet.</td></tr>"
    out.append(f"<div class='card'><h2>📋 Recent tasks</h2><p class='mut'>Filter: <a href='/'>all</a> {links}</p>"
               "<table><tr><th>Task</th><th>Type</th><th>Status</th><th>Answer</th><th>Updated (IST)</th></tr>"
               + trows + "</table></div>")

    fields = []
    for name, (kind, rng, help_) in editable.items():
        cur = s["settings"].get(name)
        if kind == "bool":
            ctl = (f"<select name='{name}'><option value='on'{' selected' if cur else ''}>on</option>"
                   f"<option value='off'{'' if cur else ' selected'}>off</option></select>")
        elif kind == "choice":
            ctl = f"<select name='{name}'>" + "".join(
                f"<option{' selected' if cur == o else ''}>{esc(o)}</option>" for o in rng) + "</select>"
        elif kind in ("float", "int"):
            step = "0.05" if kind == "float" and rng[1] <= 1 else "1"
            ctl = f"<input type='number' name='{name}' value='{esc(cur)}' min='{rng[0]}' max='{rng[1]}' step='{step}'>"
        else:
            ctl = f"<input name='{name}' value='{esc(cur)}' maxlength='200'>"
        cls = " class='bad'" if name in bad_names else ""
        fields.append(f"<label{cls}>{esc(name)}</label>{ctl}<span class='mut'>{esc(help_)}</span>")
    out.append("<div class='card' id='settings'><details><summary>⚙️ Settings (owner only; Saved Messages is told of every "
               "change)</summary><form method='post' action='/api/settings' style='display:block;margin-top:10px'>"
               f"<div class='set'>{''.join(fields)}</div><p><button class='p'>Save settings</button></p></form>"
               + post("/api/settings", "✨ Reset to recommended hands-off settings", "", {"preset": "recommended"})
               + "</details></div>")
    out.append("<p class='mut'>Keys, tokens, the Telegram session and question texts are never shown here. "
               "<a href='/api/status'>JSON</a> · <a href='/healthz'>/healthz</a></p>")
    return "".join(out)


async def serve(app: FastAPI, port: int) -> None:
    """Run inside the agent's event loop. Never raises: the Telegram agent must keep running."""
    try:
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning",
                                               proxy_headers=True, forwarded_allow_ips="*", access_log=False,
                                               lifespan="off"))   # no startup hooks: avoids a noisy CancelledError on stop
        server.install_signal_handlers = lambda: None   # the agent owns signals
        await server.serve()
    except Exception:
        log.exception("status page stopped; the agent keeps running without it")
