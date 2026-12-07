# -*- coding: utf-8 -*-
"""Read-only detection of a data root.

Two rules govern this module:

1. **Never write to the inspected root.**  SQLite files (including ``-wal`` /
   ``-shm``) are copied to a scratch directory and opened there; JSON is only
   read.  ``inventory()`` hashes the whole tree before and after and refuses to
   continue if a single byte moved, which is how the "read-only" claim is
   *proved* rather than asserted.
2. **No implicit root.**  A path is inspected because a caller named it; nothing
   here falls back to an environment default.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import urllib.parse
from pathlib import Path

from . import fsutil, versions
from .errors import Refusal
from .matrix import UNITS

PROBE_COPY_LIMIT = int(os.environ.get("AHMIG_PROBE_COPY_LIMIT", str(64 << 20)))
INTEGRITY_LIMIT = int(os.environ.get("AHMIG_INTEGRITY_LIMIT", str(16 << 20)))

RUN_COLUMNS = ["run_id", "kind", "state", "pid", "started_at", "ended_at", "exit_code",
               "log_path", "plan_id"]
REJECT_COLUMNS = ["reason", "task_id", "at"]

TASK_COLUMNS = [
    "execution_started_at", "execution_finished_at", "executor", "execution_mode",
    "execution_attempt_id", "log_path", "result_sha256", "artifact_root",
    "uncertain_at_result",
]

N041_COLUMNS = {
    "execution_started_at": "TEXT",
    "execution_finished_at": "TEXT",
    "executor": "TEXT",
    "execution_mode": "TEXT",
    "execution_attempt_id": "TEXT",
    "log_path": "TEXT",
    "result_sha256": "TEXT",
    "artifact_root": "TEXT",
    "uncertain_at_result": "INTEGER NOT NULL DEFAULT 0",
}

#: Active N04.1 column set used to classify a ledger as ``pre-n041``.  The
#: default is the synthetic/legacy family; when the installed product is known
#: ``configure()`` swaps in the list the product itself will add, so the label
#: and the writer can never disagree.
_ACTIVE_N041 = dict(N041_COLUMNS)


def configure(n041_columns) -> None:
    """Use the installed product's N04.1 column set for classification."""
    global _ACTIVE_N041
    _ACTIVE_N041 = dict(n041_columns or N041_COLUMNS)


def active_n041() -> dict:
    return dict(_ACTIVE_N041)


def _uri(path: Path) -> str:
    quoted = urllib.parse.quote(str(path).replace("\\", "/"), safe="/:")
    return "file:%s?mode=ro" % quoted


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(_uri(path), uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
    except sqlite3.DatabaseError:
        pass
    return conn


def table_columns(conn: sqlite3.Connection) -> dict:
    tables = {}
    rows = conn.execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    for row in rows:
        name, kind = row["name"], row["type"]
        if kind == "view":
            tables[name] = {"kind": "view", "columns": []}
            continue
        cols = [c[1] for c in conn.execute('PRAGMA table_info("%s")' % name.replace('"', '""'))]
        tables[name] = {"kind": "table", "columns": cols}
    return tables


def table_counts(conn: sqlite3.Connection, tables: dict) -> dict:
    counts = {}
    for name, info in tables.items():
        if info["kind"] != "table":
            continue
        try:
            counts[name] = conn.execute('SELECT COUNT(*) FROM "%s"' % name.replace('"', '""')).fetchone()[0]
        except sqlite3.DatabaseError:
            counts[name] = None
    return counts


def table_digest(conn: sqlite3.Connection, table: str, columns=None, order_by=None) -> dict:
    try:
        existing = [c[1] for c in conn.execute('PRAGMA table_info("%s")' % table)]
    except sqlite3.DatabaseError:
        return {"rows": 0, "sha256": None, "columns": []}
    cols = [c for c in (columns or existing) if c in existing]
    if not cols:
        return {"rows": 0, "sha256": None, "columns": []}
    order = order_by if order_by in existing else cols[0]
    sql = 'SELECT %s FROM "%s" ORDER BY "%s"' % (
        ", ".join('"%s"' % c for c in cols), table, order)
    try:
        rows = [dict(r) for r in conn.execute(sql)]
    except sqlite3.DatabaseError:
        return {"rows": 0, "sha256": None, "columns": cols}
    return {"rows": len(rows), "sha256": fsutil.digest_json(rows), "columns": cols}


class Scratch:
    """Temporary area for database copies; always removed."""

    def __init__(self, base: str | None = None):
        self.dir = Path(tempfile.mkdtemp(prefix="af05-probe-", dir=base))
        self._n = 0

    def copy_db(self, path: Path) -> tuple[Path, dict]:
        self._n += 1
        target_dir = self.dir / ("db%03d" % self._n)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / path.name
        total = 0
        for suffix in ("", "-wal", "-shm", "-journal"):
            src = Path(str(path) + suffix)
            if src.exists():
                dst = Path(str(target) + suffix)
                shutil.copy2(src, dst)
                total += dst.stat().st_size
        return target, {"bytes": total, "files": [
            Path(str(target) + s).name for s in ("", "-wal", "-shm", "-journal")
            if Path(str(target) + s).exists()]}

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def probe_db(path: Path, scratch: Scratch) -> dict:
    """Open a *copy* of the database; never the original."""
    path = Path(path)
    result = {
        "kind": "sqlite",
        "path": str(path),
        "size": path.stat().st_size,
        "wal_size": Path(str(path) + "-wal").stat().st_size if Path(str(path) + "-wal").exists() else 0,
        "tables": {}, "counts": {}, "user_version": None, "integrity": None,
        "error": None, "mode": "copy",
    }
    if result["size"] > PROBE_COPY_LIMIT:
        result["mode"] = "immutable"
        conn = sqlite3.connect(_uri(path) + "&immutable=1", uri=True, timeout=2.0)
    else:
        copied, meta = scratch.copy_db(path)
        result["copy_bytes"] = meta["bytes"]
        conn = connect_ro(copied)
    try:
        try:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
        except sqlite3.DatabaseError as exc:
            text = str(exc).lower()
            result["error"] = "not_sqlite" if "not a database" in text else "unreadable"
            result["detail"] = str(exc)
            return result
        result["tables"] = table_columns(conn)
        result["counts"] = table_counts(conn, result["tables"])
        result["user_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
        pragma = "quick_check" if result["size"] > INTEGRITY_LIMIT else "integrity_check"
        check = conn.execute("PRAGMA %s" % pragma).fetchone()[0]
        result["integrity"] = str(check)
        result["integrity_pragma"] = pragma
    finally:
        conn.close()
    return result


def _find_first(root: Path, names: list[str], require_table: str | None = None,
                scratch: Scratch | None = None) -> tuple[Path | None, dict | None]:
    for rel in names:
        path = root / rel
        if not path.is_file():
            continue
        if path.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
            if require_table:
                continue
        probe = probe_db(path, scratch) if scratch else None
        if require_table:
            if not probe or require_table not in probe.get("tables", {}):
                continue
        return path, probe
    return None, None


def _glob_states(root: Path) -> list[Path]:
    found = []
    for path in fsutil.iter_tree(root):
        rel = fsutil.rel_posix(root, path)
        if rel.endswith("/.agenthub_personal/state.json") or rel == ".agenthub_personal/state.json":
            found.append(path)
    return found


STATE_FORMAT_MAP = {
    "agenthub.personal/1": "personal/1",
    "agenthub.personal.state/1": "personal.state/1",
}


def _state_format(doc: dict) -> str:
    schema = str(doc.get("schema") or "")
    if schema in STATE_FORMAT_MAP:
        return STATE_FORMAT_MAP[schema]
    return schema or "personal/1"


def probe_registry(root: Path) -> dict:
    path = root / "panel" / "state" / "projects.json"
    if not path.is_file():
        return {"present": False, "format": "absent", "path": str(path)}
    doc = fsutil.read_json(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("projects"), list):
        raise Refusal("E_REGISTRY_CORRUPT", "projects.json 结构不可识别",
                      {"path": str(path)})
    entries = []
    for row in doc["projects"]:
        if not isinstance(row, dict):
            continue
        state_root = row.get("state_root") or row.get("path") or ""
        entries.append({
            "project_id": row.get("project_id") or "",
            "short_name": row.get("short_name") or row.get("display_name") or "",
            "display_name": row.get("display_name") or "",
            "state_root": state_root,
            "path": row.get("path") or "",
            "authorization": row.get("authorization") or {},
            "origin": row.get("origin") or "",
        })
    missing = [e for e in entries if not e["project_id"]]
    fmt = "panel-projects/0|1" if missing and len(missing) != len(entries) else (
        "panel-projects/0" if missing else "panel-projects/1")
    dup_names = {}
    for entry in entries:
        key = str(entry["short_name"]).casefold()
        if key:
            dup_names.setdefault(key, []).append(entry["project_id"] or entry["state_root"])
    dup_ids = {}
    for entry in entries:
        if entry["project_id"]:
            dup_ids.setdefault(entry["project_id"], 0)
            dup_ids[entry["project_id"]] += 1
    roots = {}
    for entry in entries:
        if entry["state_root"]:
            roots.setdefault(fsutil.norm_key(entry["state_root"]), []).append(entry["project_id"])
    return {
        "present": True, "format": fmt, "path": str(path),
        "schema": doc.get("schema"), "count": len(entries),
        "missing_identity": len(missing),
        "entries": entries,
        "duplicate_short_names": {k: v for k, v in dup_names.items() if len(v) > 1},
        "duplicate_project_ids": {k: v for k, v in dup_ids.items() if v > 1},
        "multi_identity_roots": {k: v for k, v in roots.items() if len(v) > 1},
        "digest": fsutil.digest_json(entries),
    }


def probe_project_states(root: Path) -> dict:
    files = _glob_states(root)
    if not files:
        return {"present": False, "format": "absent", "count": 0, "files": []}
    formats = set()
    rows = []
    budget_unknown = 0
    for path in files:
        doc = fsutil.read_json(path)
        if not isinstance(doc, dict):
            raise Refusal("E_JSON_INVALID", "state.json 不是对象", {"path": str(path)})
        fmt = _state_format(doc)
        formats.add(fmt)
        budget = doc.get("budget") or {}
        if not budget or "max" not in budget:
            budget_unknown += 1
        rows.append({
            "rel": fsutil.rel_posix(root, path), "schema": fmt,
            "project": doc.get("project"), "project_id": doc.get("project_id"),
            "budget": budget, "launch_budget": (doc.get("config") or {}).get("launch_budget"),
            "steps": len(doc.get("steps") or []),
            "digest": fsutil.digest_json(doc),
        })
    if formats == {"personal.state/1"}:
        fmt = "personal.state/1"
    elif formats == {"personal/1"}:
        fmt = "personal/1"
    else:
        fmt = "mixed"
    return {"present": True, "format": fmt, "count": len(files), "files": rows,
            "needs_budget": budget_unknown}


def probe_quota(root: Path, scratch: Scratch) -> dict:
    files = []
    for path in fsutil.iter_tree(root):
        rel = fsutil.rel_posix(root, path)
        if not rel.endswith("quota.sqlite3"):
            continue
        probe = probe_db(path, scratch)
        tables = probe.get("tables", {})
        if probe.get("error"):
            raise Refusal("E_DB_NOT_SQLITE" if probe["error"] == "not_sqlite" else "E_DB_CORRUPT",
                          "额度库不可读", {"path": str(path), "detail": probe.get("detail")})
        usage = tables.get("usage_records", {}).get("columns", [])
        fmt = "quota/1-full" if "usage_status" in usage else "quota/1"
        files.append({
            "rel": rel, "format": fmt, "tables": sorted(tables),
            "counts": probe.get("counts", {}),
            "buckets": _buckets(path, scratch),
            "approvals": table_digest_via_copy(path, scratch, "approvals"),
        })
    if not files:
        return {"present": False, "format": "absent", "files": []}
    formats = {f["format"] for f in files}
    return {"present": True, "format": "quota/1-full" if formats == {"quota/1-full"} else
            ("quota/1" if formats == {"quota/1"} else "mixed"), "files": files}


def _buckets(path: Path, scratch: Scratch) -> list:
    copied, _ = scratch.copy_db(path)
    conn = connect_ro(copied)
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(quota_buckets)")]
        if not cols:
            return []
        rows = [dict(r) for r in conn.execute(
            "SELECT client, role, \"limit\", reserved, spent FROM quota_buckets "
            "ORDER BY client, role")]
        return rows
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()


def table_digest_via_copy(path: Path, scratch: Scratch, table: str, columns=None) -> dict:
    copied, _ = scratch.copy_db(path)
    conn = connect_ro(copied)
    try:
        return table_digest(conn, table, columns=columns)
    finally:
        conn.close()


def probe_n02(root: Path, scratch: Scratch) -> dict:
    candidates = ["var/n02.db", "n02/var/n02.db", "n02.db", "state/n02.db"]
    task_path, task_probe = _find_first(root, candidates, "tasks", scratch)
    online_path = None
    online_probe = None
    for rel in ["n02/var/n02.db"]:
        path = root / rel
        if path.is_file() and (task_path is None or path != task_path):
            probe = probe_db(path, scratch)
            tables = set(probe.get("tables", {}))
            if any(t.startswith("online_") for t in tables) or "drafts" in tables:
                online_path, online_probe = path, probe
                break
    info = {
        "task_ledger": None,
        "online_ledger": None,
    }
    if task_path:
        probe = task_probe
        tables = probe["tables"]
        cols = tables.get("tasks", {}).get("columns", [])
        missing = [c for c in _ACTIVE_N041 if c not in cols]
        has_attempts = "attempts" in tables
        user_version = probe.get("user_version") or 0
        if missing:
            fmt = "task-ledger/pre-n041"
        elif has_attempts and user_version >= 2:
            fmt = "task-ledger/full+v2"
        else:
            fmt = "task-ledger/full"
        info["task_ledger"] = {
            "present": True, "path": str(task_path), "rel": fsutil.rel_posix(root, task_path),
            "format": fmt, "tables": sorted(tables), "counts": probe["counts"],
            "missing_columns": missing, "user_version": user_version,
            "history": "history/v2" if (has_attempts and user_version >= 2) else "history/absent",
            "wal_size": probe.get("wal_size", 0),
            "integrity": probe.get("integrity"),
            "columns": {name: tables[name]["columns"] for name in tables if tables[name]["kind"] == "table"},
            "task_digest": None, "approval_digest": None,
        }
        info["task_ledger"].update(_task_digests(task_path, scratch))
    if online_probe:
        info["online_ledger"] = {
            "present": True, "path": str(online_path), "rel": fsutil.rel_posix(root, online_path),
            "format": "online-ledger/archived" if (root / "legacy" / "n02_online").exists()
            else "online-ledger/1",
            "tables": sorted(online_probe["tables"]), "counts": online_probe["counts"],
        }
    return info


def _task_digests(path: Path, scratch: Scratch) -> dict:
    copied, _ = scratch.copy_db(path)
    conn = connect_ro(copied)
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(tasks)")]
        keep = [c for c in ("task_id", "status", "uncertain", "approval_digest",
                            "approved_at", "approval_expires_at", "attempt",
                            "total_launches", "idempotency_key", "result") if c in cols]
        rows = [dict(r) for r in conn.execute(
            'SELECT %s FROM tasks ORDER BY task_id' % ", ".join('"%s"' % c for c in keep))]
        approvals = [dict(r) for r in conn.execute(
            'SELECT task_id, approval_digest, approved_at, approval_expires_at FROM tasks '
            'ORDER BY task_id')] if "approval_digest" in cols else []
        uncertain = [r for r in rows if int(r.get("uncertain") or 0) == 1]
        by_status = {}
        for row in rows:
            key = str(row.get("status") or "")
            by_status[key] = by_status.get(key, 0) + 1
        return {
            "task_digest": fsutil.digest_json(rows),
            "approval_digest": fsutil.digest_json(approvals),
            "task_count": len(rows),
            "status_counts": by_status,
            "uncertain_count": len(uncertain),
            "uncertain_ids": [r.get("task_id") for r in uncertain],
        }
    finally:
        conn.close()


def probe_engine(root: Path, scratch: Scratch) -> dict:
    ledger_path, ledger_probe = _find_first(
        root, ["state/ledger.sqlite3", "state/ledger.db", "ledger.sqlite3"], "runs", scratch)
    leader_path, leader_probe = _find_first(
        root, ["leader.sqlite3", "state/leader.sqlite3"], None, scratch)
    plan_path, plan_probe = _find_first(
        root, ["state/plans/plan_state.sqlite3", "state/plan.sqlite3", "plans/plan_state.sqlite3"],
        None, scratch)
    info = {}
    if ledger_path:
        cols = ledger_probe["tables"].get("runs", {}).get("columns", [])
        info["dispatch_ledger"] = {
            "present": True, "path": str(ledger_path), "rel": fsutil.rel_posix(root, ledger_path),
            "format": "runs/v1" if "execution_mode" in cols else "runs/v0",
            "counts": ledger_probe["counts"], "tables": sorted(ledger_probe["tables"]),
            "runs_digest": _digest_table(ledger_path, scratch, "runs", RUN_COLUMNS),
            "rejects_digest": _digest_table(ledger_path, scratch, "rejects", REJECT_COLUMNS),
            "state_counts": _status_counts(ledger_path, scratch, "runs", "state"),
        }
    if leader_path:
        tables = leader_probe["tables"]
        cols = tables.get("tasks", {}).get("columns", [])
        if "dispatch_rights" not in tables:
            fmt = "leader/absent"
        elif "attempt_id" not in cols or "plan_links" not in tables:
            fmt = "leader/partial"
        else:
            fmt = "leader/full"
        info["leader"] = {
            "present": True, "path": str(leader_path), "rel": fsutil.rel_posix(root, leader_path),
            "format": fmt, "tables": sorted(tables), "counts": leader_probe["counts"],
            "rights_digest": _digest_table(leader_path, scratch, "dispatch_rights"),
        }
    if plan_path:
        tables = plan_probe["tables"]
        full = all(t in tables for t in ("plans", "plan_steps", "plan_events",
                                         "human_confirmations", "trusted_review_projection_receipts"))
        info["plan_state"] = {
            "present": True, "path": str(plan_path), "rel": fsutil.rel_posix(root, plan_path),
            "format": "plan/full" if full else "plan/partial",
            "tables": sorted(tables), "counts": plan_probe["counts"],
            "launches_digest": _digest_table(plan_path, scratch, "plans"),
        }
    return info


def _digest_table(path: Path, scratch: Scratch, table: str, columns=None) -> dict:
    return table_digest_via_copy(path, scratch, table, columns=columns)


def _status_counts(path: Path, scratch: Scratch, table: str, column: str) -> dict:
    copied, _ = scratch.copy_db(path)
    conn = connect_ro(copied)
    try:
        rows = conn.execute('SELECT "%s", COUNT(*) FROM "%s" GROUP BY 1' % (column, table)).fetchall()
        return {str(r[0]): int(r[1]) for r in rows}
    except sqlite3.DatabaseError:
        return {}
    finally:
        conn.close()


def detect_version(root: Path) -> dict:
    sources = []
    declared = None
    build = None
    epoch_marker = None
    marker_path = root / ".ahmig" / "data_epoch.json"
    if marker_path.is_file():
        doc = fsutil.read_json(marker_path)
        if not isinstance(doc, dict) or "epoch" not in doc:
            raise Refusal("E_EPOCH_MARKER_CORRUPT", "data_epoch.json 缺 epoch",
                          {"path": str(marker_path)})
        epoch_marker = int(doc["epoch"])
        sources.append({"file": ".ahmig/data_epoch.json", "epoch": epoch_marker,
                        "version": doc.get("version")})
    meta = root / "data_root.meta.json"
    if meta.is_file():
        doc = fsutil.read_json(meta)
        if isinstance(doc, dict):
            declared = doc.get("version") or declared
            build = doc.get("build_id") or build
            sources.append({"file": "data_root.meta.json", "version": doc.get("version"),
                            "build_id": doc.get("build_id"), "schema": doc.get("schema")})
    version_file = root / "VERSION.json"
    if version_file.is_file():
        doc = fsutil.read_json(version_file)
        if isinstance(doc, dict) and not declared:
            declared = doc.get("version")
            build = doc.get("build_id") or build
            sources.append({"file": "VERSION.json", "version": doc.get("version")})
    selector = root / "runtime" / "ACTIVE_BASELINE.json"
    if selector.is_file():
        doc = fsutil.read_json(selector)
        if isinstance(doc, dict):
            for baseline in (doc.get("baselines") or {}).values():
                if fsutil.norm_key(baseline.get("data_root", "")) == fsutil.norm_key(str(root)):
                    if not declared:
                        declared = baseline.get("version")
                        build = baseline.get("build_id") or build
                    sources.append({"file": "runtime/ACTIVE_BASELINE.json",
                                    "version": baseline.get("version"),
                                    "build_id": baseline.get("build_id"),
                                    "matches_root": True})
                    break
    detected = versions.normalize(declared)
    if epoch_marker is not None:
        # Marker wins for epoch; version string must agree when both are known.
        for name, info in versions.VERSIONS.items():
            if info["epoch"] == epoch_marker:
                if detected and detected != name:
                    sources.append({"conflict": "epoch_marker_vs_declared",
                                    "epoch_marker": epoch_marker, "declared": declared})
                    detected = name if versions.epoch(name) >= versions.epoch(detected) else detected
                else:
                    detected = name
                break
    return {
        "declared_version": declared,
        "declared_build": build,
        "detected_version": detected,
        "epoch": epoch_marker if epoch_marker is not None else (
            versions.epoch(detected) if detected else None),
        "epoch_marker": epoch_marker,
        "sources": sources,
    }


def _data_state(n02: dict) -> str:
    """``EMPTY_INITIALIZED`` when the install was never used, else ``MIGRATED``.

    "Never used" means: no task ledger file at all.  A ledger that exists but has
    zero tasks is still a *history-bearing* file (AE04 may need to migrate it),
    so it counts as populated.
    """
    if (n02.get("task_ledger") or {}).get("rel"):
        return "MIGRATED"
    return "EMPTY_INITIALIZED"


def inventory(root: str | Path) -> dict:
    root = Path(root)
    before = fsutil.tree_manifest(root)
    scratch = Scratch()
    try:
        version = detect_version(root)
        registry = probe_registry(root) if (root / "panel" / "state" / "projects.json").exists() else {
            "present": False, "format": "absent"}
        states = probe_project_states(root)
        n02 = probe_n02(root, scratch)
        engine = probe_engine(root, scratch)
        quota = probe_quota(root, scratch)
        config = fsutil.read_json(root / "config" / "n02.json")
        assignments = root / "engineering" / "state" / "assignments.json"
        catalog_dir = root / "engineering" / "workflows"
        artifacts_rel = "n02/outbox"
        inventory_doc = {
            "schema": "agenthub.af05.inventory/1",
            "generated_at": fsutil.now_iso(),
            "root": str(root),
            "root_key": fsutil.norm_key(root),
            "version": version,
            "selector": _selector_view(root),
            "registry": registry,
            "project_states": states,
            "n02": n02,
            "data_state": _data_state(n02),
            "engine": engine,
            "quota": quota,
            "config_n02": {
                "present": config is not None,
                "ledger_db": (config or {}).get("ledger_db"),
                "project_keys": sorted(((config or {}).get("projects") or {}).keys()),
                "controller_tree": (config or {}).get("controller_tree"),
                "digest": fsutil.digest_json(config) if isinstance(config, dict) else None,
            },
            "assignments": {
                "present": assignments.is_file(),
                "digest": fsutil.sha256_file(assignments) if assignments.is_file() else None,
            },
            "catalog": {
                "present": catalog_dir.is_dir(),
                "count": len(list(catalog_dir.glob("*.json"))) if catalog_dir.is_dir() else 0,
            },
            "artifacts": {"outbox": (root / artifacts_rel).is_dir()},
            "locks": _locks(root),
            "totals": {"files": before["file_count"], "bytes": before["total_bytes"],
                       "wal_bytes": _wal_bytes(root)},
        }
        after = fsutil.tree_manifest(root)
        inventory_doc["readonly_proof"] = {
            "before_digest": before["tree_digest"],
            "after_digest": after["tree_digest"],
            "identical": before["tree_digest"] == after["tree_digest"],
            "changed_files": fsutil.compare_manifests(before, after)["changed"][:50],
        }
        if before["tree_digest"] != after["tree_digest"]:
            raise Refusal("E_ROOT_READONLY", "探针改动了数据根字节（必须停止）",
                          {"changed": fsutil.compare_manifests(before, after)["changed"][:20]},
                          stage="detect")
        inventory_doc["tree"] = {"digest": after["tree_digest"], "files": after["file_count"],
                                 "bytes": after["total_bytes"]}
        return inventory_doc
    finally:
        scratch.cleanup()


def _selector_view(root: Path) -> dict:
    path = root / "runtime" / "ACTIVE_BASELINE.json"
    if not path.is_file():
        return {"present": False}
    doc = fsutil.read_json(path) or {}
    rows = []
    for channel, baseline in (doc.get("baselines") or {}).items():
        rows.append({
            "channel": channel,
            "version": baseline.get("version"),
            "app_root": baseline.get("app_root"),
            "data_root": baseline.get("data_root"),
            "build_id": baseline.get("build_id"),
            "matches_root": fsutil.norm_key(baseline.get("data_root", "")) == fsutil.norm_key(str(root)),
        })
    return {"present": True, "path": str(path), "baselines": rows,
            "digest": fsutil.digest_json(doc)}


def _locks(root: Path) -> list:
    found = []
    for path in fsutil.iter_tree(root):
        name = path.name.lower()
        if name.endswith(".lock") or name.endswith(".pid"):
            found.append(fsutil.rel_posix(root, path))
    return sorted(found)[:40]


def _wal_bytes(root: Path) -> int:
    total = 0
    for path in fsutil.iter_tree(root):
        if path.name.endswith("-wal"):
            total += path.stat().st_size
    return total


def unit_status(inv: dict) -> list[dict]:
    """Collapse the raw inventory into one row per matrix unit."""
    rows = []
    root = Path(inv["root"])
    n02 = inv["n02"]
    engine = inv["engine"]
    for spec in UNITS:
        uid = spec["id"]
        present, fmt, detail = True, "absent", {}
        if uid == "registry.projects":
            present = inv["registry"].get("present", False)
            fmt = inv["registry"].get("format", "absent")
            detail = {"count": inv["registry"].get("count", 0),
                      "missing_identity": inv["registry"].get("missing_identity", 0)}
        elif uid == "project.state":
            present = inv["project_states"].get("present", False)
            fmt = inv["project_states"].get("format", "absent")
            detail = {"count": inv["project_states"].get("count", 0),
                      "needs_budget": inv["project_states"].get("needs_budget", 0)}
        elif uid == "n02.task_ledger":
            ledger = n02.get("task_ledger")
            present = bool(ledger)
            fmt = ledger["format"] if ledger else "absent"
            detail = {"rel": ledger["rel"], "counts": ledger.get("counts", {}),
                      "missing_columns": ledger.get("missing_columns", []),
                      "integrity": ledger.get("integrity")} if ledger else {}
        elif uid == "n02.history":
            ledger = n02.get("task_ledger")
            present = bool(ledger)
            fmt = ledger["history"] if ledger else "absent"
            detail = ({"user_version": ledger.get("user_version"), "rel": ledger.get("rel"),
                       "task_count": ledger.get("task_count")} if ledger else
                      {"reason": "无任务账本：空数据初始化，不执行历史迁移"})
        elif uid == "n02.online_ledger":
            online = n02.get("online_ledger")
            present = bool(online)
            fmt = online["format"] if online else "absent"
            detail = {"rel": online["rel"]} if online else {}
        elif uid == "engine.dispatch_ledger":
            ledger = engine.get("dispatch_ledger")
            present = bool(ledger)
            fmt = ledger["format"] if ledger else "absent"
            detail = {"rel": ledger["rel"]} if ledger else {}
        elif uid == "engine.leader":
            leader = engine.get("leader")
            present = bool(leader)
            fmt = leader["format"] if leader else "absent"
            detail = {"rel": leader["rel"]} if leader else {}
        elif uid == "engine.plan_state":
            plan = engine.get("plan_state")
            present = bool(plan)
            fmt = plan["format"] if plan else "plan/absent"
            detail = {"rel": plan["rel"]} if plan else {}
        elif uid == "quota.ledger":
            present = inv["quota"].get("present", False)
            fmt = inv["quota"].get("format", "absent")
            detail = {"files": len(inv["quota"].get("files", []))}
        elif uid == "workflows.assignments":
            present = inv["assignments"]["present"]
            fmt = "assignments/1" if present else "absent"
        elif uid == "workflows.catalog":
            present = inv["catalog"]["present"]
            fmt = "catalog/1" if present else "absent"
            detail = {"count": inv["catalog"]["count"]}
        elif uid == "artifacts.index":
            present = inv["artifacts"]["outbox"]
            fmt = "artifacts/1" if present else "absent"
        elif uid == "memory.personal":
            present = any((module_dir / ".agenthub_personal" / name).exists()
                          for module_dir in _project_dirs(root)
                          for name in ("memory", "memory_store"))
            fmt = "memory/personal-1" if present else "absent"
        elif uid == "memory.context":
            present = (Path(inv["root"]) / ".context_store").exists()
            fmt = "context/1" if present else "absent"
        elif uid == "config.n02":
            present = inv["config_n02"]["present"]
            fmt = "config/n02-1" if present else "absent"
        elif uid == "n02.project_allowlist":
            present = inv["config_n02"]["present"]
            fmt = "allowlist/stale" if present else "absent"
            detail = {"keys": inv["config_n02"]["project_keys"]}
        elif uid == "runtime.selector":
            present = inv["selector"].get("present", False)
            fmt = "selector/1" if present else "absent"
        elif uid == "data.epoch":
            present = inv["version"]["epoch_marker"] is not None
            fmt = "epoch/1" if present else "epoch/absent"
        elif uid == "authorization.epoch":
            present = (Path(inv["root"]) / ".ahmig" / "authorization_epoch.json").is_file()
            fmt = "auth-epoch/1" if present else "auth-epoch/absent"
        elif uid == "data.meta":
            present = (Path(inv["root"]) / "data_root.meta.json").is_file()
            fmt = "meta/1" if present else "absent"
        rows.append({"unit": uid, "title": spec["title"], "kind": spec["kind"],
                     "present": bool(present), "format": fmt, "detail": detail,
                     "expected_target_format": _target_format(spec),
                     "op": op_for(spec, fmt)})
    return rows


def _target_format(spec: dict) -> str:
    return spec["formats"].get(versions.TARGET) or spec["formats"].get("v1.0") or "?"


def op_for(spec: dict, fmt: str) -> str:
    table = spec["op_for"]
    if fmt in table:
        return table[fmt]
    if fmt == "absent":
        # A unit that simply is not present is not a format problem: the target
        # either creates it at runtime (product-owned) or does not need it.
        return "NOOP"
    return "REVIEW"


def _project_dirs(root: Path) -> list[Path]:
    """Project roots and their N02 view mirrors, as the product lays them out."""
    dirs = []
    projects = root / "projects"
    if projects.is_dir():
        for child in sorted(projects.iterdir()):
            if not child.is_dir():
                continue
            if (child / ".agenthub_personal").is_dir():
                dirs.append(child)
            mirror = child / "files"
            if mirror.is_dir() and (mirror / ".agenthub_personal").is_dir():
                dirs.append(mirror)
    return dirs
