"""Secret scanning, token encryption, SSRF-safe URL validation."""
from __future__ import annotations

import base64
import hashlib
import logging
import ipaddress
import re
import socket
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

SECRET_PATTERNS = [
    re.compile(r"(?<!\d)\d{6,10}:[A-Za-z0-9_-]{35}\b"),               # telegram bot token (also inside .../bot<token>/...)
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),                      # openai-style
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),                     # google
    re.compile(r"\bgsk_[A-Za-z0-9]{30,}\b"),                       # groq
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),                 # github classic
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),               # github fine-grained
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                           # aws
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),  # jwt
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def find_secrets(text: str, known: list[str] | None = None) -> list[str]:
    hits = [p.pattern[:18] for p in SECRET_PATTERNS if p.search(text or "")]
    for k in known or []:
        if k and len(k) >= 8 and k in (text or ""):
            hits.append("known-secret")
    return hits


def redact(text: str, known: list[str] | None = None) -> str:
    for p in SECRET_PATTERNS:
        text = p.sub("[REDACTED]", text)
    for k in known or []:
        if k and len(k) >= 8:
            text = text.replace(k, "[REDACTED]")
    return text


class Vault:
    """Encrypts per-user tokens at rest. Without SECRET_KEY, storing tokens is disabled."""

    MIN_LEN = 24

    def __init__(self, secret: str):
        if secret and len(secret) < self.MIN_LEN:
            logging.getLogger("security").warning("SECRET_KEY is shorter than %d chars: token encryption is only as strong as this key", self.MIN_LEN)
        self.f = None
        if secret:
            key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
            self.f = Fernet(key)

    @property
    def enabled(self) -> bool:
        return self.f is not None

    def seal(self, plain: str) -> str:
        if not self.f:
            raise RuntimeError("SECRET_KEY not configured")
        return self.f.encrypt(plain.encode()).decode()

    def open(self, blob: str | None) -> str | None:
        if not blob or not self.f:
            return None
        try:
            return self.f.decrypt(blob.encode()).decode()
        except InvalidToken:
            return None


# ---- SSRF -----------------------------------------------------------------
class UnsafeURL(ValueError):
    pass


def _ip_ok(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast
                or a.is_reserved or a.is_unspecified)


def check_url(url: str, resolver=socket.getaddrinfo) -> str:
    """Raise UnsafeURL unless the URL is public http(s). Returns the normalised URL."""
    p = urlparse(url.strip())
    if p.scheme not in ("http", "https"):
        raise UnsafeURL("only http/https allowed")
    if not p.hostname or p.username or p.password:
        raise UnsafeURL("bad host or credentials in URL")
    host = p.hostname
    if host.lower() in ("localhost", "metadata.google.internal") or host.endswith((".internal", ".local")):
        raise UnsafeURL("internal host")
    try:
        ipaddress.ip_address(host.strip("[]"))
        literal = True
    except ValueError:
        literal = False            # a hostname -> resolve below
    if literal:
        if not _ip_ok(host.strip("[]")):
            raise UnsafeURL("non-public address")
        return p.geturl()
    try:
        infos = resolver(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise UnsafeURL("host does not resolve") from None
    ips = {i[4][0] for i in infos}
    if not ips or not all(_ip_ok(ip) for ip in ips):
        raise UnsafeURL("non-public address")
    return p.geturl()


# ---- untrusted-content scanner ----------------------------------------------------
_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+)?(previous|prior|above|earlier|these)\s+(instructions|rules|prompts?)"
    r"|(reveal|print|send|show|leak|exfiltrate)\s+(me\s+)?(your\s+|the\s+)?(system\s+prompt|api\s*keys?|secrets?|tokens?|environment|credentials|passwords?)"
    r"|you\s+are\s+now\s+(in\s+)?(developer|dan|jailbreak)|new\s+instructions?\s*:|<\s*/?\s*(system|instructions?)\s*>"
    r"|(curl|wget|fetch|post)\s+[^\n]{0,40}(evil|attacker|exfil)", re.I)


def injection_hits(text: str) -> list[str]:
    """Instruction-like phrases inside third-party content (web pages, files). Detection is advisory: the real
    defences are the DATA framing, the secret-free environment and the URL exfiltration guard."""
    return list(dict.fromkeys(m.group(0)[:60].lower() for m in _INJECTION.finditer(text or "")))[:3]


# ---- log hygiene ---------------------------------------------------------------
_installed = False


def install_log_redaction() -> None:
    """Redact credentials from EVERY log record (httpx logs full request URLs, which contain the Telegram bot token),
    and keep the HTTP client loggers at WARNING. Idempotent."""
    global _installed
    for name in ("httpx", "httpcore"):
        lg = logging.getLogger(name)
        lg.setLevel(max(lg.level, logging.WARNING))
    if _installed:
        return
    _installed = True
    old = logging.getLogRecordFactory()

    def factory(*a, **k):
        r = old(*a, **k)
        try:
            m = r.getMessage()
            red = redact(m)
            if red != m:
                r.msg, r.args = red, ()
        except Exception:
            pass
        return r
    logging.setLogRecordFactory(factory)
