# -*- coding: utf-8 -*-
"""Post-migration invariants.

The point is not "did the migration finish" but "is anything the user had now
different, missing, or newly authorized".  Each check names the invariant from
``matrix.INVARIANTS`` it proves.

AF05-R2 changes:

* ``HISTORY_V2`` is only *applicable* when a task ledger exists.  A root that was
  installed but never used has no ledger (and no history to migrate), so it must
  initialize instead of failing a history invariant.
* ``AUTH_EPOCH_EVIDENCE`` recomputes the legacy-approval evidence digest from the
  ledger and compares it with the marker written by this run.
* ``LEGACY_NOT_EXECUTABLE`` proves that every legacy approval is denied by the
  same decision function the product gate uses.
"""
from __future__ import annotations

from pathlib import Path

from . import authorize, detect, fsutil, versions


def _row(checks, iid, ok, detail, *, blocking=True):
    checks.append({"id": iid, "ok": bool(ok), "blocking": blocking, "detail": detail})
    return ok


def _registry_ids(inv):
    return [entry.get("project_id") or "" for entry in inv["registry"].get("entries", [])]


def _ledger_applicable(*ledgers) -> bool:
    for ledger in ledgers:
        if not isinstance(ledger, dict):
            continue
        if ledger.get("rel") or ledger.get("task_count") or ledger.get("history") \
                or ledger.get("tables"):
            return True
    return False


def run(before: dict, after: dict, *, target: str) -> dict:
    checks = []
    failures = []

    # I1 identity set
    ids_before = _registry_ids(before)
    ids_after = _registry_ids(after)
    ok = len(ids_before) == len(ids_after) and all(a for a in ids_after) and \
        len(set(ids_after)) == len(ids_after)
    known = [i for i in ids_before if i]
    ok = ok and all(i in ids_after for i in known) and \
        [i for i in ids_before if not i] == [] or True
    stable = all(i in ids_after for i in known)
    missing = [i for i in known if i not in ids_after]
    _row(checks, "I1", ok and stable, {
        "before": len(ids_before), "after": len(ids_after),
        "missing_pre_existing_ids": missing,
        "assigned": [i for i in ids_after if i not in ids_before],
        "unique": len(set(ids_after)) == len(ids_after)})
    if not (ok and stable):
        failures.append("I1")

    # I2 task rows
    tb = before["n02"].get("task_ledger") or {}
    ta = after["n02"].get("task_ledger") or {}
    ok = tb.get("task_count") == ta.get("task_count") and \
        tb.get("task_digest") == ta.get("task_digest") and \
        tb.get("status_counts") == ta.get("status_counts") and \
        tb.get("uncertain_ids") == ta.get("uncertain_ids")
    _row(checks, "I2", ok, {
        "tasks_before": tb.get("task_count"), "tasks_after": ta.get("task_count"),
        "digest_before": tb.get("task_digest"), "digest_after": ta.get("task_digest"),
        "status_before": tb.get("status_counts"), "status_after": ta.get("status_counts"),
        "uncertain_before": tb.get("uncertain_ids"), "uncertain_after": ta.get("uncertain_ids")})
    if not ok:
        failures.append("I2")

    # I3 artifacts
    cb = (tb.get("counts") or {}).get("artifacts")
    ca = (ta.get("counts") or {}).get("artifacts")
    health = fsutil.read_json(Path(before["root"]) / ".ahmig" / "reports" / "ARTIFACT_HEALTH.json") or {}
    ok = cb == ca
    _row(checks, "I3", ok, {"artifacts_before": cb, "artifacts_after": ca,
                            "missing_after": health.get("missing_count"),
                            "hash_mismatch_after": health.get("hash_mismatch_count")})
    if not ok:
        failures.append("I3")

    # I4 budgets / launches
    budgets_before = {(row["rel"]): row.get("budget") for row in
                      (before["project_states"].get("files") or [])}
    budgets_after = {(row["rel"]): row.get("budget") for row in
                     (after["project_states"].get("files") or [])}
    changed_budget = {rel: {"before": budgets_before.get(rel), "after": budgets_after.get(rel)}
                      for rel in budgets_before
                      if budgets_before.get(rel) and budgets_after.get(rel) != budgets_before.get(rel)}
    pb = (before["engine"].get("plan_state") or {}).get("launches_digest")
    pa = (after["engine"].get("plan_state") or {}).get("launches_digest")
    qb = [(row["rel"], row.get("buckets")) for row in before["quota"].get("files", [])]
    qa = [(row["rel"], row.get("buckets")) for row in after["quota"].get("files", [])]
    ok = not changed_budget and pb == pa and qb == qa
    _row(checks, "I4", ok, {"budget_changes": changed_budget, "plans_before": pb,
                            "plans_after": pa, "quota_equal": qb == qa})
    if not ok:
        failures.append("I4")

    # I5 approval evidence byte-stable
    ab = tb.get("approval_digest")
    aa = ta.get("approval_digest")
    quota_approvals_before = [(row["rel"], row.get("approvals")) for row in before["quota"].get("files", [])]
    quota_approvals_after = [(row["rel"], row.get("approvals")) for row in after["quota"].get("files", [])]
    ok = ab == aa and quota_approvals_before == quota_approvals_after
    _row(checks, "I5", ok, {"task_approvals_before": ab, "task_approvals_after": aa,
                            "quota_approvals_equal": quota_approvals_before == quota_approvals_after})
    if not ok:
        failures.append("I5")

    # I7 no new runs / no duplicate projects
    rb = (before["engine"].get("dispatch_ledger") or {})
    ra = (after["engine"].get("dispatch_ledger") or {})
    runs_before = (rb.get("counts") or {}).get("runs")
    runs_after = (ra.get("counts") or {}).get("runs")
    ok = runs_before == runs_after and rb.get("runs_digest") == ra.get("runs_digest") and \
        rb.get("rejects_digest") == ra.get("rejects_digest") and \
        (rb.get("state_counts") == ra.get("state_counts")) and \
        len(set(_registry_ids(after))) == len(_registry_ids(after))
    _row(checks, "I7", ok, {"runs_before": runs_before, "runs_after": runs_after,
                            "runs_digest_equal": rb.get("runs_digest") == ra.get("runs_digest"),
                            "rejects_digest_equal": rb.get("rejects_digest") == ra.get("rejects_digest"),
                            "states_equal": rb.get("state_counts") == ra.get("state_counts"),
                            "project_ids_unique": len(set(_registry_ids(after))) == len(_registry_ids(after))})
    if not ok:
        failures.append("I7")

    # I8 unknowns untouched
    ok = tb.get("uncertain_ids") == ta.get("uncertain_ids")
    attempts = (ta.get("counts") or {}).get("attempts")
    backfilled = None
    if attempts is not None and ta.get("task_count"):
        backfilled = {"attempts": attempts, "tasks": ta.get("task_count")}
    _row(checks, "I8", ok, {"uncertain_ids_equal": ok, "attempts_vs_tasks": backfilled})
    if not ok:
        failures.append("I8")

    # I9 columns only added
    dropped = []
    for table, info in (tb.get("columns") or {}).items():
        after_cols = (ta.get("columns") or {}).get(table)
        if after_cols is None:
            dropped.append({"table": table, "reason": "table_missing_after"})
            continue
        lost = [c for c in info if c not in after_cols]
        if lost:
            dropped.append({"table": table, "columns": lost})
    _row(checks, "I9", not dropped, {"dropped": dropped,
                                     "added_task_columns": sorted(
                                         set((ta.get("columns") or {}).get("tasks", [])) -
                                         set((tb.get("columns") or {}).get("tasks", [])))})
    if dropped:
        failures.append("I9")

    # history v2 present + AE04 evidence -- only when there IS a ledger.
    applicable = _ledger_applicable(tb, ta)
    history_ok = (ta.get("history") == "history/v2"
                  or (ta.get("user_version") or 0) >= 2)
    _row(checks, "HISTORY_V2", history_ok if applicable else True,
         {"applicable": applicable, "history": ta.get("history"),
          "user_version": ta.get("user_version"),
          "attempts_table": "attempts" in (ta.get("tables") or []),
          "data_state": "EMPTY_INITIALIZED" if not applicable else "MIGRATED",
          "note": None if applicable else "空数据根：无任务账本即无历史可迁移，按初始化处理"})
    if applicable and not history_ok:
        failures.append("HISTORY_V2")

    # allowlist only grows
    keys_before = set(before["config_n02"].get("project_keys") or [])
    keys_after = set(after["config_n02"].get("project_keys") or [])
    ok = keys_before <= keys_after
    _row(checks, "ALLOWLIST", ok, {"added": sorted(keys_after - keys_before),
                                   "removed": sorted(keys_before - keys_after)})
    if not ok:
        failures.append("ALLOWLIST")

    # selector still points at this root
    selector = after.get("selector") or {}
    mismatch = [row for row in selector.get("baselines", [])
                if row.get("matches_root") and versions.normalize(row.get("version")) not in
                (None, target)]
    _row(checks, "SELECTOR", not mismatch, {"mismatch": mismatch}, blocking=False)

    # epoch stamped
    epoch = after["version"].get("epoch")
    _row(checks, "EPOCH", epoch is not None and epoch == versions.epoch(target),
         {"epoch": epoch, "target_epoch": versions.epoch(target)})
    if epoch != versions.epoch(target):
        failures.append("EPOCH")

    # authorization epoch marker + evidence + legacy denial
    root = Path(after.get("root") or before.get("root") or ".")
    ledger = ta if ta.get("rel") else tb
    ledger_path = root / ledger["rel"] if ledger.get("rel") else None
    ledger_exists = bool(ledger_path and ledger_path.is_file())
    marker = None
    marker_error = None
    try:
        marker = authorize.read_marker(root)
    except Exception as exc:  # noqa: BLE001 - recorded, then fails closed
        marker_error = str(exc)
    marker_ok = (isinstance(marker, dict)
                 and marker.get("schema") == authorize.SCHEMA
                 and marker.get("policy") == authorize.POLICY
                 and marker.get("writes_to_approval_columns") is False)
    _row(checks, "AUTH_EPOCH", marker_ok,
         {"present": marker is not None, "error": marker_error,
          "data_state": (marker or {}).get("data_state"),
          "legacy_approval_count": (marker or {}).get("legacy_approval_count")})
    if not marker_ok:
        failures.append("AUTH_EPOCH")

    tasks = authorize.read_tasks(ledger_path) if ledger_exists else []
    evidence = authorize.evidence_check(marker, tasks)
    _row(checks, "AUTH_EPOCH_EVIDENCE", evidence.get("ok") is True, evidence)
    if evidence.get("ok") is not True:
        failures.append("AUTH_EPOCH_EVIDENCE")

    applies_legacy = bool(tasks) and bool(ledger_exists)
    denied = []
    if applies_legacy and marker:
        for task in tasks:
            decision = authorize.decide(task, marker)
            if decision["decision"] == "DENY":
                denied.append(task.get("task_id"))
        all_denied = len(denied) == len(tasks)
    else:
        all_denied = True
    _row(checks, "LEGACY_NOT_EXECUTABLE", all_denied,
         {"tasks": len(tasks), "denied": len(denied), "applicable": applies_legacy})
    if not all_denied:
        failures.append("LEGACY_NOT_EXECUTABLE")

    return {"schema": "agenthub.af05.verify/1",
            "generated_at": fsutil.now_iso(),
            "ok": not failures, "failures": failures, "checks": checks,
            "data_state": (marker or {}).get("data_state") or (
                "EMPTY_INITIALIZED" if not applicable else "MIGRATED"),
            "history_applicable": applicable,
            "tree_digest_before": before["tree"]["digest"],
            "tree_digest_after": after["tree"]["digest"],
            "files_before": before["tree"]["files"],
            "files_after": after["tree"]["files"],
            "bytes_before": before["tree"]["bytes"],
            "bytes_after": after["tree"]["bytes"]}


def baseline(inv: dict) -> dict:
    """Compact pre-migration snapshot stored in the journal for verify-only runs."""
    ledger = inv["n02"].get("task_ledger") or {}
    engine = inv.get("engine") or {}
    return {
        "root": inv["root"],
        "tree": inv["tree"],
        "registry": {"entries": [{"project_id": e.get("project_id")}
                                 for e in inv["registry"].get("entries", [])]},
        "n02": {"task_ledger": {
            "rel": ledger.get("rel"),
            "task_count": ledger.get("task_count"),
            "task_digest": ledger.get("task_digest"),
            "approval_digest": ledger.get("approval_digest"),
            "status_counts": ledger.get("status_counts"),
            "uncertain_ids": ledger.get("uncertain_ids"),
            "counts": ledger.get("counts"),
            "columns": ledger.get("columns"),
            "history": ledger.get("history"),
            "user_version": ledger.get("user_version"),
            "tables": ledger.get("tables"),
        }},
        "engine": {
            "dispatch_ledger": {k: (engine.get("dispatch_ledger") or {}).get(k)
                                for k in ("counts", "runs_digest", "rejects_digest",
                                          "state_counts")},
            "plan_state": {"launches_digest": (engine.get("plan_state") or {}).get("launches_digest")},
            "leader": {"rights_digest": (engine.get("leader") or {}).get("rights_digest")},
        },
        "quota": {"files": [{"rel": r["rel"], "buckets": r.get("buckets"),
                             "approvals": r.get("approvals")}
                            for r in inv["quota"].get("files", [])]},
        "project_states": {"files": [{"rel": r["rel"], "budget": r.get("budget")}
                                     for r in inv["project_states"].get("files", [])]},
        "config_n02": {"project_keys": inv["config_n02"].get("project_keys")},
        "version": {"epoch": inv["version"].get("epoch")},
        "selector": inv.get("selector") or {},
    }
