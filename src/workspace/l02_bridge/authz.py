"""L02 授权闸门：复用 K04 的 SQLite 两步授权存储，换成 L02 动作目录。

规则与 K04 一致：request() 产出 6 位 confirm_code（只回操作者终端），
grant() 必须回填该码；consume() 绑定 action+target、限时、一次性。
紧急停止属于安全动作，不需要授权，但必须留痕。
"""
from __future__ import annotations

import secrets
import time

from agenthub_ws.authz import Approval, ApprovalError, ApprovalStore, DEFAULT_TTL

L02_ACTIONS = (
    "workspace.session.start",
    "guest.app.launch",
    "guest.file.put",
    "guest_agent.start",
    "guest_agent.stop",
)

# 人类必须确认的动作（其余动作只走 capability scope）
HUMAN_REQUIRED = ("workspace.session.start", "guest.app.launch", "guest.file.put")


class L02ApprovalStore(ApprovalStore):
    def request(self, action: str, target: str, reason: str = "",
                ttl: float = DEFAULT_TTL) -> dict:
        if action not in L02_ACTIONS:
            raise ApprovalError("'%s' is not an L02 approvable action" % action)
        now = time.time()
        approval_id = "ap_" + secrets.token_hex(4)
        code = f"{secrets.randbelow(1000000):06d}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO approvals (approval_id, action, target, state, confirm_code,"
                " created_at, expires_at, reason) VALUES (?,?,?,?,?,?,?,?)",
                (approval_id, action, target, "pending", code, now, now + ttl, reason),
            )
            self._conn.commit()
            self.audit("approval_request", {"id": approval_id, "action": action,
                                            "target": target})
        return {
            "approval_id": approval_id, "action": action, "target": target,
            "confirm_code": code, "expires_at": now + ttl, "state": "pending",
            "hint": "把 confirm_code 交给人工；模型不得自行 grant。",
        }

    def consume(self, action: str, target: str) -> Approval:
        return super().consume(action, target)
