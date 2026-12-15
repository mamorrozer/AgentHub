"""统一状态模型：会话 / 客体 / 任务身份 / 连接质量 / 输入权限。"""
from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

SENSITIVE_KEYS = {"secret", "cap_id", "confirm_code", "nonce", "signature",
                  "token", "cookie", "data_b64", "private_key"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fp(value: str, n: int = 10) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:n]


class LinkMeter:
    """滑动窗口连接质量：延迟、抖动、失败率。"""

    def __init__(self, window: int = 20):
        self.samples: deque[dict] = deque(maxlen=max(5, int(window)))
        self.consecutive_failures = 0
        self.total = 0
        self.failures = 0
        self.last_ok_at: str | None = None
        self.last_error = ""

    def record(self, latency_ms: float | None, ok: bool, error: str = "") -> dict:
        self.total += 1
        self.samples.append({"ms": None if latency_ms is None else round(float(latency_ms), 1),
                             "ok": bool(ok), "at": now_iso()})
        if ok:
            self.consecutive_failures = 0
            self.last_ok_at = now_iso()
        else:
            self.failures += 1
            self.consecutive_failures += 1
            self.last_error = str(error)[:120]
        return self.snapshot()

    def reset(self) -> None:
        self.samples.clear()
        self.consecutive_failures = 0

    def snapshot(self) -> dict[str, Any]:
        good = [s["ms"] for s in self.samples if s["ok"] and s["ms"] is not None]
        total = len(self.samples) or 1
        loss = round(sum(1 for s in self.samples if not s["ok"]) / total, 3)
        if not good:
            quality = "offline" if self.samples else "unknown"
            p50 = p95 = jitter = None
        else:
            ordered = sorted(good)
            p50 = ordered[len(ordered) // 2]
            p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
            diffs = [abs(good[i] - good[i - 1]) for i in range(1, len(good))]
            jitter = round(sum(diffs) / len(diffs), 1) if diffs else 0.0
            if loss >= 0.2 or p95 > 250:
                quality = "poor"
            elif loss > 0.05 or p95 > 80:
                quality = "fair"
            else:
                quality = "good"
        return {"quality": quality, "p50_ms": p50, "p95_ms": p95,
                "jitter_ms": jitter, "loss": loss, "samples": len(self.samples),
                "total_ops": self.total, "failures": self.failures,
                "consecutive_failures": self.consecutive_failures,
                "last_ok_at": self.last_ok_at, "last_error": self.last_error}


INPUT_SCOPES = {"click": "input.click", "key": "input.key", "type": "input.type"}
READ_ONLY_SCOPES = {"screen": "screen.read", "windows": "proc.info",
                    "file_get": "file.get"}


def input_permission(scopes, *, connected: bool, paused: bool,
                     hard_stopped: bool) -> dict:
    granted = set(str(s) for s in (scopes or ()))
    enabled = {(name, scope in granted) for name, scope in INPUT_SCOPES.items()}
    if not connected:
        state, reason = "blocked", "未连接客体，无输入通道"
    elif hard_stopped:
        state, reason = "blocked", "已紧急停止：三层停止闸门置位"
    elif paused:
        state, reason = "read_only", "已暂停：只允许只读操作"
    elif all(ok for _, ok in enabled):
        state, reason = "full", "会话已连接，输入类 scope 已授予"
    else:
        state, reason = "partial", "capability 缺少部分输入 scope"
    return {"state": state, "reason": reason,
            "enabled": state == "full",
            "controls": {name: ok for name, ok in enabled},
            "granted_scopes": sorted(granted),
            "read_only_scopes": {name: scope in granted
                                for name, scope in READ_ONLY_SCOPES.items()}}


def badge(mode: str, simulated: bool) -> dict:
    if mode == "real_guest":
        return {"text": "REAL_GUEST", "tone": "ok",
                "note": "真实 Windows 客体内的 Guest Agent"}
    if mode == "simulated_guest" or simulated:
        return {"text": "SIMULATED_GUEST", "tone": "sim",
                "note": "L02 离屏 Canvas 合成客体；不是真实桌面，也不截宿主屏幕"}
    return {"text": "BROWSER_ONLY", "tone": "warn",
            "note": "独立浏览器入口；没有 Guest Agent，不接收键鼠注入"}


def task_identity(gateway) -> dict[str, Any]:
    if gateway is None:
        return {"task_id": None, "session_id": None, "scopes": [],
                "capability_fp": None, "expires_in_s": None, "lock": None}
    cap = getattr(gateway, "cap", None)
    session = getattr(gateway, "session", None)
    lock = None
    try:
        if session is not None:
            lock = session.lock.holder()
    except Exception:  # noqa: BLE001
        lock = None
    return {
        "task_id": getattr(gateway, "task_id", None),
        "session_id": getattr(session, "session_id", None) if session else None,
        "scopes": list(getattr(gateway, "scopes", ()) or ()),
        "capability_fp": fp(cap.cap_id) if cap else None,
        "expires_in_s": round(cap.expires_at - time.time(), 1) if cap else None,
        "expires_at": (datetime.fromtimestamp(cap.expires_at, timezone.utc)
                       .isoformat(timespec="seconds")) if cap else None,
        "workspace": getattr(gateway, "workspace", None),
        "agent_url": getattr(gateway, "base_url", None),
        "mode": getattr(gateway, "mode", None),
        "transport": getattr(gateway, "transport", None),
        "lock": lock,
    }


def capability_state(gateway) -> dict:
    cap = getattr(gateway, "cap", None) if gateway else None
    if not cap:
        return {"present": False, "expired": False, "expires_in_s": None,
                "scopes": [], "fp": None}
    remaining = round(cap.expires_at - time.time(), 1)
    return {"present": True, "expired": remaining <= 0,
            "expires_in_s": remaining, "expires_at": cap.expires_at,
            "scopes": list(cap.scopes), "fp": fp(cap.cap_id)}


def redact(value):
    """递归去掉凭证字段；用于任何对外 JSON。"""
    if isinstance(value, dict):
        return {key: ("<redacted>" if str(key).lower() in SENSITIVE_KEYS and item
                      else redact(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def state_digest(state: dict) -> str:
    text = json.dumps(redact(state), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
