"""Trusted GitHub gateway. The token lives ONLY here (read from env), never in the sandbox, the prompt or logs.

Policy: the agent may create PUBLIC repos and write files, but only to repos it created itself
(registered in the DB). It can never touch your existing repos or delete anything; the only setting it
can change is turning on GitHub Pages for a repo it created. Every write is secret-scanned.
Use a TEST token with minimal scope: classic `public_repo` (+ `workflow` if tasks commit Actions files),
or fine-grained with Contents, Pages, Administration (create repos) and Workflows read/write."""
from __future__ import annotations

import base64
import json
import re
from typing import Optional

import httpx

from .security import find_secrets

API = "https://api.github.com"
NAME_RX = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class GitHubGateway:
    def __init__(self, token: str, db, *, allow_create: bool = True, client: Optional[httpx.AsyncClient] = None,
                 known_secrets: Optional[list] = None):
        self.token, self.db, self.allow_create = token, db, allow_create
        self.known = [k for k in (known_secrets or []) if k]
        self.http = client or httpx.AsyncClient(timeout=30)
        self.user: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "tds-agent"}

    async def whoami(self) -> str:
        if not self.user:
            r = await self.http.get(f"{API}/user", headers=self._h())
            if r.status_code != 200:
                raise RuntimeError(f"GitHub auth failed ({r.status_code})")
            self.user = r.json()["login"]
        return self.user

    async def act(self, spec: dict) -> str:
        """Execute one JSON action. Returns a short result string for the agent (never the token)."""
        if not self.enabled:
            return "[github disabled: no GITHUB_TOKEN configured on this server]"
        try:
            action = spec.get("action")
            if action == "create_repo":
                return await self._create(spec)
            if action == "put_file":
                return await self._put(spec)
            if action == "get_file":
                return await self._get(spec)
            if action == "commit_files":
                return await self._commit(spec)
            if action == "enable_pages":
                return await self._pages(spec)
            if action == "pages_status":
                return await self._pages_status(spec)
            return "[github: unknown action; use create_repo, put_file, commit_files, get_file, enable_pages or pages_status]"
        except httpx.HTTPError as e:
            return f"[github network error: {type(e).__name__}]"
        except RuntimeError as e:
            return f"[github: {e}]"

    async def _create(self, s: dict) -> str:
        if not self.allow_create:
            return "[github: repo creation disabled]"
        name = str(s.get("name", ""))
        if not NAME_RX.match(name):
            return "[github: invalid repo name]"
        me = await self.whoami()
        r = await self.http.post(f"{API}/user/repos", headers=self._h(), json={
            "name": name, "private": False, "auto_init": bool(s.get("auto_init", True)),
            "description": str(s.get("description", ""))[:200]})
        if r.status_code == 422:
            if await self.db.gh_owns(f"{me}/{name}"):
                return f"[github: repo exists] https://github.com/{me}/{name}"
            return "[github: name already exists and is NOT agent-owned; pick another name]"
        if r.status_code != 201:
            return f"[github: create failed {r.status_code}]"
        await self.db.gh_add_repo(f"{me}/{name}")
        return f"created https://github.com/{me}/{name}"

    async def _owned(self, repo: str) -> str:
        me = await self.whoami()
        full = repo if "/" in repo else f"{me}/{repo}"
        if not await self.db.gh_owns(full):
            raise RuntimeError("refused: repo was not created by the agent")
        return full

    async def _put(self, s: dict) -> str:
        full = await self._owned(str(s.get("repo", "")))
        path, content = str(s.get("path", "")).lstrip("/"), str(s.get("content", ""))
        if not path or ".." in path.split("/") or len(content) > 500_000:
            return "[github: bad path or content too large]"
        if find_secrets(content, self.known) or find_secrets(path):
            return "[github: refused, content looks like it contains a secret]"
        url = f"{API}/repos/{full}/contents/{path}"
        sha = None
        g = await self.http.get(url, headers=self._h())
        if g.status_code == 200:
            sha = g.json().get("sha")
        body = {"message": str(s.get("message", "update"))[:200], "content": base64.b64encode(content.encode()).decode()}
        if sha:
            body["sha"] = sha
        r = await self.http.put(url, headers=self._h(), content=json.dumps(body))
        if r.status_code not in (200, 201):
            return f"[github: write failed {r.status_code}]"
        return f"wrote {path} to https://github.com/{full} (commit {r.json()['commit']['sha'][:10]})"

    async def _pages(self, s: dict) -> str:
        """Turn on GitHub Pages for an agent-owned repo (deploy-a-static-site tasks).
        build: "legacy" serves a branch folder; "workflow" lets a committed Actions workflow deploy."""
        full = await self._owned(str(s.get("repo", "")))
        build = "workflow" if s.get("build") == "workflow" else "legacy"
        body: dict = {"build_type": build}
        if build == "legacy":
            path = "/docs" if str(s.get("path", "/")).strip("/") == "docs" else "/"
            body["source"] = {"branch": str(s.get("branch", "main"))[:100], "path": path}
        r = await self.http.post(f"{API}/repos/{full}/pages", headers=self._h(), content=json.dumps(body))
        if r.status_code not in (201, 409):           # 409 = already enabled
            return f"[github: enable pages failed {r.status_code}]"
        owner, name = full.split("/", 1)
        url = (r.json().get("html_url") if r.status_code == 201 else None) or f"https://{owner.lower()}.github.io/{name}/"
        return (f"pages {'already ' if r.status_code == 409 else ''}enabled: {url} "
                "(first build takes ~1 minute; check with pages_status)")

    async def _pages_status(self, s: dict) -> str:
        full = await self._owned(str(s.get("repo", "")))
        r = await self.http.get(f"{API}/repos/{full}/pages", headers=self._h())
        if r.status_code != 200:
            return f"[github: pages not enabled ({r.status_code})]"
        j = r.json()
        return f"pages status={j.get('status')} url={j.get('html_url')}"

    async def _get(self, s: dict) -> str:
        me = await self.whoami()
        repo = str(s.get("repo", ""))
        full = repo if "/" in repo else f"{me}/{repo}"
        r = await self.http.get(f"{API}/repos/{full}/contents/{str(s.get('path', '')).lstrip('/')}", headers=self._h())
        if r.status_code != 200 or "content" not in r.json():
            return f"[github: read failed {r.status_code}]"
        return base64.b64decode(r.json()["content"]).decode("utf-8", "replace")[:6000]

    async def _commit(self, s: dict) -> str:
        """ONE commit containing several files (Git Data API). Returns commit-pinned permalinks,
        which is what 'submit a permalink at a commit, not a branch' tasks need."""
        full = await self._owned(str(s.get("repo", "")))
        files = s.get("files")
        if not isinstance(files, dict) or not files or len(files) > 20:
            return "[github: files must be an object of 1-20 {path: content}]"
        for path, content in files.items():
            if not isinstance(content, str) or not path or path.startswith("/") or ".." in str(path).split("/") or len(content) > 500_000:
                return f"[github: bad path or content for {str(path)[:40]!r}]"
            if find_secrets(content, self.known) or find_secrets(str(path)):
                return f"[github: refused, {path} looks like it contains a secret or sign-in value]"
        H = self._h()
        repo = await self.http.get(f"{API}/repos/{full}", headers=H)
        if repo.status_code != 200:
            return f"[github: repo lookup failed {repo.status_code}]"
        branch = repo.json().get("default_branch", "main")
        ref = await self.http.get(f"{API}/repos/{full}/git/ref/heads/{branch}", headers=H)
        if ref.status_code != 200:
            return f"[github: branch lookup failed {ref.status_code} (create the repo with auto_init)]"
        parent = ref.json()["object"]["sha"]
        com = await self.http.get(f"{API}/repos/{full}/git/commits/{parent}", headers=H)
        base_tree = com.json()["tree"]["sha"]
        tree = []
        for path, content in files.items():
            b = await self.http.post(f"{API}/repos/{full}/git/blobs", headers=H, json={"content": content, "encoding": "utf-8"})
            if b.status_code != 201:
                return f"[github: blob upload failed {b.status_code}]"
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": b.json()["sha"]})
        t = await self.http.post(f"{API}/repos/{full}/git/trees", headers=H, json={"base_tree": base_tree, "tree": tree})
        if t.status_code != 201:
            return f"[github: tree failed {t.status_code}]"
        c = await self.http.post(f"{API}/repos/{full}/git/commits", headers=H, json={
            "message": str(s.get("message", "update"))[:200], "tree": t.json()["sha"], "parents": [parent]})
        if c.status_code != 201:
            return f"[github: commit failed {c.status_code}]"
        sha = c.json()["sha"]
        u = await self.http.patch(f"{API}/repos/{full}/git/refs/heads/{branch}", headers=H, json={"sha": sha})
        if u.status_code != 200:
            return f"[github: ref update failed {u.status_code}]"
        links = "\n".join(f"https://github.com/{full}/blob/{sha}/{p}" for p in files)
        return f"committed {len(files)} file(s) in one commit {sha}\npermalinks:\n{links}"
