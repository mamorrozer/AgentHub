# -*- coding: utf-8 -*-
"""Execution history for the existing N02 ledger (AE04).

The N02 SQLite file stays the single task ledger.  This module adds history
*inside* that same database and never creates a second ledger, a second
approval authority or a second execution engine:

``tasks``      stays the current-state row (one per task, overwritten by the
               existing state machine exactly as before).  AE04 only adds a
               small projection of the *latest* attempt so an existing reader
               (AD03) can show the version a task actually ran under.
``attempts``   is append-only.  Every execution start (and every explicit
               repair/retry) inserts one new row carrying its own immutable
               runtime identity.  Nothing here is ever updated in place by a
               later attempt.
``approvals``  is append-only approval evidence (grant / invalidate / reject).
``attempt_artifacts`` / ``attempt_acceptance`` keep per-attempt outputs and the
               acceptance verdict, so a retry cannot overwrite the artefacts of
               the attempt that failed.
``events``     keeps being the lifecycle log.  Three additive columns
               (``attempt_id``, ``seq``, ``lifecycle``) link an event to the
               attempt that produced it and give a deterministic per-task order.

Two rules this module refuses to break:

1. **No back-fill.**  A fact that was not recorded stays ``"UNKNOWN"``.  The
   current install version is never used to guess what a historical attempt ran
   under (that was the whole AD03/AA02-06 complaint).
2. **No new authority.**  Recording is a side effect of the transitions the
   existing state machine already performs.  This module never decides whether
   a task may start, be approved, be replayed or be closed.

Redaction: every free-form string is passed through :func:`redact` before it is
stored.  Only digests, enums, basenames-free identities and timestamps reach the
ledger.  Absolute filesystem paths are never written; an install is identified
by a non-reversible ``install_id`` digest instead.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

LEDGER_SCHEMA_VERSION = 2
BASE_LEDGER_SCHEMA = "agenthub.n02.ledger/1"
HISTORY_SCHEMA = "agenthub.n02.execution-history/1"

UNKNOWN = "UNKNOWN"

ENVIRONMENT_CLASSES = ("LOCAL", "VM", "CONTAINER", "CI", "REMOTE_WORKER", UNKNOWN)
ENVIRONMENT_SOURCES = ("DECLARED", "INFERRED_PLATFORM", "INFERRED_CONTAINER",
                       "INFERRED_CI", UNKNOWN)

ATTEMPT_KINDS = ("EXECUTION", "REPAIR")
ATTEMPT_STATES = ("OPEN", "SETTLED")
ATTEMPT_OUTCOMES = ("RUNNING", "SUCCEEDED", "FAILED", "UNCERTAIN", "STOPPED",
                    "ABANDONED", UNKNOWN)
IDENTITY_SOURCES = ("RECORDED", "RECONSTRUCTED", UNKNOWN)

APPROVAL_DECISIONS = ("GRANTED", "REJECTED", "INVALIDATED")
ACCEPTANCE_VERDICTS = ("PASS", "FAIL", "UNKNOWN")

# Lifecycle vocabulary.  The left column is the *existing* N02 event action; the
# right column is the stable name AE03 queries.  Nothing here renames an event
# that is already being written -- the mapping is applied when reading.
LIFECYCLE_BY_ACTION = {
    "receive_draft": "TASK_CREATED",
    "duplicate_draft": "DUPLICATE_SUPPRESSED",
    "approve": "APPROVAL_GRANTED",
    "approval_refused": "APPROVAL_REFUSED",
    "approval_invalidated": "APPROVAL_INVALIDATED",
    "reject": "TASK_REJECTED",
    "execute_start": "EXECUTION_STARTED",
    "plan_attached": "PLAN_ATTACHED",
    "execute_finish": "EXECUTION_FINISHED",
    "execution_uncertain": "EXECUTION_UNCERTAIN",
    "attempt_stopped": "EXECUTION_STOPPED",
    "repair_start": "RETRY_STARTED",
    "task_cancelled": "TASK_CANCELLED",
    "result_published": "RESULT_PUBLISHED",
}

HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS ledger_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_migrations (
    migration_id TEXT PRIMARY KEY,
    from_version INTEGER,
    to_version INTEGER NOT NULL,
    applied_at TEXT NOT NULL,
    backup_path TEXT,
    backup_sha256 TEXT,
    tool TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    approved_by TEXT,
    approval_digest TEXT,
    expires_at TEXT,
    console TEXT,
    content_sha256 TEXT,
    file_sha256 TEXT,
    input_digest TEXT,
    policy_digest TEXT,
    project_identity TEXT,
    task_key TEXT,
    reason TEXT,
    attempt_id TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    attempt_kind TEXT NOT NULL DEFAULT 'EXECUTION',
    retry_of TEXT,
    state TEXT NOT NULL DEFAULT 'OPEN',
    outcome TEXT NOT NULL DEFAULT 'RUNNING',
    identity_source TEXT NOT NULL DEFAULT 'RECORDED',
    runtime_version TEXT NOT NULL DEFAULT 'UNKNOWN',
    build_id TEXT NOT NULL DEFAULT 'UNKNOWN',
    source_digest TEXT NOT NULL DEFAULT 'UNKNOWN',
    source_file_count INTEGER,
    adapter_id TEXT NOT NULL DEFAULT 'UNKNOWN',
    adapter_version TEXT NOT NULL DEFAULT 'UNKNOWN',
    client_version TEXT,
    environment_class TEXT NOT NULL DEFAULT 'UNKNOWN',
    environment_source TEXT NOT NULL DEFAULT 'UNKNOWN',
    environment_detail TEXT,
    execution_mode TEXT,
    route_level TEXT,
    install_id TEXT,
    identity_recorded_at TEXT NOT NULL,
    approval_id TEXT,
    approval_digest TEXT,
    input_digest TEXT,
    policy_digest TEXT,
    plan_id TEXT,
    plan_sha256 TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_ms INTEGER,
    controller_status TEXT,
    failure_code TEXT,
    failure_summary TEXT,
    stop_reason TEXT,
    artifact_count INTEGER DEFAULT 0,
    acceptance_verdict TEXT DEFAULT 'UNKNOWN',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempt_artifacts (
    attempt_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER,
    rel_path TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (attempt_id, step_id, name)
);
CREATE TABLE IF NOT EXISTS attempt_acceptance (
    attempt_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    criteria TEXT,
    checks TEXT,
    rejection TEXT,
    authority TEXT,
    source TEXT,
    decided_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_attempts_task_ordinal ON attempts(task_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_attempts_state ON attempts(state);
CREATE INDEX IF NOT EXISTS idx_attempts_plan ON attempts(plan_id);
CREATE INDEX IF NOT EXISTS idx_approvals_task ON approvals(task_id, at);
CREATE INDEX IF NOT EXISTS idx_attempt_artifacts_task ON attempt_artifacts(task_id);
"""

# Additive columns.  ``tasks`` carries only the *current* projection of the
# latest attempt; the authoritative per-attempt values live in ``attempts``.
TASK_COLUMNS = {
    "runtime_version": "TEXT",
    "build_id": "TEXT",
    "source_digest": "TEXT",
    "source_file_count": "INTEGER",
    "adapter_id": "TEXT",
    "adapter_version": "TEXT",
    "environment_class": "TEXT",
    "current_attempt_id": "TEXT",
    "attempt_count": "INTEGER DEFAULT 0",
}

EVENT_COLUMNS = {
    "attempt_id": "TEXT",
    "seq": "INTEGER",
    "lifecycle": "TEXT",
}

REQUIRED_HISTORY_TABLES = ("attempts", "approvals", "attempt_artifacts",
                           "attempt_acceptance", "ledger_meta", "ledger_migrations")

# ------------------------------------------------------------------ redaction
# Same shapes as engine/adapters/base.py:redact().  N02 must not import the
# engine (the engine directory is not on sys.path before authorization) and the
# ledger writer is the one place free text enters the database, so the pattern
# set is kept here with the identical masking vocabulary.
_KV_RE = re.compile(
    r"(?i)(?P<key>\b(?:token|passwd|password|pwd|secret|cookie|authorization|"
    r"auth[_-]?token|api[_-]?key|apikey|access[_-]?key|session[_-]?key|bearer|"
    r"credential|private[_-]?key)\b)\s*[:=]\s*(?P<val>[\"']?[^\s,;&\"'}]+[\"']?)"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")
_OBVIOUS_TOKEN_RE = re.compile(
    r"(?i)\b(?:sk|api|secret|token|gh[pousr]|xox[baprs])[-_][A-Za-z0-9_-]{16,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
)
_MASK = "[REDACTED]"


def redact(value):
    """Redact credential-looking material from str/list/dict input."""
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _KV_RE.sub(lambda m: "%s=%s" % (m.group("key"), _MASK), value)
    text = _BEARER_RE.sub("Bearer %s" % _MASK, text)
    return _OBVIOUS_TOKEN_RE.sub(_MASK, text)


def clip(value, limit=600):
    """Redacted, length-bounded free text for error/failure summaries."""
    if value is None:
        return None
    text = redact(str(value))
    return text[:limit]


# ------------------------------------------------------------------ utilities
def now_utc():
    return datetime.now(timezone.utc)


def iso(moment=None):
    return (moment or now_utc()).astimezone(timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def parse_iso(text):
    if not text:
        return None
    try:
        value = str(text).replace("Z", "+00:00")
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment
    except (TypeError, ValueError):
        return None


def duration_ms(started_at, ended_at):
    left, right = parse_iso(started_at), parse_iso(ended_at)
    if left is None or right is None:
        return None
    return int(max(0.0, (right - left).total_seconds()) * 1000)


def digest_text(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def install_id(root) -> str:
    """Non-reversible identity of one installation; never the path itself."""
    try:
        key = os.path.normcase(os.path.abspath(str(root)))
    except (OSError, ValueError):
        return UNKNOWN
    return "install-" + digest_text(key)[:16]


def app_root() -> Path:
    """The program tree that owns this module (``<root>/src/n02/history.py``)."""
    return Path(__file__).resolve().parents[2]


def _tree_constant(rel_file: str, name: str, root=None):
    """Read a constant from either the src/ product layout or the legacy layout."""
    return (read_constant("src/" + rel_file, name, root=root)
            or read_constant(rel_file, name, root=root))


def read_constant(rel_file: str, name: str, root=None):
    """Read a module-level string constant without importing the module."""
    path = Path(root or app_root()) / rel_file
    if not path.is_file():
        return None
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == name:
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return value.value
    return None


def read_manifest(root=None) -> dict:
    """VERSION.json of the owning tree, or an empty dict when unavailable."""
    path = Path(root or app_root()) / "VERSION.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# --------------------------------------------------------------- environment
def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _container_marker():
    for path in ("/.dockerenv", "/run/.containerenv", "/.containerenv"):
        if os.path.exists(path):
            return path
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        return "kubernetes"
    try:
        cgroup = Path("/proc/1/cgroup")
        if cgroup.is_file():
            text = cgroup.read_text(encoding="utf-8", errors="replace").lower()
            for token in ("docker", "kubepods", "containerd", "lxc"):
                if token in text:
                    return "cgroup:%s" % token
    except OSError:
        pass
    return None


def resolve_environment_class() -> dict:
    """Classify where this execution runs, honestly and without probing hardware.

    A declaration always wins.  Otherwise only markers that are actually present
    are used; a physical desktop that merely *might* be a VM is reported as
    ``LOCAL`` with source ``INFERRED_PLATFORM`` (never guessed as ``VM``).
    """
    declared = str(os.environ.get("AGENTHUB_ENVIRONMENT_CLASS") or "").strip().upper()
    if declared in ENVIRONMENT_CLASSES and declared != UNKNOWN:
        return {"class": declared, "source": "DECLARED",
                "detail": "AGENTHUB_ENVIRONMENT_CLASS=%s" % declared}
    marker = _container_marker()
    if marker:
        return {"class": "CONTAINER", "source": "INFERRED_CONTAINER",
                "detail": "container marker %s" % marker}
    if _truthy(os.environ.get("CI")) or _truthy(os.environ.get("GITHUB_ACTIONS")):
        return {"class": "CI", "source": "INFERRED_CI", "detail": "CI environment variable"}
    if sys.platform.startswith(("win", "linux", "darwin")):
        return {"class": "LOCAL", "source": "INFERRED_PLATFORM",
                "detail": "%s %s" % (platform.system() or sys.platform,
                                     platform.machine() or "unknown")}
    return {"class": UNKNOWN, "source": UNKNOWN, "detail": "platform not classifiable"}


# ------------------------------------------------------------------- identity
def resolve_adapter_identity(task: dict | None) -> dict:
    """Adapter facts for the execution path the task declares.

    These are read from the shipped constants of the tree that will execute the
    task, not from any live process, so the value is reproducible and cannot
    drift with the currently installed version.
    """
    mode = str((task or {}).get("mode") or "L0").upper()
    if mode == "WORKFLOW":
        return {
            "adapter_id": "n04-workflow-runner",
            "adapter_version": _tree_constant("n04_workflows/__init__.py", "__version__")
            or UNKNOWN,
            "client_version": None,
            "route_level": "WORKFLOW",
        }
    return {
        "adapter_id": _tree_constant("engine/router.py", "L0_ADAPTER")
        or "local-deterministic",
        "adapter_version": _tree_constant("engine/agenthub.py", "VERSION") or UNKNOWN,
        "client_version": None,
        "route_level": "L0",
    }


def capture_identity(task: dict | None = None, *, environment=None,
                     adapter=None, root=None) -> dict:
    """Snapshot the runtime identity of one attempt.

    Anything that cannot be read is ``"UNKNOWN"`` -- never the version of the
    process that happens to be reading the ledger later.
    """
    manifest = read_manifest(root)
    env = environment or resolve_environment_class()
    adapt = adapter or resolve_adapter_identity(task)
    digest = manifest.get("source_digest")
    file_count = manifest.get("source_file_count")
    return {
        "runtime_version": str(manifest.get("version") or UNKNOWN),
        "build_id": str(manifest.get("build_id") or UNKNOWN),
        "source_digest": str(digest) if digest else UNKNOWN,
        "source_file_count": int(file_count) if isinstance(file_count, int) else None,
        "adapter_id": str(adapt.get("adapter_id") or UNKNOWN),
        "adapter_version": str(adapt.get("adapter_version") or UNKNOWN),
        "client_version": adapt.get("client_version"),
        "route_level": adapt.get("route_level"),
        "environment_class": str(env.get("class") or UNKNOWN),
        "environment_source": str(env.get("source") or UNKNOWN),
        "environment_detail": clip(env.get("detail"), 200),
        "install_id": install_id(app_root() if root is None else root),
        "identity_recorded_at": iso(),
        "identity_source": "RECORDED",
    }


def new_attempt_id(task_id: str, ordinal: int, started_at: str) -> str:
    return "att-%03d-%s" % (int(ordinal), digest_text(
        "%s|%s|%s" % (task_id, int(ordinal), started_at))[:12])


# ------------------------------------------------------- outcome classification
def outcome_for_controller_status(state: str, controller_status: str | None) -> dict:
    """Map an existing terminal transition onto the attempt outcome vocabulary.

    This is a *reading* of facts the state machine already produced.  The task
    state itself is untouched: an operator stop still closes the task as
    UNCERTAIN, and the history records that the attempt was ``STOPPED`` rather
    than pretending it failed on its own.
    """
    status = str(controller_status or "").upper()
    if state == "SUCCEEDED":
        return {"outcome": "SUCCEEDED", "stop_reason": None}
    if state == "FAILED":
        return {"outcome": "FAILED", "stop_reason": None}
    if state == "UNCERTAIN":
        if "RECONCILE" in status or "LOCAL_STOP" in status or status == "STOPPED":
            return {"outcome": "STOPPED", "stop_reason": "LOCAL_RECONCILE"}
        if "TIMEOUT" in status:
            return {"outcome": "STOPPED", "stop_reason": "TIMEOUT"}
        return {"outcome": "UNCERTAIN", "stop_reason": None}
    return {"outcome": UNKNOWN, "stop_reason": None}


# ------------------------------------------------------------ schema inspection
def table_present(conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone()
    return bool(row)


def task_table_present(conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()
    return bool(row)


def columns_of(conn, table: str) -> list:
    try:
        return [str(row[1]) for row in conn.execute("PRAGMA table_info(%s)" % table)]
    except sqlite3.Error:
        return []


def schema_version(conn) -> int:
    try:
        value = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _run_ddl(conn, script: str) -> None:
    """Execute idempotent DDL statement by statement.

    ``executescript`` would implicitly COMMIT the caller's transaction, which
    would break the "one transaction" promise of the migration.  Individual
    ``execute`` calls keep the caller's BEGIN IMMEDIATE intact.
    """
    for chunk in script.split(";"):
        statement = chunk.strip()
        if not statement:
            continue
        conn.execute(statement)


def ensure_schema(conn, *, from_version=None) -> dict:
    """Create the additive history schema.  Idempotent and additive only."""
    _run_ddl(conn, HISTORY_DDL)
    added = []
    for table, columns in (("tasks", TASK_COLUMNS), ("events", EVENT_COLUMNS)):
        present = set(columns_of(conn, table))
        for name, ddl in columns.items():
            if name not in present:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))
                added.append("%s.%s" % (table, name))
    stamp = iso()
    # The events index is created only after the additive columns exist, so it
    # never references a missing column on a legacy file.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_task_seq ON events(task_id, seq)")
    conn.execute(
        "INSERT OR REPLACE INTO ledger_meta(key, value, updated_at) VALUES (?,?,?)",
        ("schema_version", str(LEDGER_SCHEMA_VERSION), stamp))
    conn.execute(
        "INSERT OR REPLACE INTO ledger_meta(key, value, updated_at) VALUES (?,?,?)",
        ("history_schema", HISTORY_SCHEMA, stamp))
    conn.execute("PRAGMA user_version=%d" % LEDGER_SCHEMA_VERSION)
    return {"schema_version": LEDGER_SCHEMA_VERSION, "columns_added": added}


# ------------------------------------------------------------------- writers
def _open_attempt(conn, task_id: str):
    if not table_present(conn):
        return None
    row = conn.execute(
        "SELECT * FROM attempts WHERE task_id=? AND state='OPEN' "
        "ORDER BY ordinal DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def current_attempt(conn, task_id: str):
    """Latest attempt for a task (open or settled), or None."""
    if not table_present(conn):
        return None
    row = conn.execute(
        "SELECT * FROM attempts WHERE task_id=? ORDER BY ordinal DESC LIMIT 1",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def begin_attempt(conn, task: dict, *, moment: str | None = None,
                  attempt_kind: str = "EXECUTION", approval_id: str | None = None,
                  identity: dict | None = None) -> dict:
    """Insert one immutable attempt row.  Caller owns the transaction."""
    task_id = task["task_id"]
    ordinal = int(conn.execute(
        "SELECT COALESCE(MAX(ordinal),0) FROM attempts WHERE task_id=?", (task_id,)
    ).fetchone()[0] or 0) + 1
    started = moment or iso()
    attempt_id = new_attempt_id(task_id, ordinal, started)
    previous = current_attempt(conn, task_id)
    retry_of = previous["attempt_id"] if previous else None
    facts = identity or capture_identity(task)
    row = {
        "attempt_id": attempt_id,
        "task_id": task_id,
        "ordinal": ordinal,
        "attempt_kind": attempt_kind if attempt_kind in ATTEMPT_KINDS else "EXECUTION",
        "retry_of": retry_of,
        "state": "OPEN",
        "outcome": "RUNNING",
        "identity_source": facts.get("identity_source") or "RECORDED",
        "runtime_version": facts.get("runtime_version") or UNKNOWN,
        "build_id": facts.get("build_id") or UNKNOWN,
        "source_digest": facts.get("source_digest") or UNKNOWN,
        "source_file_count": facts.get("source_file_count"),
        "adapter_id": facts.get("adapter_id") or UNKNOWN,
        "adapter_version": facts.get("adapter_version") or UNKNOWN,
        "client_version": facts.get("client_version"),
        "environment_class": facts.get("environment_class") or UNKNOWN,
        "environment_source": facts.get("environment_source") or UNKNOWN,
        "environment_detail": facts.get("environment_detail"),
        "execution_mode": "%s/%s" % (task.get("mode") or "L0",
                                    task.get("template") or "L0_deterministic"),
        "route_level": facts.get("route_level"),
        "install_id": facts.get("install_id") or UNKNOWN,
        "identity_recorded_at": facts.get("identity_recorded_at") or started,
        "approval_id": approval_id,
        "approval_digest": task.get("approval_digest"),
        "input_digest": task.get("input_digest"),
        "policy_digest": task.get("policy_digest"),
        "plan_id": None,
        "plan_sha256": None,
        "started_at": started,
        "ended_at": None,
        "duration_ms": None,
        "controller_status": None,
        "failure_code": None,
        "failure_summary": None,
        "stop_reason": None,
        "artifact_count": 0,
        "acceptance_verdict": UNKNOWN,
        "created_at": started,
        "updated_at": started,
    }
    columns = list(row.keys())
    conn.execute(
        "INSERT INTO attempts(%s) VALUES (%s)"
        % (",".join(columns), ",".join("?" for _ in columns)),
        [row[key] for key in columns])
    conn.execute(
        "UPDATE tasks SET current_attempt_id=?, attempt_count=?, runtime_version=?, "
        "build_id=?, source_digest=?, source_file_count=?, adapter_id=?, "
        "adapter_version=?, environment_class=? WHERE task_id=?",
        (attempt_id, ordinal, row["runtime_version"], row["build_id"],
         row["source_digest"], row["source_file_count"], row["adapter_id"],
         row["adapter_version"], row["environment_class"], task_id))
    return row


def attach_plan(conn, task_id: str, *, plan_id: str, plan_sha256: str) -> None:
    if not table_present(conn):
        return
    attempt = _open_attempt(conn, task_id) or current_attempt(conn, task_id)
    if attempt is None:
        return
    conn.execute(
        "UPDATE attempts SET plan_id=?, plan_sha256=?, updated_at=? WHERE attempt_id=?",
        (plan_id, plan_sha256, iso(), attempt["attempt_id"]))


def add_attempt_artifact(conn, task_id: str, *, name: str, step_id: str, sha256: str,
                         size, rel_path: str) -> None:
    if not table_present(conn):
        return
    attempt = _open_attempt(conn, task_id)
    if attempt is None:
        # A terminal attempt already exists: keep its own artefact record rather
        # than attaching a late artefact to a settled attempt.
        return
    conn.execute(
        "INSERT OR REPLACE INTO attempt_artifacts"
        "(attempt_id, task_id, step_id, name, sha256, size, rel_path, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (attempt["attempt_id"], task_id, step_id, name, sha256, size, rel_path, iso()))
    count = conn.execute(
        "SELECT COUNT(*) FROM attempt_artifacts WHERE attempt_id=?",
        (attempt["attempt_id"],)).fetchone()[0]
    conn.execute("UPDATE attempts SET artifact_count=?, updated_at=? WHERE attempt_id=?",
                 (int(count), iso(), attempt["attempt_id"]))


def settle_attempt(conn, task_id: str, *, outcome: str, controller_status=None,
                   failure_code=None, failure_summary=None, stop_reason=None,
                   acceptance: dict | None = None, moment: str | None = None) -> dict:
    """Settle the open attempt.  Never rewrites a prior settled attempt."""
    if not table_present(conn):
        return {"attempt_id": None, "settled": False, "reason": "HISTORY_NOT_ENABLED"}
    ended = moment or iso()
    attempt = _open_attempt(conn, task_id)
    if attempt is None:
        # Only a task whose start was never recorded at all is reconstructed.
        # An already settled attempt must never be reopened or rewritten.
        existing = int(conn.execute(
            "SELECT COUNT(*) FROM attempts WHERE task_id=?", (task_id,)
        ).fetchone()[0] or 0)
        if existing:
            return {"attempt_id": None, "settled": False, "reason": "NO_OPEN_ATTEMPT"}
        attempt = _reconstruct_attempt(conn, task_id, ended)
        if attempt is None:
            return {"attempt_id": None, "settled": False, "reason": "NO_TASK_ROW"}
    elapsed = duration_ms(attempt.get("started_at"), ended)
    verdict = (acceptance or {}).get("verdict") or UNKNOWN
    conn.execute(
        "UPDATE attempts SET state='SETTLED', outcome=?, ended_at=?, duration_ms=?, "
        "controller_status=?, failure_code=?, failure_summary=?, stop_reason=?, "
        "acceptance_verdict=?, updated_at=? WHERE attempt_id=? AND state='OPEN'",
        (outcome if outcome in ATTEMPT_OUTCOMES else UNKNOWN, ended, elapsed,
         clip(controller_status, 120), clip(failure_code, 120),
         clip(failure_summary, 600), clip(stop_reason, 120),
         verdict if verdict in ACCEPTANCE_VERDICTS else UNKNOWN, ended,
         attempt["attempt_id"]))
    if acceptance:
        conn.execute(
            "INSERT OR REPLACE INTO attempt_acceptance"
            "(attempt_id, task_id, verdict, criteria, checks, rejection, authority, "
            "source, decided_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (attempt["attempt_id"], task_id, verdict,
             _json(acceptance.get("criteria")), _json(acceptance.get("checks")),
             _json(acceptance.get("rejection")),
             clip(acceptance.get("authority"), 120),
             clip(acceptance.get("source"), 120), ended))
    return {"attempt_id": attempt["attempt_id"], "settled": True, "outcome": outcome}


def _reconstruct_attempt(conn, task_id: str, moment: str):
    """Label a terminal transition whose start was never recorded.

    This happens only for a task that was already RUNNING when the history
    schema was introduced.  The row is explicitly marked ``RECONSTRUCTED`` and
    every identity field stays ``UNKNOWN``: the fact that the start was not
    recorded is preserved instead of invented.
    """
    row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        return None
    task = dict(row)
    ordinal = int(conn.execute(
        "SELECT COALESCE(MAX(ordinal),0) FROM attempts WHERE task_id=?", (task_id,)
    ).fetchone()[0] or 0) + 1
    attempt_id = new_attempt_id(task_id, ordinal, moment)
    started = task.get("execution_started_at") or UNKNOWN
    conn.execute(
        "INSERT INTO attempts(attempt_id, task_id, ordinal, attempt_kind, state, outcome, "
        "identity_source, runtime_version, build_id, source_digest, adapter_id, "
        "adapter_version, environment_class, environment_source, identity_recorded_at, "
        "started_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (attempt_id, task_id, ordinal, "EXECUTION", "OPEN", "RUNNING", "RECONSTRUCTED",
         UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN,
         moment, started, moment, moment))
    return {"attempt_id": attempt_id, "started_at": started}


def record_approval(conn, task: dict, *, decision: str, approved_by=None, digest=None,
                    expires_at=None, console=None, reason=None,
                    attempt_id=None) -> dict:
    if not table_present(conn):
        return {"approval_id": None, "recorded": False}
    stamp = iso()
    approval_id = "apr-%s-%s" % (decision[:3].lower(), digest_text(
        "%s|%s|%s|%s" % (task.get("task_id"), decision, digest, stamp))[:12])
    conn.execute(
        "INSERT INTO approvals(approval_id, task_id, decision, approved_by, "
        "approval_digest, expires_at, console, content_sha256, file_sha256, input_digest, "
        "policy_digest, project_identity, task_key, reason, attempt_id, at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (approval_id, task.get("task_id"), decision,
         clip(approved_by, 120), digest, expires_at, clip(console, 200),
         task.get("content_sha256"), task.get("file_sha256"),
         task.get("input_digest"), task.get("policy_digest"),
         task.get("project_identity"), task.get("task_key"),
         clip(reason, 300), attempt_id, stamp))
    return {"approval_id": approval_id, "recorded": True}


def latest_approval(conn, task_id: str):
    if not table_present(conn):
        return None
    row = conn.execute(
        "SELECT * FROM approvals WHERE task_id=? AND decision='GRANTED' "
        "ORDER BY at DESC, approval_id DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _json(value):
    if value is None:
        return None
    return json.dumps(redact(value), ensure_ascii=False, sort_keys=True, default=str)


# -------------------------------------------------------------------- readers
def history_tables(conn) -> dict:
    names = [str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {
        "history_available": table_present(conn) and task_table_present(conn),
        "schema_version": schema_version(conn),
        "required_tables": {name: name in names for name in REQUIRED_HISTORY_TABLES},
    }
