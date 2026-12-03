"""低资源模式：截图频率、帧缓存、并发任务数。

目的不是「更快」，而是让工作台在 8GB 级宿主上不抢走前台应用的资源：
- 截图令牌桶：默认 2 fps、突发 3 帧，手动刷新另有 600ms 冷却；
- 帧缓存按字节 + 条数双上限淘汰；
- 控制类动作共享 1 个任务槽，第二个并发任务直接返回 BUSY（转成 RESOURCE_LIMIT）。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any


class TokenBucket:
    def __init__(self, rate: float, burst: int):
        self.rate = max(0.1, float(rate))
        self.capacity = max(1.0, float(burst))
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = threading.Lock()

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self.updated)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.updated = now

    def try_acquire(self, now: float | None = None) -> tuple[bool, int]:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._refill(now)
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True, 0
            wait = (1.0 - self.tokens) / self.rate
            return False, int(wait * 1000) + 1

    def retune(self, rate: float, burst: int) -> None:
        with self._lock:
            self.rate = max(0.1, float(rate))
            self.capacity = max(1.0, float(burst))
            self.tokens = min(self.tokens, self.capacity)


class FrameCache:
    def __init__(self, max_entries: int = 24, max_bytes: int = 8 * 1024 * 1024):
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1024, int(max_bytes))
        self._items: OrderedDict[str, tuple[float, bytes, dict]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.stores = 0

    def get(self, key: str, ttl_ms: float) -> tuple[bytes, dict] | None:
        with self._lock:
            item = self._items.get(key)
            if not item:
                self.misses += 1
                return None
            at, data, meta = item
            if (time.monotonic() - at) * 1000 > float(ttl_ms):
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return data, dict(meta)

    def put(self, key: str, data: bytes, meta: dict) -> dict:
        with self._lock:
            old = self._items.pop(key, None)
            if old:
                self._bytes -= len(old[1])
            self._items[key] = (time.monotonic(), bytes(data), dict(meta))
            self._bytes += len(data)
            self.stores += 1
            while (len(self._items) > self.max_entries) or (self._bytes > self.max_bytes):
                if len(self._items) <= 1:
                    break
                _, dropped = self._items.popitem(last=False)
                self._bytes -= len(dropped[1])
                self.evictions += 1
            return {"entries": len(self._items), "bytes": self._bytes,
                    "evictions": self.evictions}

    def resize(self, max_entries: int, max_bytes: int) -> None:
        with self._lock:
            self.max_entries = max(1, int(max_entries))
            self.max_bytes = max(1024, int(max_bytes))
            while (len(self._items) > self.max_entries) or (self._bytes > self.max_bytes):
                if len(self._items) <= 1:
                    break
                _, dropped = self._items.popitem(last=False)
                self._bytes -= len(dropped[1])
                self.evictions += 1

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def snapshot(self) -> dict:
        with self._lock:
            return {"entries": len(self._items), "bytes": self._bytes,
                    "max_entries": self.max_entries, "max_bytes": self.max_bytes,
                    "hits": self.hits, "misses": self.misses,
                    "evictions": self.evictions, "stores": self.stores}


class LowResourceGuard:
    def __init__(self, config: dict):
        section = dict(config.get("low_resource") or {})
        self.enabled = bool(section.get("enabled", True))
        self.preset = section
        self.max_fps = float(section.get("max_fps") or 2.0)
        self.burst = int(section.get("burst") or 3)
        self.preview_ttl_ms = int(section.get("preview_ttl_ms") or 900)
        self.manual_min_interval_ms = int(section.get("manual_min_interval_ms") or 600)
        self.screenshot_max_width = int(section.get("screenshot_max_width") or 960)
        self.bucket = TokenBucket(self.max_fps, self.burst)
        self.cache = FrameCache(int(section.get("max_cache_entries") or 24),
                                int(section.get("max_cache_bytes") or 8 * 1024 * 1024))
        self.max_concurrent = max(1, int(section.get("max_concurrent_tasks") or 1))
        self._slot = threading.BoundedSemaphore(self.max_concurrent)
        self._active = 0
        self._last_manual = 0.0
        self.frames_served = 0
        self.frames_throttled = 0
        self.manual_served = 0
        self._lock = threading.Lock()

    # -- frames ----------------------------------------------------------
    def allow_frame(self) -> tuple[bool, int]:
        if not self.enabled:
            return True, 0
        ok, wait_ms = self.bucket.try_acquire()
        if not ok:
            with self._lock:
                self.frames_throttled += 1
        return ok, wait_ms

    def allow_manual(self) -> tuple[bool, int]:
        if not self.enabled:
            return True, 0
        now = time.monotonic()
        elapsed_ms = (now - self._last_manual) * 1000
        if elapsed_ms < self.manual_min_interval_ms:
            with self._lock:
                self.frames_throttled += 1
            return False, int(self.manual_min_interval_ms - elapsed_ms)
        self._last_manual = now
        with self._lock:
            self.manual_served += 1
        return True, 0

    def cached(self, key: str) -> tuple[bytes, dict] | None:
        return self.cache.get(key, self.preview_ttl_ms)

    def store(self, key: str, data: bytes, meta: dict) -> dict:
        with self._lock:
            self.frames_served += 1
        return self.cache.put(key, data, meta)

    def invalidate(self) -> None:
        self.cache.clear()

    # -- concurrency ------------------------------------------------------
    @contextmanager
    def task_slot(self, label: str = "task"):
        if not self._slot.acquire(blocking=False):
            raise ResourceBusy("BUSY", "低资源模式：已有任务在运行（max_concurrent=%d）"
                               % self.max_concurrent, label=label)
        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._slot.release()

    # -- controls ---------------------------------------------------------
    def set_enabled(self, enabled: bool, preset: dict | None = None) -> dict:
        self.enabled = bool(enabled)
        if preset:
            self.apply_preset(preset)
        return self.snapshot()

    def apply_preset(self, preset: dict) -> dict:
        self.preset = {**self.preset, **(preset or {})}
        self.max_fps = float(self.preset.get("max_fps") or self.max_fps)
        self.burst = int(self.preset.get("burst") or self.burst)
        self.preview_ttl_ms = int(self.preset.get("preview_ttl_ms") or self.preview_ttl_ms)
        self.screenshot_max_width = int(self.preset.get("screenshot_max_width")
                                        or self.screenshot_max_width)
        self.bucket.retune(self.max_fps, self.burst)
        self.cache.resize(int(self.preset.get("max_cache_entries") or 24),
                          int(self.preset.get("max_cache_bytes") or 8 * 1024 * 1024))
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            active = self._active
        return {
            "enabled": self.enabled, "max_fps": self.max_fps, "burst": self.burst,
            "window_ms": int(1000 / max(self.max_fps, 0.1)),
            "preview_ttl_ms": self.preview_ttl_ms,
            "manual_min_interval_ms": self.manual_min_interval_ms,
            "screenshot_max_width": self.screenshot_max_width,
            "max_concurrent": self.max_concurrent, "active_tasks": active,
            "frames_served": self.frames_served, "frames_throttled": self.frames_throttled,
            "manual_served": self.manual_served,
            "cache": self.cache.snapshot(),
        }


class ResourceBusy(RuntimeError):
    def __init__(self, code: str, detail: str = "", **extra):
        super().__init__("%s: %s" % (code, detail) if detail else code)
        self.code = code
        self.detail = detail
        self.extra = dict(extra)
