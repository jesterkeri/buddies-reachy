"""Small process-local sliding-window limiter used for outbound public APIs."""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindowLimiter:
    def __init__(self, calls: int, window_seconds: float):
        self.calls = max(1, int(calls))
        self.window_seconds = max(0.1, float(window_seconds))
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    def acquire(self, deadline_monotonic: float) -> bool:
        while True:
            now = time.monotonic()
            if now >= deadline_monotonic:
                return False
            with self._lock:
                cutoff = now - self.window_seconds
                while self._calls and self._calls[0] <= cutoff:
                    self._calls.popleft()
                if len(self._calls) < self.calls:
                    self._calls.append(now)
                    return True
                wait_for = max(0.01, self._calls[0] + self.window_seconds - now)
            time.sleep(min(wait_for, max(0.0, deadline_monotonic - now)))
