"""General agent tools: one-commit GitHub publishing, LOOK vision, named secret env vars, prompt playbook."""
import json
import os

import httpx

from tdsagent.agent import Agent
from tdsagent.db import DB
from tdsagent.githubgw import GitHubGateway
from tdsagent.sandbox import ExecResult, run_python
from tests.test_all import ScriptedLLM, cfg, run


def git_data_client(calls):
    def h(req: httpx.Request):
        calls.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        p, m = req.url.path, req.method
        if p == "/user": return httpx.Response(200, json={"login": "tester"})
        if m == "POST" and p == "/user/repos": return httpx.Response(201, json={})
        if m == "GET" and p == "/repos/tester/chart": return httpx.Response(200, json={"default_branch": "main"})
        if m == "GET" and p.endswith("/git/ref/heads/main"): return httpx.Response(200, json={"object": {"sha": "p" * 40}})
        if m == "GET" and p.endswith(f"/git/commits/{'p' * 40}"): return httpx.Response(200, json={"tree": {"sha": "t" * 40}})
        if m == "POST" and p.endswith("/git/blobs"): return httpx.Response(201, json={"sha": "b%039d" % len(calls)})
        if m == "POST" and p.endswith("/git/trees"): return httpx.Response(201, json={"sha": "n" * 40})
        if m == "POST" and p.endswith("/git/commits"): return httpx.Response(201, json={"sha": "c" * 40})
        if m == "PATCH" and p.endswith("/git/refs/heads/main"): return httpx.Response(200, json={})
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(h))


def test_commit_files_is_one_commit_with_commit_pinned_permalinks(tmp_path):
    async def go():
        calls, db = [], DB(str(tmp_path / "g.db"))
        gh = GitHubGateway("ghp_t", db, client=git_data_client(calls), known_secrets=["QUIZSIGN-secret-value"])
        await gh.act({"action": "create_repo", "name": "chart"})
        files = {"report.json": json.dumps({"assignment": "A1", "values": {"D01": 123}}), "README.md": "# r", "extract.txt": "steps"}
        out = await gh.act({"action": "commit_files", "repo": "chart", "files": files, "message": "report"})
        assert "one commit " + "c" * 40 in out
        assert f"https://github.com/tester/chart/blob/{'c' * 40}/report.json" in out and "/blob/main/" not in out
        commits = [c for c in calls if c[0] == "POST" and c[1].endswith("/git/commits")]
        assert len(commits) == 1 and commits[0][2]["parents"] == ["p" * 40]
        assert sum(1 for c in calls if c[1].endswith("/git/blobs")) == 3
        bad = await gh.act({"action": "commit_files", "repo": "chart", "files": {"extract.txt": "url?quizSign=QUIZSIGN-secret-value"}})
        assert "refused" in bad
        assert "not created by the agent" in await gh.act({"action": "commit_files", "repo": "tester/other", "files": {"a": "b"}})
        assert "bad path" in await gh.act({"action": "commit_files", "repo": "chart", "files": {"../x": "b"}})
    run(go())


def test_look_attaches_image_and_blocks_traversal():
    async def go():
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        async def runner(code, wd, **k):
            open(os.path.join(wd, "shot.png"), "wb").write(png)
            return ExecResult("saved", "", 0, False, "process")
        llm = ScriptedLLM(["```python\nprint(1)\n```", "LOOK: shot.png", "LOOK: ../../etc/passwd", "FINAL ANSWER: 9", "OK"])
        r = await Agent(cfg(adaptive=False, max_steps=6), llm, runner=runner).solve("read chart")
        content = llm.seen[2][-1]["content"]                                  # call 3 sees the image message
        assert isinstance(content, list) and content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        assert isinstance(llm.seen[3][-1]["content"], str) and "No code" in llm.seen[3][-1]["content"]   # path form not even parsed
        assert "not found" in Agent._image_part(str(os.getcwd()), "../x.png")                            # and the check itself refuses
        assert r.answer == "9"
    run(go())


def test_env_pass_through_is_named_only_and_redacted(monkeypatch):
    async def go():
        monkeypatch.setenv("SITE_TOKEN", "st-very-secret-12345")
        monkeypatch.setenv("OTHER_SECRET", "should-stay-hidden")
        r = await run_python("import os;print(os.environ.get('SITE_TOKEN'), os.environ.get('OTHER_SECRET'))",
                             isolation="process", pass_env={"SITE_TOKEN": "st-very-secret-12345"})
        assert r.stdout.strip() == "st-very-secret-12345 None"
        seen_env = {}
        async def runner(code, wd, **k):
            seen_env.update(k.get("pass_env") or {})
            return ExecResult("token is st-very-secret-12345", "", 0, False, "process")
        llm = ScriptedLLM(["```python\nprint(1)\n```", "FINAL ANSWER: ok", "OK"])
        c = cfg(adaptive=False, sandbox_env_pass=["SITE_TOKEN"])
        await Agent(c, llm, runner=runner).solve("q")
        assert seen_env == {"SITE_TOKEN": "st-very-secret-12345"}
        flat = json.dumps(llm.seen)
        assert "st-very-secret-12345" not in flat and "SITE_TOKEN" in flat   # name advertised, value redacted
    run(go())


def test_system_prompt_carries_playbook():
    a = Agent(cfg(), ScriptedLLM([]))
    s = a._system(None)
    assert "ONE commit" in s and "Feedback loops" in s and "machine-readable" in s
