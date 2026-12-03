"""速率限制：令牌桶 + 最小间隔 + 单会话总配额。

限速在动作落地前执行，被限速的动作同样写审计（result=rate_limited）。
"""
from __future__ import annotations

import threading
import time

from .errors import RateLimited


class RateLimiter:
    def __init__(self, *, max_ops_per_second: float = 4.0, min_interval_ms: int = 150,
                 max_ops_per_session: int = 500, max_wait_ms: int = 2000):
        self.rate = max(0.1, float(max_ops_per_second))
        self.burst = max(1.0, self.rate)
        self.min_interval = max(0.0, min_interval_ms / 1000.0)
        self.max_ops = max(1, int(max_ops_per_session))
        self.max_wait = max(0.0, max_wait_ms / 1000.0)
        self._lock = threading.Lock()
        self._tokens = self.burst
        self._last = time.monotonic()
        self._last_op = 0.0
        self.ops = 0

    def acquire(self) -> dict:
        with self._lock:
            if self.ops >= self.max_ops:
                raise RateLimited("SESSION_OP_BUDGET_EXCEEDED",
                                  "会话操作数已达上限 %d" % self.max_ops,
                                  ops=self.ops, limit=self.max_ops)
            now = time.monotonic()
            elapsed = now - self._last
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate)
            self._last = now
            wait = 0.0
            if self._tokens < 1.0:
                wait = max(wait, (1.0 - self._tokens) / self.rate)
            if self._last_op:
                wait = max(wait, self.min_interval - (now - self._last_op))
            if wait > self.max_wait:
                raise RateLimited("TOO_FAST", "需要等待 %.0fms，超过允许上限" % (wait * 1000),
                                  wait_ms=int(wait * 1000))
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
                self._tokens = min(self.burst, self._tokens + wait * self.rate)
            self._tokens -= 1.0
            self._last_op = now
            self.ops += 1
            return {"ops": self.ops, "limit": self.max_ops,
                    "waited_ms": int(wait * 1000), "rate": self.rate}

    def snapshot(self) -> dict:
        with self._lock:
            return {"ops": self.ops, "limit": self.max_ops, "rate": self.rate,
                    "min_interval_ms": int(self.min_interval * 1000),
                    "tokens": round(self._tokens, 3)}
