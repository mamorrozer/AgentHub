"""Read-only time/epoch availability hints, never an execution authorization.

The ledger's APPROVED state is historical fact. It cannot imply that its
time-bounded, epoch-bound approval is still usable. Execution always rechecks
the complete binding/content/policy in N02; this projection never writes state.
"""
from __future__ import annotations

from datetime import datetime, timezone
import sqlite3

from . import n02_ledger


def next_step(code: str) -> str:
    if code in ("APPROVAL_EXPIRED", "DRAFT_EXPIRED"):
        return "有效期已结束；保留原任务与历史，复制需求创建新草稿，再由本人审批。"
    if code.startswith("AUTHORIZATION_EPOCH") or code == "LEGACY_APPROVAL_NOT_EXECUTABLE":
        return "数据根的授权纪元不可用或已经恢复/变更；先核对数据根并完成受支持的迁移，再创建新任务和本人审批。恢复不恢复旧执行授权。"
    if code == "TASK_TERMINAL":
        return "任务已是终态；可查询结果、历史及导出。如需重做，复制需求创建新草稿。"
    if code in ("ALREADY_EXECUTED", "UNCERTAIN_NO_REPLAY"):
        return "此任务不重放；查询结果、历史及导出。如需重做，创建新任务并由本人重新审批。"
    if code in ("RUNNING_ORPHANED", "EXECUTION_IN_PROGRESS_NO_REPLAY"):
        return "任务已开始且不重放；先检查执行进程与历史。确认中断后，由本人对账关闭为 UNCERTAIN。"
    if code == "APPROVAL_REQUIRED":
        return "在此安装对应的本地真实终端审批；审批写入账本后可用 task-status 回读，网页不会代批。"
    if code in ("TIME_AND_EPOCH_VALID", "APPROVED_AND_STABLE"):
        return "时间与纪元预检通过；执行入口仍会重新验证审批绑定、内容、策略和纪元，不保证执行已获准。"
    return "暂不能确认执行条件；核对 task-status 的校验码、当前安装与数据根，禁止绕过授权。"


def availability(source, task: dict) -> dict:
    """Project revocation/expiry without opening the writing Config/TaskStore."""
    def result(ok, code, detail=""):
        return {"ok": ok, "code": code, "detail": detail,
                "next_step": next_step(code), "execution_authorized": False,
                "scope": "read-only time/epoch precheck; execution revalidates all bindings"}

    state = task.get("state")
    if state not in ("RECEIVED", "APPROVED"):
        code = "TASK_TERMINAL" if state in (
            "SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED", "INVALIDATED") else "TASK_NOT_PENDING"
        return result(False, code)
    if state == "APPROVED" and not task.get("approval_digest"):
        return result(False, "APPROVAL_UNBOUND", "approval digest missing")
    now = datetime.now(timezone.utc)
    fields = [("expires_at", "DRAFT_EXPIRED")]
    if state == "APPROVED":
        fields.insert(0, ("approval_expires_at", "APPROVAL_EXPIRED"))
    for field, expired_code in fields:
        try:
            expires = datetime.fromisoformat(str(task.get(field) or "").replace("Z", "+00:00"))
            if expires.tzinfo is None:
                return result(False, "EXPIRY_UNVERIFIED", field)
            if expires <= now:
                return result(False, expired_code, str(task[field]))
        except (TypeError, ValueError):
            return result(False, "EXPIRY_UNVERIFIED", field)
    ledger = getattr(source, "ledger", None)
    if not ledger:
        return result(False, "AUTHORIZATION_EPOCH_UNVERIFIED", "ledger unavailable")
    connection = None
    try:
        # This pure product gate accepts the ledger path and a query-only
        # connection. Constructing n02.config.Config would create directories.
        from src.n02 import epoch_gate
        connection, mode = n02_ledger.open_read_only(ledger)
        if mode != "ro":
            return result(False, "AUTHORIZATION_EPOCH_UNVERIFIED", "live ledger unavailable")
        gate = epoch_gate.check_task(task, ledger, conn=connection)
        if not gate.get("ok"):
            return result(False, gate["code"], gate.get("detail") or "")
        if (gate.get("epoch") or {}).get("code") == "UNMANAGED":
            return result(False, "AUTHORIZATION_EPOCH_UNVERIFIED", "unmanaged root")
    except (n02_ledger.LedgerError, OSError, TypeError, ValueError, ImportError, sqlite3.Error) as exc:
        return result(False, "AUTHORIZATION_EPOCH_UNVERIFIED", str(exc))
    finally:
        if connection is not None:
            connection.close()
    return result(True, "APPROVAL_REQUIRED" if state == "RECEIVED" else "TIME_AND_EPOCH_VALID")
