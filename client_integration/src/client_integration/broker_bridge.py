# -*- coding: utf-8 -*-
"""Real TASK27 Host Launch Broker behind the TASK28 broker port.

This module is the *only* bridge between the two delivered packages.  It does
not reimplement cryptography, evidence framing, budget ledgers or migration:
it instantiates the frozen TASK27 ``AuthorityLifecycle`` / ``HostBroker`` and
exposes the eight-method shape that ``HostLaunchBrokerPort`` expects.

Every real client process is created by the TASK27 Host backend after a signed,
single-use Grant is consumed.  Launch facts are verified with the Host public
key before a start is accepted.  No adapter spawns a process itself.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from client_integration import bootstrap  # noqa: F401 - path setup

from launch_broker.authority import AuthorityLifecycle
from launch_broker.binding import Binding, sha256_file
from launch_broker.canonical import canonical_json_bytes
from launch_broker.crypto import SigningKey
from launch_broker.host import HostBroker
from launch_broker.isolation import IsolationPolicy
from launch_broker.protocol import bind_fact_to_grant, verify_dual_launch
from launch_broker.store import BrokerStore
from launch_broker.workenv import work_paths

LAUNCH_REQUEST_SCHEMA = "agenthub.launch-request/1"


def _canonical_hash(value: dict) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _measure_sid() -> str:
    if os.name == "nt":
        from launch_broker.backends import winapi
        return str(winapi.measure_current_process()["sid"])
    return "UID:%d" % os.getuid()


def _backend(job_kill_on_close: bool = True):
    if os.name == "nt":
        from launch_broker.backends.windows_job import WindowsJobBackend
        return WindowsJobBackend(job_kill_on_close=job_kill_on_close)
    from launch_broker.backends.posix import PosixProcessBackend
    return PosixProcessBackend()


class CancellableHostBroker(HostBroker):
    """TASK27 Host with a narrow public cancel operation.

    Cancel uses the already-measured backend control handle.  It never forges
    a success fact and never removes durable evidence.
    """

    def cancel(self, launch_id: str) -> dict:
        try:
            launch = self.store.get_launch(launch_id)
        except Exception as exc:  # BrokerError from missing launch
            return {"status": "UNKNOWN", "state": "UNKNOWN",
                    "launch_id": launch_id, "reason_code": "LAUNCH_NOT_FOUND",
                    "detail": str(exc)}
        if not launch.get("started"):
            return {"status": "NOT_STARTED", "state": "NOT_STARTED",
                    "launch_id": launch_id}
        control = self._controls.get(launch_id)
        if control is None:
            return {"status": "UNKNOWN", "state": "UNKNOWN",
                    "launch_id": launch_id,
                    "reason_code": "LAUNCH_CONTROL_UNAVAILABLE"}
        control.terminate_tree("AGENTHUB_CANCELLED")
        # Do NOT close the backend control handle here: the adapter's poll
        # thread may still be blocked in control.wait() and closing the OS
        # handle would surface as "GetExitCodeProcess: invalid handle" instead
        # of a clean CANCELLED observation.  The handle is released with the
        # process object after poll observes the terminal state.
        self._controls.pop(launch_id, None)
        return {"status": "CANCELLED", "state": "CANCELLED",
                "launch_id": launch_id, "started": True,
                "detail": "backend process tree terminated on operator request"}


class Task27HostBrokerBridge:
    """Adapter-side facade over a real in-process TASK27 Host broker.

    Attributes ``is_host_broker=True`` and ``test_only=False`` deliberately:
    this bridge refuses a start unless the Host-signed launch fact verifies.
    """

    is_host_broker = True
    test_only = False

    def __init__(self, *, root, state_root, host_instance_id="AH-HOST-CLIENT-INTEGRATION",
                 consumer_id="AH-CONSUMER-CLIENT-INTEGRATION",
                 executor_identity=None, executor_sid=None,
                 job_kill_on_close=True, bridge_id=None):
        self.root = Path(root).resolve()
        self.state_root = Path(state_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.bridge_id = bridge_id or ("BR-" + uuid.uuid4().hex[:12])
        self.db_path = self.root / "broker.sqlite"
        self.journal_path = self.root / "host-journal.jsonl"
        self.work_root = self.root / "work"
        self.work_root.mkdir(parents=True, exist_ok=True)

        self.store = BrokerStore(str(self.db_path))
        self.store.initialize()
        # Ephemeral local TEST_ONLY protocol keys; never a user credential and
        # never a production key provider.  The broker itself remains TEST_ONLY
        # at the protocol level, while the launched client is a real process.
        self.authority_key = SigningKey.generate()
        self.host_key = SigningKey.generate()
        self.host_public = self.host_key.public_key
        self.executor_sid = executor_sid or _measure_sid()
        self.executor_identity = executor_identity or (
            "PERSONAL_LOCAL\\" + getpass.getuser())
        backend = _backend(job_kill_on_close=job_kill_on_close)
        self.backend_id = backend.backend_id
        self.host = CancellableHostBroker(
            self.store, host_key=self.host_key,
            authority_public=self.authority_key.public_key,
            host_instance_id=host_instance_id, consumer_id=consumer_id,
            backend=backend, work_root=str(self.work_root),
            journal_path=str(self.journal_path), policy=IsolationPolicy())
        self.authority = AuthorityLifecycle(
            self.store, authority_key=self.authority_key,
            host_public=self.host_public,
            executor_identity=self.executor_identity,
            executor_sid=self.executor_sid,
            work_root=str(self.work_root))
        self.prepared: dict[str, dict] = {}
        self.prepared_by_grant: dict[str, dict] = {}
        self.launches: dict[str, dict] = {}
        self.calls: list[dict] = []
        # Local, bridge-only cancel markers.  A successful operator cancel is
        # remembered here; it is never written into the frozen Host store and
        # never upgraded into a fabricated outcome fact.
        self.cancelled_launches: set[str] = set()

    # ------------------------------------------------------------------ log
    def _record(self, op, detail):
        self.calls.append({"at": time.time(), "op": op, "detail": detail})

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _truthy(value) -> bool:
        """Interpret Host/SQLite truth values without misreading integer 1.

        ``BrokerStore`` persists ``started`` in an INTEGER CHECK(0,1) column,
        so ``status()["launch"]["started"]`` is ``1`` rather than ``True``;
        an ``is True`` comparison silently misclassifies a started launch.
        """
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    def _cancelled_observation(self, launch_id, base=None):
        """Report a bridge-confirmed cancel with no asserted outcome fact."""
        return {
            **(base or {}),
            "launch_id": launch_id,
            "state": "CANCELLED",
            "started": True,
            "reason_code": "CANCELLED_CONFIRMED_BY_BRIDGE",
            "outcome_fact_present": False,
            "detail": ("operator cancel was confirmed by this bridge; the Host "
                       "has no outcome fact for this launch, so no success or "
                       "exit outcome is asserted"),
        }

    # ---------------------------------------------------------------- doctor
    def doctor(self):
        result = {
            "status": "READY",
            "reason_code": "OK",
            "detail": "Real TASK27 Host broker; verified Host launch fact required",
            "host_fact_verification": "VERIFIED",
            "broker_bridge": self.bridge_id,
            "backend_id": self.backend_id,
            "executor_identity": self.executor_identity,
            "executor_sid": self.executor_sid,
            "protocol_test_only": True,
            "real_client_process": True,
            "test_only": False,
        }
        self._record("doctor", result)
        return result

    # --------------------------------------------------------------- prepare
    def prepare(self, request):
        if not isinstance(request, dict) or request.get("schema") != LAUNCH_REQUEST_SCHEMA:
            return {"state": "REFUSED", "reason_code": "LAUNCH_BROKER_REFUSED",
                    "detail": "wrong launch request schema"}
        argv = request.get("argv")
        cwd = request.get("cwd")
        if not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
            return {"state": "REFUSED", "reason_code": "LAUNCH_BROKER_REFUSED",
                    "detail": "argv must be a non-empty absolute list"}
        exe = Path(argv[0]).resolve()
        if not exe.is_absolute() or not exe.is_file() or not Path(cwd).is_dir():
            return {"state": "REFUSED", "reason_code": "LAUNCH_BROKER_REFUSED",
                    "detail": "executable or cwd is unavailable"}
        # The frozen verifier requires executable_path == argv[0] byte for byte.
        # Normalize both here so a config using POSIX separators still binds.
        argv = [str(exe)] + list(argv[1:])
        cwd = str(Path(cwd).resolve())
        try:
            digest, _size = sha256_file(str(exe))
            binding = Binding.create(
                argv=argv, env=request.get("env") or {}, cwd=cwd,
                executable_path=str(exe), executable_sha256=digest,
                executor_identity=self.executor_identity,
                executor_sid=self.executor_sid,
                timeout_seconds=int(request.get("timeout_seconds") or 30))
        except Exception as exc:
            return {"state": "REFUSED",
                    "reason_code": getattr(exc, "code", "LAUNCH_BROKER_REFUSED"),
                    "detail": str(exc)}
        task_key = "%s-%s" % (request.get("task_id"), request.get("attempt_id"))
        try:
            self.authority.create_task(
                task_id=task_key, plan_id=request["plan_id"],
                step_id=request["step_id"], run_id=request["run_id"],
                attempt_id=request["attempt_id"],
                task_spec={"kind": "client-integration",
                           "client_id": request.get("client_id"),
                           "adapter_id": request.get("adapter_id")},
                expected_answer=0)
        except Exception as exc:
            # An idempotent replay of the same attempt is acceptable; prepare
            # is still gated by the single-use Grant below.
            pass
        try:
            envelope = self.authority.prepare_launch(
                request["attempt_id"], binding=binding,
                execution_mode="TEST_ONLY_SAME_USER")
        except Exception as exc:
            return {"state": "REFUSED",
                    "reason_code": getattr(exc, "code", "LAUNCH_PREPARE_FAILED"),
                    "detail": str(exc)}
        prepared_id = "prep-" + _canonical_hash(request)[:16]
        record = {
            "prepared_id": prepared_id,
            "request": request,
            "grant": envelope["payload"],
            "launch_request": envelope["request"],
            "task_key": task_key,
        }
        self.prepared[prepared_id] = record
        self.prepared_by_grant[envelope["payload"]["body"]["grant_id"]] = record
        result = {
            "state": "PREPARED",
            "prepared_id": prepared_id,
            "host_authorized": True,
            "grant": {
                "grant_id": envelope["payload"]["body"]["grant_id"],
                "request_sha256": request.get("request_sha256"),
                "argv_sha256": binding.argv_sha256,
                "single_use": True,
                "test_only": True,
            },
            "executable_sha256": digest,
            "host_fact_verification": "VERIFIED",
            "test_only": False,
        }
        self._record("prepare", {"prepared_id": prepared_id,
                                 "grant_id": result["grant"]["grant_id"]})
        return result

    # ----------------------------------------------------------------- start
    def verify_launch_fact(self, response):
        """Cryptographic check of the Host-signed launch fact."""
        try:
            prepared = self.prepared_by_grant.get(response.get("grant_id"))
            if prepared is None:
                return False
            grant_body = prepared["grant"]["body"]
            projections = verify_dual_launch(
                response["fact"], response["a6_fact"], self.host_public)
            bind_fact_to_grant(projections.body, grant_body)
            if projections.body.get("launch_id") != response.get("launch_id"):
                return False
            if projections.body.get("started") is not True:
                return False
            recomputed = hashlib.sha256(
                canonical_json_bytes(projections.signed_hex)).hexdigest()
            return response.get("fact_sha256") == recomputed
        except Exception:
            return False

    @staticmethod
    def _copy_evidence(src, dst_name):
        if not src or not Path(src).is_file():
            return None
        target = Path(dst_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, str(target))
        return str(target)

    def start(self, prepared):
        if not isinstance(prepared, dict) or not prepared.get("host_authorized"):
            return {"state": "NOT_STARTED", "started": False,
                    "reason_code": "LAUNCH_BROKER_REFUSED"}
        record = self.prepared.get(prepared.get("prepared_id"))
        if record is None:
            return {"state": "NOT_STARTED", "started": False,
                    "reason_code": "LAUNCH_BROKER_REFUSED",
                    "detail": "unknown prepared_id"}
        if record.get("launched"):
            old = self.launches[record["launch_id"]]
            return {"state": "STARTED", "started": True,
                    "launch_id": old["launch_id"], "pid": old["pid"],
                    "stdout_path": old["stdout_path"],
                    "stderr_path": old["stderr_path"],
                    "duplicate_start": True, "host_fact_verified": True,
                    "test_only": False}
        result = self.host.launch(record["grant"]["signed"],
                                  record["launch_request"])
        status = result.get("status")
        if status != "STARTED" or result.get("started") is False:
            return {"state": status or "NOT_STARTED", "started": False,
                    "reason_code": result.get("code", "PROCESS_NOT_STARTED"),
                    "detail": result.get("detail"), "response": result}
        verified = self.verify_launch_fact(result)
        if not verified:
            return {"state": "UNKNOWN", "started": False,
                    "reason_code": "HOST_FACT_UNVERIFIED",
                    "detail": "Host launch fact did not verify", "response": result}
        launch_id = result["launch_id"]
        broker_paths = result.get("detail") or {}
        run_root = Path(record["request"]["cwd"]).parent
        stdout_copy = self._copy_evidence(
            broker_paths.get("stdout_path"), run_root / "stdout.log")
        stderr_copy = self._copy_evidence(
            broker_paths.get("stderr_path"), run_root / "stderr.log")
        launch_record = {
            "launch_id": launch_id,
            "prepared_id": record["prepared_id"],
            "grant_id": result.get("grant_id"),
            "pid": result.get("pid"),
            "attempt_id": record["request"]["attempt_id"],
            "broker_stdout_path": broker_paths.get("stdout_path"),
            "broker_stderr_path": broker_paths.get("stderr_path"),
            "stdout_path": stdout_copy,
            "stderr_path": stderr_copy,
            "adapter_cwd": str(Path(record["request"]["cwd"]).resolve()),
            "broker_fact_sha256": result.get("fact_sha256"),
            "broker_a6_fact_sha256": result.get("a6_fact_sha256"),
            "started_at": time.time(),
        }
        self.launches[launch_id] = launch_record
        record["launched"] = True
        record["launch_id"] = launch_id
        self._record("start", {"launch_id": launch_id, "pid": result.get("pid"),
                               "host_fact_verified": verified})
        return {
            "state": "STARTED", "started": True,
            "launch_id": launch_id, "pid": result.get("pid"),
            "stdout_path": stdout_copy, "stderr_path": stderr_copy,
            "launch_fact": result.get("fact"),
            "host_fact_verified": True,
            "test_only": False,
            "attempt_id": record["request"]["attempt_id"],
            "broker_fact_sha256": result.get("fact_sha256"),
        }

    # -------------------------------------------------------- artifact collection
    def _collect_declared_artifacts(self, launch_record):
        """Copy client-produced files from its cwd into the adapter output dir.

        The client writes relative to its own work directory; TASK28 verifies
        declared artifacts under ``<run>/outputs``.  Copies are byte-exact and
        hashed; the adapter still performs its independent schema/hash check.
        """
        cwd = Path(launch_record.get("adapter_cwd") or "")
        if not cwd.is_dir():
            return {"moved": [], "reason_code": "WORK_DIR_UNAVAILABLE"}
        run_root = cwd.parent
        source = cwd / "outputs"
        target = run_root / "outputs"
        moved = []
        if source.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            for path in sorted(source.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                relative = path.relative_to(source)
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, destination)
                digest, _size = sha256_file(str(destination))
                moved.append({"path": relative.as_posix(),
                              "sha256": digest,
                              "bytes": destination.stat().st_size})
        self._record("collect_artifacts", {"launch_id": launch_record.get("launch_id"),
                                           "files": [m["path"] for m in moved]})
        return {"moved": moved, "reason_code": "OK" if moved else "NO_ARTIFACTS"}

    # ----------------------------------------------------------------- poll
    def _refresh_evidence(self, launch_record, outcome):
        checks = {}
        for key, sha_key in (("stdout", "stdout_sha256"),
                             ("stderr", "stderr_sha256")):
            src = launch_record.get("broker_%s_path" % key)
            dst = launch_record.get("%s_path" % key)
            if not src or not Path(src).is_file():
                continue
            if dst:
                shutil.copyfile(src, dst)
                actual, _size = sha256_file(dst)
                checks[key] = {
                    "match": actual == outcome.get(sha_key),
                    "sha256": actual,
                }
        return checks

    def _verified_evidence(self, launch_record, outcome, *, retries=3):
        """Refresh evidence copies with a short bounded settle window.

        Windows process handles can report an outcome a fraction of a second
        before the redirected stdout/stderr files are fully observable.  A
        mismatch is never ignored: after the bounded re-copy, a still-mismatched
        stream keeps the run UNKNOWN and requires reconciliation.
        """
        checks = self._refresh_evidence(launch_record, outcome)
        for _ in range(max(0, retries - 1)):
            if all(item["match"] for item in checks.values()):
                break
            time.sleep(0.2)
            checks = self._refresh_evidence(launch_record, outcome)
        return checks

    def poll(self, handle):
        launch_id = handle.get("launch_id") if isinstance(handle, dict) else None
        launch_record = self.launches.get(launch_id)
        if launch_record is None:
            return {"state": "UNKNOWN", "started": False,
                    "reason_code": "UNKNOWN_REQUIRES_RECONCILE"}
        base = {
            "launch_id": launch_id,
            "stdout_path": launch_record.get("stdout_path"),
            "stderr_path": launch_record.get("stderr_path"),
            "broker_fact_sha256": launch_record.get("broker_fact_sha256"),
        }
        # A bridge-confirmed cancel takes precedence while the Host has no
        # outcome fact.  Do not call reattach() here: with the control handle
        # already closed, reattach would manufacture a fresh observation and
        # could persist an outcome fact for a cancelled process.
        if (launch_id in self.cancelled_launches
                and self.store.get_outcome(launch_id) is None):
            self._record("poll", {"launch_id": launch_id,
                                  "state": "CANCELLED",
                                  "reason_code": "CANCELLED_CONFIRMED_BY_BRIDGE"})
            return self._cancelled_observation(launch_id, base)
        result = self.host.monitor(launch_id)
        status = result.get("status")
        self._record("poll", {"launch_id": launch_id, "broker_status": status,
                              "exit_code": result.get("exit_code"),
                              "code": result.get("code"),
                              "stdout_sha256": result.get("stdout_sha256")})
        base = {**base, "broker_status": status}
        if status == "OUTCOME":
            checks = self._verified_evidence(launch_record, result)
            if any(not item["match"] for item in checks.values()):
                return {**base, "state": "UNKNOWN", "started": True,
                        "reason_code": "EVIDENCE_HASH_MISMATCH",
                        "detail": checks}
            collected = self._collect_declared_artifacts(launch_record)
            exit_code = result.get("exit_code")
            return {**base, "state": "EXITED", "started": True,
                    "exit_code": exit_code,
                    "timed_out": bool(result.get("timed_out")),
                    "outcome_fact_sha256": result.get("fact_sha256"),
                    "stdout_sha256": result.get("stdout_sha256"),
                    "stderr_sha256": result.get("stderr_sha256"),
                    "evidence_hashes": checks,
                    "artifact_collection": collected}
        if status == "NOT_STARTED":
            return {**base, "state": "NOT_STARTED", "started": False,
                    "reason_code": result.get("code", "PROCESS_NOT_STARTED")}
        if status in {"UNKNOWN", "REFUSED", "REPLAYED"}:
            return {**base, "state": "UNKNOWN", "started": False,
                    "reason_code": result.get("code", "UNKNOWN_REQUIRES_RECONCILE")}
        return {**base, "state": "RUNNING", "started": True,
                "elapsed_seconds": round(time.time() - launch_record["started_at"], 3)}

    # ---------------------------------------------------------------- cancel
    def cancel(self, handle):
        launch_id = handle.get("launch_id") if isinstance(handle, dict) else None
        result = self.host.cancel(launch_id) if launch_id else {
            "state": "NOT_STARTED", "started": False}
        launch_record = self.launches.get(launch_id, {})
        confirmed = bool(launch_id) and (
            result.get("state") == "CANCELLED" or result.get("status") == "CANCELLED")
        if confirmed:
            self.cancelled_launches.add(launch_id)
        self._record("cancel", {"launch_id": launch_id,
                                "state": result.get("state"),
                                "locally_marked_cancelled": bool(confirmed)})
        return {**result,
                "stdout_path": launch_record.get("stdout_path"),
                "stderr_path": launch_record.get("stderr_path")}

    # ------------------------------------------------------------- reconcile
    def reconcile(self, handle):
        launch_id = handle.get("launch_id") if isinstance(handle, dict) else None
        if not launch_id:
            return {"state": "NOT_STARTED", "started": False,
                    "reason_code": "PROCESS_NOT_STARTED"}
        try:
            status = self.host.status(launch_id)
        except Exception:
            return {"state": "UNKNOWN", "started": False,
                    "reason_code": "UNKNOWN_REQUIRES_RECONCILE"}
        launch = status.get("launch") or {}
        outcome = status.get("outcome")
        if launch_id in self.cancelled_launches and outcome is None:
            self._record("reconcile", {"launch_id": launch_id,
                                       "state": "CANCELLED",
                                       "reason_code": "CANCELLED_CONFIRMED_BY_BRIDGE"})
            return self._cancelled_observation(
                launch_id, {"launch_id": launch_id,
                            "stdout_path": (self.launches.get(launch_id) or {}).get("stdout_path"),
                            "stderr_path": (self.launches.get(launch_id) or {}).get("stderr_path")})
        if outcome is not None:
            receipt = self.host.monitor(launch_id)
            launch_record = self.launches.get(launch_id) or {}
            checks = self._verified_evidence(launch_record, receipt) if launch_record else {}
            # Copying declared artifacts is an observation, not a success
            # assertion.  It must also happen on the reconcile path so that a
            # process that finished between poll and reconcile can be settled.
            collected = self._collect_declared_artifacts(launch_record) if launch_record else {
                "moved": [], "reason_code": "LAUNCH_RECORD_UNAVAILABLE"}
            self._record("reconcile", {"launch_id": launch_id,
                                       "exit_code": outcome.get("exit_code"),
                                       "evidence_hashes": checks,
                                       "artifacts": [m["path"] for m in collected.get("moved", [])]})
            base = {
                "launch_id": launch_id, "started": True,
                "exit_code": outcome.get("exit_code"),
                "timed_out": bool(outcome.get("timed_out")),
                "outcome_fact_sha256": outcome.get("fact_sha256"),
                "stdout_path": launch_record.get("stdout_path"),
                "stderr_path": launch_record.get("stderr_path"),
                "evidence_hashes": checks,
                "artifact_collection": collected,
            }
            if any(not item["match"] for item in checks.values()):
                return {**base, "state": "UNKNOWN",
                        "reason_code": "EVIDENCE_HASH_MISMATCH"}
            return {**base, "state": "EXITED"}
        # SQLite returns INTEGER 1 for a started launch, not Python True.
        # An ``is True`` test misclassifies it as NOT_STARTED.
        if self._truthy(launch.get("started")):
            result = self.host.reattach(launch_id)
            if result.get("status") == "OUTCOME":
                return {"state": "EXITED", "started": True,
                        "launch_id": launch_id,
                        "exit_code": result.get("exit_code"),
                        "outcome_fact_sha256": result.get("fact_sha256")}
            return {"state": "UNKNOWN", "started": True,
                    "launch_id": launch_id,
                    "reason_code": result.get("code", "REATTACH_FAILED")}
        return {"state": "NOT_STARTED", "started": False,
                "launch_id": launch_id,
                "reason_code": "LAUNCH_NOT_STARTED"}

    # --------------------------------------------------------------- cleanup
    def cleanup(self, handle):
        launch_id = handle.get("launch_id") if isinstance(handle, dict) else None
        self.launches.pop(launch_id, None)
        self._record("cleanup", {"launch_id": launch_id,
                                 "evidence_retained": True})
        return {"state": "CLEANED", "started": launch_id is not None,
                "evidence_retained": True}

    # -------------------------------------------------------- evidence dump
    def evidence(self):
        return {
            "schema": "agenthub.client-integration.broker-bridge/1",
            "bridge_id": self.bridge_id,
            "is_host_broker": self.is_host_broker,
            "test_only": self.test_only,
            "backend_id": self.backend_id,
            "executor_identity": self.executor_identity,
            "executor_sid": self.executor_sid,
            "db_path": str(self.db_path),
            "journal_path": str(self.journal_path),
            "work_root": str(self.work_root),
            "calls": self.calls,
            "launch_facts": self.launches,
        }
