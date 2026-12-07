# -*- coding: utf-8 -*-
"""Synthetic data roots for the recovery suite.

Only synthetic content is produced here - no copy of a real user root is read or
written.  The shapes follow the product DDLs inspected in
``v0.4.1-preview`` (n02 store, engine ledger/leader/plan_store, quota_state) and
the data-root contract in W06.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

N041 = {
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

TASKS_BASE_DDL = """
CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY, task_key TEXT, idempotency_key TEXT UNIQUE,
  status TEXT NOT NULL, uncertain INTEGER NOT NULL DEFAULT 0,
  attempt INTEGER NOT NULL DEFAULT 0, total_launches INTEGER NOT NULL DEFAULT 0,
  approval_digest TEXT, approved_at TEXT, approval_expires_at TEXT,
  result TEXT, sha256 TEXT, created_at TEXT, updated_at TEXT, authorization TEXT
)
"""

ARTIFACTS_DDL = """
CREATE TABLE artifacts (
  artifact_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, path TEXT NOT NULL,
  sha256 TEXT, missing INTEGER NOT NULL DEFAULT 0, created_at TEXT
)
"""

TASK_ROWS = [
    ("T-APPROVED", "task_a", "idem-a", "APPROVED", 0, 1, 1,
     "sha:approval-a", "2026-11-01T10:00:00+0800", "2027-11-01T10:00:00+0800",
     None, None, "explicit"),
    ("T-DONE", "task_b", "idem-b", "COMPLETED", 0, 2, 2,
     None, None, None, "ok", "sha:result-b", "user_explicit"),
    ("T-UNCERTAIN", "task_c", "idem-c", "RUNNING", 1, 1, 1,
     "sha:approval-c", "2026-11-20T09:00:00+0800", "2026-11-21T09:00:00+0800",
     None, None, "explicit"),
    ("T-EXPIRED", "task_d", "idem-d", "PENDING", 0, 0, 1,
     "sha:approval-d", "2026-01-01T00:00:00+0800", "2026-02-01T00:00:00+0800",
     None, None, "user_explicit"),
]


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _json(path: Path, payload) -> None:
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _iso(offset_days: int = 0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+0800", time.localtime(time.time() + offset_days * 86400))


def _meta(root: Path, version: str, build: str) -> None:
    _json(root / "data_root.meta.json", {
        "schema": "agenthub.data-root/1",
        "data_root_id": "root-" + version.replace(".", "-"),
        "version": version,
        "build_id": build,
        "created_at": _iso(-3),
        "owner": "af05-synthetic",
        "notes": "AF05 合成数据根；不含任何真实用户数据",
    })


def _registry(root: Path, *, with_ids: bool, partial_ids: bool = False) -> None:
    rows = [
        {"path": "projects/acme", "display_name": "acme", "short_name": "acme",
         "state_root": str(root / "projects" / "acme"),
         "workspace_root": str(root / "projects" / "acme"),
         "kind": "managed", "origin": "s03_import", "registered": True,
         "authorization": {"kind": "user_explicit", "note": None, "at": _iso(-2)},
         "created_at": _iso(-2), "updated_at": _iso(-2), "goal": "修复定价缺陷"},
    ]
    if partial_ids:
        rows.append({"path": "projects/beta", "display_name": "beta", "short_name": "beta",
                     "state_root": str(root / "projects" / "beta"),
                     "workspace_root": str(root / "projects" / "beta"),
                     "kind": "managed", "origin": "legacy", "registered": True,
                     "authorization": {"kind": "user_explicit", "note": None, "at": _iso(-2)},
                     "created_at": _iso(-2), "updated_at": _iso(-2)})
    ids = {"acme": "prj_0fd2eb1b7910", "beta": "prj_ea870c7865c3"}
    if with_ids:
        for row in rows:
            name = row["display_name"]
            if name in ids:
                row["project_id"] = ids[name]
    _json(root / "panel" / "state" / "projects.json",
          {"schema": "agenthub.panel.projects/1", "projects": rows,
           "current": "prj_0fd2eb1b7910" if with_ids else None,
           "updated_at": _iso(-1)})
    for row in rows:
        marker = Path(row["state_root"]) / ".agenthub_personal" / "project_identity.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        if with_ids and row.get("project_id"):
            _json(marker, {"schema": "agenthub.project-identity/1",
                           "project_id": row["project_id"],
                           "state_root": row["state_root"],
                           "workspace_root": row["workspace_root"],
                           "created_at": _iso(-2), "updated_at": _iso(-2)})


def _project_state(root: Path, name: str, *, schema: str, with_budget: bool,
                   launch_budget: int = 4) -> None:
    project = str(root / "projects" / name)
    doc = {
        "schema": schema,
        "mode": "PERSONAL_LOCAL",
        "project": project,
        "goal": "修复定价模块折扣顺序缺陷并通过回归",
        "created_at": _iso(-2),
        "updated_at": _iso(-2),
        "config": {"agents": ["local"], "parallel": 1, "timeout_seconds": 120,
                   "launch_budget": launch_budget},
        "control": {"paused": False, "stop_requested": False},
        "steps": [
            {"step_id": "STEP-01", "title": "需求分析", "agent": "local", "role": "requirements",
             "depends_on": [], "expected_artifacts": ["inputs/requirements.json"],
             "artifacts": [], "status": "PENDING", "attempt": 0, "run_id": "",
             "reason_code": "", "error": "", "started_at": "", "finished_at": ""},
            {"step_id": "STEP-02", "title": "实现模块", "agent": "local", "role": "implement",
             "depends_on": ["STEP-01"], "expected_artifacts": ["src/pricing.py"],
             "artifacts": [], "status": "PENDING", "attempt": 0, "run_id": "",
             "reason_code": "", "error": "", "started_at": "", "finished_at": ""},
        ],
        "review": {"status": "PENDING", "local_conclusion": "", "independent_conclusion": "",
                   "evidence": ""},
    }
    if with_budget:
        doc["budget"] = {"reserved": 0, "used": 1, "max": launch_budget}
    _json(Path(project) / ".agenthub_personal" / "state.json", doc)
    (Path(project) / ".agenthub_personal" / "l04").mkdir(parents=True, exist_ok=True)
    _write(Path(project) / ".agenthub_personal" / "l04" / "state.lock", "")
    _write(Path(project) / ".agenthub_personal" / "events.jsonl",
           json.dumps({"event": "project.created", "at": _iso(-2)}) + "\n")
    _write(Path(project) / "README.md", "# synthetic project %s\n" % name)


QUOTA_DDL = """
CREATE TABLE quota_buckets (client TEXT NOT NULL, role TEXT NOT NULL,
  "limit" INTEGER NOT NULL CHECK ("limit" >= -1), reserved INTEGER NOT NULL DEFAULT 0,
  spent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (client, role));
CREATE TABLE approvals (approval_id TEXT PRIMARY KEY, client TEXT NOT NULL, model TEXT NOT NULL,
  tier TEXT NOT NULL, attempts INTEGER NOT NULL, attempts_left INTEGER NOT NULL, project TEXT,
  entrypoint TEXT, tier_confirmed INTEGER NOT NULL, expires_at REAL, created_at REAL NOT NULL);
CREATE TABLE reservations (reservation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_key TEXT NOT NULL UNIQUE, client TEXT NOT NULL, role TEXT NOT NULL, entrypoint TEXT,
  project TEXT, operation_kind TEXT NOT NULL, model TEXT, tier TEXT, approval_id TEXT,
  consumes_quota INTEGER NOT NULL CHECK (consumes_quota IN (0,1)), quota_source TEXT NOT NULL,
  state TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, release_reason TEXT,
  session_id TEXT, observed_model TEXT);
CREATE TABLE usage_records (reservation_id INTEGER PRIMARY KEY, input_tokens INTEGER,
  output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, extra_json TEXT,
  session_id TEXT, observed_model TEXT, reported_at REAL NOT NULL);
CREATE TABLE audit (audit_id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
  action TEXT NOT NULL, operation_kind TEXT, request_key TEXT, reservation_id INTEGER,
  client TEXT, role TEXT, detail TEXT);
CREATE TABLE policy_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE circuits (client TEXT NOT NULL, failure_class TEXT NOT NULL, state TEXT NOT NULL,
  failures INTEGER NOT NULL DEFAULT 0, opened_at REAL, reset_at REAL,
  probe_in_flight INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
  PRIMARY KEY (client, failure_class));
"""


def _quota(root: Path, name: str, *, full: bool) -> None:
    path = root / "projects" / name / ".agenthub_personal" / "state" / "quota.sqlite3"
    if path.exists():
        path.unlink()
    conn = _connect(path)
    try:
        conn.executescript(QUOTA_DDL)
        if full:
            conn.execute('ALTER TABLE usage_records ADD COLUMN usage_status TEXT NOT NULL '
                         "DEFAULT 'UNKNOWN' CHECK (usage_status IN ('UNKNOWN','REPORTED'))")
        now = time.time()
        conn.executemany('INSERT INTO quota_buckets (client, role, "limit", reserved, spent) '
                         "VALUES (?,?,?,?,?)",
                         [("local", "execute", -1, 0, 2), ("codex", "execute", 1, 0, 1)])
        conn.execute("INSERT INTO approvals VALUES ('ap-1','codex','gpt-5','execute',2,1,?,?,1,?,?)",
                     (str(root / "projects" / name), "run", now + 3600, now - 86400))
        conn.execute("INSERT INTO reservations (request_key, client, role, entrypoint, project, "
                     "operation_kind, model, tier, approval_id, consumes_quota, quota_source, "
                     "state, created_at, updated_at) VALUES ('rk-1','codex','execute','cli',?,"
                     "'execute','gpt-5','execute','ap-1',1,'approval','COMPLETED',?,?)",
                     (str(root / "projects" / name), now - 7200, now - 7000))
        conn.execute("INSERT INTO reservations (request_key, client, role, entrypoint, project, "
                     "operation_kind, model, tier, approval_id, consumes_quota, quota_source, "
                     "state, created_at, updated_at) VALUES ('rk-2','codex','execute','cli',?,"
                     "'execute','gpt-5','execute','ap-1',1,'approval','RESERVED',?,?)",
                     (str(root / "projects" / name), now - 60, now - 60))
        conn.execute("INSERT INTO usage_records (reservation_id, input_tokens, output_tokens, "
                     "reported_at%s) VALUES (1, 120, 340, ?%s)" %
                     (", usage_status" if full else "", ", 'REPORTED'" if full else ""),
                     (now - 7000,))
        conn.execute("INSERT INTO audit (ts, action, request_key) VALUES (?, 'reserve', 'rk-1')",
                     (now - 7200,))
        conn.execute("INSERT INTO policy_state VALUES ('offline', 'false')")
        conn.execute("INSERT INTO circuits VALUES ('codex','timeout','CLOSED',1,NULL,NULL,0,?)",
                     (now,))
        conn.commit()
    finally:
        conn.close()


def _n02(root: Path, *, pre_n041: bool, history_v2: bool, tasks=None,
         ledger_rel: str = "var/n02.db") -> None:
    path = root / ledger_rel
    if path.exists():
        path.unlink()
    for suffix in ("-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()
    conn = _connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(TASKS_BASE_DDL)
        conn.executescript(ARTIFACTS_DDL)
        cols = ["task_id", "task_key", "idempotency_key", "status", "uncertain", "attempt",
                "total_launches", "approval_digest", "approved_at", "approval_expires_at",
                "result", "sha256", "authorization"]
        rows = tasks or TASK_ROWS
        conn.executemany("INSERT INTO tasks (%s) VALUES (%s)" %
                         (", ".join(cols), ", ".join("?" * len(cols))), rows)
        if not pre_n041:
            for name, ddl in N041.items():
                conn.execute('ALTER TABLE tasks ADD COLUMN "%s" %s' % (name, ddl))
            conn.execute("UPDATE tasks SET execution_mode='LOCAL_DETERMINISTIC' WHERE task_id='T-DONE'")
        conn.executemany("INSERT INTO artifacts (artifact_id, task_id, path, sha256, missing) "
                         "VALUES (?,?,?,?,?)", [
                             ("A-1", "T-DONE", "n02/outbox/results/T-DONE/files/src/pricing.py",
                              "sha:file-a", 0),
                             ("A-2", "T-DONE", "n02/outbox/results/T-DONE/files/docs/missing.md",
                              "sha:file-b", 0),
                         ])
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
        if history_v2:
            conn.executescript(HISTORY_V2_DDL)
            conn.executemany(
                "INSERT INTO attempts (attempt_id, task_id, run_id, execution_mode, status, "
                "identity_level, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?)",
                [("at-%s" % row[0], row[0], "run-%s" % row[0], "LOCAL_DETERMINISTIC",
                  "UNKNOWN", "UNKNOWN", "", "") for row in (tasks or TASK_ROWS)])
            conn.execute("INSERT INTO ledger_migrations (from_version, to_version, applied_at, "
                         "backup_sha256, note) VALUES (1, 2, ?, ?, 'synthetic fixture')",
                         (_iso(), "sha:fixture-backup"))
            conn.execute("PRAGMA user_version=2")
        else:
            conn.execute("PRAGMA user_version=1")
        conn.commit()
    finally:
        conn.close()
    outbox = root / "n02" / "outbox" / "results" / "T-DONE" / "files"
    _write(outbox / "src" / "pricing.py", "def total(x):\n    return x\n")
    _write(outbox / "docs" / "README.md", "synthetic\n")
    _write(root / "n02" / "outbox" / "results" / "RESULT_INDEX.json",
           json.dumps({"schema": "agenthub.n02.results/1", "results": ["T-DONE"]}) + "\n")


HISTORY_V2_DDL = """
CREATE TABLE attempts (
  attempt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT, execution_mode TEXT,
  status TEXT NOT NULL, identity_level TEXT NOT NULL DEFAULT 'UNKNOWN',
  started_at TEXT, finished_at TEXT, evidence_json TEXT
);
CREATE TABLE approvals (
  approval_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, decision TEXT NOT NULL,
  decided_at TEXT NOT NULL, scope TEXT, evidence_digest TEXT
);
CREATE TABLE engine_dispatches (
  dispatch_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, attempt_id TEXT, run_id TEXT,
  plan_id TEXT, step_id TEXT, launched_at TEXT
);
CREATE TABLE ledger_migrations (
  migration_id INTEGER PRIMARY KEY AUTOINCREMENT, from_version INTEGER NOT NULL,
  to_version INTEGER NOT NULL, applied_at TEXT NOT NULL, backup_sha256 TEXT NOT NULL, note TEXT
);
CREATE TRIGGER IF NOT EXISTS ledger_migrations_no_delete
  BEFORE DELETE ON ledger_migrations BEGIN
    SELECT RAISE(ABORT, 'migration ledger is append-only');
  END
"""


def _online_ledger(root: Path) -> None:
    path = root / "n02" / "var" / "n02.db"
    if path.exists():
        path.unlink()
    conn = _connect(path)
    try:
        conn.execute("CREATE TABLE online_drafts (draft_id TEXT PRIMARY KEY, payload TEXT, "
                     "state TEXT, created_at TEXT)")
        conn.execute("CREATE TABLE online_runs (run_id TEXT PRIMARY KEY, draft_id TEXT, "
                     "state TEXT, worker TEXT, started_at TEXT)")
        conn.executemany("INSERT INTO online_drafts VALUES (?,?,?,?)", [
            ("d-1", '{"goal":"old"}', "REJECTED", _iso(-30)),
            ("d-2", '{"goal":"old2"}', "UNCERTAIN", _iso(-29)),
        ])
        conn.executemany("INSERT INTO online_runs VALUES (?,?,?,?,?)", [
            ("r-1", "d-1", "FAILED", "acc_online_worker", _iso(-30)),
            ("r-2", "d-2", "RUNNING", "acc_online_worker", _iso(-29)),
        ])
        conn.commit()
    finally:
        conn.close()


def _engine_ledger(root: Path, *, v1: bool) -> None:
    path = root / "state" / "ledger.sqlite3"
    if path.exists():
        path.unlink()
    conn = _connect(path)
    try:
        conn.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, kind TEXT, state TEXT, "
                     "pid INTEGER, started_at TEXT, ended_at TEXT, exit_code INTEGER, "
                     "log_path TEXT, plan_id TEXT)")
        conn.execute("CREATE TABLE events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "run_id TEXT, event TEXT, at TEXT)")
        conn.execute("CREATE TABLE rejects (reject_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "reason TEXT, task_id TEXT, at TEXT)")
        if v1:
            conn.execute("ALTER TABLE runs ADD COLUMN execution_mode TEXT")
            conn.execute("ALTER TABLE runs ADD COLUMN executor TEXT")
        conn.executemany("INSERT INTO runs (run_id, kind, state, pid, started_at, ended_at, "
                         "exit_code, log_path, plan_id%s) VALUES (?,?,?,?,?,?,?,?,?%s)" %
                         (", execution_mode, executor" if v1 else "", ",?,?" if v1 else ""),
                         [("run-1", "task", "COMPLETED", 100, _iso(-2), _iso(-2), 0,
                           "workers/runs/run-1.log", "plan-1") + (("LOCAL_DETERMINISTIC", "local") if v1 else ()),
                          ("run-2", "task", "FAILED", 101, _iso(-1), _iso(-1), 2,
                           "workers/runs/run-2.log", "plan-1") + (("LOCAL_DETERMINISTIC", "local") if v1 else ()),
                          ("run-3", "task", "RUNNING", 102, _iso(0), None, None,
                           "workers/runs/run-3.log", "plan-2") + (("LOCAL_DETERMINISTIC", "local") if v1 else ())])
        conn.executemany("INSERT INTO events (run_id, event, at) VALUES (?,?,?)",
                         [("run-1", "started", _iso(-2)), ("run-1", "finished", _iso(-2))])
        conn.execute("INSERT INTO rejects (reason, task_id, at) VALUES ('integrity', 'T-X', ?)",
                     (_iso(-5),))
        conn.commit()
    finally:
        conn.close()


def _leader(root: Path, *, full: bool) -> None:
    path = root / "leader.sqlite3"
    if path.exists():
        path.unlink()
    conn = _connect(path)
    try:
        conn.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY, client TEXT NOT NULL, "
                     "payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'QUEUED', "
                     "run_id TEXT UNIQUE, result TEXT, budget TEXT NOT NULL DEFAULT 'NOT_RESERVED', "
                     "review_note TEXT, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                     "updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("CREATE TABLE dispatch_rights (client TEXT PRIMARY KEY, epoch INTEGER NOT NULL, "
                     "owner TEXT, updated_at TEXT)")
        if full:
            conn.execute("ALTER TABLE tasks ADD COLUMN attempt_id TEXT")
            conn.executescript("""
CREATE TABLE plan_links (link_id TEXT PRIMARY KEY, leader_task_id TEXT NOT NULL,
  plan_id TEXT NOT NULL, step_id TEXT NOT NULL, run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
  client_id TEXT NOT NULL, session_id TEXT, actor TEXT NOT NULL, reason TEXT NOT NULL,
  evidence_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(leader_task_id, plan_id, step_id, attempt_id));
CREATE TABLE plan_link_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, link_id TEXT,
  leader_task_id TEXT NOT NULL, event TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
  evidence_json TEXT NOT NULL, detail_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE leader_task_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
  event TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, evidence_json TEXT NOT NULL,
  detail_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE leader_observation_consumed (observation_id TEXT PRIMARY KEY,
  payload_sha256 TEXT NOT NULL, outbox_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
  plan_id TEXT NOT NULL, step_id TEXT NOT NULL, attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
  consumer_id TEXT NOT NULL, ack_id TEXT NOT NULL, state TEXT NOT NULL,
  consumed_at_ms INTEGER NOT NULL, ack_json TEXT NOT NULL);
CREATE TABLE leader_observation_acks (observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL,
  consumer_id TEXT NOT NULL, acknowledged_at_ms INTEGER NOT NULL,
  lease_epoch INTEGER NOT NULL DEFAULT 0);
CREATE TRIGGER plan_links_immutable_update BEFORE UPDATE ON plan_links BEGIN
  SELECT RAISE(ABORT, 'plan links are immutable'); END;
CREATE TRIGGER plan_links_immutable_delete BEFORE DELETE ON plan_links BEGIN
  SELECT RAISE(ABORT, 'plan links are immutable'); END;
""")
        conn.execute("INSERT INTO tasks (task_id, client, payload, state) VALUES "
                     "('LT-1', 'local', '{}', 'QUEUED')")
        conn.execute("INSERT INTO dispatch_rights VALUES ('local', 7, 'owner-1', ?)", (_iso(-1),))
        conn.commit()
    finally:
        conn.close()


def _plan_state(root: Path, *, full: bool) -> None:
    path = root / "state" / "plans" / "plan_state.sqlite3"
    if path.exists():
        path.unlink()
    conn = _connect(path)
    try:
        conn.execute("CREATE TABLE plans (plan_id TEXT PRIMARY KEY, plan_version TEXT NOT NULL, "
                     "plan_sha256 TEXT NOT NULL, plan_md_sha256 TEXT NOT NULL, contract_json TEXT, "
                     "artifact_root TEXT, total_launches INTEGER NOT NULL, "
                     "launches_reserved INTEGER NOT NULL DEFAULT 0, "
                     "launches_used INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, "
                     "owner_token TEXT, lease_expires_at REAL NOT NULL DEFAULT 0, "
                     "lease_epoch INTEGER NOT NULL DEFAULT 0, created_at TEXT, updated_at TEXT)")
        conn.execute("CREATE TABLE plan_steps (plan_id TEXT NOT NULL, step_id TEXT NOT NULL, "
                     "seq INTEGER NOT NULL, route_level TEXT NOT NULL, execution_mode TEXT NOT NULL, "
                     "task_type TEXT NOT NULL, contract_json TEXT, status TEXT NOT NULL, "
                     "run_id TEXT, artifact_path TEXT, artifact_sha256 TEXT, verdict TEXT, "
                     "checks_json TEXT, review_status TEXT, launch_run_id TEXT, launch_phase TEXT, "
                     "launch_pid INTEGER, launches_cap INTEGER NOT NULL, "
                     "launches_reserved INTEGER NOT NULL DEFAULT 0, "
                     "launches_used INTEGER NOT NULL DEFAULT 0, start_token TEXT, "
                     "attempt_count INTEGER NOT NULL DEFAULT 0, owner_token TEXT, "
                     "fence_epoch INTEGER NOT NULL DEFAULT 0, started_at TEXT, ended_at TEXT, "
                     "PRIMARY KEY (plan_id, step_id))")
        conn.execute("INSERT INTO plans (plan_id, plan_version, plan_sha256, plan_md_sha256, "
                     "total_launches, launches_reserved, launches_used, status) VALUES "
                     "('plan-1','v1','sha:p','sha:m',6,1,2,'ACTIVE')")
        conn.execute("INSERT INTO plans (plan_id, plan_version, plan_sha256, plan_md_sha256, "
                     "total_launches, launches_reserved, launches_used, status) VALUES "
                     "('plan-2','v1','sha:p2','sha:m2',4,0,0,'ACTIVE')")
        conn.execute("INSERT INTO plan_steps (plan_id, step_id, seq, route_level, execution_mode, "
                     "task_type, status, launches_cap, launches_reserved, launches_used) VALUES "
                     "('plan-1','STEP-01',1,'L04','LOCAL_DETERMINISTIC','implement','DONE',3,0,2)")
        if full:
            conn.executescript("""
ALTER TABLE plan_steps ADD COLUMN attempt_id TEXT;
CREATE TABLE plan_events (id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL,
  step_id TEXT, event TEXT NOT NULL, detail TEXT, ts TEXT NOT NULL);
CREATE INDEX idx_plan_events ON plan_events(plan_id);
CREATE TABLE human_confirmations (confirmation_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL,
  step_id TEXT NOT NULL, attempt_id TEXT NOT NULL, decision TEXT NOT NULL,
  consumed_at TEXT NOT NULL);
CREATE TABLE trusted_review_projection_receipts (outbox_id TEXT PRIMARY KEY,
  payload_sha256 TEXT NOT NULL, plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL, run_id TEXT NOT NULL, projected_at TEXT NOT NULL,
  envelope_sha256 TEXT NOT NULL DEFAULT '', identity_level TEXT NOT NULL DEFAULT 'TEST_ONLY',
  issuer TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL DEFAULT '',
  consumer_id TEXT NOT NULL DEFAULT '', attestation_sha256 TEXT NOT NULL DEFAULT '',
  launch_fact_sha256 TEXT NOT NULL DEFAULT '', outcome_fact_sha256 TEXT NOT NULL DEFAULT '',
  authority_version INTEGER NOT NULL DEFAULT 0, namespace TEXT NOT NULL DEFAULT 'TEST_ONLY',
  protocol_schema_version TEXT NOT NULL DEFAULT '', business_revision INTEGER NOT NULL DEFAULT 0);
CREATE TABLE trusted_review_observation_outbox (observation_id TEXT PRIMARY KEY,
  outbox_id TEXT NOT NULL UNIQUE, idempotency_key TEXT NOT NULL UNIQUE,
  payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
  business_state_sha256 TEXT NOT NULL, purpose TEXT NOT NULL, namespace TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('PENDING','IN_FLIGHT','ACKNOWLEDGED')),
  lease_owner TEXT, lease_until_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
  ack_id TEXT, receipt_id TEXT, created_at_ms INTEGER NOT NULL, acked_at_ms INTEGER,
  lease_epoch INTEGER NOT NULL DEFAULT 0, last_lease_at_ms INTEGER NOT NULL DEFAULT 0);
CREATE TABLE trusted_review_observation_acks (observation_id TEXT PRIMARY KEY,
  ack_id TEXT NOT NULL, consumer_id TEXT NOT NULL, acknowledged_at_ms INTEGER NOT NULL,
  lease_epoch INTEGER NOT NULL DEFAULT 0);
CREATE TABLE trusted_review_nonce_receipts (issuer TEXT NOT NULL, audience TEXT NOT NULL,
  nonce TEXT NOT NULL, envelope_sha256 TEXT NOT NULL, outbox_id TEXT NOT NULL,
  consumed_at TEXT NOT NULL, PRIMARY KEY(issuer, audience, nonce));
CREATE TRIGGER trusted_receipts_no_delete BEFORE DELETE ON trusted_review_projection_receipts
  BEGIN SELECT RAISE(ABORT, 'trusted projection receipts are permanent'); END
""")
        conn.commit()
    finally:
        conn.close()


def _config_n02(root: Path, *, ledger_rel: str, views: list[str], legacy: list[str]) -> None:
    projects = {name: {"root": "projects/%s" % name} for name in legacy}
    for pid in views:
        projects["s03-prj-%s" % pid] = {"root": "projects/_n02_views/s03-prj-%s" % pid}
    _json(root / "config" / "n02.json", {
        "schema": "agenthub.n02.config/1",
        "note": "AF05 合成配置",
        "controller_tree": "/opt/agenthub/synthetic-install",
        "python": "/usr/bin/python3",
        "inbox_dir": "n02/inbox/drafts",
        "reject_dir": "n02/inbox/rejected",
        "outbox_dir": "n02/outbox/results",
        "ledger_db": ledger_rel,
        "logs_dir": "n02/var/logs",
        "submitter_id": "af05-synthetic",
        "projects": projects,
        "workflow_bridge": {"enabled": True, "engineering_dir": "engineering"},
        "approval": {"default_expiry_seconds": 7200, "max_expiry_seconds": 86400},
        "execution": {"timeout_grace_seconds": 60},
    })


def _selector(root: Path, version: str) -> None:
    _json(root / "runtime" / "ACTIVE_BASELINE.json", {
        "schema": "agenthub.runtime.active/1",
        "baselines": {"dev": {
            "app_root": "/opt/agenthub/synthetic-install",
            "baseline_id": "af05-synthetic",
            "build_id": "af05-%s" % version,
            "channel": "dev", "data_root": str(root), "drift": False,
            "identity_strength": "strong", "interpreter": "/usr/bin/python3",
            "profile": "dev", "recorded_digest": "sha256:synthetic",
            "registered_at": _iso(-1), "source_digest": "sha256:synthetic-source",
            "version": version,
        }},
        "history": [{"action": "register", "app_root": "/opt/agenthub/synthetic-install",
                     "at": _iso(-1), "build_id": "af05-%s" % version, "profile": "dev"}],
    })


AE04_STUB = '''# -*- coding: utf-8 -*-
"""AF05 TEST DOUBLE -- contract-faithful stand-in for AE04 history_migrate.

This is NOT AE04 code.  It exists because AF05's recovery suite runs on an
isolated host without the v0.4.2 install tree.  The AF05 bridge validates the
same contract against the real module on the operator host; this double only
exercises the bridge wiring (subprocess import, report shape, backup digest,
row-count preservation).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import time

HISTORY_SCHEMA_VERSION = 2

DDL = """
CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT, execution_mode TEXT,
  status TEXT NOT NULL, identity_level TEXT NOT NULL DEFAULT 'UNKNOWN',
  started_at TEXT, finished_at TEXT, evidence_json TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  approval_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, decision TEXT NOT NULL,
  decided_at TEXT NOT NULL, scope TEXT, evidence_digest TEXT
);
CREATE TABLE IF NOT EXISTS engine_dispatches (
  dispatch_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, attempt_id TEXT, run_id TEXT,
  plan_id TEXT, step_id TEXT, launched_at TEXT
);
CREATE TABLE IF NOT EXISTS ledger_migrations (
  migration_id INTEGER PRIMARY KEY AUTOINCREMENT, from_version INTEGER NOT NULL,
  to_version INTEGER NOT NULL, applied_at TEXT NOT NULL, backup_sha256 TEXT NOT NULL, note TEXT
);
CREATE TRIGGER IF NOT EXISTS ledger_migrations_no_delete
  BEFORE DELETE ON ledger_migrations BEGIN
    SELECT RAISE(ABORT, 'migration ledger is append-only');
  END;
"""


def _sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def inspect(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = sorted(r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"))
        return {"schema_version": version, "tables": tables, "db": str(db_path)}
    finally:
        conn.close()


def _task_fingerprint(conn):
    rows = [tuple(r) for r in conn.execute(
        "SELECT task_id, status, uncertain, approval_digest, approved_at, attempt, total_launches "
        "FROM tasks ORDER BY task_id")]
    return hashlib.sha256(repr(rows).encode()).hexdigest(), len(rows)


def apply(db_path, backup_dir=None):
    db_path = str(db_path)
    if not os.path.isfile(db_path):
        return {"ok": False, "status": "FAILED", "error": "missing db",
                "checks": {}, "backup": {}}
    version = inspect(db_path)["schema_version"]
    backup = {}
    if backup_dir:
        os.makedirs(backup_dir, exist_ok=True)
        target = os.path.join(backup_dir, os.path.basename(db_path) + ".v%d.bak" % max(version, 1))
        shutil.copy2(db_path, target)
        backup = {"path": target, "sha256": _sha(target), "verified": True}
    if version >= 2:
        return {"ok": True, "status": "ALREADY_CURRENT", "schema_version": 2,
                "checks": {"row_counts_unchanged": True}, "backup": backup}
    conn = sqlite3.connect(db_path)
    try:
        before_digest, before_count = _task_fingerprint(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.executescript(DDL)
        task_ids = [r[0] for r in conn.execute("SELECT task_id FROM tasks ORDER BY task_id")]
        for task_id in task_ids:
            conn.execute(
                "INSERT OR IGNORE INTO attempts (attempt_id, task_id, run_id, execution_mode, "
                "status, identity_level, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?)",
                ("legacy-" + task_id, task_id, "", "UNKNOWN", "UNKNOWN", "UNKNOWN", "", ""))
        conn.execute("INSERT INTO ledger_migrations (from_version, to_version, applied_at, "
                     "backup_sha256, note) VALUES (?,?,?,?,?)",
                     (max(version, 1), 2, time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                      backup.get("sha256", ""), "AF05 test double"))
        conn.execute("PRAGMA user_version=2")
        conn.execute("COMMIT")
        after_digest, after_count = _task_fingerprint(conn)
        return {"ok": True, "status": "MIGRATED", "schema_version": 2,
                "checks": {"row_counts_unchanged": before_count == after_count,
                           "task_fingerprint_unchanged": before_digest == after_digest,
                           "unknown_backfill": True,
                           "user_version": 2},
                "backup": backup}
    except Exception as exc:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return {"ok": False, "status": "FAILED", "error": str(exc), "checks": {}, "backup": backup}
    finally:
        conn.close()


def rollback(db_path, backup_path):
    shutil.copy2(backup_path, db_path)
    return {"ok": True}
'''


STORE_FIXTURE_TARGET = r'''# -*- coding: utf-8 -*-
"""Target-install fixture writer for the synthetic N02 ledger.

AF05-R2 gives the *installed product* ownership of the N04.1 task columns, so the
fixture install tree must ship the same kind of writer a real v0.4.2 install has.
This is a fixture, not a stub of the code under test: the product integration
suite runs against the real ``src/n02/store.py``.
"""
from __future__ import annotations

import sqlite3

N041 = (
    ("execution_started_at", "TEXT"),
    ("execution_finished_at", "TEXT"),
    ("executor", "TEXT"),
    ("execution_mode", "TEXT"),
    ("execution_attempt_id", "TEXT"),
    ("log_path", "TEXT"),
    ("result_sha256", "TEXT"),
    ("artifact_root", "TEXT"),
    ("uncertain_at_result", "INTEGER NOT NULL DEFAULT 0"),
)

# The migration tool reads this to learn what the installed writer will add.
N041_COLUMNS = dict(N041)


class TaskStore:
    def __init__(self, path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, timeout=10.0)
        self.db.row_factory = sqlite3.Row
        self._create_missing()
        self._migrate()
        self.history_enabled = "attempts" in self._tables()

    def _tables(self):
        return {row[0] for row in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}

    def _create_missing(self):
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS artifacts (artifact_id TEXT PRIMARY KEY, "
            "task_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT, "
            "missing INTEGER NOT NULL DEFAULT 0, created_at TEXT);"
            "CREATE TABLE IF NOT EXISTS events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "task_id TEXT, at TEXT, actor TEXT, action TEXT, state TEXT, detail TEXT);"
            "CREATE TABLE IF NOT EXISTS rejects (file_sha256 TEXT PRIMARY KEY, "
            "file_name TEXT, code TEXT, detail TEXT, at TEXT);")
        self.db.commit()

    def _migrate(self):
        cols = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
        for name, ddl in N041:
            if name not in cols:
                self.db.execute('ALTER TABLE tasks ADD COLUMN "%s" %s' % (name, ddl))
        self.db.commit()

    def close(self):
        self.db.close()
'''


def build_install_tree(app_root: Path, *, include_ae04: bool = True,
                       ae04_breaks_contract: bool = False) -> Path:
    app_root = Path(app_root)
    (app_root / "src" / "n02").mkdir(parents=True, exist_ok=True)
    _write(app_root / "VERSION.json", json.dumps({"version": "0.4.2", "build_id": "af05-fixture"}) + "\n")
    _write(app_root / "agenthub_data_root.py", "# synthetic install marker\n")
    _write(app_root / "src" / "__init__.py", "")
    _write(app_root / "src" / "n02" / "__init__.py", "")
    _write(app_root / "src" / "n02" / "store.py", STORE_FIXTURE_TARGET)
    if include_ae04:
        text = AE04_STUB
        if ae04_breaks_contract:
            text = text.replace('"checks": {"row_counts_unchanged": before_count == after_count,',
                                '"checks": None, "x": {"row_counts_unchanged": True,')
        _write(app_root / "src" / "n02" / "history_migrate.py", text)
        _write(app_root / "src" / "n02" / "history.py", "HISTORY_SCHEMA_VERSION = 2\n")
    return app_root


def _views(root: Path, pids: list[str]) -> None:
    for pid in pids:
        view = root / "projects" / "_n02_views" / ("s03-prj-%s" % pid)
        mirror = view / "files"
        _json(view / "project.json", {"schema": "agenthub.project/1", "project_id": pid})
        _write(mirror / "src" / "pricing.py", "def total(x):\n    return x\n")
        _json(mirror / ".agenthub_personal" / "state.json",
              {"schema": "agenthub.personal.state/1", "mode": "PERSONAL_LOCAL",
               "project": str(mirror), "config": {"launch_budget": 4},
               "budget": {"reserved": 0, "used": 0, "max": 4}, "steps": []})
        _json(mirror / ".agenthub_personal" / "project_identity.json",
              {"schema": "agenthub.project-identity/1", "project_id": pid,
               "state_root": str(mirror), "workspace_root": str(mirror)})


def _misc(root: Path) -> None:
    _json(root / "engineering" / "state" / "assignments.json",
          {"schema": "agenthub.engineering.assignments/1",
           "assignments": {"T-DONE": {"worker": "local", "state": "COMPLETED"}}})
    _json(root / "engineering" / "workflows" / "A_quick_fix.json",
          {"schema": "agenthub.engineering.workflow/1", "id": "A_quick_fix", "steps": []})
    _write(root / "engineering" / "payloads" / "A_quick_fix" / "src_pricing.py",
           "def total(x):\n    return x\n")
    _write(root / ".context_store" / "L04-W1.json", json.dumps({"context": "synthetic"}) + "\n")
    (root / "workers" / "runs").mkdir(parents=True, exist_ok=True)
    _write(root / "workers" / "runs" / "run-1.log", "run 1 ok\n")
    _write(root / "workers" / "runs" / "run-3.log", "run 3 started\n")


def build(version: str, dest: Path, *, ae04: bool = True,
          ae04_breaks_contract: bool = False) -> dict:
    """Create a synthetic root for ``version`` plus a matching install tree."""
    root = Path(dest) / ("data_" + version.replace(".", "_"))
    root.mkdir(parents=True, exist_ok=True)
    app = build_install_tree(Path(dest) / "install", include_ae04=ae04,
                             ae04_breaks_contract=ae04_breaks_contract)

    if version == "v0.3.0-dev":
        _meta(root, "0.3.0", "v030-synthetic")
        _registry(root, with_ids=False)
        _project_state(root, "acme", schema="agenthub.personal/1", with_budget=False,
                       launch_budget=4)
        _quota(root, "acme", full=False)
        _n02(root, pre_n041=True, history_v2=False)
        _online_ledger(root)
        _engine_ledger(root, v1=False)
        _leader(root, full=False)
        _plan_state(root, full=False)
        _config_n02(root, ledger_rel="n02/var/n02.db", views=[], legacy=["acme"])
        _selector(root, "0.3.0-dev")
        _misc(root)
    elif version == "v0.4.0-preview":
        _meta(root, "0.4.0-preview", "v040-synthetic")
        _registry(root, with_ids=True, partial_ids=True)
        _project_state(root, "acme", schema="agenthub.personal/1", with_budget=False,
                       launch_budget=3)
        _project_state(root, "beta", schema="agenthub.personal/1", with_budget=False,
                       launch_budget=2)
        _quota(root, "acme", full=False)
        _quota(root, "beta", full=False)
        _n02(root, pre_n041=False, history_v2=False)
        _online_ledger(root)
        _engine_ledger(root, v1=True)
        _leader(root, full=False)
        _plan_state(root, full=False)
        _views(root, ["prj_0fd2eb1b7910", "prj_ea870c7865c3"])
        _config_n02(root, ledger_rel="var/n02.db", views=[], legacy=["acme", "beta"])
        _selector(root, "0.4.0-preview")
        _misc(root)
    elif version == "v0.4.1-preview":
        _meta(root, "0.4.1-preview", "v041-synthetic")
        _registry(root, with_ids=True)
        _project_state(root, "acme", schema="agenthub.personal.state/1", with_budget=True)
        _quota(root, "acme", full=True)
        _n02(root, pre_n041=False, history_v2=False)
        _online_ledger(root)
        _engine_ledger(root, v1=True)
        _leader(root, full=True)
        _plan_state(root, full=True)
        _views(root, ["prj_0fd2eb1b7910"])
        _config_n02(root, ledger_rel="var/n02.db", views=["prj_0fd2eb1b7910"], legacy=["acme"])
        _selector(root, "0.4.1-preview")
        _misc(root)
    elif version == "v0.4.2":
        _meta(root, "0.4.2", "v042-synthetic")
        _registry(root, with_ids=True)
        _project_state(root, "acme", schema="agenthub.personal.state/1", with_budget=True)
        _quota(root, "acme", full=True)
        _n02(root, pre_n041=False, history_v2=True)
        _engine_ledger(root, v1=True)
        _leader(root, full=True)
        _plan_state(root, full=True)
        _views(root, ["prj_0fd2eb1b7910"])
        _config_n02(root, ledger_rel="var/n02.db", views=["prj_0fd2eb1b7910"], legacy=["acme"])
        _selector(root, "0.4.2")
        _misc(root)
        _json(root / ".ahmig" / "data_epoch.json",
              {"schema": "agenthub.af05.data_epoch/1", "epoch": 402, "version": "v0.4.2",
               "previous": 401, "stamped_at": _iso(-1)})
        _json(root / ".ahmig" / "authorization_epoch.json",
              {"schema": "agenthub.af05.authorization_epoch/1", "migrated_at": _iso(-1),
               "migration_id": "af05-existing", "legacy_approval_count": 0,
               "legacy_approvals": [], "legacy_digest": "sha256:none",
               "policy": "LEGACY_APPROVALS_NOT_VALID_FOR_EXECUTION",
               "writes_to_approval_columns": False})
    else:
        raise ValueError("unknown fixture version: %s" % version)
    return {"version": version, "root": str(root), "app_root": str(app),
            "notes": "synthetic root; no real user data"}
