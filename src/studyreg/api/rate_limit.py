"""Bounded single-instance fixed-window rate limiter (no Redis, no spoofed headers)."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from fastapi import HTTPException, Request, status

from studyreg.metrics import metrics


class InMemoryRateLimiter:
    """Thread-safe fixed-window limiter with bounded key capacity (LRU eviction).

    Single-instance only: does not synchronize across multiple API worker processes.
    Never trusts client-supplied X-Forwarded-For / Forwarded headers.
    """

    def __init__(
        self,
        *,
        max_requests: int = 60,
        window_seconds: float = 60.0,
        max_keys: int = 4096,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(max_requests, bool) or max_requests < 1:
            raise ValueError("max_requests must be a positive integer.")
        if (
            isinstance(window_seconds, bool)
            or not math.isfinite(window_seconds)
            or window_seconds <= 0
        ):
            raise ValueError("window_seconds must be positive and finite.")
        if isinstance(max_keys, bool) or max_keys < 1:
            raise ValueError("max_keys must be a positive integer.")
        self.max_requests = max_requests
        self.window_seconds = float(window_seconds)
        self.max_keys = max_keys
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        # key -> (window_start_monotonic, count)
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def check(self, key: str) -> tuple[bool, int]:
        """Consume one request slot. Returns (allowed, retry_after_seconds)."""
        now = self._clock()
        with self._lock:
            entry = self._buckets.get(key)
            if entry is None or (now - entry[0]) >= self.window_seconds:
                if len(self._buckets) >= self.max_keys and key not in self._buckets:
                    self._buckets.popitem(last=False)
                self._buckets[key] = (now, 1)
                self._buckets.move_to_end(key)
                return True, 0

            start, count = entry
            if count >= self.max_requests:
                retry_after = max(1, int(math.ceil(self.window_seconds - (now - start))))
                self._buckets.move_to_end(key)
                return False, retry_after

            self._buckets[key] = (start, count + 1)
            self._buckets.move_to_end(key)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buckets)


def client_rate_limit_key(request: Request, *, user_id: str | None = None, bucket: str) -> str:
    """Build key preferring authenticated user_id, else direct socket IP (no XFF trust)."""
    if user_id:
        return f"{bucket}:user:{user_id}"
    host = request.client.host if request.client and request.client.host else "unknown"
    return f"{bucket}:ip:{host}"


def enforce_rate_limit(
    limiter: InMemoryRateLimiter,
    request: Request,
    *,
    user_id: str | None = None,
    bucket: str = "default",
) -> None:
    """Raise HTTP 429 with Retry-After when the caller exceeds the bucket limit."""
    key = client_rate_limit_key(request, user_id=user_id, bucket=bucket)
    allowed, retry_after = limiter.check(key)
    if not allowed:
        metrics.increment("rate_limit_rejections")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please retry shortly.",
            headers={"Retry-After": str(retry_after)},
        )
