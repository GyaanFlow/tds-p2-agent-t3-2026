# Deploy on Railway (trial: $5 one-time credit, 30 days, 1 GB RAM cap)

## What to run on $5
Run **one service** with `APP_ROLE=userbot`: the P2 agent on your Telegram account.
A second service (`APP_ROLE=bot`, the SaaS bot for other students) roughly doubles the cost; add it later on a paid plan.

Rough cost (Railway list prices: $10 per GB-month RAM, $20 per vCPU-month, $0.15 per GB-month volume):
an idle-ish agent at 0.25-0.4 GB RAM and a little CPU is about $3-5/month, so $5 should cover the 30-day trial
for ONE service. Check **Usage** in the dashboard after day 1 and extrapolate. After the trial ends the free plan sleeps
idle services, which a userbot cannot survive; keeping it always-on means the Hobby plan ($5/month incl. $5 usage).

## Steps (no git needed)
1. Install the CLI (in your terminal): `npm i -g @railway/cli`  (or `scoop install railway`), then `railway login`.
2. In this folder: `railway init` (new project), then `railway up`. The upload skips `.env`, `secrets/`, `data/` and
   session files (`.railwayignore`), so your secrets never leave your PC this way.
3. In the dashboard, open the service:
   - **Volume**: add a volume mounted at `/data` (database, logs and the Telegram session live there).
   - **Variables** (Raw editor; type the values yourself, never paste them into a chat):
     ```
     APP_ROLE=userbot
     RAILWAY_RUN_UID=0            # volume is mounted as root; the entrypoint fixes ownership, then drops to a non-root user
     TG_API_ID=...                # from my.telegram.org
     TG_API_HASH=...
     OPENAI_API_KEY=...           # and/or ANTHROPIC_API_KEY, AIPIPE_TOKEN, GEMINI_API_KEY, GROQ_API_KEY (two or more = failover)
     GITHUB_TOKEN=...             # optional: minimal-scope TEST token for GitHub / GitHub Pages tasks
     SANDBOX_ISOLATION=process    # Railway containers cannot create sandbox namespaces; skips a failed attempt per run
     SANDBOX_MEM_MB=512           # keep agent code well under the 1 GB trial cap
     ```
   - **Settings -> Deploy**: keep Serverless / App Sleeping **off**, replicas **1**. (`railway.json` already sets this.)
4. The service starts and prints "No Telegram session yet" every 30 s. That is expected.
5. Log in once. **Easiest (works even when the Railway console cannot take typing):** on YOUR PC, in the project
   folder with your `.env` (TG_API_ID / TG_API_HASH), run `python -m tdsagent.userbot login --string`. Type your phone
   number, the code from the Telegram app and your 2FA password there. The session string is copied to your
   clipboard (not printed): in Railway add the variable `TG_SESSION_STRING` and paste it. Railway redeploys and the
   agent logs in with it. Alternative: `railway ssh`, then `/app/docker/entrypoint.sh login`.
   The session string is full access to your account: only Railway Variables, never a chat, git or a screenshot.
   If a login is interrupted, nothing half-made is saved and the agent just keeps waiting (no crash loop).
6. Check: `!status`, then `!selftest` in Saved Messages (see RUNBOOK.md section B).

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
- Before you log in (the "No Telegram session yet" phase) the URL answers 502: nothing runs yet.

## Rules that keep this safe
- Exactly **one** running copy of the userbot. Do not also run it on your laptop with this account.
- The session file on the volume is full access to your Telegram account: turn on 2FA for Railway and Telegram, never
  download or share the volume, and when you stop, end the session in Telegram -> Settings -> Devices and delete the volume.
- Leave `SANDBOX_NETWORK` off: agent code then has no internet access.
- Code isolation on Railway is the in-process guard only (no bubblewrap). Fine for your own account; do not open the SaaS
  bot to strangers on this setup.

## Redeploy / stop
`railway up` redeploys from this folder (state on `/data` survives). `!stop` pauses; removing the service stops billing.
