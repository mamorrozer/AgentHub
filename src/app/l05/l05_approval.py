# -*- coding: utf-8 -*-
"""Budget grant approval — manual console channel only.

There is no HTTP path that can add quota.  The sequence is:

1. the Panel records a *pending* request (ledger untouched);
2. the owner runs ``agenthub-admin.cmd budget-approve <id>`` in a real console;
3. the CLI re-reads the request under a cross-process lock, moves it to
   ``granting`` exactly once, calls ``quota.grant`` and records the ledger
   before/after.

``/api/l05/settings/grant`` and ``/api/l05/budget/approve`` both return 410.
The approval identity is the OS account running the console process, not an
``approved_by`` string supplied by the caller.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone

from . import l05_core, l05_paths, l05_probe

CLIENTS = {"codex", "deepseek", "doubao", "workbuddy", "opencode", "antigravity"}
MAX_PER_REQUEST = 5
EXPIRE_MINUTES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def owner_name() -> str:
    doc = l05_core.read_json(l05_paths.policy_path(), {})
    configured = str(doc.get("owner") or "").strip()
    if not configured or configured == "current-windows-user":
        return l05_core.current_user()
    return configured


def _load() -> dict:
    doc = l05_core.read_json(l05_paths.approvals_path(), {})
    if not isinstance(doc, dict):
        doc = {}
    doc.setdefault("schema", "agenthub.l05.approvals/1")
    doc.setdefault("requests", [])
    return doc


def _save(doc: dict) -> None:
    doc["updated_at"] = l05_core.now_iso()
    l05_core.write_json(l05_paths.approvals_path(), doc)


def _lock_path():
    return l05_paths.state_dir() / "approvals.lock"


def _create_request_locked(project: str, client: str, amount: int, requested_by: str,
                   role: str = "execute") -> dict:
    if l05_probe._project_bounds(project) is None:
        raise ValueError("项目不在 L05 授权数据区")
    client = str(client or "").strip().lower()
    if client not in CLIENTS:
        raise ValueError("该客户端不支持预算申请: %s" % (client or "(空)"))
    amount = int(amount or 0)
    if amount < 1 or amount > MAX_PER_REQUEST:
        raise ValueError("单次申请范围是 1–%d 次" % MAX_PER_REQUEST)
    role = str(role or "execute").strip().lower()
    if role not in ("execute", "plan", "review"):
        raise ValueError("role 只能是 execute/plan/review")
    doc = _load()
    request_id = "BR-" + _now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)
    phrase = "批准 %s %s %d 次" % (project, client, amount)
    item = {
        "id": request_id, "project": project, "client": client, "role": role,
        "amount": amount, "requested_by": str(requested_by or "l05-panel"),
        "requested_at": _now().isoformat(timespec="seconds"),
        "expires_at": (_now() + timedelta(minutes=EXPIRE_MINUTES)).isoformat(timespec="seconds"),
        "status": "pending", "confirm_phrase": phrase,
        "channel": "manual-cli",
    }
    doc["requests"].append(item)
    doc["requests"] = doc["requests"][-200:]
    _save(doc)
    l05_core.audit("budget_request", "%s:%s" % (project, client), "ok",
                   detail={"amount": amount, "request_id": request_id})
    return {"schema": "agenthub.l05.budget-request/1", "request": {
        "id": request_id, "project": project, "client": client, "role": role,
        "amount": amount, "expires_at": item["expires_at"],
        "confirm_phrase": phrase, "status": "pending"},
        "approval_code": None,
        "note": ("尚未写入账本。请在真实控制台运行 "
                 "agenthub-admin.cmd budget-approve %s 并输入确认短语。" % request_id)}


def create_request(project: str, client: str, amount: int, requested_by: str,
                   role: str = "execute") -> dict:
    with l05_core.process_lock(_lock_path()):
        return _create_request_locked(project, client, amount, requested_by, role)


def list_requests() -> dict:
    doc = _load()
    now = _now()
    rows = []
    for item in doc.get("requests") or []:
        status = str(item.get("status") or "pending")
        try:
            expired = now > datetime.fromisoformat(item.get("expires_at"))
        except (TypeError, ValueError):
            expired = False
        if status == "pending" and expired:
            status = "expired"
        rows.append({k: item.get(k) for k in (
            "id", "project", "client", "role", "amount", "requested_by",
            "requested_at", "expires_at", "status", "confirm_phrase",
            "approved_by", "approved_at", "ledger_before", "ledger_after",
            "grant_id")})
        rows[-1]["status"] = status
    pending = [r for r in rows if r["status"] == "pending"]
    return {"schema": "agenthub.l05.approvals/1", "pending": pending,
            "requests": rows[-20:][::-1], "owner": owner_name(),
            "channel": "manual-cli", "panel_approval": "REMOVED_410"}


def _limit(rows, client, role):
    for bucket in rows or []:
        if bucket.get("client") == client and bucket.get("role") == role:
            return bucket.get("limit")
    return None


def _snapshot(project):
    try:
        return l05_core.mod("quota").snapshot(project).get("buckets") or []
    except Exception:  # noqa: BLE001
        return []


def _console_kind() -> str:
    """How this process proves a real local approval.

    ``AGENTHUB_APPROVAL_TEST=1`` is *not* a trust boundary on its own: it is
    honored only inside an explicitly isolated test data root, and the request
    is stamped ``console_kind=TEST_HARNESS`` so no production reader can mistake
    it for a human TTY approval.  On a production root the flag changes nothing
    and a non-TTY caller is still refused.
    """
    if os.environ.get("AGENTHUB_APPROVAL_TEST") == "1" \
            and os.environ.get("AGENTHUB_DATA_ROOT_MODE") == "test" \
            and os.environ.get("AGENTHUB_TEST_DATA_ROOT"):
        from agenthub_data_root import _test_root, app_root
        _test_root(app_root())
        return "TEST_HARNESS"
    if not sys.stdin.isatty():
        raise PermissionError("预算审批必须从真实控制台运行 agenthub-admin.cmd；"
                              "HTTP 不能作为审批通道")
    return "TTY"


def _require_console() -> str:
    """Proof of a real local approval: an interactive console + OS account."""
    _console_kind()
    return l05_core.current_user()


def approve_cli(request_id: str, confirm_text: str) -> dict:
    actor = _require_console()
    expected_by = owner_name()
    if str(actor) != expected_by:
        raise PermissionError("审批人必须是本机 owner 账户: %s（当前 %s）"
                              % (expected_by, actor))
    with l05_core.process_lock(_lock_path()):
        doc = _load()
        item = next((r for r in doc.get("requests") or []
                     if r.get("id") == request_id), None)
        if item is None:
            raise ValueError("审批请求不存在")
        status = str(item.get("status") or "pending")
        if status == "approved":
            return {"schema": "agenthub.l05.budget-approval/1", "ok": True,
                    "request_id": request_id, "idempotent": True,
                    "project": item.get("project"), "client": item.get("client"),
                    "role": item.get("role"), "granted": item.get("amount"),
                    "approved_by": item.get("approved_by"),
                    "ledger_before": item.get("ledger_before"),
                    "ledger_after": item.get("ledger_after"),
                    "note": "该请求已结算；本次没有再次调用 quota.grant。"}
        if status in ("granting", "grant_uncertain"):
            raise RuntimeError("GRANT_IN_FLIGHT_OR_UNCERTAIN: 该请求已进入账本提交，"
                               "不得重复审批；请先核对 SQLite 账本")
        if status != "pending":
            raise ValueError("审批请求状态不是 pending: %s" % status)
        try:
            if _now() > datetime.fromisoformat(item.get("expires_at")):
                item["status"] = "expired"
                _save(doc)
                raise ValueError("审批请求已过期")
        except TypeError as exc:
            raise ValueError("审批请求时间无效") from exc
        phrase = str(item.get("confirm_phrase") or "")
        if str(confirm_text or "").strip() != phrase:
            raise PermissionError("确认短语必须完全一致：%s" % phrase)

        project = str(item["project"])
        client = str(item["client"])
        role = item.get("role") or "execute"
        amount = int(item.get("amount") or 0)
        before_rows = _snapshot(project)
        before_limit = _limit(before_rows, client, role)

        grant_id = "G-" + secrets.token_hex(8)
        item["status"] = "granting"
        item["grant_id"] = grant_id
        item["granting_at"] = _now().isoformat(timespec="seconds")
        item["approved_by"] = actor
        item["approval_channel"] = "console"
        item["console_kind"] = _console_kind()
        _save(doc)

        try:
            result = l05_core.mod("quota").grant(project, client, role, amount)
        except Exception as exc:  # noqa: BLE001
            item["status"] = "grant_uncertain"
            item["grant_error"] = "%s: %s" % (type(exc).__name__, exc)
            _save(doc)
            l05_core.audit("budget_approve", "%s:%s" % (project, client), "uncertain",
                           detail={"request_id": request_id, "by": actor,
                                   "error": item["grant_error"]})
            raise RuntimeError("账本提交结果不确定，已停止自动重试: %s" % item["grant_error"])

        after_rows = result.get("budget", {}).get("buckets") or _snapshot(project)
        after_limit = _limit(after_rows, client, role)
        item["status"] = "approved"
        item["approved_at"] = _now().isoformat(timespec="seconds")
        item["ledger_before"] = before_limit
        item["ledger_after"] = after_limit
        item["ledger_committed"] = True
        _save(doc)
        l05_core.audit("budget_approve", "%s:%s" % (project, client), "ok",
                       detail={"amount": amount, "request_id": request_id,
                               "approved_by": actor, "before": before_limit,
                               "after": after_limit, "grant_id": grant_id})
        return {"schema": "agenthub.l05.budget-approval/1", "ok": True,
                "request_id": request_id, "project": project, "client": client,
                "role": role, "granted": amount, "approved_by": actor,
                "channel": "console", "console_kind": item.get("console_kind"),
                "grant_id": grant_id,
                "ledger_before": before_limit, "ledger_after": after_limit,
                "budget": after_rows,
                "note": "经本机控制台人工审批后调用核心 quota.grant 一次。"}


def reject_cli(request_id: str, reason: str) -> dict:
    actor = _require_console()
    if str(actor) != owner_name():
        raise PermissionError("拒绝人必须是本机 owner 账户")
    with l05_core.process_lock(_lock_path()):
        doc = _load()
        item = next((r for r in doc.get("requests") or []
                     if r.get("id") == request_id), None)
        if item is None:
            raise ValueError("审批请求不存在")
        if item.get("status") != "pending":
            raise ValueError("审批请求状态不是 pending: %s" % item.get("status"))
        item["status"] = "rejected"
        item["approved_by"] = actor
        item["rejected_at"] = _now().isoformat(timespec="seconds")
        item["reject_reason"] = str(reason or "")
        _save(doc)
        l05_core.audit("budget_reject", item.get("project") or "", "ok",
                       detail={"request_id": request_id, "by": actor,
                               "reason": reason})
        return {"ok": True, "request_id": request_id, "status": "rejected",
                "note": "已拒绝；账本未变。"}


def pending_rows() -> list:
    return list_requests().get("pending") or []
