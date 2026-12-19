"""Claude (Anthropic Messages API) provider, through the official `anthropic` SDK.

The rest of the agent speaks OpenAI chat-completions messages; this module translates them:
  * leading `system` messages  -> the top-level `system` field
  * `image_url` data/https parts -> Claude `image` blocks (base64 or url source)
  * the reply's `text` blocks  -> one string (thinking / fallback blocks are skipped)

The SDK's own retries are turned off (max_retries=0) because LLMChain already does breaker +
backoff + rotation; every outcome is reported as (status, text, detail) so the chain treats
Claude exactly like any other provider. status 0 = network failure."""
from __future__ import annotations

import os
import re
from typing import Any, Optional

ANTHROPIC_BASE = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-5"
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_DATA_URL = re.compile(r"^data:([\w/+.-]+);base64,(.*)$", re.S)
# models that support the server-side refusal fallback (`fallbacks: "default"`)
_FALLBACK_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _part(p: Any) -> Optional[dict]:
    if isinstance(p, str):
        return {"type": "text", "text": p} if p else None
    if not isinstance(p, dict):
        return None
    if p.get("type") == "text":
        return {"type": "text", "text": p.get("text") or ""} if p.get("text") else None
    if p.get("type") == "image_url":
        url = (p.get("image_url") or {}).get("url", "") if isinstance(p.get("image_url"), dict) else str(p.get("image_url") or "")
        m = _DATA_URL.match(url)
        if m:
            mime = m.group(1).lower().replace("image/jpg", "image/jpeg")
            if mime not in _IMAGE_TYPES:
                return {"type": "text", "text": f"[image of type {mime} omitted: Claude accepts png/jpeg/gif/webp]"}
            return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": m.group(2).strip()}}
        if url.startswith(("https://", "http://")):
            return {"type": "image", "source": {"type": "url", "url": url}}
    return None


def _content(c: Any) -> list[dict]:
    parts = c if isinstance(c, list) else [c]
    return [b for b in (_part(p) for p in parts) if b]


def convert(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-style messages -> (system, Claude messages)."""
    system, out, i = [], [], 0
    while i < len(messages) and messages[i].get("role") == "system":   # leading system prompt(s)
        system.append(messages[i].get("content") if isinstance(messages[i].get("content"), str)
                      else " ".join(b["text"] for b in _content(messages[i].get("content")) if b["type"] == "text"))
        i += 1
    for m in messages[i:]:
        role, blocks = m.get("role"), _content(m.get("content"))
        if not blocks:
            continue
        if role == "system":                     # a later system note: keep it, but as user-side text
            blocks = [{"type": "text", "text": "[operator note] " + " ".join(b.get("text", "") for b in blocks)}]
            role = "user"
        if role not in ("user", "assistant"):
            role = "user"
        out.append({"role": role, "content": blocks})
    if not out or out[0]["role"] != "user":       # the API wants a user turn first
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "Begin."}]})
    if out[-1]["role"] == "assistant":            # assistant prefill is rejected by current models
        out.append({"role": "user", "content": [{"type": "text", "text": "Continue."}]})
    return "\n\n".join(s for s in system if s), out


class ClaudeAdapter:
    """One SDK client per (key, base); created lazily so `anthropic` stays an optional import."""

    def __init__(self, timeout: float = 90.0):
        self.timeout = timeout
        self._clients: dict[tuple[str, str], Any] = {}

    def _client(self, key: str, base: str):
        import anthropic                          # imported here: only Claude users need the package
        k = (key, base)
        if k not in self._clients:
            self._clients[k] = anthropic.AsyncAnthropic(api_key=key, base_url=base or ANTHROPIC_BASE,
                                                        max_retries=0, timeout=self.timeout)
        return self._clients[k]

    async def search(self, key: str, base: str, model: str, ask: str, timeout: float) -> tuple[int, str, str]:
        """One web search through Claude's own search tool -> (status, text with sources, detail)."""
        import anthropic
        try:
            resp = await self._client(key, base).messages.create(
                model=model, max_tokens=8000, messages=[{"role": "user", "content": ask}], timeout=timeout,
                tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}])
        except anthropic.APIStatusError as e:
            return e.status_code, "", str(getattr(e, "message", e))[:160]
        except anthropic.APIConnectionError as e:
            return 0, "", type(e).__name__
        text, urls = [], []
        for b in resp.content or []:
            if getattr(b, "type", "") == "text":
                text.append(b.text or "")
                urls += [c.url for c in (getattr(b, "citations", None) or []) if getattr(c, "url", None)]
        return 200, "".join(text).strip() + ("\nSources: " + ", ".join(dict.fromkeys(urls)) if urls else ""), ""

    async def send(self, key: str, base: str, model: str, messages: list[dict], max_tokens: int,
                   effort: str = "") -> tuple[int, Optional[str], str]:
        try:
            import anthropic
        except ImportError:
            return 400, None, "the 'anthropic' package is not installed (pip install anthropic)"
        system, msgs = convert(messages)
        # thinking is on by default on current Claude models and counts toward max_tokens: leave room
        floor = int(os.getenv("ANTHROPIC_MIN_TOKENS", "16000") or 16000)
        params: dict[str, Any] = {"model": model, "max_tokens": max(max_tokens, floor), "messages": msgs}
        if system:
            params["system"] = system
        effort = os.getenv("ANTHROPIC_EFFORT", effort or "medium").strip()
        if effort:
            params["output_config"] = {"effort": effort}
        use_fallback = model in _FALLBACK_MODELS and os.getenv("ANTHROPIC_FALLBACK", "1") != "0" \
            and (base or ANTHROPIC_BASE).rstrip("/") == ANTHROPIC_BASE
        try:
            client = self._client(key, base)
            if use_fallback:
                resp = await client.beta.messages.create(betas=[_FALLBACK_BETA], fallbacks="default", **params)
            else:
                resp = await client.messages.create(**params)
        except anthropic.APIStatusError as e:      # 4xx/5xx incl. 429 and 529 overloaded
            return e.status_code, None, str(getattr(e, "message", e))[:160]
        except anthropic.APIConnectionError as e:  # includes APITimeoutError
            return 0, None, type(e).__name__
        if getattr(resp, "stop_reason", None) == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            return 422, None, f"refused ({cat or 'policy'})"
        text = "".join(getattr(b, "text", "") or "" for b in (resp.content or []) if getattr(b, "type", "") == "text")
        return 200, text, getattr(resp, "stop_reason", "") or ""
