# -*- coding: utf-8 -*-
"""Risk groups and the next-batch suggestion — both delegated to AC05.

``checks.run`` and ``suggest.run`` are called unchanged.  This module only
translates their codes into Chinese sentences a normal user can act on, and
keeps the authority line intact: nothing here can dispatch, approve or merge.
"""
from __future__ import annotations

from . import SCHEMA_CHECK, SCHEMA_NEXT, board, source

CONFLICT_TEXT = {
    "SHARED_FILE_OWNERSHIP": ("所有权冲突：两个进行中的任务声明了同一个可写文件", "error"),
    "OWNERSHIP_PARENT_CHILD": ("所有权冲突：两个进行中的任务可写范围互相嵌套", "error"),
    "OWNERSHIP_PREFIX_OVERLAP": ("可能的写冲突：同一前缀下的两个范围可能写同一文件", "warning"),
    "SHARED_READ_SCOPE": ("两个只读任务读同一范围（允许）", "info"),
    "HISTORY_SCOPE_BUSY": ("历史回填要读的范围正被一个进行中的任务写入", "warning"),
}

DRIFT_TEXT = {
    "DRIFT": "基线漂移：打包之后文件变了",
    "RETURN_MISMATCH": "回传声明的基线与任务包不一致",
    "SNAPSHOT_TAMPERED": "冻结快照被改动过，这份历史回执作废",
    "UNCHECKED": "",
    "SNAPSHOT_BOUND": "",
    "OK": "",
}

READINESS_TEXT = {
    "BLOCKED_BY_DEPENDENCY": "前置任务还没成功回传",
    "BLOCKED_EXTERNAL_DEPENDENCY": "外部依赖没关闭",
    "NEEDS_REWORK": "上次回传没通过，需要返工后再导入",
    "NOT_PACKED": "任务包还没生成",
}

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


def _sev(value: str) -> str:
    return value if value in SEVERITY_RANK else "info"


def check() -> dict:
    mod = source.modules()
    loaded = source.load_all()
    if not loaded.get("configured"):
        return {"schema": SCHEMA_CHECK, "ok": False, "code": "COLLAB_ROOT_NOT_CONFIGURED",
                "items": [], "blocking": False, "hint": loaded.get("hint")}
    items, projects_out, errors = [], [], list(loaded.get("errors") or [])
    summary = {"ownership_errors": 0, "baseline_problems": 0, "dependency_blocked": 0,
               "rejected": 0, "returned": 0}
    for project in loaded["projects"]:
        try:
            receipts = source.receipts_of(project)
            packs, pack_errors = source.packs_of(project)
            facade = mod["reuse"].Reuse(None)
            doc = mod["checks"].run(project["batch"], packs, receipts, facade)
        except Exception as exc:  # noqa: BLE001 - one project must not blank the panel
            errors.append({"manifest": str(project["path"]),
                           "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        pid, pname = project["project_id"], project["name"]
        entry = {"project_id": pid, "name": pname, "summary": doc["summary"]}
        projects_out.append(entry)
        for key in summary:
            summary[key] += int(doc["summary"].get(key) or 0)

        for conflict in doc["ownership"]["conflicts"]:
            title, sev = CONFLICT_TEXT.get(conflict["kind"],
                                           ("文件所有权冲突", "error"))
            items.append({"code": conflict["kind"], "severity": sev, "title": title,
                          "detail": conflict.get("detail") or "",
                          "tasks": conflict.get("tasks") or [],
                          "paths": conflict.get("paths") or [],
                          "project_id": pid, "project_name": pname})
        for conflict in doc["ownership"]["overlap_risks"]:
            title, sev = CONFLICT_TEXT["OWNERSHIP_PREFIX_OVERLAP"]
            items.append({"code": "OWNERSHIP_PREFIX_OVERLAP", "severity": sev,
                          "title": title, "detail": conflict.get("detail") or "",
                          "tasks": conflict.get("tasks") or [],
                          "paths": conflict.get("paths") or [],
                          "project_id": pid, "project_name": pname})
        for share in doc["ownership"]["read_sharing"]:
            items.append({"code": "SHARED_READ_SCOPE", "severity": "info",
                          "title": CONFLICT_TEXT["SHARED_READ_SCOPE"][0],
                          "detail": "只读共享不产生写权限，可以并行",
                          "tasks": share.get("tasks") or [],
                          "paths": share.get("paths") or [],
                          "project_id": pid, "project_name": pname})
        for busy in doc["ownership"]["history_scope_busy"]:
            items.append({"code": "HISTORY_SCOPE_BUSY", "severity": "warning",
                          "title": CONFLICT_TEXT["HISTORY_SCOPE_BUSY"][0],
                          "detail": busy.get("detail") or "",
                          "tasks": busy.get("tasks") or [],
                          "paths": [busy.get("path")] if busy.get("path") else [],
                          "project_id": pid, "project_name": pname})
        for row in doc["baseline"]["tasks"]:
            text = DRIFT_TEXT.get(row.get("drift") or "", "")
            if not text:
                continue
            items.append({"code": row.get("drift"), "severity": "error",
                          "title": "基线问题", "detail": text,
                          "tasks": [row["task_id"]], "paths": [],
                          "project_id": pid, "project_name": pname})
        dep_covered = set()
        for row in doc["dependencies"]["tasks"]:
            for blocker in row.get("blockers") or []:
                dep_covered.add(row["task_id"])
                items.append({
                    "code": blocker.get("code"), "severity": "warning",
                    "title": "依赖未满足",
                    "detail": "%s ⇒ %s（%s）" % (row["task_id"], blocker.get("dep"),
                                                blocker.get("observed") or ""),
                    "tasks": [row["task_id"]], "paths": [],
                    "project_id": pid, "project_name": pname})
        for row in doc["readiness"]["tasks"]:
            if row["level"] in ("READY", "READY_WITH_CAVEAT", "RETURNED_SUCCESS"):
                continue
            if row["level"] == "BLOCKED_BY_DEPENDENCY" and row["task_id"] in dep_covered:
                # 依赖条目已经列出同一个任务，不再重复一条“还不能派发”。
                continue
            text = READINESS_TEXT.get(row["level"], row["level"])
            items.append({"code": row["level"], "severity": "warning",
                          "title": "还不能派发：%s" % text,
                          "detail": "；".join(str(r) for r in row["reasons"]),
                          "tasks": [row["task_id"]], "paths": [],
                          "project_id": pid, "project_name": pname})
        for task_id, message in pack_errors.items():
            items.append({"code": "PACK_FAILED", "severity": "error",
                          "title": "任务包生成失败", "detail": message,
                          "tasks": [task_id], "paths": [],
                          "project_id": pid, "project_name": pname})

    items.sort(key=lambda item: (SEVERITY_RANK[_sev(item["severity"])],
                                 item["project_id"], item["code"]))
    blocking = any(item["severity"] == "error" for item in items)
    return {
        "schema": SCHEMA_CHECK, "ok": True, "items": items, "blocking": blocking,
        "counts": {"error": sum(1 for i in items if i["severity"] == "error"),
                   "warning": sum(1 for i in items if i["severity"] == "warning"),
                   "info": sum(1 for i in items if i["severity"] == "info")},
        "projects": projects_out, "summary": summary, "errors": errors,
        "gate": "阻断" if blocking else "可以继续（仍需人工确认）",
        "authority": "projection-only：不派发、不合并、不审批",
        "note": "退出码等价：有 error 即阻断；warning 不阻断但会写进任务卡片。",
    }


def next_batch() -> dict:
    mod = source.modules()
    loaded = source.load_all()
    if not loaded.get("configured"):
        return {"schema": SCHEMA_NEXT, "ok": False, "code": "COLLAB_ROOT_NOT_CONFIGURED",
                "suggested": [], "advisory": [], "hint": loaded.get("hint")}
    states = {r["task_id"]: r["state"] for r in board.build_rows(loaded["projects"])}
    suggested, excluded, advisory, per_project = [], [], [], []
    for project in loaded["projects"]:
        receipts = source.receipts_of(project)
        packs, _ = source.packs_of(project)
        facade = mod["reuse"].Reuse(None)
        doc = mod["suggest"].run(project["batch"], packs, receipts, facade)
        per_project.append({"project_id": project["project_id"],
                            "name": project["name"],
                            "parallel_width": doc["parallel_width"]})
        for row in doc["suggested_batch"]:
            state = states.get(row["task_id"], "not_started")
            if state != "not_started":
                # 已经派发/回传/关闭的，不再重复推荐；只做展示层去重。
                excluded.append({"task_id": row["task_id"],
                                 "reason": "ALREADY_DISPATCHED",
                                 "detail": "当前状态是“%s”，不再进入下一批推荐" % state,
                                 "project_id": project["project_id"]})
                continue
            suggested.append({
                "task_id": row["task_id"], "title": row["title"],
                "project_id": project["project_id"], "project_name": project["name"],
                "priority": row["priority"], "mode": row["mode"],
                "reason": row["readiness"], "caveats": row.get("caveats") or [],
                "owned_files": row.get("owned_files") or [],
                "depends_on": row.get("depends_on") or [],
                "requires_human_confirmation": True,
                "can_dispatch_here": False,
                "can_approve_here": False,
                "can_merge_here": False,
                "next_action": "复制提示词（人工）",
            })
        for row in doc["excluded"]:
            excluded.append({"task_id": row["task_id"], "reason": row["reason"],
                             "detail": row.get("detail") or "",
                             "project_id": project["project_id"]})
        for item in (doc.get("advisory") or {}).get("items") or []:
            advisory.append({"id": item["id"], "action": item["action"],
                             "source_task_id": (item.get("source") or {}).get("task_id"),
                             "report_path": (item.get("source") or {}).get("report_path"),
                             "requires_human_confirmation": True,
                             "may_create_task": False,
                             "project_id": project["project_id"]})
    return {
        "schema": SCHEMA_NEXT, "ok": True, "suggested": suggested,
        "excluded": excluded[:40], "advisory": advisory, "projects": per_project,
        "parallel_width": sum(1 for s in suggested if s["priority"] in ("P0", "P1", "P2")),
        "decision": "SUGGEST_ONLY", "requires_human_confirmation": True,
        "auto_dispatch": False, "auto_merge": False, "auto_approve": False,
        "note": "这只是推荐：不创建、不派发、不合并。回填任务永远不会出现在这里。",
    }
