# -*- coding: utf-8 -*-
"""Durable, cross-session asynchronous Agent jobs (R17-E05).

One job is one N02 task row plus one Engine plan.  The N02 ledger is the
durable intent/approval/lifecycle ledger; the Engine Plan Store is the durable
step/budget/launch ledger.  There is no second scheduler, ledger or task
database.

The public surface is used verbatim by both MCP entries:

* Controller: ``agenthub_job_*`` (governed entry, keeps the legacy N02 job path)
* Worker:     ``ah_job_*`` (lightweight entry, same service functions)

Semantics that matter operationally:

* submit is idempotent by ``idempotency_key``; a conflicting payload is
  refused, never silently re-used;
* the submit call only durably records work.  An independent supervisor
  process executes it, so the Leader may disconnect or exit;
* a RUNNING job is never replayed.  An expired supervisor lease quarantines the
  plan and the job becomes UNCERTAIN with an explicit reconcile receipt;
* cancellation is an intent first.  A terminal CANCELLED state requires
  process/tree evidence from the Host Broker port;
* online (OWNER_ONLINE) units stay BLOCKED until E02/E04 provide a production
  authority, cost and host-isolation adapter.  The synthetic tier exercises the
  complete process/ledger/verification path with zero model requests.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

_ENGINE = Path(__file__).resolve().parents[1] / "engine"
_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ENGINE), str(_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import plan_store  # noqa: E402
from n02 import (  # noqa: E402
    approval,
    async_protocol,
    config as n02_config,
    epoch_gate,
    protocol,
    store,
)
from n02.store import StoreError, TaskStore  # noqa: E402

PLAN_PREFIX = "P-"
ADMITTED = "ASYNC_ADMITTED"
CANCEL_REQUESTED = "ASYNC_CANCEL_REQUESTED"
UNIT_RESULT = "ASYNC_UNIT_RESULT"
TERMINAL = "ASYNC_TERMINAL"
RECONCILED = "ASYNC_RECONCILED"
SESSION_DISCONNECTED = "ASYNC_SESSION_DISCONNECTED"
TASK_ADMITTED = "async_admitted"
TASK_CANCEL = "async_cancel_requested"
TASK_RECONCILE = "job_reconcile"

SYNTHETIC_APPROVER = "synthetic-async-host"
LEGACY_APPROVER = "local-user"

ONLINE_BLOCKERS = (
    "AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED",
    "EXECUTOR_TOKEN_PROVIDER_NOT_DEPLOYED",
    "DISPATCH_CHANNEL_NOT_DEPLOYED",
    "SERVICE_IDENTITY_NOT_INSTALLED",
    "HOST_ISOLATION_NOT_VERIFIED",
    "COST_AUTHORITY_NOT_PROVISIONED",
)

TERMINAL_STATES = {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}
UNIT_TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "UNCERTAIN", "BLOCKED"}
STEP_STATE = {
    "PENDING": "QUEUED",
    "BLOCKED_BY_DEPENDENCY": "QUEUED",
    "RUNNING": "RUNNING",
    "COMPLETED": "COMPLETED",
    "FAILED": "FAILED",
    "BLOCKED": "BLOCKED",
    "CANCELLED": "CANCELLED",
    "UNCERTAIN": "UNCERTAIN",
}


class AsyncJobError(RuntimeError):
    def __init__(self, code: str, message: str, *, status="REFUSED", blockers=None,
                 detail=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.blockers = sorted(set(blockers or []))
        self.detail = detail or {}

    def payload(self) -> dict:
        return {
            "ok": False,
            "status": self.status,
            "reason_code": self.code,
            "message": self.message,
            "blockers": self.blockers,
            "model_requests": 0,
            "provider_requests": 0,
        }


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def digest(value) -> str:
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _now_epoch() -> float:
    return time.time()


def plan_id_for(task_id: str) -> str:
    return PLAN_PREFIX + task_id


def plan_db_path(cfg) -> Path:
    return Path(cfg.data_root) / "var" / "async_jobs" / "plans.sqlite3"


def job_dir(cfg, task_id: str) -> Path:
    return Path(cfg.data_root) / "async_jobs" / task_id


def _deadline_epoch(task: dict) -> float:
    spec = task.get("async") or {}
    start = protocol.parse_iso(task["received_at"]).timestamp()
    deadline = start + int(spec.get("deadline_seconds") or 0)
    units = spec.get("units") or []
    if spec.get("rework_of") and units and units[0].get("runner_mode") == "host_team":
        feedback = json.loads(units[0]["prompt"]).get("feedback")
        if feedback:
            deadline = min(deadline, feedback["deadline"])
    return deadline


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _read_only_plan(path: Path):
    if not path.is_file():
        return None
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _plan_event(c, plan_id, name, step_id=None):
    if c is None:
        return None
    if step_id is None:
        row = c.execute(
            "SELECT detail FROM plan_events WHERE plan_id=? AND event=? "
            "ORDER BY id DESC LIMIT 1", (plan_id, name)).fetchone()
    else:
        row = c.execute(
            "SELECT detail FROM plan_events WHERE plan_id=? AND step_id=? AND event=? "
            "ORDER BY id DESC LIMIT 1", (plan_id, step_id, name)).fetchone()
    return json.loads(row[0]) if row else None


def _plan_row(c, plan_id):
    if c is None:
        return None
    try:
        return plan_store.get_plan(c, plan_id)
    except Exception:
        return None


def job_admission(task: dict, cfg) -> dict:
    """The immutable admission document.  Its digest is the plan fingerprint."""
    spec = task["async"]
    return {
        "schema": "agenthub.async-admission/1",
        "job_id": task["task_id"],
        "plan_id": plan_id_for(task["task_id"]),
        "task_content_sha256": task["content_sha256"],
        "project_id": task["project_id"],
        "goal": task["goal"],
        "execution_tier": spec["execution_tier"],
        "parent_job_id": spec.get("parent_job_id"),
        "depth": int(spec.get("depth") or 0),
        "rework_of": spec.get("rework_of"),
        "deadline_seconds": int(spec["deadline_seconds"]),
        "deadline_at": _deadline_epoch(task),
        "max_launches": int(spec.get("max_launches") or len(spec["units"])),
        "job_dir": "async_jobs/" + task["task_id"],
        "units": spec["units"],
        "test_only": spec["execution_tier"] == async_protocol.TIER_SYNTHETIC,
        "created_at": task["received_at"],
    }


def plan_spec_for(task: dict, cfg) -> SimpleNamespace:
    admission = job_admission(task, cfg)
    fingerprint = digest(admission)
    budget = {
        "total_launches": int(admission["max_launches"]),
        "max_timeout_seconds": max(int(unit["timeout_seconds"])
                                   for unit in admission["units"]),
    }
    steps = []
    for seq, unit in enumerate(admission["units"]):
        steps.append({
            "step_id": unit["unit_id"],
            "seq": seq,
            "task_id": "%s.%s" % (admission["plan_id"], unit["unit_id"]),
            "route_level": "L2",
            "execution_mode": "AGENT_ASYNC",
            "task_type": "agent_job",
            "handler": ("synthetic_worker"
                        if admission["execution_tier"] == async_protocol.TIER_SYNTHETIC
                        else "online_worker"),
            "input_files": [item["path"] for item in unit["inputs"]],
            "objective": unit["prompt"][:200],
            "output_schema": "agenthub.async-unit-result/1",
            "acceptance_checks": ["artifact_sha256"],
            "dependencies": list(unit["depends_on"]),
            "model_profile": {"worker": unit["worker"], "model": unit["model"]},
            "budget": {"max_launches": 1,
                       "timeout_seconds": int(unit["timeout_seconds"])},
            "escalation_conditions": [],
        })
    raw = {
        "objective": admission["goal"],
        "data_class": ("SYNTHETIC_ASYNC"
                       if admission["test_only"] else "OWNER_ONLINE_ASYNC"),
        "plan_md": "ASYNC_ADMISSION.json",
        "acceptance_authority": ["leader", "independent-verifier"],
        "budget": budget,
        "async": admission,
    }
    spec = SimpleNamespace(
        plan_id=admission["plan_id"], version="async-1",
        fingerprint=fingerprint, md_sha256=fingerprint,
        md_semantic_sha256=fingerprint, raw=raw, budget=budget, steps=steps,
        admission=admission,
    )
    return spec


def register_plan(cfg, task: dict) -> SimpleNamespace:
    spec = plan_spec_for(task, cfg)
    path = plan_db_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    plan_store.init_plan_db(str(path))
    target = str(job_dir(cfg, task["task_id"]))
    Path(target).mkdir(parents=True, exist_ok=True)
    with closing(plan_store.connect(str(path))) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            plan_store._register_plan_locked(conn, spec, target)
            if not _plan_event(conn, spec.plan_id, ADMITTED):
                plan_store._event(conn, spec.plan_id, None, ADMITTED, spec.admission)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return spec


def _snapshot_inputs(cfg, task: dict) -> Path:
    target = job_dir(cfg, task["task_id"])
    root = Path(cfg.project_root(task["project_id"]))
    marker = protocol.project_marker(root)
    content_root = root / marker["content_root"]
    for unit in task["async"]["units"]:
        for item in unit["inputs"]:
            source = protocol.resolve_file(content_root, item["path"])
            dest = target / "inputs" / unit["unit_id"] / item["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_file():
                if protocol.sha256_file(dest) != item["sha256"]:
                    raise AsyncJobError(
                        "INPUT_SNAPSHOT_CONFLICT",
                        "job input snapshot differs for %s/%s" % (unit["unit_id"], item["path"]))
                continue
            # Publish through a private temporary file: a concurrent reader must
            # never observe a partially written snapshot.  A hard link publishes
            # the complete file without replacing an existing reader's handle.
            temporary = dest.with_name(
                dest.name + ".tmp-%s" % os.urandom(8).hex())
            try:
                shutil.copyfile(source, temporary)
                if protocol.sha256_file(temporary) != item["sha256"]:
                    raise AsyncJobError(
                        "INPUT_SNAPSHOT_HASH_MISMATCH",
                        "input changed while the job snapshot was written: %s"
                        % item["path"])
                try:
                    os.link(str(temporary), str(dest))
                except FileExistsError:
                    pass
                except OSError:
                    if not dest.is_file():
                        os.replace(str(temporary), str(dest))
            finally:
                temporary.unlink(missing_ok=True)
            if (not dest.is_file()
                    or protocol.sha256_file(dest) != item["sha256"]):
                raise AsyncJobError(
                    "INPUT_SNAPSHOT_HASH_MISMATCH",
                    "input changed while the job snapshot was written: %s"
                    % item["path"])
    return target


def _task_events(store_obj: TaskStore, task_id: str) -> list[dict]:
    return store_obj.events(task_id)


def _has_task_event(store_obj: TaskStore, task_id: str, action: str) -> bool:
    return any(item.get("action") == action for item in _task_events(store_obj, task_id))


def _read_draft_verified(path: Path, expected_sha: str,
                         attempts: int = 50) -> str:
    """Read a published draft, tolerating a concurrent reader on Windows."""
    for index in range(attempts):
        try:
            text = path.read_text(encoding="utf-8")
        except PermissionError:
            if index + 1 == attempts:
                raise
            time.sleep(.01)
            continue
        if protocol.sha256_text(text) != expected_sha:
            raise AsyncJobError(
                "TASK_ID_CONFLICT", "task_id already has a different draft")
        return text
    raise AsyncJobError("TASK_ID_CONFLICT", "draft could not be read")


def _publish_draft_once(path: Path, text: str, expected_sha: str) -> None:
    """Publish one immutable draft without replacing an existing file.

    A hard link is atomic and, unlike ``os.replace``, cannot invalidate a
    concurrent reader's open handle on Windows.  The loser of a publish race
    simply verifies the winner's bytes.
    """
    if path.is_file():
        _read_draft_verified(path, expected_sha)
        return
    temporary = path.with_name(path.name + ".tmp-%s" % os.urandom(8).hex())
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        if protocol.sha256_file(temporary) != expected_sha:
            raise AsyncJobError("TASK_ID_CONFLICT", "draft staging failed")
        try:
            os.link(str(temporary), str(path))
        except FileExistsError:
            pass
        except OSError:
            if not path.is_file():
                # Filesystems without hard links still get a single publish;
                # the target did not exist when this branch was entered.
                store.atomic_write_text(path, text)
    finally:
        temporary.unlink(missing_ok=True)
    _read_draft_verified(path, expected_sha)


class AsyncJobService:
    def __init__(self, cfg, task_store: TaskStore, caller_id: str, *,
                 role: str = "LEADER", session_id: str | None = None,
                 parent_job_id: str | None = None):
        self.cfg = cfg
        self.store = task_store
        self.caller_id = caller_id or "unknown"
        self.role = str(role or "LEADER").upper()
        self.session_id = session_id
        self.parent_env = parent_job_id

    # --------------------------------------------------------------- submit
    def submit(self, job: dict, *, task_id: str | None = None) -> dict:
        if not isinstance(job, dict):
            raise AsyncJobError("JOB_SPEC_INVALID", "job must be an object")
        project_id = job.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            raise AsyncJobError("PROJECT_ID_MISSING", "job.project_id is required")
        root = self.cfg.project_root(project_id)
        marker = protocol.project_marker(root)
        request_key = job.get("idempotency_key")
        if request_key is None:
            request_key = digest({"project_id": project_id, "goal": job.get("goal"),
                                  "units": job.get("units")})[:32]
        if (not isinstance(request_key, str)
                or not protocol.IDEMPOTENCY_RE.match(request_key)):
            raise AsyncJobError(
                "IDEMPOTENCY_KEY_INVALID",
                "idempotency_key must be 8-128 characters of [A-Za-z0-9._:-]")
        task_id = task_id or job.get("task_id")
        if task_id is None:
            task_id = "N02-ASYNC-" + sha256(
                (request_key + "\0" + project_id).encode("utf-8")).hexdigest()[:8].upper()
        if not protocol.TASK_ID_RE.match(task_id):
            raise AsyncJobError("TASK_ID_INVALID", "task_id must look like N02-XXXXXXXX")

        async_block = {key: job[key] for key in (
            "units", "execution_tier", "parent_job_id", "depth", "rework_of",
            "deadline_seconds", "max_launches") if key in job}
        async_block["schema"] = async_protocol.SCHEMA
        raw = {
            "schema": protocol.SCHEMA_V4,
            "task_id": task_id,
            "project_id": project_id,
            "goal": job.get("goal"),
            "constraints": job.get("constraints") or [],
            "async": async_block,
            "idempotency_key": request_key,
        }
        if job.get("expires_at"):
            raw["expires_at"] = job["expires_at"]
        try:
            from . import engineering_team
            if "synthetic_team" in job:
                raise AsyncJobError("TEAM_HOST_ONLY", "team configuration belongs to the host")
            if engineering_team.enrolled(self.cfg, project_id):
                self._synthetic_gate()
                if "units" in job or job.get("constraints"):
                    raise AsyncJobError("TEAM_HOST_ONLY", "only a goal is allowed for host teams")
                goal = protocol._require_str(job.get("goal"), "goal", 1, 2000)
                parent = job.get("rework_of")
                settings = self.cfg.raw["projects"][project_id]["synthetic_team"]
                policy = settings.get("review_rework") if isinstance(settings, dict) else None
                if parent and policy:
                    from .team_rework import token
                    if (self.role != "SUPERVISOR" or not isinstance(parent, str)
                            or request_key != token(parent) or job.get("task_id") or job.get("parent_job_id")
                            or job.get("expires_at") != self.store.task(parent)["approval_expires_at"]):
                        raise AsyncJobError("CORRECTION_REFUSED", "requires host-generated correction")
                team = engineering_team.load(self.cfg, project_id, goal, rework_of=parent)
                marker = dict(marker, host_units=team.units)
                async_block["units"] = team.units
            elif "units" not in job and isinstance(job.get("goal"), str):
                from .repo_execution import deadline_policy, repair_intent
                if repair_intent(job["goal"]) and job.get("execution_tier") != "OWNER_ONLINE":
                    self._synthetic_gate()
                    marker = deadline_policy(self.cfg, project_id, marker)
            payload = protocol.normalize_draft(
                raw, project_root=root, project=marker, moment=protocol.now_utc())
        except protocol.DraftError as exc:
            raise AsyncJobError(exc.code, exc.message) from None

        self._validate_role_and_parent(payload)
        if payload["async"]["execution_tier"] == async_protocol.TIER_ONLINE:
            self._online_gate(payload)
        else:
            self._synthetic_gate()

        existing = self.store.find_by_idempotency(request_key)
        if existing is not None:
            if existing["content_sha256"] != payload["content_sha256"]:
                raise AsyncJobError(
                    "IDEMPOTENCY_CONFLICT",
                    "idempotency_key was already used with a different async job")
            return self._existing(existing["task_id"], duplicate=True)

        target = job_dir(self.cfg, task_id)
        target.mkdir(parents=True, exist_ok=True)
        draft_path = target / "draft.json"
        draft_text = canonical({key: value for key, value in raw.items()
                                if key != "expires_at"})
        expected_draft_sha = protocol.sha256_text(draft_text)
        _publish_draft_once(draft_path, draft_text, expected_draft_sha)
        file_sha = protocol.sha256_file(draft_path)
        try:
            outcome = self.store.receive(
                payload, draft_path=str(draft_path), file_sha256=file_sha,
                submitted_by=self.caller_id, actor="async-submit")
        except StoreError as exc:
            if exc.code in ("IDEMPOTENCY_CONFLICT", "TASK_ID_CONFLICT"):
                raise AsyncJobError(exc.code, exc.message) from None
            raise
        if outcome["result"] == "duplicate":
            return self._existing(outcome["duplicate_of"], duplicate=True)
        self._ensure_admitted(task_id)
        return self.status(task_id, duplicate=False)

    def _existing(self, task_id: str, *, duplicate: bool) -> dict:
        self._ensure_admitted(task_id)
        return self.status(task_id, duplicate=duplicate)

    def _ensure_admitted(self, task_id: str) -> dict:
        task = self.store.task(task_id)
        if not task.get("async"):
            raise AsyncJobError("NOT_ASYNC_JOB", "task is not an async job")
        if task["async"]["execution_tier"] != async_protocol.TIER_SYNTHETIC:
            self._online_gate(task)
        self._synthetic_gate()
        _snapshot_inputs(self.cfg, task)
        register_plan(self.cfg, task)
        if not _has_task_event(self.store, task_id, TASK_ADMITTED):
            self.store.event(task_id, TASK_ADMITTED, actor="async-host",
                             state=task["state"],
                             detail={"plan_id": plan_id_for(task_id),
                                     "plan_sha256": plan_spec_for(task, self.cfg).fingerprint})
        if task["state"] == store.RECEIVED:
            self._approve(task)
        return self.store.task(task_id)

    def _approve(self, task: dict) -> None:
        epoch = epoch_gate.binding_fields(self.cfg, conn=self.store.db)
        expires_at = task["expires_at"]
        binding = approval.binding(
            task, approved_by=SYNTHETIC_APPROVER, expires_at=expires_at,
            client=self.cfg.submitter, epoch=epoch)
        try:
            self.store.approve(task["task_id"], approved_by=SYNTHETIC_APPROVER,
                               digest=approval.digest_of(binding),
                               expires_at=expires_at,
                               console="synthetic async admission")
        except StoreError as exc:
            fresh = self.store.task(task["task_id"])
            if fresh["state"] != store.APPROVED:
                raise AsyncJobError("APPROVAL_REFUSED", str(exc)) from None

    def _synthetic_gate(self) -> None:
        if os.environ.get("AGENTHUB_ASYNC_EXECUTION") != "synthetic":
            raise AsyncJobError(
                "SYNTHETIC_EXECUTION_NOT_ENABLED",
                "synthetic async execution requires AGENTHUB_ASYNC_EXECUTION=synthetic")
        if os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test":
            raise AsyncJobError(
                "SYNTHETIC_EXECUTION_REQUIRES_TEST_ROOT",
                "synthetic async execution is only available in an isolated test root")
        root = Path(self.cfg.data_root)
        if not root.is_absolute() or os.environ.get("AGENTHUB_DATA_DIR"):
            raise AsyncJobError(
                "SYNTHETIC_EXECUTION_REQUIRES_TEST_ROOT",
                "AGENTHUB_DATA_DIR must be unset for the local Broker profile")
        if str(root) != os.path.abspath(str(root)):
            raise AsyncJobError("TEST_ROOT_NOT_ABSOLUTE", "test root must be absolute")

    def _online_gate(self, payload: dict) -> None:
        # A plugin verdict cannot substitute for a live, isolated execution port.
        raise AsyncJobError(
            "ONLINE_EXECUTION_BLOCKED",
            "no production identity/cost/host-isolation authority adapter is provisioned; "
            "online model execution stays blocked",
            status="BLOCKED", blockers=ONLINE_BLOCKERS)

    def _validate_role_and_parent(self, payload: dict) -> None:
        if self.role not in ("LEADER", "OWNER", "WORKER", "SUPERVISOR"):
            raise AsyncJobError("JOB_ROLE_INVALID", "unknown host role %r" % self.role)
        spec = payload["async"]
        parent_id = spec.get("parent_job_id")
        if self.parent_env and parent_id != self.parent_env:
            raise AsyncJobError(
                "PARENT_BINDING_MISMATCH",
                "the host is bound to parent %s but the job declares %s"
                % (self.parent_env, parent_id))
        if self.role == "WORKER":
            allowed = (self.parent_env and parent_id == self.parent_env and int(spec["depth"]) == 1
                       and len(spec["units"]) == 1
                       and not spec["units"][0]["depends_on"])
            if not allowed:
                raise AsyncJobError(
                    "WORKER_RECURSION_FORBIDDEN",
                    "a Worker may only create one leaf unit under its own parent; "
                    "it may not create a Leader task or sub-plan")
        if parent_id is None:
            return
        parent = self.store.task(parent_id)
        if not parent.get("async"):
            raise AsyncJobError("PARENT_NOT_FOUND", "parent job is not an async job")
        if parent["project_id"] != payload["project_id"]:
            raise AsyncJobError("PARENT_PROJECT_MISMATCH",
                                "child job must stay in the parent project")
        parent_depth = int((parent["async"] or {}).get("depth") or 0)
        if parent_depth >= 1:
            raise AsyncJobError("JOB_DEPTH_EXCEEDED",
                                "worker sub-jobs are leaves; depth 2 is forbidden")
        if int(spec["depth"]) != parent_depth + 1:
            raise AsyncJobError("JOB_DEPTH_INVALID", "child depth must be parent depth + 1")
        if self.role == "WORKER" and parent["state"] not in (store.RUNNING, store.SUCCEEDED):
            raise AsyncJobError("PARENT_NOT_ACTIVE",
                                "a Worker subtask requires a RUNNING parent job")

    # --------------------------------------------------------------- query
    def status(self, task_id: str, *, duplicate: bool = False) -> dict:
        task = self.store.task(task_id)
        if not task.get("async"):
            raise AsyncJobError("NOT_ASYNC_JOB", "task is not an async job")
        plan_path = plan_db_path(self.cfg)
        conn = _read_only_plan(plan_path)
        try:
            # Read the Engine events and their step rows from one SQLite snapshot.
            if conn is not None:
                conn.execute("BEGIN")
            plan_id = plan_id_for(task_id)
            plan = _plan_row(conn, plan_id)
            admission = (_plan_event(conn, plan_id, ADMITTED)
                         or job_admission(task, self.cfg))
            steps = {row["step_id"]: row for row in (
                plan_store.all_steps(conn, plan_id) if conn and plan else [])}
            events = {unit["unit_id"]: _plan_event(conn, plan_id, UNIT_RESULT,
                                                   unit["unit_id"])
                      for unit in admission["units"]}
            terminal = _plan_event(conn, plan_id, TERMINAL)
            cancel = _plan_event(conn, plan_id, CANCEL_REQUESTED)
            reconciled = _plan_event(conn, plan_id, RECONCILED)
        finally:
            if conn is not None:
                conn.close()

        units = []
        for unit in admission["units"]:
            step = steps.get(unit["unit_id"])
            result = events.get(unit["unit_id"]) or {}
            state = result.get("status") or STEP_STATE.get(
                (step["status"] if step else "PENDING"), "QUEUED")
            units.append({
                "unit_id": unit["unit_id"],
                "worker": unit["worker"],
                "model": unit["model"],
                "state": state,
                "reason_code": (step["error_code"] if step else None)
                               or result.get("reason_code"),
                "attempt_id": (step["attempt_id"] if step else None),
                "run_id": (step["launch_run_id"] or step["run_id"]) if step else None,
                "launch_phase": (step["launch_phase"] if step else None),
                "launch_id": result.get("launch_id"),
                "orchestration": result.get("orchestration"),
                "artifacts": result.get("artifacts") or [],
                "tree_empty": result.get("tree_empty"),
                "process_exited": result.get("process_exited"),
                "active_processes": result.get("active_processes"),
                "exit_code": result.get("exit_code"),
            })

        plan_status = plan["status"] if plan else None
        state = self._overall_state(task, units, plan_status)
        if terminal and task["state"] == store.RUNNING:
            # Engine marker persisted but the N02 terminal write is unconfirmed.
            state = "UNCERTAIN"
        cancel_requested = bool(cancel) or task["state"] == store.REJECTED
        test_only = bool(admission.get("test_only"))
        usage = ({"state": "MEASURED", "model_requests": 0, "provider_requests": 0,
                  "input_tokens": None, "output_tokens": None, "total_tokens": None,
                  "credits": None}
                 if test_only else
                 {"state": "UNKNOWN", "model_requests": None, "provider_requests": None,
                  "input_tokens": None, "output_tokens": None, "total_tokens": None,
                  "credits": None})
        correction = {}
        if (state == "FAILED" and not admission.get("rework_of")
                and not admission.get("parent_job_id") and admission["units"]
                and admission["units"][0]["runner_mode"] == "host_team"):
            from .team_rework import child_id, rejection
            policy = json.loads(admission["units"][0]["prompt"]).get("review_rework")
            if policy and rejection(units, policy):
                child = child_id(self.store, task_id)
                refused = self.store.db.execute(
                    "SELECT detail FROM events WHERE task_id=? AND action='correction_refused' "
                    "ORDER BY event_id DESC LIMIT 1", (task_id,)).fetchone()
                correction = dict(correction_id=child, correction_eligible=not refused,
                                  correction_refusal=json.loads(refused[0]) if refused else None)
        deadline_at = float(admission["deadline_at"])
        return {
            "ok": True,
            "schema": "agenthub.async-job/1",
            "job_id": task_id,
            "plan_id": plan_id,
            "state": state,
            "status": state,
            "duplicate": bool(duplicate),
            **correction,
            "project_id": task["project_id"],
            "goal": task["goal"],
            "execution_tier": admission["execution_tier"],
            "test_only": test_only,
            "parent_job_id": admission.get("parent_job_id"),
            "depth": admission.get("depth"),
            "rework_of": admission.get("rework_of"),
            "units": units,
            **({"repository_plan": json.loads(admission["units"][0]["prompt"].rsplit(" [", 1)[0])}
               if admission["units"] and admission["units"][0]["runner_mode"] == "repair_repo_probe"
               else {}),
            "cancel_requested": cancel_requested,
            "cancel_requested_at": (cancel or {}).get("at"),
            "deadline_at": _iso_from_epoch(deadline_at),
            "deadline_epoch": deadline_at,
            "deadline_expired": _now_epoch() > deadline_at,
            "plan_state": plan_status,
            "terminal": terminal,
            "terminal_evidence": (terminal or {}).get("terminal_evidence"),
            "reconciliation": reconciled,
            "artifacts": [item for unit in units for item in unit["artifacts"]],
            "usage": usage,
            "model_requests": usage["model_requests"],
            "provider_requests": usage["provider_requests"],
            "received_at": task["received_at"],
            "updated_at": task["updated_at"],
            "task_state": task["state"],
            "result_status": task.get("result_status"),
            "next_action": self._next_action(state, cancel_requested),
        }

    @staticmethod
    def _overall_state(task: dict, units: list[dict], plan_status: str | None) -> str:
        if task["state"] == store.RECEIVED:
            return "QUEUED"
        if task["state"] == store.SUCCEEDED:
            return "COMPLETED"
        if task["state"] == store.REJECTED:
            return "CANCELLED"
        if task["state"] == store.INVALIDATED:
            return "BLOCKED"
        if task["state"] == store.UNCERTAIN:
            return "UNCERTAIN"
        if task["state"] == store.FAILED:
            result = str(task.get("result_status") or task.get("controller_status") or "")
            if "CANCELLED" in result:
                return "CANCELLED"
            if "TIMEOUT" in result:
                return "TIMEOUT"
            if "BLOCKED" in result:
                return "BLOCKED"
            return "FAILED"
        if plan_status == plan_store.QUARANTINED_PLAN_STATUS:
            return "UNCERTAIN"
        states = {unit["state"] for unit in units}
        if "UNCERTAIN" in states:
            return "UNCERTAIN"
        if "RUNNING" in states:
            return "RUNNING"
        if "TIMEOUT" in states:
            return "TIMEOUT"
        if "BLOCKED" in states:
            return "BLOCKED"
        if "CANCELLED" in states and states <= {"CANCELLED", "COMPLETED"}:
            return "CANCELLED"
        if states and states <= {"COMPLETED"}:
            # Artifacts are settled; the supervisor still has to publish the
            # N02 terminal row.  Do not report COMPLETED before that exists.
            return "COMPLETED" if task["state"] == store.SUCCEEDED else "RUNNING"
        if "QUEUED" in states:
            # Once the supervisor has crossed APPROVED -> RUNNING, a queued
            # unit is waiting behind a running/completed sibling, not a job
            # that has failed to start.
            return "RUNNING" if task["state"] == store.RUNNING else "QUEUED"
        return "QUEUED" if task["state"] == store.APPROVED else "FAILED"

    @staticmethod
    def _next_action(state: str, cancel_requested: bool) -> str:
        if state == "QUEUED":
            return "run the independent async supervisor"
        if state == "RUNNING":
            return "poll; cancel is an intent until the supervisor proves termination"
        if state == "UNCERTAIN":
            return "reconcile (HELD, no replay)"
        if state == "COMPLETED":
            return "collect / verify artifacts"
        if cancel_requested and state in ("RUNNING", "QUEUED"):
            return "wait for the supervisor's termination evidence"
        return "inspect the job result"

    def list(self, *, project_id: str | None = None, state: str | None = None,
             limit: int = 50) -> dict:
        rows = self.store.list_tasks(limit=200)["tasks"]
        out = []
        for task in rows:
            if not task.get("async"):
                continue
            if project_id and task["project_id"] != project_id:
                continue
            try:
                view = self.status(task["task_id"])
            except Exception:
                continue
            if state and view["state"] != state:
                continue
            out.append({
                "job_id": task["task_id"],
                "project_id": task["project_id"],
                "goal": task["goal"],
                "state": view["state"],
                "execution_tier": view["execution_tier"],
                "units": len(view["units"]),
                "cancel_requested": view["cancel_requested"],
                "deadline_at": view["deadline_at"],
                "received_at": task["received_at"],
            })
            if len(out) >= max(1, min(int(limit), 200)):
                break
        return {"ok": True, "jobs": out, "returned": len(out)}

    # --------------------------------------------------------------- control
    def cancel(self, task_id: str, *, reason: str = "LEADER_CANCELLED") -> dict:
        task = self.store.task(task_id)
        if not task.get("async"):
            raise AsyncJobError("NOT_ASYNC_JOB", "task is not an async job")
        if task["state"] in (store.SUCCEEDED, store.UNCERTAIN):
            return self.status(task_id)
        if task["state"] in (store.REJECTED, store.INVALIDATED):
            return self.status(task_id)
        if task["state"] in (store.RECEIVED, store.APPROVED):
            if task["state"] == store.RECEIVED:
                self.store.reject(task_id, reason="CANCELLED_BEFORE_APPROVAL",
                                  actor=self.caller_id)
            else:
                self.store.reject(task_id, reason="CANCELLED_BEFORE_START",
                                  actor=self.caller_id)
            self._close_unstarted_plan(task_id, "CANCELLED_BEFORE_START")
            return self.status(task_id)
        if task["state"] == store.RUNNING:
            if not _has_task_event(self.store, task_id, TASK_CANCEL):
                self.store.event(task_id, TASK_CANCEL, actor=self.caller_id,
                                 state=task["state"],
                                 detail={"reason": str(reason)[:300],
                                         "intent_only": True})
            self._record_cancel_intent(task_id, reason)
            return self.status(task_id)
        return self.status(task_id)

    def _record_cancel_intent(self, task_id: str, reason: str) -> None:
        path = plan_db_path(self.cfg)
        if not path.is_file():
            return
        plan_id = plan_id_for(task_id)
        with closing(plan_store.connect(str(path))) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                plan = plan_store.get_plan(conn, plan_id)
                if plan is None:
                    conn.rollback()
                    return
                if not _plan_event(conn, plan_id, CANCEL_REQUESTED):
                    plan_store._event(conn, plan_id, None, CANCEL_REQUESTED, {
                        "at": protocol.now_utc(), "by": self.caller_id,
                        "reason": str(reason)[:300], "intent_only": True})
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _close_unstarted_plan(self, task_id: str, reason: str) -> None:
        path = plan_db_path(self.cfg)
        if not path.is_file():
            return
        plan_id = plan_id_for(task_id)
        with closing(plan_store.connect(str(path))) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                plan = plan_store.get_plan(conn, plan_id)
                if plan is None:
                    conn.rollback()
                    return
                now = plan_store._now()
                for row in plan_store.all_steps(conn, plan_id):
                    if row["status"] == "PENDING":
                        plan_store._update_step(conn, plan_id, row["step_id"], "BLOCKED", {
                            "verdict": "CANCELLED",
                            "error_code": reason,
                            "error_summary": "cancelled before any process was launched",
                        })
                        plan_store._event(conn, plan_id, row["step_id"], UNIT_RESULT, {
                            "status": "CANCELLED", "reason_code": reason,
                            "tree_empty": True, "process_exited": None,
                            "active_processes": 0, "started": False,
                            "artifacts": [],
                        })
                plan_store._event(conn, plan_id, None, TERMINAL, {
                    "status": "CANCELLED", "reason_code": reason,
                    "at": protocol.now_utc(), "replay": "FORBIDDEN",
                    "terminal_evidence": {"started_units": 0, "all_trees_empty": True,
                                          "started": False, "tree_empty": True,
                                          "process_exited": None, "active_processes": 0},
                })
                conn.execute("UPDATE plans SET status='CANCELLED', updated_at=? "
                             "WHERE plan_id=?", (now, plan_id))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def disconnect(self, task_id: str, *, session_id: str | None = None,
                   reason: str = "SESSION_DISCONNECTED") -> dict:
        task = self.store.task(task_id)
        if not task.get("async"):
            raise AsyncJobError("NOT_ASYNC_JOB", "task is not an async job")
        self.store.event(task_id, "async_session_disconnected", actor=self.caller_id,
                         state=task["state"],
                         detail={"session_id": session_id or self.session_id,
                                 "role": self.role, "reason": str(reason)[:300],
                                 "continues": True, "replay": "FORBIDDEN"})
        view = self.status(task_id)
        view.update({
            "detached": True,
            "continues": True,
            "role": self.role,
            "session_id": session_id or self.session_id,
            "replay_allowed": False,
        })
        return view

    def reconcile(self, task_id: str, *, note: str = "") -> dict:
        task = self.store.task(task_id)
        if not task.get("async"):
            raise AsyncJobError("NOT_ASYNC_JOB", "task is not an async job")
        view = self.status(task_id)
        plan_path = plan_db_path(self.cfg)
        plan_id = plan_id_for(task_id)
        fenced = []
        plan_state = view["plan_state"]
        publication_gap = False
        if plan_path.is_file():
            with closing(plan_store.connect(str(plan_path))) as conn:
                plan = plan_store.get_plan(conn, plan_id)
                if plan and plan["status"] == "RUNNING":
                    # quarantine_expired owns its BEGIN IMMEDIATE and rechecks
                    # lease epoch inside it. Never nest a second transaction.
                    from _orphan_recovery import quarantine_expired
                    fenced = quarantine_expired(conn, plan_id, plan["lease_epoch"])
                    plan = plan_store.get_plan(conn, plan_id)
                plan_state = plan["status"] if plan else None
                publication_gap = bool(plan and _plan_event(conn, plan_id, TERMINAL)
                                       and (not plan["owner_token"]
                                            or plan["lease_expires_at"] <= time.time()))
        if (self.store.task(task_id)["state"] == store.RUNNING
                and (plan_state == plan_store.QUARANTINED_PLAN_STATUS or publication_gap)):
            self.store.mark_uncertain(
                task_id, reason="unsettled async execution; no replay",
                controller_status=("PUBLICATION_INTERRUPTED" if publication_gap
                                   else "SUPERVISOR_LOST"), actor=self.caller_id)
        receipt = {
            "resolution": "HELD",
            "replay": "FORBIDDEN",
            "fenced_steps": fenced,
            "plan_state": plan_state,
            "model_requests": 0,
            "at": protocol.iso(protocol.now_utc()),
            "by": self.caller_id,
            "note": str(note)[:300],
        }
        self.store.event(task_id, TASK_RECONCILE, actor=self.caller_id,
                         state=self.store.task(task_id)["state"],
                         detail=receipt)
        if plan_path.is_file():
            with closing(plan_store.connect(str(plan_path))) as conn:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    plan_store._event(conn, plan_id_for(task_id), None, RECONCILED, receipt)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        view = self.status(task_id)
        view["reconciliation"] = receipt
        return view

    def rework(self, task_id: str, job: dict) -> dict:
        old = self.status(task_id)
        if old["state"] == "UNCERTAIN":
            raise AsyncJobError("UNCERTAIN_REPLAY_FORBIDDEN", "resolve the outstanding attempt first")
        if old["state"] not in TERMINAL_STATES and old["state"] not in ("FAILED", "BLOCKED"):
            raise AsyncJobError("JOB_NOT_TERMINAL",
                                "rework requires a terminal job (current: %s)" % old["state"])
        spec = dict(job)
        spec["rework_of"] = task_id
        if not spec.get("idempotency_key"):
            spec["idempotency_key"] = digest({
                "rework_of": task_id,
                "units": spec.get("units"),
                "goal": spec.get("goal"),
                "nonce": protocol.now_utc(),
            })[:32]
        return self.submit(spec)

    # --------------------------------------------------------------- evidence
    def collect(self, task_id: str) -> dict:
        view = self.status(task_id)
        if view["state"] != "COMPLETED":
            raise AsyncJobError("JOB_NOT_COMPLETE",
                                "collect requires COMPLETED (current: %s)" % view["state"])
        report = self._verify_view(task_id, view)
        if not report["verified"]:
            raise AsyncJobError("ARTIFACT_INTEGRITY_FAILED", "job evidence is incomplete",
                                detail={"checks": report["checks"]})
        return {"ok": True, "job_id": task_id, "state": view["state"],
                "artifacts": report["artifacts"], "verification": "REHASHED",
                "model_requests": view["model_requests"]}

    def verify(self, task_id: str) -> dict:
        return self._verify_view(task_id, self.status(task_id))

    def _verify_view(self, task_id, view):
        task = self.store.task(task_id)
        checks = []
        plan_path = plan_db_path(self.cfg)
        conn = _read_only_plan(plan_path)
        try:
            plan_id = plan_id_for(task_id)
            plan = _plan_row(conn, plan_id)
            admission = _plan_event(conn, plan_id, ADMITTED)
            steps = plan_store.all_steps(conn, plan_id) if conn and plan else []
        finally:
            if conn is not None:
                conn.close()
        checks.append({"name": "plan_exists", "ok": plan is not None})
        checks.append({"name": "admission_exists", "ok": admission is not None})
        if plan is not None and admission is not None:
            checks.append({"name": "plan_fingerprint",
                           "ok": plan["plan_sha256"] == digest(admission)})
            checks.append({"name": "task_content_binding",
                           "ok": task["content_sha256"] == admission["task_content_sha256"]})
            checks.append({"name": "unit_count",
                           "ok": len(steps) == len(admission["units"])})
            checks.append({"name": "task_succeeded",
                           "ok": task["state"] == store.SUCCEEDED})
            checks.append({"name": "all_steps_completed",
                           "ok": all(row["status"] == "COMPLETED" for row in steps)})
        checks.append({"name": "approved_units", "ok": admission == job_admission(task, self.cfg)})
        checks.append({"name": "terminal_bytes", "ok": self._terminal_matches(task, view)})
        artifacts, errors = self._verify_artifacts(task_id, view, task)
        checks.append({"name": "artifact_bytes", "ok": not errors,
                       "detail": errors[:10]})
        ledger = {row["name"]: row for row in self.store.artifacts(task_id)}
        checks.append({"name": "artifact_set", "ok": set(ledger) == {a["name"] for a in artifacts}})
        for item in artifacts:
            row = ledger.get(item["name"])
            checks.append({"name": "ledger:%s" % item["name"],
                           "ok": bool(row and row["step_id"] == item["unit_id"]
                                      and all(row[k] == item[k] for k in ("sha256", "size", "rel_path")))})
        verified = all(item["ok"] for item in checks)
        return {"ok": verified, "verified": verified, "job_id": task_id,
                "state": view["state"], "checks": checks, "artifacts": artifacts,
                "model_requests": view["model_requests"]}

    def _terminal_matches(self, task, view):
        terminal = view.get("terminal") or {}
        rel = "async_jobs/%s/job_result.json" % task["task_id"]
        root = Path(self.cfg.data_root).resolve()
        path = root / rel
        try:
            if (terminal.get("status") != "COMPLETED" or view["state"] != "COMPLETED"
                    or terminal.get("replay") != "FORBIDDEN" or path.resolve() != path
                    or terminal.get("result_rel_path") != rel or task.get("result_rel_path") != rel):
                return False
            data = path.read_bytes()
            if any(doc.get("result_sha256") != sha256(data).hexdigest()
                   or doc.get("result_bytes") != len(data) for doc in (terminal, task)):
                return False
            result = json.loads(data)
            return (result["schema"] == "agenthub.async-job-result/1"
                    and result["job_id"] == task["task_id"] and result["plan_id"] == view["plan_id"]
                    and result["state"] == "COMPLETED" and result["test_only"] is True
                    and result["artifacts"] == view["artifacts"]
                    and len(result["units"]) == len(view["units"])
                    and all(old["unit_id"] == live["unit_id"] and old["run_id"] == live["run_id"]
                            and old["orchestration"] == live["orchestration"]
                            and live["state"] == old["status"] == "COMPLETED"
                            for old, live in zip(result["units"], view["units"])))
        except (ValueError, KeyError, OSError, TypeError):
            return False

    def _verify_artifacts(self, task_id: str, view: dict, task):
        artifacts = []
        errors = []
        root = Path(self.cfg.data_root).resolve()
        expected = {u["unit_id"] + "/" + rel:
                    "async_jobs/%s/units/%s/outputs/%s" % (task_id, u["unit_id"], rel)
                    for u in task["async"]["units"] for rel in u["expected_artifacts"]}
        for unit in view["units"]:
            for item in unit.get("artifacts") or []:
                rel = item.get("rel_path")
                if (not rel or item.get("unit_id") != unit["unit_id"]
                        or expected.pop(item.get("name"), None) != rel):
                    errors.append("unexpected artifact %s" % item.get("name"))
                    continue
                path = root / rel
                if not path.is_file() or path.is_symlink() or path.resolve() != path:
                    errors.append("missing artifact %s" % rel)
                    continue
                actual = protocol.sha256_file(path)
                if actual != item.get("sha256"):
                    errors.append("sha256 mismatch %s" % rel)
                    continue
                if path.stat().st_size != item.get("size"):
                    errors.append("size mismatch %s" % rel)
                    continue
                artifacts.append({**item, "path": str(path), "rel_path": rel,
                                  "verified": True})
        errors.extend("missing declared artifact " + name for name in expected)
        return artifacts, errors
