"""Reading the P2 team group: who answered what, what the bot said about it, and which relay a fragment belongs to.

Pure functions over a list of messages (no Telegram, no database, no AI), so every rule can be tested on a real
transcript. Written after a live failure: the agent mixed fragments of an OLDER relay into the current one, then
ignored the bot's "Incorrect ... Retry" and the teammates who had already posted the right answer."""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

from .classify import FRAGMENT_LINE

RELAY_SLUG = re.compile(r"\brelay-[0-9a-z]{4,40}\b", re.I)
_SUBMIT_TO = re.compile(r"\bsubmit to\s+([a-z0-9][a-z0-9-]{3,60}[a-z0-9])", re.I)
_PAIR = re.compile(r"(?<![\w.-])([1-9])\s*[=:]\s*([0-9A-Fa-f]{6,40})\b")                 # "1=AAAA, 2=BBBB"
_OLD = re.compile(r"\b([0-9A-Fa-f]{6,40})\b\W{0,3}(?:was|is|are|belongs?|came)\b[^.;,\n]{0,25}?"
                  r"\b(?:old|older|previous|earlier|another|different|wrong|incorrect)\b", re.I)
_BAD_HEAD = re.compile(r"^\W*(?:incorrect|wrong|not (?:correct|accepted|valid)|rejected|invalid)\b", re.I)
_GOOD_HEAD = re.compile(r"^\W*(?:correct|accepted|passed|well done)\b", re.I)
_LIST_HEAD = re.compile(r"^\s*group answers\s*:", re.I | re.M)
# a teammate says something is wrong, or gives a tip / asks for a new answer
CORRECTION = re.compile(r"\b(?:wrong|incorrect|not (?:correct|right)|mistake|fix|change|correct (?:it|your|the|answer|one)|"
                        r"should be|re-?submit|re-?check|check (?:it|your|again|the)|try|retry|hint|tip|use|instead|"
                        r"(?:right|correct) answer|recalculate|redo|again|please (?:reply|submit|send|answer))\b|❌", re.I)

CONFIRMED, GOOD, ECHO, STALE = 3.0, 2.0, 1.5, 1.0


@dataclass
class TeamMsg:
    chat_id: int
    msg_id: int
    text: str
    role: str = "teammate"          # me | bot | teammate
    ts: float = 0.0
    reply_to: int | None = None
    mentions_me: bool = False       # tagged, or a reply to one of my messages
    seq: int = 0                    # order of arrival (breaks ties inside one second)


@dataclass
class Attempt:
    msg: TeamMsg
    value: str
    verdict: str = ""               # "" | good | bad
    feedback: str = ""


@dataclass
class Relay:
    candidates: dict = field(default_factory=dict)      # part number -> {value: (score, ts, seq)}
    confirmed: str = ""                                 # a full answer the bot marked correct for a teammate
    rejected: set = field(default_factory=set)
    mine: str = ""                                      # "" | good | bad
    my_attempts: list = field(default_factory=list)
    posted_own: bool = False


def verdict_head(text: str) -> str:
    """The verdict on the message's FIRST line only. The 'Group answers' list below it talks about other people."""
    first = next((x for x in (text or "").splitlines() if x.strip()), "")
    return "bad" if _BAD_HEAD.search(first) else "good" if _GOOD_HEAD.search(first) else ""


def without_group_list(text: str) -> str:
    m = _LIST_HEAD.search(text or "")
    return (text or "")[:m.start()] if m else (text or "")


def target_slug(text: str) -> str:
    """The question a group message of the bot is about: 'Reply to this message to submit to <slug>.'"""
    m = _SUBMIT_TO.search(text or "") or re.search(r"/answer(?:@\w+)?\s+([a-z0-9][a-z0-9-]{3,60})\b", text or "", re.I)
    return m[1].lower() if m else ""


def _flat(name: str) -> str:
    return re.sub(r"\W|_", "", name or "").lower()


def my_status(text: str, names) -> str:
    """'Your Name: Submitted, not correct' -> bad, '...: Correct' -> good, anything else -> ''."""
    m = _LIST_HEAD.search(text or "")
    if not m:
        return ""
    mine = {_flat(n) for n in names if _flat(n)}
    for line in text[m.end():].splitlines():
        name, sep, status = line.rpartition(":")
        if sep and _flat(name) in mine:
            s = status.strip().lower()
            return "bad" if re.search(r"not correct|incorrect|wrong", s) else "good" if s.startswith("correct") else ""
    return ""


def unfinished_members(text: str) -> int | None:
    """How many people in the bot's 'Group answers' list do not have a correct answer yet (None: no list)."""
    m = _LIST_HEAD.search(text or "")
    if not m:
        return None
    status = [x.rpartition(":")[2].strip().lower() for x in text[m.end():].strip().split("\n\n")[0].splitlines() if ":" in x]
    return sum(not s.startswith("correct") for s in status if re.match(r"correct|submitted|no answer|not ", s))


def attempts(msgs: list[TeamMsg], slug: str) -> list[Attempt]:
    """Every answer sent to `slug` in the group, matched with the bot's verdict on it: by the reply link when the bot
    replied, otherwise in order (the bot answers one by one). An answer is '/answer <slug> X' or a reply to the bot."""
    bot_about = {m.msg_id: target_slug(m.text) for m in msgs if m.role == "bot"}
    cmd = re.compile(r"^\s*/answer(?:@\w+)?\s+" + re.escape(slug) + r"\s+(.+)", re.I)
    out, waiting = [], []
    for m in msgs:
        if m.role != "bot":
            c = cmd.search(m.text or "")
            if c or (m.reply_to in bot_about and bot_about[m.reply_to] == slug and not m.text.lstrip().startswith("/")):
                a = Attempt(m, (c[1] if c else m.text).strip())
                out.append(a)
                waiting.append(a)
            continue
        v = verdict_head(m.text)
        if not v or target_slug(m.text) not in ("", slug):
            continue
        hit = next((a for a in waiting if m.reply_to and a.msg.msg_id == m.reply_to), None)
        if hit is None and target_slug(m.text) == slug and (not m.reply_to or m.reply_to in bot_about):
            waiting = [a for a in waiting if not (m.ts and a.msg.ts and m.ts - a.msg.ts > 600)]
            hit = waiting[0] if waiting else None
        if hit:
            hit.verdict, hit.feedback = v, m.text
            waiting.remove(hit)
    return out


def my_verdict(msgs: list[TeamMsg], slug: str, names, now: float) -> tuple[str, str]:
    """-> (good | bad | '', bot text) for MY latest answer to slug."""
    mine = [a for a in attempts(msgs, slug) if a.msg.role == "me"]
    last = mine[-1] if mine else None
    about = [m for m in msgs if m.role == "bot" and target_slug(m.text) == slug and my_status(m.text, names)]
    if about and my_status(about[-1].text, names) == "good":
        return "good", about[-1].text
    if last is None:
        return "", ""
    if last.verdict:
        return last.verdict, last.feedback
    # no verdict linked to it: trust my line in the list, but give the bot 30 s (the list may still show the old answer)
    if about and (about[-1].ts, about[-1].seq) > (last.msg.ts, last.msg.seq) and now - last.msg.ts >= 30:
        return my_status(about[-1].text, names), about[-1].text
    return "", ""


def full_answer(text: str, parts: int, width: int | None) -> list[str]:
    w = f"{{{width}}}" if width else "{6,40}"
    m = re.search(rf"(?<![\w-])([0-9A-Za-z]{w}(?:-[0-9A-Za-z]{w}){{{parts - 1}}})(?![\w-])", RELAY_SLUG.sub(" ", text or ""))
    return m[1].upper().split("-") if m else []


def read_relay(msgs: list[TeamMsg], slug: str, parts: int, own, names, now: float, started: float,
               old_values=frozenset()) -> Relay:
    """Everything the group says about ONE relay. A fragment line counts for this relay only if it names this relay, or
    comes after the last relay mentioned was this one. Lines that belong to another relay are ignored."""
    r = Relay()
    width = len(own[1]) if own else None
    excluded: set[str] = set()

    def add(n: int, v: str, score: float, m: TeamMsg) -> None:
        v = v.upper()
        if not 1 <= n <= parts or (width and len(v) != width) or (own and (n == own[0] or v == own[1])):
            return                                        # out of range, wrong size, or my own part
        cur = r.candidates.setdefault(n, {}).get(v)
        if cur is None or (score, m.ts, m.seq) > cur:
            r.candidates[n][v] = (score, m.ts, m.seq)

    def whole(values: list[str], score: float, m: TeamMsg) -> bool:
        if len(values) != parts or (own and values[own[0] - 1] != own[1]):
            return False                                  # my own fragment must sit in my place, or it is not this relay
        for i, v in enumerate(values, 1):
            add(i, v, score, m)
        return True

    current = None
    for m in msgs:
        slugs = [s.lower() for s in RELAY_SLUG.findall(m.text or "")]
        if slugs:
            current = slug if slug in slugs else slugs[-1]
        if m.role == "bot":
            continue
        if own and m.role == "me" and own[1] in (m.text or "").upper() and FRAGMENT_LINE.search(m.text):
            r.posted_own = True
        if current not in (slug, None):
            continue                                      # this talk is about another relay
        score = GOOD if current == slug or not m.ts or m.ts >= started else STALE
        excluded |= {v.upper() for v in _OLD.findall(m.text or "")}
        command = m.text.lstrip().startswith("/")
        if not command and m.role == "teammate":          # what I posted myself only repeats others: not evidence
            for n, v in FRAGMENT_LINE.findall(m.text) + _PAIR.findall(m.text):
                if v.upper() in old_values and slug not in slugs:
                    continue                              # the same value was used in an earlier relay
                add(int(n), v, score, m)
        if m.role == "teammate":                          # my own (maybe wrong) answer is never evidence
            whole(full_answer(m.text, parts, width), ECHO if command else score, m)

    for a in attempts(msgs, slug):
        values = full_answer(a.value, parts, width)
        joined = "-".join(values)
        if a.msg.role == "me" and joined:
            r.my_attempts.append((joined, a.msg.ts))
        if a.verdict == "bad" and joined:
            r.rejected.add(joined)
        if a.verdict == "good" and whole(values, CONFIRMED, a.msg):
            r.confirmed = joined
    r.mine, _ = my_verdict(msgs, slug, names, now)
    if r.mine == "bad" and r.my_attempts:
        r.rejected.add(r.my_attempts[-1][0])
    r.rejected.discard(r.confirmed)
    keep = set(r.confirmed.split("-"))
    for n in r.candidates:
        r.candidates[n] = {v: c for v, c in r.candidates[n].items() if v not in excluded or v in keep}
    return r


def best_parts(r: Relay, parts: int, own, floor: float = ECHO) -> dict[str, str]:
    """The most likely value per part number (what the agent 'has' so far)."""
    out = {str(own[0]): own[1]} if own else {}
    for n, vals in r.candidates.items():
        ok = [(c, v) for v, c in vals.items() if c[0] >= floor]
        if ok and 1 <= n <= parts:
            out[str(n)] = max(ok)[1]
    return out


def next_answer(r: Relay, parts: int, own, rejected, floor: float = ECHO) -> str:
    """The best complete answer that the bot has not already rejected. '' if there is none."""
    if r.confirmed:
        return r.confirmed
    pools = []
    for n in range(1, parts + 1):
        if own and n == own[0]:
            pools.append([((CONFIRMED, 0.0, 0), own[1])])
            continue
        vals = sorted(((c, v) for v, c in r.candidates.get(n, {}).items() if c[0] >= floor), reverse=True)[:4]
        if not vals:
            return ""
        pools.append(vals)
    best, best_rank = "", None
    for combo in itertools.product(*pools):
        values = [v for _, v in combo]
        joined = "-".join(values)
        if joined in rejected or len(set(values)) != parts:
            continue
        rank = (min(c[0] for c, _ in combo), sum(c[0] for c, _ in combo), sum(c[1] for c, _ in combo),
                sum(c[2] for c, _ in combo))
        if best_rank is None or rank > best_rank:
            best, best_rank = joined, rank
    return best
