"""Backoff, circuit breaker and AIMD limiter (design carried over from the owner's solver hub).
Per-caller faults (401/403/429) must never open a shared breaker; only upstream-wide ones do."""
from __future__ import annotations

import asyncio
import random
import time


def backoff_delay(attempt: int, base: float = 0.5, cap: float = 8.0) -> float:
    """Full-jitter exponential backoff."""
    return random.uniform(0.0, min(cap, base * (2 ** max(0, attempt))))


class CircuitOpen(RuntimeError):
    pass


class CircuitBreaker:
    CLOSED, OPEN, HALF = "closed", "open", "half_open"

    def __init__(self, threshold: int = 5, recovery: float = 20.0, clock=time.monotonic):
        self.threshold, self.recovery, self.clock = threshold, recovery, clock
        self.state, self.fails, self.opened_at, self._probing = self.CLOSED, 0, 0.0, False

    def allow(self) -> bool:
        if self.state == self.OPEN:
            if self.clock() - self.opened_at >= self.recovery:
                self.state, self._probing = self.HALF, False
            else:
                return False
        if self.state == self.HALF:
            if self._probing:
                return False
            self._probing = True
        return True

    def success(self) -> None:
        self.state, self.fails, self._probing = self.CLOSED, 0, False

    def failure(self) -> None:
        self.fails += 1
        if self.state == self.HALF or self.fails >= self.threshold:
            self.state, self.opened_at, self._probing = self.OPEN, self.clock(), False


class AIMDLimiter:
    """Adaptive concurrency: +gain/limit per success, x0.5 on upstream failure."""

    def __init__(self, start: float = 4, lo: float = 1, hi: float = 16, max_wait: float = 6.0, gain: float = 1.0):
        self.limit, self.lo, self.hi, self.max_wait, self.gain = float(start), lo, hi, max_wait, gain
        self.inflight = 0
        self._cv = asyncio.Condition()

    async def __aenter__(self):
        deadline = time.monotonic() + self.max_wait
        async with self._cv:
            while self.inflight >= int(self.limit):
                left = deadline - time.monotonic()
                if left <= 0:
                    break  # admit anyway rather than starve
                try:
                    await asyncio.wait_for(self._cv.wait(), left)
                except asyncio.TimeoutError:
                    break
            self.inflight += 1
        return self

    async def __aexit__(self, *a):
        async with self._cv:
            self.inflight -= 1
            self._cv.notify()

    def ok(self) -> None:
        self.limit = min(self.hi, self.limit + self.gain / max(1.0, self.limit))

    def bad(self) -> None:
        self.limit = max(self.lo, self.limit * 0.5)
