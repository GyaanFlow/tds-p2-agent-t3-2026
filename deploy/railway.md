# Railway notes

**Deploying for the first time? Use [../DEPLOY.md](../DEPLOY.md)**, the step-by-step guide. This page is the short version
plus the background.

## Plans (Railway docs, December 2026)
- **Trial:** $5 once, 30 days, 1 GB RAM. **Free:** $5 of usage every month, 0.5 GB RAM, idle services sleep.
  **Hobby:** $5/month including $5 of usage, always on.
- The agent sends Telegram traffic all the time, so the Free plan should keep it awake (sleep needs 5-10 minutes without
  outbound traffic). We have not tested it there. Use `SANDBOX_MEM_MB=256` on 0.5 GB.
- Run **one** service with `APP_ROLE=userbot`. A second one (`APP_ROLE=bot`) roughly doubles the usage. Check **Usage**
  after day 1.

## Short version
1. Railway -> **New Project -> Deploy from GitHub repo** -> your fork. The first run crashes (no settings yet): normal.
   (CLI alternative: `railway init`, then `railway up`; `.railwayignore` keeps `.env`, `secrets/` and session files out.)
2. **Variables -> RAW Editor** (your own values; don't put comments after a value):
   ```
   APP_ROLE=userbot
   TG_API_ID=PUT_YOUR_API_ID_HERE
   TG_API_HASH=PUT_YOUR_API_HASH_HERE
   AIPIPE_TOKEN=PUT_YOUR_AIPIPE_TOKEN_HERE
   SANDBOX_ISOLATION=process
   SANDBOX_MEM_MB=512
   RAILWAY_RUN_UID=0
   RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0
   RAILWAY_DEPLOYMENT_DRAINING_SECONDS=10
   ```
   - `SANDBOX_ISOLATION=process`: Railway containers can't create sandbox namespaces.
   - `RAILWAY_RUN_UID=0`: the volume is mounted as root; the entrypoint fixes ownership, then drops to a normal user.
   - The last two: never two copies on one login, and 10 s for the old copy to disconnect.
   - Optional: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` (backup AI), `GITHUB_TOKEN` (GitHub tasks), `STATUS_TOKEN` (dashboard).
3. **Volume** at `/data`: keeps answered tasks, drafts and the team group across redeploys.
4. Make the session string in [Google Colab](https://colab.research.google.com/github/GyaanFlow/tds-p2-agent-t3-2026/blob/main/notebooks/make_session.ipynb)
   or on your PC with `python scripts/make_session.py` (needs only `pip install telethon`). Paste the result as `TG_SESSION_STRING`.
5. Click **Deploy** in the "changes" banner. Railway only applies variable and volume changes after that click.
6. Saved Messages shows **🟢 TDS P2 agent online**. Then `!status` and `!selftest`.

## About `railway.json`
Railway has deprecated this file: **new services ignore it**, and services that already use it stop reading it on 2027-01-01
([docs](https://docs.railway.com/config-as-code)). Nothing in the guide depends on it. The `Dockerfile` is found by
itself, Railway's default is already to restart on failure, and the overlap and draining times are set as variables.
In **Settings**, check that Serverless is off and Replicas is 1.

## Why a session string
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
- `https://<your-app>.up.railway.app/` asks for the token, then opens the control room described below.
- Scripts: `curl -H "Authorization: Bearer $TOKEN" https://<your-app>.up.railway.app/api/status`,
  and `curl -X POST -H "Authorization: Bearer $TOKEN" .../api/selftest`.
- Never shown: keys, tokens, the session, phone number, question texts. No token set = only `/healthz` exists.
- The signed-in page is also the control room: drafts (Send / Send my edit / Hold / Skip), settings (autonomy,
  fallback timing, history, ...), decision log and 7-day stats. Anyone with `STATUS_TOKEN` can control the agent:
  keep it as private as a password.
- Optional variables (the defaults ARE the recommended hands-off setup): `AUTONOMY=full|assist`, `FALLBACK_MINUTES=30`,
  `FALLBACK_IDLE_MINUTES=120`, `AUTO_RETRY=2`, `TEAM_LISTEN=1`, `SELFTEST_DAILY=23:00`, `DIGEST_DAILY=08:00`, `START_DELAY=25`, `HISTORY_MESSAGES=80`, `HISTORY_TEAMMATES=1`, `AGREEMENT_RULE=...`. All of them can also be
  changed live with `!set` in Saved Messages or on the status page.
- While `TG_SESSION_STRING` is missing the URL answers 502: nothing runs yet.
- After adding `STATUS_TOKEN` or any other variable, click **Deploy**.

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
