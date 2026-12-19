"""OpenAI-compatible provider chain with per-provider breaker, jittered retries and AIMD limiting.

Plain text in, plain text out: the agent protocol does not depend on native tool calling, so
weak/free models work too. A student's own token (if they stored one) is tried first, because
it spends their quota and not the server's."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from ..config import ProviderSpec
from .anthropic_adapter import ClaudeAdapter
from .resilience import AIMDLimiter, CircuitBreaker, backoff_delay

log = logging.getLogger("llm")
_REASONING = re.compile(r"^(o\d|gpt-[5-9])", re.I)
_ROOM = {"low": 8000, "medium": 16000, "high": 32000}      # thinking counts as output: a cap, not a cost
_EFFORTS = ("none", "low", "medium", "high", "xhigh")


def effort_for(tier: str, max_tokens: int) -> str:
    """How long a reasoning model thinks. gpt-5.4 and gpt-5.4-mini do NOT think unless asked (OpenAI's default for them is
    "none"), so it is always set. LLM_EFFORT / LLM_STRONG_EFFORT change it; "default" leaves it to the provider."""
    if max_tokens <= 600:
        return "low"                                        # short checks
    raw = os.getenv("LLM_STRONG_EFFORT", "high") if tier == "strong" else os.getenv("LLM_EFFORT", "medium")
    raw = raw.strip().lower()
    return raw if raw in _EFFORTS else ("" if raw == "default" else "high" if tier == "strong" else "medium")


def _limits(spec: ProviderSpec, max_tokens: int, temperature: float, effort: str = "") -> dict:
    """OpenAI reasoning models (o-series, gpt-5*) reject `max_tokens` and custom temperature."""
    model = spec.model.split("/")[-1]
    if _REASONING.match(model):
        if effort:
            return {"max_completion_tokens": max(max_tokens, _ROOM.get(effort, 32000 if effort == "xhigh" else 8000)),
                    "reasoning_effort": effort}
        return {"max_completion_tokens": max(max_tokens, 8000)}
    return {"max_tokens": max_tokens, "temperature": temperature}


_QUOTA = re.compile(r"budget|quota|insufficient|exceeded|usage limit|credit|billing|limit of|spend", re.I)

class LLMError(RuntimeError):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


class AllProvidersFailed(LLMError):
    pass


@dataclass
class Reply:
    text: str
    provider: str
    model: str


class LLMChain:
    def __init__(self, specs: list[ProviderSpec], http: Optional[httpx.AsyncClient] = None):
        self.specs = list(specs)
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
        self.breakers = {s.name: CircuitBreaker() for s in self.specs}
        self.limiters = {s.name: AIMDLimiter() for s in self.specs}
        self._claude: Optional[ClaudeAdapter] = None
        self._no_effort: set[str] = set()                  # providers/models that refused the reasoning setting
        self.rejected: dict[str, tuple[float, str]] = {}   # name -> (until, reason): 401/403 keys are skipped a while

    @property
    def available(self) -> bool:
        return bool(self.specs)

    @property
    def has_strong(self) -> bool:
        return any(s.tier == "strong" for s in self.specs)

    def ordered(self, tier: str = "cheap") -> list[ProviderSpec]:
        """cheap: cheap models first, strong ones only as fallback. strong: the reverse.
        LLM_ROUTING=order keeps the configured order regardless of tier."""
        if os.getenv("LLM_ROUTING", "cheap_first") == "order":
            return self._skip_rejected(list(self.specs))
        first = [s for s in self.specs if s.tier == tier]
        out = first + [s for s in self.specs if s.tier != tier]
        return self._skip_rejected(out)

    REJECT_COOLDOWN = 1800.0
    QUOTA_COOLDOWN = 3600.0          # a used-up budget does not come back in minutes: look again after an hour

    def _skip_rejected(self, specs: list[ProviderSpec]) -> list[ProviderSpec]:
        """A key the provider refused (401/403: wrong, expired, out of budget) is tried again only after 30 min,
        so every task does not waste a call on it first. If every key is refused, try them all anyway."""
        now = time.time()
        good = [s for s in specs if self.rejected.get(s.name, (0, ""))[0] <= now]
        return good + [s for s in specs if s not in good] if good else specs

    def health(self) -> dict:
        now = time.time()
        return {s.name: {"state": ("key refused: " + self.rejected[s.name][1]) if self.rejected.get(s.name, (0, ""))[0] > now
                         else self.breakers[s.name].state, "limit": round(self.limiters[s.name].limit, 1)}
                for s in self.specs}

    async def _send(self, spec: ProviderSpec, messages: list[dict], max_tokens: int,
                    temperature: float, effort: str = "", timeout_s: float = 90.0) -> tuple[int, Optional[str], str]:
        """One HTTP call. Returns (status, text, detail); status 0 = network, text None = malformed."""
        if spec.kind == "anthropic":
            if self._claude is None:
                self._claude = ClaudeAdapter()
            kw = {"effort": "high"} if effort == "high" else {}
            return await self._claude.send(spec.api_key, spec.base_url, spec.model, messages, max_tokens, **kw)
        if f"{spec.name}:{spec.model}" in self._no_effort:
            effort = ""
        try:
            r = await self.http.post(
                f"{spec.base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {spec.api_key}"},
                json={"model": spec.model, "messages": messages, **_limits(spec, max_tokens, temperature, effort)},
                timeout=httpx.Timeout(timeout_s, connect=10))
        except (httpx.TimeoutException, httpx.TransportError) as e:
            return 0, None, type(e).__name__
        if r.status_code == 400 and effort and "reasoning" in r.text.lower():
            self._no_effort.add(f"{spec.name}:{spec.model}")           # an older or foreign model: ask without it
            return await self._send(spec, messages, max_tokens, temperature, "", timeout_s)
        if r.status_code >= 400:
            return r.status_code, None, r.text[:160]
        try:
            text = (r.json().get("choices") or [{}])[0].get("message", {}).get("content")
        except (ValueError, AttributeError, IndexError, TypeError):
            return r.status_code, None, "malformed"
        if text is None:
            return r.status_code, "", ""                  # null content -> "empty reply"
        return r.status_code, (text if isinstance(text, str) else None), ""

    async def _one(self, spec: ProviderSpec, messages: list[dict], max_tokens: int, temperature: float,
                   effort: str = "", deadline: Optional[float] = None) -> str:
        br = self.breakers.setdefault(spec.name, CircuitBreaker())
        try:
            return await self._one_inner(spec, messages, max_tokens, temperature, effort, deadline)
        finally:
            if br.state == br.HALF and br._probing:      # an unexpected error must never wedge the probe slot
                br._probing = False

    async def _one_inner(self, spec: ProviderSpec, messages: list[dict], max_tokens: int, temperature: float,
                         effort: str = "", deadline: Optional[float] = None) -> str:
        br, lim = self.breakers.setdefault(spec.name, CircuitBreaker()), self.limiters.setdefault(spec.name, AIMDLimiter())
        if not br.allow():
            raise LLMError(f"{spec.name}: circuit open")
        last: Exception = LLMError("no attempt")
        for attempt in range(3):
            left = 1e9 if deadline is None else deadline - time.monotonic()
            if attempt and left < 5:
                break                                     # no time for another try: the caller decides what to do
            timeout_s = max(5.0, min(240.0 if effort in ("high", "xhigh") else 120.0, left))    # never run past the deadline
            try:
                async with lim:
                    status, text, detail = await self._send(spec, messages, max_tokens, temperature, effort, timeout_s)
                if status == 0:                           # network failure
                    lim.bad(); br.failure()
                    last = LLMError(f"{spec.name}: network {detail}")
                    await asyncio.sleep(backoff_delay(attempt))
                    continue
                if status in (401, 403):                  # caller fault: do NOT trip the shared breaker
                    br._probing = False
                    why = " ".join((detail or "").split())[:100]
                    self.rejected[spec.name] = (time.time() + self.REJECT_COOLDOWN, f"{status} {why}".strip())
                    raise LLMError(f"{spec.name}: auth {status}{(' ' + why) if why else ''}", status)
                if status == 402 or (status == 429 and _QUOTA.search(detail or "")):
                    # budget / quota used up (e.g. AIPipe's weekly limit): skip this provider for a while and go
                    # straight to the next one, instead of three slow retries on every single task
                    br._probing = False
                    why = " ".join((detail or "").split())[:100]
                    self.rejected[spec.name] = (time.time() + self.QUOTA_COOLDOWN, f"budget/quota used up ({status}) {why}".strip())
                    raise LLMError(f"{spec.name}: budget or quota used up", 402)
                if status == 429:                         # caller quota: back off, no breaker
                    br._probing = False
                    last = LLMError(f"{spec.name}: rate limited", 429)
                    await asyncio.sleep(backoff_delay(attempt + 1))
                    continue
                if status >= 500:                         # includes Anthropic 529 "overloaded"
                    lim.bad(); br.failure()
                    last = LLMError(f"{spec.name}: upstream {status}", status)
                    await asyncio.sleep(backoff_delay(attempt))
                    continue
                if status >= 400:
                    br._probing = False
                    raise LLMError(f"{spec.name}: {status} {detail[:120]}", status)
                if text is None:
                    lim.bad(); br.failure()
                    last = LLMError(f"{spec.name}: malformed response")
                    await asyncio.sleep(backoff_delay(attempt))
                    continue
                if not text.strip():
                    raise LLMError(f"{spec.name}: empty reply")
                lim.ok(); br.success()
                self.rejected.pop(spec.name, None)
                return text
            except LLMError as e:
                if e.status in (401, 403) or (400 <= e.status < 500 and e.status != 429):
                    raise
                last = e
        raise last

    def skip_for(self, name_prefix: str, seconds: float, reason: str) -> None:
        """Mark providers as unusable for a while (e.g. AIPipe usage check shows the budget is used up)."""
        for s in self.specs:
            if s.name == name_prefix or s.name.startswith(name_prefix + "-"):
                self.rejected[s.name] = (time.time() + seconds, reason)

    async def chat(self, messages: list[dict], *, max_tokens: int = 2000, temperature: float = 0.2,
                   extra: Optional[list[ProviderSpec]] = None, deadline: Optional[float] = None,
                   tier: str = "cheap") -> Reply:
        errors, effort = [], effort_for(tier, max_tokens)
        for spec in (extra or []) + self.ordered(tier):
            if deadline is not None and time.monotonic() > deadline:
                errors.append("deadline")
                break
            try:
                text = await self._one(spec, messages, max_tokens, temperature, effort, deadline)
                return Reply(text, spec.name, spec.model)
            except LLMError as e:
                errors.append(str(e))
                log.warning("provider failed: %s", e)
        raise AllProvidersFailed("; ".join(errors) or "no providers configured")

    # ---- web search (the provider's own search tool) -------------------------------------------
    def _searchers(self) -> list[ProviderSpec]:
        ok = [s for s in self.specs if s.kind == "anthropic" or (s.name.split("#")[0] in ("openai", "aipipe")
                                                                 and _REASONING.match(s.model))]
        return self._skip_rejected(ok)

    @property
    def can_search(self) -> bool:
        return os.getenv("WEB_SEARCH", "1") != "0" and bool(self._searchers())

    async def web_search(self, query: str, *, deadline: Optional[float] = None) -> str:
        """One question to the web -> short findings with their source URLs, or "[search failed: ...]". The text comes from
        web pages: the caller treats it as untrusted data."""
        ask = ("Search the web and report only facts you found: exact names, numbers, dates, formulas or API details, each "
               "with its source URL. If sources disagree or nothing fits, say so. Query: " + query[:400])
        why = "no provider with web search"
        for spec in self._searchers()[:4]:
            left = 60.0 if deadline is None else min(60.0, deadline - time.monotonic())
            if left < 8:
                return "[search failed: no time left]"
            try:
                if spec.kind == "anthropic":
                    if self._claude is None:
                        self._claude = ClaudeAdapter()
                    status, text, detail = await self._claude.search(spec.api_key, spec.base_url, spec.model, ask, left)
                else:
                    r = await self.http.post(f"{spec.base_url.rstrip('/')}/responses", timeout=httpx.Timeout(left, connect=10),
                                             headers={"Authorization": f"Bearer {spec.api_key}"},
                                             json={"model": spec.model, "input": ask, "max_output_tokens": 6000,
                                                   "reasoning": {"effort": "low"},
                                                   "tools": [{"type": "web_search", "search_context_size": "low"}]})
                    status, detail = r.status_code, r.text[:160]
                    text = search_text(r.json()) if status < 400 else ""
            except Exception as e:                           # search is a helper: it must never break a solve
                status, text, detail = 0, "", type(e).__name__
            if status and status < 400 and text:
                return text[:5000]
            why = f"{spec.name} {status or ''} {detail}".strip()[:120]
            log.warning("web search failed: %s", why)
        return f"[search failed: {why}]"


def search_text(data: dict) -> str:
    """The answer text of a Responses API reply plus the URLs it cites."""
    out, urls = [], []
    for item in data.get("output") or []:
        for c in (item.get("content") or []) if item.get("type") == "message" else []:
            if c.get("type") == "output_text":
                out.append(c.get("text") or "")
                urls += [a["url"] for a in c.get("annotations") or [] if a.get("type") == "url_citation" and a.get("url")]
    return "\n".join(out).strip() + ("\nSources: " + ", ".join(dict.fromkeys(urls)) if urls else "")
