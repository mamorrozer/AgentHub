"""任务锁、紧急停止与失联保护。

三层保护彼此独立：
1. 任务锁（TaskLock）：同一 task 同时只允许一个会话驱动桌面；
2. 紧急停止（StopFlag）：会话级 / 任务级 stop 文件，任一步动作前检查；
3. 失联保护（LinkGuard）：最后成功心跳超过阈值，停止后续动作并标记 lost_link。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .errors import LockContended, Stopped


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TaskLock:
    def __init__(self, path, *, task_id: str, session_id: str, ttl_seconds: int = 300):
        self.path = Path(path)
        self.task_id = task_id
        self.session_id = session_id
        self.ttl = int(ttl_seconds)
        self.held = False

    def _payload(self) -> dict:
        return {"schema": "agenthub.cu.task-lock/1", "task_id": self.task_id,
                "session_id": self.session_id, "pid": os.getpid(),
                "host": os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME"),
                "acquired_at": _now_iso(), "heartbeat_at": _now_iso(),
                "ttl_seconds": self.ttl}

    def try_acquire(self) -> tuple[bool, dict | None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = self.holder()
            age = self.age_seconds()
            stale_ttl = int((holder or {}).get("ttl_seconds") or self.ttl)
            if holder and age is not None and age > stale_ttl:
                stale = self.path.with_suffix(".stale-%d" % int(time.time() * 1000))
                try:
                    os.replace(self.path, stale)
                except OSError:
                    return False, holder
                try:
                    handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    return False, self.holder()
                else:
                    os.close(handle)
                self._write()
                return True, None
            return False, holder
        os.close(handle)
        self._write()
        return True, None

    def _write(self):
        self.held = True
        self.path.write_text(json.dumps(self._payload(), ensure_ascii=False, indent=2),
                             encoding="utf-8")

    def acquire_or_raise(self) -> None:
        acquired, holder = self.try_acquire()
        if not acquired:
            raise LockContended("TASK_LOCK_HELD",
                                "任务锁已被会话 %s 持有" % (holder or {}).get("session_id"),
                                holder=holder)

    def heartbeat(self) -> bool:
        if not self.held:
            return False
        payload = self._payload()
        payload["acquired_at"] = (self.holder() or {}).get("acquired_at") or payload["acquired_at"]
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        return True

    def release(self) -> bool:
        if not self.held:
            return False
        holder = self.holder()
        if holder and holder.get("session_id") != self.session_id:
            self.held = False
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        self.held = False
        return True

    def holder(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def age_seconds(self) -> float | None:
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return None


class StopFlag:
    def __init__(self, session_path, task_path=None, *, session_id: str, task_id: str):
        self.session_path = Path(session_path)
        self.task_path = Path(task_path) if task_path else None
        self.session_id = session_id
        self.task_id = task_id

    def set(self, *, scope: str = "session", reason: str = "manual_stop") -> dict:
        target = self.task_path if scope == "task" and self.task_path else self.session_path
        payload = {"schema": "agenthub.cu.stop/1", "scope": scope,
                   "session_id": self.session_id, "task_id": self.task_id,
                   "reason": reason, "at": _now_iso(), "pid": os.getpid()}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload | {"path": str(target)}

    def clear(self, *, scope: str = "session") -> bool:
        target = self.task_path if scope == "task" and self.task_path else self.session_path
        try:
            target.unlink()
            return True
        except FileNotFoundError:
            return False

    def check(self) -> dict | None:
        for path in (self.session_path, self.task_path):
            if path and path.is_file():
                try:
                    return json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return {"scope": "unknown", "reason": "malformed_stop_flag",
                            "path": str(path)}
        return None

    def require_clear(self, *, action: str) -> None:
        flag = self.check()
        if flag:
            raise Stopped("STOPPED", "紧急停止已置位（%s），拒绝 %s"
                          % (flag.get("reason"), action), flag=flag)


class LinkGuard:
    """失联保护：自最后一次成功操作起超过阈值即停止。"""

    def __init__(self, *, timeout_seconds: float = 90.0, clock=time.monotonic):
        self.timeout = float(timeout_seconds)
        self.clock = clock
        self.last_ok = self.clock()
        self.lost = False

    def touch(self) -> None:
        self.last_ok = self.clock()
        self.lost = False

    def idle_seconds(self) -> float:
        return self.clock() - self.last_ok

    def check(self) -> None:
        if self.lost:
            raise Stopped("LINK_LOST", "后端连接已失效，需重新建立会话")
        if self.idle_seconds() > self.timeout:
            self.lost = True
            raise Stopped("LINK_TIMEOUT", "超过 %.0fs 无成功操作，判定失联" % self.timeout)

    def snapshot(self) -> dict:
        return {"idle_seconds": round(self.idle_seconds(), 1),
                "timeout_seconds": self.timeout, "lost": self.lost}
