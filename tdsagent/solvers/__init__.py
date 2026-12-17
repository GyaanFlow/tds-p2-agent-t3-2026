"""Deterministic solver registry.

Anything that can be answered exactly by code (no LLM) belongs here: it is faster, free and
always consistent. Drop a module in this package exposing `SOLVERS = [Solver(...), ...]`; it is
auto-discovered at start-up. The agent loop is only used when no solver claims the question."""
from __future__ import annotations

import importlib
import logging
import pkgutil
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger("solvers")


@dataclass
class Solver:
    name: str
    match: Callable[[str], bool]
    solve: Callable[[str], Optional[str]]   # return None to decline (falls through to the agent)


_REGISTRY: list[Solver] = []


def register(s: Solver) -> None:
    _REGISTRY.append(s)


def load_all() -> list[Solver]:
    _REGISTRY.clear()
    for m in pkgutil.iter_modules(__path__):
        try:
            mod = importlib.import_module(f"{__name__}.{m.name}")
            for s in getattr(mod, "SOLVERS", []):
                register(s)
        except Exception:  # a broken plugin must never take the service down
            log.exception("solver module %s failed to load", m.name)
    return list(_REGISTRY)


def try_solve(text: str) -> Optional[tuple[str, str]]:
    for s in _REGISTRY:
        try:
            if s.match(text):
                out = s.solve(text)
                if out is not None:
                    return s.name, out
        except Exception:
            log.exception("solver %s crashed", s.name)
    return None
