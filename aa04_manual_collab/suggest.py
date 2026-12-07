# -*- coding: utf-8 -*-
"""Next parallel-batch suggestion + open-item advisory.

Answers two questions and stops there:

* what could run at the same time now (dispatch candidates only);
* what incomplete items do the returned reports already name (advisory, with
  source, dependency and a mandatory human confirmation).

Nothing is approved, assigned, created, merged or executed by this module.  A
backfill task is a historical fact, so it never appears as a dispatch candidate.
"""
from __future__ import annotations

from . import SCHEMA_SUGGEST, checks, util

ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
DEPENDENCY_ASSESSED = "NOT_ASSESSED_DECLARED_ONLY"


def _advisory(batch: dict, receipts: list[dict], index: dict) -> dict:
    rows, seen, duplicates = [], {}, []
    for task in batch["tasks"]:
        receipt = index.get(task["task_id"])
        if not receipt:
            continue
        for item in receipt.get("open_items") or []:
            key = "%s:%s" % (item.get("id"), item.get("action"))
            if key in seen:
                duplicates.append({"id": item.get("id"),
                                   "also_in": receipt["task_id"]})
                continue
            seen[key] = True
            rows.append({
                "id": item.get("id") or util.slug(item.get("action"), 40),
                "action": item.get("action") or "",
                "owner_suggested": item.get("owner") or "",
                "status_note": item.get("status") or "",
                "source": {
                    "task_id": receipt["task_id"],
                    "receipt_id": receipt.get("receipt_id"),
                    "report_path": receipt.get("returned_path"),
                    "report_digest": receipt.get("source_digest"),
                    "field": item.get("source_field") or "open_items",
                },
                "depends_on": sorted(set(list(item.get("depends_on") or []) +
                                         list(task["depends_on"]))),
                "dependency_status": DEPENDENCY_ASSESSED,
                "requires_human_confirmation": True,
                "may_create_task": False,
                "may_approve": False,
                "may_execute": False,
                "not_a_task": True,
            })
    return {"schema": "aa04.advisory-items/1", "items": rows,
            "duplicates": duplicates,
            "count": len(rows),
            "authority": "advisory only: a human decides whether an item becomes "
                         "a task; this tool cannot create, approve or run one",
            "extracted_from": "回传报告自身的 open_items 字段（原始字段名逐条保留）"}


def run(batch: dict, packs: dict, receipts: list[dict], reuse) -> dict:
    index = checks.latest_receipts(receipts)
    ready = checks.readiness(batch, packs, index)
    levels = {row["task_id"]: row for row in ready["tasks"]}
    tasks = {t["task_id"]: t for t in batch["tasks"]}
    order = {t["task_id"]: n for n, t in enumerate(batch["tasks"])}
    model = checks.ownership_model(batch, receipts)
    roles = {row["task_id"]: row for row in model["tasks"]}

    candidates, excluded = [], []
    for task_id, task in tasks.items():
        row = levels[task_id]
        if task["mode"] == "backfill":
            excluded.append({"task_id": task_id, "reason": "HISTORICAL_BACKFILL",
                             "detail": "已完成回填，属于历史事实，不重新派发"})
            continue
        if row["level"] in ("READY", "READY_WITH_CAVEAT"):
            candidates.append((task_id, row))
        elif row["level"] == "NEEDS_REWORK":
            candidates.append((task_id, dict(row, level="READY_REWORK")))
        else:
            excluded.append({"task_id": task_id, "reason": row["level"],
                             "detail": "; ".join(row["reasons"])})

    candidates.sort(key=lambda pair: (ORDER.get(tasks[pair[0]]["priority"], 9),
                                      order[pair[0]]))
    selected, rejected_for_conflict = [], []
    for task_id, row in candidates:
        clash = None
        for chosen_id, _ in selected:
            for a in tasks[task_id]["owned_files"]:
                for b in tasks[chosen_id]["owned_files"]:
                    if checks._covers(a, b) or checks._covers(b, a):
                        clash = chosen_id
                        break
                if clash:
                    break
            if clash:
                break
        if clash:
            rejected_for_conflict.append({
                "task_id": task_id, "conflicts_with": clash,
                "reason": "OWNERSHIP_PARENT_CHILD_OR_EXACT",
                "detail": "与已选任务的所有权重叠（含父子目录）；同一轮不能并行，"
                          "先合并所有权或改到下一轮",
            })
            continue
        selected.append((task_id, row))

    rows = []
    for task_id, row in selected:
        task = tasks[task_id]
        mode = "REWORK" if row["level"] == "READY_REWORK" else "DISPATCH"
        rows.append({
            "task_id": task_id,
            "title": task["title"],
            "priority": task["priority"],
            "template": task["template"],
            "risk": task["risk"],
            "mode": mode,
            "readiness": row["level"],
            "reasons": row["reasons"],
            "owned_files": task["owned_files"],
            "depends_on": task["depends_on"],
            "pack_digest": (packs.get(task_id) or {}).get("pack_digest"),
            "caveats": (["外部依赖仅声明，开工前确认"]
                        if row["level"] == "READY_WITH_CAVEAT" else []) +
                       (["上次回传被拒；重新核对基线后重发，不要沿用旧结果"]
                        if mode == "REWORK" else []),
        })

    return {
        "schema": SCHEMA_SUGGEST,
        "batch_id": batch["batch_id"],
        "generated_at": util.now_iso(),
        "suggested_batch": rows,
        "parallel_width": len(rows),
        "excluded": excluded + rejected_for_conflict,
        "advisory": _advisory(batch, receipts, index),
        "ownership_roles": [{"task_id": r["task_id"], "role": r["role"],
                             "write_patterns": r["write_patterns"]}
                            for r in roles.values()],
        "dependency_order": checks.dependency_report(batch, index)["order"],
        "decision": "SUGGEST_ONLY",
        "requires_user_approval": True,
        "auto_approved": False,
        "auto_merged": False,
        "auto_executed": False,
        "authority": "none; the operator and the single integrator decide",
        "notes": [
            "本建议不创建任务、不写审批账本、不改变任何任务状态。",
            "并行宽度只按文件所有权与依赖计算，未考虑模型额度与人工带宽。",
            "回填任务与 open_items 只作为历史/待办参考，不进入派发候选。",
        ],
    }
