"""主机侧授权闸门 (K04 Phase 2/3).

规则：
- 任何"改变真实虚拟机状态"的操作（启动/停止/挂起/快照/客户机代理重启）都必须持有
  一次性、限时、绑定目标的授权记录。
- 授权分两步：request() 生成记录并返回 6 位确认码（由人看到）；grant() 必须回填该码。
  这样"模型自己写代码批自己"在物理上做不到 —— 确认码只出现在人机界面。
- consume() 校验 action+target 一致、未过期、未使用，然后一次性作废。
- 紧急停止属于安全动作：允许在会话租约内直接执行，但必须留痕，且默认只断连不关机。
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_TTL = 900  # 15 分钟，人工确认窗口

MUTATING_ACTIONS = (
    "vm.start",
    "vm.stop",
    "vm.suspend",
    "vm.reset",
    "vm.snapshot.create",
    "vm.snapshot.revert",
    "guest_agent.start",
    "guest_agent.stop",
)


class ApprovalRequired(Exception):
    def __init__(self, action: str, target: str, pending: list[dict] | None = None):
        self.action = action
        self.target = target
        self.pending = pending or []
        super().__init__(
            f"action '{action}' on '{target}' requires explicit human authorization "
            f"(run `approve request --action {action} --target {target}`)"
        )


class ApprovalError(Exception):
    pass


@dataclass
class Approval:
    approval_id: str
    action: str
    target: str
    state: str
    created_at: float
    expires_at: float
    reason: str
    used_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "action": self.action,
            "target": self.target,
            "state": self.state,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "reason": self.reason,
            "used_at": self.used_at,
        }


SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    state TEXT NOT NULL,
    confirm_code TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    reason TEXT DEFAULT '',
    used_at REAL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    event TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class ApprovalStore:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._lock = threading.RLock()  # audit() 会在持锁时再次取锁，必须可重入
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    # ---- approvals -------------------------------------------------------
    def request(self, action: str, target: str, reason: str = "", ttl: float = DEFAULT_TTL) -> dict:
        if action not in MUTATING_ACTIONS:
            raise ApprovalError(f"'{action}' is not a mutating action and needs no approval")
        now = time.time()
        approval_id = "ap_" + secrets.token_hex(4)
        code = f"{secrets.randbelow(1000000):06d}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO approvals (approval_id, action, target, state, confirm_code, created_at, expires_at, reason)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (approval_id, action, target, "pending", code, now, now + ttl, reason),
            )
            self._conn.commit()
            self.audit("approval_request", {"id": approval_id, "action": action, "target": target})
        return {
            "approval_id": approval_id,
            "action": action,
            "target": target,
            "confirm_code": code,
            "expires_at": now + ttl,
            "state": "pending",
            "hint": "把 confirm_code 交给人工，由人执行 grant；模型不得自行 grant。",
        }

    def grant(self, approval_id: str, code: str) -> Approval:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT approval_id, action, target, state, confirm_code, created_at, expires_at, reason, used_at"
                " FROM approvals WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise ApprovalError("unknown approval id")
            state, stored_code = row[3], row[4]
            if state != "pending":
                raise ApprovalError(f"approval state is '{state}', not pending")
            if float(row[6]) < now:
                raise ApprovalError("approval expired")
            if not secrets.compare_digest(str(code), str(stored_code)):
                raise ApprovalError("confirm code mismatch")
            self._conn.execute("UPDATE approvals SET state='granted' WHERE approval_id=?", (approval_id,))
            self._conn.commit()
            self.audit("approval_grant", {"id": approval_id, "action": row[1], "target": row[2]})
            return Approval(row[0], row[1], row[2], "granted", float(row[5]), float(row[6]), row[7] or "", None)

    def deny(self, approval_id: str, why: str = "") -> None:
        with self._lock:
            self._conn.execute("UPDATE approvals SET state='denied' WHERE approval_id=?", (approval_id,))
            self._conn.commit()
            self.audit("approval_deny", {"id": approval_id, "why": why})

    def consume(self, action: str, target: str) -> Approval:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT approval_id, action, target, state, created_at, expires_at, reason FROM approvals"
                " WHERE action=? AND target=? AND state='granted' AND expires_at>=?"
                " ORDER BY created_at DESC LIMIT 1",
                (action, target, now),
            ).fetchone()
            if row is None:
                pending = [
                    a.to_dict()
                    for a in self._list_locked(("pending", "granted"))
                    if a.action == action and a.target == target
                ]
                raise ApprovalRequired(action, target, pending)
            self._conn.execute("UPDATE approvals SET state='used', used_at=? WHERE approval_id=?", (now, row[0]))
            self._conn.commit()
            self.audit("approval_used", {"id": row[0], "action": action, "target": target})
            return Approval(row[0], row[1], row[2], "used", float(row[4]), float(row[5]), row[6] or "", now)

    def pending(self) -> list[Approval]:
        return self._list_locked(("pending", "granted"))

    def _list_locked(self, states) -> list[Approval]:
        q = ",".join("?" for _ in states)
        rows = self._conn.execute(
            f"SELECT approval_id, action, target, state, created_at, expires_at, reason, used_at"
            f" FROM approvals WHERE state IN ({q}) ORDER BY created_at DESC",
            tuple(states),
        ).fetchall()
        return [Approval(r[0], r[1], r[2], r[3], float(r[4]), float(r[5]), r[6] or "", r[7]) for r in rows]

    # ---- audit -----------------------------------------------------------
    def audit(self, event: str, payload: dict | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit (at, event, payload) VALUES (?,?,?)",
                (time.time(), event, json.dumps(payload or {}, ensure_ascii=False)),
            )
            self._conn.commit()

    def audit_tail(self, n: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, event, payload FROM audit ORDER BY id DESC LIMIT ?", (n,)
            ).fetchall()
        out = []
        for at, event, payload in rows:
            try:
                body = json.loads(payload)
            except json.JSONDecodeError:
                body = {"raw": payload}
            out.append({"at": at, "event": event, "payload": body})
        return out

    def close(self) -> None:
        self._conn.close()
