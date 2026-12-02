"""Leader-owned, single-use process-start authority for plan dispatches."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager

from sqlite_init import connect as sqlite_connect
from sqlite_init import initialize_database


def leader_database_path(root, configured=None):
    """One shared default, with an environment override for split roots."""
    env_path = os.environ.get("AGENTHUB_LEADER_DB")
    if configured and env_path and os.path.abspath(configured) != os.path.abspath(env_path):
        raise DispatchAuthorityError("leader_db conflicts with AGENTHUB_LEADER_DB")
    return os.path.abspath(configured or env_path or os.path.join(root, "leader.sqlite3"))


class DispatchAuthorityError(ValueError):
    """The exact plan-step-attempt has no live single-use launch right."""


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dispatch_rights (
    plan_id TEXT NOT NULL, step_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
    run_id TEXT NOT NULL, plan_db TEXT NOT NULL, ledger_db TEXT NOT NULL,
    plan_record_sha256 TEXT NOT NULL, ledger_record_sha256 TEXT NOT NULL,
    state TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    consumed_at TEXT, PRIMARY KEY(plan_id, step_id, attempt_id),
    UNIQUE(run_id)
);
CREATE TABLE IF NOT EXISTS dispatch_authority_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL, step_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
    run_id TEXT NOT NULL, event TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS canonical_plan_stores (
    plan_id TEXT PRIMARY KEY, plan_db TEXT NOT NULL, ledger_db TEXT NOT NULL,
    evidence_root TEXT NOT NULL, registered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TRIGGER IF NOT EXISTS dispatch_authority_events_no_update
    BEFORE UPDATE ON dispatch_authority_events BEGIN
        SELECT RAISE(ABORT, 'dispatch authority events are append-only');
    END;
CREATE TRIGGER IF NOT EXISTS dispatch_authority_events_no_delete
    BEFORE DELETE ON dispatch_authority_events BEGIN
        SELECT RAISE(ABORT, 'dispatch authority events are append-only');
    END;
CREATE TRIGGER IF NOT EXISTS dispatch_rights_identity_immutable
    BEFORE UPDATE OF plan_id,step_id,attempt_id,run_id,plan_db,ledger_db,
                     plan_record_sha256,ledger_record_sha256
    ON dispatch_rights BEGIN
        SELECT RAISE(ABORT, 'dispatch authority identity is immutable');
    END;
CREATE TRIGGER IF NOT EXISTS dispatch_rights_no_delete
    BEFORE DELETE ON dispatch_rights BEGIN
        SELECT RAISE(ABORT, 'dispatch rights records cannot be deleted');
    END;
CREATE TRIGGER IF NOT EXISTS canonical_plan_stores_no_update
    BEFORE UPDATE ON canonical_plan_stores BEGIN
        SELECT RAISE(ABORT, 'canonical plan stores are immutable');
    END;
CREATE TRIGGER IF NOT EXISTS canonical_plan_stores_no_delete
    BEFORE DELETE ON canonical_plan_stores BEGIN
        SELECT RAISE(ABORT, 'canonical plan stores cannot be deleted');
    END;
"""


def _migrate_dispatch_schema(conn):
    """Idempotent column additions for older leader databases."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(dispatch_authority_events)")}
    for name in ("actor", "reason", "result"):
        if name not in columns:
            conn.execute("ALTER TABLE dispatch_authority_events ADD COLUMN %s "
                         "TEXT NOT NULL DEFAULT ''" % name)


class DispatchAuthority:
    __slots__ = ("_database", "_sealed")

    def __setattr__(self, name, value):
        if getattr(self, "_sealed", False):
            raise AttributeError("DispatchAuthority capabilities are immutable")
        object.__setattr__(self, name, value)

    def __init__(self, database):
        self._database = os.path.abspath(database)
        os.makedirs(os.path.dirname(self.database), exist_ok=True)
        # One shared initializer with a real timeout, PRAGMA busy_timeout,
        # transactional DDL and bounded retry for transient SQLITE_BUSY/LOCKED
        # and the Windows sharing race that surfaces as "readonly database".
        initialize_database(self.database, _SCHEMA_SQL, _migrate_dispatch_schema,
                            user_version=1, connection_factory=self._connect)
        self._sealed = True

    @property
    def database(self):
        return self._database

    def register_stores(self, plan_id, plan_db, ledger_db, evidence_root):
        paths = tuple(os.path.realpath(os.path.abspath(p))
                      for p in (plan_db, ledger_db, evidence_root))
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise DispatchAuthorityError("plan_id is required for canonical store registration")
        if not os.path.isfile(paths[0]) or not os.path.isfile(paths[1]) or not os.path.isdir(paths[2]):
            raise DispatchAuthorityError("canonical plan/ledger databases and evidence root must exist")
        try:
            plan = sqlite_connect(paths[0], read_only=True)
            try:
                if plan.execute("SELECT 1 FROM plans WHERE plan_id=?", (plan_id,)).fetchone() is None:
                    raise DispatchAuthorityError("PlanStore has no registered plan")
            finally:
                plan.close()
            ledger = sqlite_connect(paths[1], read_only=True)
            try:
                if not ledger.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
                    raise DispatchAuthorityError("canonical ledger has no runs table")
            finally:
                ledger.close()
        except sqlite3.Error as exc:
            raise DispatchAuthorityError("canonical stores cannot be verified") from exc
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM canonical_plan_stores WHERE plan_id=?",
                                    (plan_id,)).fetchone()
            if existing:
                if tuple(existing[k] for k in ("plan_db", "ledger_db", "evidence_root")) != paths:
                    conn.rollback()
                    raise DispatchAuthorityError("canonical store binding is immutable")
                conn.commit()
                return dict(existing)
            conn.execute("INSERT INTO canonical_plan_stores(plan_id,plan_db,ledger_db,evidence_root) "
                         "VALUES(?,?,?,?)", (plan_id, *paths))
            conn.commit()
            return {"plan_id": plan_id, "plan_db": paths[0],
                    "ledger_db": paths[1], "evidence_root": paths[2]}

    def resolve_stores(self, plan_id):
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM canonical_plan_stores WHERE plan_id=?",
                               (plan_id,)).fetchone()
        if row is None:
            raise DispatchAuthorityError("no canonical stores registered for plan")
        return dict(row)

    @contextmanager
    def _connect(self):
        conn = sqlite_connect(self.database, timeout=30)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _digest(row):
        raw = json.dumps(dict(row), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def _actual(cls, plan_db, ledger_db, plan_id, step_id, attempt_id, run_id):
        try:
            plan = sqlite_connect(plan_db, read_only=True)
            try:
                p = plan.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
                s = plan.execute("SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                                 (plan_id, step_id)).fetchone()
            finally:
                plan.close()
            ledger = sqlite_connect(ledger_db, read_only=True)
            try:
                r = ledger.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            finally:
                ledger.close()
        except (OSError, sqlite3.Error) as exc:
            raise DispatchAuthorityError("authoritative PlanStore/ledger state is unavailable") from exc
        if p is None or s is None or r is None:
            raise DispatchAuthorityError("authoritative plan, step, or run record is missing")
        step, run = dict(s), dict(r)
        if (step.get("status") != "RUNNING" or step.get("attempt_id") != attempt_id
                or step.get("launch_run_id") != run_id or step.get("launch_phase") != "INTENT"):
            raise DispatchAuthorityError("PlanStore does not contain the exact active launch tuple")
        plan_task_id = step.get("task_id")
        if plan_task_id is None:
            try:
                contract = json.loads(step.get("contract_json") or "{}")
            except (TypeError, ValueError) as exc:
                raise DispatchAuthorityError("PlanStore step contract is invalid") from exc
            plan_task_id = contract.get("task_id") if isinstance(contract, dict) else None
        if (plan_task_id != run.get("task_id")
                or run.get("state") != "STARTED" or run.get("run_id") != run_id):
            raise DispatchAuthorityError("ledger does not contain the exact started run")
        return cls._digest(p), cls._digest(s), cls._digest(r)

    def prepare(self, *, plan_id, step_id, attempt_id, run_id, actor, reason):
        values = (plan_id, step_id, attempt_id, run_id, actor, reason)
        if any(not isinstance(v, str) or not v.strip() for v in values):
            raise DispatchAuthorityError("tuple, actor, and reason are required")
        actor, reason = actor.strip(), reason.strip()
        stores = self.resolve_stores(plan_id)
        plan_db, ledger_db = stores["plan_db"], stores["ledger_db"]
        plan_hash, step_hash, ledger_hash = self._actual(
            plan_db, ledger_db, plan_id, step_id, attempt_id, run_id)
        # The plan digest covers the declared plan contract; the step digest
        # covers the live attempt and launch intent. Both remain distinct.
        plan_record_hash = hashlib.sha256((plan_hash + step_hash).encode("ascii")).hexdigest()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute("""SELECT * FROM dispatch_rights
                    WHERE plan_id=? AND step_id=? AND attempt_id=?""",
                    (plan_id, step_id, attempt_id)).fetchone()
                if existing:
                    if (existing["run_id"] != run_id or existing["plan_db"] != plan_db
                            or existing["ledger_db"] != ledger_db
                            or existing["plan_record_sha256"] != plan_record_hash
                            or existing["ledger_record_sha256"] != ledger_hash
                            or existing["state"] != "PREPARED"):
                        raise DispatchAuthorityError("launch tuple is bound or already consumed")
                    self._event(conn, plan_id, step_id, attempt_id, run_id,
                                "PREPARED_RECOVERED", actor, reason, "PREPARED",
                                {"plan_record_sha256": plan_record_hash,
                                 "ledger_record_sha256": ledger_hash})
                    conn.commit()
                    return {"plan_id": plan_id, "step_id": step_id,
                            "attempt_id": attempt_id, "run_id": run_id,
                            "state": "PREPARED", "plan_record_sha256": plan_record_hash,
                            "ledger_record_sha256": ledger_hash}
                conn.execute("""INSERT INTO dispatch_rights
                    (plan_id,step_id,attempt_id,run_id,plan_db,ledger_db,
                     plan_record_sha256,ledger_record_sha256,state)
                    VALUES(?,?,?,?,?,?,?,?, 'PREPARED')""",
                    (plan_id, step_id, attempt_id, run_id, plan_db, ledger_db,
                     plan_record_hash, ledger_hash))
                self._event(conn, plan_id, step_id, attempt_id, run_id, "RIGHT_PREPARED",
                            actor, reason, "PREPARED",
                            {"plan_record_sha256": plan_record_hash,
                             "ledger_record_sha256": ledger_hash})
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise DispatchAuthorityError("launch tuple already has an authority record") from exc
            except Exception:
                conn.rollback()
                raise
        return {"plan_id": plan_id, "step_id": step_id, "attempt_id": attempt_id,
                "run_id": run_id, "state": "PREPARED",
                "plan_record_sha256": plan_record_hash,
                "ledger_record_sha256": ledger_hash}

    def authorize(self, *, plan_id, step_id, attempt_id, run_id, actor, reason,
                  launch_task=None, client_id=None, model_id=None):
        if not isinstance(launch_task, dict) or any(
                launch_task.get(k) != v for k, v in
                (("plan_id", plan_id), ("step_id", step_id),
                 ("attempt_id", attempt_id), ("run_id", run_id))):
            raise DispatchAuthorityError("complete launch task matching the grant tuple is required")
        if (not isinstance(actor, str) or not actor.strip()
                or not isinstance(reason, str) or not reason.strip()):
            raise DispatchAuthorityError("authorization requires an actor and reason")
        actor, reason = actor.strip(), reason.strip()
        stores = self.resolve_stores(plan_id)
        plan_db, ledger_db = stores["plan_db"], stores["ledger_db"]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                right = conn.execute("""SELECT * FROM dispatch_rights
                    WHERE plan_id=? AND step_id=? AND attempt_id=?""",
                    (plan_id, step_id, attempt_id)).fetchone()
                if (right is None or right["run_id"] != run_id or right["state"] != "PREPARED"
                        or right["plan_db"] != plan_db or right["ledger_db"] != ledger_db):
                    raise DispatchAuthorityError("no unused Leader launch right for this tuple")
                plan_hash, step_hash, ledger_hash = self._actual(
                    plan_db, ledger_db, plan_id, step_id, attempt_id, run_id)
                plan_record_hash = hashlib.sha256((plan_hash + step_hash).encode("ascii")).hexdigest()
                if (plan_record_hash != right["plan_record_sha256"]
                        or ledger_hash != right["ledger_record_sha256"]):
                    raise DispatchAuthorityError("PlanStore or ledger changed after authority preparation")
                identity = self._verify_launch_identity(
                    conn, stores, launch_task, client_id=client_id, model_id=model_id)
                updated = conn.execute("""UPDATE dispatch_rights SET state='START_GRANTED',
                    consumed_at=CURRENT_TIMESTAMP WHERE plan_id=? AND step_id=? AND attempt_id=?
                    AND run_id=? AND state='PREPARED'""",
                    (plan_id, step_id, attempt_id, run_id))
                if updated.rowcount != 1:
                    raise DispatchAuthorityError("launch right was already consumed")
                self._event(conn, plan_id, step_id, attempt_id, run_id, "START_GRANTED",
                            actor, reason, "START_GRANTED",
                            {"plan_record_sha256": plan_record_hash,
                             "ledger_record_sha256": ledger_hash,
                             "launch_identity": identity})
                conn.commit()
                return {"plan_id": plan_id, "step_id": step_id, "attempt_id": attempt_id,
                        "run_id": run_id, "state": "START_GRANTED",
                        "plan_record_sha256": plan_record_hash,
                        "ledger_record_sha256": ledger_hash}
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _verify_launch_identity(conn, stores, task, *, client_id, model_id):
        """Bind argv identity to Leader + canonical ledger inside the grant transaction."""
        required = ("leader_task_id", "task_id", "plan_id", "step_id", "attempt_id",
                    "run_id", "client_id", "model_id", "prompt_sha256", "plan_sha256")
        if any(not isinstance(task.get(k), str) or not task[k].strip() for k in required):
            raise DispatchAuthorityError("real model start requires the complete authoritative identity")
        if task["client_id"] != client_id or task["model_id"] != model_id:
            raise DispatchAuthorityError("actual client/model differs from the requested launch")
        try:
            leader = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                  (task["leader_task_id"],)).fetchone()
            ledger = sqlite_connect(stores["ledger_db"], read_only=True)
            try:
                run = ledger.execute("SELECT * FROM runs WHERE run_id=?", (task["run_id"],)).fetchone()
            finally:
                ledger.close()
            plan = sqlite_connect(stores["plan_db"], read_only=True)
            try:
                step = plan.execute("SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                                    (task["plan_id"], task["step_id"])).fetchone()
            finally:
                plan.close()
            payload = json.loads(leader["payload"]) if leader else {}
            contract = json.loads(step["contract_json"]) if step else {}
        except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            raise DispatchAuthorityError("authoritative launch identity cannot be read") from exc
        if not leader or not run or not step:
            raise DispatchAuthorityError("authoritative Leader/ledger/step identity is missing")
        run = dict(run)
        if (leader["state"] != "RUNNING" or leader["client"] != client_id
                or leader["run_id"] != task["run_id"] or leader["attempt_id"] != task["attempt_id"]
                or any(payload.get(k) != task[k] for k in required)
                or run.get("adapter_id") != client_id or run.get("model_id") != model_id
                or run.get("task_id") != task["task_id"]
                or run.get("prompt_sha256") != task["prompt_sha256"]
                or run.get("plan_sha256") != task["plan_sha256"]
                or contract.get("task_id") != task["task_id"]
                or task.get("session_id") != run.get("session_id")):
            raise DispatchAuthorityError("client/model/task/session/input identity differs from authoritative records")
        return {k: task[k] for k in required} | {"session_id": task.get("session_id")}

    @staticmethod
    def _event(conn, plan_id, step_id, attempt_id, run_id, event,
               actor, reason, result, detail):
        conn.execute("""INSERT INTO dispatch_authority_events
            (plan_id,step_id,attempt_id,run_id,event,actor,reason,result,detail_json)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (plan_id, step_id, attempt_id, run_id, event, actor, reason, result,
             json.dumps(detail, sort_keys=True, separators=(",", ":"))))


def authorize_process_start(authority, task, *, client_id, model_id=None):
    """Consume a real DispatchAuthority capability; never trust task callbacks."""
    if type(authority) is not DispatchAuthority:
        raise DispatchAuthorityError("a concrete Leader DispatchAuthority capability is required")
    required = ("plan_id", "step_id", "attempt_id", "run_id")
    if any(not isinstance(task.get(key), str) or not task[key].strip() for key in required):
        raise DispatchAuthorityError("process start requires the full plan/step/attempt/run tuple")
    if not isinstance(client_id, str) or not client_id.strip():
        raise DispatchAuthorityError("process start requires a client identity")
    if not isinstance(model_id, str) or not model_id.strip():
        raise DispatchAuthorityError("process start requires the actual argv model identity")
    configured_db = leader_database_path(os.path.dirname(authority.database), authority.database)
    if os.path.realpath(configured_db) != os.path.realpath(authority.database):
        raise DispatchAuthorityError("authority capability does not use the shared Leader database")
    return DispatchAuthority.authorize(
        authority,
        plan_id=task["plan_id"], step_id=task["step_id"],
        attempt_id=task["attempt_id"], run_id=task["run_id"],
        actor="scheduler:%s" % client_id,
        reason="authorize the exact plan step at the process boundary",
        launch_task=task, client_id=client_id, model_id=model_id,
    )
