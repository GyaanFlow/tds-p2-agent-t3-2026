"""Per-task JSONL run log. Public by unguessable id (wget-able, no auth), secrets redacted,
never raises (a logging fault must not cost an answer)."""
from __future__ import annotations

import json
import os
import re
import secrets
import time

from .security import redact

ID_RX = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


class RunLog:
    def __init__(self, directory: str, known_secrets: list[str] | None = None):
        self.id = secrets.token_urlsafe(12)
        self.dir, self.known = directory, known_secrets or []
        self.path = os.path.join(directory, f"{self.id}.jsonl")
        self.ok = True
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            self.ok = False

    def url(self, base: str) -> str:
        return f"{base.rstrip('/')}/logs/{self.id}.jsonl" if base else ""

    def write(self, event: str, **data) -> None:
        if not self.ok:
            return
        try:
            line = json.dumps({"t": round(time.time(), 2), "event": event, **data}, ensure_ascii=False, default=str)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(redact(line, self.known)[:20000] + "\n")
        except Exception:
            self.ok = False


def prune(directory: str, ttl_days: int) -> int:
    n, cutoff = 0, time.time() - ttl_days * 86400
    try:
        for name in os.listdir(directory):
            p = os.path.join(directory, name)
            if name.endswith(".jsonl") and os.path.getmtime(p) < cutoff:
                os.remove(p)
                n += 1
    except OSError:
        pass
    return n


def path_for(directory: str, log_id: str) -> str | None:
    return os.path.join(directory, f"{log_id}.jsonl") if ID_RX.match(log_id or "") else None
