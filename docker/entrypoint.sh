#!/bin/sh
# One image, two roles (APP_ROLE): bot (Telegram SaaS/grader bot, default), userbot (P2 agent on your Telegram account).
# Railway mounts volumes as root: with RAILWAY_RUN_UID=0 we start as root, fix /data ownership, then DROP to the
# unprivileged 'agent' user before running anything. Usage: entrypoint.sh [run|login]
set -eu
DATA_DIR="${DATA_DIR:-/data}"
TG_SESSION="${TG_SESSION:-$DATA_DIR/secrets/tg}"
export DATA_DIR TG_SESSION
if [ "$(id -u)" = "0" ]; then
  mkdir -p "$DATA_DIR" "$(dirname "$TG_SESSION")" "${LOG_DIR:-$DATA_DIR/logs}"
  chown -R 10001:10001 "$DATA_DIR"
  chmod 700 "$(dirname "$TG_SESSION")"
  exec setpriv --reuid=10001 --regid=10001 --clear-groups "$0" "$@"
fi
mkdir -p "$DATA_DIR" "$(dirname "$TG_SESSION")" "${LOG_DIR:-$DATA_DIR/logs}" 2>/dev/null || true
umask 077

case "${1:-run}" in
  login)   # run via:  railway ssh   then:  /app/docker/entrypoint.sh login
    exec python -m tdsagent.userbot login ;;
  run) ;;
  *) exec "$@" ;;
esac

case "${APP_ROLE:-bot}" in
  bot)
    exec uvicorn tdsagent.app:app_factory --factory --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers --forwarded-allow-ips='*' ;;
  userbot)
    while [ -z "${TG_SESSION_STRING:-}" ] && [ ! -f "$TG_SESSION.session" ]; do
      echo "No Telegram session yet. On your PC run: python make_session.py (DEPLOY.md step 5), put the result in the variable TG_SESSION_STRING and click Deploy (or: railway ssh, then /app/docker/entrypoint.sh login). Rechecking in 30 s"
      sleep 30
    done
    exec python -m tdsagent.userbot run ;;
  *) echo "Unknown APP_ROLE=$APP_ROLE (use bot or userbot)"; exit 2 ;;
esac
