"""Lightweight thread-safe in-process operational counters (zero external deps)."""

from __future__ import annotations

import threading
from collections import Counter


class OperationalMetrics:
    """Bounded counter registry for request, cache, rate-limit, and QA outcomes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()

    def increment(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counters)

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()


metrics = OperationalMetrics()
