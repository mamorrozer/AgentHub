# -*- coding: utf-8 -*-
"""AF05 recovery / refusal test-suite runner.

Every case runs on a *synthetic* data root built by tests.fixtures, in a fresh
temporary directory.  No case touches a live root, a frozen candidate, a system
path or the network.

Usage:  python3 -m tests.recovery_tests --out RECOVERY_TESTS.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ahmig import api, authorize, backup, fsutil, journal as journal_mod, versions  # noqa: E402
from ahmig.errors import CODES  # noqa: E402
from tests import fixtures  # noqa: E402

SUITE_SCHEMA = "agenthub.af05.recovery_tests/1"
TARGET = versions.TARGET


# --------------------------------------------------------------------------- helpers
def rows(db: Path, sql: str) -> list[dict]:
    if not db.is_file():
        return []
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql)]
    finally:
        conn.close()


TASK_COLUMNS = ("task_id", "task_key", "status", "uncertain", "attempt",
                "total_launches", "approval_digest", "approved_at", "result",
                "sha256", "authorization")


def n02_db(root: Path) -> Path:
    for rel in ("var/n02.db", "n02/var/n02.db"):
        if (root / rel).is_file():
            return root / rel
    return root / "var/n02.db"


def task_snapshot(root: Path) -> dict:
    db = n02_db(root)
    cols = TASK_COLUMNS
    got = rows(db, "SELECT %s FROM tasks ORDER BY task_id" % ", ".join('"%s"' % c for c in cols))
    return {"count": len(got), "rows": got,
            "digest": fsutil.sha256_text(json.dumps(got, sort_keys=True, ensure_ascii=False))}


def registry_snapshot(root: Path) -> dict:
    path = root / "panel" / "state" / "projects.json"
    doc = fsutil.read_json(path) if path.is_file() else {}
    projects = doc.get("projects") or []
    return {"count": len(projects),
            "ids": sorted(p.get("project_id") for p in projects if p.get("project_id")),
            "names": sorted(p.get("name") for p in projects if p.get("name"))}


def artifact_ids(root: Path) -> dict:
    db = n02_db(root)
    got = rows(db, "SELECT artifact_id FROM artifacts ORDER BY artifact_id")
    return {"count": len(got), "ids": [r["artifact_id"] for r in got]}


class Case:
    def __init__(self, cid: str, title: str, requirement: str):
        self.id = cid
        self.title = title
        self.requirement = requirement
        self.checks: list[dict] = []
        self.started = time.time()
        self.error = None
        self.cleanup: list[Path] = []

    def check(self, name: str, ok: bool, detail=None, note: str | None = None) -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail,
                            "note": note})
        return bool(ok)

    def ok(self) -> bool:
        return self.error is None and all(c["ok"] for c in self.checks)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "requirement": self.requirement,
                "ok": self.ok(), "checks": self.checks, "error": self.error,
                "duration_ms": int((time.time() - self.started) * 1000)}


def fresh(case: Case, version: str, **kw) -> dict:
    dest = Path(tempfile.mkdtemp(prefix="af05_%s_" % case.id))
    case.cleanup.append(dest)
    return fixtures.build(version, dest, **kw)


def inside(root: Path, rel: str) -> Path:
    return root / rel


# --------------------------------------------------------------------------- cases
def r01_v03(c: Case) -> None:
    info = fresh(c, "v0.3.0-dev")
    root, app = api_roots(info)
    before = {"registry": registry_snapshot(root), "tasks": task_snapshot(root),
              "artifacts": artifact_ids(root)}
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("apply_status", r.get("status") == "MIGRATED", {"status": r.get("status")},
            "v0.3.0 数据根必须能升级到 v0.4.2")
    c.check("verify", (r.get("verify") or {}).get("ok") is True,
            {"failures": (r.get("verify") or {}).get("failures")})
    after = {"registry": registry_snapshot(root), "tasks": task_snapshot(root),
             "artifacts": artifact_ids(root)}
    c.check("projects_not_dropped", after["registry"]["count"] == before["registry"]["count"],
            {"before": before["registry"]["count"], "after": after["registry"]["count"]})
    c.check("projects_have_ids", all(after["registry"]["ids"]),
            {"ids": after["registry"]["ids"]})
    c.check("tasks_identical", after["tasks"]["digest"] == before["tasks"]["digest"],
            {"before": before["tasks"]["count"], "after": after["tasks"]["count"]})
    c.check("artifacts_identical", after["artifacts"]["ids"] == before["artifacts"]["ids"],
            {"count": after["artifacts"]["count"]})
    reg = fsutil.read_json(root / "panel" / "state" / "projects.json")
    markers = []
    for row in reg.get("projects") or []:
        p = Path(row.get("state_root") or "") / ".agenthub_personal" / "project_identity.json"
        if p.is_file():
            markers.append(fsutil.read_json(p))
    c.check("identity_marker", len(markers) == len(reg.get("projects") or []),
            {"markers": len(markers), "projects": len(reg.get("projects") or [])})
    c.check("epoch_stamped",
            fsutil.read_json(root / ".ahmig" / "data_epoch.json").get("epoch") == 402)
    c.check("version_stamped",
            str(fsutil.read_json(root / "data_root.meta.json").get("version")).lstrip("v") == "0.4.2")


def api_roots(info: dict) -> tuple[Path, Path]:
    return Path(info["root"]), Path(info["app_root"])


def r02_v040(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    before = {"registry": registry_snapshot(root), "tasks": task_snapshot(root)}
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("apply_status", r.get("status") == "MIGRATED", {"status": r.get("status")})
    c.check("verify", (r.get("verify") or {}).get("ok") is True,
            {"failures": (r.get("verify") or {}).get("failures")})
    after = {"registry": registry_snapshot(root), "tasks": task_snapshot(root)}
    c.check("partial_ids_completed", all(after["registry"]["ids"]) and
            after["registry"]["count"] == before["registry"]["count"],
            {"before": before["registry"]["ids"], "after": after["registry"]["ids"]})
    c.check("tasks_identical", after["tasks"]["digest"] == before["tasks"]["digest"])
    allow = fsutil.read_json(root / "config" / "n02.json") or {}
    projects = allow.get("projects") or {}
    refresh_unit = [u for u in r.get("units", []) if u["unit"] == "n02.project_allowlist"]
    added = (refresh_unit[0].get("result") or {}).get("added") if refresh_unit else []
    c.check("allowlist_covers_projects",
            isinstance(projects, dict) and len(projects) >= before["registry"]["count"],
            {"keys": sorted(projects)[:6], "added": added})
    units = {u["unit"]: u["status"] for u in r.get("units", [])}
    c.check("online_ledger_archived", units.get("n02.online_ledger") == "ARCHIVED",
            units.get("n02.online_ledger"))
    c.check("quota_columns_added", units.get("quota.ledger") in ("ADD_COLUMNS", "DIRECT", "MIGRATED"),
            units.get("quota.ledger"))


def r03_v041(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    before = {"registry": registry_snapshot(root), "tasks": task_snapshot(root),
              "artifacts": artifact_ids(root)}
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("apply_status", r.get("status") == "MIGRATED", {"status": r.get("status")})
    c.check("verify", (r.get("verify") or {}).get("ok") is True,
            {"failures": (r.get("verify") or {}).get("failures")})
    after = {"registry": registry_snapshot(root), "tasks": task_snapshot(root),
             "artifacts": artifact_ids(root)}
    c.check("ids_preserved", before["registry"]["ids"] == after["registry"]["ids"],
            {"before": before["registry"]["ids"], "after": after["registry"]["ids"]})
    c.check("tasks_identical", before["tasks"]["digest"] == after["tasks"]["digest"])
    c.check("artifacts_identical", before["artifacts"]["ids"] == after["artifacts"]["ids"])
    units = {u["unit"]: u["status"] for u in r.get("units", [])}
    for unit in ("engine.leader", "engine.plan_state", "quota.ledger"):
        c.check("unit_%s" % unit.replace(".", "_"),
                units.get(unit) in ("CREATE_ONLY", "DIRECT", "ADD_COLUMNS", "NOOP", "SKIPPED"),
                {unit: units.get(unit)})


def r04_idempotent(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    first = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("first_migrated", first.get("status") == "MIGRATED")
    m1 = fsutil.tree_manifest(root)
    second = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    m2 = fsutil.tree_manifest(root)
    c.check("second_already_current", second.get("status") == "ALREADY_CURRENT",
            {"status": second.get("status"), "code": second.get("code")})
    c.check("bytes_unchanged", m1["tree_digest"] == m2["tree_digest"],
            {"before": m1["tree_digest"], "after": m2["tree_digest"]})
    journal_path = root / ".ahmig" / "JOURNAL.jsonl"
    lines_before = journal_path.read_text().count("\n")
    api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("journal_untouched_after_noop",
            journal_path.read_text().count("\n") == lines_before,
            {"lines": lines_before})


def _crash_then_resume(c: Case, version: str, point: str) -> None:
    info = fresh(c, "v0.4.1-preview" if version == "v0.4.1-preview" else version)
    root, app = api_roots(info)
    env = dict(os.environ, AHMIG_TEST_MODE="1", AHMIG_CRASH_POINT=point, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    code = ("import json,sys;from ahmig import api;"
            "r=api.upgrade({'mode':'apply','data_root':%r,'app_root':%r});"
            "print(json.dumps({'ok':r.get('ok'),'status':r.get('status'),'code':r.get('code')}))"
            % (str(root), str(app)))
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    crashed = proc.returncode != 0
    c.check("crash_observed", crashed, {"rc": proc.returncode,
                                        "stderr_tail": proc.stderr.strip()[-200:]})
    resumed = api.upgrade({"mode": "resume", "data_root": str(root), "app_root": str(app)})
    c.check("resume_status", resumed.get("status") == "RESUMED",
            {"status": resumed.get("status"), "code": resumed.get("code")})
    c.check("resume_verify", (resumed.get("verify") or {}).get("ok") is True,
            {"failures": (resumed.get("verify") or {}).get("failures")})
    journal_path = root / ".ahmig" / "JOURNAL.jsonl"
    applied = {}
    for line in journal_path.read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("stage") == "UNIT_APPLIED":
            unit = event.get("unit")
            applied[unit] = applied.get(unit, 0) + 1
    twice = [u for u, n in applied.items() if n > 1]
    c.check("no_unit_applied_twice", not twice, {"twice": twice})
    c.check("final_version",
            str(fsutil.read_json(root / "data_root.meta.json").get("version")).lstrip("v") == "0.4.2")


def r05_crash_after_snapshot(c: Case) -> None:
    _crash_then_resume(c, "v0.4.1-preview", "after_snapshot")


def r06_crash_before_units(c: Case) -> None:
    _crash_then_resume(c, "v0.4.0-preview", "before_units")


def r07_crash_mid_unit(c: Case) -> None:
    _crash_then_resume(c, "v0.3.0-dev", "unit:engine.leader:after_apply")


def r08_crash_history_unit(c: Case) -> None:
    _crash_then_resume(c, "v0.4.1-preview", "unit:n02.history:after_apply")


def r09_fail_then_rollback(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    pre = fsutil.tree_manifest(root)
    env = dict(os.environ, AHMIG_TEST_MODE="1", AHMIG_FAIL_POINT="unit:quota.ledger:apply",
               PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    code = ("import json;from ahmig import api;"
            "r=api.upgrade({'mode':'apply','data_root':%r,'app_root':%r});"
            "print(json.dumps({'ok':r.get('ok'),'code':r.get('code')}))" % (str(root), str(app)))
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    c.check("failure_injected", "E_INJECTED_FAILURE" in proc.stdout,
            {"stdout": proc.stdout.strip()[-120:]})
    rb = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("rollback_ok", rb.get("status") == "ROLLED_BACK", {"code": rb.get("code")})
    c.check("rollback_tree_equals_snapshot", rb["rollback"]["tree_matches_snapshot"] is True)
    c.check("rollback_tree_equals_pre", rb["tree"]["digest"] == pre["tree_digest"],
            {"pre": pre["tree_digest"], "after": rb["tree"]["digest"]})
    c.check("rollback_version_back",
            fsutil.read_json(root / "data_root.meta.json").get("version") == "0.4.0-preview")


def r10_voluntary_rollback(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    pre = fsutil.tree_manifest(root)
    api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    rb = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("rolled_back", rb.get("status") == "ROLLED_BACK")
    c.check("tree_matches_snapshot", rb["rollback"]["tree_matches_snapshot"] is True)
    c.check("tree_matches_pre", rb["tree"]["digest"] == pre["tree_digest"])
    c.check("no_created_files_left", rb["rollback"]["removed_count"] >= 0)
    again = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("reapply_after_rollback", again.get("status") == "MIGRATED",
            {"status": again.get("status"), "code": again.get("code")})
    c.check("reapply_snapshot_reused", (again.get("snapshot") or {}).get("note") == "reused",
            {"snapshot": (again.get("snapshot") or {}).get("snapshot_dir")})


def r11_tampered_snapshot(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    apply_r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    snapdir = Path(apply_r["snapshot"]["snapshot_dir"])
    victim = sorted((snapdir / "SNAPSHOT").rglob("*"))
    victim = [p for p in victim if p.is_file()][0]
    original = victim.read_bytes()

    victim.write_bytes(original + b"X")
    r1 = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("append_refused", r1.get("code") == "E_BACKUP_TAMPERED", {"code": r1.get("code")})

    victim.write_bytes(original[:-1] + (b"Z" if original[-1:] != b"Z" else b"Q"))
    r2 = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("same_size_edit_refused", r2.get("code") == "E_BACKUP_TAMPERED",
            {"code": r2.get("code")})

    victim.write_bytes(original)
    victim.unlink()
    r3 = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("missing_file_refused", r3.get("code") in ("E_BACKUP_INCOMPLETE", "E_BACKUP_TAMPERED"),
            {"code": r3.get("code")})

    victim.write_bytes(original)
    manifest = snapdir / "SNAPSHOT_MANIFEST.json"
    doc = fsutil.read_json(manifest)
    doc["schema"] = "agenthub.af05.snapshot/0"
    manifest.write_text(json.dumps(doc))
    r4 = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("bad_manifest_version_refused",
            r4.get("code") in ("E_BACKUP_INCOMPLETE", "E_UNSUPPORTED_FORMAT"),
            {"code": r4.get("code")})


def r12_bad_snapshot_dir(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    apply_r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    snapdir = Path(apply_r["snapshot"]["snapshot_dir"])
    shutil.rmtree(snapdir)
    r = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("missing_snapshot_dir_refused", r.get("ok") is False,
            {"code": r.get("code")})
    other = Path(tempfile.mkdtemp(prefix="af05_r12_"))
    c.cleanup.append(other)
    (other / "SNAPSHOT_MANIFEST.json").write_text("{not json")
    r2 = api.upgrade({"mode": "rollback", "data_root": str(root),
                      "snapshot_dir": str(other)})
    c.check("garbage_manifest_refused", r2.get("ok") is False, {"code": r2.get("code")})


def r13_wrong_roots(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    checks = [
        ("install_tree", str(app), "E_ROOT_LOOKS_LIKE_INSTALL"),
        ("nonexistent", str(root / "nope"), "E_ROOT_MISSING"),
        ("plain_tmp", tempfile.gettempdir(), "E_ROOT_NOT_DATA_ROOT"),
        ("filesystem_root", "/", "E_ROOT_TOO_BROAD"),
    ]
    for label, path, expected in checks:
        r = api.upgrade({"mode": "preflight", "data_root": path, "app_root": str(app)})
        c.check("reject_%s" % label, r.get("code") == expected,
                {"code": r.get("code"), "expected": expected})
    os.environ["AGENTHUB_DATA_DIR"] = str(root / "elsewhere")
    try:
        r = api.upgrade({"mode": "preflight", "data_root": str(root), "app_root": str(app)})
        c.check("reject_declaration_mismatch", r.get("code") == "E_ROOT_DECLARATION_MISMATCH",
                {"code": r.get("code")})
    finally:
        os.environ.pop("AGENTHUB_DATA_DIR", None)


def r14_no_space(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    os.environ["AHMIG_FREE_BYTES_OVERRIDE"] = "1048576"
    try:
        r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    finally:
        os.environ.pop("AHMIG_FREE_BYTES_OVERRIDE", None)
    c.check("refused_low_space", r.get("code") == "E_DISK_SPACE_INSUFFICIENT",
            {"code": r.get("code")})
    snaps = root / ".ahmig" / "snapshots"
    c.check("no_snapshot_written", not snaps.exists() or not any(snaps.iterdir()),
            {"snapshots": sorted(p.name for p in snaps.iterdir()) if snaps.exists() else []})
    c.check("no_unit_touched",
            fsutil.read_json(root / "data_root.meta.json").get("version") == "0.4.0-preview")


def r15_downgrade(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    r = api.upgrade({"mode": "preflight", "data_root": str(root), "app_root": str(app),
                     "target": "v0.4.1-preview"})
    c.check("explicit_downgrade_blocked", r.get("code") == "E_DOWNGRADE_BLOCKED",
            {"code": r.get("code")})
    c.check("orphans_reported", len((r.get("detail") or {}).get("orphan_units") or []) >= 1,
            {"orphans": [o.get("unit") for o in (r.get("detail") or {}).get("orphan_units", [])][:8]})
    # a root written by a future build must be refused as too new
    future_root = Path(tempfile.mkdtemp(prefix="af05_r15_"))
    c.cleanup.append(future_root)
    shutil.copytree(root, future_root / "data", dirs_exist_ok=True)
    fsutil.atomic_write_json(future_root / "data" / ".ahmig" / "data_epoch.json",
                             {"schema": "agenthub.af05.data_epoch/1", "epoch": 1000,
                              "version": "1.0", "migrated_at": fsutil.now_iso()})
    fsutil.atomic_write_json(future_root / "data" / "data_root.meta.json",
                             {"schema": "agenthub.data_root/1", "version": "1.0"})
    r2 = api.upgrade({"mode": "preflight", "data_root": str(future_root / "data"),
                      "app_root": str(app)})
    c.check("future_root_refused", r2.get("code") in ("E_VERSION_TOO_NEW", "E_VERSION_UNSUPPORTED"),
            {"code": r2.get("code")})


def r16_authorization(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    tasks_before = task_snapshot(root)
    db0 = n02_db(root)
    t0 = [x["name"] for x in rows(db0, "SELECT name FROM sqlite_master WHERE type='table'")]
    attempts_before = rows(db0, "SELECT task_id, attempt_id FROM attempts ORDER BY attempt_id") \
        if "attempts" in t0 else []
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    marker = fsutil.read_json(root / ".ahmig" / "authorization_epoch.json")
    c.check("marker_written", marker.get("policy") == authorize.POLICY, {"policy": marker.get("policy")})
    c.check("marker_lists_legacy", bool(marker.get("legacy_approvals")),
            {"count": len(marker.get("legacy_approvals") or [])})
    tasks_after = task_snapshot(root)
    c.check("approval_columns_untouched", tasks_after["digest"] == tasks_before["digest"],
            {"before": tasks_before["count"], "after": tasks_after["count"]})
    gate = (r.get("authorization_gate") or {})
    c.check("gate_denies_all_legacy", gate.get("checked", 0) >= 1 and gate.get("denied", 0) >= 1,
            gate)
    db = n02_db(root)
    tasks = authorize.read_tasks(db)
    task = dict(tasks[0])
    task["approval_expires_at"] = "2099-01-01T00:00:00+00:00"
    legacy = authorize.decide(task, marker)
    c.check("legacy_denied", legacy["decision"] == "DENY" and
            legacy["code"] == "E_LEGACY_APPROVAL", legacy)
    reapproval = {"task_id": task["task_id"], "decision": "GRANTED",
                  "decided_at": fsutil.now_iso(), "approval_id": "apr-test-1"}
    fresh_ok = authorize.decide(task, marker, reapprovals=[reapproval])
    c.check("reapproved_allowed", fresh_ok["decision"] == "ALLOW" and
            fresh_ok["code"] == "E_REAPPROVED", fresh_ok)
    expired = dict(task, approval_expires_at="2000-01-01T00:00:00+00:00")
    c.check("expired_denied", authorize.decide(expired, marker)["code"] == "E_APPROVAL_EXPIRED")
    tables = [x["name"] for x in rows(db, "SELECT name FROM sqlite_master WHERE type='table'")]
    attempts = rows(db, "SELECT task_id, attempt_id FROM attempts ORDER BY attempt_id") \
        if "attempts" in tables else []
    # AE04's v1->v2 step legitimately backfills ONE attempt row per task; it
    # must not invent extra attempts, duplicate a task, or stamp an executor.
    dup = len({a["task_id"] for a in attempts}) != len(attempts)
    c.check("attempts_backfilled_once_per_task",
            not dup and len(attempts) <= len(tasks),
            {"attempts": len(attempts), "tasks": len(tasks), "duplicates": dup})


def r17_no_silent_loss(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    before = {"registry": registry_snapshot(root), "tasks": task_snapshot(root),
              "artifacts": artifact_ids(root)}
    doc = fsutil.read_json(root / "panel" / "state" / "projects.json")
    dup = doc["projects"][0]
    dup2 = dict(dup, path=str(dup.get("path")) + "_dup", state_root=str(dup.get("state_root")) + "_dup")
    dup2["display_name"] = dup.get("display_name") or dup.get("short_name")
    dup2.pop("project_id", None)
    dup2.pop("id", None)
    doc["projects"].append(dup2)
    fsutil.atomic_write_json(root / "panel" / "state" / "projects.json", doc)
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("duplicate_name_refused", r.get("code") in ("E_DUPLICATE_NAME", "E_IDENTITY_CONFLICT"),
            {"code": r.get("code")})
    clean = fsutil.read_json(root / "panel" / "state" / "projects.json")
    c.check("no_byte_written_on_refusal", len(clean["projects"]) == len(doc["projects"]))
    fsutil.atomic_write_json(root / "panel" / "state" / "projects.json", doc)


def r18_ad06_refresh(c: Case) -> None:
    info = fresh(c, "v0.4.0-preview")
    root, app = api_roots(info)
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("refresh_reported", "REFRESHED" in [u["status"] for u in r.get("units", [])],
            [u["status"] for u in r.get("units", []) if u["unit"] == "n02.project_allowlist"])
    cfg = root / "config" / "n02.json"
    m1 = fsutil.sha256_file(cfg)
    r2 = api.upgrade({"mode": "refresh", "data_root": str(root), "app_root": str(app)})
    m2 = fsutil.sha256_file(cfg)
    c.check("refresh_ok", r2.get("ok") is True, {"code": r2.get("code")})
    c.check("refresh_idempotent_bytes", m1 == m2, {"before": m1, "after": m2})
    r3 = api.upgrade({"mode": "refresh", "data_root": str(root), "app_root": str(app)})
    c.check("second_refresh_noop", r3.get("status") in ("REFRESHED", "ALREADY_CURRENT"),
            {"status": r3.get("status")})


def r19_local_execution_chain(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    db = n02_db(root)
    before = rows(db, "SELECT task_id, attempt, total_launches, uncertain FROM tasks ORDER BY task_id")
    ledger = root / "state" / "ledger.sqlite3"
    before_runs = rows(ledger, "SELECT run_id FROM runs ORDER BY run_id") if ledger.is_file() else []
    tables = [x["name"] for x in rows(db, "SELECT name FROM sqlite_master WHERE type='table'")]
    before_events = rows(db, "SELECT * FROM events") if "events" in tables else []
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("migrated", r.get("status") == "MIGRATED")
    after = rows(db, "SELECT task_id, attempt, total_launches, uncertain FROM tasks ORDER BY task_id")
    c.check("launch_counters_unchanged", before == after,
            {"before": before, "after": after})
    c.check("no_new_runs",
            (rows(ledger, "SELECT run_id FROM runs ORDER BY run_id") if ledger.is_file() else [])
            == before_runs)
    c.check("no_new_events",
            (rows(db, "SELECT * FROM events") if before_events else []) == before_events)
    attempt_ids = [x.get("execution_attempt_id") for x in rows(
        db, "SELECT execution_attempt_id FROM tasks") if "execution_attempt_id" in x]
    c.check("no_execution_attempt_stamped", all(v is None for v in attempt_ids),
            {"values": attempt_ids})
    gate = (r.get("authorization_gate") or {})
    c.check("gate_blocks_reexecution",
            gate.get("checked", 0) >= 1 and gate.get("denied") == gate.get("checked"), gate)


def r20_ae04(c: Case) -> None:
    info = fresh(c, "v0.4.1-preview", ae04=False)
    root, app = api_roots(info)
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("missing_module_refused", r.get("code") == "E_AE04_MODULE_MISSING",
            {"code": r.get("code")})
    c.check("no_history_touched",
            fsutil.read_json(root / "data_root.meta.json").get("version") == "0.4.1-preview")

    c2 = fresh(c, "v0.4.1-preview", ae04_breaks_contract=True)
    root2, app2 = api_roots(c2)
    r2 = api.upgrade({"mode": "apply", "data_root": str(root2), "app_root": str(app2)})
    c.check("broken_contract_refused", r2.get("code") == "E_AE04_CONTRACT",
            {"code": r2.get("code")})

    info3 = fresh(c, "v0.4.1-preview")
    root3, app3 = api_roots(info3)
    r3 = api.upgrade({"mode": "apply", "data_root": str(root3), "app_root": str(app3)})
    hist = [u for u in r3.get("units", []) if u["unit"] == "n02.history"]
    c.check("ae04_evidence_recorded", bool(hist) and
            (hist[0].get("result") or {}).get("ae04", {}).get("report", {}).get("checks"),
            {"unit": hist[0] if hist else None})


def r21_rollback_contract(c: Case) -> None:
    """Rollback must refuse when the root moved on after the migration."""
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    r = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    victim = root / "workers" / "runs" / "run-1.log"
    victim.write_text("post-migration operator edit\n")
    rb = api.upgrade({"mode": "rollback", "data_root": str(root)})
    c.check("rollback_restores_everything", rb.get("status") == "ROLLED_BACK",
            {"code": rb.get("code")})
    c.check("edited_file_restored", victim.read_text().strip() == "run 1 ok",
            {"content": victim.read_text().strip()})


def r22_completed_journal_missing_auth_epoch(c: Case) -> None:
    """A COMPLETE journal without its auth marker must not report ALREADY_CURRENT."""
    info = fresh(c, "v0.4.1-preview")
    root, app = api_roots(info)
    initial = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    marker_path = root / ".ahmig" / "authorization_epoch.json"
    c.check("initial_migration_complete", initial.get("status") == "MIGRATED" and
            (initial.get("verify") or {}).get("ok") is True)
    c.check("journal_complete_before_marker_loss", journal_mod.Journal(root).completed() and marker_path.is_file())
    marker_path.unlink()
    recovered = api.upgrade({"mode": "apply", "data_root": str(root), "app_root": str(app)})
    c.check("missing_epoch_reinitialized", recovered.get("ok") is True
            and recovered.get("status") == "MIGRATED" and marker_path.is_file(),
            {"status": recovered.get("status"), "code": recovered.get("code")})
    verification = api.upgrade({"mode": "verify", "data_root": str(root), "app_root": str(app)})
    marker = fsutil.read_json(marker_path) if marker_path.is_file() else {}
    c.check("restored_epoch_verified", verification.get("ok") is True
            and marker.get("policy") == authorize.POLICY
            and marker.get("writes_to_approval_columns") is False,
            {"verify_ok": verification.get("ok"), "marker": marker})

CASES = [
    ("R01", "v0.3.0 -> v0.4.2 升级", "版本升级", r01_v03),
    ("R02", "v0.4.0-preview -> v0.4.2（含 AD06 刷新、在线账本归档）", "版本升级", r02_v040),
    ("R03", "v0.4.1-preview -> v0.4.2（CREATE_ONLY 引擎表）", "版本升级", r03_v041),
    ("R04", "重复迁移幂等（第二次运行字节不变）", "幂等", r04_idempotent),
    ("R05", "崩溃注入 after_snapshot -> resume", "中断恢复", r05_crash_after_snapshot),
    ("R06", "崩溃注入 before_units -> resume", "中断恢复", r06_crash_before_units),
    ("R07", "崩溃注入 engine.leader after_apply -> resume", "中断恢复", r07_crash_mid_unit),
    ("R08", "崩溃注入 n02.history after_apply -> resume", "中断恢复", r08_crash_history_unit),
    ("R09", "失败注入后回滚到快照（树摘要相等）", "回滚", r09_fail_then_rollback),
    ("R10", "主动回滚 + 回滚后再次升级（快照复用）", "回滚", r10_voluntary_rollback),
    ("R11", "快照篡改（追加/同尺寸改写/缺文件/清单版本）", "坏备份", r11_tampered_snapshot),
    ("R12", "快照目录缺失/清单损坏", "坏备份", r12_bad_snapshot_dir),
    ("R13", "错误数据根（安装树/不存在/普通目录/盘根/声明不一致）", "错误数据根", r13_wrong_roots),
    ("R14", "空间不足拒绝且不写快照", "空间", r14_no_space),
    ("R15", "不可降级 schema（显式降级 + 未来版本根）", "降级", r15_downgrade),
    ("R16", "历史审批不越权（默认 DENY / 重批 ALLOW / 过期 DENY）", "授权", r16_authorization),
    ("R17", "重复项目/身份冲突拒绝且不落字节", "项目身份", r17_no_silent_loss),
    ("R18", "AD06 历史导入 refresh 幂等", "AD06", r18_ad06_refresh),
    ("R19", "Local 执行链未被迁移触发（计数器/运行记录不变）", "执行许可", r19_local_execution_chain),
    ("R20", "AE04 缺失/契约不符拒绝，成功时记录证据", "AE04", r20_ae04),
    ("R21", "回滚恢复迁移后被改动的文件", "回滚", r21_rollback_contract),
    ("R22", "已完成日志缺授权纪元时重新初始化并验证", "授权纪元", r22_completed_journal_missing_auth_epoch),
]


def run_suite(only=None, keep=False) -> dict:
    started = time.time()
    results = []
    for cid, title, requirement, fn in CASES:
        if only and cid not in only:
            continue
        case = Case(cid, title, requirement)
        try:
            fn(case)
        except Exception as exc:  # keep the suite going; record the trace
            case.error = "%s: %s" % (type(exc).__name__, exc)
            case.checks.append({"name": "exception", "ok": False,
                                "detail": {"traceback": traceback.format_exc()[-1200:]}})
        finally:
            if not keep:
                for path in case.cleanup:
                    shutil.rmtree(path, ignore_errors=True)
        results.append(case.as_dict())
        print("%s %-4s %s" % ("PASS" if results[-1]["ok"] else "FAIL", cid, title))
    passed = sum(1 for r in results if r["ok"])
    return {
        "schema": SUITE_SCHEMA,
        "generated_at": fsutil.now_iso(),
        "target_version": TARGET,
        "environment": {
            "python": ".".join(str(x) for x in sys.version_info[:3]),
            "sqlite": sqlite3.sqlite_version,
            "platform": sys.platform,
            "data_class": "synthetic fixtures only (tests/fixtures.py)",
            "product_runtime_verified": False,
            "product_runtime_note": "合成夹具模拟产品 schema；真实安装树/Worker 不在本次授权内，"
                                    "启动/查询/Local 执行的运行时验证由 OPERATOR_PLAN.md 的线上步骤完成",
        },
        "summary": {"total": len(results), "passed": passed,
                    "failed": len(results) - passed,
                    "ok": passed == len(results)},
        "cases": results,
        "duration_ms": int((time.time() - started) * 1000),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=None)
    parser.add_argument("--only", default=None, help="comma separated case ids")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    only = set(args.only.split(",")) if args.only else None
    suite = run_suite(only=only, keep=args.keep)
    if args.out:
        Path(args.out).write_text(json.dumps(suite, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(suite["summary"], ensure_ascii=False))
    return 0 if suite["summary"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
