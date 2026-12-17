"""Evaluation harness: run questions k times, report pass@1 and pass^k (all k succeed), like tau-bench.

  python -m tdsagent.evalkit evals/questions.json --k 3

questions.json: [{"id": "...", "question": "...", "expected": <json>}]  (expected may be a bare string/number
when no template is in the question). Uses the grader's exact-equality rule, so what passes here passes there."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import shape
from .agent import Agent
from .config import Settings
from .llm import LLMChain


def score(answer_text: str, question: str, expected) -> bool:
    tpl = shape.extract_template(question)
    reply, _ = shape.build_reply(answer_text, tpl, "")
    got = json.loads(reply)
    if isinstance(got, dict):
        got.pop("log_url", None)
    return shape.equal(got, expected) if tpl else (got == expected or str(got.get("answer") if isinstance(got, dict) else got) == str(expected))


async def run_eval(agent: Agent, cases: list[dict], k: int = 1) -> dict:
    rows = []
    for c in cases:
        tpl = shape.extract_template(c["question"])
        oks = []
        for _ in range(k):
            res = await agent.solve(c["question"], template=tpl)
            oks.append(bool(res.ok) and score(res.answer, c["question"], c["expected"]))
        rows.append({"id": c["id"], "passes": sum(oks), "k": k})
    n = len(rows) or 1
    return {"cases": rows, "pass@1": sum(r["passes"] / k for r in rows) / n,
            f"pass^{k}": sum(r["passes"] == k for r in rows) / n}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--k", type=int, default=1)
    a = ap.parse_args()
    cfg = Settings.from_env()
    cases = json.load(open(a.file, encoding="utf-8"))
    out = asyncio.run(run_eval(Agent(cfg, LLMChain(cfg.providers)), cases, a.k))
    print(json.dumps(out, indent=2))
    return 0 if out[f"pass^{a.k}"] == 1.0 else 1


if __name__ == "__main__":
    sys.exit(main())
