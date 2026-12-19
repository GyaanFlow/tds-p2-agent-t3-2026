"""Deterministic parser for @tdsiitmbot messages (formats observed in the live chat).

Default is DO NOTHING: only a message that carries an explicit submission instruction
(`/answer <slug> ...` or `/test_agent HASH`) is a task. Everything else is a notice or a menu."""
from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from dataclasses import dataclass, field
from typing import Optional

from .. import solvers

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
_ANSWER = re.compile(r"/answer(?:@\w+)?\s+([a-z0-9][a-z0-9-]{3,60})\b", re.I)   # also "/answer@tdsiitmbot slug" (groups)
_OWN_FRAGMENT = re.compile(r"\byour\s+fragment\s+(\d+)\s*[:=]\s*([0-9A-Za-z]{4,40})\b", re.I)
_RELAY = re.compile(r"\bfragments?\b.*\b(1st-2nd|numerical order|numbered fragment)", re.I | re.S)
_FORMAT_PARTS = re.compile(r"Format:\s*((?:\d+(?:st|nd|rd|th))(?:-\d+(?:st|nd|rd|th))+)", re.I)
# a teammate's (or your own) fragment line in the team group, e.g. "Agent Relay: my fragment 1 is 3330A67E9477"
FRAGMENT_LINE = re.compile(r"\bfragment\s*#?\s*(\d+)\s*(?:is|:|=|-)?\s*([0-9A-Fa-f]{6,40})\b", re.I)
_DEADLINE = re.compile(r"Deadline:\s*(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{1,2}):(\d{2})\s*([ap]m)?\s*(IST)?", re.I)
_END_OF = re.compile(r"\b(?:by|until|till|before)\s+the\s+end\s+of\s+(?:[A-Za-z]+day,?\s+)?(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{4})\b", re.I)
_RANGE = re.compile(r"(?:±|\+/-)\s*(\d+)[^\n\d]*?(?:→|->|=>|:|=)\s*(\d+(?:\.\d+)?)\s*marks?", re.I)
_MARKS = re.compile(r"\(?\b(\d+(?:\.\d+)?)\s+marks?\b\)?", re.I)
_WITHIN = re.compile(r"within\s+(\d+)\s+minutes?", re.I)
_DONE = ("graded", "completed", "attempted", "closed", "submissions are closed", "frozen")
_REJECT = re.compile(r"\b(incorrect|wrong|not (?:one|a valid|correct)|invalid|unchanged|try again|rejected|expected|"
                     r"retry)\b|❌", re.I)
_ACCEPT = re.compile(r"\b(correct|passed|accepted|well done|success(?:ful)?|answer recorded)\b|✅", re.I)
_AGREEMENT = re.compile(r"split the marks|must (?:all )?agree|agree on (?:a|the|one)|same split", re.I)
_INSTRUCTION_LINE = re.compile(r"reply to this message|deadline|within \d+ minutes|replace hash", re.I)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


@dataclass
class Parsed:
    kind: str                       # task | menu | open_prompt | notice
    text: str = ""
    command: Optional[str] = None   # "/answer" | "/test_agent"
    slug: Optional[str] = None
    title: str = ""
    marks: Optional[float] = None
    deadline: Optional[float] = None
    sub: str = "general"            # gitblob | guess | group | relay | general
    buttons: list = field(default_factory=list)
    menu: dict = field(default_factory=dict)    # title -> status line
    fragment: Optional[tuple] = None   # relay: (number, value) of YOUR fragment (private chat only)
    written: bool = False              # the bot rejected the form of my answer: follow its words only
    parts: int = 3                     # relay: how many fragments make the answer

    def key(self, chat_id: int, msg_id: int) -> str:
        return f"slug:{self.slug}" if self.slug else f"test_agent:{chat_id}:{msg_id}"


def parse_deadline(text: str, now: Optional[dt.datetime] = None) -> Optional[float]:
    m = _DEADLINE.search(text or "")
    if m:
        day, mon, hh, mm, ap = int(m[1]), _MONTHS.get(m[2][:3].lower()), int(m[3]), int(m[4]), (m[5] or "").lower()
        if mon:
            if ap == "pm" and hh < 12:
                hh += 12
            if ap == "am" and hh == 12:
                hh = 0
            now = now or dt.datetime.now(IST)
            try:
                d = dt.datetime(now.year, mon, day, hh, mm, tzinfo=IST)
                if d < now - dt.timedelta(days=180):
                    d = d.replace(year=now.year + 1)
                return d.timestamp()
            except ValueError:
                return None
    e = _END_OF.search(text or "")                  # "by the end of Sunday, 20 December 2026 (India time)"
    if e and _MONTHS.get(e[2][:3].lower()):
        try:
            return dt.datetime(int(e[3]), _MONTHS[e[2][:3].lower()], int(e[1]), 23, 59, tzinfo=IST).timestamp()
        except ValueError:
            return None
    w = _WITHIN.search(text or "")
    if w:
        return (now or dt.datetime.now(IST)).timestamp() + int(w[1]) * 60
    return None


def with_insurance(text: str, value: str) -> str:
    """Guess games with insurance want "PREDICTION RANGE" (a wider winning range earns fewer marks). Keep the solver's
    prediction and choose the range with the highest expected marks: that is arithmetic, not a matter of opinion.
    The typical error is taken as 6% of the prediction, or the spread of the earlier results if that is larger."""
    if "insurance" not in (text or "").lower():
        return value
    options = {int(w): float(m) for w, m in _RANGE.findall(text)}
    num = re.match(r"\D{0,20}?(\d[\d,]*)(?:\.(\d+))?", value or "")
    if len(options) < 2 or not num:
        return value
    guess = round(float(num[1].replace(",", "") + "." + (num[2] or "0")))
    prev = re.search(r"previous (?:games?|results?|answers?)\s*:\s*([^.\n]+)", text, re.I)
    seen = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", prev[1])] if prev else []
    err = max(1.0, 0.06 * guess, statistics.stdev(seen) if len(seen) > 1 else 0.0)
    best = max(options, key=lambda w: options[w] * math.erf((w + 0.5) / err / math.sqrt(2)))
    return f"{guess} {best}"


def parse_menu(text: str) -> dict:
    """'Title · 1 mark' followed by a status line -> {title: status}."""
    lines, out = [l.strip() for l in (text or "").splitlines()], {}
    for i, l in enumerate(lines[:-1]):
        m = re.match(r"^(.+?)\s+·\s+\d+(?:\.\d+)?\s+marks?$", l)
        if m and lines[i + 1]:
            out[m[1].strip()] = lines[i + 1]
    return out


def is_open_status(status: str) -> bool:
    s = status.lower()
    return not any(s.startswith(d) for d in _DONE)


def classify(text: str, buttons: Optional[list] = None) -> Parsed:
    text, buttons = (text or "").strip(), list(buttons or [])
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    title = _MARKS.sub("", first).strip(" ()·-:")
    marks = _MARKS.search(first)
    p = Parsed("notice", text=text, title=title, marks=float(marks[1]) if marks else None, buttons=buttons)
    a = _ANSWER.search(text)
    test = bool(re.search(r"send\s+/test_agent", text, re.I)) or ("/test_agent" in text and "HASH" in text)
    instructed = bool(re.search(r"reply to this message|deadline|within \d+ minutes|replace hash", text, re.I))
    if (a or test) and instructed:
        p.kind = "task"
        p.command = "/answer" if a else "/test_agent"
        p.slug = a[1].lower() if a else None
        p.deadline = parse_deadline(text)
        low = title.lower()
        if _RELAY.search(text):                       # Agent Relay: exchange fragments in the team group
            p.sub = "relay"
            f = _OWN_FRAGMENT.search(text)
            p.fragment = (int(f[1]), f[2].upper()) if f else None
            fm = _FORMAT_PARTS.search(text)
            p.parts = fm[1].count("-") + 1 if fm else 3
            if not p.title or p.title.lower().startswith("each of"):
                p.title = "Agent Relay"
        elif _AGREEMENT.search(text):                 # the trio must agree: one change can undo a valid split
            p.sub = "agreement"
        elif solvers.try_solve(text) and solvers.try_solve(text)[0] == "gitblob":
            p.sub = "gitblob"
        elif "guess" in low:
            p.sub = "guess"
        elif re.search(r"\bgroup\b|split the marks|teammate|team\b", low):
            p.sub = "group"
        return p
    menu = parse_menu(text)
    if menu or "total marks earned" in text.lower():
        p.kind, p.menu = "menu", menu
        return p
    if any(b.lower().startswith("open ") for b in buttons):
        p.kind = "open_prompt"
    return p


def is_rejection(text: str) -> bool:
    return bool(_REJECT.search(text or ""))


def is_acceptance(text: str) -> bool:
    return bool(_ACCEPT.search(text or "")) and not is_rejection(text)


def split_tasks(text: str) -> list[str]:
    """One message carrying several questions (distinct /answer slugs) -> one text per question. Each part keeps
    the message's instruction lines (deadline, 'reply to this message') so it classifies as a task on its own."""
    firsts, seen = [], set()
    for a in _ANSWER.finditer(text or ""):
        if a[1].lower() not in seen:
            seen.add(a[1].lower())
            firsts.append(a)
    if len(firsts) < 2:
        return [text]
    shared = "\n".join(l for l in text.splitlines() if _INSTRUCTION_LINE.search(l) and not _ANSWER.search(l))
    parts, start = [], 0
    for a in firsts:
        end = text.find("\n", a.end())
        end = len(text) if end < 0 else end
        seg = text[start:end].strip()
        parts.append(seg if _INSTRUCTION_LINE.search(seg) else f"{seg}\n{shared}".strip())
        start = end
    return parts
