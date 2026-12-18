# First real run: checklist

New here? Use [DEPLOY.md](DEPLOY.md) instead. This is the longer checklist for people who also test the code.

Stop at the first failed step and fix it before moving on. Never paste keys, tokens, sign-in values or Telegram codes into any chat.

## A. Prepare (10 min)
- [ ] `pip install -r requirements.txt -r requirements-userbot.txt` and `python -m pytest tests -q` shows all passing.
- [ ] Get `TG_API_ID` / `TG_API_HASH` at https://my.telegram.org -> API development tools.
- [ ] Get at least one LLM key: **AIPipe is free for IITM** (https://aipipe.org/login, token starts with `eyJ`), or
      OpenAI / Claude. Two is better (automatic failover).
- [ ] `copy .env.example .env`, fill in part 1 yourself in Notepad as `NAME=value` (one line per name).
- [ ] `python scripts/check_env.py` says `ALL OK` (it tests every key for free and never logs in to Telegram).
- [ ] Check `.gitignore` covers `.env`, `secrets/`, `*.session`. Do not commit them.

## B. Login and free test (15 min)
- [ ] Going to Railway (recommended)? Follow [DEPLOY.md](DEPLOY.md) steps 4-7: make the session string in Colab
      (or with `python scripts/make_session.py`), paste into Railway Variables as `TG_SESSION_STRING`, click **Deploy**, and do the checks below on the server copy.
      Do NOT also run it on your PC.
- [ ] Running on this PC only? In YOUR terminal (from this folder, so `.env` is found automatically):
      `python -m tdsagent.userbot login` (type phone + code there; nothing is logged), then `python -m tdsagent.userbot run`.
- [ ] Saved Messages shows "🟢 TDS P2 agent online".
- [ ] In Saved Messages send `!status` (expect: running, providers listed, no errors).
- [ ] Send `!selftest`. The bot sends the 0-mark practice task; the agent must reply `/test_agent <40-hex hash>` by itself, and the bot says it is correct.
- [ ] Send `!stop` then check `!status` says PAUSED, then `!resume`. (Confirms your kill switch works.)
- [ ] Check `/games` was refreshed and nothing graded/completed was opened (Saved Messages lists any "Opened ..." lines).

## C. Draft check (5 min)
- [ ] By default (`AUTONOMY=full`) it answers by itself. Only uncertain answers become drafts in Saved Messages, and it sends
      those itself too if you don't reply in time (`!hold <key>` stops one).
- [ ] Want to confirm every uncertain type yourself first? Send `!auto assist`, then `!send <key>` per draft.
- [ ] Read the first few answers critically: guesses can be wrong.

## D. Run it 24/7 (30 min)
- [ ] Railway: [DEPLOY.md](DEPLOY.md). The login is the `TG_SESSION_STRING` variable, so redeploys keep you logged in.
- [ ] Your own VM instead: a persistent disk for `data/` and `secrets/`, `.env` copied by a private channel (not git),
      then either `TG_SESSION_STRING` in the environment or `login` run ON THE SERVER once.
- [ ] Run exactly ONE copy. Never run laptop + server on the same session (a file lock blocks it, but do not try).
- [ ] Use a restart policy (`--restart=always` or systemd). Reboot the host once and confirm the "online" message returns.
- [ ] `!status` daily; read Saved Messages for drafts and failures.

## E. Hygiene
- [ ] Notifications on in the bot (`/notifications on` in the chat) so tasks reach your account.
- [ ] Keep a cap on LLM spend (provider dashboard limit).
- [ ] After P2 ends: revoke the GitHub token, delete `TG_SESSION_STRING` / `secrets/*.session`, terminate the session in
      Telegram -> Settings -> Devices.

## Restart test (catch-up)
- [ ] Stop the userbot, wait for a new bot message (or send `/games`), start it again: Saved Messages should say "Caught up N bot message(s)" and handle it once.

## Known gaps to watch on the first run
- Real wording of guess/group tasks is unseen, so classification there may need a tweak.
- Vision requires a provider whose model accepts images.
