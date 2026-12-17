"""Example deterministic solver: 'sha256 of "text"' style questions. Copy as a template."""
import hashlib
import re

from . import Solver

_RX = re.compile(r"\b(md5|sha1|sha224|sha256|sha384|sha512)\b(?:\s+(?:hash|digest|checksum))?\s+of\s+"
                 r"(?:the\s+(?:string|text)\s+)?([\"'`])(.+?)\2", re.I | re.S)


def _match(t: str) -> bool:
    return bool(_RX.search(t))


def _solve(t: str):
    m = _RX.search(t)
    return hashlib.new(m.group(1).lower(), m.group(3).encode()).hexdigest() if m else None


SOLVERS = [Solver("hash", _match, _solve)]
