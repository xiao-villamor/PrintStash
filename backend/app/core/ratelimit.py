"""Bounded sliding window reconstructed from recovery evidence per request."""

from __future__ import annotations

import time
from collections import OrderedDict


class RateLimiter:
    def __init__(
        self,
        limit: int,
        window_s: float,
        *,
        max_keys: int = 10_000,
        hits: dict[str, list[float]] | None = None,
    ) -> None:
        if limit < 1 or window_s <= 0 or max_keys < 1:
            raise ValueError("limit, window_s, and max_keys must be positive")
        self._limit = limit
        self._window = window_s
        self._max_keys = max_keys
        self._hits: OrderedDict[str, list[float]] = OrderedDict(hits or {})

    def check(self, key: str, *, now: float | None = None) -> bool:
        if now is None:
            now = time.monotonic()
        cutoff = now - self._window
        # Remove fully expired buckets first. This both bounds idle-state
        # retention and avoids evicting an active key unnecessarily.
        for stale_key, stale_hits in list(self._hits.items()):
            if not stale_hits or stale_hits[-1] <= cutoff:
                self._hits.pop(stale_key, None)

        hits = [t for t in self._hits.get(key, ()) if t > cutoff]
        if len(hits) >= self._limit:
            self._hits[key] = hits
            self._hits.move_to_end(key)
            return False
        if key not in self._hits and len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)
        hits.append(now)
        self._hits[key] = hits
        self._hits.move_to_end(key)
        return True

    @property
    def key_count(self) -> int:
        return len(self._hits)

    def snapshot(self) -> dict[str, list[float]]:
        return dict(self._hits)
