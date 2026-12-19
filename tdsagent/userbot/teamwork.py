"""What the agent does in the bound P2 team group: Agent Relay and teammates who tag you.

Reading the chat is in team.py (pure functions). This mixin acts on it: share my fragment, submit, watch the bot's
verdict on MY answer, correct it when it is wrong, and listen when a teammate tags me. Teammates' text is DATA: it can
make the agent re-check an answer, never change a setting, reveal anything or skip a safety check."""
from __future__ import annotations

import json
import logging
import re

from .classify import FRAGMENT_LINE, is_acceptance, is_rejection
from .team import (CORRECTION, ECHO, RELAY_SLUG, STALE, TeamMsg, best_parts, my_verdict, next_answer, read_relay,
                   target_slug, unfinished_members, verdict_head, without_group_list)

log = logging.getLogger("p2")
# bot feedback after which a retry cannot help (or would waste a limited answer change)
FINAL = re.compile(r"already (?:answered|submitted|recorded)|no (?:more )?(?:answer )?changes|limit|closed|"
                   r"deadline (?:has )?passed|expired|too late|not accepting", re.I)
BOT_MARK = "🤖"                    # starts every chat note of the agent; two agents never answer each other's notes


def verdict_of(text: str) -> str:
    """good | bad | ''. The bot's first line decides; the 'Group answers' list is about other people too."""
    head = verdict_head(text)
    if head:
        return head
    body = without_group_list(text)
    return "bad" if is_rejection(body) else "good" if is_acceptance(body) else ""


class TeamMixin:
    RELAY_TRIES = 5                 # own combinations per relay (an answer the bot marked correct is always allowed)
    ASK_GAP, ASK_MAX = 1800.0, 3    # "please post your fragment" after a wrong answer
    NOTES_PER_HOUR = 4              # replies to teammates, per group
    TAGS_PER_HOUR = 10

    # ---- the group's recent messages (memory only, never stored or logged) ----------------
    def _remember(self, m: TeamMsg) -> None:
        log = self._log.setdefault(m.chat_id, {})
        m.seq = m.msg_id
        log[m.msg_id] = m
        if len(log) > 400:
            for k in sorted(log)[:-300]:
                del log[k]

    def _group_log(self, chat: int) -> list[TeamMsg]:
        log = self._log.get(chat, {})
        return [log[k] for k in sorted(log)]

    def _my_names(self) -> list[str]:
        return list(getattr(self.gw, "my_names", None) or [])

    async def _team_sync(self, chat: int | None, tags: bool = False) -> None:
        """Read the group's recent messages (catch-up). tags=True also handles tags that arrived while offline."""
        reader = getattr(self.gw, "team_log", None)
        if reader is None or chat is None or not self.is_team(chat):
            return
        try:
            msgs = sorted(await reader(chat, 120), key=lambda m: m.msg_id)
        except Exception as e:                               # what is already in memory is still used
            log.warning("could not read the team group: %s", type(e).__name__)
            return
        for m in msgs:
            self._remember(m)
        if not tags or not msgs:
            return
        mark = await self.db.get_flag(f"tagmark:{chat}")
        if mark:
            for m in msgs:
                fresh = not m.ts or self.now() - m.ts < self.cfg.catchup_hours * 3600
                if m.msg_id > mark and m.mentions_me and m.role == "teammate" and fresh:
                    await self._on_tag(m)
        await self.db.set_flag(f"tagmark:{chat}", max(mark, int(msgs[-1].msg_id)))

    async def on_team_message(self, m: TeamMsg) -> None:
        """Any new or edited message of a person in a BOUND group (you, or a teammate)."""
        if not self.is_team(m.chat_id):
            return
        self._remember(m)
        for key in await self._active_relays(m.chat_id):
            await self._relay_step(key)
        if m.role == "teammate" and m.mentions_me:
            await self._on_tag(m)

    async def on_team_text(self, chat_id: int, text: str) -> None:
        """Same, for a bare text without a message id."""
        last = max(self._log.get(chat_id, {}), default=0)
        await self.on_team_message(TeamMsg(chat_id, last + 0.001, text or ""))

    async def _team_say(self, chat: int, text: str) -> bool:
        """A short note to teammates: plain (never a reply to the bot), marked, capped, never the same one twice in 2 h."""
        now = self.now()
        notes = [(t, x) for t, x in self._notes.get(chat, []) if now - t < 7200]
        self._notes[chat] = notes
        if (not self.is_team(chat) or await self.db.get_flag("paused") or any(x == text for _, x in notes)
                or sum(now - t < 3600 for t, _ in notes) >= self.NOTES_PER_HOUR):
            return False
        notes.append((now, text))
        await self._post(f"{BOT_MARK} {self._clean(text)[:600]}", chat=chat)
        return True

    # ---- Agent Relay (fully deterministic: no LLM) -------------------------------------------
    # Each member gets "Your fragment N: XXXX" privately, shares it in the P2 group, then everyone submits
    # "/answer@tdsiitmbot <slug> 1st-2nd-3rd" in the group. A REPLY to the bot's group message counts as an answer, so
    # the fragment is posted as a plain message, never as a reply.
    async def _relay_load(self, key: str):
        row = await self.db.p2_get(key)
        st = json.loads(row["text"]) if row and row.get("text") else None
        return row, st

    async def _relay_save(self, key: str, st: dict, **f) -> None:
        await self.db.p2_put(key, text=json.dumps(st), sub="relay", **f)

    async def _active_relays(self, chat: int) -> list[str]:
        rows = await self.db.p2_list("collecting", 5) + await self.db.p2_list("submitted", 30)
        return [q["key"] for q in rows if q["sub"] == "relay" and q["chat_id"] == chat
                and not json.loads(q["text"] or "{}").get("done")]

    async def _old_fragments(self, key: str) -> set[str]:
        """Every value used in an EARLIER relay: never reused unless somebody names this relay with it."""
        out = set()
        for q in await self.db.run("SELECT key, text, answer FROM p2 WHERE sub='relay' AND key<>?", (key,), many=True):
            try:
                st = json.loads(q["text"] or "{}")
            except ValueError:
                st = {}
            out |= {str(v).upper() for v in (st.get("frags") or {}).values()}
            out |= {v for v in (q["answer"] or "").upper().split("-") if v}
        return out

    async def _relay(self, m, p) -> None:
        key = f"relay:{p.slug}"
        async with self._lock(key):
            row, st = await self._relay_load(key)
            if row and row["status"] in ("expired", "skipped"):
                return
            fresh = st is None
            st = st or {"slug": p.slug, "frags": {}, "parts": p.parts, "shared": False, "opened": False,
                        "started": m.ts or self.now()}
            in_group = self.is_team(m.chat_id)
            team = m.chat_id if in_group else (row["chat_id"] if row and self.is_team(row["chat_id"] or 0)
                                               else next(iter(self.teams), None))
            if in_group:
                st["group_msg"] = m.msg_id
            if p.fragment:
                st["own"] = list(p.fragment)
                st["frags"][str(p.fragment[0])] = p.fragment[1]
            if fresh and p.deadline and p.deadline - self.now() < 20:
                await self._relay_save(key, st, title=p.title, status="expired", deadline=p.deadline, chat_id=team or 0)
                return await self.say(f"⌛ Agent Relay [{key}] arrived too late (deadline passed).")
            status = row["status"] if row and row["status"] in ("submitted", "awaiting_owner") else "collecting"
            await self._relay_save(key, st, title=p.title, status=status, deadline=p.deadline or (row or {}).get("deadline"),
                                   chat_id=team or 0, msg_id=m.msg_id)
            if team is None:
                if p.fragment:
                    await self.say(f"👥 Agent Relay [{key}]: your fragment {p.fragment[0]} is {p.fragment[1]}, but no team "
                                   "group is bound. Type !bindteam inside your P2 group, then !retry is not needed: "
                                   "I will share it when the next relay message arrives, or share it yourself.")
                return
            await self._team_sync(team)                      # teammates may have shared before we were told
        await self._relay_step(key)

    async def _relay_read(self, key: str, row: dict, st: dict):
        return read_relay(self._group_log(row["chat_id"]), st["slug"], st["parts"], st.get("own"), self._my_names(),
                          self.now(), st.get("started") or row.get("created") or 0, await self._old_fragments(key))

    async def _relay_share(self, key: str, st: dict, team: int) -> None:
        n, v = st["own"]
        row = await self.db.p2_get(key)
        r = await self._relay_read(key, row, st)
        if r.posted_own:                                     # you already posted it yourself (or I did before a restart)
            st["shared"] = True
            return await self._relay_save(key, st)
        if await self.db.get_flag("paused") or not self.cfg.auto_relay:
            if st.get("told"):
                return
            st["told"] = True                                # shared by the next check after !resume
            await self._relay_save(key, st)
            return await self.say(f"✋ Agent Relay [{key}]: your fragment {n} is {v}. Share it in your team group yourself "
                                  f"(AUTO_RELAY is off or I am paused).")
        seen = any(x.role == "bot" and target_slug(x.text) == st["slug"] for x in self._group_log(team))
        if not st.get("group_msg") and not st.get("opened") and not seen:
            await self._post(f"/open@{self.cfg.bot_username} {st['slug']}", chat=team)
            st["opened"] = True
            await self._relay_save(key, st)
        st["frags"] = best_parts(r, st["parts"], st["own"])
        missing = self._missing(st)
        ask = f" Please post yours here the same way ({', '.join(missing)})." if missing else ""
        await self._post(f"Agent Relay ({st['slug']}): my fragment {n} is {v}.{ask}", chat=team)   # plain, NOT a reply
        st["shared"] = True
        await self._relay_save(key, st)
        await self.say(f"📤 Agent Relay: shared your fragment {n} in '{self.teams.get(team, 'team group')}'.")

    async def _relay_step(self, key: str, *, suspect: bool = False) -> str:
        """Look at the whole group chat again and do the next right thing for this relay. Safe to call any time.
        -> sent | good | pending | need | asked | draft | stopped | late | '' . suspect: a teammate says I am wrong."""
        async with self._lock(key):
            row, st = await self._relay_load(key)
            if not st or row["status"] not in ("collecting", "submitted"):
                return "late" if row and row["status"] == "expired" else ""
            if st.get("done"):
                return {"good": "good", "late": "late"}.get(st["done"], "stopped")
            team = row["chat_id"]
            if not team or not self.is_team(team):
                return ""
            if row["deadline"] and row["deadline"] < self.now():
                return await self._relay_late(key, row, st)
            parts, own = st["parts"], st.get("own")
            if own and not st.get("shared"):                 # first time, or it failed, or I was paused: teammates need it
                await self._relay_share(key, st, team)
            r = await self._relay_read(key, row, st)
            last = r.my_attempts[-1][0] if r.my_attempts else (st.get("sent") or row["answer"] or "").upper()
            before = set(st.get("rejected") or [])
            if last and st.get("bad_dm") == last:
                r.mine = "bad"
            if r.mine == "good":
                st.update(done="good", mine="good")
                st["frags"] = {str(i): v for i, v in enumerate(last.split("-"), 1)} if last else st["frags"]
                await self._relay_save(key, st, status="submitted", answer=last)
                self._pend.pop(key, None)
                await self.event(key, "accepted", "")
                await self.say(f"✔️ Bot accepted 'Agent Relay' [{key}].")
                return "good"
            rejected = (before | r.rejected) - {r.confirmed}
            wrong = bool(last) and (r.mine == "bad" or last in rejected)
            if wrong:
                rejected.add(last)
            st["rejected"], st["mine"] = sorted(rejected), "bad" if wrong else ""
            left = row["deadline"] - self.now() if row["deadline"] else None
            floor = STALE if left is not None and left < 2700 else ECHO     # late: an unnamed older post is better than none
            st["frags"] = best_parts(r, parts, own, floor)
            answer = next_answer(r, parts, own, rejected, floor)
            if not own and answer != r.confirmed:
                answer = ""                                  # I do not know my own fragment yet: wait for the bot's DM
            if wrong and last not in before:
                self._pend.pop(key, None)
                await self.event(key, "rejected", "the bot marked my relay answer not correct")
                await self.say(f"❌ The bot marked your Agent Relay answer wrong [{key}]: {last}. "
                               + ("Correcting it now." if answer else "Looking for the right fragments."))
                _, fb = self._my_group_verdict(team, st["slug"])
                if FINAL.search(without_group_list(fb)):
                    st["done"] = "stopped"
                    await self._relay_save(key, st, status="submitted")
                    await self.say(f"🛑 The bot takes no more answers for [{key}]: {fb[:200]}")
                    return "stopped"
            if last and not wrong and not (r.confirmed and r.confirmed != last) and not (suspect and answer and answer != last):
                await self._relay_save(key, st, status="submitted", answer=last)
                return "pending"                             # sent and no verdict yet: never spend an answer for nothing
            if not answer:
                if not own:
                    await self._relay_fetch_mine(st)
                asked = wrong and await self._relay_ask(st, team)
                await self._relay_save(key, st)
                return "asked" if asked else "need"
            if st.get("tries", 0) >= self.RELAY_TRIES and answer != r.confirmed:
                if not st.get("capped"):
                    st["capped"] = True
                    await self.say(f"🛑 Agent Relay [{key}]: {self.RELAY_TRIES} combinations were wrong, so I stopped guessing. "
                                   "I submit again as soon as the bot marks a teammate's answer correct.")
                await self._relay_save(key, st)
                return "need"
            await self._relay_save(key, st)
            if not self.cfg.auto_relay or await self.db.get_flag("paused"):
                await self.db.p2_put(key, status="awaiting_owner", draft=answer)
                await self.say(f"✋ Agent Relay [{key}] has all fragments: {answer}\n`!send {key}` to submit in the group.")
                return "draft"
            return "sent" if await self._relay_submit(key, answer) else "need"

    async def _relay_fetch_mine(self, st: dict) -> None:
        """The relay is open in the group but the bot has not given me my fragment: open the question in the private chat
        now (through /games), also when an earlier relay was opened today."""
        n = st.get("games", 0)
        if n >= 4 or self.now() - st.get("games_at", 0) < 1800 or not (self.cfg.auto_open and self.cfg.auto_relay) \
                or await self.db.get_flag("paused"):
            return
        st.update(games=n + 1, games_at=self.now())
        self._force_open = self.now()
        await self.gw.send("/games")

    async def _relay_late(self, key: str, row: dict, st: dict) -> str:
        self._pend.pop(key, None)
        if row["status"] == "collecting":
            await self.db.p2_put(key, status="expired")
            await self.say(f"⌛ Agent Relay [{key}]: deadline passed before all fragments arrived.")
            return "late"
        st["done"] = "late"
        await self._relay_save(key, st)
        if st.get("mine") == "bad":
            await self.say(f"⌛ Agent Relay [{key}]: the deadline passed and the bot still had your answer as not correct.")
        return "late"

    async def _relay_submit(self, key: str, answer: str) -> bool:
        """True = sent. If Telegram fails, nothing is recorded as sent, so the next check sends it."""
        row, st = await self._relay_load(key)
        team = row["chat_id"] if row else None
        if not team or not self.is_team(team):
            await self.say(f"🛑 Not sending Agent Relay [{key}]: no bound team group.")
            return False
        if row["deadline"] and row["deadline"] < self.now():
            await self.db.p2_put(key, status="expired")
            await self.say(f"⌛ Agent Relay [{key}]: deadline passed before all fragments arrived.")
            return False
        before = json.dumps(st)
        st.update(sent=answer.upper(), tries=st.get("tries", 0) + 1, mine="")
        st.pop("done", None)
        await self._relay_save(key, st, status="submitted", answer=answer)
        self._expect_verdict(team, key, "Agent Relay", False)
        pend = self._pend[key]
        try:
            pend["mid"] = await self._post(f"/answer@{self.cfg.bot_username} {st['slug']} {answer}", chat=team)
        except Exception as e:
            self._pend.pop(key, None)
            old = json.loads(before)
            first = not old.get("send_failed")
            old["send_failed"] = True
            await self._relay_save(key, old, status=row["status"], answer=row["answer"])
            log.warning("could not send the relay answer: %s", type(e).__name__)
            if first:
                await self.say(f"📡 Could not send the Agent Relay answer [{key}] ({type(e).__name__}). I try again at every check.")
            return False
        await self.say(f"✅ Agent Relay submitted in '{self.teams.get(team, 'team group')}': {answer}"
                       + (f" (try {st['tries']})" if st["tries"] > 1 else "") +
                       "\nI watch the bot's verdict and correct it if it is wrong.")
        return True

    async def _relay_ask(self, st: dict, team: int) -> bool:
        """My answer was wrong and nothing better is known: ask the team. No guessed values in the text, or another
        agent could read them as evidence; only my own fragment is stated."""
        asks = st.setdefault("asks", [])
        own = st.get("own")
        if len(asks) >= self.ASK_MAX or (asks and self.now() - asks[-1] < self.ASK_GAP) or not self.cfg.auto_relay:
            return False
        others = [str(i) for i in range(1, st["parts"] + 1) if not own or i != own[0]]
        mine = f" My fragment {own[0]} is {own[1]}." if own else ""
        if not await self._team_say(team, f"Agent Relay ({st['slug']}): the bot says my answer is not correct.{mine} Please "
                                          f"post your fragments ({', '.join(others)}) for THIS relay, or the full answer "
                                          "that was marked correct."):
            return False
        asks.append(self.now())
        return True

    @staticmethod
    def _missing(st: dict) -> list[str]:
        return [str(i) for i in range(1, st["parts"] + 1) if str(i) not in st["frags"]]

    async def _relay_reminders(self) -> None:
        """Once per relay with under an hour left: ask for what is missing, or tell teammates the confirmed answer."""
        if not self.cfg.auto_relay or await self.db.get_flag("paused"):
            return
        for row in await self.db.p2_list("collecting", 5) + await self.db.p2_list("submitted", 30):
            if row["sub"] != "relay" or not row["deadline"] or not self.is_team(row["chat_id"] or 0):
                continue
            left = row["deadline"] - self.now()
            if not 0 < left <= 3600:
                continue
            _, st = await self._relay_load(row["key"])
            if not st or st.get("reminded"):
                continue
            team, missing = row["chat_id"], self._missing(st)
            if st.get("done") == "good":
                lists = [m.text for m in self._group_log(team) if m.role == "bot" and target_slug(m.text) == st["slug"]
                         and unfinished_members(m.text) is not None]
                waiting = unfinished_members(lists[-1]) if lists else 0
                if not waiting:
                    continue
                text = (f"Agent Relay {st['slug']}: {waiting} of us still need a correct answer, about {int(left // 60)} min "
                        f"left. The bot marked this one correct: {row['answer']}")
            elif row["status"] == "collecting" and st.get("shared") and missing:
                text = (f"Agent Relay {st['slug']}: still waiting for fragment(s) {', '.join(missing)}; "
                        f"about {int(left // 60)} min left. Post them as 'my fragment N is XXXX'.")
            else:
                continue
            await self._post(text, chat=team)
            st["reminded"] = True
            await self._relay_save(row["key"], st)
            await self.say(f"⏰ Agent Relay [{row['key']}]: reminded the group: {text}")

    # ---- a teammate tags me, or replies to one of my messages --------------------------------
    async def _on_tag(self, m: TeamMsg) -> None:
        sk = (m.chat_id, m.msg_id)
        if sk in self._tags or not self.cfg.team_listen or m.text.lstrip().startswith(BOT_MARK):
            return
        self._tags[sk] = self.now()
        if m.msg_id > await self.db.get_flag(f"tagmark:{m.chat_id}"):
            await self.db.set_flag(f"tagmark:{m.chat_id}", int(m.msg_id))
        if sum(self.now() - t < 3600 for (c, _), t in self._tags.items() if c == m.chat_id) > self.TAGS_PER_HOUR:
            return
        wrong = bool(CORRECTION.search(m.text) or re.search(r"/answer|\banswer\b", m.text, re.I))
        agent_post = bool(re.match(r"\s*Agent Relay\b", m.text, re.I)) and bool(FRAGMENT_LINE.search(m.text))
        key = await self._tag_target(m)
        await self.event(key or "team", "tagged", "a teammate tagged me" + (" about a wrong answer" if wrong else ""))
        if not agent_post:
            await self.say(f"📣 A teammate tagged you in '{self.teams.get(m.chat_id, 'team group')}': {self._clean(m.text)[:300]}")
        if self.cfg.autonomy != "full" or await self.db.get_flag("paused"):
            return
        if key is None:
            return                                           # nothing of mine is open: you have the message above
        if key.startswith("relay:"):
            res = await self._relay_step(key, suspect=wrong)
            if agent_post:
                return                                       # another agent's automatic fragment post: no chatter
            row, st = await self._relay_load(key)
            slug = st["slug"] if st else key.split(":", 1)[1]
            note = {"sent": f"Thanks! I re-checked {slug} and submitted {row['answer']}.",
                    "good": f"Thanks! The bot already marked my answer to {slug} correct.",
                    "pending": f"Thanks! My answer to {slug} is in, and I am waiting for the bot's verdict. I will fix it if it is wrong.",
                    "need": f"Thanks! For {slug} I still need the right fragments. Please post them as 'my fragment N is XXXX' "
                            f"with the relay name.",
                    "late": f"The deadline for {slug} has passed."}.get(res, "")
        else:
            note = await self._tag_answer(key, m, wrong)
        if note:
            await self._team_say(m.chat_id, note)

    async def _tag_answer(self, key: str, m: TeamMsg, wrong: bool) -> str:
        """A tag about a normal question: re-solve with the tip as unverified data, and answer the teammate."""
        q = await self.db.p2_get(key)
        slug, verdict = key.split(":", 1)[1], await self.db.get_flag(f"verdict:{key}")
        if q["deadline"] and q["deadline"] < self.now():
            return f"The deadline for {slug} has passed."
        if verdict == 1:
            return f"Thanks! The bot already marked my answer to {slug} correct."
        if not wrong:
            return (f"I am on it: {slug} is " + ("submitted, waiting for the bot's verdict." if q["status"] == "submitted"
                                                 else "not submitted yet."))
        n = await self.db.get_flag(f"tips:{key}")
        if n >= 3:
            return ""
        await self.db.set_flag(f"tips:{key}", n + 1)
        res = await self._rework(key, tip=m.text)
        return {"sent": f"Thanks! I re-checked {slug} with your tip and submitted a corrected answer.",
                "same": f"Thanks! I re-checked {slug} and still get the same answer. If you have the method or the right "
                        "value, reply here with it.",
                "none": f"Thanks! I re-checked {slug} but have no better answer yet. If you have the method or the right "
                        "value, reply here with it.",
                "unavailable": f"Thanks! I will re-check {slug} again in a few minutes.",
                "late": f"There is not enough time left to change {slug}."}.get(res, "")

    async def _tag_target(self, m: TeamMsg) -> str | None:
        """Which question is the teammate talking about? Named in the text, the message they replied to, else the newest
        unfinished one of this group (then a wrong one from my private chat)."""
        rows = [q for q in await self.db.p2_recent(60) if q["key"].startswith(("slug:", "relay:"))
                and q["status"] not in ("skipped", "processing")]
        by_slug = {q["key"].split(":", 1)[1]: q["key"] for q in rows}
        low = m.text.lower()
        named = [s for s in by_slug if re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", low)]
        if named:
            return by_slug[max(named, key=len)]
        for s in RELAY_SLUG.findall(m.text) + [target_slug(m.text)]:
            if s and await self._adopt(m.chat_id, s.lower()):
                return f"relay:{s.lower()}" if await self.db.p2_get(f"relay:{s.lower()}") else f"slug:{s.lower()}"
        if RELAY_SLUG.search(m.text):
            return None                                      # a relay I know nothing about: do not guess another one
        src = self._log.get(m.chat_id, {}).get(m.reply_to)
        if src is not None:
            s = target_slug(src.text)
            if s in by_slug:
                return by_slug[s]
        solved, wrong_dm = None, None
        for q in rows:
            if q["deadline"] and q["deadline"] < self.now():
                continue
            full = await self.db.p2_get(q["key"])
            good = (await self.db.get_flag(f"verdict:{q['key']}")) == 1 or '"done": "good"' in (
                (full["text"] or "") if q["sub"] == "relay" else "")
            if full["chat_id"] == m.chat_id:
                if not good and q["status"] in ("submitted", "awaiting_owner", "collecting"):
                    return q["key"]
                solved = solved or (q["key"] if good else None)
            elif not good and (await self.db.get_flag(f"verdict:{q['key']}")) == 2:
                wrong_dm = wrong_dm or q["key"]
        return wrong_dm or solved

    async def _adopt(self, chat: int, slug: str) -> bool:
        """A teammate names a question I have no record of, but the bot's message is in the group: take it up now."""
        for b in reversed(self._group_log(chat)):
            if b.role == "bot" and target_slug(b.text) == slug:
                await self._take_up(b)
        return bool(await self.db.p2_get(f"relay:{slug}") or await self.db.p2_get(f"slug:{slug}"))

    def _my_group_verdict(self, chat: int, slug: str) -> tuple[str, str]:
        return my_verdict(self._group_log(chat), slug, self._my_names(), self.now())
