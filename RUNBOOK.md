# First real run: checklist

Stop at the first failed step and fix it before moving on. Never paste keys, tokens, sign-in values or Telegram codes into any chat.

## A. Prepare (10 min)
- [ ] `pip install -r requirements.txt -r requirements-userbot.txt` and `python -m pytest tests -q` shows all passing.
- [ ] Get `TG_API_ID` / `TG_API_HASH` at https://my.telegram.org -> API development tools.
- [ ] Get at least one LLM key (AIPipe, Gemini, Groq or OpenRouter). Two is better (automatic failover).
- [ ] `copy .env.example .env`, fill the values yourself in an editor. Leave `GITHUB_TOKEN` empty for now.
- [ ] Check `.gitignore` covers `.env`, `secrets/`, `*.session`. Do not commit them.

## B. Login and free test (15 min)
- [ ] In YOUR terminal (from this folder, so `.env` is found automatically): `python -m tdsagent.userbot login` (type phone + code there; nothing is logged).
- [ ] Start it: `python -m tdsagent.userbot run`. Saved Messages shows "TDS P2 agent online".
- [ ] In Saved Messages send `!status` (expect: running, providers listed, no errors).
- [ ] Send `!selftest`. The bot sends the 0-mark practice task; the agent must reply `/test_agent <40-hex hash>` by itself, and the bot says it is correct.
- [ ] Send `!stop` then check `!status` says PAUSED, then `!resume`. (Confirms your kill switch works.)
- [ ] Check `/games` was refreshed and nothing graded/completed was opened (Saved Messages lists any "Opened ..." lines).

## C. Draft safety check (5 min)
- [ ] When a guess/group question next appears, confirm it arrives as a DRAFT in Saved Messages and nothing is sent until you reply `!send <key>`.
- [ ] Read the draft critically; the guess logic is unverified on real questions.

## D. Run it 24/7 (30 min)
- [ ] Pick an always-on host (small VM or container with a persistent disk for `data/` and `secrets/`).
- [ ] Copy `.env` there by a private channel (not git). Run `login` ON THE SERVER once, so the session is created there.
- [ ] Run exactly ONE copy. Never run laptop + server on the same session (a file lock blocks it, but do not try).
- [ ] Use a restart policy (`--restart=always` or systemd). Reboot the host once and confirm the "online" message returns.
- [ ] `!status` daily; read Saved Messages for drafts and failures.

## E. Hygiene
- [ ] Notifications on in the bot (`/notifications on` in the chat) so tasks reach your account.
- [ ] Keep a cap on LLM spend (provider dashboard limit).
- [ ] After P2 ends: revoke the GitHub token, delete `secrets/*.session`, terminate the session in Telegram -> Settings -> Devices.

## Restart test (catch-up)
- [ ] Stop the userbot, wait for a new bot message (or send `/games`), start it again: Saved Messages should say "Caught up N bot message(s)" and handle it once.

## Known gaps to watch on the first run
- Real wording of guess/group tasks is unseen, so classification there may need a tweak.
- Vision requires a provider whose model accepts images.
