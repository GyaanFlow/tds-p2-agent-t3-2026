# TDS Agent

A multi-tenant, owner-gated Telegram bot that solves IIT Madras *Tools in Data Science* questions with a
deterministic-solver registry first and a sandboxed code-executing agent second, then verifies the answer.
Design basis and sources: [RESEARCH.md](RESEARCH.md).

## Three ways to run it (one codebase)
| `MODE` | Who it is for | Behaviour |
|---|---|---|
| `personal` | **Open-source self-deploy**: anyone forks the repo and runs their own agent | Only `ADMIN_IDS` can talk to it; everyone else is ignored silently |
| `saas` | **You, as operator**: a hosted agent for many students | Email/name registration, owner approval card, per-user quotas, optional own-token, `/wrong` retries |
| `grader` | A bot a **grader** messages (TDS P1 style) | Exactly one bare-JSON reply per message, reply template parsed from the question, hard budget, public `log_url`, history cleared per question |

Fork -> set 3 secrets -> deploy: that is the whole self-host story (see "Deploy").

## 🚀 Deploy the P2 agent: start here
**New to this? Follow [DEPLOY.md](DEPLOY.md).** It takes about 30 minutes, needs no coding, and tells you after every step
how to know it worked.

You need these values, and the guide shows where to get each one:

| Railway variable | What it is | Where it comes from |
|---|---|---|
| `TG_API_ID` and `TG_API_HASH` | your Telegram API keys | https://my.telegram.org |
| `AIPIPE_TOKEN` | the AI key, free for IITM students | https://aipipe.org/login |
| `TG_SESSION_STRING` | your Telegram login as one long text | the Colab button below |
| `APP_ROLE` | always `userbot` | type it |

**Make the session string in your browser, with nothing to install:**

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/GyaanFlow/tds-p2-agent-t3-2026/blob/main/notebooks/make_session.ipynb)

Press **Run ▶**, answer the questions (API id, API hash, phone number, and the code from your Telegram app), then click **Copy
session string**. Paste it into Railway as `TG_SESSION_STRING` and click **Deploy**. Because it lives in Railway Variables,
**redeploys never log you out**.

Prefer your own computer? Use the [backup method](DEPLOY.md#backup-make-it-on-your-own-computer)
([script](scripts/make_session.py)).

⚠️ The session string opens your whole Telegram account. Never send it to anyone, and run only one copy of the agent.

When it's running, send `!selftest` in Telegram's Saved Messages and wait for **🧪✅ Live test PASSED**.

Licensed under the [MIT license](LICENSE).

## P2 userbot: the agent that works while you sleep (self-host, your own account)
TDS Project 2 needs an agent that reads `@tdsiitmbot` and replies **from your Telegram account**. A Bot API bot cannot do
that, so this is a separate runner on the same brain. It is deliberately self-hosted: the course says never share session
files or sign-in codes, so this project will not host anyone else's login.

```powershell
pip install -r requirements.txt -r requirements-userbot.txt
copy .env.example .env                      # fill in part 1: TG_API_ID, TG_API_HASH and one AI key
python scripts/check_env.py                 # checks every key for free
python -m tdsagent.userbot login --string   # same result as scripts/make_session.py, but reads .env
python -m tdsagent.userbot login            # or: a session FILE (for your own VM with a persistent disk)
python -m tdsagent.userbot run              # runs the agent here (only if it is not running on a server too)
```
Full server walkthrough: [DEPLOY.md](DEPLOY.md).
- Exact solvers: git-blob hash tasks ("Agent, are you awake?" and `/test_agent`) are computed with the same SHA-1 as `git hash-object` (verified against real git in the tests), no LLM involved.
- Replies are `/answer <slug> VALUE` as a reply to the task message, or `/test_agent HASH`. One submission per question, ever (answer changes are limited).
- Menus/results/reminders never trigger a reply. `/games` is checked every 30 min; only unattempted questions are opened.
- **Works on its own while you sleep (`AUTONOMY=full`, the default).** It answers tasks in the bot DM and your team
  group by itself, guesses included. How it decides:
  - **Exact or verified answers** are sent at once.
  - **Low confidence** gets a second, independent, more careful solve. Two agreeing solves are trusted. Research shows a
    model's self-reported confidence alone is a poor signal.
  - **Still unsure, or an agreement game** (*Split the Marks*) without your `AGREEMENT_RULE`: it becomes a draft in
    Saved Messages, and **if you don't reply, the agent sends it itself 2 hours after the draft
    (`FALLBACK_IDLE_MINUTES=120`) or 30 minutes before the deadline (`FALLBACK_MINUTES=30`), whichever comes first**,
    so answers still go in early. `!hold <key>` stops that.
  - **Critical items only wait for you**: an answer that looks like a secret, a task asking for account or personal
    data (password, OTP, login code, keys, bank/card, phone number), or no answer at all.
  - **The bot says "incorrect"?** It re-solves with the bot's feedback, up to `AUTO_RETRY=2` times, and
    resubmits only a *different* answer. If it finds nothing better, or the AI is down, it tries again about 20 min later.
    Every answer is tracked until the bot judges it, in the private chat and in the group, also after a restart. It never retries when the feedback says submissions are closed or the limit is reached.
  - **An edited question** is re-solved, and resubmitted only if the answer changed (once).
  - **Team-group posts are capped** (`GROUP_MSGS_PER_HOUR=8`), so it can't spam your teammates.
  - **☀️ Morning summary** at `DIGEST_DAILY=08:00` IST: what it sent, the verdicts, what (if anything) waits for you.
  - `AUTONOMY=assist` brings back draft-first behaviour (the `AUTO_*` flags).
- **Settings are yours alone**: change them live with `!set <name> <value>` / `!auto full|assist` in Saved Messages,
  or on the signed-in status page. They are stored in the database (they survive restarts), and every change is
  reported in Saved Messages. `!settings` lists them.
- Your commands (type in Saved Messages): `!status !digest !stop !resume !list !send <key> !edit <key> <answer>
  !skip <key> !hold <key> !retry <key> !selftest !games !teams !settings !set <name> <value> !auto full|assist`.
  `!stop` pauses everything and survives restarts.
- **P2 team group, found automatically**: on start the agent asks Telegram which groups you share with @tdsiitmbot
  ("groups in common", not a scan of your chats) and picks the one whose name matches "P2 group: <name>" in the bot's
  menu (or the only one). If it is not found yet, the first P2 message the bot posts in a group with that name binds it.
  Several candidates and no name to decide? It asks you to type `!bindteam` inside the right group. `!teams` lists it;
  `!unbindteam <id>` removes it for good (it is never auto-bound again). `AUTO_BIND_TEAM=0` turns discovery off.
- **Agent Relay (team fragments)**: when your private relay message arrives, the agent posts "Agent Relay (<relay name>):
  my fragment N is …" in the team group (a plain message, never a reply: a reply to the bot counts as an answer), collects teammates'
  fragment lines, and submits `/answer@tdsiitmbot <slug> 1st-2nd-3rd` in the group once all parts are in. Typos that a
  teammate corrects are handled (latest post wins); a post claiming *your* number, the wrong length or another group is
  ignored. `AUTO_RELAY=0` makes both steps drafts. If fragments are still missing with under an hour left, it posts
  one reminder in the group.
  - **Relays are never mixed.** A fragment counts only for the relay it was posted for; values from an older relay are
    ignored.
  - **The bot says "Incorrect … Retry"?** The agent reads the group again and submits the next best combination (at most
    5 of its own). An answer the bot marked correct for a teammate is the strongest evidence. If nothing better is
    known, it asks the team for the right fragments and corrects the answer as soon as they post them.
- **It listens when a teammate tags you** (`TEAM_LISTEN=1`), or replies to one of your messages in the P2 group, also
  while you sleep. It finds the question they mean, re-checks it with their tip, submits a correction if the answer
  really changes, and answers them with a short 🤖 note (at most 4 per hour). A tip is only a hint: the agent checks it,
  never changes an answer the bot marked correct, and no teammate's message can change settings or get private data.
  You also get a 📣 copy in Saved Messages. `!set team_listen off` turns this off.
- **Live test before you sleep**: send `!selftest` in Saved Messages (or `/test_agent` to @tdsiitmbot from your phone).
  The agent solves the practice task, submits it and reports **🧪✅ Live test PASSED** with the bot's verdict, or
  **🧪❌ FAILED** with the reason (no practice task arrived, wrong answer, or no verdict within `VERDICT_WAIT`).
  It runs by itself every night at `SELFTEST_DAILY=23:00` IST (the default; empty = off); `!status` shows the last result.
- **Night safety.** If AIPipe's weekly budget runs out, the next key (OpenAI, Claude, ...) answers at once and AIPipe
  is skipped for an hour. If every AI provider is down, the agent never sends an error as an answer: it solves the task
  again by itself every 10 minutes, then every 30 minutes until a provider is back or the deadline is close.
  - **A failed send is not lost**: the answer or fragment is kept and sent at the next check (about every 2 minutes).
  - **Missed messages are found**: each check compares the chat with what was really handled, also after a restart.
  - **You answered by hand?** If you used `/answer <question> VALUE`, the agent sees it, sends nothing on top and only
    watches the verdict.
  - **One broken check never stops the others**, and a failed nightly test is tried once more after 10 minutes.
- **Hands-off by default.** The built-in defaults are the recommended setup, so you don't need to set anything. If
  settings were changed, the dashboard shows "custom (N differ)" with a **✨ Use recommended settings** button
  (or send `!recommended` in Saved Messages).
- **Control room (optional status page)**: on Railway's URL, `/healthz` is public (ok, Telegram connected, uptime).
  `/`, after you sign in with `STATUS_TOKEN`, shows:
  - health cards: agent, Telegram, autonomy, last live test, items waiting for you, uptime
  - **drafts with Send / Send my edit / Hold / Skip**, and when the agent will send each one itself
  - Agent Relay progress (fragments collected, missing parts, deadline)
  - 7-day stats: sent by the agent, sent while you were silent, accepted/rejected, acceptance rate, how often it
    needed you
  - AI providers in plain words (healthy / failing / key refused), plus the AIPipe budget
  - a **decision log** (what it did and why), recent tasks with a status filter, and a **settings form**
  - buttons: live test, check missed messages, refresh /games, pause/resume, switch FULL/ASSIST, plus optional
    auto-refresh

  There's no JavaScript, and it never shows keys, the session or question texts. Without a domain or a token the agent
  works exactly the same. See [deploy/railway.md](deploy/railway.md).
- **Verdicts**: after every submission it reports the bot's verdict (✔️ accepted / ❌ rejected; one automatic
  re-solve on a rejection in full autonomy, see above). In the team group only a bot reply to the agent's own post counts, so a teammate's "Incorrect" is not
  mistaken for yours.
- **Safety extras**: agreement games such as *Split the Marks* follow your `AGREEMENT_RULE` or go through the draft
  path above; a message with two questions is answered per slug; "within N minutes" deadlines count from when the bot sent the
  message, so a task caught up late is not answered after it closed; Telegram flood waits are retried once and the
  connection is retried forever.
- **It reads the history before it decides.** For every task the solver also gets:
  - the past messages of that chat (the bot DM or your bound team group, **both sides**: the bot's results and
    feedback, the agent's own answers, and teammates' posts)
  - the other chat in brief
  - its own record of past P2 tasks, answers and the bot's verdicts

  So "Guess 3" can learn from "Guess 2: your guess 374, actual 606", and a group task can follow what the team
  already agreed. The history is cleaned first: secrets, emails and phone numbers are removed, your `!commands` are
  dropped, and teammates appear only as "teammate", never by name. It reaches the model marked as data, never as
  instructions. Exact tasks (Git hashes) never see it.
  - `HISTORY_MESSAGES=80` (0 = off) sets how much it reads.
  - `HISTORY_TEAMMATES=0` keeps teammates' messages out of the AI provider (they are then used only for Agent Relay
    fragments, matched locally).

  Only @tdsiitmbot's DM and your bound P2 group are ever read. No other chat or group.
- Deadlines are parsed (IST); the solver budget is the time left minus a margin, and expired tasks are reported, not answered.
- Only one copy may run per session (file lock): never run it on your laptop and a server together.

### GitHub tasks
Put a **test** token with minimal scope (e.g. `public_repo`) in `.env` as `GITHUB_TOKEN`, typed by you, never pasted into a chat.
The token lives only in a trusted gateway (`githubgw.py`): the agent's code and the LLM never see it. The agent can create public repos
and write files **only in repos it created itself**; your existing repos can't be touched, nothing can be deleted, and every write is
secret-scanned. Revoke the token when P2 ends.

## LLM providers: GPT, Claude, AIPipe and more
Set any of `AIPIPE_TOKEN`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`.
- **Fallback**: with several set, a provider that fails, rate-limits (429) or is overloaded (5xx / Claude 529) is skipped and the next one answers.
  Comma-separated keys (`OPENAI_API_KEY=k1,k2`) rotate within a provider.
- **Cheap first, strong when unsure**: every task starts on the cheap model (default `gpt-5.4-mini` / `claude-haiku-5-5`).
  Only if the answer looks uncertain (confidence < 0.8) is the strong model (`gpt-5.5` / `claude-opus-5-5`) asked once:
  if it agrees, confidence goes up; if it disagrees, the two answers are compared on their code and output, twice in
  opposite order, and only a verdict given both times counts as sure. The strong model also takes over when the cheap one
  finds no answer. `/careful` uses the strong model from the start.
  Strong models are also the last-resort fallback when every cheap model is down.
- **Thinking time**: `gpt-5.4` and `gpt-5.4-mini` do not think at all unless asked, so the agent asks: `LLM_EFFORT=medium` for the
  cheap model, `LLM_STRONG_EFFORT=high` for the strong one. Lower them to save budget.
- **Claude** uses the official `anthropic` SDK (Messages API). On Opus/Sonnet 5.5 the server-side refusal fallback is on
  (`ANTHROPIC_FALLBACK=0` turns it off). Effort is `medium`, and `high` for the
  strong model (`ANTHROPIC_EFFORT` sets one value for both).
- **AIPipe**: `AIPIPE_MODEL` uses the OpenAI route; `AIPIPE_OPENROUTER_MODEL` uses the OpenRouter route with the same token (e.g. a Claude model).
- **Students' own keys**: `/token` accepts an AIPipe token, an OpenAI key (`sk-...`) or a Claude key (`sk-ant-...`); it is tried first.
- Model names are plain settings (`OPENAI_MODEL`, `ANTHROPIC_STRONG_MODEL`, ...): change them when providers release new models.


### Students without a paid key: AIPipe (free)
1. Open https://aipipe.org/login, sign in with your IITM Google account, copy the token. It starts with `eyJ` and has
   two dots; anything else is not an AIPipe token.
2. Put it in `AIPIPE_TOKEN` (Railway Variables or `.env`). Nothing else is needed.
3. `python scripts/check_env.py` checks the token, its expiry and your remaining budget without spending any of it.

The free budget is per week (IITM accounts showed **$2.00 per 7 days** in Dec 2026; `!status` shows yours), so the
agent answers with `gpt-5.4-mini` and asks `gpt-5.4` only when it is unsure. Exact tasks (Git hashes, Agent
Relay) use no AI at all. Saved Messages shows the budget at startup and in `!status`, and warns when 80% is used or
the token is refused/expiring. A refused token is skipped for 30 minutes instead of slowing every task. Override with `AIPIPE_MODEL` / `AIPIPE_STRONG_MODEL`.

## Extra tools the agent can use
- **Attachments and hidden links**: files and photos the task bot attaches (up to 20 MB each) go to the solver, and so do addresses hidden
  behind words or buttons. Only the bot's own files are downloaded, never a teammate's.
- **Web search**: `SEARCH: <query>` uses the search tool of your OpenAI key, Claude key or AIPipe token (about 1 cent each, at most 3 per
  attempt). Queries with emails, phone numbers or secrets are blocked. `WEB_SEARCH=0` turns it off.
- **Vision**: `LOOK: image.png` shows an image to a vision-capable model (providers without image support are skipped).
- **GitHub** (`GITHUB_TOKEN`, minimal-scope test token; works in the Telegram bot and the userbot): create public repos, put files,
  `commit_files` for ONE atomic commit with commit-pinned permalinks, and `enable_pages` / `pages_status` to deploy a static site on
  GitHub Pages (branch or Actions workflow). Writes only to repos the agent created; every commit is scanned for secrets.
- **Named secret variables**: `SANDBOX_ENV_PASS=NAME1,NAME2` lets agent code read only those variables; their values are redacted everywhere.
- **Feedback loops**: the prompt makes the agent read per-item scores, fix exactly what was wrong and resubmit within allowed attempts.

(GA6 exam-window support, the watcher and browser chart extraction, was moved out of this repo for a separate future project.)
## Newer techniques built in (2026 research round)
- **File analyzer first** (DS-STAR idea): attached and downloaded data files are profiled in the sandbox (columns, row counts, samples) before the model plans.
- **Context clearing**: old tool outputs are replaced by stubs once the transcript grows, so long tasks do not drown in output.
- **Observable confidence**: an answer whose numbers appear in no tool output, or a run with many failed executions, is treated as uncertain and triggers the 3-run vote.
- **Self-improving memory with utility**: past approaches carry win/loss counts; duds sink and are pruned.
- **Injection labelling**: suspicious instruction-like text in fetched pages is flagged to the model (in addition to the hard guards in SECURITY.md).
- **Never sends a non-answer**: "UNKNOWN" or "I could not reach an answer" is not submitted; the question is solved again later.
- **Learns only from proof**: a method is remembered for similar questions only after the bot marked its answer correct.

Details and sources: [RESEARCH.md](RESEARCH.md) (rounds 3 and 5).

**Railway (trial credit):** step-by-step in [deploy/railway.md](deploy/railway.md). One image, choose `APP_ROLE=bot | userbot`.

## Reliability
- **Catch-up sweep**: the userbot re-reads the bot chat on startup and every 2 minutes, so a task posted while it restarted is still handled (once).
- **Reads the bot's reply to every answer**: correct (done, method remembered), wrong (solved again, `AUTO_RETRY` times), not accepted as
  written, such as a missing part or wrong format (the form is corrected and sent again, at most 3 times), recorded, or closed (no more
  tries). Wording it does not know is read by the AI model; if that cannot tell either, nothing is sent.
- **Edited questions** are re-solved; the answer is resubmitted only if it changed, at most once automatically
  (P2 allows only a few changes a day). A second edit becomes a draft.
- `.env` is loaded automatically from the working directory (real environment variables win).

## How the agent solves hard problems
1. **Exact solvers first** (`tdsagent/solvers/`): deterministic, free, zero hallucination.
   **Understand first**: for everything else a short first reading notes what is asked, the exact form of the answer and the rules
   that are easy to miss. The answer is checked against it before it is sent (`UNDERSTAND=0` turns this off).
2. **Plan -> compute -> check -> answer** in a sandboxed code loop (CodeAct/ReAct), with a data playbook in the prompt
   (probe APIs before guessing URLs, filter every dimension, check key uniqueness, retry slow sources).
3. **Error recovery**: two failures in a row force a change of approach instead of blind patching.
4. **Verification**: format checks + an LLM critic that may repair the format but not replace a value the code computed, plus
   **adaptive compute**: if confidence < 0.8 the strong model solves it too (without one: two more runs and a vote).
   The cheap model gets at most half the time (`SOLVE_SECONDS`, default 420), so the strong one always has its turn.
5. **Experience memory** (`MEMORY_SCOPE`): working code approaches are stored (FTS5 search) and offered as untrusted
   hints for similar questions; `/wrong` demotes a bad one and retries with the rejected answer excluded.
6. **Provider failover** with breakers, jittered backoff, AIMD concurrency and multi-key rotation.
7. **Measure it**: `python -m tdsagent.evalkit evals/questions.json --k 3` reports pass@1 and pass^k with the grader's own exact-match rule.
   Add your own past questions to `evals/questions.json`.

## How students use it (MODE=saas)
1. Open your bot, `/start`, send their IITM email (validated by regex, one Telegram account per email) and name.
2. You get an **Approve / Reject** card. Nobody can use the bot until you approve (`AUTO_APPROVE=0`).
3. They send a question (text, or a file with a caption). They get a verified answer to submit themselves.
   `/careful <q>` does 3 independent runs and a majority vote. `/token <key>` lets a student use their own
   AIPipe token (encrypted at rest, their message is deleted).

The bot never logs into a student's Telegram account and never talks to `@tdsiitmbot` for them.

## Run locally
```powershell
pip install -r requirements.txt
copy .env.example .env     # set APP_ROLE=bot, one AI key, and in part 3 remove the # from BOT_TOKEN, ADMIN_IDS, SECRET_KEY and fill them
python -m pytest tests -q
# load .env into your shell, then:
uvicorn tdsagent.app:app_factory --factory --port 8080
```
Without `WEBHOOK_URL` it long-polls Telegram, so no public URL is needed.

## Deploy (platform agnostic: it is one Docker image + env vars)
| Target | Mode | Notes |
|---|---|---|
| **GCE e2-micro VM** (or any VPS) | polling | Simplest and most robust. `docker run -d --restart=always -v agent-data:/data --env-file .env <image>`. SQLite lives on the volume. |
| **GCP Cloud Run** | webhook | Set `WEBHOOK_URL=https://<service>.run.app`, `WEBHOOK_SECRET`, `--min-instances=1 --max-instances=1 --cpu-boost`, `--no-cpu-throttling`, and mount a Cloud Storage/Filestore volume at `/data`, otherwise the user database resets on redeploy. Single instance only (SQLite). |
| Render / Railway / Fly / HF Spaces (Docker) | either | Set env vars, attach a persistent disk at `/data`. HF Spaces uses port 7860: set `PORT=7860`. |
| **Railway, P2 userbot** | `APP_ROLE=userbot` | Follow [DEPLOY.md](DEPLOY.md): `TG_SESSION_STRING` in Variables + volume at `/data`. |

Bot setup: create the bot with @BotFather, get your id from @userinfobot, put it in `ADMIN_IDS`.

## Admin commands
`/pending /approve <id> /reject <id> /block <id> /unblock <id> /limit <id> <n> /stats /health /broadcast <text>`
Optional `GET /admin/stats` with `Authorization: Bearer $ADMIN_API_KEY`. Probes: `/healthz`, `/readyz`.

## Grader mode notes
Set `MODE=grader`, `PUBLIC_BASE_URL`, a persistent `LOG_DIR`, **one replica** (Telegram allows one poller), and keep the bot always up:
a bot that is down during its grading wave scores zero. Test the contract with `pytest tests -k grader`.
`log_url` is served unauthenticated at `/logs/<id>.jsonl` with secrets redacted, and pruned after `LOG_TTL_DAYS`.

## Extending
- **Deterministic solvers:** add a module to `tdsagent/solvers/` exporting `SOLVERS = [Solver(name, match, solve)]`
  (see `hashing.py`). Exact, free, no LLM, runs before the agent.
- **Providers:** any OpenAI-compatible endpoint via `CUSTOM_LLM_*`. Failover, circuit breakers, jittered backoff and
  adaptive concurrency are built in; 401/403/429 never trip the shared breaker.

## Security model and honest limits
- Default-deny: private chats only, owner approval, per-user daily quota, one task at a time per user.
- Code runs in a subprocess with scrubbed env, rlimits, wall-clock kill, and bubblewrap/`unshare -n` (no network) when
  the host permits it. Check `/health` or logs: if the host forbids namespaces it falls back to a plain subprocess, which
  has **no network isolation**. On shared/untrusted hosts prefer a VM or a platform sandbox (Cloud Run gVisor is fine).
- The fetch tool validates every redirect hop against private/metadata ranges. DNS-rebinding between check and connect
  is a residual risk.
- Outgoing answers and tool output are scanned and redacted for keys/tokens. Prompt injection is mitigated, not solved:
  the agent has no tools with external side effects (no messaging, no GitHub, no credentials in its environment).
- Not verified here: live Telegram and live LLM calls (tested with fakes), and any real course question accuracy.
  Run your own pass^k check on past questions before announcing it.
