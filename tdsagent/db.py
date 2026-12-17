"""SQLite (WAL) storage. Small, zero-ops, works on any host with a disk.
For stateless hosts (Cloud Run) mount a volume or point DB_PATH at a bucket mount."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
import time
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  tg_id INTEGER PRIMARY KEY, username TEXT, name TEXT, email TEXT UNIQUE,
  status TEXT NOT NULL DEFAULT 'new',      -- new|need_name|pending|active|rejected|blocked
  token_enc TEXT, daily_limit INTEGER, created REAL, approved_by INTEGER, approved_at REAL,
  lang TEXT DEFAULT 'en');
CREATE TABLE IF NOT EXISTS usage(tg_id INTEGER, day TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(tg_id, day));
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tg_id INTEGER, question TEXT, answer TEXT,
  status TEXT, method TEXT, model TEXT, steps INTEGER, ms INTEGER, created REAL);
CREATE TABLE IF NOT EXISTS audit(ts REAL, actor INTEGER, event TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS lessons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tg_id INTEGER, task_id INTEGER, question TEXT, code TEXT,
  ok INTEGER DEFAULT 1, created REAL, uses INTEGER DEFAULT 0, wins INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS history(chat_id INTEGER PRIMARY KEY, data TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS p2(
  key TEXT PRIMARY KEY, chat_id INTEGER, msg_id INTEGER, title TEXT, sub TEXT, status TEXT,
  answer TEXT, draft TEXT, text TEXT, attempts INTEGER DEFAULT 0, deadline REAL, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS gh_repos(full_name TEXT PRIMARY KEY, created REAL);
CREATE TABLE IF NOT EXISTS offsets(k TEXT PRIMARY KEY, v INTEGER);
CREATE TABLE IF NOT EXISTS team_chats(chat_id INTEGER PRIMARY KEY, title TEXT, created REAL);
CREATE TABLE IF NOT EXISTS p2_events(ts REAL, key TEXT, kind TEXT, detail TEXT);
"""


def _rerank(rows, k: int) -> list[dict]:
    """Relevance order blended with measured utility: smoothed win-rate (Laplace) breaks ties and demotes proven duds."""
    scored = []
    for rank, r in enumerate(rows or []):
        r = dict(r)
        util = (r.get("wins", 0) + 1) / (r.get("uses", 0) + 2)
        scored.append((util - 0.04 * rank, r))
    return [r for _, r in sorted(scored, key=lambda t: -t[0])[:k]]


class DB:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._c.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._c.execute("PRAGMA journal_mode=WAL")
            self._c.execute("PRAGMA busy_timeout=5000")
            self._c.executescript(SCHEMA)
            for col in ("uses", "wins"):           # migrate databases created before utility tracking
                try:
                    self._c.execute(f"ALTER TABLE lessons ADD COLUMN {col} INTEGER DEFAULT 0")
                except sqlite3.OperationalError:
                    pass
            try:
                self._c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS lessons_fts USING fts5(question, content='lessons', content_rowid='id')")
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False        # SQLite built without FTS5: fall back to LIKE search

    # sync core
    def _run(self, sql: str, args: tuple = (), one=False, many=False):
        with self._lock:
            cur = self._c.execute(sql, args)
            if one:
                r = cur.fetchone()
                return dict(r) if r else None
            if many:
                return [dict(r) for r in cur.fetchall()]
            return cur.lastrowid

    async def run(self, sql, args=(), one=False, many=False):
        return await asyncio.to_thread(self._run, sql, tuple(args), one, many)

    # users
    async def get_user(self, tg_id: int) -> Optional[dict]:
        return await self.run("SELECT * FROM users WHERE tg_id=?", (tg_id,), one=True)

    async def upsert_user(self, tg_id: int, username: str = "", **fields: Any) -> dict:
        u = await self.get_user(tg_id)
        if not u:
            await self.run("INSERT INTO users(tg_id,username,status,created) VALUES(?,?,?,?)",
                           (tg_id, username or "", "new", time.time()))
        if fields or username:
            fields = dict(fields)
            if username:
                fields["username"] = username
            cols = ", ".join(f"{k}=?" for k in fields)
            await self.run(f"UPDATE users SET {cols} WHERE tg_id=?", (*fields.values(), tg_id))
        return await self.get_user(tg_id)

    async def email_owner(self, email: str) -> Optional[int]:
        r = await self.run("SELECT tg_id FROM users WHERE email=?", (email,), one=True)
        return r["tg_id"] if r else None

    async def users_by_status(self, status: str) -> list[dict]:
        return await self.run("SELECT * FROM users WHERE status=? ORDER BY created", (status,), many=True)

    # usage
    @staticmethod
    def today() -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())

    async def used_today(self, tg_id: int) -> int:
        r = await self.run("SELECT n FROM usage WHERE tg_id=? AND day=?", (tg_id, self.today()), one=True)
        return r["n"] if r else 0

    async def bump_usage(self, tg_id: int) -> int:
        await self.run("INSERT INTO usage(tg_id,day,n) VALUES(?,?,1) "
                       "ON CONFLICT(tg_id,day) DO UPDATE SET n=n+1", (tg_id, self.today()))
        return await self.used_today(tg_id)

    async def refund_usage(self, tg_id: int) -> None:
        await self.run("UPDATE usage SET n=MAX(0,n-1) WHERE tg_id=? AND day=?", (tg_id, self.today()))

    # tasks / audit
    async def add_task(self, tg_id: int, question: str) -> int:
        return await self.run("INSERT INTO tasks(tg_id,question,status,created) VALUES(?,?,?,?)",
                              (tg_id, question[:8000], "running", time.time()))

    async def finish_task(self, task_id: int, **f: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in f)
        await self.run(f"UPDATE tasks SET {cols} WHERE id=?", (*f.values(), task_id))

    async def recent_tasks(self, tg_id: int, n: int = 5) -> list[dict]:
        return await self.run("SELECT * FROM tasks WHERE tg_id=? ORDER BY id DESC LIMIT ?", (tg_id, n), many=True)

    async def audit(self, actor: int, event: str, detail: str = "") -> None:
        await self.run("INSERT INTO audit VALUES(?,?,?,?)", (time.time(), actor, event, detail[:500]))

    async def stats(self) -> dict:
        r = {}
        for st in ("new", "need_name", "pending", "active", "rejected", "blocked"):
            r[f"users_{st}"] = (await self.run("SELECT COUNT(*) c FROM users WHERE status=?", (st,), one=True))["c"]
        r["tasks_total"] = (await self.run("SELECT COUNT(*) c FROM tasks", one=True))["c"]
        r["tasks_today"] = (await self.run("SELECT COUNT(*) c FROM tasks WHERE created>?",
                                           (time.time() - 86400,), one=True))["c"]
        r["tasks_ok"] = (await self.run("SELECT COUNT(*) c FROM tasks WHERE status='done'", one=True))["c"]
        return r

    # polling offset
    async def get_offset(self) -> int:
        r = await self.run("SELECT v FROM offsets WHERE k='tg'", one=True)
        return r["v"] if r else 0

    async def set_offset(self, v: int) -> None:
        await self.run("INSERT INTO offsets VALUES('tg',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (v,))

    def close(self) -> None:
        with self._lock:
            self._c.close()

    # ---- lessons (experience memory) -------------------------------------
    async def add_lesson(self, tg_id: int, task_id: int, question: str, code: str) -> None:
        q = question[:600]
        rid = await self.run("INSERT INTO lessons(tg_id,task_id,question,code,ok,created) VALUES(?,?,?,?,1,?)",
                             (tg_id, task_id, q, code[:2500], time.time()))
        if self.fts:
            await self.run("INSERT INTO lessons_fts(rowid,question) VALUES(?,?)", (rid, q))

    async def lesson_outcome(self, ids: list[int], win: bool) -> None:
        """Utility accounting (D2Skill/Memento-style): a lesson that keeps failing sinks in ranking and is pruned."""
        for i in ids:
            await self.run("UPDATE lessons SET uses=uses+1, wins=wins+? WHERE id=?", (1 if win else 0, i))

    async def prune_lessons(self, max_rows: int = 2000) -> int:
        """Drop proven-useless lessons (>=3 uses, <25% wins) and cap the table, oldest low-utility first."""
        count = lambda: self.run("SELECT COUNT(*) AS c FROM lessons", one=True)
        before = (await count())["c"]
        await self.run("DELETE FROM lessons WHERE uses>=3 AND wins*4<uses")
        now = (await count())["c"]
        if now > max_rows:
            await self.run("DELETE FROM lessons WHERE id IN (SELECT id FROM lessons ORDER BY wins ASC, id ASC LIMIT ?)", (now - max_rows,))
            now = max_rows
        return before - now

    async def mark_lesson_bad(self, task_id: int) -> None:
        await self.run("UPDATE lessons SET ok=0 WHERE task_id=?", (task_id,))

    async def search_lessons(self, question: str, tg_id: int, scope: str, k: int = 2) -> list[dict]:
        import re
        if scope == "off":
            return []
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z0-9_]{4,}", question)))[:12]
        if not words:
            return []
        who, args = ("", []) if scope == "global" else (" AND l.tg_id=?", [tg_id])
        if self.fts:
            match = " OR ".join(f'"{w}"' for w in words)
            rows = await self.run(
                "SELECT l.id,l.question,l.code,l.uses,l.wins FROM lessons_fts f JOIN lessons l ON l.id=f.rowid "
                f"WHERE lessons_fts MATCH ? AND l.ok=1{who} ORDER BY bm25(lessons_fts) LIMIT ?",
                (match, *args, k * 4), many=True)
            return _rerank(rows, k)
        like = " OR ".join("l.question LIKE ?" for _ in words)
        rows = await self.run(f"SELECT l.id,l.question,l.code,l.uses,l.wins FROM lessons l WHERE ({like}) AND l.ok=1{who} "
                              "ORDER BY l.id DESC LIMIT ?", (*[f"%{w}%" for w in words], *args, k * 4), many=True)
        return _rerank(rows, k)

    # ---- grader-mode chat history ------------------------------------------
    async def get_history(self, chat_id: int, ttl: float) -> list[str]:
        import json
        r = await self.run("SELECT data,updated FROM history WHERE chat_id=?", (chat_id,), one=True)
        if not r or time.time() - r["updated"] > ttl:
            return []
        try:
            return list(json.loads(r["data"]))
        except ValueError:
            return []

    async def set_history(self, chat_id: int, items: list[str]) -> None:
        import json
        await self.run("INSERT INTO history VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET data=excluded.data, updated=excluded.updated",
                       (chat_id, json.dumps(items[-20:]), time.time()))

    async def clear_history(self, chat_id: int) -> None:
        await self.run("DELETE FROM history WHERE chat_id=?", (chat_id,))

    # ---- P2 userbot state -------------------------------------------------------
    async def p2_get(self, key: str):
        return await self.run("SELECT * FROM p2 WHERE key=?", (key,), one=True)

    async def p2_put(self, key: str, **f):
        now = time.time()
        allf = {"key": key, "created": now, "updated": now, **f}
        allf.setdefault("status", "new")
        sets = ", ".join([f"{k}=excluded.{k}" for k in f] + ["updated=excluded.updated"])
        # one atomic statement: concurrent deliveries can never hit a UNIQUE-constraint race
        await self.run(f"INSERT INTO p2({','.join(allf)}) VALUES({','.join('?' * len(allf))}) "
                       f"ON CONFLICT(key) DO UPDATE SET {sets}", tuple(allf.values()))

    async def p2_list(self, status: str, limit: int = 20):
        return await self.run("SELECT * FROM p2 WHERE status=? ORDER BY updated DESC LIMIT ?", (status, limit), many=True)

    async def p2_recent(self, limit: int = 15):
        """Newest task rows (meta/open bookkeeping rows excluded), for the status page."""
        return await self.run("SELECT key, title, sub, status, answer, draft, deadline, updated FROM p2 "
                              "WHERE status NOT IN ('meta','opened') ORDER BY updated DESC LIMIT ?", (limit,), many=True)

    async def p2_counts(self) -> dict:
        rows = await self.run("SELECT status, COUNT(*) AS n FROM p2 WHERE status NOT IN ('meta','opened') "
                              "GROUP BY status", (), many=True)
        return {r["status"]: r["n"] for r in rows or []}

    async def p2_event(self, key: str, kind: str, detail: str = "") -> None:
        """Decision log for the status page: what the agent decided and why (no task texts, no secrets)."""
        await self.run("INSERT INTO p2_events VALUES(?,?,?,?)", (time.time(), key, kind, detail[:300]))
        if int(time.time()) % 50 == 0:                   # keep it bounded without a separate job
            await self.run("DELETE FROM p2_events WHERE rowid NOT IN (SELECT rowid FROM p2_events ORDER BY ts DESC LIMIT 2000)", ())

    async def p2_events(self, limit: int = 30, since: float = 0.0):
        return await self.run("SELECT ts, key, kind, detail FROM p2_events WHERE ts>=? ORDER BY ts DESC LIMIT ?",
                              (since, limit), many=True) or []

    async def p2_event_counts(self, since: float) -> dict:
        rows = await self.run("SELECT kind, COUNT(*) AS n FROM p2_events WHERE ts>=? GROUP BY kind", (since,), many=True)
        return {r["kind"]: r["n"] for r in rows or []}

    async def get_flag(self, name: str) -> int:
        r = await self.run("SELECT v FROM offsets WHERE k=?", ("flag:" + name,), one=True)
        return r["v"] if r else 0

    async def set_flag(self, name: str, v: int) -> None:
        await self.run("INSERT INTO offsets VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", ("flag:" + name, v))

    # P2 team groups the OWNER bound with !bindteam (the userbot acts in no other group)
    async def team_put(self, chat_id: int, title: str) -> None:
        await self.run("INSERT INTO team_chats VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title",
                       (chat_id, title[:120], time.time()))

    async def team_remove(self, chat_id: int) -> bool:
        before = await self.team_list()
        await self.run("DELETE FROM team_chats WHERE chat_id=?", (chat_id,))
        return chat_id in before

    async def team_list(self) -> dict:
        rows = await self.run("SELECT chat_id, title FROM team_chats", (), many=True)
        return {r["chat_id"]: r["title"] for r in rows or []}

    async def gh_add_repo(self, full_name: str) -> None:
        await self.run("INSERT OR IGNORE INTO gh_repos VALUES(?,?)", (full_name, time.time()))

    async def gh_owns(self, full_name: str) -> bool:
        return bool(await self.run("SELECT 1 FROM gh_repos WHERE full_name=?", (full_name,), one=True))
