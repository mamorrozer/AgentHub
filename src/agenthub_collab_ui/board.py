# -*- coding: utf-8 -*-
"""The board: one row per task, six user-facing states, filters and facets.

Everything numeric here comes from AC05: receipts, packs and ``checks``.  The
only thing this module decides is *how a human should read it* — that is, the
six states, the friendly labels and the "what do I do next" hint.  If a fact is
missing, the row says so; it is never filled in by guessing.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import SCHEMA_BOARD, STATE_HINT, STATE_LABEL, MODE_LABEL, source

CAP_RE = re.compile(r"^(?:capability|能力需求|能力)\s*[:=]\s*(.+)$", re.I)

# What an operator should do about the codes AC05 is most likely to return.
CODE_HINT = {
    "TASK_ID_MATCH": "回传里的任务编号和清单不一致：确认是不是贴错了对话的结果。",
    "BASELINE_DRIFT_AT_IMPORT": "打包之后工作区又变了：重新生成任务包，再立刻导入；或者改用冻结快照。",
    "BASELINE_MISMATCH": "执行者声明的基线不是本任务的基线：可能用错了任务包。",
    "OWNERSHIP_VIOLATION": "回传改动超出了可写范围：先查清单范围写错，还是文件被挪了。",
    "READ_ONLY_WRITE": "改到了只读的输入/基线：这是硬违规，回传不能采纳。",
    "SCOPE_VIOLATION": "交付落在观察范围之外：确认路径后修清单，不要放宽范围。",
    "ARTIFACT_MISSING": "声明的交付文件在磁盘上找不到。",
    "ARTIFACT_HASH_MISMATCH": "文件存在，但重算哈希与声明不一致。",
    "HASH_DECLARATION_UNTRUSTED": "声明的哈希不是 64 位十六进制：拒绝，不要“补一个看起来对的”。",
    "EVIDENCE_MISSING": "没有任何一件交付能通过哈希重算。",
    "TESTS_ABSENT": "回传没有 tests 块：本地没有可复核的测试证据。",
    "TEST_FAILED": "执行者自己的测试退出码不是 0。",
    "REVIEW_REQUIRED_MISSING": "这个验证等级要求独立复审，但回传里没有。",
    "REVIEW_NOT_INDEPENDENT": "复审者和执行者是同一个人：不算独立复审。",
    "REVIEW_BINDING_MISMATCH": "复审没有绑定到这次交付的摘要。",
    "LOW_CONFIDENCE_MARKDOWN_REFUSED": "只有散文报告：让执行者回传 JSON 或带 JSON 块的 md。",
    "STATUS_INVALID": "状态词不在允许集合里：在清单里加映射，不要让工具猜。",
    "SNAPSHOT_REQUIRED": "清单声明了证据快照，但还没有归档。",
    "SNAPSHOT_INTEGRITY": "快照文件被改动过：这份历史回执作废，重新冻结。",
    "LOCAL_DEP_UNSATISFIED": "前置任务还没有成功回传。",
    "EXTERNAL_DEP_OPEN": "外部依赖仍是 OPEN。",
}


def _capability(task: dict) -> str:
    for line in task.get("constraints") or []:
        found = CAP_RE.match(str(line).strip())
        if found:
            return found.group(1).strip()
    return ""


def _prompt_file(project: dict, task_id: str) -> Path:
    root = source.paths_mod.require_root()
    return (Path(root) / "batches" / source.modules()["util"].slug(project["project_id"])
            / "prompts" / ("%s.md" % task_id))


def _annotation_view(project: dict, task_id: str) -> dict:
    items = project["annotations"].get(task_id) or []
    closed = False
    closed_reason = ""
    reviews = []
    for item in items:
        kind = str(item.get("kind") or "")
        if kind == "closed":
            closed, closed_reason = True, str(item.get("reason") or "")
        elif kind == "reopen":
            closed, closed_reason = False, ""
        elif kind == "review":
            reviews.append(item)
    return {"closed": closed, "closed_reason": closed_reason,
            "reviews": reviews,
            "independent_review": bool(reviews),
            "count": len(items)}


def _dep_blockers(task: dict, receipts_index: dict) -> list[dict]:
    blockers = []
    for dep in task.get("depends_on") or []:
        receipt = receipts_index.get(dep)
        if not receipt or not receipt.get("success"):
            blockers.append({"code": "LOCAL_DEP_UNSATISFIED", "task_id": dep,
                             "state": (receipt or {}).get("state") or "NO_RESULT"})
    for item in task.get("external_dependencies") or []:
        if str(item.get("state")) == "OPEN":
            blockers.append({"code": "EXTERNAL_DEP_OPEN", "ref": item.get("ref")})
    return blockers


def _receipt_view(receipt: dict | None) -> dict:
    if not receipt:
        return {"present": False, "state": "", "success": False, "imported_at": "",
                "binding": "", "fatal": [], "warnings": [], "verified": 0, "total": 0,
                "review": {"present": False, "independent": False, "verdict": ""},
                "artifacts_verified": 0, "delivery_digest": ""}
    counts = (receipt.get("facts") or {}).get("counts") or {}
    artifacts = receipt.get("artifacts") or []
    review = receipt.get("review") or {}
    return {
        "present": True, "state": receipt.get("state"),
        "success": bool(receipt.get("success")),
        "imported_at": receipt.get("imported_at") or "",
        "binding": (receipt.get("baseline") or {}).get("binding") or "",
        "fatal": list(receipt.get("fatal") or []),
        "warnings": list(receipt.get("warnings") or []),
        "verified": int(counts.get("VERIFIED_EVIDENCE") or 0),
        "total": len(artifacts),
        "artifacts_verified": sum(1 for row in artifacts if row.get("verified")),
        "review": {"present": bool(review.get("present")),
                   "independent": bool(review.get("independent")),
                   "verdict": str(review.get("verdict") or "")},
        "delivery_digest": receipt.get("delivery_digest") or "",
        "receipt_id": receipt.get("receipt_id") or "",
        "status_declared": receipt.get("status_declared") or "",
        "status_class": receipt.get("status_class") or "",
        "source_schema": receipt.get("source_schema") or "",
        "source_status": receipt.get("source_status") or "",
        "mode": receipt.get("mode") or "",
        "write_authority": receipt.get("write_authority") or "",
        "product_acceptance": receipt.get("product_acceptance") or "",
        "checks_passed": sum(1 for c in receipt.get("checks") or [] if c.get("ok")),
        "checks_total": len(receipt.get("checks") or []),
        "fatal_checks": [c for c in receipt.get("checks") or []
                          if not c.get("ok") and c.get("severity") == "fatal"][:8],
        "warning_checks": [c for c in receipt.get("checks") or []
                            if not c.get("ok") and c.get("severity") == "warn"][:8],
    }


def _state_of(task: dict, receipt: dict | None, blockers: list, annot: dict,
              prompt_issued: bool) -> str:
    if annot["closed"]:
        return "closed"
    if receipt and receipt.get("success"):
        independent = bool((receipt.get("review") or {}).get("independent")) or \
            bool(annot["independent_review"])
        return "pending_acceptance" if independent else "returned"
    if receipt and receipt.get("state") in ("REJECTED_BY_CHECK", "PARTIAL",
                                            "BLOCKED_BY_EXECUTOR", "NOT_RUN"):
        return "in_progress"
    if blockers:
        return "waiting_dependency"
    if prompt_issued:
        return "in_progress"
    return "not_started"


def _next_step(state: str, receipt: dict | None, mode: str) -> dict:
    if state == "closed":
        return {"action": "reopen", "label": "重新打开"}
    if state == "pending_acceptance":
        return {"action": "close", "label": "确认关闭"}
    if state == "returned":
        return {"action": "attach_review", "label": "挂独立复审"}
    if mode == "backfill":
        return {"action": "import", "label": "导入历史结果"}
    if state == "waiting_dependency":
        return {"action": "wait", "label": "等前置任务"}
    if state == "in_progress" and receipt:
        return {"action": "import", "label": "重新导入"}
    if state == "in_progress":
        return {"action": "copy_prompt", "label": "再复制一次提示词"}
    return {"action": "copy_prompt", "label": "复制提示词"}


def _flags(task: dict, receipt_view: dict, blockers: list, annot: dict) -> list[dict]:
    out = []
    if blockers:
        out.append({"code": "DEPENDENCY", "severity": "warning", "title": "依赖未满足",
                    "detail": "；".join("%s → %s" % (b.get("task_id") or b.get("ref"),
                                                   b.get("state") or b.get("code"))
                                       for b in blockers)})
    for code in receipt_view.get("fatal") or []:
        out.append({"code": code, "severity": "error", "title": "导入被拒",
                    "detail": CODE_HINT.get(code.split(":", 1)[0],
                                            "这条检查没有通过；细节见回执。")})
    for check in receipt_view.get("fatal_checks") or []:
        code = str(check.get("code") or "")
        if code.split(":", 1)[0] in (receipt_view.get("fatal") or []):
            continue
        out.append({"code": code, "severity": "error", "title": "未通过的检查",
                    "detail": CODE_HINT.get(code.split(":", 1)[0],
                                            str(check.get("detail") or "")), })
    for check in receipt_view.get("warning_checks") or []:
        code = str(check.get("code") or "")
        out.append({"code": code, "severity": "warning", "title": "提醒",
                    "detail": CODE_HINT.get(code.split(":", 1)[0],
                                            str(check.get("detail") or ""))})
    if receipt_view.get("present") and not receipt_view.get("verified"):
        out.append({"code": "NO_VERIFIED_EVIDENCE", "severity": "warning",
                    "title": "没有可复算的证据",
                    "detail": "回执里没有任何一件交付能与声明的哈希对上。"})
    if task["mode"] == "dispatch" and not annot["closed"] and not receipt_view.get("present"):
        if not (task.get("acceptance") or []):
            out.append({"code": "NO_ACCEPTANCE", "severity": "error",
                        "title": "没有验收项", "detail": "任务包为空会导致执行者自由发挥。"})
    return out


def build_rows(projects: list[dict], *, latest=None) -> list[dict]:
    """Flatten every project into board rows."""
    rows = []
    mod = source.modules()
    for project in projects:
        receipts = source.receipts_of(project)
        index = (latest or mod["checks"].latest_receipts)(receipts)
        packs, pack_errors = source.packs_of(project)
        for task in project["batch"]["tasks"]:
            receipt = index.get(task["task_id"])
            rv = _receipt_view(receipt)
            annot = _annotation_view(project, task["task_id"])
            blockers = _dep_blockers(task, index)
            prompt_path = _prompt_file(project, task["task_id"])
            issued = prompt_path.is_file()
            state = _state_of(task, receipt, blockers, annot, issued)
            # 回填任务没有任何写权限：它的 workspace 只是观察范围，不能显示成“可写”。
            if task["mode"] == "dispatch":
                write_scope = list(task["owned_files"])
                read_scope = []
            else:
                write_scope = []
                read_scope = list(task.get("observed_scope") or [])
            rows.append({
                "task_id": task["task_id"],
                "project_id": project["project_id"],
                "project_name": project["name"],
                "title": task["title"],
                "goal": task["goal"],
                "mode": task["mode"],
                "mode_label": MODE_LABEL.get(task["mode"], task["mode"]),
                "kind": task["kind"],
                "capability": _capability(task),
                "executor": task["executor"],
                "priority": task["priority"],
                "risk": task["risk"],
                "template": task["template"],
                "state": state,
                "state_label": STATE_LABEL[state],
                "state_hint": STATE_HINT[state],
                "write_scope": write_scope,
                "read_scope": read_scope,
                "depends_on": list(task.get("depends_on") or []),
                "dependency": {"blocked": bool(blockers), "blockers": blockers},
                "receipt": rv,
                "prompt": {"issued": issued,
                           "path": str(prompt_path) if issued else "",
                           "chars": 0},
                "annotations": annot,
                "flags": _flags(task, rv, blockers, annot),
                "next": _next_step(state, receipt, task["mode"]),
                "pack_error": pack_errors.get(task["task_id"], ""),
                "product_acceptance": (receipt or {}).get("product_acceptance")
                or "NOT_ASSERTED",
            })
    return rows


def apply_filters(rows: list[dict], params: dict) -> list[dict]:
    out = rows
    state = str(params.get("state") or "").strip()
    if state:
        wanted = {s.strip() for s in state.split(",") if s.strip()}
        out = [r for r in out if r["state"] in wanted]
    project = str(params.get("project") or "").strip()
    if project:
        out = [r for r in out if r["project_id"] == project]
    executor = str(params.get("executor") or "").strip()
    if executor:
        out = [r for r in out if executor.lower() in str(r["executor"]).lower()]
    priority = str(params.get("priority") or "").strip()
    if priority:
        out = [r for r in out if r["priority"] == priority]
    mode = str(params.get("mode") or "").strip()
    if mode:
        out = [r for r in out if r["mode"] == mode]
    query = str(params.get("q") or "").strip().lower()
    if query:
        out = [r for r in out if query in " ".join([
            r["task_id"], r["title"], r["goal"], r["project_name"],
            r["capability"], str(r["executor"])]).lower()]
    return out


def _facets(rows: list[dict]) -> dict:
    projects, executors, priorities = {}, {}, {}
    for row in rows:
        projects[row["project_id"]] = projects.get(row["project_id"], 0) + 1
        key = str(row["executor"] or "未指定")
        executors[key] = executors.get(key, 0) + 1
        priorities[row["priority"]] = priorities.get(row["priority"], 0) + 1
    return {"projects": [{"id": k, "name": next(
        (r["project_name"] for r in rows if r["project_id"] == k), k), "count": v}
        for k, v in sorted(projects.items())],
        "executors": [{"name": k, "count": v}
                      for k, v in sorted(executors.items(), key=lambda kv: -kv[1])],
        "priorities": [{"priority": k, "count": v}
                       for k, v in sorted(priorities.items())],
        "modes": [{"mode": m, "label": MODE_LABEL.get(m, m),
                   "count": sum(1 for r in rows if r["mode"] == m)}
                  for m in ("dispatch", "backfill")]}


def board(params: dict | None = None) -> dict:
    params = params or {}
    loaded = source.load_all()
    if not loaded.get("configured"):
        return {"schema": SCHEMA_BOARD, "ok": False, "code": "COLLAB_ROOT_NOT_CONFIGURED",
                "configured": False, "tasks": [], "counts": {},
                "hint": loaded.get("hint"), "errors": []}
    rows = build_rows(loaded["projects"])
    filtered = apply_filters(rows, params)
    counts = {name: sum(1 for r in rows if r["state"] == name) for name in STATE_LABEL}
    blocking = sum(1 for r in rows if any(f["severity"] == "error" for f in r["flags"]))
    return {
        "schema": SCHEMA_BOARD, "ok": True, "configured": True,
        "root": loaded.get("root"), "tasks": filtered, "total": len(filtered),
        "all_total": len(rows), "counts": counts,
        "state_labels": STATE_LABEL, "state_order": list(STATE_LABEL),
        "facets": _facets(rows),
        "errors": loaded.get("errors") or [],
        "summary": {"blocked_tasks": blocking,
                    "returned": counts.get("returned", 0),
                    "pending_acceptance": counts.get("pending_acceptance", 0),
                    "waiting": counts.get("waiting_dependency", 0)},
        "authority": "read-only projection; 六态由回执与人工标注推导，不是审批",
    }


def find_row(projects: list[dict], task_id: str, project_id: str = "") -> dict | None:
    rows = build_rows(projects)
    for row in rows:
        if row["task_id"] != task_id:
            continue
        if project_id and row["project_id"] != project_id:
            continue
        return row
    return None
