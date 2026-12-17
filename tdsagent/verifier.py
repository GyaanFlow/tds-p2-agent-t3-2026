"""Deterministic answer checks (cheap, no LLM). The agent adds an LLM critic on top."""
from __future__ import annotations

import re

from .security import find_secrets


def normalise(ans: str) -> str:
    a = (ans or "").strip().strip("`").strip()
    a = re.sub(r"^(final answer|answer)\s*[:=-]\s*", "", a, flags=re.I).strip()
    if re.fullmatch(r"[-+]?\d[\d,]*(\.\d+)?", a):
        a = a.replace(",", "")
    return a


def format_problems(question: str, answer: str) -> list[str]:
    q, a, probs = question.lower(), normalise(answer), []
    if not a:
        probs.append("empty answer")
        return probs
    if find_secrets(a):
        probs.append("answer contains something that looks like a secret")
    if re.search(r"\b(integer|whole number)\b", q) and not re.fullmatch(r"[-+]?\d+", a) \
            and not re.search(r"\bjson|list|array|comma", q):
        probs.append("question asks for an integer but the answer is not a bare integer")
    m = re.search(r"(\d+)\s+decimal\s+places?", q)
    if m and re.fullmatch(r"[-+]?\d+(\.\d+)?", a):
        want = int(m.group(1))
        have = len(a.split(".")[1]) if "." in a else 0
        if have != want:
            probs.append(f"needs exactly {want} decimal places, got {have}")
    if re.search(r"\bjson\b", q) and a.startswith(("{", "[")):
        import json
        try:
            json.loads(a)
        except ValueError:
            probs.append("answer is not valid JSON")
    return probs


def vote(answers: list[str]) -> tuple[str, float]:
    """Majority over normalised answers. Returns (winner, agreement ratio)."""
    from collections import Counter
    norm = [normalise(a) for a in answers if a]
    if not norm:
        return "", 0.0
    top, n = Counter(norm).most_common(1)[0]
    return top, n / len(norm)
