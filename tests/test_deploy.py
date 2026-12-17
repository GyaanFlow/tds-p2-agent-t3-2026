"""Deployment safety: nothing secret ships in an image/upload, Railway config is sane, sandbox remembers refused modes."""
import fnmatch
import json
import os

from tdsagent import sandbox
from tests.test_all import run

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _ignored(patterns, path):
    hit = False
    for p in patterns:
        neg = p.startswith("!")
        q = p[1:] if neg else p
        if fnmatch.fnmatch(path, q) or fnmatch.fnmatch(path, q.rstrip("/") + "/*") or fnmatch.fnmatch(os.path.basename(path), q):
            hit = not neg
    return hit


def test_ignore_files_keep_secrets_out_of_images_and_uploads():
    for name in (".dockerignore", ".railwayignore"):
        pats = [l.strip() for l in open(os.path.join(ROOT, name), encoding="utf-8") if l.strip() and not l.startswith("#")]
        for secret in (".env", ".env.local", "secrets/tg.session", "data/agent.db", "tg.session", "x.session-journal"):
            assert _ignored(pats, secret), (name, secret)
        assert not _ignored(pats, ".env.example") and not _ignored(pats, "tdsagent/agent.py")


def test_railway_config_single_replica_never_sleeps():
    cfg = json.load(open(os.path.join(ROOT, "railway.json"), encoding="utf-8"))
    assert cfg["build"]["builder"] == "DOCKERFILE"
    assert cfg["deploy"]["numReplicas"] == 1 and cfg["deploy"]["sleepApplication"] is False


def test_dockerfile_keeps_all_state_on_the_volume_and_drops_root():
    df = open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8").read()
    for env in ("DB_PATH=/data/", "LOG_DIR=/data/", "TG_SESSION=/data/"):
        assert env in df
    assert "requirements-userbot.txt" in df and "USER agent" in df and "entrypoint.sh" in df
    ep = open(os.path.join(ROOT, "docker", "entrypoint.sh"), encoding="utf-8").read()
    assert "setpriv --reuid=10001" in ep and "\r\n" not in ep          # LF endings, or /bin/sh fails in Linux


def test_sandbox_isolation_override_and_refusal_memory(monkeypatch):
    monkeypatch.setenv("SANDBOX_ISOLATION", "process")
    assert sandbox.detect_isolation() == "process"
    monkeypatch.setenv("SANDBOX_ISOLATION", "auto")
    sandbox._REFUSED.update({"bwrap", "unshare"})
    try:
        assert sandbox.detect_isolation() == "process"
    finally:
        sandbox._REFUSED.clear()


def test_user_code_eperm_does_not_disable_isolation(monkeypatch):
    # stderr from the USER's code mentioning EPERM must not be mistaken for the launcher being refused
    r = run(sandbox.run_python("import sys; sys.stderr.write('PermissionError: [Errno 1] Operation not permitted\\n'); sys.exit(1)",
                               isolation="process", wall_s=20))
    assert r.code == 1 and not sandbox._REFUSED
