"""Shared lifecycle implementation for CLI/worker adapters."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from .broker_port import (
    BrokerError, HostLaunchBrokerPort, build_launch_request,
)
from .budget import BudgetError, BudgetLedger
from .commands import build_environment
from .contract import make_envelope
from .ids import IdentityError, identity, run_dir_name, validate_task
from .manifest import (
    ManifestError, collect_artifacts, normalize_expected_artifacts,
    stage_inputs, write_artifact_manifest,
)
from .state import WorkerState
from .status import CLEANABLE_STATUSES, NO_REPLAY_STATUSES
from .storage import atomic_write_json, path_lock, read_json, sha256_file, utc_now
from .security_tier import ExecutionTier, tier_contract
from .stdio import read_text

OPERATIONS = (
    "doctor", "prepare", "start", "poll", "cancel", "reconcile",
    "collect_artifacts", "cleanup",
)


def _hash_value(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _status_of(response):
    return str(response.get("state") or response.get("status") or "").upper()


class BaseWorkerAdapter:
    """One real client identity, one Host broker boundary, eight operations."""

    adapter_id = "base-worker"
    client_id = "base"
    client_kind = "unknown"
    auto_dispatch_candidate = False
    supported = False

    def __init__(self, config, broker, state_root, *, adapter_id=None, client_id=None):
        self.config = dict(config or {})
        self.adapter_id = adapter_id or self.config.get("adapter_id") or self.adapter_id
        self.client_id = client_id or self.config.get("client_id") or self.client_id
        self.state_root = Path(state_root).resolve()
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.test_only = self.config.get("test_only") is True
        self.real_mode = self.config.get("real_mode") is True
        self.client_version = self.config.get("client_version")
        self.model_id = self.config.get("model")
        self.timeout_seconds = int(self.config.get("timeout_seconds", 30))
        self._broker = None
        self._broker_error = None
        try:
            self._broker = HostLaunchBrokerPort(
                broker,
                trust_catalogue=self.config.get("_production_trust_catalogue"),
                deployment=self.config.get("_production_deployment"),
                security_policy=self.config.get("_production_security_policy"),
                expected_scope=self.config.get("_production_expected_scope"),
            )
        except BrokerError as exc:
            self._broker_error = exc

    # ------------------------------------------------------------------ ids
    def _run_root(self, task):
        return self.state_root / "runs" / run_dir_name(task)

    def _state_for(self, task):
        return WorkerState(self._run_root(task), task)

    def _identity(self, task):
        return identity(task) if task else {
            "leader_task_id": None, "plan_id": None, "step_id": None,
            "run_id": None, "attempt_id": None, "task_id": None, "client_id": self.client_id,
        }

    def _base_envelope(self, operation, task, status, reason_code, **kwargs):
        ids = self._identity(task)
        envelope = make_envelope(
            operation, status, self.adapter_id, self.client_id,
            client_version=self.client_version,
            model_id=kwargs.pop("model_id", self.model_id),
            leader_task_id=ids["leader_task_id"], plan_id=ids["plan_id"],
            step_id=ids["step_id"], run_id=ids["run_id"],
            attempt_id=ids["attempt_id"], reason_code=reason_code,
            reason_detail=kwargs.pop("reason_detail", None), **kwargs,
        )
        if self.real_mode:
            tier_value = self.config.get("execution_tier") or ExecutionTier.REAL_LOW_PRIVILEGE.value
            contract = tier_contract(tier_value)
            envelope["test_only"] = False
            envelope["execution_tier"] = contract["execution_tier"]
            envelope["execution_mode"] = contract["execution_mode"]
            envelope["production_eligible"] = contract["production_eligible"]
            envelope["data"]["test_only"] = False
            envelope["data"]["mode"] = contract["execution_mode"]
            envelope["data"]["execution_tier"] = contract["execution_tier"]
            envelope["data"]["production_eligible"] = contract["production_eligible"]
            envelope["data"]["not_a_sandbox"] = contract["not_a_sandbox"]
            envelope["data"]["real_client_status"] = "VERIFIED"
        return envelope

    def _envelope_for_state(self, operation, state, *, status=None, reason_code=None,
                            detail=None, data=None, budget=None):
        document = state if isinstance(state, dict) else state.get()
        task = {
            "task_id": document["identity"]["task_id"],
            "leader_task_id": document["identity"]["leader_task_id"],
            "plan_id": document["identity"]["plan_id"],
            "step_id": document["identity"]["step_id"],
            "run_id": document["identity"]["run_id"],
            "attempt_id": document["identity"]["attempt_id"],
            "client_id": document["identity"]["client_id"],
        }
        return self._base_envelope(
            operation, task, status or document["status"],
            reason_code or document["reason_code"],
            session_id=document.get("session_id"),
            reason_detail=detail if detail is not None else document.get("reason_detail"),
            budget=budget if budget is not None else document.get("budget"),
            evidence=self._evidence(document),
            data={
                "client_report": document.get("client_report"),
                **({"process_observation": document["process_observation"]}
                   if "process_observation" in document else {}),
                "artifacts": document.get("artifacts"),
                "replay_allowed": document.get("replay_allowed", False),
                "next_attempt_required": document.get("next_attempt_required", False),
                "prepared": document.get("prepared"),
                "launch": self._public_launch(document.get("launch")),
                "start_outcome": document.get("start_outcome"),
                "idempotent": (data or {}).get("idempotent", False),
                "test_only": not self.real_mode,
                **(data or {}),
            },
        )

    def _evidence(self, document):
        run_root = self.state_root / "runs" / run_dir_name({
            "task_id": document["identity"]["task_id"],
            "plan_id": document["identity"]["plan_id"],
            "step_id": document["identity"]["step_id"],
            "run_id": document["identity"]["run_id"],
            "attempt_id": document["identity"]["attempt_id"],
            "client_id": document["identity"]["client_id"],
        })
        records = []
        for name in ("request.json", "state.json", "events.jsonl",
                      "stdout.log", "stderr.log", "artifacts.json"):
            path = run_root / name
            if path.is_file():
                try:
                    records.append({
                        "path": name,
                        "sha256": sha256_file(path),
                        "bytes": path.stat().st_size,
                    })
                except OSError:
                    continue
        return records

    @staticmethod
    def _public_launch(launch):
        if not isinstance(launch, dict):
            return launch
        public = {}
        for key, value in launch.items():
            if key in {"response", "launch_fact"}:
                continue
            if key == "stdout_path" or key == "stderr_path":
                # Keep only the basename so a real broker cannot leak a host path.
                public[key] = Path(str(value)).name if value else None
            else:
                public[key] = value
        return public

    # --------------------------------------------------------------- checks
    def _preflight(self):
        # Real client mode is an explicit, locally approved profile.  The
        # adapter still never spawns a process, reads a credential or changes
        # system state; only the injected verified Host broker launches.
        if not self.real_mode and not self.test_only:
            return {"ok": False, "reason_code": "PREFLIGHT_NOT_APPROVED",
                    "detail": "neither real_mode nor test_only is approved"}
        if self.config.get("enabled") is not True:
            return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                    "detail": "client is disabled in configuration"}
        approval_key = "real_preflight_approved" if self.real_mode else "preflight_approved"
        if self.config.get(approval_key) is not True:
            return {"ok": False, "reason_code": "PREFLIGHT_NOT_APPROVED",
                    "detail": "%s is not approved" % approval_key}
        executable = self.config.get("executable")
        if not isinstance(executable, str) or not executable:
            return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                    "detail": "executable is not configured"}
        executable_path = Path(executable)
        if not executable_path.is_absolute() or not executable_path.is_file():
            return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                    "detail": "configured executable is not an absolute regular file"}
        actual = sha256_file(executable_path)
        pin = self.config.get("executable_sha256")
        if self.real_mode or pin is not None:
            if not isinstance(pin, str) or pin.lower() != actual.lower():
                return {"ok": False, "reason_code": "BINARY_PIN_MISMATCH",
                        "detail": "executable SHA-256 does not match the pin"}
        if self._broker_error is not None or self._broker is None:
            return {"ok": False, "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                    "detail": str(self._broker_error or "no Host broker")}
        broker_doctor = self._broker.doctor()
        tier = (self.config.get("execution_tier") or
                (ExecutionTier.REAL_LOW_PRIVILEGE.value if self.real_mode
                 else ExecutionTier.TEST_ONLY.value))
        allowed = ({"SUPPORTED_TEST_ONLY", "READY", "SUPPORTED"} if not self.real_mode
                   else {"READY", "SUPPORTED"})
        if broker_doctor.get("status") not in allowed:
            return {"ok": False, "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                    "detail": broker_doctor.get("detail") or broker_doctor.get("status")}
        if self.real_mode and broker_doctor.get("host_fact_verification") != "VERIFIED":
            return {"ok": False, "reason_code": "HOST_FACT_UNVERIFIED",
                    "detail": "real provider modes require a cryptographically verified Host launch fact"}
        if self.real_mode and tier == ExecutionTier.LOCAL_TRUSTED_OWNER.value:
            if (broker_doctor.get("local_owner_ready") is not True
                    or broker_doctor.get("execution_tier") != tier
                    or broker_doctor.get("production_eligible") is not False):
                return {"ok": False, "reason_code": "LOCAL_OWNER_TRUST_NOT_READY",
                        "detail": "LOCAL_TRUSTED_OWNER Host Trust and non-sandbox claim are not verified"}
        elif self.real_mode:
            if not broker_doctor.get("production_ready"):
                ready_report = self._broker.production_ready_report()
                if not ready_report.get("ready"):
                    return {
                        "ok": False,
                        "reason_code": ready_report.get("code") or "PRODUCTION_HOST_NOT_READY",
                        "detail": ready_report.get("detail") or "production Host Broker is not READY",
                    }
        return {
            "ok": True, "reason_code": "OK",
            "executable_sha256": actual,
            "broker": broker_doctor,
        }

    def doctor(self):
        checks = {}
        status = "BLOCKED"
        reason = "CLIENT_UNVERIFIED"
        detail = ("Real logged-in client profile is ready" if self.real_mode
                  else "No real client handshake was run in TASK 28")
        if not self.supported:
            reason = "CLIENT_NOT_AVAILABLE"
            detail = "This adapter is not an automatic dispatch candidate"
            return self._base_envelope("doctor", None, status, reason, reason_detail=detail,
                                       data={"capabilities": self.capabilities()})
        if not self.test_only and not self.real_mode:
            return self._base_envelope(
                "doctor", None, "BLOCKED", "PREFLIGHT_NOT_APPROVED",
                reason_detail="neither synthetic nor real profile is approved",
                data={"capabilities": self.capabilities(), "real_client_status": "NOT_RUN"},
            )
        try:
            pre = self._preflight()
            checks["executable_sha256"] = pre.get("executable_sha256")
            checks["broker"] = pre.get("broker")
            if pre["ok"]:
                status = "SUPPORTED" if self.real_mode else "SUPPORTED_TEST_ONLY"
                reason = "OK"
                detail = ("Real client profile is ready through the verified Host broker"
                          if self.real_mode else
                          "Synthetic STDIO path is ready; real client remains NOT_RUN")
            else:
                reason = pre["reason_code"]
                detail = pre.get("detail")
        except OSError as exc:
            reason = "CLIENT_NOT_AVAILABLE"
            detail = "executable could not be hashed: %s" % exc
        return self._base_envelope(
            "doctor", None, status, reason,
            reason_detail=detail,
            data={
                "capabilities": self.capabilities(),
                "checks": checks,
                "real_client_status": "VERIFIED" if self.real_mode else "NOT_RUN",
                "test_only": not self.real_mode,
                "model_request": "NONE",
            },
        )

    def capabilities(self):
        return {
            "operation_contract": list(OPERATIONS),
            "transport": self.client_kind,
            "auto_dispatch_candidate": bool(self.auto_dispatch_candidate),
            "test_only_verified": bool(self.test_only) and not self.real_mode,
            "real_client_status": "VERIFIED" if self.real_mode else "NOT_RUN",
            "personal_local_profile": self.config.get("profile") == "PERSONAL_LOCAL",
            "supports": {name: self.supported for name in OPERATIONS},
        }

    # --------------------------------------------------------------- prepare
    def prepare(self, task):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("prepare", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        state = self._state_for(task)
        try:
            existing = state.get()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            return self._envelope_for_state("prepare", existing, status=existing["status"],
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        state.create(self.adapter_id)
        pre = self._preflight()
        if not pre["ok"]:
            state.transition("BLOCKED", pre["reason_code"], detail=pre.get("detail"))
            return self._envelope_for_state("prepare", state)
        try:
            expected = normalize_expected_artifacts(task["expected_artifacts"])
        except ManifestError as exc:
            state.transition("REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope_for_state("prepare", state)
        try:
            staged_inputs = stage_inputs(self._run_root(task), task["inputs"])
        except ManifestError as exc:
            reason = "SENSITIVE_INPUT_REFUSED" if "SENSITIVE_INPUT_REFUSED" in str(exc) else (
                "INPUT_HASH_MISMATCH" if "INPUT_HASH_MISMATCH" in str(exc) else "INPUT_INVALID")
            state.transition("REJECTED", reason, detail=str(exc))
            return self._envelope_for_state("prepare", state)
        budget_max = (task.get("budget") or {}).get(
            "max_launches", self.config.get("max_launches", 1))
        ledger = BudgetLedger(self._run_root(task), budget_max,
                              test_only=not self.real_mode)
        try:
            reservation = ledger.reserve(task)
        except BudgetError as exc:
            state.transition("BLOCKED", "BUDGET_EXHAUSTED", detail=str(exc))
            return self._envelope_for_state("prepare", state, budget=ledger.snapshot())
        work_dir = self._run_root(task) / "work"
        output_dir = self._run_root(task) / "outputs"
        work_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        session_id = task.get("session_id")
        argv = self.build_argv(task, work_dir, session_id)
        env = build_environment(self.config, test_only=not self.real_mode)
        prompt_sha = hashlib.sha256(task["prompt"].encode("utf-8")).hexdigest()
        input_sha = _hash_value(staged_inputs)
        effective_timeout = (
            int(task["timeout_seconds"])
            if isinstance(task.get("timeout_seconds"), int) and task["timeout_seconds"] > 0
            else self.timeout_seconds
        )
        request = build_launch_request(
            task, adapter_id=self.adapter_id, argv=argv, cwd=work_dir, env=env,
            timeout_seconds=effective_timeout, prompt_sha256=prompt_sha,
            input_manifest_sha256=input_sha, budget=reservation["snapshot"],
            session_id=session_id, real_mode=self.real_mode,
            execution_tier=self.config.get("execution_tier"),
        )
        local_request = {
            "schema": "agenthub.worker-request/1",
            "identity": identity(task),
            "prompt": task["prompt"],
            "prompt_sha256": prompt_sha,
            "inputs": staged_inputs,
            "expected_artifacts": expected,
            "session_id": session_id,
            "argv_sha256": _hash_value(argv),
            "timeout_seconds": effective_timeout,
            "launch_request": request,
            "created_at": utc_now(),
            "test_only": not self.real_mode,
        }
        atomic_write_json(self._run_root(task) / "request.json", local_request)
        state.update(
            request=local_request, budget=reservation["snapshot"],
            session_id=session_id,
        )
        try:
            prepared = self._broker.prepare(request)
        except BrokerError as exc:
            ledger.release(task, reason=exc.code)
            state.transition("BLOCKED", exc.code, detail=exc.detail,
                             budget=ledger.snapshot())
            return self._envelope_for_state("prepare", state)
        state.transition(
            "PREPARED", "OK", prepared=prepared, budget=ledger.snapshot(),
            session_id=session_id,
        )
        state.event("PREPARED", {"argv_sha256": local_request["argv_sha256"]})
        return self._envelope_for_state("prepare", state)

    def build_argv(self, task, work_dir, session_id):
        raise NotImplementedError

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        raise NotImplementedError

    # ----------------------------------------------------------------- start
    def start(self, task):
        """Start one attempt at most once; the state-file lock closes races."""
        try:
            validate_task(task)
            state = self._state_for(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("start", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        with path_lock(state.path):
            return self._start_locked(task, state)

    def _start_locked(self, task, state):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("start", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("start", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="prepare must be called first")
        if document["status"] == "RUNNING":
            return self._envelope_for_state(
                "start", document, status="RUNNING",
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True, "no_second_launch": True},
            )
        if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED"}:
            return self._envelope_for_state(
                "start", document, status=document["status"],
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True, "no_second_launch": True},
            )
        if document["status"] in NO_REPLAY_STATUSES:
            return self._envelope_for_state(
                "start", document, status=document["status"],
                reason_code="NO_SAFE_REPLAY",
                data={"idempotent": False, "no_second_launch": True,
                      "next_attempt_required": True},
            )
        if document["status"] != "PREPARED":
            status = document["status"]
            reason = ("PROCESS_NOT_STARTED"
                      if status in {"BLOCKED", "REJECTED", "MANUAL_REQUIRED"}
                      else "NO_SAFE_REPLAY")
            return self._envelope_for_state("start", document, status=status,
                                            reason_code=reason)
        if self._broker is None:
            state.transition("BLOCKED", "LAUNCH_BROKER_UNAVAILABLE",
                             detail=str(self._broker_error or "no broker"),
                             start_outcome="NOT_STARTED")
            return self._envelope_for_state("start", state)
        try:
            response = self._broker.start(document["prepared"])
        except BrokerError as exc:
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            disposition = getattr(exc, "start_outcome", None) or "UNKNOWN"
            if disposition == "NOT_STARTED":
                ledger.release(task, reason=exc.code)
                state.transition("BLOCKED", exc.code, detail=exc.detail,
                                 budget=ledger.snapshot(),
                                 start_outcome="NOT_STARTED")
                return self._envelope_for_state("start", state)
            if disposition == "STARTED_UNVERIFIED":
                state.transition("UNCERTAIN", exc.code, detail=exc.detail,
                                 budget=ledger.snapshot(),
                                 start_outcome="STARTED_UNVERIFIED")
                state.event("LAUNCH_STARTED_UNVERIFIED", {
                    "reason_code": exc.code,
                })
                return self._envelope_for_state("start", state)
            state.transition("UNCERTAIN", exc.code, detail=exc.detail,
                             budget=ledger.snapshot(),
                             start_outcome="UNKNOWN")
            return self._envelope_for_state("start", state)
        if not response["started"]:
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            disposition = str(response.get("start_outcome") or "UNKNOWN").upper()
            if disposition not in {"NOT_STARTED", "UNKNOWN", "STARTED_UNVERIFIED"}:
                disposition = "UNKNOWN"
            if disposition == "NOT_STARTED":
                ledger.release(task, reason=response.get("reason_code") or "PROCESS_NOT_STARTED")
                state.transition("FAILED", "PROCESS_NOT_STARTED",
                                 detail=response.get("detail"),
                                 budget=ledger.snapshot(),
                                 start_outcome="NOT_STARTED")
                return self._envelope_for_state("start", state)
            state.transition("UNCERTAIN",
                             response.get("reason_code") or "START_OUTCOME_UNKNOWN",
                             detail=response.get("detail"),
                             budget=ledger.snapshot(),
                             start_outcome=disposition)
            return self._envelope_for_state("start", state)
        ledger = BudgetLedger(self._run_root(task),
                              document["budget"]["max_launches"],
                              test_only=not self.real_mode)
        consumed = ledger.consume(task)
        state.transition(
            "RUNNING", "OK", launch=response, budget=consumed["snapshot"],
            start_outcome="STARTED",
        )
        state.event("LAUNCH_STARTED", {
            "launch_id": response.get("launch_id"),
            "pid_present": response.get("pid") is not None,
            "host_fact_verified": response.get("host_fact_verified"),
        })
        return self._envelope_for_state("start", state)

    # ------------------------------------------------------------------ poll
    def poll(self, task):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("poll", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("poll", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] != "RUNNING":
            return self._envelope_for_state("poll", document)
        if self._broker is None:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)
        try:
            response = self._broker.poll(document["launch"])
        except BrokerError as exc:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail=exc.detail, replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("poll", state)
        broker_state = _status_of(response)
        if broker_state in {"RUNNING", "STARTED", "POLLED", "ALIVE"}:
            return self._envelope_for_state(
                "poll", document, status="RUNNING", reason_code="OK",
                data={"broker_state": broker_state, "elapsed_seconds": response.get("elapsed_seconds")},
            )
        exited, deadline = self._observe_exit(state, document, response)
        if deadline:
            return self._envelope_for_state("poll", state)
        if broker_state in {"CANCELLED", "CANCELED"}:
            state.transition("CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("poll", state)
        if broker_state in {"DISCONNECTED", "UNKNOWN"} or response.get("disconnected"):
            state.transition("UNCERTAIN", "DISCONNECTED" if broker_state == "DISCONNECTED"
                             else "UNKNOWN_REQUIRES_RECONCILE",
                             detail=response.get("detail"), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("poll", state)
        if exited:
            return self._ingest_terminal(state, response)
        state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                         detail="broker poll returned state %s" % (broker_state or "UNKNOWN"),
                         replay_allowed=False, next_attempt_required=True)
        return self._envelope_for_state("poll", state)

    def _observe_exit(self, state, document, response):
        broker_state = _status_of(response)
        exited = broker_state in {"EXITED", "COMPLETED", "SUCCEEDED", "FAILED", "FINISHED"}
        deadline = (broker_state in {"TIMEOUT", "TIMED_OUT"}
                    or response.get("timeout") is True
                    or (exited and response.get("timed_out") is True))
        if exited or deadline:
            observation = {
                "exit_code": response.get("exit_code"),
                "timed_out": True if deadline else (
                    False if response.get("timed_out") is False else None),
            }
            for name, path in (("stdout", self._stdout_path(document, response)),
                               ("stderr", self._stderr_path(document, response))):
                try:
                    observation[name + "_bytes"] = path.stat().st_size if path else None
                except OSError:
                    observation[name + "_bytes"] = None
            state.update(process_observation=observation)
        if deadline:
            state.transition("TIMEOUT", "TIMEOUT", detail=response.get("detail"),
                             replay_allowed=False, next_attempt_required=True)
            state.event("TIMEOUT_OBSERVED", {"broker_state": broker_state})
        return exited, deadline

    def _ingest_terminal(self, state, response):
        document = state.get()
        task = self._task_from_state(document)
        exit_code = response.get("exit_code")
        if exit_code not in (None, 0):
            stdout_path = self._stdout_path(document, response)
            stderr_path = self._stderr_path(document, response)
            stdout_text = read_text(stdout_path)
            stderr_text = read_text(stderr_path)
            parsed = self.parse_stdout(stdout_text, stderr_text, exit_code, task)
            classified = str(parsed.get("reason_code") or "")
            specific_codes = {
                "RATE_LIMITED", "QUOTA_EXHAUSTED", "UNAUTHENTICATED",
                "ACCOUNT_ELIGIBILITY_DENIED", "MODEL_UNAVAILABLE",
                "CLIENT_QUOTA_EXHAUSTED", "CLIENT_AUTH_REQUIRED",
                "CLIENT_PERMISSION_REQUIRED", "CLIENT_ERROR_EVENT",
                "MODEL_MISMATCH", "OUTPUT_SCHEMA_INVALID",
            }
            if not parsed.get("ok") and classified in specific_codes:
                state.transition(
                    "REJECTED", classified,
                    detail=str(parsed.get("detail") or ("client exit code %s" % exit_code)),
                    session_id=parsed.get("session_id"),
                    client_report=parsed.get("client_report"),
                    client_terminal=True, replay_allowed=False,
                    next_attempt_required=True,
                )
            else:
                report = dict(parsed.get("client_report") or {})
                report.setdefault("exit_code", exit_code)
                if not parsed.get("ok") and classified:
                    report.setdefault("parsed_reason_code", classified)
                state.transition(
                    "FAILED", "PROCESS_EXITED_NONZERO",
                    detail="client exit code %s" % exit_code,
                    client_report=report,
                    client_terminal=True, replay_allowed=False,
                    next_attempt_required=True,
                )
            state.event("PROCESS_EXIT", {"exit_code": exit_code})
            return self._envelope_for_state("poll", state)
        stdout_path = self._stdout_path(document, response)
        stderr_path = self._stderr_path(document, response)
        stdout_text = read_text(stdout_path) if stdout_path else ""
        stderr_text = read_text(stderr_path) if stderr_path else ""
        parsed = self.parse_stdout(stdout_text, stderr_text, exit_code, task)
        state.update(stdout_path=str(stdout_path) if stdout_path else None,
                     stderr_path=str(stderr_path) if stderr_path else None)
        if not parsed["ok"]:
            state.transition(
                "REJECTED", parsed["reason_code"], detail=parsed["detail"],
                session_id=parsed.get("session_id"),
                client_report=parsed.get("client_report"),
                client_terminal=True, replay_allowed=False,
                next_attempt_required=True,
            )
            return self._envelope_for_state("poll", state)
        state.update(session_id=parsed.get("session_id"),
                     client_report=parsed.get("client_report"),
                     client_terminal=True)
        artifact_result = collect_artifacts(
            self._run_root(task), document["request"]["expected_artifacts"], task)
        manifest_path = write_artifact_manifest(self._run_root(task), task, artifact_result)
        state.update(artifacts=artifact_result)
        if not artifact_result["verified"]:
            reason = next((a["reason"] for a in artifact_result["artifacts"]
                           if a.get("reason")), "ARTIFACT_MISSING")
            state.transition(
                "REJECTED", reason,
                detail="declared artifact verification failed; client success is not accepted",
                replay_allowed=False, next_attempt_required=True,
                artifact_manifest=manifest_path.name,
            )
            return self._envelope_for_state("poll", state)
        state.transition("RESULT_READY", "OK", replay_allowed=False,
                         next_attempt_required=False,
                         artifact_manifest=manifest_path.name)
        state.event("ARTIFACTS_VERIFIED", {"count": len(artifact_result["artifacts"])})
        return self._envelope_for_state("poll", state)

    def _task_from_state(self, document):
        ids = document["identity"]
        request = document.get("request") or {}
        return {
            "task_id": ids["task_id"], "leader_task_id": ids["leader_task_id"],
            "plan_id": ids["plan_id"], "step_id": ids["step_id"],
            "run_id": ids["run_id"], "attempt_id": ids["attempt_id"],
            "client_id": ids["client_id"],
            "prompt": request.get("prompt") or "",
            "inputs": request.get("inputs") or [],
            "expected_artifacts": request.get("expected_artifacts") or [],
            "real_mode": self.real_mode,
        }

    def _stdout_path(self, document, response):
        value = response.get("stdout_path") or (document.get("launch") or {}).get("stdout_path")
        return self._check_evidence_path(value)

    def _stderr_path(self, document, response):
        value = response.get("stderr_path") or (document.get("launch") or {}).get("stderr_path")
        return self._check_evidence_path(value)

    def _check_evidence_path(self, value):
        if not value:
            return None
        path = Path(str(value)).resolve()
        # Evidence may live in the worker tree or in the launch broker's tree;
        # both sit under the shared state root.  Anything outside it, or a path
        # that is not a regular file, is refused.
        allowed_roots = (self.state_root.resolve(), self.state_root.parent.resolve())
        for base in allowed_roots:
            try:
                path.relative_to(base)
            except ValueError:
                continue
            if path.is_file():
                return path
        return None

    # ---------------------------------------------------------------- cancel
    def cancel(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cancel", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] in {"CANCELLED", "CLEANED"}:
            return self._envelope_for_state("cancel", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            ledger.release(task, reason="CANCELLED_BEFORE_START")
            state.transition("CANCELLED", "CANCELLED",
                             detail="cancelled before broker start",
                             budget=ledger.snapshot(), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        if document["status"] != "RUNNING":
            return self._envelope_for_state("cancel", document)
        if self._broker is None:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        try:
            response = self._broker.cancel(document["launch"])
        except BrokerError as exc:
            state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail=exc.detail, replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        broker_state = _status_of(response)
        if broker_state in {"CANCELLED", "CANCELED", "TERMINATED"}:
            state.transition("CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        if broker_state in {"NOT_STARTED", "PROCESS_NOT_STARTED"}:
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            ledger.release(task, reason="CANCEL_CONFIRMED_NOT_STARTED")
            state.transition("CANCELLED", "CANCELLED", budget=ledger.snapshot(),
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("cancel", state)
        state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                         detail="cancel outcome %s" % (broker_state or "UNKNOWN"),
                         replay_allowed=False, next_attempt_required=True)
        return self._envelope_for_state("cancel", state)

    # -------------------------------------------------------------- reconcile
    def reconcile(self, task, *, actor=None, note=None):
        if not actor or not note:
            return self._base_envelope("reconcile", task, "BLOCKED", "INPUT_INVALID",
                                       reason_detail="explicit actor and note are required")
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("reconcile", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if self._broker is None:
            return self._envelope_for_state("reconcile", document, status="UNCERTAIN",
                                            reason_code="UNKNOWN_REQUIRES_RECONCILE")
        try:
            response = self._broker.reconcile(document.get("launch"))
        except BrokerError as exc:
            return self._envelope_for_state("reconcile", document, status="UNCERTAIN",
                                            reason_code="UNKNOWN_REQUIRES_RECONCILE",
                                            detail=exc.detail)
        broker_state = _status_of(response)
        decision = {
            "broker_state": broker_state,
            "started": response.get("started"),
            "exit_code": response.get("exit_code"),
        }
        stable_response = dict(response)
        # Elapsed time is an observation, not part of the reconciliation fact.
        stable_response.pop("elapsed_seconds", None)
        receipt_payload = {
            "broker_response": stable_response,
            "actor": actor,
            "note": note,
            "decision": decision,
        }
        evidence_sha = _hash_value(receipt_payload)
        receipt = {
            "schema": "agenthub.reconcile-receipt/1",
            "evidence_sha256": evidence_sha,
            "actor": actor,
            "note": note,
            "decision": decision,
            "at": utc_now(),
            "test_only": not self.real_mode,
        }
        created, _ = state.add_reconcile_receipt(evidence_sha, receipt)
        if not created:
            return self._envelope_for_state("reconcile", state,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True,
                                                  "evidence_sha256": evidence_sha})
        if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED",
                                  "TIMEOUT", "CLEANED", "BLOCKED"}:
            return self._envelope_for_state("reconcile", state,
                                            reason_code=document["reason_code"],
                                            data={"idempotent": False,
                                                  "evidence_sha256": evidence_sha})
        exited, deadline = self._observe_exit(state, document, response)
        if exited or deadline:
            if not deadline:
                self._ingest_terminal(state, response)
            return self._envelope_for_state("reconcile", state,
                                            data={"evidence_sha256": evidence_sha})
        if broker_state in {"NOT_STARTED", "PROCESS_NOT_STARTED"} or response.get("started") is False:
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            ledger.release(task, reason="RECONCILED_NOT_STARTED")
            state.transition("FAILED", "PROCESS_NOT_STARTED",
                             detail="broker evidence proves no process was started",
                             budget=ledger.snapshot(), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("reconcile", state,
                                            data={"evidence_sha256": evidence_sha})
        if broker_state in {"CANCELLED", "CANCELED"}:
            state.transition("CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("reconcile", state,
                                            data={"evidence_sha256": evidence_sha})
        if broker_state in {"TIMEOUT", "TIMED_OUT"}:
            state.transition("TIMEOUT", "TIMEOUT", replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope_for_state("reconcile", state,
                                            data={"evidence_sha256": evidence_sha})
        if broker_state in {"RUNNING", "STARTED", "ALIVE"}:
            state.transition("RUNNING", "OK", replay_allowed=False,
                             next_attempt_required=False)
            return self._envelope_for_state("reconcile", state,
                                            data={"evidence_sha256": evidence_sha})
        state.transition("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                         detail="reconcile did not establish a safe disposition",
                         replay_allowed=False, next_attempt_required=True)
        return self._envelope_for_state("reconcile", state,
                                        data={"evidence_sha256": evidence_sha})

    # -------------------------------------------------------- collect artifacts
    def collect_artifacts(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("collect_artifacts", task, "BLOCKED",
                                       "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        request = document.get("request")
        if not request:
            return self._envelope_for_state("collect_artifacts", document,
                                            status="BLOCKED", reason_code="PROCESS_NOT_STARTED")
        result = collect_artifacts(
            self._run_root(task), request["expected_artifacts"], task)
        manifest = write_artifact_manifest(self._run_root(task), task, result)
        state.update(artifacts=result, artifact_manifest=manifest.name)
        if not result["verified"]:
            reason = next((a["reason"] for a in result["artifacts"] if a.get("reason")),
                          "ARTIFACT_MISSING")
            if document["status"] not in {"RESULT_READY", "FAILED", "CANCELLED", "CLEANED"}:
                state.transition("REJECTED", reason,
                                 detail="artifact verification failed; no client success accepted",
                                 replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("collect_artifacts", state,
                                            status="REJECTED", reason_code=reason)
        if document["status"] == "RESULT_READY":
            return self._envelope_for_state("collect_artifacts", state,
                                            status="RESULT_READY", reason_code="OK",
                                            data={"verified": True})
        if document.get("client_terminal") and document["status"] == "RUNNING":
            state.transition("RESULT_READY", "OK", replay_allowed=False,
                             next_attempt_required=False)
            return self._envelope_for_state("collect_artifacts", state,
                                            status="RESULT_READY", reason_code="OK",
                                            data={"verified": True})
        return self._envelope_for_state(
            "collect_artifacts", state, status="PREPARED", reason_code="NOT_TERMINAL",
            data={"verified": True, "artifacts_not_yet_final": True},
        )

    # ---------------------------------------------------------------- cleanup
    def cleanup(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cleanup", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] == "CLEANED":
            return self._envelope_for_state("cleanup", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        if document["status"] == "RUNNING":
            return self._envelope_for_state("cleanup", document, status="BLOCKED",
                                            reason_code="CLEANUP_REFUSED_NOT_TERMINAL")
        if document["status"] not in CLEANABLE_STATUSES:
            return self._envelope_for_state("cleanup", document, status="BLOCKED",
                                            reason_code="CLEANUP_REFUSED_NOT_TERMINAL")
        if self._broker is not None and document["status"] != "PREPARED":
            try:
                self._broker.cleanup(document.get("launch"))
            except BrokerError as exc:
                return self._envelope_for_state("cleanup", document, status="UNCERTAIN",
                                                reason_code="UNKNOWN_REQUIRES_RECONCILE",
                                                detail=exc.detail)
        ledger = None
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(self._run_root(task),
                                  document["budget"]["max_launches"],
                                  test_only=not self.real_mode)
            released = ledger.release(task, reason="CLEANED_BEFORE_START")
            budget = released["snapshot"]
        else:
            budget = document.get("budget")
        previous = document["status"]
        state.transition("CLEANED", "CLEANED", previous_status=previous,
                         replay_allowed=False, next_attempt_required=True,
                         budget=budget, cleanup={"evidence_retained": True})
        state.event("CLEANED", {"previous_status": previous, "evidence_retained": True})
        return self._envelope_for_state("cleanup", state)


class CliWorkerAdapter(BaseWorkerAdapter):
    client_kind = "stdio-cli"
    auto_dispatch_candidate = True
    supported = True

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        raise NotImplementedError
