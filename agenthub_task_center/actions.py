# -*- coding: utf-8 -*-
"""Safe, non-authorising actions.

Three things a page may legitimately do:

* write a **cancel request** file (it is a request, not a state change);
* read a result slice with the recorded hash re-verified;
* hand the operator the exact local command for approve / repair.

Nothing here calls the N02 store, the Controller or ``agenthub-admin.cmd``.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import n02_ledger, paths

SCHEMA = "agenthub.taskcenter.request/1"
MAX_SLICE = 8192
DEFAULT_SLICE = 2048


class ActionRefused(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def cancel_request(config, source, task_id: str, reason: str = "") -> dict:
    """Record an operator's cancel intent; do not touch any task state."""
    task = n02_ledger.lookup(source, task_id=task_id)
    if task is None:
        raise ActionRefused("TASK_NOT_FOUND", "账本中没有该任务：%s" % task_id)
    state = str(task.get("state") or "")
    entry = source.approval_entry or "agenthub-admin.cmd"
    config_arg = (" --config \"%s\"" % source.approval_config_arg) \
        if source.approval_config_arg else ""
    prefix = "%s%s" % (entry, config_arg)
    if state == "RUNNING":
        command = "%s task-reconcile %s" % (prefix, task_id)
        note = ("RUNNING 不能被\"取消\"回退：本地 task-reconcile 只能把它关闭为 UNCERTAIN，"
                "绝不重放。回归前的中间进程请先确认已退出。")
    elif state in ("RECEIVED", "APPROVED"):
        command = "%s task-reject %s --reason \"%s\"" % (
            prefix, task_id, (reason or "operator cancelled from task centre")[:120])
        note = "拒绝会在账本留下 REJECTED 与事件记录；网页只写请求文件。"
    else:
        command = ""
        note = "任务已是终态 %s，无需取消；如需重做请用\"复制需求\"生成新草稿。" % state
    doc = {
        "schema": SCHEMA,
        "kind": "cancel_request",
        "task_id": task_id,
        "source": source.id,
        "state_at_request": state,
        "reason": (reason or "").strip()[:300],
        "requested_at": _iso(),
        "applied": False,
        "required_local_command": command,
        "note": note,
        "rule": "请求文件不是状态变更；只有本地 CLI 才能关闭 RUNNING/APPROVED",
    }
    paths.ensure_dir(config.requests_dir)
    target = Path(config.requests_dir) / ("cancel-%s-%s.json" % (task_id, _stamp()))
    temp = target.with_suffix(".json.tmp")
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    os.replace(temp, target)
    doc["request_file"] = paths.as_posix(target)
    return doc


def approval_card(config, source, task_id: str) -> dict:
    """The read-only summary the page shows before copying the local command."""
    task = n02_ledger.lookup(source, task_id=task_id)
    if task is None:
        raise ActionRefused("TASK_NOT_FOUND", "账本中没有该任务：%s" % task_id)
    from . import model  # local import: model imports this module's siblings only

    approval = model._approval_block(source, task)
    mode = task.get("mode") or "L0"
    return {
        "task_id": task_id,
        "state": task.get("state"),
        "mode": mode,
        "template": task.get("template"),
        "goal": task.get("goal"),
        "constraints": task.get("constraints") or [],
        "allowed_files": task.get("allowed_files") or [],
        "expected_artifacts": task.get("expected_artifacts") or [],
        "required_capabilities": task.get("required_capabilities") or [],
        "budget": task.get("budget") or {},
        "expires_at": task.get("expires_at"),
        "project_id": task.get("project_id"),
        "content_sha256": task.get("content_sha256"),
        "task_key": task.get("task_key"),
        "approval": approval,
        "warning": ("这是只读摘要。批准必须在本地真实控制台输入 \"%s\"；"
                    "网页不代批、不授予预算。" % approval.get("phrase")),
    }


def result_slice(config, source, task_id: str, offset: int = 0,
                 max_bytes: int = DEFAULT_SLICE) -> dict:
    """Read a slice of the exported result and re-verify its recorded hash."""
    task = n02_ledger.lookup(source, task_id=task_id)
    if task is None:
        raise ActionRefused("TASK_NOT_FOUND", "账本中没有该任务：%s" % task_id)
    rel = str(task.get("result_rel_path") or "").replace("\\", "/")
    if not rel:
        raise ActionRefused("RESULT_MISSING", "该任务没有已导出的结果文件")
    candidates = []
    if source.workspace:
        candidates.append(Path(source.workspace) / rel)
    if source.outbox:
        candidates.append(Path(source.outbox) / task_id / Path(rel).name)
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise ActionRefused("RESULT_FILE_MISSING", "结果文件不在预期位置：%s" % rel)
    data = target.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    expected = str(task.get("result_sha256") or "")
    limit = max(64, min(int(max_bytes or DEFAULT_SLICE), MAX_SLICE))
    start = max(0, min(int(offset or 0), len(data)))
    chunk = data[start:start + limit]
    text = chunk.decode("utf-8", errors="replace")
    if start + limit < len(data):
        cut = text.rfind("\n")
        if cut > 0:
            text = text[:cut + 1]
    return {
        "schema": "agenthub.taskcenter.result/1",
        "task_id": task_id,
        "path": paths.as_posix(target),
        "offset": start,
        "next_offset": start + len(chunk),
        "total_bytes": len(data),
        "returned_bytes": len(chunk),
        "text": text,
        "sha256": actual,
        "expected_sha256": expected,
        "verified": bool(expected) and actual == expected,
        "state": task.get("state"),
        "status": task.get("result_status"),
        "controller_status": task.get("controller_status"),
    }
