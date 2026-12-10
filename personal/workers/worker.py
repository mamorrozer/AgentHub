"""Eight-method worker contract wired to the PERSONAL_LOCAL Host Launch Broker.

The operation names and result envelope are the TASK 28 contract from
``agenthub_workers``. The lifecycle is deliberately *not* BaseWorkerAdapter:
that class hardcodes argv to adapter-built CLI arguments and cwd to
``run_root/work``, while the personal bridge must execute the caller's exact
``command`` in the caller's exact absolute ``cwd``. All contract helpers
(identity, envelopes, manifest verification, launch-request builder and broker
port) are reused unmodified.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil

from agenthub_workers.broker_port import HostLaunchBrokerPort, build_launch_request
from agenthub_workers.commands import build_environment
from agenthub_workers.contract import OPERATIONS, make_envelope
from agenthub_workers.ids import IdentityError, identity, run_dir_name, validate_task
from agenthub_workers.manifest import (
    ManifestError, collect_artifacts, normalize_expected_artifacts,
    write_artifact_manifest,
)
from agenthub_workers.status import CLEANABLE_STATUSES, NO_REPLAY_STATUSES
from agenthub_workers.storage import atomic_write_json, append_jsonl, sha256_file, utc_now

from .broker import ISOLATION_CLAIM, MODE

TERMINAL_STATUSES = frozenset({"RESULT_READY", "FAILED", "REJECTED", "CANCELLED",
                               "TIMEOUT", "UNCERTAIN", "BLOCKED", "CLEANED"})


class PersonalLocalWorker:
    """One attempt, one Host broker boundary, eight lifecycle operations."""

    adapter_id = "personal-local-host-adapter"
    client_id = "personal-local"
    client_kind = "host-subprocess"
    supported = True
    test_only = True

    def __init__(self, broker, state_root, task, *, command, cwd,
                 timeout_seconds, expected_artifacts):
        assert tuple(OPERATIONS) == (
            "doctor", "prepare", "start", "poll", "cancel", "reconcile",
            "collect_artifacts", "cleanup"), "worker contract drifted"
        self.broker = broker
        self.port = HostLaunchBrokerPort(broker)
        self.state_root = Path(state_root).resolve()
        self.task = dict(task)
        self.command = list(command)
        self.cwd = str(cwd)
        self.project_root = Path(cwd).resolve()
        self.timeout_seconds = int(timeout_seconds)
        self.expected_artifacts = list(expected_artifacts)
        self.run_root = self.state_root / "runs" / run_dir_name(task)
        self.work_root = self.run_root / "work"
        self.artifacts_before = None
        self.state_path = self.run_root / "state.json"
        self.events_path = self.run_root / "events.jsonl"

    # -------------------------------------------------------------- state
    def _new_document(self):
        return {
            "schema": "agenthub.personal-local-worker-state/1",
            "identity": identity(self.task),
            "status": "NEW", "reason_code": None, "detail": None,
            "request": None, "prepared": None, "launch": None,
            "artifacts": None, "artifact_manifest": None, "outcome": None,
            "stdout_sha256": None, "stderr_sha256": None,
            "previous_status": None, "test_only": True,
        }

    def _load(self):
        if not self.state_path.is_file():
            return None
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, document):
        atomic_write_json(self.state_path, document)
        return document

    def _event(self, document, name, extra=None):
        record = {"at": utc_now(), "event": name, "status": document["status"],
                  "reason_code": document["reason_code"], "extra": extra or {}}
        append_jsonl(self.events_path, record)
        return record

    def _transition(self, document, status, reason_code=None, *, detail=None, **fields):
        document["status"] = status
        document["reason_code"] = reason_code
        document["detail"] = detail
        for key, value in fields.items():
            document[key] = value
        self._save(document)
        self._event(document, status, {"reason_code": reason_code})
        return document

    def _evidence(self, document):
        records = []
        paths = [self.run_root / name for name in (
            "request.json", "state.json", "events.jsonl", "artifacts.json")]
        launch = document.get("launch") or {}
        for name in ("stdout.log", "stderr.log", "launch_fact.json", "outcome_fact.json"):
            if launch.get(name):
                paths.append(Path(launch[name]))
        for path in paths:
            if path.is_file():
                records.append({"path": str(path), "sha256": sha256_file(path),
                                "bytes": path.stat().st_size})
        return records

    def _envelope(self, operation, document, *, status=None, reason_code=None,
                  detail=None, data=None):
        ids = self.task
        return make_envelope(
            operation, status or document["status"], self.adapter_id, self.client_id,
            client_version=None, model_id=None,
            leader_task_id=ids.get("leader_task_id") or ids.get("task_id"),
            plan_id=ids.get("plan_id"), step_id=ids.get("step_id"),
            run_id=ids.get("run_id"), attempt_id=ids.get("attempt_id"),
            session_id=None, reason_code=reason_code or document.get("reason_code"),
            reason_detail=detail if detail is not None else document.get("detail"),
            evidence=self._evidence(document), data=data or {},
        )

    def snapshot(self):
        document = self._load()
        return json.loads(json.dumps(document)) if document else None

    # -------------------------------------------------------------- doctor
    def doctor(self):
        broker_doctor = self.port.doctor()
        ready = broker_doctor.get("status") in {"SUPPORTED_TEST_ONLY", "READY", "SUPPORTED"}
        document = self._new_document()
        document["status"] = "SUPPORTED_TEST_ONLY" if ready else "BLOCKED"
        document["reason_code"] = "OK" if ready else "LAUNCH_BROKER_UNAVAILABLE"
        return self._envelope("doctor", document, data={
            "capabilities": broker_doctor.get("capabilities"),
            "broker": broker_doctor.get("broker"),
            "host_fact_verification": broker_doctor.get("host_fact_verification"),
            "isolation_mode": MODE, "isolation_claim": ISOLATION_CLAIM,
            "is_sandbox": False, "real_client_status": "NOT_RUN",
            "operation_contract": list(OPERATIONS),
        })

    # ------------------------------------------------------------- prepare
    def prepare(self):
        try:
            validate_task(self.task)
        except (IdentityError, ValueError) as exc:
            document = self._new_document()
            self._transition(document, "REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope("prepare", document)
        existing = self._load()
        if existing is not None:
            return self._envelope("prepare", existing, reason_code="IDEMPOTENT_REPLAY",
                                  data={"idempotent": True})
        document = self._new_document()
        self._run_root_mkdirs()
        try:
            expected = normalize_expected_artifacts(self.expected_artifacts)
        except ManifestError as exc:
            self._transition(document, "REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope("prepare", document)
        try:
            self._stage_project()
            from personal.workers.codex_bridge import _expected_before
            expected_paths = [item["path"] if isinstance(item, dict) else str(item)
                              for item in expected]
            self.artifacts_before = _expected_before(self.project_root, expected_paths)
        except Exception as exc:  # fail closed if a contained worktree cannot be prepared
            self._transition(document, "BLOCKED", "LOCAL_WORKTREE_PREPARE_FAILED",
                             detail="%s: %s" % (type(exc).__name__, exc))
            return self._envelope("prepare", document)
        try:
            env = build_environment({}, test_only=True)
        except ValueError as exc:
            self._transition(document, "REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope("prepare", document)
        prompt_sha = hashlib.sha256(self.task["prompt"].encode("utf-8")).hexdigest()
        budget = {"unit": "personal_local_launches", "max_launches": 1,
                  "reserved": 1, "consumed": 0, "released": 0, "test_only": True}
        launch_argv = list(self.command)
        # AgentHub's built-in local_worker receives --project explicitly in
        # addition to cwd. Rebind that argument to this attempt's isolated copy
        # so it cannot bypass the staged cwd and write the live project early.
        for index, part in enumerate(launch_argv[:-1]):
            if part == "--project":
                launch_argv[index + 1] = str(self.work_root)
        request = build_launch_request(
            self.task, adapter_id=self.adapter_id, argv=launch_argv, cwd=str(self.work_root),
            env=env, timeout_seconds=self.timeout_seconds, prompt_sha256=prompt_sha,
            input_manifest_sha256=hashlib.sha256(b"[]").hexdigest(),
            budget=budget, session_id=None,
        )
        # Extended fields are inside the prepared spec but outside the original
        # request digest built by agenthub_workers.
        request["expected_artifacts"] = expected
        request["artifact_root"] = str(self.work_root)
        request["request_sha256"] = hashlib.sha256(json.dumps(
            {k: v for k, v in request.items() if k != "request_sha256"},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False).encode("utf-8")).hexdigest()
        atomic_write_json(self.run_root / "request.json", request)
        document["request"] = request
        self._save(document)
        try:
            prepared = self.port.prepare(request)
        except Exception as exc:
            code = getattr(exc, "code", "LAUNCH_BROKER_REFUSED")
            self._transition(document, "BLOCKED", code, detail=str(exc))
            return self._envelope("prepare", document)
        self._transition(document, "PREPARED", "OK", prepared=prepared)
        return self._envelope("prepare", document, data={
            "launch_id": prepared.get("launch_id"), "isolation_claim": ISOLATION_CLAIM})

    def _run_root_mkdirs(self):
        self.run_root.mkdir(parents=True, exist_ok=True)
        (self.run_root / "outputs").mkdir(parents=True, exist_ok=True)

    def _stage_project(self):
        """Give the local process a symlink-free attempt copy of its project."""
        if not self.project_root.is_dir():
            raise ValueError("project root is not a directory")
        ignored = {".agenthub_personal", ".git", ".venv", "venv", "node_modules",
                   "__pycache__", ".pytest_cache"}
        self.work_root.mkdir(parents=True, exist_ok=False)
        def fail_walk(exc):
            raise exc

        for parent, dirs, files in os.walk(self.project_root, topdown=True,
                                           onerror=fail_walk, followlinks=False):
            source_dir = Path(parent)
            relative_dir = source_dir.relative_to(self.project_root)
            dirs[:] = [name for name in dirs if name not in ignored
                       and not (source_dir / name).is_symlink()]
            target_dir = self.work_root / relative_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in files:
                source = source_dir / name
                if source.is_symlink() or not source.is_file():
                    continue
                shutil.copy2(source, target_dir / name)

    def _quarantine_outputs(self, reason):
        from personal.workers.codex_bridge import _quarantine_artifact_outputs
        return _quarantine_artifact_outputs(self.run_root, reason)

    def _commit_verified_outputs(self, document):
        if document.get("project_commit"):
            return None
        records = (document.get("artifacts") or {}).get("artifacts") or []
        from personal.workers.codex_bridge import _sync_artifacts
        local_direct = any("local_worker.py" in str(part) for part in self.command)
        copied, error = _sync_artifacts(self.project_root, self.run_root,
                                        records, self.artifacts_before or {},
                                        allow_test_authoring=local_direct)
        if error:
            document["project_commit"] = {"status": error, "artifacts": []}
            return error
        document["project_commit"] = {"status": "COMMITTED", "artifacts": copied}
        self._save(document)
        return None

    # ---------------------------------------------------------------- start
    def start(self):
        document = self._load()
        if document is None:
            return self._envelope("start", self._new_document(), status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED",
                                  detail="prepare must be called first")
        if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED",
                                  "RUNNING", "CLEANED"}:
            return self._envelope("start", document, reason_code="IDEMPOTENT_REPLAY",
                                  data={"idempotent": True, "no_second_launch": True})
        if document["status"] in NO_REPLAY_STATUSES:
            return self._envelope("start", document, reason_code="NO_SAFE_REPLAY",
                                  data={"no_second_launch": True,
                                        "next_attempt_required": True})
        if document["status"] != "PREPARED":
            return self._envelope("start", document, reason_code="PROCESS_NOT_STARTED")
        try:
            response = self.port.start(document["prepared"])
        except Exception as exc:
            code = getattr(exc, "code", "LAUNCH_BROKER_REFUSED")
            self._transition(document, "BLOCKED", code, detail=str(exc))
            return self._envelope("start", document)
        if not response.get("started"):
            self._transition(document, "FAILED", "PROCESS_NOT_STARTED",
                             detail=response.get("detail"))
            return self._envelope("start", document)
        self._transition(document, "RUNNING", "OK", launch=response,
                         host_fact_verified=response.get("host_fact_verified"))
        return self._envelope("start", document, data={
            "pid": response.get("pid"), "launch_id": response.get("launch_id"),
            "host_fact_verified": response.get("host_fact_verified"),
            "no_second_launch": True})

    # ----------------------------------------------------------------- poll
    def poll(self):
        document = self._load()
        if document is None:
            return self._envelope("poll", self._new_document(), status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED")
        if document["status"] != "RUNNING":
            return self._envelope("poll", document)
        try:
            response = self.port.poll(document["launch"])
        except Exception as exc:
            self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail=str(exc), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope("poll", document)
        state = str(response.get("state") or response.get("status") or "").upper()
        if state in {"RUNNING", "STARTED", "POLLED", "ALIVE"}:
            return self._envelope("poll", document, status="RUNNING", reason_code="OK",
                                  data={"broker_state": state,
                                        "elapsed_seconds": response.get("elapsed_seconds")})
        if state in {"TIMEOUT", "TIMED_OUT", "OUTPUT_LIMIT_EXCEEDED"} or response.get(
                "timed_out") is True:
            self._ingest_outcome(document, response)
            self._transition(document, "TIMEOUT", "TIMEOUT",
                             detail=response.get("detail"), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope("poll", document)
        if state in {"CANCELLED", "CANCELED"} or response.get("cancelled") is True:
            self._ingest_outcome(document, response)
            self._transition(document, "CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope("poll", document)
        if state in {"UNKNOWN", "DISCONNECTED", "NO_LIVE_HANDLE"}:
            self._ingest_outcome(document, response)
            self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail=response.get("detail"), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope("poll", document)
        if state in {"EXITED", "COMPLETED", "SUCCEEDED", "FAILED", "FINISHED"}:
            return self._ingest_terminal(document, response)
        self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                         detail="broker poll returned %s" % (state or "UNKNOWN"),
                         replay_allowed=False, next_attempt_required=True)
        return self._envelope("poll", document)

    def _ingest_outcome(self, document, response):
        outcome = response.get("outcome_fact")
        if outcome:
            document["outcome"] = outcome
            document["stdout_sha256"] = outcome.get("stdout_sha256")
            document["stderr_sha256"] = outcome.get("stderr_sha256")
            self._save(document)

    def _ingest_terminal(self, document, response):
        if document.get("status") == "RESULT_READY" and document.get("project_commit", {}).get("status") == "COMMITTED":
            return self._envelope("poll", document)
        self._ingest_outcome(document, response)
        exit_code = response.get("exit_code")
        if exit_code not in (None, 0):
            self._collect(document, verify=False)
            self._transition(document, "FAILED", "PROCESS_EXITED_NONZERO",
                             detail="client exit code %s" % exit_code,
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope("poll", document)
        self._collect(document, verify=True)
        if not document.get("artifacts", {}).get("verified"):
            records = document["artifacts"]["artifacts"]
            reason = next((a["reason"] for a in records if a.get("reason")),
                          "ARTIFACT_MISSING")
            self._quarantine_outputs(reason)
            self._transition(document, "REJECTED", reason,
                             detail="declared artifact verification failed; process success is not accepted",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope("poll", document)
        commit_error = self._commit_verified_outputs(document)
        if commit_error:
            self._transition(document, "REJECTED", commit_error,
                             detail="artifact batch was not committed safely",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope("poll", document)
        self._transition(document, "RESULT_READY", "OK", replay_allowed=False,
                         next_attempt_required=False)
        return self._envelope("poll", document)

    def _collect(self, document, *, verify=True):
        request = document.get("request") or {}
        expected = request.get("expected_artifacts") or []
        source = Path(request.get("artifact_root") or self.cwd)
        # Snapshot declared outputs into the attempt's own outputs directory so
        # later verification is independent of the caller's directory.
        for entry in expected:
            rel = entry["path"] if isinstance(entry, dict) else str(entry)
            src = source / rel
            dst = self.run_root / "outputs" / rel
            try:
                resolved = src.resolve()
                resolved.relative_to(source.resolve())
                # Create nested output parents BEFORE the snapshot.  The old
                # `dst.parent.is_dir()` guard skipped any artifact whose path
                # contains a subdirectory (e.g. inputs/requirements.json).
                if resolved.is_file() and not resolved.is_symlink():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if not dst.exists():
                        dst.write_bytes(resolved.read_bytes())
            except (OSError, ValueError):
                continue
        result = collect_artifacts(self.run_root, expected, self.task)
        manifest = write_artifact_manifest(self.run_root, self.task, result)
        document["artifacts"] = result
        document["artifact_manifest"] = manifest.name
        self._save(document)
        return result

    # -------------------------------------------------------------- cancel
    def cancel(self):
        document = self._load()
        if document is None:
            return self._envelope("cancel", self._new_document(), status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED")
        if document["status"] in {"CANCELLED", "CLEANED"}:
            return self._envelope("cancel", document, reason_code="IDEMPOTENT_REPLAY",
                                  data={"idempotent": True})
        if document["status"] == "PREPARED":
            self._transition(document, "CANCELLED", "CANCELLED",
                             detail="cancelled before broker start",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope("cancel", document)
        if document["status"] != "RUNNING":
            return self._envelope("cancel", document)
        try:
            response = self.port.cancel(document["launch"])
        except Exception as exc:
            self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail=str(exc), replay_allowed=False,
                             next_attempt_required=True)
            return self._envelope("cancel", document)
        state = str(response.get("state") or response.get("status") or "").upper()
        self._ingest_outcome(document, response)
        if state in {"CANCELLED", "CANCELED", "TERMINATED"}:
            self._transition(document, "CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
        else:
            self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail="cancel outcome %s" % (state or "UNKNOWN"),
                             replay_allowed=False, next_attempt_required=True)
        return self._envelope("cancel", document)

    # ----------------------------------------------------------- reconcile
    def reconcile(self, *, actor, note):
        if not actor or not note:
            return self._envelope("reconcile", self._load() or self._new_document(),
                                  status="BLOCKED", reason_code="INPUT_INVALID",
                                  detail="explicit actor and note are required")
        document = self._load()
        if document is None:
            return self._envelope("reconcile", self._new_document(), status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED")
        try:
            response = self.port.reconcile(document.get("launch"))
        except Exception as exc:
            return self._envelope("reconcile", document, status="UNCERTAIN",
                                  reason_code="UNKNOWN_REQUIRES_RECONCILE",
                                  detail=str(exc))
        state = str(response.get("state") or response.get("status") or "").upper()
        stable = {k: v for k, v in response.items() if k != "elapsed_seconds"}
        payload = {"broker_response": stable, "actor": actor, "note": note,
                   "decision": {"broker_state": state,
                                "started": response.get("started"),
                                "exit_code": response.get("exit_code")}}
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                           separators=(",", ":"),
                                           allow_nan=False).encode("utf-8")).hexdigest()
        receipt = {"schema": "agenthub.reconcile-receipt/1", "evidence_sha256": digest,
                   "actor": actor, "note": note, "decision": payload["decision"],
                   "at": utc_now(), "test_only": True}
        receipt_path = self.run_root / ("reconcile-%s.json" % digest[:16])
        if not receipt_path.exists():
            atomic_write_json(receipt_path, receipt)
        if state in {"EXITED", "COMPLETED", "SUCCEEDED", "FAILED", "FINISHED"}:
            self._ingest_terminal(document, response)
        elif state in {"TIMEOUT", "TIMED_OUT"}:
            self._ingest_outcome(document, response)
            self._transition(document, "TIMEOUT", "TIMEOUT", replay_allowed=False,
                             next_attempt_required=True)
        elif state in {"CANCELLED", "CANCELED"}:
            self._ingest_outcome(document, response)
            self._transition(document, "CANCELLED", "CANCELLED", replay_allowed=False,
                             next_attempt_required=True)
        elif state in {"RUNNING", "STARTED", "ALIVE"}:
            self._transition(document, "RUNNING", "OK", replay_allowed=False,
                             next_attempt_required=False)
        else:
            self._transition(document, "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE",
                             detail="reconcile did not establish a safe disposition",
                             replay_allowed=False, next_attempt_required=True)
        return self._envelope("reconcile", document,
                              data={"evidence_sha256": digest, "idempotent": False})

    # ----------------------------------------------------- collect_artifacts
    def collect_artifacts(self):
        document = self._load()
        if document is None:
            return self._envelope("collect_artifacts", self._new_document(),
                                  status="BLOCKED", reason_code="PROCESS_NOT_STARTED")
        if not document.get("request"):
            return self._envelope("collect_artifacts", document, status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED")
        result = self._collect(document, verify=True)
        if not result["verified"]:
            reason = next((a["reason"] for a in result["artifacts"] if a.get("reason")),
                          "ARTIFACT_MISSING")
            if document["status"] not in {"RESULT_READY", "FAILED", "CANCELLED",
                                          "CLEANED", "TIMEOUT"}:
                self._transition(document, "REJECTED", reason,
                                 detail="artifact verification failed; no process success accepted",
                                 replay_allowed=False, next_attempt_required=True)
            return self._envelope("collect_artifacts", document, status="REJECTED",
                                  reason_code=reason)
        if document["status"] == "RESULT_READY":
            return self._envelope("collect_artifacts", document, status="RESULT_READY",
                                  reason_code="OK", data={"verified": True})
        return self._envelope("collect_artifacts", document, status=document["status"],
                              data={"verified": True})

    # ------------------------------------------------------------- cleanup
    def cleanup(self):
        document = self._load()
        if document is None:
            return self._envelope("cleanup", self._new_document(), status="BLOCKED",
                                  reason_code="PROCESS_NOT_STARTED")
        if document["status"] == "CLEANED":
            return self._envelope("cleanup", document, reason_code="IDEMPOTENT_REPLAY",
                                  data={"idempotent": True})
        if document["status"] == "RUNNING" or document["status"] not in CLEANABLE_STATUSES:
            return self._envelope("cleanup", document, status="BLOCKED",
                                  reason_code="CLEANUP_REFUSED_NOT_TERMINAL")
        launch = document.get("launch")
        if launch:
            try:
                self.port.cleanup(launch)
            except Exception as exc:
                return self._envelope("cleanup", document, status="UNCERTAIN",
                                      reason_code="UNKNOWN_REQUIRES_RECONCILE",
                                      detail=str(exc))
        previous = document["status"]
        self._transition(document, "CLEANED", "CLEANED", previous_status=previous,
                         replay_allowed=False, next_attempt_required=True,
                         cleanup={"evidence_retained": True})
        return self._envelope("cleanup", document)
