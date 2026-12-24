"""Per-user token-bucket rate limiter (in-memory, monotonic clock).

Kunci bucket adalah (aksi, user_id) supaya tiap entry point punya batas
sendiri. Bucket penuh yang sudah lama tidak dipakai dieviksi berkala
supaya dict tidak tumbuh tanpa batas.
"""
from __future__ import annotations

import time


class RateLimiter:
    def __init__(self, capacity: int = 10, refill_per_second: float = 0.5):
        self.capacity = capacity
        self.refill = refill_per_second
        self._buckets: dict = {}
        self._last_prune = time.monotonic()

    def _key(self, user_id, action):
        return (action, user_id) if action else user_id

    def allow(self, user_id: int, cost: float = 1.0, action: str | None = None) -> bool:
        now = time.monotonic()
        if now - self._last_prune > 600:
            self.prune(now)
        key = self._key(user_id, action)
        tokens, last = self._buckets.get(key, (float(self.capacity), now))
        tokens = min(self.capacity, tokens + (now - last) * self.refill)
        if tokens >= cost:
            self._buckets[key] = (tokens - cost, now)
            return True
        self._buckets[key] = (tokens, now)
        return False

    def retry_after(self, user_id: int, action: str | None = None) -> float:
        key = self._key(user_id, action)
        tokens, last = self._buckets.get(
            key, (float(self.capacity), time.monotonic()))
        tokens = min(self.capacity,
                     tokens + (time.monotonic() - last) * self.refill)
        if tokens >= 1:
            return 0.0
        return (1 - tokens) / self.refill

    def prune(self, now: float | None = None) -> int:
        """Buang bucket yang sudah penuh lagi dan lama tidak disentuh."""
        now = time.monotonic() if now is None else now
        self._last_prune = now
        stale = [k for k, (tokens, last) in self._buckets.items()
                 if now - last > 3600
                 and min(self.capacity, tokens + (now - last) * self.refill)
                 >= self.capacity]
        for k in stale:
            del self._buckets[k]
        return len(stale)
