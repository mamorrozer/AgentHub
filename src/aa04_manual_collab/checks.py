# -*- coding: utf-8 -*-
"""Pre-dispatch and post-import checks over a whole batch.

Covers the five questions the operator used to answer by hand:

1. dependency satisfied?   (local receipts + external declarations)
2. who may write?          (mode-aware ownership model, one source of truth
                            shared with ``suggest``)
3. wrong baseline?          (declared vs exported vs recomputed now, plus the
                            import-time binding for historical tasks)
4. result trustworthy?      (receipt fatal codes, fact classes)
5. what is historical?      (backfill tasks are read-only facts, never writers)

Ownership rules, identical in ``check`` and ``suggest``:

* two *active* dispatch writers whose globs cover each other (parent/child or
  identical) are an **error** — the batch cannot be handed out;
* two purely read-only actors may share a read scope — recorded as info;
* a historical backfill never gains write authority, so it can never conflict
  with a writer over writes; reading a region that an active writer owns is a
  warning, not silently allowed.
"""
from __future__ import annotations

from pathlib import Path

from . import (SCHEMA_CHECK, SCHEMA_OWNERSHIP, READ_ONLY_KINDS,
               baseline as baseline_mod, snapshot as snapshot_mod, util)


def latest_receipts(receipts: list[dict]) -> dict:
    index = {}
    for receipt in receipts:
        key = receipt["task_id"]
        if key not in index or receipt["imported_at"] >= index[key]["imported_at"]:
            index[key] = receipt
    return index


def _covers(left: str, right: str) -> bool:
    left, right = util.norm_rel(left), util.norm_rel(right)
    if left == right:
        return True
    lp, rp = util.prefix_of(left), util.prefix_of(right)
    if left.endswith("/**") and (right == lp or right.startswith(lp + "/")):
        return True
    if right.endswith("/**") and (left == rp or left.startswith(rp + "/")):
        return True
    return False


def _partial_overlap(left: str, right: str) -> bool:
    if _covers(left, right) or _covers(right, left):
        return False
    lp, rp = util.prefix_of(left), util.prefix_of(right)
    return lp == rp or lp.startswith(rp + "/") or rp.startswith(lp + "/")


def ownership_model(batch: dict, receipts: list[dict] | None = None) -> dict:
    """The single ownership view used by both ``check`` and ``suggest``."""
    index = latest_receipts(receipts or [])
    rows = []
    for task in batch["tasks"]:
        receipt = index.get(task["task_id"])
        returned = bool(receipt and receipt.get("success"))
        if task["mode"] == "backfill":
            role = "HISTORICAL_READ_ONLY"
            writers, readers = [], list(task["observed_scope"]) + \
                (list(task["baseline"]["paths"]) if task["baseline"]["root"] == "project" else [])
            active = False
        else:
            active = not returned
            writers = list(task["owned_files"]) if active else []
            readers = list(task["baseline"]["paths"]) if task["baseline"]["root"] == "project" else []
            if returned:
                role = "DISPATCH_RETURNED"
            elif task["kind"] in READ_ONLY_KINDS:
                role = "READ_ONLY_AUDIT"
            else:
                role = "ACTIVE_WRITER"
        rows.append({
            "task_id": task["task_id"],
            "mode": task["mode"],
            "kind": task["kind"],
            "role": role,
            "active": active,
            "write_patterns": writers,
            "read_patterns": readers,
            "write_authority": "NONE" if task["mode"] == "backfill" else
                               ("ACTIVE" if active else "RETURNED"),
            "returned": returned,
        })
    return {"schema": SCHEMA_OWNERSHIP, "batch_id": batch["batch_id"],
            "tasks": rows}


def ownership_conflicts(batch: dict, reuse, receipts: list[dict] | None = None) -> dict:
    model = ownership_model(batch, receipts)
    rows = model["tasks"]
    conflicts, overlap, read_sharing, read_write = [], [], [], []

    writers = [r for r in rows if r["write_patterns"]]
    for index, left in enumerate(writers):
        for right in writers[index + 1:]:
            for a in left["write_patterns"]:
                for b in right["write_patterns"]:
                    if a == b:
                        conflicts.append({
                            "kind": "SHARED_FILE_OWNERSHIP", "severity": "error",
                            "path": a, "paths": [a, b],
                            "tasks": [left["task_id"], right["task_id"]],
                            "detail": "两个活跃写入任务拥有同一路径",
                            "detector": "aa04.practical"})
                        continue
                    if _covers(a, b) or _covers(b, a):
                        conflicts.append({
                            "kind": "OWNERSHIP_PARENT_CHILD", "severity": "error",
                            "path": a, "paths": [a, b],
                            "tasks": [left["task_id"], right["task_id"]],
                            "detail": "父/子目录互相覆盖：一个写入者的 glob 会落进另一个"
                                      "写入者的目录，必须阻断派发",
                            "detector": "aa04.practical"})
                        continue
                    if _partial_overlap(a, b):
                        overlap.append({
                            "kind": "OWNERSHIP_PREFIX_OVERLAP",
                            "severity": "warning", "paths": [a, b],
                            "tasks": [left["task_id"], right["task_id"]],
                            "detail": "同一前缀的不同 glob，可能写同一文件"})

    readers = [r for r in rows if r["read_patterns"] and
               (r["mode"] == "backfill" or r["kind"] in READ_ONLY_KINDS)]
    for index, left in enumerate(readers):
        for right in readers[index + 1:]:
            shared = []
            for a in left["read_patterns"]:
                for b in right["read_patterns"]:
                    if _covers(a, b) or _covers(b, a):
                        shared.append(a if _covers(a, b) else b)
            if shared:
                read_sharing.append({
                    "kind": "SHARED_READ_SCOPE", "severity": "info",
                    "tasks": [left["task_id"], right["task_id"]],
                    "paths": sorted(set(shared)),
                    "detail": "两个纯只读任务共享读取范围：允许，不产生写权限"})

    for hist in [r for r in rows if r["mode"] == "backfill"]:
        for writer in writers:
            for scope in hist["read_patterns"]:
                if any(_covers(w, scope) or _covers(scope, w)
                       for w in writer["write_patterns"]):
                    read_write.append({
                        "kind": "HISTORY_SCOPE_BUSY", "severity": "warning",
                        "tasks": [hist["task_id"], writer["task_id"]],
                        "path": scope,
                        "detail": "历史观察范围正被活跃写入者占用：读到的是移动目标"})
                    break

    conflicts = _merge_detector(conflicts, batch, reuse)
    return {
        "schema": "aa04.ownership-check/1",
        "model": model,
        "conflicts": conflicts,
        "overlap_risks": overlap,
        "read_sharing": read_sharing,
        "history_scope_busy": read_write,
        "errors": len([r for r in conflicts if r["severity"] == "error"]),
        "clean": not conflicts,
        "rules": [
            "活跃写入任务的父/子目录重叠 = error（阻断）",
            "同一路径被两个活跃写入任务声明 = error（阻断）",
            "两个纯只读任务共享读取范围 = info（允许）",
            "历史回填不产生写权限，因此不参与写入冲突",
        ],
    }


def _merge_detector(conflicts: list[dict], batch: dict, reuse) -> list[dict]:
    """Keep the reused W12 detector as a second opinion, never the only one."""
    if not getattr(reuse, "w12_conflicts", None):
        return conflicts
    modules = [{"task_id": t["task_id"], "owned_files": t["owned_files"],
                "interfaces": t.get("interface") or {},
                "risk": t["risk"], "flags": []}
               for t in batch["tasks"] if t["mode"] == "dispatch"]
    try:
        report = reuse.w12_conflicts.detect({"goal_id": batch["batch_id"],
                                             "modules": modules,
                                             "release": {"dir": "release"}})
    except Exception:  # noqa: BLE001 - optional second opinion
        return conflicts
    seen = {(c["kind"], tuple(sorted(c.get("tasks") or []))) for c in conflicts}
    for item in report.get("conflicts") or []:
        key = (item.get("kind"), tuple(sorted(item.get("tasks") or [])))
        if key in seen:
            continue
        conflicts.append(dict(item, detector="w12.conflicts.detect"))
        seen.add(key)
    return conflicts


def _evidence_exists(batch: dict, item: dict) -> bool:
    evidence = item.get("evidence") or ""
    if not evidence:
        return False
    return (Path(batch["project_root"]) / util.norm_rel(evidence)).is_file()


def dependency_report(batch: dict, receipts: dict) -> dict:
    local = {t["task_id"]: t["depends_on"] for t in batch["tasks"]}
    external = {t["task_id"]: t["external_dependencies"] for t in batch["tasks"]}
    rows = []
    for task_id, deps in local.items():
        blockers, caveats = [], []
        for dep in deps:
            receipt = receipts.get(dep)
            state = "NO_RESULT" if receipt is None else receipt["state"]
            if receipt is None or not receipt.get("success"):
                blockers.append({"code": "LOCAL_DEP_UNSATISFIED", "dep": dep,
                                 "observed": state})
        for item in external[task_id]:
            state = item["state"]
            if state == "OPEN":
                blockers.append({"code": "EXTERNAL_DEP_OPEN", "dep": item["ref"],
                                 "observed": state})
            elif state == "ACKNOWLEDGED":
                caveats.append({"code": "EXTERNAL_DEP_ACKNOWLEDGED",
                                "dep": item["ref"],
                                "note": item["note"] or "由清单声明，未经独立核实"})
            elif state == "VERIFIED_PRESENT":
                if not _evidence_exists(batch, item):
                    blockers.append({"code": "EXTERNAL_DEP_EVIDENCE_MISSING",
                                     "dep": item["ref"],
                                     "observed": "evidence not found"})
        rows.append({"task_id": task_id, "local": deps,
                     "external": external[task_id],
                     "blockers": blockers, "caveats": caveats,
                     "ok": not blockers})
    return {"schema": "aa04.dependency-check/1", "tasks": rows,
            "order": _order(local),
            "clean": all(row["ok"] for row in rows)}


def _order(deps: dict) -> list:
    remaining = {k: set(v) for k, v in deps.items()}
    order = []
    while remaining:
        ready = sorted(k for k, v in remaining.items() if not v)
        if not ready:
            return order + ["CYCLE:" + ",".join(sorted(remaining))]
        for key in ready:
            order.append(key)
            remaining.pop(key)
        for value in remaining.values():
            value.difference_update(ready)
    return order


def baseline_report(batch: dict, packs: dict, receipts: dict) -> dict:
    rows = []
    for task in batch["tasks"]:
        pack = packs.get(task["task_id"])
        if not pack:
            rows.append({"task_id": task["task_id"], "status": "NO_PACK"})
            continue
        receipt = receipts.get(task["task_id"]) or {}
        binding = (receipt.get("baseline") or {}).get("binding") or ""
        snapshot = (receipt.get("baseline") or {}).get("snapshot") or {}
        row = {
            "task_id": task["task_id"],
            "mode": task["mode"],
            "export_digest": pack["baseline"]["digest"],
            "current_digest": None,
            "drift": "UNCHECKED",
            "return_declared": (receipt.get("baseline") or {}).get("declared", ""),
            "return_match": True,
            "binding": binding,
            "snapshot_verified": None,
        }
        if binding == "FROZEN_SNAPSHOT" and snapshot.get("folder"):
            check = snapshot_mod.verify_folder(snapshot["folder"])
            row["snapshot_verified"] = check["ok"]
            row["drift"] = "SNAPSHOT_BOUND" if check["ok"] else "SNAPSHOT_TAMPERED"
            row["current_digest"] = snapshot.get("baseline_digest")
        else:
            drift = baseline_mod.drift(pack, batch)
            row["drift"] = drift["status"]
            row["current_digest"] = drift.get("current_digest")
        declared = row["return_declared"]
        row["return_match"] = (not declared) or declared == pack["baseline"]["digest"]
        if declared and not row["return_match"]:
            row["drift"] = "RETURN_MISMATCH"
        rows.append(row)
    bad = [r for r in rows if r.get("drift") in ("DRIFT", "RETURN_MISMATCH",
                                                  "SNAPSHOT_TAMPERED")]
    return {"schema": "aa04.baseline-check/1", "tasks": rows,
            "drift_or_mismatch": [r["task_id"] for r in bad],
            "clean": not bad}


def readiness(batch: dict, packs: dict, receipts: dict) -> dict:
    rows = []
    for task in batch["tasks"]:
        tid = task["task_id"]
        receipt = receipts.get(tid)
        reasons, level = [], "READY"
        if receipt and receipt.get("success"):
            level = "RETURNED_SUCCESS"
            reasons.append(("已有可整合的回填（历史登记，不重新派发）"
                            if task["mode"] == "backfill" else
                            "已有可整合的回传（仍需独立合并流程）"))
        elif receipt and receipt["state"] in ("REJECTED_BY_CHECK", "PARTIAL",
                                              "BLOCKED_BY_EXECUTOR"):
            level = "NEEDS_REWORK"
            reasons.append("最近回执状态 %s：%s" % (receipt["state"],
                                                   ", ".join(receipt["fatal"]) or "-"))
        if level in ("READY", "NEEDS_REWORK"):
            for dep in task["depends_on"]:
                dep_receipt = receipts.get(dep)
                if not dep_receipt or not dep_receipt.get("success"):
                    level = "BLOCKED_BY_DEPENDENCY"
                    reasons.append("本地依赖 %s 未成功回传（%s）"
                                   % (dep, (dep_receipt or {}).get("state", "NO_RESULT")))
            for item in task["external_dependencies"]:
                if item["state"] == "OPEN":
                    level = "BLOCKED_EXTERNAL_DEPENDENCY"
                    reasons.append("外部依赖 %s 未关闭" % item["ref"])
                elif item["state"] == "ACKNOWLEDGED":
                    if level in ("READY", "READY_WITH_CAVEAT"):
                        level = "READY_WITH_CAVEAT"
                    reasons.append("外部依赖 %s 仅由清单声明" % item["ref"])
                elif item["state"] == "VERIFIED_PRESENT" and not _evidence_exists(batch, item):
                    level = "BLOCKED_EXTERNAL_DEPENDENCY"
                    reasons.append("外部依赖 %s 的证据文件不存在" % item["ref"])
        if tid not in packs:
            level = "NOT_PACKED"
            reasons.append("尚未导出任务包")
        rows.append({"task_id": tid, "mode": task["mode"], "level": level,
                     "historical": task["mode"] == "backfill",
                     "reasons": reasons,
                     "latest_receipt": receipt["state"] if receipt else None})
    return {"schema": "aa04.readiness/1", "tasks": rows}


def run(batch: dict, packs: dict, receipts: list[dict], reuse) -> dict:
    index = latest_receipts(receipts)
    deps = dependency_report(batch, index)
    own = ownership_conflicts(batch, reuse, receipts)
    base = baseline_report(batch, packs, index)
    ready = readiness(batch, packs, index)
    results = []
    for task in batch["tasks"]:
        receipt = index.get(task["task_id"])
        results.append({
            "task_id": task["task_id"],
            "mode": task["mode"],
            "state": receipt["state"] if receipt else "NO_RESULT",
            "checks_passed": sum(1 for c in (receipt or {}).get("checks", []) if c["ok"]),
            "checks_total": len((receipt or {}).get("checks", [])),
            "fatal": (receipt or {}).get("fatal", []),
        })
    return {
        "schema": SCHEMA_CHECK,
        "batch_id": batch["batch_id"],
        "generated_at": util.now_iso(),
        "dependencies": deps,
        "ownership": own,
        "baseline": base,
        "readiness": ready,
        "results": results,
        "summary": {
            "tasks": len(batch["tasks"]),
            "returned": sum(1 for r in results if r["state"] != "NO_RESULT"),
            "ready_for_review": sum(1 for r in results
                                    if r["state"] == "READY_FOR_INTEGRATION_REVIEW"),
            "rejected": sum(1 for r in results if r["state"] == "REJECTED_BY_CHECK"),
            "dependency_blocked": sum(1 for r in ready["tasks"]
                                      if r["level"].startswith("BLOCKED")),
            "ownership_errors": own["errors"],
            "ownership_parent_child": sum(1 for c in own["conflicts"]
                                          if c["kind"] == "OWNERSHIP_PARENT_CHILD"),
            "read_scope_shares": len(own["read_sharing"]),
            "baseline_problems": len(base["drift_or_mismatch"]),
            "historical": sum(1 for t in batch["tasks"] if t["mode"] == "backfill"),
        },
        "authority": "projection-only; no approval, no merge, no dispatch",
        "notes": ["依赖检查只读回执与清单声明，不重新派发任务。",
                  "所有权在派发前就应解决；本工具只报告，不自动合并任务。",
                  "回填任务属于历史事实，不产生写权限，也不进入派发候选。"],
    }
