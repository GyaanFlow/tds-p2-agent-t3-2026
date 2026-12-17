# Deploy on Railway (trial: $5 one-time credit, 30 days, 1 GB RAM cap)

## What to run on $5
Run **one service** with `APP_ROLE=userbot`: the P2 agent on your Telegram account.
A second service (`APP_ROLE=bot`, the SaaS bot for other students) roughly doubles the cost; add it later on a paid plan.

Rough cost (Railway list prices: $10 per GB-month RAM, $20 per vCPU-month, $0.15 per GB-month volume):
an idle-ish agent at 0.25-0.4 GB RAM and a little CPU is about $3-5/month, so $5 should cover the 30-day trial
for ONE service. Check **Usage** in the dashboard after day 1 and extrapolate. After the trial ends the free plan sleeps
idle services, which a userbot cannot survive; keeping it always-on means the Hobby plan ($5/month incl. $5 usage).

## Steps
**Beginner? Use [../DEPLOY.md](../DEPLOY.md)**: the same steps with every click spelled out and a troubleshooting
table. Short version:

1. **Log in on your PC, not on the server:** `python -m tdsagent.userbot login --string` (needs only `TG_API_ID` /
   `TG_API_HASH` in `.env`). The session string is copied to your clipboard and never printed.
2. Railway -> **New Project -> Deploy from GitHub repo** -> your fork. (CLI alternative: `railway init`, then
   `railway up`. The upload skips `.env`, `secrets/`, `data/` and session files via `.railwayignore`.)
3. **Variables**: first `TG_SESSION_STRING` = Ctrl+V (then clear your clipboard), then in the Raw editor (type the
   values yourself, never paste them into a chat):
   ```
   APP_ROLE=userbot
   RAILWAY_RUN_UID=0            # volume is mounted as root; the entrypoint fixes ownership, then drops to a non-root user
   TG_API_ID=...                # from my.telegram.org
   TG_API_HASH=...
   AIPIPE_TOKEN=...             # free for IITM (aipipe.org/login); and/or OPENAI_API_KEY, ANTHROPIC_API_KEY (two+ = failover)
   GITHUB_TOKEN=...             # optional: fine-grained TEST token for GitHub / GitHub Pages tasks
   SANDBOX_ISOLATION=process    # Railway containers cannot create sandbox namespaces; skips a failed attempt per run
   SANDBOX_MEM_MB=512           # keep agent code well under the 1 GB trial cap
   RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0   # never run the old and new deploy together (one login = one copy)
   ```
4. **Volume** mounted at `/data`: keeps the database (answered tasks, drafts, team group) across redeploys. The
   login does NOT depend on it when you use `TG_SESSION_STRING`.
5. **Settings -> Deploy**: keep Serverless / App Sleeping **off**, replicas **1**. (`railway.json` already sets this.)
6. Saved Messages shows **🟢 TDS P2 agent online**. Then `!status` and `!selftest` (wait for 🧪✅ Live test PASSED).

Why the session string and not a login on the server: the Railway web console sometimes can't take typing (the
login stopped at the phone prompt for us), and a session FILE without a volume is gone after every redeploy. The
string lives in Variables, so neither problem can happen. Fallback if you really want the file: add the volume first,
then `railway ssh` and `/app/docker/entrypoint.sh login`. An interrupted login saves nothing half-made, and the agent
waits (no crash loop) until a login exists.

The session string is full access to your account: only Railway Variables, never a chat, git or a screenshot. If
the logs say the login was refused ("two copies" / "no longer valid"), make a new string and replace the variable.

## Status page on the Railway URL (optional)
The agent does not need a URL. If you want one: **Settings -> Networking -> Generate Domain**, and add a variable
`STATUS_TOKEN` (24+ random characters, e.g. `python -c "import secrets;print(secrets.token_urlsafe(32))"`).
- `https://<your-app>.up.railway.app/healthz` is public and shows only ok / Telegram connected / uptime.
- `https://<your-app>.up.railway.app/` asks for the token, then shows: running/paused, Telegram, last live test, team
  group, task counts, the last 15 tasks with their answers, AI provider state; buttons: run live test, check missed
  messages, pause/resume.
- Scripts: `curl -H "Authorization: Bearer $TOKEN" https://<your-app>.up.railway.app/api/status`,
  and `curl -X POST -H "Authorization: Bearer $TOKEN" .../api/selftest`.
- Never shown: keys, tokens, the session, phone number, question texts. No token set = only `/healthz` exists.
- The signed-in page is also the control room: drafts (Send / Send my edit / Hold / Skip), settings (autonomy,
  fallback timing, history, ...), decision log and 7-day stats. Anyone with `STATUS_TOKEN` can control the agent:
  keep it as private as a password.
- Optional variables (the defaults ARE the recommended hands-off setup): `AUTONOMY=full|assist`, `FALLBACK_MINUTES=30`,
  `FALLBACK_IDLE_MINUTES=120`, `AUTO_RETRY=1`, `SELFTEST_DAILY=23:00`, `DIGEST_DAILY=08:00`, `START_DELAY=25`, `HISTORY_MESSAGES=80`, `HISTORY_TEAMMATES=1`, `AGREEMENT_RULE=...`. All of them can also be
  changed live with `!set` in Saved Messages or on the status page.
- Before you log in (the "No Telegram session yet" phase) the URL answers 502: nothing runs yet.

## Why "one copy" matters (AuthKeyDuplicatedError)
Telegram permanently kills a login that is used from two places at the same moment. On Railway this can happen during
a redeploy, when the new copy starts before the old one has stopped. Three protections are in place:
- `RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0` (set it in Variables).
- The agent waits `START_DELAY` (25 s on Railway) before connecting.
- A stopping copy disconnects at once on SIGTERM.

If it still happens, make a new session string and replace `TG_SESSION_STRING`. Until then the agent waits without
crashing, and `/healthz` and the status page say "login needed".

## Rules that keep this safe
- Exactly **one** running copy of the userbot. Do not also run it on your laptop with this account.
- `TG_SESSION_STRING` (or a session file on the volume) is full access to your Telegram account: turn on 2FA for
  Railway and Telegram, never share Variables or the volume, and when you stop, end the session in Telegram ->
  Settings -> Devices and delete the service and volume.
- Leave `SANDBOX_NETWORK` off: agent code then has no internet access.
- Code isolation on Railway is the in-process guard only (no bubblewrap). Fine for your own account; do not open the SaaS
  bot to strangers on this setup.

## Redeploy / stop
Pushing to your fork redeploys (or `railway up` from this folder). `TG_SESSION_STRING` keeps you logged in and
`/data` keeps the agent's memory. `!stop` pauses; removing the service stops billing.
