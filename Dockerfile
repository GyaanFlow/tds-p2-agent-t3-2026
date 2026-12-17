FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
# bubblewrap + util-linux (unshare, setpriv): sandbox layers where the host allows them, privilege drop in the entrypoint
RUN apt-get update && apt-get install -y --no-install-recommends bubblewrap util-linux ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-userbot.txt ./
RUN pip install -r requirements.txt -r requirements-userbot.txt
COPY tdsagent ./tdsagent
COPY docker ./docker
RUN chmod 755 docker/*.sh && useradd -m -u 10001 agent && mkdir -p /data && chown agent /data
USER agent
# every piece of state lives on the /data volume: database, run logs, Telegram session
ENV DATA_DIR=/data DB_PATH=/data/agent.db LOG_DIR=/data/logs TG_SESSION=/data/secrets/tg PORT=8080 APP_ROLE=bot
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD /app/docker/healthcheck.sh
# one process on purpose: state (busy users, limiter) is in-process and SQLite is single-writer
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["run"]
