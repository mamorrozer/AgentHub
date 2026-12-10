# -*- coding: utf-8 -*-
"""The migration proper: one function per matrix unit, in matrix order.

House rules enforced here:

* every file write is preceded by a pre-image under ``.ahmig/preimages``;
* every SQLite change is additive and runs inside one ``BEGIN IMMEDIATE``;
* a unit reports what it changed, and the journal records it before the next
  unit starts, so a crash is resumable at unit granularity;
* nothing in this module decides a budget, an identity or an approval.  Those
  are *preserved* or *reported*, never invented.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from . import ae04_bridge, backup, detect, fsutil, matrix, store_bridge, versions
from .errors import Refusal
from .journal import Journal, crash_point, maybe_fail

# ---------------------------------------------------------------- product DDL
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

LEADER_DDL = [
    """CREATE TABLE IF NOT EXISTS tasks (
        task_id TEXT PRIMARY KEY, client TEXT NOT NULL, payload TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'QUEUED', run_id TEXT UNIQUE, attempt_id TEXT, result TEXT,
        budget TEXT NOT NULL DEFAULT 'NOT_RESERVED', review_note TEXT,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS plan_links (
        link_id TEXT PRIMARY KEY, leader_task_id TEXT NOT NULL,
        plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
        run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
        client_id TEXT NOT NULL, session_id TEXT,
        actor TEXT NOT NULL, reason TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(leader_task_id, plan_id, step_id, attempt_id)
    )""",
    """CREATE TABLE IF NOT EXISTS plan_link_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, link_id TEXT,
        leader_task_id TEXT NOT NULL, event TEXT NOT NULL,
        actor TEXT NOT NULL, reason TEXT NOT NULL,
        evidence_json TEXT NOT NULL, detail_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS leader_task_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
        event TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
        evidence_json TEXT NOT NULL, detail_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS leader_observation_consumed (
        observation_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,
        outbox_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
        plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL, ack_id TEXT NOT NULL,
        state TEXT NOT NULL, consumed_at_ms INTEGER NOT NULL,
        ack_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS leader_observation_acks (
        observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL, acknowledged_at_ms INTEGER NOT NULL,
        lease_epoch INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TRIGGER IF NOT EXISTS plan_links_immutable_update
        BEFORE UPDATE ON plan_links BEGIN
            SELECT RAISE(ABORT, 'plan links are immutable');
        END""",
    """CREATE TRIGGER IF NOT EXISTS plan_links_immutable_delete
        BEFORE DELETE ON plan_links BEGIN
            SELECT RAISE(ABORT, 'plan links are immutable');
        END""",
]

PLAN_DDL = [
    """CREATE TABLE IF NOT EXISTS plans (
      plan_id TEXT PRIMARY KEY, plan_version TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
      plan_md_sha256 TEXT NOT NULL, contract_json TEXT, artifact_root TEXT,
      total_launches INTEGER NOT NULL, launches_reserved INTEGER NOT NULL DEFAULT 0,
      launches_used INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
      owner_token TEXT, lease_expires_at REAL NOT NULL DEFAULT 0,
      lease_epoch INTEGER NOT NULL DEFAULT 0, created_at TEXT, updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS plan_steps (
      plan_id TEXT NOT NULL, step_id TEXT NOT NULL, seq INTEGER NOT NULL,
      route_level TEXT NOT NULL, execution_mode TEXT NOT NULL, task_type TEXT NOT NULL,
      contract_json TEXT, status TEXT NOT NULL, run_id TEXT, artifact_path TEXT,
      artifact_sha256 TEXT, verdict TEXT, checks_json TEXT, review_status TEXT,
      review_evidence_path TEXT, review_evidence_sha256 TEXT, reviewer TEXT,
      reviewer_authentication TEXT, error_code TEXT, error_summary TEXT,
      launches_cap INTEGER NOT NULL, launches_reserved INTEGER NOT NULL DEFAULT 0,
      launches_used INTEGER NOT NULL DEFAULT 0, start_token TEXT,
      attempt_count INTEGER NOT NULL DEFAULT 0, owner_token TEXT,
      fence_epoch INTEGER NOT NULL DEFAULT 0, attempt_id TEXT, launch_run_id TEXT,
      launch_phase TEXT, launch_pid INTEGER, started_at TEXT, ended_at TEXT,
      PRIMARY KEY (plan_id, step_id)
    )""",
    """CREATE TABLE IF NOT EXISTS plan_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL, step_id TEXT,
      event TEXT NOT NULL, detail TEXT, ts TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_plan_events ON plan_events(plan_id)",
    """CREATE TABLE IF NOT EXISTS human_confirmations (
      confirmation_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
      attempt_id TEXT NOT NULL, decision TEXT NOT NULL, consumed_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS trusted_review_projection_receipts (
      outbox_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL, plan_id TEXT NOT NULL,
      step_id TEXT NOT NULL, attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
      projected_at TEXT NOT NULL, envelope_sha256 TEXT NOT NULL DEFAULT '',
      identity_level TEXT NOT NULL DEFAULT 'TEST_ONLY', issuer TEXT NOT NULL DEFAULT '',
      audience TEXT NOT NULL DEFAULT '', consumer_id TEXT NOT NULL DEFAULT '',
      attestation_sha256 TEXT NOT NULL DEFAULT '', launch_fact_sha256 TEXT NOT NULL DEFAULT '',
      outcome_fact_sha256 TEXT NOT NULL DEFAULT '', authority_version INTEGER NOT NULL DEFAULT 0,
      namespace TEXT NOT NULL DEFAULT 'TEST_ONLY', protocol_schema_version TEXT NOT NULL DEFAULT '',
      business_revision INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS trusted_review_observation_outbox (
      observation_id TEXT PRIMARY KEY, outbox_id TEXT NOT NULL UNIQUE,
      idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL, business_state_sha256 TEXT NOT NULL,
      purpose TEXT NOT NULL, namespace TEXT NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('PENDING','IN_FLIGHT','ACKNOWLEDGED')),
      lease_owner TEXT, lease_until_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
      ack_id TEXT, receipt_id TEXT, created_at_ms INTEGER NOT NULL, acked_at_ms INTEGER,
      lease_epoch INTEGER NOT NULL DEFAULT 0, last_lease_at_ms INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS trusted_review_observation_acks (
      observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL, consumer_id TEXT NOT NULL,
      acknowledged_at_ms INTEGER NOT NULL, lease_epoch INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS trusted_review_nonce_receipts (
      issuer TEXT NOT NULL, audience TEXT NOT NULL, nonce TEXT NOT NULL,
      envelope_sha256 TEXT NOT NULL, outbox_id TEXT NOT NULL,
      consumed_at TEXT NOT NULL, PRIMARY KEY(issuer, audience, nonce)
    )""",
    """CREATE TRIGGER IF NOT EXISTS trusted_receipts_no_delete
      BEFORE DELETE ON trusted_review_projection_receipts BEGIN
        SELECT RAISE(ABORT, 'trusted projection receipts are permanent');
      END""",
    """CREATE TRIGGER IF NOT EXISTS trusted_receipts_no_update
      BEFORE UPDATE ON trusted_review_projection_receipts BEGIN
        SELECT RAISE(ABORT, 'trusted projection receipts are immutable');
      END""",
    """CREATE TRIGGER IF NOT EXISTS trusted_nonce_receipts_no_delete
      BEFORE DELETE ON trusted_review_nonce_receipts BEGIN
        SELECT RAISE(ABORT, 'trusted nonce receipts are permanent');
      END""",
    """CREATE TRIGGER IF NOT EXISTS trusted_nonce_receipts_no_reissue
      BEFORE UPDATE OF envelope_sha256 ON trusted_review_nonce_receipts BEGIN
        SELECT RAISE(ABORT, 'trusted nonce receipt is immutable');
      END""",
]


class Context:
    def __init__(self, root: Path, app_root: Path | None, journal: Journal,
                 snapshot_dir: Path, target: str, options: dict | None = None):
        self.root = Path(root).resolve()
        self.app_root = Path(app_root).resolve() if app_root else None
        self.journal = journal
        self.snapshot_dir = Path(snapshot_dir)
        self.target = target
        self.options = options or {}
        self.warnings: list[str] = []
        self.created: list[dict] = []
        self.changed: list[dict] = []

    # ------------------------------------------------------------- plumbing
    def preimage(self, path: Path, unit: str) -> dict | None:
        path = Path(path)
        if not path.is_file():
            return None
        rel = fsutil.rel_posix(self.root, path)
        target = self.root / ".ahmig" / "preimages" / unit / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        return {"rel": rel, "sha256": fsutil.sha256_file(target),
                "preimage": fsutil.rel_posix(self.root, target)}

    def write_json(self, path: Path, payload, unit: str) -> dict:
        path = Path(path)
        rel = fsutil.rel_posix(self.root, path)
        before = fsutil.sha256_file(path) if path.is_file() else None
        pre = self.preimage(path, unit)
        fsutil.atomic_write_json(path, payload)
        after = fsutil.sha256_file(path)
        changed = {"rel": rel, "before": before, "after": after, "preimage": pre}
        if before is None:
            self.created.append({"rel": rel, "sha256": after})
        else:
            self.changed.append(changed)
        return changed

    def write_text(self, path: Path, text: str, unit: str) -> dict:
        path = Path(path)
        before = fsutil.sha256_file(path) if path.is_file() else None
        pre = self.preimage(path, unit)
        fsutil.atomic_write_text(path, text)
        after = fsutil.sha256_file(path)
        if before is None:
            self.created.append({"rel": fsutil.rel_posix(self.root, path), "sha256": after})
        else:
            self.changed.append({"rel": fsutil.rel_posix(self.root, path),
                                 "before": before, "after": after, "preimage": pre})
        return {"rel": fsutil.rel_posix(self.root, path), "before": before, "after": after}


def _connect_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute('PRAGMA table_info("%s")' % table)]


def _tables(conn: sqlite3.Connection) -> set:
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _digest_rows(conn: sqlite3.Connection, table: str, columns: list[str]) -> str:
    existing = _columns(conn, table)
    keep = [c for c in columns if c in existing]
    if not keep:
        return fsutil.digest_json([])
    rows = [dict(r) for r in conn.execute(
        'SELECT %s FROM "%s" ORDER BY 1' % (", ".join('"%s"' % c for c in keep), table))]
    return fsutil.digest_json(rows)


def _add_columns(path: Path, table: str, columns: dict, unit: str) -> dict:
    conn = _connect_rw(path)
    try:
        before_cols = _columns(conn, table)
        before_digest = _digest_rows(conn, table, before_cols)
        added = []
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name, ddl in columns.items():
                if name in before_cols:
                    continue
                conn.execute('ALTER TABLE "%s" ADD COLUMN "%s" %s' % (table, name, ddl))
                added.append(name)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        after_cols = _columns(conn, table)
        after_digest = _digest_rows(conn, table, before_cols)
        return {"table": table, "added_columns": added,
                "columns_before": before_cols, "columns_after": after_cols,
                "rows_digest_before": before_digest, "rows_digest_after": after_digest,
                "row_values_unchanged": before_digest == after_digest}
    finally:
        conn.close()


def _ensure_schema(path: Path, statements: list[str], unit: str) -> dict:
    conn = _connect_rw(path)
    created, skipped = [], []
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for sql in statements:
                name = sql.strip().split("\n")[0][:60]
                before = set(_tables(conn))
                try:
                    conn.execute(sql)
                except sqlite3.OperationalError as exc:
                    skipped.append({"sql": name, "error": str(exc)})
                    continue
                after = set(_tables(conn))
                if after - before:
                    created.extend(sorted(after - before))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return {"created_tables": sorted(set(created)), "skipped": skipped,
                "tables_after": sorted(_tables(conn))}
    finally:
        conn.close()


# ------------------------------------------------------------------ units
def unit_registry(ctx: Context, inv: dict) -> dict:
    path = ctx.root / "panel" / "state" / "projects.json"
    if not path.is_file():
        return {"status": "NOOP", "reason": "无登记表；产品首次启动时自建，迁移不凭空造身份"}
    doc = fsutil.read_json(path, strict=True)
    if not isinstance(doc, dict) or not isinstance(doc.get("projects"), list):
        raise Refusal("E_REGISTRY_CORRUPT", "projects.json 结构不可识别", {"path": str(path)})
    entries = doc["projects"]
    changed = 0
    for row in entries:
        if not isinstance(row, dict):
            continue
        state_root = row.get("state_root") or row.get("path") or ""
        if not state_root:
            raise Refusal("E_REGISTRY_CORRUPT", "登记项缺少 state_root/path", {"row": row})
        if not os.path.isabs(state_root) or not Path(state_root).exists():
            candidate = (ctx.root / state_root).resolve()
            if candidate.exists() or not os.path.isabs(state_root):
                state_root = str(candidate)
        if not row.get("project_id"):
            row["project_id"] = _legacy_project_id(state_root)
            row["_af05_identity"] = "derived_from_state_root"
            changed += 1
        row.setdefault("state_root", state_root)
        row.setdefault("workspace_root", row.get("state_root"))
        row.setdefault("kind", "managed")
        row.setdefault("origin", "legacy")
        row.setdefault("registered", True)
        row.setdefault("display_name", Path(row["state_root"]).name)
        if "state_rel" not in row and row.get("path"):
            row["state_rel"] = row["path"]
        row.setdefault("aliases", [])
        row["updated_at"] = row.get("updated_at") or fsutil.now_iso()
        marker = Path(row["state_root"]) / ".agenthub_personal" / "project_identity.json"
        marker_doc = fsutil.read_json(marker) if marker.is_file() else None
        if isinstance(marker_doc, dict) and marker_doc.get("project_id") and \
                marker_doc["project_id"] != row["project_id"]:
            raise Refusal("E_IDENTITY_CONFLICT", "登记表与项目身份标记不一致",
                          {"state_root": row["state_root"],
                           "registry_id": row["project_id"],
                           "marker_id": marker_doc["project_id"]})
        if not marker.is_file():
            marker.parent.mkdir(parents=True, exist_ok=True)
            ctx.write_json(marker, {
                "schema": "agenthub.project-identity/1",
                "project_id": row["project_id"],
                "state_root": row["state_root"],
                "workspace_root": row["workspace_root"],
                "created_at": row.get("created_at") or fsutil.now_iso(),
                "updated_at": fsutil.now_iso(),
                "source": "af05.register",
            }, "registry.projects")
    identifiers = [row.get("project_id") for row in entries if isinstance(row, dict)]
    duplicates = {i for i in identifiers if identifiers.count(i) > 1}
    if duplicates:
        raise Refusal("E_IDENTITY_CONFLICT", "生成身份后出现重复 project_id",
                      {"duplicates": sorted(duplicates)})
    doc["schema"] = doc.get("schema") or "agenthub.panel.projects/1"
    if changed:
        ctx.write_json(path, doc, "registry.projects")
    return {"status": "MIGRATED" if changed else "DIRECT",
            "identities_assigned": changed,
            "count": len(entries),
            "digest_after": fsutil.digest_json(doc["projects"])}


def _legacy_project_id(path: str) -> str:
    digest = fsutil.sha256_text(fsutil.norm_key(path))
    return "prj_" + digest[:12]


def unit_project_state(ctx: Context, inv: dict) -> dict:
    files = inv["project_states"].get("files") or []
    migrated, warnings = 0, []
    for row in files:
        if row["schema"] == "personal.state/1":
            continue
        path = ctx.root / row["rel"]
        doc = fsutil.read_json(path, strict=True)
        if not isinstance(doc, dict):
            raise Refusal("E_JSON_INVALID", "state.json 不是对象", {"path": str(path)})
        config = doc.get("config") if isinstance(doc.get("config"), dict) else {}
        budget = doc.get("budget") if isinstance(doc.get("budget"), dict) else {}
        known_max = None
        if budget.get("max") is not None:
            known_max = int(budget["max"])
        elif config.get("launch_budget") is not None:
            known_max = int(config["launch_budget"])
        if known_max is None:
            known_max = 0
            warnings.append("NEEDS_OPERATOR_BUDGET:%s" % row["rel"])
        new_doc = dict(doc)
        new_doc["schema"] = "agenthub.personal.state/1"
        new_doc.setdefault("mode", "PERSONAL_LOCAL")
        new_doc.setdefault("project", str(ctx.root / row["rel"].split("/.agenthub_personal/")[0]))
        new_doc["config"] = {**config}
        new_doc["config"].setdefault("agents", ["local"])
        new_doc["config"].setdefault("parallel", 1)
        new_doc["config"].setdefault("timeout_seconds", 120)
        new_doc["config"]["launch_budget"] = known_max
        new_doc["budget"] = {
            "reserved": int(budget.get("reserved") or 0),
            "used": int(budget.get("used") or 0),
            "max": known_max,
        }
        control = new_doc.get("control") if isinstance(new_doc.get("control"), dict) else {}
        new_doc["control"] = {"paused": bool(control.get("paused", False)),
                              "stop_requested": bool(control.get("stop_requested", False))}
        steps = []
        for step in new_doc.get("steps") or []:
            step = dict(step) if isinstance(step, dict) else {}
            step.setdefault("artifacts", [])
            step.setdefault("status", "PENDING")
            step.setdefault("attempt", 0)
            step.setdefault("run_id", "")
            step.setdefault("reason_code", "")
            step.setdefault("error", "")
            step.setdefault("started_at", "")
            step.setdefault("finished_at", "")
            steps.append(step)
        new_doc["steps"] = steps
        new_doc.setdefault("review", {"status": "PENDING", "local_conclusion": "",
                                      "independent_conclusion": "", "evidence": ""})
        if new_doc.get("budget") == budget and new_doc.get("config") == config and \
                new_doc.get("schema") == doc.get("schema"):
            continue
        ctx.write_json(path, new_doc, "project.state")
        migrated += 1
    return {"status": "MIGRATED" if migrated else "DIRECT",
            "states_migrated": migrated, "warnings": warnings}


def _ledger_write_lock(ctx: Context):
    """Exclusive lock held across *both* ledger writers.

    The task columns belong to the product (``TaskStore._migrate``) and the
    history schema belongs to AE04 (``history_migrate.apply``).  They run in a
    fixed order under one lock so no other process can interleave a third write.
    """
    import contextlib

    @contextlib.contextmanager
    def _hold():
        path = ctx.root / ".ahmig" / "LEDGER.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            doc = fsutil.read_json(path) or {}
            holder = int(doc.get("pid") or 0)
            if holder and holder != os.getpid() and preflight_pid_alive(holder):
                raise Refusal("E_LOCK_HELD", "账本迁移写锁被其他进程持有", doc, stage="apply")
            os.unlink(str(path))
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, json.dumps({"pid": os.getpid(), "at": fsutil.now_iso()}).encode("utf-8"))
            os.close(fd)
            yield path
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    return _hold()


def preflight_pid_alive(pid: int) -> bool:
    from . import preflight as _preflight
    return _preflight.pid_alive(pid)


def unit_n02_columns(ctx: Context, inv: dict) -> dict:
    """Delegate the N04.1 uplift to the product's own writer.

    AF05-R2 no longer ALTERs ``tasks`` itself: doing so made the migration tool a
    second writer next to ``TaskStore._migrate``.  The tool now calls the product
    and verifies the delta.
    """
    ledger = inv["n02"].get("task_ledger")
    if not ledger:
        return {"status": "NOOP", "reason": "无任务账本（空数据初始化）"}
    if ledger["format"] != "task-ledger/pre-n041":
        return {"status": "DIRECT", "missing_columns": ledger.get("missing_columns")}
    path = ctx.root / ledger["rel"]
    ctx.preimage(path, "n02.task_ledger")
    expected = store_bridge.contract(ctx.app_root)
    with _ledger_write_lock(ctx):
        state = store_bridge.assert_single_writer(
            path, history_module="AE04", n041_columns=set(expected))
        result = store_bridge.apply(path, app_root=ctx.app_root,
                                    expected_columns=expected)
    return {"status": "MIGRATED", "delegated": True,
            "writer": result["writer"], "delta": result["delta"],
            "single_writer": result["single_writer"], "ordering": state,
            "contract_source": "src.n02.store.N041_COLUMNS",
            "contract_columns": sorted(expected)}


def unit_n02_history(ctx: Context, inv: dict) -> dict:
    ledger = inv["n02"].get("task_ledger")
    if not ledger:
        return {"status": "NOOP", "reason": "无任务账本（空数据初始化，无历史可迁移）"}
    if ledger["history"] == "history/v2":
        return {"status": "DIRECT", "user_version": ledger.get("user_version")}
    if not ctx.app_root:
        raise Refusal("E_AE04_MODULE_MISSING",
                      "未提供目标安装树，无法调用 AE04 history_migrate",
                      {"hint": "apply 需传 --app-root <AgentHub_v0.4.2 安装树>"})
    path = ctx.root / ledger["rel"]
    ctx.preimage(path, "n02.history")
    ahead = detect.probe_db(path, detect.Scratch())
    before_digest = ahead.get("counts")
    contract = store_bridge.contract(ctx.app_root)
    backup_dir = ctx.root / ".ahmig" / "ae04" / "ledger_backup"
    with _ledger_write_lock(ctx):
        ordering = store_bridge.assert_single_writer(
            path, history_module="AE04", n041_columns=set(contract))
        result = ae04_bridge.apply(path, app_root=ctx.app_root, backup_dir=backup_dir)
        after = detect.probe_db(path, detect.Scratch())
    report = result["report"]
    schema = report.get("schema")
    added = (schema.get("columns_added") if isinstance(schema, dict) else None)
    collisions = sorted(set(contract) & set(added or report.get("columns_added") or []))
    if collisions:
        raise Refusal("E_MIXED_WRITERS", "AE04 重复写入了 N04.1 列",
                      {"collisions": collisions}, stage="apply")
    return {"status": "MIGRATED", "ae04": {
        "module": result["module"], "method": result["method"],
        "schema_version": result["schema_version"],
        "report_sha256": result["report_sha256"], "report": report,
        "before_counts": before_digest, "after_counts": after.get("counts"),
    }, "ordering": ordering, "writer": "src.n02.history_migrate.apply"}


def unit_archive_online(ctx: Context, inv: dict) -> dict:
    online = inv["n02"].get("online_ledger")
    if not online:
        return {"status": "NOOP", "reason": "无早期在线账本"}
    legacy_dir = ctx.root / "legacy" / "n02_online"
    archive_manifest = legacy_dir / "ARCHIVE.json"
    if archive_manifest.is_file():
        return {"status": "DIRECT", "archive": str(archive_manifest)}
    source = ctx.root / online["rel"]
    legacy_dir.mkdir(parents=True, exist_ok=True)
    target = legacy_dir / source.name
    copied = []
    for suffix in ("", "-wal"):
        src = Path(str(source) + suffix)
        if src.is_file():
            dst = Path(str(target) + suffix)
            shutil.copy2(src, dst)
            copied.append({"file": dst.name, "sha256": fsutil.sha256_file(dst)})
            ctx.created.append({"rel": fsutil.rel_posix(ctx.root, dst),
                                "sha256": fsutil.sha256_file(dst)})
    manifest = {
        "schema": "agenthub.af05.archive/1",
        "source": online["rel"],
        "source_sha256": fsutil.sha256_file(source),
        "copies": copied,
        "tables": online["tables"],
        "counts": online["counts"],
        "policy": "READ_ONLY_ARCHIVE",
        "note": "早期 acc_online_worker 在线账本；迁移只复制归档，原库字节不变、不更新任何行。"
                 "其中的历史授权不构成新版本执行授权。",
        "exported_at": fsutil.now_iso(),
    }
    ctx.write_json(archive_manifest, manifest, "n02.online_ledger")
    return {"status": "ARCHIVED", "archive": manifest["schema"],
            "copies": copied, "source_unchanged": True}


def unit_dispatch_columns(ctx: Context, inv: dict) -> dict:
    ledger = inv["engine"].get("dispatch_ledger")
    if not ledger:
        return {"status": "NOOP", "reason": "无引擎派发账本"}
    if ledger["format"] != "runs/v0":
        return {"status": "DIRECT"}
    path = ctx.root / ledger["rel"]
    ctx.preimage(path, "engine.dispatch_ledger")
    delta = _add_columns(path, "runs", {
        "execution_mode": "TEXT",
        "executor": "TEXT",
        "plan_id": "TEXT",
        "attempt_id": "TEXT",
    }, "engine.dispatch_ledger")
    conn = _connect_rw(path)
    try:
        existing = set(_columns(conn, "runs"))
        conn.execute("BEGIN IMMEDIATE")
        if "execution_mode" in existing:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_mode ON runs(execution_mode)")
        conn.execute("COMMIT")
    finally:
        conn.close()
    return {"status": "MIGRATED", "delta": delta}


def unit_leader(ctx: Context, inv: dict) -> dict:
    leader = inv["engine"].get("leader")
    if not leader:
        return {"status": "NOOP", "reason": "无 leader 库"}
    if leader["format"] == "leader/full":
        return {"status": "DIRECT"}
    path = ctx.root / leader["rel"]
    ctx.preimage(path, "engine.leader")
    schema = _ensure_schema(path, LEADER_DDL, "engine.leader")
    conn = _connect_rw(path)
    try:
        added = []
        if "tasks" in _tables(conn):
            cols = set(_columns(conn, "tasks"))
            conn.execute("BEGIN IMMEDIATE")
            if "attempt_id" not in cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN attempt_id TEXT")
                added.append("attempt_id")
            conn.execute("COMMIT")
        rights = _digest_rows(conn, "dispatch_rights",
                              _columns(conn, "dispatch_rights")) if "dispatch_rights" in _tables(conn) else None
    finally:
        conn.close()
    return {"status": "MIGRATED", "schema": schema, "added_columns": added,
            "dispatch_rights_digest_after": rights}


def unit_plan_state(ctx: Context, inv: dict) -> dict:
    plan = inv["engine"].get("plan_state")
    if not plan:
        return {"status": "NOOP", "reason": "无计划状态库"}
    if plan["format"] == "plan/full":
        return {"status": "DIRECT"}
    path = ctx.root / plan["rel"]
    ctx.preimage(path, "engine.plan_state")
    schema = _ensure_schema(path, PLAN_DDL, "engine.plan_state")
    extra = []
    conn = _connect_rw(path)
    try:
        if "plan_steps" in _tables(conn):
            cols = set(_columns(conn, "plan_steps"))
            conn.execute("BEGIN IMMEDIATE")
            for name, ddl in {"attempt_id": "TEXT", "launch_run_id": "TEXT",
                              "launch_phase": "TEXT", "launch_pid": "INTEGER"}.items():
                if name not in cols:
                    conn.execute("ALTER TABLE plan_steps ADD COLUMN %s %s" % (name, ddl))
                    extra.append(name)
            conn.execute("COMMIT")
    finally:
        conn.close()
    return {"status": "MIGRATED", "schema": schema, "added_columns": extra}


def unit_quota(ctx: Context, inv: dict) -> dict:
    files = inv["quota"].get("files") or []
    migrated = []
    for row in files:
        if row["format"] != "quota/1":
            continue
        path = ctx.root / row["rel"]
        ctx.preimage(path, "quota.ledger")
        delta = _add_columns(path, "usage_records", {
            "usage_status": "TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (usage_status IN ('UNKNOWN','REPORTED'))",
        }, "quota.ledger")
        migrated.append({**delta, "rel": row["rel"]})
    return {"status": "MIGRATED" if migrated else "DIRECT", "ledgers": migrated}


def unit_config_pointer(ctx: Context, inv: dict) -> dict:
    config_path = ctx.root / "config" / "n02.json"
    ledger = inv["n02"].get("task_ledger")
    if not config_path.is_file() or not ledger:
        return {"status": "NOOP", "reason": "无配置或无任务账本"}
    doc = fsutil.read_json(config_path, strict=True)
    current = str((doc or {}).get("ledger_db") or "")
    if fsutil.norm_key(current) == fsutil.norm_key(ledger["rel"]):
        return {"status": "DIRECT", "ledger_db": current}
    order = [ledger["rel"], "var/n02.db"]
    target_rel = next((rel for rel in order if (ctx.root / rel).is_file()), None)
    if not target_rel:
        return {"status": "NOOP", "reason": "找不到可指向的任务账本"}
    doc["ledger_db"] = target_rel
    ctx.write_json(config_path, doc, "config.n02")
    return {"status": "MIGRATED", "previous": current, "ledger_db": target_rel}


def unit_allowlist(ctx: Context, inv: dict) -> dict:
    status = refresh_allowlist(ctx, inv)
    return status


def refresh_allowlist(ctx: Context, inv: dict) -> dict:
    config_path = ctx.root / "config" / "n02.json"
    registry = inv["registry"]
    if not config_path.is_file():
        return {"status": "NOOP", "reason": "无 config/n02.json"}
    doc = fsutil.read_json(config_path, strict=True)
    projects = doc.setdefault("projects", {}) if isinstance(doc, dict) else {}
    added, existing, missing_dir, skipped = [], [], [], []
    for entry in registry.get("entries", []):
        project_id = entry.get("project_id") or ""
        if not project_id:
            skipped.append({"reason": "no_identity", "entry": entry.get("state_root")})
            continue
        origin = str(entry.get("origin") or "")
        view_rel = "projects/_n02_views/s03-prj-%s" % project_id
        view_dir = ctx.root / view_rel
        key = "s03-prj-%s" % project_id
        if not (view_dir.exists() or origin.startswith("s03") or entry.get("path", "").startswith("projects/_n02_views")):
            skipped.append({"reason": "not_s03_view", "project_id": project_id})
            continue
        if not view_dir.exists():
            missing_dir.append({"project_id": project_id, "expected": view_rel})
            continue
        if key in projects:
            existing.append(key)
            continue
        projects[key] = {"root": view_rel}
        added.append(key)
    if added:
        ctx.write_json(config_path, doc, "n02.project_allowlist")
    return {"status": "REFRESHED" if added else "DIRECT",
            "added": added, "existing": existing, "missing_dir": missing_dir,
            "skipped": skipped, "method": "AF05_ADAPTER",
            "note": "与 AD06 sync_n02 等价：只增不删、只登记已存在视图目录"}


def unit_artifacts_health(ctx: Context, inv: dict) -> dict:
    ledger = inv["n02"].get("task_ledger")
    if not ledger:
        return {"status": "NOOP", "reason": "无任务账本"}
    path = ctx.root / ledger["rel"]
    conn = detect.connect_ro(path)
    rows = []
    try:
        tables = detect.table_columns(conn)
        if "artifacts" in tables:
            cols = tables["artifacts"]["columns"]
            cols = [c for c in ("task_id", "path", "sha256", "missing") if c in cols]
            rows = [dict(r) for r in conn.execute(
                "SELECT %s FROM artifacts ORDER BY 1" % ", ".join('"%s"' % c for c in cols))]
    finally:
        conn.close()
    missing, hash_bad = [], []
    for row in rows:
        rel = str(row.get("path") or "")
        if not rel:
            continue
        candidate = Path(rel) if os.path.isabs(rel) else (ctx.root / rel)
        if not candidate.exists():
            candidate = ctx.root / "n02" / rel
        if not candidate.exists():
            missing.append(rel)
        elif row.get("sha256") and fsutil.sha256_file(candidate) != row["sha256"]:
            hash_bad.append(rel)
    report = {
        "schema": "agenthub.af05.artifact_health/1",
        "generated_at": fsutil.now_iso(),
        "artifacts": len(rows),
        "missing": missing[:200], "missing_count": len(missing),
        "hash_mismatch": hash_bad[:200], "hash_mismatch_count": len(hash_bad),
        "missing_kept_as_missing": True,
    }
    ctx.write_json(ctx.root / ".ahmig" / "reports" / "ARTIFACT_HEALTH.json", report,
                   "artifacts.index")
    return {"status": "HEALTH_REPORTED", "artifacts": len(rows),
            "missing": len(missing), "hash_mismatch": len(hash_bad)}


def unit_stamp_epoch(ctx: Context, inv: dict) -> dict:
    path = ctx.root / ".ahmig" / "data_epoch.json"
    existing = fsutil.read_json(path) if path.is_file() else None
    old = int(existing.get("epoch")) if isinstance(existing, dict) and existing.get("epoch") else None
    target_epoch = versions.epoch(ctx.target)
    if old is not None and old > target_epoch:
        raise Refusal("E_EPOCH_AHEAD", "既有纪元高于目标，禁止回写",
                      {"existing": old, "target": target_epoch})
    if old == target_epoch and existing.get("version") == ctx.target:
        return {"status": "DIRECT", "epoch": old}
    doc = {
        "schema": "agenthub.af05.data_epoch/1",
        "epoch": target_epoch,
        "version": ctx.target,
        "previous": old,
        "previous_version": (existing or {}).get("version"),
        "stamped_at": fsutil.now_iso(),
        "rule": "epoch 单调递增；降级一律拒绝",
    }
    ctx.write_json(path, doc, "data.epoch")
    return {"status": "STAMPED", "epoch": target_epoch, "previous": old}


def unit_stamp_auth_epoch(ctx: Context, inv: dict) -> dict:
    from . import authorize
    data = authorize.write_marker(ctx.root, inv,
                                 migration_id=ctx.options.get("migration_id", "af05"),
                                 data_state=inv.get("data_state"),
                                 program_identity=ctx.options.get("product_identity")
                                 if ctx.options.get("product_upgrade_required") else None)
    return {"status": data["status"], **{k: v for k, v in data.items() if k != "status"}}


def _program_identity(ctx: "Context") -> tuple[str, str]:
    """The exact version/build of the program that owns the root.

    AF05's ladder id (``v0.4.2``) is a *migration* label; the runtime binding in
    ``agenthub_data_root`` compares against ``VERSION.json``.  Stamping the
    ladder id into ``data_root.meta.json`` made a freshly migrated root look
    foreign to its own program, so prefer the program's real identity whenever
    ``app_root`` carries a VERSION.json.
    """
    version, build = "", ""
    if ctx.app_root:
        try:
            doc = fsutil.read_json(Path(ctx.app_root) / "VERSION.json", strict=False)
            if isinstance(doc, dict):
                version = str(doc.get("version") or "")
                build = str(doc.get("build_id") or "")
        except Exception:  # pragma: no cover - VERSION.json is optional here
            version, build = "", ""
    return version or ctx.target, build or (
        ctx.options.get("target_build") or ("AF05-v042-%s" % time.strftime("%Y%m%d")))


def unit_stamp_meta(ctx: Context, inv: dict) -> dict:
    path = ctx.root / "data_root.meta.json"
    if not path.is_file():
        return {"status": "NOOP", "reason": "无 data_root.meta.json；安装切换时由 AF04 声明版本"}
    doc = fsutil.read_json(path, strict=True)
    if not isinstance(doc, dict):
        raise Refusal("E_JSON_INVALID", "data_root.meta.json 不是对象", {"path": str(path)})
    previous = {"version": doc.get("version"), "build_id": doc.get("build_id")}
    version, build = _program_identity(ctx)
    if doc.get("version") == version and doc.get("build_id") == build:
        return {"status": "DIRECT", "version": version, "build_id": build}
    doc["version"] = version
    doc["build_id"] = build
    doc["migration_target"] = ctx.target
    doc["migrated_from"] = previous.get("version")
    doc["migrated_from_build"] = previous.get("build_id")
    doc["migrated_at"] = fsutil.now_iso()
    doc["migrated_by"] = "AF05"
    ctx.write_json(path, doc, "data.meta")
    return {"status": "STAMPED", "previous": previous,
            "version": version, "build_id": build}


UNIT_FUNCS = {
    "registry.projects": unit_registry,
    "project.state": unit_project_state,
    "n02.task_ledger": unit_n02_columns,
    "n02.history": unit_n02_history,
    "n02.online_ledger": unit_archive_online,
    "engine.dispatch_ledger": unit_dispatch_columns,
    "engine.leader": unit_leader,
    "engine.plan_state": unit_plan_state,
    "quota.ledger": unit_quota,
    "workflows.assignments": lambda ctx, inv: {"status": "NOOP"},
    "workflows.catalog": lambda ctx, inv: {"status": "NOOP"},
    "artifacts.index": unit_artifacts_health,
    "memory.personal": lambda ctx, inv: {"status": "NOOP"},
    "memory.context": lambda ctx, inv: {"status": "NOOP"},
    "config.n02": unit_config_pointer,
    "n02.project_allowlist": unit_allowlist,
    "runtime.selector": lambda ctx, inv: {"status": "VERIFY"},
    "data.epoch": unit_stamp_epoch,
    "authorization.epoch": unit_stamp_auth_epoch,
    "data.meta": unit_stamp_meta,
}

SKIP_OPS = {"DIRECT", "NOOP", "VERIFY"}


def run(ctx: Context, inv: dict) -> dict:
    rows = detect.unit_status(inv)
    plan_rows = []
    for row in rows:
        spec = matrix.unit(row["unit"])
        if row["unit"] == "authorization.epoch" and ctx.options.get("product_upgrade_required"):
            row = dict(row, op="STAMP_AUTH_EPOCH")
        plan_rows.append({**row, "expected_target_format": detect._target_format(spec),
                          "op": row["op"]})
    ctx.journal.append("PLAN", detail={"units": plan_rows})
    executed = []
    for row in plan_rows:
        uid = row["unit"]
        if ctx.journal.unit_stage(uid) in ("UNIT_DONE", "UNIT_SKIPPED"):
            executed.append({"unit": uid, "status": "RESUMED_SKIP",
                             "result": _result_from_journal(ctx.journal, uid)})
            continue
        if row["op"] in SKIP_OPS:
            ctx.journal.append("UNIT_SKIPPED", unit=uid,
                               detail={"op": row["op"], "format": row["format"]})
            executed.append({"unit": uid, "status": "SKIPPED", "op": row["op"],
                             "format": row["format"]})
            continue
        ctx.journal.append("UNIT_BEGIN", unit=uid, detail={"op": row["op"],
                                                           "format": row["format"]})
        try:
            maybe_fail("unit:%s:apply" % uid)
            result = UNIT_FUNCS[uid](ctx, inv)
        except Refusal as exc:
            ctx.journal.append("UNIT_FAILED", unit=uid, detail=exc.payload())
            raise
        except Exception as exc:  # noqa: BLE001 - classified, not swallowed
            ctx.journal.append("UNIT_FAILED", unit=uid,
                               detail={"code": "E_UNCLASSIFIED", "error": str(exc)})
            raise Refusal("E_UNCLASSIFIED", "单元迁移异常", {"unit": uid, "error": str(exc)},
                          stage="apply")
        unit_payload = {
            "unit": uid, "op": row["op"], "format_before": row["format"],
            "result": result,
            "created": ctx.created[-50:], "changed": ctx.changed[-50:],
        }
        ctx.journal.append("UNIT_APPLIED", unit=uid, detail=unit_payload)
        crash_point("unit:%s:after_apply" % uid)
        ctx.created, ctx.changed = [], []
        ctx.journal.append("UNIT_DONE", unit=uid, detail=unit_payload)
        crash_point("unit:%s:done" % uid)
        executed.append({"unit": uid, "status": result.get("status", "MIGRATED"),
                         "result": result})
    return {"units": executed, "plan": plan_rows}


def _result_from_journal(journal: Journal, uid: str) -> dict:
    for event in journal.events:
        if event.get("unit") == uid and event["stage"] == "UNIT_DONE":
            payload = dict(event["detail"])
            payload.pop("created", None)
            payload.pop("changed", None)
            return payload.get("result", {})
    return {}
