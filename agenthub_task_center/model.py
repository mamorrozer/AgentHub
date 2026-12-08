# -*- coding: utf-8 -*-
"""The unified task model: one shape for remote drafts, N02 ledger rows and N04
engineering results.

This module is the only place that decides what a "task" looks like to the page.
It reads and never writes.  Everything it cannot know (a plan's priority, a
dependency, a worker preference) is taken from the task centre's own plan files
or from the marker lines the draft generator wrote into ``constraints`` — never
invented.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import artifact_contract, artifact_state, n02_ledger, n04_tasks, panel, paths, templates

GROUP_ORDER = ("pending", "approved", "running", "failed", "uncertain",
               "done", "remote_draft", "closed", "unknown")

GROUP_LABEL = {
    "remote_draft": "远程草稿（未登记）",
    "pending": "待审批",
    "approved": "已批准待执行",
    "running": "运行中",
    "done": "已完成",
    "failed": "失败",
    "uncertain": "UNCERTAIN",
    "closed": "已拒绝/已作废",
    "unknown": "状态未知",
}

STATE_LABEL = {
    "RECEIVED": "待审批", "APPROVED": "已批准", "RUNNING": "运行中",
    "SUCCEEDED": "已完成", "FAILED": "失败", "UNCERTAIN": "UNCERTAIN",
    "REJECTED": "已拒绝", "INVALIDATED": "审批作废",
}

SUCCESS_STEP_STATUS = ("COMPLETED", "COMPLETED_REVIEW_REQUIRED", "ACCEPTED")
FAIL_STEP_STATUS = ("FAILED", "REJECTED", "BLOCKED", "ERROR", "TIMEOUT")

PRIORITY_RE = re.compile(r"^(?:priority|优先级)\s*[:=]\s*(P[0-3])$", re.I)
DEPENDS_RE = re.compile(r"^(?:depends_on|dep|依赖)\s*[:=]\s*(N02-[A-Z0-9][A-Z0-9-]{3,40})$", re.I)
WORKER_RE = re.compile(r"^(?:worker|preferred_worker)\s*[:=]\s*([a-z0-9_.-]{2,32})$", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def state_group(state: str, origin: str = "ledger") -> str:
    if origin == "draft":
        return "remote_draft"
    return {
        "RECEIVED": "pending", "APPROVED": "approved", "RUNNING": "running",
        "SUCCEEDED": "done", "FAILED": "failed", "UNCERTAIN": "uncertain",
        "REJECTED": "closed", "INVALIDATED": "closed",
    }.get(str(state or "").upper(), "unknown")


def _parse_constraints(constraints) -> dict:
    out = {"priority": "", "depends_on": [], "worker": ""}
    for line in constraints or []:
        text = str(line).strip()
        found = PRIORITY_RE.match(text)
        if found:
            out["priority"] = found.group(1).upper()
            continue
        found = DEPENDS_RE.match(text)
        if found:
            out["depends_on"].append(found.group(1))
            continue
        found = WORKER_RE.match(text)
        if found:
            out["worker"] = found.group(1).lower()
    return out


def load_plans(plans_dir: Path) -> dict:
    """task_id -> plan attributes written by the task centre."""
    index = {}
    if not Path(plans_dir).is_dir():
        return index
    for path in sorted(Path(plans_dir).glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        plan_id = doc.get("plan_id") or path.stem
        for item in doc.get("tasks") or []:
            task_id = str(item.get("task_id") or "")
            if not task_id:
                continue
            index[task_id] = {
                "plan_id": plan_id,
                "plan_name": doc.get("name") or plan_id,
                "plan_file": path.name,
                "priority": str(item.get("priority") or doc.get("priority") or "P2"),
                "depends_on": [str(x) for x in (item.get("depends_on") or [])],
                "worker_pref": str(item.get("worker_pref") or "local"),
                "form": str(item.get("form") or item.get("template") or ""),
                "created_at": doc.get("created_at"),
            }
    return index


def _approval_block(source, task: dict) -> dict:
    state = task.get("state")
    phrase = "APPROVE %s %s" % (task["task_id"], (task.get("content_sha256") or "")[:10])
    if task.get("mode") == "WORKFLOW":
        phrase += " %s" % task.get("template")
    command = ""
    note = "批准必须在本地控制台输入短语；网页不代批、不授予预算"
    if state == "RECEIVED":
        command = "%s%s task-approve %s" % (
            source.approval_entry or "agenthub-admin.cmd",
            (" --config \"%s\"" % source.approval_config_arg) if source.approval_config_arg else "",
            task["task_id"])
    elif state == "APPROVED":
        note = "已批准，等待本地 task-run；网页不执行"
        command = "%s%s task-run %s" % (
            source.approval_entry or "agenthub-admin.cmd",
            (" --config \"%s\"" % source.approval_config_arg) if source.approval_config_arg else "",
            task["task_id"])
    elif state in ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED", "INVALIDATED"):
        note = "已是终态 %s，审批命令不适用" % state
    return {
        "state": state,
        "digest": task.get("approval_digest") or "",
        "expires_at": task.get("approval_expires_at") or "",
        "approved_by": task.get("approved_by") or "",
        "approved_at": task.get("approved_at") or "",
        "console": task.get("approval_console") or "",
        "phrase": phrase if state == "RECEIVED" else "",
        "command": command,
        "can_approve_here": False,
        "note": note,
        "rule": "网页只展示摘要并复制命令；批准必须在本地控制台完成",
    }


def _failure_block(task: dict, n04: dict | None, outbox: dict | None) -> dict | None:
    state = task.get("state")
    if state not in ("FAILED", "UNCERTAIN"):
        return None
    code = ""
    summary = ""
    details = []
    failed_steps = []
    if isinstance(outbox, dict) and outbox.get("failure"):
        code = str((outbox["failure"] or {}).get("summary") or "")
        summary = str((outbox["failure"] or {}).get("detail") or "")
        failed_steps = list((outbox["failure"] or {}).get("failed_steps") or [])
        details = list(outbox.get("next_actions") or [])
    if n04 and isinstance(n04.get("result"), dict):
        status = n04["result"].get("status")
        if status and status not in ("COMPLETED", "COMPLETED_WITH_REVIEW_REQUIRED"):
            code = code or str(status)
            failed_steps = failed_steps or [
                {k: step.get(k) for k in ("step_id", "role", "agent", "reason_code")}
                for step in n04.get("steps") or []
                if str(step.get("status")) in FAIL_STEP_STATUS]
    codes = [s.get("reason_code") for s in failed_steps if s.get("reason_code")]
    code = code or (codes[0] if codes else "") or task.get("controller_status") or ""
    suggestion, hint = _advise(code, task, failed_steps)
    return {
        "code": code,
        "summary": summary,
        "failed_steps": failed_steps,
        "actions": details,
        "suggestion": suggestion,
        "hint": hint,
        "repair_command": (
            "%s task-repair %s --step %s --policy retry"
            % (task.get("_entry") or "agenthub-admin.cmd", task["task_id"],
               (failed_steps[0] or {}).get("step_id") or "<STEP>")
            if failed_steps else ""),
    }


ADVICE = {
    "TESTS_FAILED": ("真实 unittest 回归未通过：先读 results/test_run.log 定位失败断言。",
                     "失败步骤可用本地 task-repair --step <step> --policy retry 只重跑该步；预算不改。"),
    "RESULT_MISSING": ("N04 没有写出 RESULT.json（常见于并发锁 BUSY 或步骤未落盘）。",
                       "先确认没有另一个 run 占着同一工作区；再用新 task_id 重新提交，不能重放 UNCERTAIN。"),
    "APPROVAL_INVALIDATED": ("批准后草稿内容/输入哈希发生变化，原审批已作废。",
                             "重新扫描并重新本地批准；网页不会自动补批。"),
    "APPROVAL_EXPIRED": ("审批已过期，执行前被原子条件更新拒绝。", "重新本地批准并立即 task-run。"),
    "DRAFT_EXPIRED": ("草稿有效期已过。", "用新 expires_at 生成新草稿并重新审批。"),
    "UNCERTAIN": ("Controller 超时或崩溃，结果不可判定。",
                  "只能在本地 task-reconcile 关闭为 UNCERTAIN；绝不自动重放。"),
    "SPEC_MISSING": ("实现步骤没有产出声明的文件。", "检查该步骤的产物路径是否被 owned_files 覆盖。"),
    "LOCAL_COMMAND_FAILED": ("Local 验证命令返回非零（`--gate` 已生效），任务因此停在失败步骤。",
                             "先读 results/test_run.log 与失败步骤的 *.err / *.out，确认是断言失败还是环境缺失；"
                             "只对该步骤本地 task-repair --step <step> --policy retry，不改预算。"),
    "OWNERSHIP": ("写入路径没有出现在草案 workflow.owned_files 里，被只读基线拒绝。",
                  "把真正要写的文件加进 owned_files，或把产物写到 results/；不要放宽只读基线。"),
}


def _advise(code: str, task: dict, failed_steps: list) -> tuple:
    text = str(code or "").upper()
    for key, value in ADVICE.items():
        if key in text:
            return value
    if text.startswith("WORKFLOW_") or text.startswith("ADAPTER_"):
        return ("桥接层拒绝或失败：%s" % (text or "未给出原因"),
                "按 INTEGRATION_CONTRACT 的拒绝码表核对；不要改模板绕过门禁。")
    if task.get("state") == "UNCERTAIN":
        return ADVICE["UNCERTAIN"]
    return ("失败原因以 RESULT.json / N02_RESULT.json 为准，页面不推测。",
            "先看失败步骤的 reason_code 与日志，再决定是否本地 task-repair。")


def _client_list(task: dict, n04: dict | None, panel_doc: dict) -> list:
    if task.get("mode") != "WORKFLOW":
        return [{"client": "local", "display_name": panel.client_label(panel_doc, "local"),
                 "model": "local/deterministic", "used": True}]
    used = []
    seen = set()
    model_map = n04_tasks.client_model_map((n04 or {}).get("workflow") or {})
    for step in (n04 or {}).get("steps") or []:
        key = str(step.get("agent") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        used.append({
            "client": key,
            "display_name": panel.client_label(panel_doc, key),
            "model": (model_map.get(key) or {}).get("model") or "unknown",
            "kind": (model_map.get(key) or {}).get("kind") or "",
            "used": True,
        })
    if not used:
        plan = set()
        for step in templates.planned_steps({"templates": templates.STATIC,
                                             "l0_plan": templates.L0_PLAN},
                                            task.get("template") or "A_quick_fix"):
            if step.get("agent"):
                plan.add(step["agent"])
        for key in sorted(plan):
            used.append({"client": key, "display_name": panel.client_label(panel_doc, key),
                         "model": (model_map.get(key) or {}).get("model") or "planned",
                         "kind": (model_map.get(key) or {}).get("kind") or "",
                         "used": False})
    return used


def _dag(task: dict, n04: dict | None, outbox: dict | None, table: dict) -> dict:
    mode = task.get("mode") or "L0"
    template = task.get("template") or "L0_deterministic"
    planned = templates.planned_steps(table, template, mode)
    actual = {}
    if mode == "WORKFLOW" and n04:
        for step in n04.get("steps") or []:
            actual[str(step.get("step_id"))] = step
    if mode != "WORKFLOW" and isinstance(outbox, dict):
        for step in outbox.get("steps") or []:
            actual[str(step.get("step_id"))] = {
                "step_id": step.get("step_id"), "role": "verify", "agent": "local",
                "status": step.get("status"), "reason_code": step.get("verdict"),
                "artifacts": [step.get("artifact")] if step.get("artifact") else [],
            }
    if not actual and task.get("state") in ("RUNNING",):
        running_steps = ((task.get("workflow") or {}) if isinstance(task.get("workflow"), dict)
                         else {})
        for step in running_steps.get("steps") or []:
            actual[str(step.get("step_id"))] = {"step_id": step.get("step_id"),
                                                "status": step.get("status")}
    merged = []
    done = 0
    basis = "execution" if actual else "plan"
    ordered = planned if basis == "plan" else [s for s in planned
                                               if str(s.get("step_id")) in actual]
    for step in ordered:
        live = actual.get(str(step.get("step_id")))
        status = str((live or {}).get("status") or "PLANNED").upper()
        if status in SUCCESS_STEP_STATUS:
            done += 1
        merged.append({
            "step_id": step.get("step_id"),
            "title": step.get("title"),
            "role": step.get("role") or (live or {}).get("role"),
            "agent": (live or {}).get("agent") or step.get("agent"),
            "status": status,
            "attempt": (live or {}).get("attempt"),
            "reason_code": (live or {}).get("reason_code") or "",
            "artifacts": (live or {}).get("artifacts") or [],
            "in_template": True,
        })
    for step_id, live in actual.items():
        if any(item["step_id"] == step_id for item in merged):
            continue
        status = str(live.get("status") or "UNKNOWN").upper()
        if status in SUCCESS_STEP_STATUS:
            done += 1
        merged.append({"step_id": step_id, "title": "（模板未声明的步骤）",
                       "role": live.get("role"), "agent": live.get("agent"),
                       "status": status, "attempt": live.get("attempt"),
                       "reason_code": live.get("reason_code") or "",
                       "artifacts": live.get("artifacts") or [],
                       "in_template": False})
    total = len(merged)
    failed = [item for item in merged if item["status"] in FAIL_STEP_STATUS]
    return {
        "planned_count": len(planned),
        "steps": merged,
        "done": done,
        "total": total,
        "percent": round(100.0 * done / total, 1) if total else 0.0,
        "failed_steps": failed,
        "basis": basis,
        "source": "RESULT.json" if basis == "execution" else "按模板推导的计划",
    }


def _as_version(value) -> dict:
    if isinstance(value, dict):
        version = value.get("version") or value.get("product_version")
        if version or value.get("build_id"):
            return {"version": version, "build_id": value.get("build_id"),
                    "channel": value.get("channel"),
                    "baseline_id": value.get("baseline_id")}
    elif isinstance(value, str) and value.strip():
        return {"version": value.strip(), "build_id": None, "channel": None,
                "baseline_id": None}
    return {}


def _task_version_block(row: dict, n04: dict | None, outbox: dict | None) -> dict:
    """The version a task actually ran under, never the current install.

    N02/N04 do not always write a version.  A historical task without one is
    reported as ``not_recorded`` instead of being back-filled with the version
    of the product that renders the report.
    """
    for value in (row.get("runtime_version"), row.get("product_version"),
                  (outbox or {}).get("runtime_version"),
                  (outbox or {}).get("product_version"),
                  (outbox or {}).get("runtime"),
                  (outbox or {}).get("product_identity"),
                  (n04 or {}).get("runtime"),
                  (n04 or {}).get("product_identity"),
                  (n04 or {}).get("runtime_version")):
        found = _as_version(value)
        if found.get("version"):
            return {"state": "recorded", "source": "task_record", **found}
    return {"state": "not_recorded", "source": "none", "version": None,
            "build_id": None, "channel": None, "baseline_id": None,
            "note": "历史任务未写入运行版本；不按当前安装版本回填"}


def build_ledger_task(source, row: dict, *, n04: dict | None, outbox: dict | None,
                      panel_doc: dict, runtime: dict, table: dict, plans: dict,
                      verify_artifacts: bool = False) -> dict:
    task_id = row.get("task_id")
    plan = plans.get(task_id) or {}
    markers = _parse_constraints(row.get("constraints"))
    state = row.get("state")
    group = state_group(state)
    stay = (row.get("budget") or {}) if isinstance(row.get("budget"), dict) else {}
    orphan = state == "RUNNING" and n02_ledger.estimate_running_orphan(row)
    task = dict(row)
    task["_entry"] = source.approval_entry
    failure = _failure_block(task, n04, outbox)
    workspace = ""
    if n04:
        workspace = n04.get("workspace_rel") or ""
    elif isinstance(outbox, dict):
        workspace = str(((outbox.get("execution") or {}).get("workspace")) or ""
                        ).replace("\\", "/")
    artifacts = []
    attempt = str(row.get("attempt")
                  or ((row.get("workflow") or {}) if isinstance(row.get("workflow"), dict) else {}
                      ).get("attempt") or "1")
    selected = artifact_contract.select(
        row.get("artifacts") or [],
        (outbox or {}).get("artifacts") or [] if isinstance(outbox, dict) else [],
        (n04 or {}).get("artifacts") or [] if n04 else [],
        task_id=task_id, attempt=attempt)

    def _record(item: dict) -> dict:
        rel = str(item.get("rel_path") or item.get("path") or "").replace("\\", "/")
        name = str(item.get("name") or rel.rsplit("/", 1)[-1])
        return {"name": name, "step_id": item.get("step_id") or "",
                "sha256": item.get("sha256"),
                "bytes": item.get("bytes", item.get("size")),
                "rel_path": rel,
                "artifact_type": artifact_contract.artifact_type(rel, name)}

    records = [_record(item) for item in selected["registered"]]
    supplementary = [
        {**_record(item), "source": item.get("source"), "reason": item.get("reason") or ""}
        for item in selected["supplementary"]]
    artifact_report = artifact_state.inspect(
        source, task_id, records, project_id=row.get("project_id") or "",
        verify_hashes=verify_artifacts)
    artifacts = artifact_report["items"]
    return {
        "schema": "agenthub.taskcenter.task/1",
        "key": "%s::%s" % (source.id, task_id),
        "source": source.id,
        "source_label": source.label,
        "origin": "ledger",
        "task_id": task_id,
        "project_id": row.get("project_id"),
        "project_name": str((source.projects.get(row.get("project_id")) or "").name
                            or row.get("project_id")),
        "goal": row.get("goal") or "",
        "constraints": row.get("constraints") or [],
        "mode": row.get("mode") or "L0",
        "template": row.get("template") or "L0_deterministic",
        "template_title": (templates.STATIC.get(row.get("template") or "", {}) or {}).get("title")
        or ("确定性 L0" if (row.get("mode") or "L0") == "L0" else ""),
        "state": state,
        "state_label": STATE_LABEL.get(state, state),
        "state_group": group,
        "running_orphan": orphan,
        "received_at": row.get("received_at"),
        "expires_at": row.get("expires_at"),
        "updated_at": row.get("updated_at"),
        "finished_at": row.get("execution_finished_at"),
        "priority": plan.get("priority") or markers["priority"] or "P2",
        "depends_on": plan.get("depends_on") or markers["depends_on"] or [],
        "worker_pref": plan.get("worker_pref") or markers["worker"] or row.get("preferred_worker") or "local",
        "scheduling": {
            "basis": "plan_metadata",
            "n04_verified": False,
            "rule": "priority/depends_on/worker_pref 只是计划元数据；未经 N04 实际调度验证，不视为可执行能力",
        },
        "plan": {"id": plan.get("plan_id"), "name": plan.get("plan_name"),
                 "file": plan.get("plan_file")} if plan else None,
        "approval": _approval_block(source, task),
        "runtime": {
            "engine": "n04" if task["mode"] == "WORKFLOW" else "l0",
            "client": "local" if task["mode"] != "WORKFLOW" else "mixed-local-virtual",
            "clients": _client_list(task, n04, panel_doc),
            "model_calls": (n04 or {}).get("model_calls") if n04 else
            ((outbox or {}).get("execution") or {}).get("model_launches"),
            "budget": stay,
            "workspace": workspace,
            "workspace_exists": bool(workspace),
            "version": _task_version_block(row, n04, outbox),
        },
        "dag": _dag(task, n04, outbox, table),
        "failure": failure,
        "artifacts": artifacts,
        "artifact_count": artifact_report["registered"],
        "artifact_present_count": artifact_report["present"],
        "artifact_verified_count": artifact_report["verified"] if verify_artifacts else None,
        "artifact_missing_count": artifact_report["missing"],
        "artifact_mismatch_count": artifact_report["mismatch"],
        "artifact_basis": selected["basis"],
        "artifact_supplementary_count": selected["supplementary_count"],
        "artifact_supplementary": supplementary,
        "artifact_contract": {
            "schema": artifact_contract.SCHEMA,
            "identity": selected["identity"],
            "dedupe": selected["dedupe"],
            "log_rule": selected["log_rule"],
            "attempt": attempt,
        },
        "result": {
            "present": bool(row.get("result_rel_path")),
            "rel_path": str(row.get("result_rel_path") or "").replace("\\", "/"),
            "sha256": row.get("result_sha256"),
            "bytes": row.get("result_bytes"),
            "controller_status": row.get("controller_status"),
            "status": row.get("result_status"),
            "export": {"rel_path": str(row.get("export_rel_path") or "").replace("\\", "/"),
                       "sha256": row.get("export_sha256")},
        },
        "content_sha256": row.get("content_sha256"),
        "task_key": row.get("task_key"),
        "engineering_id": row.get("engineering_id"),
        "last_error": row.get("last_error") or "",
        "events": len(row.get("events") or []),
        "read_only": True,
    }


def build_draft_task(source, draft: dict, *, runtime: dict, table: dict, plans: dict,
                     ledger_row: dict | None = None) -> dict:
    task_id = draft.get("task_id")
    plan = plans.get(task_id) or {}
    template = draft.get("template") or "L0_deterministic"
    mode = draft.get("mode") or "L0"
    if ledger_row is None:
        draft_state, group, label = "unregistered", "remote_draft", "草稿（待扫描登记）"
    elif str(ledger_row.get("file_sha256") or "") == str(draft.get("file_sha256") or ""):
        draft_state, group, label = ("registered_stale", "closed",
                                     "已登记（收件箱残留）")
    else:
        draft_state, group, label = ("conflict", "closed", "同名不同内容（扫描会拒绝）")
    return {
        "schema": "agenthub.taskcenter.task/1",
        "key": "%s::%s" % (source.id, task_id),
        "source": source.id,
        "source_label": source.label,
        "origin": "draft",
        "task_id": task_id,
        "project_id": draft.get("project_id") or "",
        "project_name": draft.get("project_id") or "",
        "goal": draft.get("goal") or "",
        "constraints": [],
        "mode": mode,
        "template": template,
        "template_title": (templates.STATIC.get(template, {}) or {}).get("title")
        or ("确定性 L0" if mode == "L0" else ""),
        "state": "DRAFT",
        "state_label": label,
        "state_group": group,
        "draft_state": draft_state,
        "running_orphan": False,
        "received_at": None,
        "updated_at": None,
        "finished_at": None,
        "priority": plan.get("priority") or "P2",
        "depends_on": plan.get("depends_on") or [],
        "worker_pref": plan.get("worker_pref") or "local",
        "scheduling": {
            "basis": "plan_metadata",
            "n04_verified": False,
            "rule": "priority/depends_on/worker_pref 只是计划元数据；未经 N04 实际调度验证，不视为可执行能力",
        },
        "plan": {"id": plan.get("plan_id"), "name": plan.get("plan_name"),
                 "file": plan.get("plan_file")} if plan else None,
        "approval": {"state": "NOT_SCANNED", "digest": "", "expires_at": "",
                     "phrase": "", "command": "", "can_approve_here": False,
                     "rule": "草稿要先 task-scan 登记，才能本地审批"},
        "runtime": {"engine": "n04" if mode == "WORKFLOW" else "l0",
                    "client": "local", "clients": [{"client": "local",
                                                    "display_name": "Local (deterministic)",
                                                    "model": "local/deterministic",
                                                    "used": False}],
                    "model_calls": 0, "budget": {}, "workspace": "",
                    "workspace_exists": False,
                    "version": {"state": "not_run", "source": "none",
                                "version": None, "build_id": None, "channel": None,
                                "baseline_id": None,
                                "note": "草稿尚未运行，没有运行版本"}},
        "dag": {"planned_count": len(templates.planned_steps(table, template, mode)),
                "steps": [dict(step, status="PLANNED", attempt=None, reason_code="", artifacts=[])
                          for step in templates.planned_steps(table, template, mode)],
                "done": 0,
                "total": len(templates.planned_steps(table, template, mode)),
                "percent": 0.0, "failed_steps": [],
                "source": "按模板推导的计划"},
        "failure": None,
        "artifacts": [],
        "artifact_count": 0,
        "artifact_present_count": 0,
        "artifact_verified_count": 0,
        "artifact_missing_count": 0,
        "artifact_mismatch_count": 0,
        "result": {"present": False, "rel_path": "", "sha256": "", "bytes": None,
                   "controller_status": "", "status": "", "export": {}},
        "content_sha256": "",
        "task_key": "",
        "engineering_id": "",
        "last_error": "",
        "events": 0,
        "draft": {"file": draft.get("file"), "file_sha256": draft.get("file_sha256"),
                  "bytes": draft.get("bytes"), "valid_shape": draft.get("valid_shape"),
                  "detail": draft.get("detail") or ""},
        "read_only": True,
    }


def _facets(tasks: list, panel_doc: dict) -> dict:
    projects, clients, templates_seen, batches = {}, {}, {}, {}
    for item in tasks:
        projects[item["project_id"]] = projects.get(item["project_id"], 0) + 1
        for client in item["runtime"].get("clients") or []:
            if client.get("used") is False and len(item["runtime"].get("clients") or []) > 1:
                continue
            key = client.get("client") or "local"
            entry = clients.setdefault(key, {"client": key,
                                             "display_name": client.get("display_name") or key,
                                             "count": 0})
            entry["count"] += 1
        templates_seen[item["template"]] = templates_seen.get(item["template"], 0) + 1
        if item.get("plan"):
            batch = item["plan"]["id"]
            batches[batch] = batches.get(batch, 0) + 1
    return {"projects": sorted(projects), "project_counts": projects,
            "clients": sorted(clients.values(), key=lambda x: -x["count"]),
            "templates": templates_seen, "plans": batches}


def _runtime_for(config, controller_tree: str) -> dict:
    extra = [config.version_root] if config.version_root else []
    extra.append(config.home.parent)
    return panel.runtime_version(controller_tree, extra_candidates=extra)


def collect(config, *, state=None, project=None, client=None, template=None,
            q=None, source=None, priority=None, batch=None, stale: str = "hide",
            refresh: dict | None = None, verify_artifacts: bool = False) -> dict:
    plans = load_plans(config.plans_dir)
    panel_doc = panel.panel(config.panel_config)
    table = templates.load(config.templates_dir)
    first_tree = config.sources[0].controller_tree if config.sources else ""
    runtime_default = _runtime_for(config, first_tree)
    tasks = []
    source_states = []
    stale_hidden = 0
    for item in config.sources:
        if source and item.id != source:
            continue
        if item.state not in ("ok", "no-ledger"):
            source_states.append({"id": item.id, "label": item.label,
                                  "state": item.state, "detail": item.detail})
            continue
        runtime = _runtime_for(config, item.controller_tree)
        if runtime.get("state") != "ok":
            runtime = runtime_default
        ledger = n02_ledger.list_tasks(item, limit=config.max_tasks)
        source_states.append({"id": item.id, "label": item.label,
                              "state": ledger.get("state"), "detail": ledger.get("detail", ""),
                              "open_mode": ledger.get("open_mode"),
                              "counts": ledger.get("counts") or {}})
        if ledger.get("state") != "ok":
            continue
        for row in ledger["tasks"]:
            task_id = row.get("task_id")
            n04 = n04_tasks.record(item.engineering_root, task_id) if item.engineering_root else None
            outbox = _outbox_result(item.outbox, task_id)
            tasks.append(build_ledger_task(item, row, n04=n04, outbox=outbox,
                                           panel_doc=panel_doc, runtime=runtime,
                                           table=table, plans=plans,
                                           verify_artifacts=verify_artifacts))
        for draft in n02_ledger.inbox_drafts(item):
            row = n02_ledger.lookup(item, task_id=draft.get("task_id") or "")
            task = build_draft_task(item, draft, runtime=runtime, table=table,
                                    plans=plans, ledger_row=row)
            if stale != "show" and task.get("draft_state") in ("registered_stale",
                                                               "conflict"):
                stale_hidden += 1
                continue
            tasks.append(task)
    if state:
        wanted = {s.strip().lower() for s in str(state).split(",") if s.strip()}
        tasks = [t for t in tasks if t["state_group"] in wanted or t["state"].lower() in wanted]
    if project:
        tasks = [t for t in tasks if t["project_id"] == project]
    if client:
        tasks = [t for t in tasks if any(c.get("client") == client
                                         for c in t["runtime"].get("clients") or [])]
    if template:
        tasks = [t for t in tasks if t["template"] == template]
    if priority:
        tasks = [t for t in tasks if t["priority"] == priority]
    if batch:
        tasks = [t for t in tasks if t.get("plan") and t["plan"]["id"] == batch]
    if q:
        needle = str(q).lower()
        tasks = [t for t in tasks if needle in " ".join([
            t["task_id"] or "", t["goal"] or "", t["project_id"] or "",
            t["template"] or ""]).lower()]
    # Two stable passes: newest first, then group order.
    tasks.sort(key=lambda t: str(t.get("updated_at") or t.get("received_at") or ""),
               reverse=True)
    tasks.sort(key=lambda t: GROUP_ORDER.index(t["state_group"])
               if t["state_group"] in GROUP_ORDER else 99)
    counts = {name: 0 for name in GROUP_ORDER}
    for item in tasks:
        counts[item["state_group"]] = counts.get(item["state_group"], 0) + 1
    artifact_totals = {
        "registered": sum(int(t.get("artifact_count") or 0) for t in tasks),
        "present": sum(int(t.get("artifact_present_count") or 0) for t in tasks),
        "missing": sum(int(t.get("artifact_missing_count") or 0) for t in tasks),
        "mismatch": sum(int(t.get("artifact_mismatch_count") or 0) for t in tasks),
        "verified": (sum(int(t.get("artifact_verified_count") or 0) for t in tasks)
                     if verify_artifacts else None),
        "verified_computed": bool(verify_artifacts),
    }
    return {
        "schema": "agenthub.taskcenter.collection/1",
        "generated_at": now_iso(),
        "tasks": tasks,
        "counts": counts,
        "total": len(tasks),
        "artifact_summary": artifact_totals,
        "stale_hidden": stale_hidden,
        "facets": _facets(tasks, panel_doc),
        "sources": source_states,
        "panel": {"state": panel_doc.get("state"),
                  "generated_at": panel_doc.get("generated_at"),
                  "summary": panel_doc.get("summary"),
                  "clients": {k: {"display_name": v.get("display_name"),
                                  "version": v.get("version"),
                                  "kind": v.get("kind")}
                              for k, v in (panel_doc.get("clients") or {}).items()}},
        "runtime": runtime_default,
        "templates": {"source": table.get("source"),
                      "titles": {name: item["title"] for name, item in
                                 table["templates"].items()}},
        "group_order": list(GROUP_ORDER),
        "group_labels": dict(GROUP_LABEL),
    }


def _outbox_result(outbox: Path | None, task_id: str) -> dict | None:
    if not outbox:
        return None
    path = Path(outbox) / task_id / "N02_RESULT.json"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def find(collection: dict, source_id: str, task_id: str) -> dict | None:
    for item in collection.get("tasks") or []:
        if item["source"] == source_id and item["task_id"] == task_id:
            return item
    return None
