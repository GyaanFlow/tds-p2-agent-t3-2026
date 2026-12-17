"""Reply-shape handling for grader-facing questions.

A question message often ends with a template such as
    {"answer": {"state": "<state name>"}, "log_url": "<public URL>"}
or  {"values": [<numbers>]}          <- not valid JSON
so everything here is a tolerant scanner. Placeholders indicate the expected TYPE."""
from __future__ import annotations

import json
import re

_PLACEHOLDER = re.compile(r'(?<!")<[^<>\n]{1,60}>(?!")')


def balanced_objects(text: str) -> list[str]:
    """Top-level {...} spans, string and escape aware."""
    out, depth, start, in_str, esc = [], 0, None, False, False
    for i, ch in enumerate(text or ""):
        if in_str:
            esc = (not esc and ch == "\\")
            if not esc and ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                out.append(text[start:i + 1])
    return out


def extract_template(text: str):
    objs = balanced_objects(text)
    return objs[-1] if objs else None


def parse_template(tpl: str):
    """Template -> python object with placeholders as None, or None if unparseable."""
    try:
        return json.loads(_PLACEHOLDER.sub("null", tpl))
    except (ValueError, TypeError):
        return None


def wants_log_url(tpl: str) -> bool:
    return bool(tpl) and '"log_url"' in tpl


def _json_from(text: str):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    objs = balanced_objects(t)
    for o in reversed(objs):
        try:
            return json.loads(o)
        except ValueError:
            continue
    return None


def fallback(tpl: str | None, log_url: str = "") -> str:
    """Always-valid JSON in the requested outer shape, with unknowns as null."""
    obj = parse_template(tpl) if tpl else None
    if not isinstance(obj, dict):
        obj = {"answer": None}
    obj = _nullify(obj)
    if wants_log_url(tpl or ""):
        obj["log_url"] = log_url
    return json.dumps(obj, ensure_ascii=False)


def _nullify(o):
    return {k: _nullify(v) for k, v in o.items()} if isinstance(o, dict) else None


def build_reply(answer: str, tpl: str | None, log_url: str = "") -> tuple[str, list[str]]:
    """Return (reply_json_text, problems). Never raises; falls back to a valid shape."""
    problems: list[str] = []
    want = parse_template(tpl) if tpl else None
    obj = _json_from(answer)
    if isinstance(want, dict):
        if not isinstance(obj, dict):
            keys = list(want)
            inner = [k for k in keys if k != "log_url"]
            if len(inner) == 1:                       # scalar answer -> the single requested field
                obj = {inner[0]: _scalar(answer)}
            else:
                problems.append("answer is not a JSON object")
                return fallback(tpl, log_url), problems
        if "answer" in want and "answer" not in obj and set(obj) != set(want):
            obj = {"answer": obj}                     # model forgot the wrapper
        obj = {k: v for k, v in obj.items() if k in want}
        missing = [k for k in want if k != "log_url" and k not in obj]
        if missing:
            problems.append(f"missing keys {missing}")
        if wants_log_url(tpl or ""):
            obj["log_url"] = log_url
        return json.dumps(obj, ensure_ascii=False), problems
    # no usable template: pass through valid JSON, else wrap the text
    if obj is not None and isinstance(obj, (dict, list)):
        return json.dumps(obj, ensure_ascii=False), problems
    return json.dumps({"answer": _scalar(answer)}, ensure_ascii=False), problems


def _scalar(s: str):
    t = (s or "").strip().strip("`").strip()
    if re.fullmatch(r"[-+]?\d+", t):
        return int(t)
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?", t):
        return float(t)
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    if t.lower() in ("null", "none"):
        return None
    return t


def equal(got, want) -> bool:
    """Grader-style exact comparison (2.0 == 2; case-sensitive; extra keys fail; list order matters)."""
    return got == want
