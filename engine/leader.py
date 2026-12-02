#!/usr/bin/env python3
"""AgentHub Leader CLI with a durable, opt-in local dispatch ledger."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sqlite3
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path

from acceptance_auth import AcceptanceAuthority, AcceptanceRequest
from adapters.base import redact
from adapters.client_integration import BLOCKED, MANUAL_REQUIRED, UNSUPPORTED, registry
from adapters.unified import UnifiedAdapter
from dispatch_authority import DispatchAuthority, leader_database_path
from review_credential import (
    CREDENTIAL_SCHEMA,
    CredentialError,
    issue_credential,
    load_signing_key,
)

TASK_ID = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,63}\Z")
LINK_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")

_PLAN_TO_LEADER = {
    "PENDING": {"QUEUED"},
    "RUNNING": {"RUNNING"},
    "COMPLETED": {"RESULT_READY"},
    "COMPLETED_REVIEW_REQUIRED": {"RESULT_READY"},
    "ACCEPTED": {"ACCEPTED"},
    "FAILED": {"REJECTED", "BLOCKED"},
    "BLOCKED": {"BLOCKED", "BLOCKED_QUOTA", "MANUAL_REQUIRED"},
    "BLOCKED_BY_DEPENDENCY": {"BLOCKED"},
    "UNCERTAIN": {"UNCERTAIN"},
}


@contextmanager
def supervisor_lock(run_dir):
    # Closing the descriptor releases the lock after normal exit or a crash.
    with (run_dir / "supervisor.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Leader:
    def __init__(self, state_dir, adapters, *, database=None):
        self.root = Path(state_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.adapters = adapters
        self.unified_adapters = {name: UnifiedAdapter(adapter)
                                 for name, adapter in adapters.items()}
        self.database = Path(leader_database_path(self.root, database))
        self.dispatch_authority = DispatchAuthority(self.database)
        for adapter in self.adapters.values():
            binder = getattr(adapter, "_bind_dispatch_authority", None)
            if callable(binder):
                binder(self.dispatch_authority)
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY, client TEXT NOT NULL, payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'QUEUED', run_id TEXT UNIQUE, attempt_id TEXT, result TEXT,
                budget TEXT NOT NULL DEFAULT 'NOT_RESERVED', review_note TEXT,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "attempt_id" not in task_columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN attempt_id TEXT")
            conn.execute("""CREATE TABLE IF NOT EXISTS plan_links (
                link_id TEXT PRIMARY KEY, leader_task_id TEXT NOT NULL,
                plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
                run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                client_id TEXT NOT NULL, session_id TEXT,
                actor TEXT NOT NULL, reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(leader_task_id, plan_id, step_id, attempt_id)
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS plan_link_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, link_id TEXT,
                leader_task_id TEXT NOT NULL, event TEXT NOT NULL,
                actor TEXT NOT NULL, reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL, detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_task_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                event TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL, detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS plan_links_immutable_update
                BEFORE UPDATE ON plan_links BEGIN
                    SELECT RAISE(ABORT, 'plan links are immutable');
                END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS plan_links_immutable_delete
                BEFORE DELETE ON plan_links BEGIN
                    SELECT RAISE(ABORT, 'plan links are immutable');
                END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS plan_link_events_immutable_update
                BEFORE UPDATE ON plan_link_events BEGIN
                    SELECT RAISE(ABORT, 'plan link events are append-only');
                END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS plan_link_events_immutable_delete
                BEFORE DELETE ON plan_link_events BEGIN
                    SELECT RAISE(ABORT, 'plan link events are append-only');
                END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS leader_task_events_immutable_update
                BEFORE UPDATE ON leader_task_events BEGIN
                    SELECT RAISE(ABORT, 'leader task events are append-only');
                END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS leader_task_events_immutable_delete
                BEFORE DELETE ON leader_task_events BEGIN
                    SELECT RAISE(ABORT, 'leader task events are append-only');
                END""")
            # P0-3: persistent, idempotent observation consumer state.  It
            # lives in the Leader DB, separate from the plan-state outbox.
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_observation_consumed (
                observation_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,
                outbox_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
                plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
                consumer_id TEXT NOT NULL, ack_id TEXT NOT NULL,
                state TEXT NOT NULL, consumed_at_ms INTEGER NOT NULL,
                ack_json TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_observation_acks (
                observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL,
                acknowledged_at_ms INTEGER NOT NULL)""")

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.database, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _fetch(conn, task_id):
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown task {task_id}")
        return dict(row)

    @staticmethod
    def _view(row):
        row["result"] = json.loads(row["result"]) if row["result"] else None
        row["payload"] = json.loads(row["payload"])
        return row

    def status(self, task_id):
        with self._connect() as conn:
            return self._view(self._fetch(conn, task_id))

    @staticmethod
    def _validate_link_evidence(evidence):
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("coordination event requires at least one evidence reference")
        normalized = []
        for item in evidence:
            if (not isinstance(item, dict) or not isinstance(item.get("uri"), str)
                    or not item["uri"].strip() or not isinstance(item.get("sha256"), str)
                    or not SHA256.fullmatch(item["sha256"].lower())):
                raise ValueError("evidence references require uri and SHA-256")
            normalized.append({"uri": item["uri"], "sha256": item["sha256"].lower()})
        return normalized

    @staticmethod
    def _required_note(actor, reason):
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("coordination events require an operator/actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("coordination events require a reason")
        return redact(actor.strip()), redact(reason.strip())

    def _record_plan_event(self, conn, *, link_id, leader_task_id, event, actor,
                           reason, evidence, detail):
        conn.execute("""INSERT INTO plan_link_events
            (link_id, leader_task_id, event, actor, reason, evidence_json, detail_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (link_id, leader_task_id, event, actor, reason,
             json.dumps(evidence, ensure_ascii=False, sort_keys=True),
             json.dumps(redact(detail), ensure_ascii=False, sort_keys=True)))

    @staticmethod
    def _record_task_event(conn, *, task_id, event, actor, reason, evidence, detail):
        conn.execute("""INSERT INTO leader_task_events
            (task_id, event, actor, reason, evidence_json, detail_json)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (task_id, event, actor, reason,
             json.dumps(evidence, ensure_ascii=False, sort_keys=True),
             json.dumps(redact(detail), ensure_ascii=False, sort_keys=True)))

    def link_plan_step(self, *, leader_task_id, plan_id, step_id, run_id,
                       attempt_id, client_id, session_id, actor, reason, evidence):
        """Append an exact Leader-task ↔ PlanRunner-attempt relationship.

        The Leader task database owns this cross-client association. PlanStore
        remains the only writer for plan/step state; this operation changes no
        task or step status and does not merge their databases.
        """
        actor, reason = self._required_note(actor, reason)
        evidence = self._validate_link_evidence(evidence)
        ids = (leader_task_id, plan_id, step_id, run_id, attempt_id, client_id)
        if any(not isinstance(item, str) or not LINK_ID.fullmatch(item) for item in ids):
            raise ValueError("all coordination identifiers must be explicit safe strings")
        if session_id is not None and (not isinstance(session_id, str)
                                       or not LINK_ID.fullmatch(session_id)):
            raise ValueError("session_id must be null or a safe identifier")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = self._fetch(conn, leader_task_id)
            if task["client"] != client_id:
                raise ValueError("client_id does not match the Leader task")
            if task["run_id"] != run_id or task["attempt_id"] != attempt_id:
                raise ValueError("run_id/attempt_id do not match the Leader task's current attempt")
            existing = conn.execute("""SELECT * FROM plan_links WHERE leader_task_id=?
                AND plan_id=? AND step_id=? AND attempt_id=?""",
                (leader_task_id, plan_id, step_id, attempt_id)).fetchone()
            if existing:
                row = dict(existing)
                for key, value in (("run_id", run_id), ("client_id", client_id),
                                   ("session_id", session_id)):
                    if row[key] != value:
                        raise ValueError("attempt is already bound to different %s" % key)
                return row
            link_id = uuid.uuid4().hex
            conn.execute("""INSERT INTO plan_links
                (link_id, leader_task_id, plan_id, step_id, run_id, attempt_id,
                 client_id, session_id, actor, reason, evidence_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (link_id, leader_task_id, plan_id, step_id, run_id, attempt_id,
                 client_id, session_id, actor, reason,
                 json.dumps(evidence, ensure_ascii=False, sort_keys=True)))
            self._record_plan_event(conn, link_id=link_id, leader_task_id=leader_task_id,
                                    event="PLAN_STEP_LINKED", actor=actor, reason=reason,
                                    evidence=evidence, detail={
                                        "plan_id": plan_id, "step_id": step_id,
                                        "run_id": run_id, "attempt_id": attempt_id,
                                        "client_id": client_id, "session_id": session_id,
                                        "leader_state": task["state"],
                                        "leader_budget": task["budget"],
                                    })
            return dict(conn.execute("SELECT * FROM plan_links WHERE link_id=?",
                                     (link_id,)).fetchone())

    def plan_links(self, leader_task_id):
        with self._connect() as conn:
            self._fetch(conn, leader_task_id)
            return [dict(row) for row in conn.execute("""SELECT * FROM plan_links
                WHERE leader_task_id=? ORDER BY created_at, rowid""", (leader_task_id,))]

    def plan_link_events(self, leader_task_id):
        with self._connect() as conn:
            self._fetch(conn, leader_task_id)
            rows = [dict(row) for row in conn.execute("""SELECT * FROM plan_link_events
                WHERE leader_task_id=? ORDER BY event_id""", (leader_task_id,))]
        for row in rows:
            row["evidence"] = json.loads(row.pop("evidence_json"))
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def dispatch_authority_events(self, *, plan_id=None, step_id=None, attempt_id=None):
        """Read the append-only launch authority audit stream."""
        clauses, values = [], []
        for column, value in (("plan_id", plan_id), ("step_id", step_id),
                              ("attempt_id", attempt_id)):
            if value is not None:
                clauses.append(column + "=?")
                values.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM dispatch_authority_events" + where + " ORDER BY event_id", values)]
        for row in rows:
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def task_events(self, task_id):
        with self._connect() as conn:
            self._fetch(conn, task_id)
            rows = [dict(row) for row in conn.execute("""SELECT * FROM leader_task_events
                WHERE task_id=? ORDER BY event_id""", (task_id,))]
        for row in rows:
            row["evidence"] = json.loads(row.pop("evidence_json"))
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    def reconcile_plan_step(self, leader_task_id, *, plan_id, actor, reason, evidence):
        """Read PlanStore and ledger directly; caller snapshots are never authority."""
        actor, reason = self._required_note(actor, reason)
        stores = self.dispatch_authority.resolve_stores(plan_id)
        plan_db, ledger_db = stores["plan_db"], stores["ledger_db"]
        evidence_root = os.path.realpath(stores["evidence_root"])
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("reconciliation requires readable evidence files")
        evidence_hashes = []
        for item in evidence:
            if not isinstance(item, dict) or not isinstance(item.get("uri"), str):
                raise ValueError("evidence requires a path relative to the canonical evidence root")
            if os.path.isabs(item["uri"]):
                raise ValueError("absolute evidence paths are not accepted")
            path = os.path.realpath(os.path.join(evidence_root, item["uri"]))
            try:
                if os.path.commonpath([evidence_root, path]) != evidence_root:
                    raise ValueError("evidence path escapes the canonical evidence root")
            except ValueError as exc:
                raise ValueError("evidence path escapes the canonical evidence root") from exc
            if not os.path.isfile(path):
                raise ValueError("evidence file is missing under the canonical evidence root")
            evidence_hashes.append({"uri": os.path.relpath(path, evidence_root).replace(os.sep, "/"),
                                    "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()})
        plan_conn = sqlite3.connect(plan_db)
        plan_conn.row_factory = sqlite3.Row
        ledger_conn = sqlite3.connect(ledger_db)
        ledger_conn.row_factory = sqlite3.Row
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                task = self._fetch(conn, leader_task_id)
                links = conn.execute("SELECT * FROM plan_links WHERE leader_task_id=? AND plan_id=?",
                                     (leader_task_id, plan_id)).fetchall()
                details = []
                for link_row in links:
                    link = dict(link_row)
                    plan = plan_conn.execute("SELECT * FROM plans WHERE plan_id=?",
                                             (link["plan_id"],)).fetchone()
                    step = plan_conn.execute("SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                                             (link["plan_id"], link["step_id"])).fetchone()
                    run = ledger_conn.execute("SELECT * FROM runs WHERE run_id=?",
                                              (link["run_id"],)).fetchone()
                    if plan is None or step is None or run is None:
                        continue
                    identity_match = bool(
                        step["attempt_id"] == link["attempt_id"]
                        and step["launch_run_id"] == link["run_id"]
                        and run["run_id"] == link["run_id"]
                        and run["adapter_id"] == link["client_id"]
                        and run["session_id"] == link["session_id"]
                        and task["run_id"] == link["run_id"]
                        and task["attempt_id"] == link["attempt_id"]
                        and task["client"] == link["client_id"])
                    status_match = task["state"] in _PLAN_TO_LEADER.get(step["status"], set())
                    outcome = ("MATCH" if identity_match and status_match else
                               "DIVERGED" if identity_match else "IDENTITY_MISMATCH")
                    details.append({
                        "plan_state": {"plan_id": link["plan_id"], "step_id": link["step_id"],
                                       "attempt_id": step["attempt_id"],
                                       "run_id": step["launch_run_id"], "status": step["status"],
                                       "plan_record_sha256": DispatchAuthority._digest(plan),
                                       "step_record_sha256": DispatchAuthority._digest(step)},
                        "ledger_state": {"run_id": run["run_id"], "task_id": run["task_id"],
                                         "state": run["state"],
                                         "record_sha256": DispatchAuthority._digest(run)},
                        "identity_match": identity_match, "status_match": status_match,
                        "outcome": outcome,
                    })
                detail = {"associations": details,
                          "leader_snapshot": {"task_id": leader_task_id,
                                              "client_id": task["client"],
                                              "run_id": task["run_id"],
                                              "status": task["state"],
                                              "budget": task["budget"]},
                          "evidence": evidence_hashes,
                          "outcome": "MATCH" if details and all(
                              d["outcome"] == "MATCH" for d in details) else "DIVERGED"}
                self._record_plan_event(conn, link_id=links[0]["link_id"] if links else None,
                                        leader_task_id=leader_task_id,
                                        event="PLAN_STATE_RECONCILED", actor=actor,
                                        reason=reason, evidence=evidence_hashes, detail=detail)
                return detail
        finally:
            plan_conn.close()
            ledger_conn.close()

    def enqueue(self, task):
        required = {"task_id", "client", "synthetic", "prompt", "depends_on"}
        if not isinstance(task, dict) or set(task) != required or task["synthetic"] is not True:
            raise ValueError("Dispatch requires an explicit synthetic task with exact fields")
        ident, client, prompt, deps = (task[k] for k in ("task_id", "client", "prompt", "depends_on"))
        if (not isinstance(ident, str) or not TASK_ID.fullmatch(ident)
                or not isinstance(client, str) or client not in self.adapters
                or not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 3500 or "\x00" in prompt
                or not isinstance(deps, list)
                or any(not isinstance(dep, str) or not TASK_ID.fullmatch(dep) or dep == ident
                       for dep in deps) or len(set(deps)) != len(deps)):
            raise ValueError("Invalid synthetic task")
        payload = json.dumps(task, ensure_ascii=False, sort_keys=True)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in deps:
                self._fetch(conn, item)
            conn.execute("INSERT OR IGNORE INTO tasks(task_id, client, payload) VALUES(?, ?, ?)",
                         (ident, client, payload))
            row = self._fetch(conn, ident)
            if row["payload"] != payload:
                raise ValueError("Task ID is already bound to a different request")
            return self._view(row)

    def _run_dir(self, row):
        return self.root / "evidence" / row["run_id"]

    def register_plan_launch(self, task):
        """Register one exact PlanRunner attempt in the existing Leader store.

        This trusted scheduler operation grants no start right by itself. The
        authority still checks the canonical plan/ledger and consumes one grant
        immediately before a real model request.
        """
        required = ("leader_task_id", "task_id", "plan_id", "step_id", "attempt_id",
                    "run_id", "client_id", "model_id", "prompt_sha256", "plan_sha256")
        if any(not isinstance(task.get(k), str) or not task[k].strip() for k in required):
            raise ValueError("plan launch requires full task/client/model/input identity")
        payload = {k: task[k] for k in required}
        payload["session_id"] = task.get("session_id")
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                    (task["leader_task_id"],)).fetchone()
            if existing:
                if (existing["payload"] != serialized or existing["client"] != task["client_id"]
                        or existing["run_id"] != task["run_id"]
                        or existing["attempt_id"] != task["attempt_id"]
                        or existing["state"] != "RUNNING"):
                    raise ValueError("Leader task is already bound to a different launch identity")
                return self._view(dict(existing))
            conn.execute("""INSERT INTO tasks(task_id,client,payload,state,run_id,attempt_id,budget)
                VALUES(?,?,?,'RUNNING',?,?,'RESERVED')""",
                         (task["leader_task_id"], task["client_id"], serialized,
                          task["run_id"], task["attempt_id"]))
            self._record_task_event(conn, task_id=task["leader_task_id"],
                                    event="PLAN_LAUNCH_REGISTERED", actor="plan-runner",
                                    reason="register canonical launch before single-use authority",
                                    evidence=[], detail=payload)
            return self._view(self._fetch(conn, task["leader_task_id"]))

    def observe_plan_launch(self, task):
        """Copy a canonical execution observation; never accept content here."""
        stores = self.dispatch_authority.resolve_stores(task["plan_id"])
        plan = sqlite3.connect(stores["plan_db"])
        ledger = sqlite3.connect(stores["ledger_db"])
        try:
            plan.row_factory = ledger.row_factory = sqlite3.Row
            step = plan.execute("SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                                (task["plan_id"], task["step_id"])).fetchone()
            run = ledger.execute("SELECT * FROM runs WHERE run_id=?", (task["run_id"],)).fetchone()
        finally:
            plan.close()
            ledger.close()
        if not step or not run or step["attempt_id"] != task["attempt_id"]:
            raise ValueError("canonical completed launch identity cannot be reconciled")
        states = {"COMPLETED": "RESULT_READY", "COMPLETED_REVIEW_REQUIRED": "RESULT_READY",
                  "FAILED": "REJECTED", "BLOCKED": "BLOCKED", "UNCERTAIN": "UNCERTAIN"}
        state = states.get(step["status"], "UNCERTAIN")
        result = {"plan_id": task["plan_id"], "step_id": task["step_id"],
                  "run_id": task["run_id"], "attempt_id": task["attempt_id"],
                  "client_id": task["client_id"], "model_id": task["model_id"],
                  "session_id": run["session_id"], "artifact_sha256": step["artifact_sha256"],
                  "evidence_path": run["evidence_path"], "canonical_plan_status": step["status"],
                  "note": "execution observation; independent content review still required"}
        budget = "UNCERTAIN" if state == "UNCERTAIN" else (
            "CONFIRMED" if int(run["launch_count"] or 0) else "RELEASED")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._fetch(conn, task["leader_task_id"])
            if row["run_id"] != task["run_id"] or row["attempt_id"] != task["attempt_id"]:
                raise ValueError("Leader task observation belongs to a different attempt")
            conn.execute("UPDATE tasks SET state=?,budget=?,result=?,updated=CURRENT_TIMESTAMP WHERE task_id=?",
                         (state, budget, json.dumps(result, ensure_ascii=False), task["leader_task_id"]))
            self._record_task_event(conn, task_id=task["leader_task_id"],
                                    event="PLAN_EXECUTION_OBSERVED", actor="plan-runner",
                                    reason="read canonical plan and ledger after dispatch",
                                    evidence=[], detail=result)
        return result

    def sync_plan_review(self, leader_task_id, *, actor, reason):
        """Observe an explicit, evidence-bound PlanStore review; never run a model.

        Stores keep separate responsibilities. Repeating this read/sync repairs
        a crash between the PlanStore review commit and the Leader observation.
        """
        actor, reason = self._required_note(actor, reason)
        task = self.status(leader_task_id)
        payload = task["payload"]
        stores = self.dispatch_authority.resolve_stores(payload["plan_id"])
        conn = sqlite3.connect(stores["plan_db"])
        try:
            conn.row_factory = sqlite3.Row
            raw = conn.execute("SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                               (payload["plan_id"], payload["step_id"])).fetchone()
            step = dict(raw) if raw else {}
        finally:
            conn.close()
        if (step.get("attempt_id") != task["attempt_id"] or step.get("run_id") != task["run_id"]
                or step.get("review_status") not in ("ACCEPTED", "REJECTED")):
            raise ValueError("no matching explicit canonical review")
        if step.get("review_status") == "ACCEPTED":
            # The original authority refusal is retained verbatim for a bare
            # historical ACCEPTED row.  A committed, receipt-bound observation
            # is the ONLY new way to establish current authority; this does
            # not delete or catch-and-pretend the original check.
            from observation_integration import (
                find_observation_for_step, consume_observation,
                leader_root_plan_db, ObservationError)
            plan_db = stores["plan_db"]
            observation = find_observation_for_step(
                plan_db, plan_id=payload["plan_id"], step_id=payload["step_id"],
                attempt_id=task["attempt_id"], run_id=task["run_id"])
            if observation is None:
                raise ValueError(
                    "ACCEPTANCE_BLOCKED [AUTHORITY_EVIDENCE_UNAVAILABLE]: "
                    "historical review cannot establish current authority")
            try:
                result = consume_observation(self, observation["observation_id"],
                                             actor=actor, reason=reason)
            except ObservationError as exc:
                raise ValueError("ACCEPTANCE_BLOCKED [%s]: %s" % (exc.code, exc)) from exc
            return result
        root = self.root.resolve()
        run_root = Path(stores["evidence_root"]).resolve()
        if not run_root.is_relative_to(root):
            raise ValueError("Leader runtime does not own the canonical run evidence")
        proof = (root / str(step.get("review_evidence_path"))).resolve()
        artifact = (root / str(step.get("artifact_path"))).resolve()
        if (not proof.is_relative_to(root) or not artifact.is_relative_to(root)
                or not proof.is_file() or not artifact.is_file()
                or hashlib.sha256(proof.read_bytes()).hexdigest() != step.get("review_evidence_sha256")):
            raise ValueError("canonical review evidence is missing or changed")
        review = json.loads(proof.read_text(encoding="utf-8"))
        if review.get("schema") == CREDENTIAL_SCHEMA:
            # v0.3.3: the canonical evidence is a Leader-signed credential.
            # PlanStore already verified the HMAC at accept time; this sync only
            # re-checks that the signed binding still matches the launch.
            expected = {
                "plan_id": payload["plan_id"], "step_id": payload["step_id"],
                "plan_sha256": payload["plan_sha256"],
                "artifact_sha256": step["artifact_sha256"],
            }
            conclusion = review.get("conclusion")
        else:
            expected = {
                "plan_id": payload["plan_id"], "step_id": payload["step_id"],
                "plan_sha256": payload["plan_sha256"],
                "artifact_sha256": step["artifact_sha256"],
            }
            conclusion = review.get("review", {}).get("conclusion")
        if any(review.get(k) != v for k, v in expected.items()):
            raise ValueError("canonical review identity differs from launch")
        if conclusion != step["review_status"]:
            raise ValueError("review conclusion differs from canonical status")
        actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
        if actual != step["artifact_sha256"]:
            from artifact_protocol import payload_sha256
            data = json.loads(artifact.read_text(encoding="utf-8"))
            expected_path = run_root / payload["step_id"] / task["run_id"] / "artifact_result.json"
            if (step.get("execution_mode") != "CLI_ARTIFACT_WORKER" or artifact != expected_path
                    or data.get("schema_version") != "ah-cli-artifact/1"
                    or data.get("run_id") != task["run_id"]
                    or data.get("task_id") != payload["task_id"]
                    or payload_sha256(data) != step["artifact_sha256"]):
                raise ValueError("canonical reviewed artifact content changed")
        if review.get("artifact_file_sha256") not in (None, actual):
            raise ValueError("review file hash differs from actual artifact")
        state = "ACCEPTED" if step["review_status"] == "ACCEPTED" else "REJECTED"
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self._view(self._fetch(conn, leader_task_id))
            if current["run_id"] != task["run_id"] or current["attempt_id"] != task["attempt_id"]:
                raise ValueError("Leader attempt changed during review sync")
            result = {**(current["result"] or {}), "review_status": step["review_status"],
                      "canonical_plan_status": step["status"], "artifact_sha256": step["artifact_sha256"],
                      "artifact_file_sha256": actual, "review_evidence_sha256": step["review_evidence_sha256"]}
            conn.execute("UPDATE tasks SET state=?,result=?,review_note=?,updated=CURRENT_TIMESTAMP WHERE task_id=?",
                         (state, json.dumps(result, ensure_ascii=False), reason, leader_task_id))
            self._record_task_event(conn, task_id=leader_task_id, event="PLAN_REVIEW_OBSERVED",
                                    actor=actor, reason=reason,
                                    evidence=[{"uri": str(proof), "sha256": step["review_evidence_sha256"]}], detail=result)
        return {"state": state, "leader_task_id": leader_task_id, **result}

    def launch(self, task_id, resume_from=None):
        with ExitStack() as owned_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = self._view(self._fetch(conn, task_id))
                if row["state"] != "QUEUED":
                    return row
                task = row["payload"]
                adapter = self.adapters[row["client"]]
                unified = self.unified_adapters[row["client"]]
                for dependency in task["depends_on"]:
                    if self._fetch(conn, dependency)["state"] != "ACCEPTED":
                        return {**row, "reason": "DEPENDENCY_NOT_ACCEPTED"}
                health_result = unified.health_check()
                health = health_result["data"] or {"status": health_result["status"]}
                if health["status"] in (BLOCKED, MANUAL_REQUIRED):
                    conn.execute("""UPDATE tasks SET state = ?, result = ?, updated = CURRENT_TIMESTAMP
                        WHERE task_id = ?""", (health["status"], json.dumps(health), task_id))
                    return self._view(self._fetch(conn, task_id))
                if getattr(adapter, "requires_dispatch_authority", False):
                    refusal = {"state": BLOCKED, "reason": "LEADER_AUTHORITY_REQUIRED",
                               "budget": "RELEASED"}
                    conn.execute("""UPDATE tasks SET state=?, budget='RELEASED', result=?,
                        updated=CURRENT_TIMESTAMP WHERE task_id=?""",
                                 (BLOCKED, json.dumps(refusal), task_id))
                    self._record_task_event(conn, task_id=task_id,
                                            event="REAL_LAUNCH_REFUSED_NO_PLAN_AUTHORITY",
                                            actor="leader", reason="full plan launch right is required",
                                            evidence=[], detail={"plan_id": task.get("plan_id"),
                                                                 "step_id": task.get("step_id"),
                                                                 "attempt_id": task.get("attempt_id")})
                    return self._view(self._fetch(conn, task_id))
                session = None
                if resume_from:
                    if adapter.capabilities()["support"]["resume"] in (UNSUPPORTED, MANUAL_REQUIRED, BLOCKED):
                        return {**row, "reason": "SESSION_RESUME_UNAVAILABLE"}
                    prior = self._view(self._fetch(conn, resume_from))
                    if (prior["state"] != "ACCEPTED" or prior["client"] != row["client"]
                            or resume_from not in task["depends_on"]
                            or not prior["result"].get("session_id")
                            or not adapter.reconcile(self._run_dir(prior), prior["result"].get("artifacts"))):
                        raise ValueError("Resume requires a verified and accepted same-client dependency")
                    session = prior["result"]["session_id"]
                    task = {**task, "resume_run_id": prior["run_id"]}
                active = conn.execute("SELECT 1 FROM tasks WHERE client = ? AND state = 'RUNNING'",
                                      (row["client"],)).fetchone()
                if active:
                    return {**row, "reason": "CLIENT_BUSY_OR_AWAITING_RECONCILE"}
                launches = conn.execute("""SELECT count(*) FROM tasks WHERE client = ?
                    AND budget IN ('RESERVED', 'CONFIRMED', 'UNCERTAIN')""", (row["client"],)).fetchone()[0]
                if launches >= adapter.launch_limit:
                    conn.execute("""UPDATE tasks SET state = 'BLOCKED', result = ?, updated = CURRENT_TIMESTAMP
                        WHERE task_id = ?""", (json.dumps({"reason": "LAUNCH_LIMIT"}), task_id))
                    return self._view(self._fetch(conn, task_id))
                row["run_id"] = uuid.uuid4().hex
                row["attempt_id"] = "att-" + uuid.uuid4().hex
                run_dir = self._run_dir(row)
                run_dir.mkdir(parents=True)
                owned_lock.enter_context(supervisor_lock(run_dir))
                conn.execute("""UPDATE tasks SET state = 'RUNNING', run_id = ?, attempt_id = ?,
                    budget = 'RESERVED', updated = CURRENT_TIMESTAMP WHERE task_id = ?""",
                             (row["run_id"], row["attempt_id"], task_id))
                task = {**task, "leader_task_id": task_id, "run_id": row["run_id"],
                        "attempt_id": row["attempt_id"], "client_id": row["client"]}

            try:
                identity = {"leader_task_id": task_id, "run_id": row["run_id"],
                            "attempt_id": row["attempt_id"], "client_id": row["client"],
                            "session_id": session}
                result_envelope = (unified.resume(task, run_dir, session, identity=identity)
                                   if resume_from else
                                   unified.launch(task, run_dir, identity=identity))
                result = result_envelope["data"] or {
                    "state": result_envelope["status"],
                    "reason": result_envelope["error_code"],
                }
                result.setdefault("adapter_result", copy.deepcopy(result_envelope))
                state = result["state"]
                budget = result.get("budget", "CONFIRMED" if state == "RESULT_READY" else "UNCERTAIN")
                if result.get("origin") == "REAL_CLI" and not result.get("pid"):
                    raise ValueError("Missing real process identity")
                serialized = json.dumps(result, ensure_ascii=False, allow_nan=False)
            except Exception as exc:
                state, budget = "UNCERTAIN", "UNCERTAIN"
                serialized = json.dumps({"reason": "DISPATCH_OR_MONITOR_EXCEPTION",
                                         "detail": redact(str(exc)), "error": type(exc).__name__})
            with self._connect() as conn:
                conn.execute("""UPDATE tasks SET state = ?, result = ?, budget = ?, updated = CURRENT_TIMESTAMP
                    WHERE task_id = ? AND run_id = ? AND state = 'RUNNING'""",
                             (state, serialized, budget, task_id, row["run_id"]))
                return self._view(self._fetch(conn, task_id))

    def poll(self, task_id):
        row = self.status(task_id)
        if row["run_id"]:
            row["live"] = self.unified_adapters[row["client"]].poll(
                self._run_dir(row), identity={
                    "leader_task_id": task_id, "run_id": row["run_id"],
                    "attempt_id": row["attempt_id"],
                    "client_id": row["client"],
                    "session_id": (row["result"] or {}).get("session_id"),
                })
        return row

    def cancel(self, task_id):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._view(self._fetch(conn, task_id))
            if row["state"] == "RUNNING":
                return self.unified_adapters[row["client"]].cancel(
                    self._run_dir(row), identity={"leader_task_id": task_id,
                                                   "run_id": row["run_id"],
                                                   "attempt_id": row["attempt_id"],
                                                   "client_id": row["client"]})
            if row["state"] == "QUEUED":
                conn.execute("""UPDATE tasks SET state = 'CANCELLED', updated = CURRENT_TIMESTAMP
                    WHERE task_id = ?""", (task_id,))
                return {"status": "SUPPORTED", "reason": "CANCELLED_BEFORE_RESERVATION"}
            return {"status": BLOCKED, "reason": "TASK_NOT_ACTIVE"}

    def get_result(self, task_id):
        row = self.status(task_id)
        if not self.reconcile(task_id)["verified"]:
            return {"status": BLOCKED, "reason": "RESULT_EVIDENCE_UNAVAILABLE"}
        try:
            envelope = self.unified_adapters[row["client"]].get_result(
                self._run_dir(row), row["result"]["artifacts"]["result.json"],
                identity={"leader_task_id": task_id, "run_id": row["run_id"],
                          "attempt_id": row["attempt_id"],
                          "client_id": row["client"],
                          "session_id": row["result"].get("session_id")})
            artifact = envelope["data"]
        except (OSError, ValueError):
            return {"status": BLOCKED, "reason": "RESULT_CHANGED_WHILE_READING"}
        return {**row["result"], "artifact": artifact}

    def reconcile(self, task_id):
        row = self.status(task_id)
        result = row["result"] or {}
        verified = bool(row["run_id"] and "result.json" in result.get("artifacts", {})
                        and self.unified_adapters[row["client"]].reconcile(
                            self._run_dir(row), result["artifacts"], identity={
                                "leader_task_id": task_id, "run_id": row["run_id"],
                                "attempt_id": row["attempt_id"],
                                "client_id": row["client"],
                                "session_id": result.get("session_id")})["data"] is True)
        return {"task_id": task_id, "run_id": row["run_id"], "attempt_id": row["attempt_id"],
                "state": row["state"],
                "verified": verified, "budget": row["budget"],
                "reason": result.get("reason") or (
                    "RUNNING_OR_STALE_RESERVATION" if row["state"] == "RUNNING" else None)}

    def settle_stale(self, task_id, processes_stopped, note, *, actor, evidence):
        if processes_stopped is not True or not isinstance(note, str) or not note.strip():
            raise ValueError("Confirm the supervisor and its child have stopped and record a reason")
        actor, note = self._required_note(actor, note)
        evidence = self._validate_link_evidence(evidence)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._view(self._fetch(conn, task_id))
            if row["state"] != "RUNNING":
                raise ValueError("Only a stale running reservation can be settled")
            try:
                with supervisor_lock(self._run_dir(row)):
                    conn.execute("""UPDATE tasks SET state = 'UNCERTAIN', budget = 'UNCERTAIN',
                        result = ?, review_note = ?, updated = CURRENT_TIMESTAMP WHERE task_id = ?""",
                                 (json.dumps({"reason": "MANUAL_STALE_RESERVATION"}),
                                  redact(note), task_id))
                    self._record_task_event(conn, task_id=task_id,
                                            event="MANUAL_STALE_SETTLED", actor=actor,
                                            reason=note, evidence=evidence,
                                            detail={"run_id": row["run_id"],
                                                    "attempt_id": row["attempt_id"],
                                                    "processes_stopped": True,
                                                    "state": "UNCERTAIN",
                                                    "budget": "UNCERTAIN"})
            except OSError as exc:
                raise ValueError("Supervisor is active or its lock cannot be verified") from exc
            return self._view(self._fetch(conn, task_id))

    @staticmethod
    def _is_plan_task(payload):
        """Plan/CLI_ARTIFACT tasks carry a canonical plan+step binding."""
        return bool(payload.get("plan_id") and payload.get("step_id"))

    def issue_review_credential(self, *, reviewer_id, producer_id, plan_id, step_id,
                                attempt_id, run_id, artifact_sha256,
                                conclusion="ACCEPTED", plan_sha256=None,
                                finding_ids=None, remediation=None, verification=None,
                                ttl_seconds=3600):
        """Leader/verifier-side credential issuance; the only accepted identity source.

        The signing key is always Leader-held (env `AH_REVIEW_SIGNING_KEY` or a
        protected file). Callers cannot supply a key or a reviewer string that
        is trusted without this signature.  Synthetic key use is MOCK_PASS.
        """
        raise ValueError("IDENTITY_BINDING_UNAVAILABLE: caller-supplied reviewer identity cannot be authenticated")
        return issue_credential(
            reviewer_id=reviewer_id, producer_id=producer_id,
            plan_id=plan_id, step_id=step_id, attempt_id=attempt_id, run_id=run_id,
            artifact_sha256=artifact_sha256, conclusion=conclusion,
            secret=load_signing_key(), plan_sha256=plan_sha256,
            finding_ids=finding_ids, remediation=remediation,
            verification=verification, ttl_seconds=ttl_seconds,
        )

    def authorize_acceptance(self, task_id, credential, *, note, actor=None):
        """Unified Leader-side ACCEPT entry; delegates to AcceptanceAuthority."""
        task = self.status(task_id)
        if not self._is_plan_task(task["payload"]):
            raise ValueError("authorize_acceptance is reserved for plan/CLI_ARTIFACT tasks")
        if task["state"] != "RESULT_READY":
            raise ValueError("Only a collected result is eligible for review")
        payload, result = task["payload"], task["result"] or {}
        decision = AcceptanceAuthority().authorize_acceptance(AcceptanceRequest(
            plan_id=payload["plan_id"], step_id=payload["step_id"],
            attempt_id=payload["attempt_id"], run_id=payload["run_id"],
            artifact_sha256=result.get("artifact_sha256") or "",
            plan_sha256=payload.get("plan_sha256") or "",
            credential=credential, caller_id=actor,
        ))
        if not decision.allowed:
            raise ValueError("ACCEPTANCE_BLOCKED [%s]: %s"
                             % (decision.reason_code, decision.evidence.get("detail", "")))
        return self.review(task_id, True, note, credential=credential, actor=actor)

    def review(self, task_id, accept, note, *, credential=None, actor=None,
               acceptance_authority=None):
        """Review a task; plan/CLI_ARTIFACT accepts require a signed credential.

        The old bypass (RESULT_READY + hash only) is blocked for plan tasks.
        Plain synthetic L0 tasks keep the legacy path with MOCK evidence label.
        """
        if acceptance_authority is not None:
            raise ValueError("ACCEPTANCE_AUTHORITY_INJECTION_BLOCKED")
        if accept:
            raise ValueError("ACCEPTANCE_BLOCKED [AUTHORITY_EVIDENCE_UNAVAILABLE]: trusted review is unavailable")
        if not isinstance(note, str) or not note.strip():
            raise ValueError("Review requires an explicit note")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._view(self._fetch(conn, task_id))
            if row["state"] != "RESULT_READY":
                raise ValueError("Only a collected result is eligible for review")
            if accept and self._is_plan_task(row["payload"]):
                if credential is None:
                    raise ValueError(
                        "LEADER_REVIEW_BYPASS_BLOCKED: plan/CLI_ARTIFACT accept requires "
                        "a Leader-signed credential via authorize_acceptance()")
                payload, result = row["payload"], row["result"] or {}
                authority = AcceptanceAuthority()
                decision = authority.authorize_acceptance(AcceptanceRequest(
                    plan_id=payload["plan_id"], step_id=payload["step_id"],
                    attempt_id=payload["attempt_id"], run_id=payload["run_id"],
                    artifact_sha256=result.get("artifact_sha256") or "",
                    plan_sha256=payload.get("plan_sha256") or "",
                    credential=credential, caller_id=actor,
                ))
                if not decision.allowed:
                    raise ValueError("ACCEPTANCE_BLOCKED [%s]: %s"
                                     % (decision.reason_code,
                                        decision.evidence.get("detail", "")))
            if accept and not self.reconcile(task_id)["verified"]:
                raise ValueError("Cannot accept a result with missing or changed evidence")
            state = "ACCEPTED" if accept else "REJECTED"
            conn.execute("""UPDATE tasks SET state = ?, review_note = ?, updated = CURRENT_TIMESTAMP
                WHERE task_id = ?""", (state, redact(note), task_id))
            self._record_task_event(conn, task_id=task_id, event="TASK_REVIEWED",
                                    actor=actor or "leader", reason=note, evidence=[],
                                    detail={"state": state,
                                            "evidence_level": "MOCK_PASS",
                                            "credential_verified": bool(
                                                self._is_plan_task(row["payload"]) and credential)})
            return self._view(self._fetch(conn, task_id))

    def summary(self):
        with self._connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT task_id, client, state, run_id, attempt_id, budget FROM tasks ORDER BY rowid")]
        return {"counts": dict(Counter(row["state"] for row in rows)), "tasks": rows}

    def capabilities(self):
        clients = {name: self.unified_adapters[name].capabilities()
                   for name in self.adapters}
        with self._connect() as conn:
            rows = [self._view(dict(row)) for row in conn.execute(
                "SELECT * FROM tasks WHERE run_id IS NOT NULL ORDER BY rowid")]
        for row in rows:
            result = row["result"] or {}
            capabilities = clients.get(row["client"])
            if capabilities is not None:
                capabilities["last_run"] = {
                    "run_id": row["run_id"], "state": row["state"],
                    "reason": result.get("reason"), "origin": result.get("origin"),
                    "session_observed": bool(result.get("session_id")),
                }
        return clients


def synthetic_requirements():
    requirement = (
        "R1: For input 0, return integer 0.\n"
        "R2: For input 3, return integer 6.\n"
        "R3: For input -1, return the string INVALID."
    )
    extracted = {}
    for line in requirement.splitlines():
        match = re.fullmatch(r"(R[1-3]): For input (-?\d+), return (?:integer (-?\d+)|the string (INVALID))\.", line)
        if not match:
            raise ValueError("Unrecognized synthetic requirement")
        ident, value, numeric, literal = match.groups()
        extracted[ident] = (int(value), int(numeric) if numeric is not None else literal)
    return extracted


def validate_generated(artifact, expected):
    cases = artifact.get("cases")
    if (set(artifact) != {"schema", "task_id", "cases"}
            or artifact.get("schema") != "agenthub.qa.v1" or artifact.get("task_id") != "SYNTH-DOUBAO"
            or not isinstance(cases, list) or len(cases) != len(expected)):
        return False
    actual = {}
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"id", "input", "expected"}
                or not isinstance(case["id"], str) or case["id"] in actual
                or type(case["input"]) is not int or type(case["expected"]) not in (int, str)):
            return False
        actual[case["id"]] = (case["input"], case["expected"])
    return actual == expected


def pipeline(leader, plan_runner=None):
    # Real execution has one scheduler. Legacy mock callers retain the small
    # fixture below; real callers must supply the same PlanRunner used by run.
    if plan_runner is not None:
        if os.path.realpath(plan_runner.leader_db) != os.path.realpath(leader.database):
            raise ValueError("pipeline PlanRunner must share the Leader authority database")
        return plan_runner.execute()
    if any(getattr(adapter, "requires_dispatch_authority", False)
           for adapter in leader.adapters.values()):
        return {"status": "BLOCKED", "error_code": "PLAN_REQUIRED",
                "reason": "pipeline requires an authorized PlanRunner; use agenthub run or pipeline(leader, plan_runner)",
                "model_launches": 0, "summary": leader.summary()}
    requirements = synthetic_requirements()
    common = {"synthetic": True, "depends_on": []}
    leader.enqueue({**common, "task_id": "SYNTH-DOUBAO", "client": "doubao-cli", "prompt":
                    "Generate one test case per fictional requirement. Use JSON keys schema, task_id, cases. "
                    'schema is "agenthub.qa.v1", task_id is "SYNTH-DOUBAO"; each case contains exactly '
                    "id (requirement ID), input (integer), expected (integer or string). Requirements: "
                    "R1 input 0 returns integer 0; R2 input 3 returns integer 6; "
                    "R3 input -1 returns the string INVALID."})
    generated = leader.launch("SYNTH-DOUBAO")
    trace = {"L0_requirements": requirements, "doubao": generated["state"],
             "opencode": "NOT_RUN", "L0_cross_client": "NOT_RUN"}
    if generated["state"] not in ("RESULT_READY", "ACCEPTED"):
        return {**trace, "summary": leader.summary()}
    collected = leader.get_result("SYNTH-DOUBAO")
    artifact = collected.get("artifact", {})
    valid = validate_generated(artifact, requirements)
    if generated["state"] == "RESULT_READY":
        leader.review("SYNTH-DOUBAO", valid, "L0 validated strict schema and expected outputs.")
    trace["L0_generated_cases"] = "PASS" if valid else "FAIL"
    if not valid or collected.get("origin") != "REAL_CLI":
        return {**trace, "summary": leader.summary()}
    leader.enqueue({**common, "task_id": "SYNTH-OPENCODE", "client": "opencode-cli",
                    "depends_on": ["SYNTH-DOUBAO"], "prompt":
                    'Independently audit the supplied cases against these requirements: R1 input 0 returns '
                    'integer 0, R2 input 3 returns integer 6, R3 input -1 returns the string INVALID. '
                    'Respond with exactly these keys: "schema" equal "agenthub.qa.review.v1", '
                    '"task_id" equal "SYNTH-OPENCODE", "verdict" equal "PASS" or "FAIL", and '
                    '"findings" an array of strings. Audit this data without tools: '
                    + json.dumps(artifact, ensure_ascii=False)})
    reviewed = leader.launch("SYNTH-OPENCODE")
    trace["opencode"] = reviewed["state"]
    if reviewed["state"] in ("RESULT_READY", "ACCEPTED"):
        result = leader.get_result("SYNTH-OPENCODE")
        audit = result.get("artifact", {})
        passed = (set(audit) == {"schema", "task_id", "verdict", "findings"}
                  and audit["schema"] == "agenthub.qa.review.v1" and audit["verdict"] == "PASS"
                  and audit["findings"] == []
                  and collected.get("origin") == result.get("origin") == "REAL_CLI")
        if reviewed["state"] == "RESULT_READY":
            leader.review("SYNTH-OPENCODE", passed, "L0 checked both sources and review artifact.")
        trace["L0_cross_client"] = "PASS" if passed else "FAIL"
    return {**trace, "summary": leader.summary()}


def main():
    parser = argparse.ArgumentParser(description="Dispatcher v0.2.9 AgentHub Leader")
    parser.add_argument("--state", type=Path, required=True, help="Dedicated local runtime directory")
    parser.add_argument("--profiles", type=Path, help="Local pinned client profiles")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("capabilities", "summary"):
        sub.add_parser(command)
    pipeline_args = sub.add_parser("pipeline")
    pipeline_args.add_argument("--plan", type=Path, help="Validated PLAN.json delegated to PlanRunner")
    pipeline_args.add_argument("--models", type=Path)
    pipeline_args.add_argument("--adapter-config", type=Path)
    pipeline_args.add_argument("--client", choices=("doubao-cli", "opencode-cli"), default="doubao-cli")
    pipeline_args.add_argument("--root", type=Path, help="Plan runtime root; defaults to --state")
    enqueue = sub.add_parser("enqueue")
    enqueue.add_argument("task", type=Path)
    link = sub.add_parser("link-plan-step")
    link.add_argument("leader_task_id")
    link.add_argument("link", type=Path, help="JSON with plan/step/run/attempt/client/session and evidence")
    reconcile_link = sub.add_parser("reconcile-plan-step")
    reconcile_link.add_argument("leader_task_id")
    reconcile_link.add_argument("--plan-id", required=True)
    reconcile_link.add_argument("--actor", required=True)
    reconcile_link.add_argument("--reason", required=True)
    reconcile_link.add_argument("--evidence", type=Path, required=True,
                                help="JSON list of {uri, sha256} evidence references")
    links = sub.add_parser("plan-links")
    links.add_argument("leader_task_id")
    for command in ("launch", "poll", "cancel", "get-result", "resume", "reconcile", "review"):
        entry = sub.add_parser(command)
        entry.add_argument("task_id")
        if command == "resume":
            entry.add_argument("--from-task", required=True)
        if command == "reconcile":
            entry.add_argument("--processes-stopped", action="store_true",
                               help="Manually settle a stale run after checking its supervisor and child")
            entry.add_argument("--note")
            entry.add_argument("--actor")
            entry.add_argument("--evidence", type=Path,
                               help="JSON list of {uri, sha256} verification evidence")
        if command == "review":
            entry.add_argument("--decision", choices=("accept", "reject"), required=True)
            entry.add_argument("--note", required=True)
    args = parser.parse_args()
    try:
        config = json.loads(args.profiles.read_text(encoding="utf-8-sig")) if args.profiles else {}
        leader = Leader(args.state, registry(config))
        cmd = args.command
        if cmd == "enqueue":
            result = leader.enqueue(json.loads(args.task.read_text(encoding="utf-8-sig")))
        elif cmd == "link-plan-step":
            payload = json.loads(args.link.read_text(encoding="utf-8-sig"))
            if not isinstance(payload, dict):
                raise ValueError("link file must be a JSON object")
            result = leader.link_plan_step(leader_task_id=args.leader_task_id, **payload)
        elif cmd == "reconcile-plan-step":
            evidence = json.loads(args.evidence.read_text(encoding="utf-8-sig"))
            result = leader.reconcile_plan_step(args.leader_task_id,
                                                plan_id=args.plan_id,
                                                actor=args.actor, reason=args.reason,
                                                evidence=evidence)
        elif cmd == "plan-links":
            result = {"links": leader.plan_links(args.leader_task_id),
                      "events": leader.plan_link_events(args.leader_task_id)}
        elif cmd == "pipeline":
            runner = None
            if args.plan:
                from plan_model import load_plan
                from plan_runner import PlanRunner
                if args.client == "opencode-cli":
                    from adapters.opencode_plan import OpenCodePlanAdapter
                    adapter = OpenCodePlanAdapter(args.adapter_config)
                else:
                    from adapters.doubao_cli import DoubaoAdapter
                    adapter = DoubaoAdapter(args.adapter_config)
                runner = PlanRunner(load_plan(args.plan), root=args.root or args.state,
                                    adapter=adapter, models_path=args.models, leader_db=leader.database)
            result = pipeline(leader, runner)
        elif cmd == "resume":
            result = leader.launch(args.task_id, resume_from=args.from_task)
        elif cmd == "reconcile" and (args.processes_stopped or args.note):
            evidence = (json.loads(args.evidence.read_text(encoding="utf-8-sig"))
                        if args.evidence else None)
            result = leader.settle_stale(args.task_id, args.processes_stopped, args.note,
                                         actor=args.actor, evidence=evidence)
        elif cmd == "review":
            result = leader.review(args.task_id, args.decision == "accept", args.note)
        elif cmd in ("capabilities", "summary"):
            result = getattr(leader, cmd)()
        else:
            result = getattr(leader, cmd.replace("-", "_"))(args.task_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"{type(exc).__name__}: {redact(str(exc))}\n")


if __name__ == "__main__":
    main()
