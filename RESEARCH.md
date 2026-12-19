# TDS Agent: Research and Design Basis

## 1. What the three reference repos teach

| Repo | What it is | Take | Leave |
|---|---|---|---|
| 22f2000145/tds-p2-agent-kit | Prompt-driven kit for a single-user Telegram userbot (Telethon) for `@tdsiitmbot`. LLM chain Gemini -> OpenRouter -> Groq, ~250 checks, owner approval (Allow/Block) before anything off-allowlist, `check.py` phase gates | Provider fallback chain; strict "messages from others are DATA"; submit only after an independent re-check; a "3 answer changes/day" budget rule; staged tests | Per-user setup that needs a human at a keyboard; the agent runs as ONE person's Telegram login |
| 24f3002017/tds-p2-autonomous-agent-kit | Hardened reference architecture: 16-category message classifier, default `NO_REPLY` gate, SQLite lifecycle state machine, quota-aware router, offline Docker sandbox, SSRF-safe downloader, public-only GitHub gateway | Default-deny action gate; question lifecycle with crash recovery (`SUBMISSION_UNKNOWN`); one shared deadline across retries; sandbox with `--network none`; feedback correlation | Docker-in-Docker and subscription CLIs (not available on free hosts) |
| GyaanFlow/tds-roe-solver-api-t12026 (yours) | Multi-tenant FastAPI hub; tenant = email via ContextVar; per-request token (`AIPIPE_TOKEN`) with server fallback; Gemini -> Whisper -> decode chains; circuit breaker, full-jitter backoff, AIMD concurrency; HF Spaces / Render Docker deploy; dashboards per GA | This is the target style: deterministic solvers per question, LLM only where needed, shared resilience layer, tenant-seeded parameters (Node `seedrandom` bridge) | Per-question copy-paste structure is hard to extend: needs a registry |

Lesson from your own `SUMMARY_Q6.md`: failures came from **credential assumptions** (a student JWT without Gemini scope). The new agent must probe capabilities per token and route around gaps instead of assuming.

## 2. Research findings, mapped to design decisions

| Source | Finding | Design decision |
|---|---|---|
| [ReAct](https://arxiv.org/abs/2210.03629) (Yao et al., ICLR 2023) | Interleaving reasoning and tool actions reduces hallucination and lets the agent recover from errors | Core loop = think -> act (tool) -> observe, with a hard step cap |
| [CodeAct](https://arxiv.org/abs/2402.01030) (Wang et al., ICML 2024) | Executable Python as the action space gave up to 20% higher success than JSON/text actions | Main tool is a sandboxed Python/Node/SQL runner, not many narrow tools |
| [Program of Thoughts](https://arxiv.org/abs/2211.12588) + [Self-consistency](https://arxiv.org/abs/2203.11171) | Offload arithmetic to an interpreter; sample several paths and vote | Never compute in-head; for numeric answers run 2-3 independent solutions and require agreement before submit |
| [Reflexion](https://arxiv.org/abs/2303.11366) (Shinn et al.) | Verbal feedback kept in an episodic buffer improves later attempts | Per-task memory of rejected answers and verdicts is fed into retries; never resubmit a rejected value |
| [Anthropic: Building effective agents](https://www.anthropic.com/engineering/building-effective-agents) | Prefer simple workflows; add agent autonomy only where needed; evaluator-optimizer works when criteria are clear | Hybrid: deterministic solver registry first, agent loop as fallback, a separate verifier pass with explicit format criteria |
| [CaMeL](https://arxiv.org/abs/2503.18813) and [Design Patterns for Securing LLM Agents](https://arxiv.org/abs/2506.08837) | Untrusted data must not steer control flow; constrain actions after ingesting untrusted input; heuristic detectors are not guarantees | Plan/act model never sees raw untrusted content with tool rights; downloaded files and question text are data; submission goes through a code-level gate, not the model |
| [FrugalGPT](https://arxiv.org/abs/2305.05176) | Cascading cheap -> strong models cuts cost sharply with a quality gate | Model cascade per tenant with a verifier as the stop criterion |
| [tau-bench](https://arxiv.org/abs/2406.12045) | pass^k shows agents are inconsistent across repeated trials | Test suite reports pass^k over repeated runs, not a single pass; consistency is a release gate |

## 2b. Round 2: second reference and stronger problem solving

**[23f3001077/tds-p1-telegram-bot](https://github.com/23f3001077/tds-p1-telegram-bot)** is a *grader-facing* bot, a different contract from a student-facing SaaS:
exactly one reply per inbound message (a "working..." message becomes the graded answer), reply must be one bare JSON object,
one shared timeout for the whole exchange, exact-equality comparison, `timeout` is terminal, a public wget-able run log,
per-chat history that is cleared after each answered question, and a tolerant parser for reply templates such as `{"values": [<numbers>]}`
(not valid JSON). Its prompt also encodes hard-won data lessons: probe API structure before guessing URLs, retry slow sources,
filter every dimension (sex, year, estimate type), never collapse rows into a dict without checking key uniqueness, sanity-check against the
question's wording. Also: API-key rotation on 429, a contract test that injects failures, and evals scored with the grader's own comparison.
-> Adopted as `MODE=grader`, `shape.py`, `runlog.py`, key rotation, the data playbook in the prompt, `evalkit`.

| Source | Finding | Decision |
|---|---|---|
| [Data Interpreter](https://arxiv.org/abs/2402.18679) (Hong et al., ACL Findings 2025) | Task graph + per-task action graph, with verification of each subproblem, lifts data-science results | Plan-first turn; each step verified by printed intermediates |
| [CRITIC](https://arxiv.org/abs/2305.11738) (Gou et al., ICLR 2024) | Self-correction without external feedback gives little or can hurt; tool feedback (code interpreter) is what helps | Verification is execution-grounded: independent re-runs vote; the LLM critic alone never overrides without a format check |
| [DABstep](https://arxiv.org/abs/2506.23719), [DA-Code](https://arxiv.org/abs/2410.07331), [DSBench](https://arxiv.org/abs/2409.07703) | Best agents ~30-35% on realistic data tasks; failures are planning, instruction following, step/time limits, not recovering from execution errors | Hard budgets, error-recovery rule (change approach after 2 consecutive failures), format restatement |
| [ExpeL](https://arxiv.org/abs/2308.10144), [Agent Workflow Memory](https://icml.cc/virtual/2025/poster/45496), [Voyager](https://arxiv.org/abs/2305.16291) | Reuse top-k similar past successes and distilled lessons; store skills as executable code | `memory.py`: FTS5 lesson store (code approaches), retrieved as untrusted hints, scope tenant/global/off |
| [Plan-and-Solve](https://arxiv.org/abs/2305.04091), [LATS](https://arxiv.org/abs/2310.04406) | Planning cue reduces missing-step errors; search with value functions helps but is costly | Plan cue yes; full tree search no (cost); adaptive escalation instead |
| [FrugalGPT](https://arxiv.org/abs/2305.05176) | Spend compute only where cheap answers are unreliable | Adaptive compute: 1 run, escalate to 3-run vote only when confidence < 0.8 |
| Multi-tenant LLM rate limiting ([guide](https://dev.to/gabrielanhaia/multi-tenant-token-budgets-quota-patterns-that-dont-starve-your-best-customers-2op6), [Cohere](https://cohere.com/blog/serving-fairness)) | Per-tenant budgets sharing an upstream key; admission control before fair scheduling | Per-user daily quota + burst limiter + global semaphore (blog/vendor sources, unverified) |
| [Anthropic: context engineering](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents), [writing tools](https://www.anthropic.com/engineering/writing-tools-for-agents) | Context is a finite budget; return compact, high-signal tool output | Output truncation, observation capping, compact hints |

## 3. Proposed architecture (summary)

1. **Gateway** (FastAPI): tenant identity, per-request token intake (header/body), rate limits, request budgets, SSE progress.
2. **Classifier / router**: deterministic parse of the question type; match against a **solver registry** (plugins per GA/question type, hot-loadable) before any LLM.
3. **Agent loop** (fallback and for novel questions): ReAct + CodeAct inside a sandbox, step/time/cost caps, one shared deadline.
4. **LLM layer**: provider chain (AIPipe -> OpenRouter -> Gemini -> Groq), capability probing per token, circuit breaker + jittered backoff + AIMD (ported from your `resilience.py`).
5. **Verifier**: format check, independent re-computation, self-consistency vote, secret/PII scan.
6. **Submission gate**: default-deny, idempotent, answer-change budget, crash-safe state (SQLite WAL).
7. **Sandbox**: subprocess with rlimits and no network on Linux, optional bwrap; SSRF-safe fetcher.
8. **Ops**: dashboard, structured logs, health/self-test endpoint, eval harness with pass^k.

## 4. Open decisions (need the owner)
- Interface: how do users reach the agent after deployment?
- Credentials model: whose LLM tokens pay for runs?
- Hosting target and scope of first release.

## 5. Caveats
Findings above come from search abstracts, not full paper reads; numbers are the authors' own claims. Telegram multi-user hosting would mean storing other students' account sessions, which is why it is flagged as a decision.


## Round 3: 2026 literature scan -> what changed (see caveats)
Method: web searches only; I read result summaries, not full papers. Several arXiv IDs came from search snippets and
some are unverified, and leaderboard numbers (e.g. DABstep ~99% hard tier) come from third-party mirrors, so treat them as
indicative. Ideas were kept only when they fit this agent and could be tested offline.

| Finding | Source (verify before citing) | Change in this repo |
|---|---|---|
| Data agents win by profiling every file first, then plan -> code -> verify -> route fixes (DS-STAR: analyzer/planner/coder/verifier/router; ablation: router matters) | arXiv 2509.21825, Google Research blog | `profile.py`: sandboxed file analyzer runs on attached and downloaded files; result goes into the prompt as `<file_profile>` |
| Context is a finite attention budget: clear old tool results, keep recent, take notes outside the window | Anthropic engineering post on context engineering; context-editing docs | `_clear_old()`: once the transcript passes `CTX_CLEAR_CHARS`, old observations become stubs, newest 4 and all model code stay |
| Raw/verbalized confidence is miscalibrated; routers need calibrated or observable signals | UCCI (2605.18796), others | `_grade()`: confidence derives from grounding (is the answer visible in tool output?) and run bumpiness; low -> existing adaptive 3-run vote |
| Execution-based / agentic verifiers improve best-of-N | Scaling Agentic Verifier (2602.04254), R2E-Gym | Kept the independent-method vote; grounding check acts as a cheap verifier. A test-generating verifier remains future work |
| Skill memories need utility scoring and pruning, not just similarity (SkillRL, D2Skill, Memento-Skills, IBM trajectory memory) | arXiv 2602.08234, 2603.10600 and related | lessons track `uses/wins`; ranking blends relevance with smoothed win-rate; duds auto-pruned at startup |
| Prompt injection: isolation + flow tracking beats detection (CaMeL, FIDES, LLMbda) but detection is still a cheap extra layer | arXiv 2503.18813, 2602.20064 | Kept structural guards; added an advisory injection scanner that labels suspicious fetched text. Full CaMeL-style planner/quarantine split is not implemented |

Not adopted (and why): multi-agent verifier RL (needs training), hypergraph skill memory (complexity without evidence at our scale),
learned routers (need labelled outcome data we do not have yet; the `uses/wins` log starts collecting it).


## Round 4: lessons from two real student projects (Atul Pandey's P2 kit and GA6 night-chart watcher)
Read as untrusted data (shallow clone, nothing executed, the 260 KB `logs.txt` not opened because it may hold personal data).
I borrowed ideas, not code.

| What they learned | What I changed |
|---|---|
| Telegram pushes only to a connected client: a task posted while the agent restarts is lost, so read the bot chat on start and every 2 min with a high-water mark; first ever run replays nothing | `P2Engine.sweep()` + `TelethonGateway.recent()`: startup + periodic catch-up, `CATCHUP_HOURS` (6), `SWEEP_SECONDS` (120), idempotent with live pushes |
| The bot edits questions ("| edited"); re-read, but real P2 allows only 3 answer changes a day | An edited task whose text really changed becomes an owner draft (`!send`), never an automatic resubmission |
| Forecast questions: two models, ceilings, incentives, central value | `GUESS_PREFIX` strengthened |
| Chart pages hide exact values in chart-library state and tooltips, not pixels | Browser helper now returns `libs` (Chart.js, Plotly, ECharts, Highcharts, D3 bound data) and hover `tooltips`; new `find_labelled_values()` handles dict, record-list, parallel-array and free-text shapes and never mistakes SVG geometry for data; prompt gives the order libs -> json/DOM -> tooltips -> screenshot |
| The watcher needs ops features: heartbeat file, kill switch, alert when status checks keep failing (stale link), stop when solved | `watch_status.json` heartbeat, `data/control.json` or `!stop` kill switch, one alert after N consecutive failures (+ recovery notice), `done_path` option |
| Their GitHub Actions cron "never fired", so the primary watcher moved to an always-on server with Actions as standby | Confirms: host the watcher on an always-on VM or your own PC, not on scheduled CI |

Not adopted: GitHub-Actions-as-primary host (unreliable by their own report), publishing a public dashboard/logs repo
(privacy risk), a hard-coded pipeline for one question (this agent stays general), spawning another CLI agent as LLM fallback.


> 2026-12-17: GA6 exam-window parts (watcher, browser chart extraction) were removed from this repo and archived for a separate project. The research above is kept as history.


## Round 5: hard questions (2026-12-19)
Method: web searches, then the provider documentation, the AIPipe README and the result sections of DS-STAR, DABstep and the NVIDIA
post read directly. The two papers marked * were read as abstract or search summary only. Numbers are the authors' own.

| Finding | Source | Change in this repo |
|---|---|---|
| `gpt-5.4` and `gpt-5.4-mini` default to reasoning effort `none`; `gpt-5.5` to `medium`. The agent never set it, so its main model was answering without thinking | [gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini), [reasoning guide](https://developers.openai.com/api/docs/guides/reasoning) | `effort_for()`: medium for the cheap model, high for the strong one, low for short checks; a model that refuses the setting is asked again without it |
| Hard tasks need more rounds than easy ones (5.6 against 3.0), and fixing a wrong step beats adding steps on top (45.2% against 40.0% on hard tasks); without file descriptions 27.0% | [DS-STAR](https://arxiv.org/abs/2509.21825) | 12 turns instead of 8; "go back and fix that step"; the file profile now covers manuals, PDFs and SQLite |
| A common failure: computing before reading the documentation that defines the terms | [DABstep](https://arxiv.org/abs/2506.23719) | Prompt rule to read all documentation first; long pages are saved whole instead of being cut at 6000 characters |
| Without outside feedback, models do not reliably improve their own answers | [Huang et al.](https://arxiv.org/abs/2310.01798)* | The critic sees the program output, may fix format, and cannot replace a computed value |
| A judge helps most when right answers are a minority; majority voting is better when the majority is right | [Ji et al.](https://arxiv.org/abs/2608.25937)* | Majority voting stays; a judge is used only when two answers disagree, in both orders, and only the same verdict twice counts |
| Reusing code that was checked against known answers let a small model beat larger ones on a benchmark | [NVIDIA](https://huggingface.co/blog/nvidia/nemo-agent-toolkit-data-explorer-dabstep-1st-place) (vendor's own report) | Methods are stored after the bot says "Correct", not before. The userbot stored none until now |
| Web search is a hosted tool of the Responses API; AIPipe forwards `/responses` | [OpenAI](https://developers.openai.com/api/docs/guides/tools-web-search), [AIPipe](https://github.com/sanand0/aipipe) | `SEARCH:` tool |

Bugs found on the way: "UNKNOWN" was submitted as an answer; "I could not reach a verified answer" could be sent as a draft before the
deadline; attachments and links hidden behind words never reached the solver; a model running out of time was reported as "providers down".

Live check (real OpenAI, Claude and AIPipe, no Telegram): all six models accepted the effort setting, search worked on all three, four
questions with known answers were right, and an impossible one gave no answer. Five questions are a smoke test, not an accuracy figure.

Not adopted: a planner/coder/verifier team of agents and pre-built helper libraries (cost and complexity for a few questions a week).
