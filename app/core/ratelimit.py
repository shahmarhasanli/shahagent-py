"""Sliding-window rate limiting for public endpoints.

In-process, like the SSE broker: fine for one worker. For several workers, back `hit()` with
Redis (INCR + EXPIRE, or a sorted set) and keep the same `enforce()` call sites.
"""

import math
import time
from collections import deque

from fastapi import HTTPException, Request, status

_MAX_KEYS = 100_000


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str, limit: int, window_seconds: float) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until the next slot frees."""
        now = time.monotonic()
        q = self._hits.get(key)
        if q is None:
            if len(self._hits) >= _MAX_KEYS:
                self._prune(now, window_seconds)
            q = self._hits[key] = deque()
        while q and q[0] <= now - window_seconds:
            q.popleft()
        if len(q) >= limit:
            return q[0] + window_seconds - now
        q.append(now)
        return None

    def _prune(self, now: float, window_seconds: float) -> None:
        for key in [k for k, q in self._hits.items() if not q or q[-1] <= now - window_seconds]:
            del self._hits[key]

    def reset(self) -> None:
        self._hits.clear()


limiter = SlidingWindowLimiter()


def enforce(key: str, limit: int, window_seconds: float) -> None:
    retry_after = limiter.hit(key, limit, window_seconds)
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many requests, please slow down",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )


def client_ip(request: Request) -> str:
    # Behind a reverse proxy, run uvicorn with --proxy-headers so request.client is the real IP.
    return request.client.host if request.client else "unknown"
