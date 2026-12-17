"""Optional status page for the userbot, on Railway's auto URL (or any host that sets PORT).

The agent never depends on it: no PORT, no domain, or a crash here, and the Telegram agent runs exactly the same.

Routes
  GET  /healthz          public: {"ok", "telegram", "uptime_s"} only. Safe for uptime monitors.
  GET  /                 login form, or the dashboard once signed in
  POST /login, /logout   browser sign-in with STATUS_TOKEN (cookie holds an HMAC, never the token)
  GET  /api/status       JSON status                      } need STATUS_TOKEN: header
  POST /api/selftest     live /test_agent run              } "Authorization: Bearer <token>"
  POST /api/sweep        re-read missed bot messages now   } or the sign-in cookie
  POST /api/pause|resume same as !stop / !resume           }

Security
  * Without STATUS_TOKEN (>= 24 chars) every protected route returns 404: only /healthz exists.
  * Constant-time token check; 5 failed attempts per client per 10 min -> 429 (and 30 in total -> 429 for all).
  * Cookie: HttpOnly, Secure, SameSite=Strict; POSTs also need a same-origin Origin/Referer (CSRF).
  * Output never contains keys, tokens, the session, phone numbers or task/message texts; everything is redacted.
  * No CORS, no docs/openapi, strict security headers."""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..security import redact

log = logging.getLogger("p2.web")
COOKIE = "p2s"
MIN_TOKEN = 24
_HEADERS = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",   # no-referrer makes browsers send Origin: null on POST
    "Cache-Control": "no-store", "Permissions-Policy": "interest-cohort=()",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "Strict-Transport-Security": "max-age=31536000",
}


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

    async def status() -> dict:
        db = engine.db
        last = ((await db.p2_get("meta:selftest")) or {}).get("title") or "never"
        recent = []
        for r in await db.p2_recent(15):
            recent.append({"key": r["key"], "title": r["title"], "type": r["sub"], "status": r["status"],
                           "answer": r["answer"] or r["draft"] or "", "deadline": r["deadline"],
                           "updated": r["updated"]})
        data = {
            "running": not await db.get_flag("paused"),
            "telegram": "connected" if connected() else "disconnected",
            "uptime_s": int(clock() - started),
            "last_live_test": last,
            "daily_test": cfg.selftest_daily or "off",
            "team_groups": list(engine.teams.values()),
            "tasks": await db.p2_counts(),
            "recent": recent,
            "providers": engine.agent.llm.health(),
            "settings": {k: getattr(cfg, k) for k in ("auto_general", "auto_guess", "auto_team", "auto_relay",
                                                       "auto_bind_team", "min_confidence")},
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
            msg = "Live test started: watch Saved Messages (or this page) for PASSED/FAILED within ~3 min."
        elif what == "sweep":
            n = await engine.sweep("status page")
            msg = f"Checked for missed bot messages: {n} handled."
        elif what in ("pause", "resume"):
            await engine.db.set_flag("paused", 1 if what == "pause" else 0)
            await engine.say("⏸ Paused from the status page." if what == "pause" else "▶️ Resumed from the status page.")
            msg = "Paused." if what == "pause" else "Resumed."
        else:
            return Response(status_code=404)
        if "application/json" in req.headers.get("accept", "") or req.headers.get("authorization"):
            return JSONResponse({"ok": True, "message": msg})
        return RedirectResponse(f"/?m={what}", status_code=303)

    def _route(n: str):
        async def endpoint(req: Request):
            return await action(req, n)
        return endpoint

    for name in ("selftest", "sweep", "pause", "resume"):
        app.add_api_route(f"/api/{name}", _route(name), methods=["POST"])

    @app.post("/login")
    async def login(req: Request):
        if not token:
            return Response(status_code=404)
        if guard.blocked(_client(req)):
            return HTMLResponse(_page("Too many attempts. Wait 10 minutes."), status_code=429)
        if not same_origin(req):
            return Response(status_code=403)
        form = (await req.body()).decode("utf-8", "replace")
        given = ""
        for part in form.split("&"):
            k, _, v = part.partition("=")
            if k == "token":
                from urllib.parse import unquote_plus
                given = unquote_plus(v).strip()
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
        return HTMLResponse(_page(_dashboard(await status(), req.query_params.get("m", ""))))

    return app


def _scrub(obj, secrets):
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, secrets) for v in obj]
    if isinstance(obj, str):
        return redact(obj, [s for s in secrets if s])[:300]
    return obj


def _page(body: str) -> str:
    return ("<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            "<meta name='robots' content='noindex'><title>TDS P2 agent</title><style>"
            "body{font:15px system-ui,sans-serif;max-width:860px;margin:24px auto;padding:0 12px;color:#222}"
            "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:6px;text-align:left;"
            "font-size:13px}.ok{color:#137333}.bad{color:#b3261e}button{padding:6px 12px;margin:2px;cursor:pointer}"
            "form{display:inline}code{background:#f3f3f3;padding:1px 4px}</style></head><body>" + body + "</body></html>")


def _login_form(err: str = "") -> str:
    e = f"<p class='bad'>{html.escape(err)}</p>" if err else ""
    return ("<h2>TDS P2 agent</h2>" + e + "<form method='post' action='/login'>"
            "<input type='password' name='token' placeholder='STATUS_TOKEN' autocomplete='current-password' "
            "style='width:320px;padding:6px'> <button>Sign in</button></form>"
            "<p><a href='/healthz'>/healthz</a> is public.</p>")


def _dashboard(s: dict, flash: str) -> str:
    esc = lambda v: html.escape(str(v))
    ok = lambda b, t, f: f"<b class='ok'>{t}</b>" if b else f"<b class='bad'>{f}</b>"
    note = {"selftest": "Live test started: refresh in a minute.", "sweep": "Checked for missed messages.",
            "pause": "Paused.", "resume": "Resumed."}.get(flash, "")
    up = s["uptime_s"]
    rows = "".join(
        f"<tr><td>{esc(r['title'])}<br><small>{esc(r['key'])}</small></td><td>{esc(r['type'])}</td>"
        f"<td>{esc(r['status'])}</td><td><code>{esc(r['answer'])[:80]}</code></td>"
        f"<td>{time.strftime('%d %b %H:%M', time.gmtime((r['updated'] or 0) + 19800))}</td></tr>"
        for r in s["recent"]) or "<tr><td colspan=5>No tasks yet.</td></tr>"
    prov = ", ".join(f"{esc(k)}: {esc(v.get('state'))}" for k, v in s["providers"].items()) or "none"
    btn = lambda a, t: f"<form method='post' action='/api/{a}'><button>{t}</button></form>"
    return (f"<h2>TDS P2 agent</h2>{'<p class=ok>' + esc(note) + '</p>' if note else ''}"
            f"<p>Agent: {ok(s['running'], 'running', 'PAUSED')} · Telegram: "
            f"{ok(s['telegram'] == 'connected', 'connected', 'disconnected')} · up {up // 3600}h {up % 3600 // 60}m</p>"
            f"<p>Last live test: <b>{esc(s['last_live_test'])}</b> · daily: {esc(s['daily_test'])}</p>"
            f"<p>Team group: {esc(', '.join(s['team_groups']) or 'not found yet')} · Tasks: "
            f"{esc(', '.join(f'{k} {v}' for k, v in s['tasks'].items()) or 'none')}</p>"
            f"<p>AI providers: {prov}</p>"
            + btn("selftest", "🧪 Run live test") + btn("sweep", "🔁 Check missed messages")
            + (btn("pause", "⏸ Pause") if s["running"] else btn("resume", "▶️ Resume"))
            + "<form method='post' action='/logout'><button>Sign out</button></form>"
            f"<h3>Recent tasks</h3><table><tr><th>Task</th><th>Type</th><th>Status</th><th>Answer</th>"
            f"<th>Updated (IST)</th></tr>{rows}</table>")


async def serve(app: FastAPI, port: int) -> None:
    """Run inside the agent's event loop. Never raises: the Telegram agent must keep running."""
    try:
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning",
                                               proxy_headers=True, forwarded_allow_ips="*", access_log=False))
        server.install_signal_handlers = lambda: None   # the agent owns signals
        await server.serve()
    except Exception:
        log.exception("status page stopped; the agent keeps running without it")
