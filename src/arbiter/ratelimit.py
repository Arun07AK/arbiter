"""In process token bucket rate limiter.

Arbiter runs as a single process by design (see ARCHITECTURE.md), so an in
memory limiter is exact. Running several workers would need a shared store;
that is documented as a known limitation rather than hidden.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    capacity: int  # burst size
    per_seconds: float  # time to refill the full bucket


RULES: dict[str, Rule] = {
    "login": Rule(10, 60),
    "signup": Rule(5, 600),
    "vote": Rule(30, 60),
    "comment": Rule(6, 60),
    "write": Rule(120, 60),
}


class RateLimiter:
    def __init__(self, enabled: bool = True, clock=time.monotonic):
        self.enabled = enabled
        self.clock = clock
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.Lock()

    def hit(self, rule_name: str, key: str) -> tuple[bool, float]:
        """Consume one token. Returns (allowed, retry_after_seconds)."""
        if not self.enabled:
            return True, 0.0
        rule = RULES[rule_name]
        rate = rule.capacity / rule.per_seconds
        now = self.clock()
        with self._lock:
            tokens, last = self._buckets.get((rule_name, key), (float(rule.capacity), now))
            tokens = min(rule.capacity, tokens + (now - last) * rate)
            if tokens >= 1:
                self._buckets[(rule_name, key)] = (tokens - 1, now)
                return True, 0.0
            self._buckets[(rule_name, key)] = (tokens, now)
            return False, (1 - tokens) / rate

    def reset(self):
        with self._lock:
            self._buckets.clear()
