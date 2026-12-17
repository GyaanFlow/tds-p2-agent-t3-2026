# Deploy your P2 agent: the easy step-by-step guide

This puts the agent on **Railway**, so it answers `@tdsiitmbot` from your Telegram account all night while your PC
is off. Expect about **30 minutes** the first time. Do the steps in order and stop at the first one that fails;
[Problems and fixes](#problems-and-fixes) at the end covers every problem we have actually hit.

> **Three golden rules**
> 1. Never paste a key, token, Telegram code, password or session string into a chat (not ChatGPT, not Claude, not
>    WhatsApp, not the course forum). They go only into your own terminal, your `.env` file or Railway Variables.
> 2. Run **one** copy of the agent. Once it runs on Railway, don't also start it on your PC.
> 3. The Telegram session string is full access to your account. Treat it like your password.

---

## What you need
| Thing | Where to get it | Cost |
|---|---|---|
| A GitHub account | https://github.com | free |
| A Railway account (sign in with GitHub) | https://railway.com | trial credit, then about $5/month |
| Python 3.11 or newer on your PC | https://www.python.org/downloads (tick **"Add python.exe to PATH"**) | free |
| Telegram `api_id` + `api_hash` | step 2 below | free |
| One AI key: **AIPipe** (free for IITM), OpenAI or Claude | step 3 below | AIPipe is free |

---

## Step 1: Get the code
1. On GitHub, open this repo and click **Fork**. You get your own copy, and Railway deploys from it.
2. Download your fork to your PC. Open **PowerShell** and run (put your GitHub name in the link):
   ```powershell
   git clone https://github.com/YOUR-NAME/YOUR-FORK.git
   ```
   No git? On GitHub click **Code -> Download ZIP** and unzip it instead.
3. Go into the folder and install what it needs:
   ```powershell
   cd YOUR-FORK
   ```
   ```powershell
   pip install -r requirements.txt -r requirements-userbot.txt
   ```

## Step 2: Telegram API id and hash (5 min)
1. Open https://my.telegram.org and sign in with your phone number. The code arrives **inside the Telegram app**,
   not by SMS. Type it on that website only.
2. Click **API development tools**. Fill in any app title and short name (for example `p2agent`), choose
   **Desktop**, and click **Create application**.
3. Keep that page open: you need **App api_id** (only digits) and **App api_hash** (32 letters and digits).

## Step 3: An AI key (pick one; two or more = automatic backup)
- **AIPipe, free for IITM students (recommended if you have no paid key):** open https://aipipe.org/login, sign in
  with your **IITM Google account**, and copy the token. A real token **starts with `eyJ` and has two dots** in it.
  If yours doesn't, you copied the wrong thing. The free budget is per week (IITM accounts showed $2.00 per 7 days).
- **OpenAI:** https://platform.openai.com/api-keys (starts with `sk-`).
- **Claude:** https://console.anthropic.com -> API keys (starts with `sk-ant-`).
- Optional, for GitHub tasks: a **fine-grained** GitHub token with access to **only new repos you create for P2**:
  https://github.com/settings/personal-access-tokens/new. Permissions: Administration, Contents and Pages set to
  **Read and write**. Make it expire when P2 ends.

## Step 4: Make your local `.env` file (on your PC only)
```powershell
copy .env.example .env
```
```powershell
notepad .env
```
Fill in these lines and save. Write `NAME=value`, with no spaces around `=` and no quotes:
```
TG_API_ID=12345678
TG_API_HASH=0123456789abcdef0123456789abcdef
AIPIPE_TOKEN=eyJ...            (and/or OPENAI_API_KEY=... / ANTHROPIC_API_KEY=...)
```
Then check everything without spending anything and without logging in to Telegram:
```powershell
python scripts/check_env.py
```
Every line should say `[OK  ]`, and the last line `ALL OK`. Fix any `[FAIL]` before going on.
`.env` is never uploaded (git and Railway both ignore it).

## Step 5: Make your Telegram session string (the important step)
This logs in **once on your PC** and turns the login into one long text, the *session string*. You'll store it in a
Railway variable, so it **survives every redeploy and restart**. You never log in on the server again.
```powershell
python -m tdsagent.userbot login --string
```
1. Type your phone number with country code, for example `+91XXXXXXXXXX`.
2. Type the code that Telegram sends **in the Telegram app**. Telegram's warning "do not give this code to anyone"
   is normal: you're typing it into your own terminal, which is fine.
3. If you use Telegram two-step verification, type that password too (nothing shows while you type: that's normal).
4. It says **"The session string is now on your CLIPBOARD (it is not printed here)"**. Don't copy anything else
   until step 6.3 is done.

## Step 6: Create the Railway service
1. Go to https://railway.com/new -> **Deploy from GitHub repo** -> pick your fork. The first build takes a few minutes.
2. Open the service -> **Variables** -> **New Variable**, and add the session string first:
   - Name `TG_SESSION_STRING`, value: press **Ctrl+V**. Click **Add**.
3. Clear your clipboard right away:
   ```powershell
   Set-Clipboard -Value " "
   ```
4. Still in **Variables**, click **Raw Editor** and add the rest, typing your own values:
   ```
   APP_ROLE=userbot
   RAILWAY_RUN_UID=0
   TG_API_ID=12345678
   TG_API_HASH=0123456789abcdef0123456789abcdef
   AIPIPE_TOKEN=eyJ...
   SANDBOX_ISOLATION=process
   SANDBOX_MEM_MB=512
   RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0
   ```
   The last line matters. During a redeploy, Railway otherwise runs the old and the new copy side by side for a
   while. Two copies on one Telegram login make Telegram kill that login for good (`AuthKeyDuplicatedError`). The
   agent also protects itself: on Railway a new copy waits 25 s before connecting (`START_DELAY`), and a stopping
   copy disconnects at once.
   Add `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GITHUB_TOKEN` too if you have them. Click **Update Variables**.
5. **Add a volume** (it keeps the agent's memory: answered tasks, drafts, the team group). Right-click the service
   (or use **+ Create**) -> **Volume** -> mount path **`/data`**. Without it the agent still works and still stays
   logged in through `TG_SESSION_STRING`, but it forgets its history on every redeploy.
6. **Settings -> Deploy**: keep **Serverless / App Sleeping OFF** and **Replicas 1** (`railway.json` already asks
   for this).

Railway redeploys by itself after every variable change.

## Step 7: Check that it's alive (2 min)
1. In Telegram, open **Saved Messages**. Within a minute you should see **🟢 TDS P2 agent online**.
2. Type `!status` in Saved Messages. You should see `running`, your AI providers, and your AIPipe budget if you use it.
3. **Live test before you sleep:** type `!selftest`. The agent asks @tdsiitmbot for the 0-mark practice task, answers
   it by itself, and reports **🧪✅ Live test PASSED** with the bot's verdict. It repeats this by itself every night
   at 23:00 IST.
4. Don't mute or block @tdsiitmbot, and leave its notifications on (`/notifications on` if the bot offers it),
   so tasks reach your account.

That's it. You can turn your PC off.

**What the agent does on its own (default `AUTONOMY=full`):** it answers tasks in the bot DM and your team group by
itself. Low confidence gets a second check. Anything still uncertain becomes a draft in Saved Messages, and if you
don't reply, **the agent sends it itself within 2 hours (or 30 minutes before the deadline, if sooner)**. Only critical items wait for you: answers
that look like a secret, or tasks asking for passwords, codes, keys, bank details or your phone number. Every
morning at 08:00 IST you get a summary. Before each decision it reads the chat's history (the bot's past results
and feedback, the team's agreements; cleaned of secrets, emails and phone numbers). Prefer to approve everything
yourself? Send `!auto assist`.

## Optional: a status page in your browser
1. Railway -> service -> **Settings -> Networking -> Generate Domain** (port **8080**).
2. Make a long random token on your PC, then copy it with your mouse:
   ```powershell
   python -c "import secrets;print(secrets.token_urlsafe(32))"
   ```
   Add it in Railway Variables as `STATUS_TOKEN`.
3. `https://YOUR-APP.up.railway.app/healthz` is public and shows only `ok`, whether Telegram is connected, and uptime.
   `https://YOUR-APP.up.railway.app/` asks for the token, then opens the control room:
   - health cards
   - drafts with **Send / Send my edit / Hold / Skip**
   - Agent Relay progress
   - 7-day stats and a decision log (what the agent did and why)
   - recent tasks and a settings form
   - buttons: live test, check missed messages, refresh /games, pause/resume, FULL/ASSIST

   It never shows keys, the session or your phone number. Anyone with the token can control the agent, so keep it
   as private as a password.

## While you sleep
- Tasks in the @tdsiitmbot DM and in your team group are answered by the agent itself. A careful second solve checks
  uncertain answers. If the bot rejects an answer, the agent tries once more using the bot's feedback.
- Out of AIPipe budget? Your other keys (OpenAI, Claude) answer at once. All AI providers down? It tries again every
  10 minutes instead of sending anything wrong.
- Only tasks that ask for your own account or personal data wait for you. The 08:00 summary tells you what happened.

## Everyday use (type in Saved Messages)
| Command | What it does |
|---|---|
| `!status` | is it running, autonomy mode, last live test, AI providers, AIPipe budget |
| `!digest` | what the agent did in the last 24 h (also sent every morning at `DIGEST_DAILY`) |
| `!selftest` | full live test with the real bot |
| `!stop` / `!resume` | pause / continue everything (survives restarts) |
| `!list`, `!send <key>`, `!skip <key>` | see drafts (and when the agent sends each one itself), send one, drop one |
| `!edit <key> <answer>` | send YOUR answer instead of the draft |
| `!hold <key>` | the agent must not send this draft on its own |
| `!settings`, `!set <name> <value>` | see / change settings live (e.g. `!set fallback_minutes 30`) |
| `!auto full` / `!auto assist` | act alone (default) / drafts first |
| `!recommended` | put every automation setting back to the hands-off defaults (same as the dashboard button) |
| `!teams`, `!bindteam` | show the P2 team group / bind it (type `!bindteam` *inside* the right group) |

## Updating the agent later
Change code on your PC, then commit and push to your fork. Railway redeploys automatically. With `TG_SESSION_STRING`
you stay logged in, and with the `/data` volume the agent keeps its memory.

## When P2 is over
Telegram -> **Settings -> Devices**: end the agent's session. Delete the Railway service and volume. Revoke the
GitHub token and the AIPipe/OpenAI/Claude keys you made for this.

---

## Problems and fixes
Every row below is a real problem we hit while building and deploying this.

| What you see | Why | Fix |
|---|---|---|
| Logs say **"No Telegram session yet … Rechecking in 30 s"** | Normal until you log in: `TG_SESSION_STRING` isn't set yet | Do step 5, then step 6.2 |
| **Logged out after every redeploy** | The login was a file inside the container, with no volume at `/data` | Use `TG_SESSION_STRING` (step 5). It's stored in Railway Variables, so redeploys can't lose it |
| Railway console login **stops at the phone number** and the service keeps restarting | The web console can't always take typing; an interrupted login left an empty session | Don't log in on the server. Use `login --string` on your PC (step 5). The agent now waits instead of crash-looping |
| Logs say **"not a valid session string (only part of it was pasted?)"** | The value was cut off or changed while pasting | Run step 5 again and paste with Ctrl+V straight into Railway, replacing the old value |
| Logs say **`AuthKeyDuplicatedError`** / **"used from two places at once"** | Two copies used the same login at the same moment: the old and the new deploy overlapping, or your PC and Railway. Telegram then kills that login for good | Make a NEW string (step 5) and replace `TG_SESSION_STRING`. Add `RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0` (step 6.4) and never run the agent on your PC while Railway runs it |
| Logs say **"Telegram refused this login"** or **"no longer valid"** | The session was ended in Telegram -> Devices, or it expired | Run step 5 again and replace `TG_SESSION_STRING` |
| The status page says **"Telegram login needed"** | The agent is up but has no working login (see the two rows above) | Same fix: a new `TG_SESSION_STRING`. The page and `/healthz` keep working meanwhile |
| `check_env` shows **AIPipe 401 "Invalid Compact JWS"** | That isn't an AIPipe token (no `eyJ` start, no dots) | Copy the token again from https://aipipe.org/login |
| `check_env` shows **404 "model … has been deprecated"** | OpenAI retired that model (for example `gpt-4.1-nano`, `gpt-5-nano`, `gpt-5-mini`) | The defaults are current. If you set `OPENAI_MODEL` or `AIPIPE_MODEL` yourself, change it or delete it |
| A key works in `check_env` but the agent still uses the old one | The same name appeared twice in `.env` | The **last** line now wins. Keep one line per name |
| `.env` lines like `TG_API_ID: 123` | Copied from a dashboard view | Accepted, but write `TG_API_ID=123` |
| Status page: **403 on sign-in or the buttons** | An older version sent `Origin: null` from your browser | Update to the latest code (push your fork) and reload the page |
| Status page: **401** | Wrong `STATUS_TOKEN` | Copy it again exactly; it's 24+ characters |
| Railway URL shows **502** | Not logged in yet (the agent is still waiting), or the domain's port isn't 8080 | Finish step 6; set the domain's port to 8080 |
| No **🟢 online** message after 2 minutes | Wrong `APP_ROLE`, or the deploy failed | Check `APP_ROLE=userbot`, then Railway -> **Deployments -> View logs** |
| Team relay never posts | The P2 team group isn't bound yet | Type `!bindteam` inside the right group, then `!teams` |
| AIPipe tasks start failing late in the week | The weekly free budget is used up | `!status` shows the budget, and the agent warns at 80%. Add a second key for backup, or wait for the reset |
