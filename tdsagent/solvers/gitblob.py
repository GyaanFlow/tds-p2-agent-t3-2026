"""Exact solver for the recurring P2 tasks:
  "Write awake.txt containing exactly the following line (no trailing newline): <LINE> ... 40-character Git blob hash"
  "Write this exact line to a file without a newline: <LINE> ... Run git hash-object ..."
Git blob id = SHA-1("blob <len>\\0" + content). Verified against `git hash-object` in the tests."""
import hashlib
import re

from . import Solver

_LINE = re.compile(r"(?:following line|this exact line|exactly the following|exactly this line)[^\n]*:\s*\n\s*\n(.+?)\s*\n\s*\n",
                   re.I | re.S)


def blob_hash(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()   # git's object id, not a security hash


def extract(text: str):
    """Return the file content as bytes, or None if this is not such a task."""
    t = text or ""
    low = t.lower()
    if not ("hash-object" in low or "blob hash" in low):
        return None
    m = _LINE.search(t + "\n\n")
    if not m or "\n" in m.group(1).strip():
        return None
    line = m.group(1).strip("\r")
    no_nl = bool(re.search(r"no trailing newline|without a (?:trailing )?newline|no newline", low))
    return (line if no_nl else line + "\n").encode("utf-8")


def _match(t: str) -> bool:
    return extract(t) is not None


def _solve(t: str):
    c = extract(t)
    return blob_hash(c) if c is not None else None


SOLVERS = [Solver("gitblob", _match, _solve)]
