# -*- coding: utf-8 -*-
"""Turn a preflight report into an operator-readable, machine-checkable plan."""
from __future__ import annotations

import time

from . import fsutil, matrix, versions

SCHEMA = "agenthub.af05.plan/1"


def build(preflight: dict, *, snapshot_dir: str | None = None) -> dict:
    units = preflight["units"]
    steps = []
    for row in units:
        spec = matrix.unit(row["unit"])
        if row["op"] in ("DIRECT", "NOOP", "VERIFY"):
            continue
        steps.append({
            "order": len(steps) + 1,
            "unit": row["unit"],
            "title": row["title"],
            "from_format": row["format"],
            "to_format": row["expected_target_format"],
            "op": row["op"],
            "writes": spec.get("preserve") and _write_targets(row, spec) or [],
            "reversible": row["unit"] not in ("data.epoch", "authorization.epoch"),
            "rationale": matrix.OPS.get(row["op"], row["op"]),
        })
    return {
        "schema": SCHEMA,
        "generated_at": fsutil.now_iso(),
        "root": preflight["root"],
        "from": {"version": preflight["detected"], "epoch": preflight["detected_epoch"]},
        "to": {"version": preflight["target"], "epoch": preflight["target_epoch"]},
        "preconditions": [row for row in preflight["checks"] if row["ok"]],
        "steps": steps,
        "step_count": len(steps),
        "snapshot": {"dir": snapshot_dir or str(preflight["root"]) + "/.ahmig/snapshots",
                     "required_bytes": preflight["space"]["required_bytes"],
                     "free_bytes": preflight["space"]["free_bytes"]},
        "postconditions": [row["id"] + ": " + row["statement"] for row in matrix.INVARIANTS],
        "rollback": {"mechanism": "verified snapshot restore",
                     "contract": "ROLLBACK_CONTRACT.json"},
        "downgrade": {"decision": "BLOCK", "reason": "迁移后数据纪元单调，见 COMPATIBILITY_MATRIX.downgrade_policy"},
        "estimated_seconds": max(3, len(steps) * 2),
        "generated_ms": int(time.time() * 1000) % 100000,
    }


def _write_targets(row: dict, spec: dict) -> list[str]:
    table = {
        "registry.projects": ["panel/state/projects.json", "projects/*/.agenthub_personal/project_identity.json"],
        "project.state": ["projects/*/.agenthub_personal/state.json"],
        "n02.task_ledger": [row.get("detail", {}).get("rel", "var/n02.db")],
        "n02.history": [row.get("detail", {}).get("rel", "var/n02.db")],
        "n02.online_ledger": ["legacy/n02_online/*"],
        "engine.dispatch_ledger": [row.get("detail", {}).get("rel", "state/ledger.sqlite3")],
        "engine.leader": [row.get("detail", {}).get("rel", "leader.sqlite3")],
        "engine.plan_state": [row.get("detail", {}).get("rel", "state/plans/plan_state.sqlite3")],
        "quota.ledger": ["projects/*/.agenthub_personal/state/quota.sqlite3"],
        "config.n02": ["config/n02.json"],
        "n02.project_allowlist": ["config/n02.json"],
        "artifacts.index": [".ahmig/reports/ARTIFACT_HEALTH.json"],
        "data.epoch": [".ahmig/data_epoch.json"],
        "authorization.epoch": [".ahmig/authorization_epoch.json"],
        "data.meta": ["data_root.meta.json"],
    }
    return table.get(row["unit"], [])
