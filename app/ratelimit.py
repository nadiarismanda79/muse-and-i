"""Per-user token-bucket rate limiter (in-memory, monotonic clock)."""
from __future__ import annotations

import time


class RateLimiter:
    def __init__(self, capacity: int = 10, refill_per_second: float = 0.5):
        self.capacity = capacity
        self.refill = refill_per_second
        self._buckets: dict[int, tuple[float, float]] = {}

    def allow(self, user_id: int, cost: float = 1.0) -> bool:
        now = time.monotonic()
        tokens, last = self._buckets.get(user_id, (float(self.capacity), now))
        tokens = min(self.capacity, tokens + (now - last) * self.refill)
        if tokens >= cost:
            self._buckets[user_id] = (tokens - cost, now)
            return True
        self._buckets[user_id] = (tokens, now)
        return False

    def retry_after(self, user_id: int) -> float:
        tokens, last = self._buckets.get(user_id, (float(self.capacity), time.monotonic()))
        tokens = min(self.capacity, tokens + (time.monotonic() - last) * self.refill)
        if tokens >= 1:
            return 0.0
        return (1 - tokens) / self.refill
