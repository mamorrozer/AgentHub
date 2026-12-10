"""Host Broker: verify + atomically consume + suspended spawn + facts.

The Host owns the process primitive.  It never signs a fact from caller input:
every started fact is built from a sealed ``ProcessObservation`` produced by the
backend's real OS handle measurement.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .binding import Binding, check_executable_hash, sha256_file
from .canonical import canonical_json_bytes, iso_micro, iso_sec, sha256_hex
from .crypto import PublicKey, SigningKey
from .errors import (BrokerError, GRANT_CONSUMED, GRANT_EXPIRED,
                     LAUNCH_FACT_PERSIST_FAILED, LAUNCH_NOT_FOUND,
                     OUTCOME_FACT_PERSIST_FAILED, PROCESS_GONE,
                     SCHEMA_INVALID)
from .facts import (SEAL, build_launch_fact_body, build_outcome_fact_body,
                    build_not_started_observation, new_launch_id)
from .isolation import (IsolationPolicy, MODE_REAL_LOW_PRIVILEGE,
                        REAL_MODE_REFUSED)
from .protocol import (FactProjections, PROTOCOL_VERSION,
                       bind_fact_to_grant, bind_outcome_to_launch, is_not_started,
                       request_from_grant, sign_launch_fact, sign_outcome_fact,
                       verify_dual_launch, verify_dual_outcome, verify_grant,
                       verify_request)
from .store import BrokerStore
from .workenv import ensure_work_dir, work_paths

REAL_MODE_REFUSED_CODE = REAL_MODE_REFUSED


class HostCrash(RuntimeError):
    """Test-only failpoint; real crashes use os._exit(9)."""


@dataclass
class LaunchReceipt:
    status: str
    code: str
    grant_id: str
    launch_id: str | None = None
    attempt_id: str = ""
    fact_hex: dict | None = None
    fact_b64: dict | None = None
    fact_sha256: str | None = None
    a6_fact_sha256: str | None = None
    pid: int = 0
    process_start_time_utc: str | None = None
    execution_mode: str = ""
    isolation_claim: str = ""
    detail: dict = field(default_factory=dict)
    test_only: bool = True

    def as_dict(self) -> dict:
        out = {
            "status": self.status, "code": self.code,
            "grant_id": self.grant_id, "launch_id": self.launch_id,
            "attempt_id": self.attempt_id,
            "pid": self.pid, "process_start_time_utc": self.process_start_time_utc,
            "execution_mode": self.execution_mode,
            "isolation_claim": self.isolation_claim,
            "fact_sha256": self.fact_sha256,
            "a6_fact_sha256": self.a6_fact_sha256,
            "detail": self.detail, "test_only": True,
        }
        if self.fact_hex is not None:
            out["fact"] = self.fact_hex
            out["a6_fact"] = self.fact_b64
        return out


class HostBroker:
    def __init__(self, store: BrokerStore, *, host_key: SigningKey,
                 authority_public: PublicKey, host_instance_id: str,
                 consumer_id: str, backend,
                 issuer: str = "AH-HOST", audience: str = "AH-AUTHORITY",
                 policy: IsolationPolicy | None = None,
                 fact_store=None, grant_backend=None,
                 journal_path: str | None = None,
                 fault_plan: dict | None = None,
                 work_root: str | None = None,
                 account: str | None = None,
                 job_kill_on_close: bool = True):
        self.store = store
        self.host_key = host_key
        self.host_public = host_key.public_key
        self.authority_public = authority_public
        self.host_instance_id = host_instance_id
        self.consumer_id = consumer_id
        self.backend = backend
        self.issuer = issuer
        self.audience = audience
        self.policy = policy or IsolationPolicy()
        self.fact_store = fact_store
        self.grant_backend = grant_backend
        self.fault_plan = dict(fault_plan or {})
        self.work_root = work_root or os.path.join(tempfile.gettempdir(), "ah30")
        self.account = account
        self.job_kill_on_close = job_kill_on_close
        self.journal_path = journal_path or (store.path + ".journal.jsonl")
        self._controls: dict[str, Any] = {}
        if fact_store is not None:
            try:
                fact_store.register_host_instance(
                    host_instance_id=host_instance_id, host_key=self.host_public)
            except TypeError:
                fact_store.register_host_instance(host_instance_id=host_instance_id)

    # ------------------------------------------------------------ authorize
    def verify(self, signed_grant: dict, request: dict) -> dict:
        grant = verify_grant(signed_grant, self.authority_public,
                             expected_issuer="AH-AUTHORITY",
                             expected_audience="AH-HOST")
        verify_request(request, grant)
        return grant

    def decide_isolation(self, grant: dict):
        mode = grant["execution_mode"]
        evidence = self.backend.isolation_evidence(mode, self.account)
        return self.policy.require(mode, evidence)

    def authorize(self, signed_grant: dict, request: dict) -> dict:
        try:
            grant = self.verify(signed_grant, request)
        except BrokerError as exc:
            return {"status": "REFUSED", "code": exc.code, "detail": exc.detail,
                    "grant_id": signed_grant.get("grant_id") if isinstance(signed_grant, dict) else None}
        try:
            decision = self.decide_isolation(grant)
        except BrokerError as exc:
            return {"status": "REFUSED", "code": exc.code,
                    "detail": exc.detail, "grant_id": grant["grant_id"],
                    "isolation": {"mode": grant["execution_mode"]}}
        try:
            consumed = self._consume(grant, request)
        except BrokerError as exc:
            if exc.code == GRANT_CONSUMED:
                return {"status": "REPLAYED", "code": "LAUNCH_GRANT_REPLAYED",
                        "detail": {"grant_id": grant["grant_id"]},
                        "grant_id": grant["grant_id"]}
            return {"status": "REFUSED", "code": exc.code, "detail": exc.detail,
                    "grant_id": grant["grant_id"]}
        intent_id = "INTENT-" + uuid.uuid4().hex
        intent = self.store.create_intent(
            intent_id=intent_id, grant_id=grant["grant_id"],
            attempt_id=grant["attempt_id"], request=request,
            host_instance_id=self.host_instance_id)
        self._mirror_consumed(grant["grant_id"])
        self.store.append_event(entity="grant", entity_id=grant["grant_id"],
                                event_type="HOST_CONSUMED",
                                detail={"host": self.host_instance_id,
                                        "intent_id": intent["intent_id"]})
        if self.fault_plan.get("crash_after") == "consume":
            os._exit(9)
        return {"status": "AUTHORIZED", "code": "GRANT_CONSUMED",
                "grant": grant, "intent": intent, "grant_id": grant["grant_id"],
                "isolation": decision.as_dict()}

    def _consume(self, grant: dict, request: dict) -> dict:
        if self.grant_backend is not None:
            return self.grant_backend.consume(
                grant["grant_id"],
                expected={
                    "plan_id": grant["plan_id"], "step_id": grant["step_id"],
                    "run_id": grant["run_id"], "attempt_id": grant["attempt_id"],
                    "argv_sha256": grant["argv_sha256"],
                    "env_sha256": grant["env_sha256"], "cwd": grant["cwd"],
                    "executor_identity": grant["executor_identity"],
                    "executor_sid": grant["executor_sid"],
                },
                consumer_id=self.consumer_id)
        return self.store.consume_grant(grant["grant_id"], self.consumer_id,
                                        self._grant_body_sha(grant))

    @staticmethod
    def _grant_body_sha(grant: dict) -> str:
        return sha256_hex(canonical_json_bytes(grant))

    def _mirror_consumed(self, grant_id: str) -> None:
        try:
            self.store.mirror_consumed(grant_id, self.consumer_id)
        except (BrokerError, Exception):
            pass

    # --------------------------------------------------------------- launch
    def launch(self, signed_grant: dict, request: dict) -> dict:
        auth = self.authorize(signed_grant, request)
        if auth.get("status") != "AUTHORIZED":
            return auth
        grant = auth["grant"]
        intent = auth["intent"]
        try:
            binding = Binding.create(
                argv=request["argv"], env=request["env"], cwd=request["cwd"],
                executable_path=request["executable_path"],
                executable_sha256=request["executable_sha256"],
                executor_identity=request["executor_identity"],
                executor_sid=request["executor_sid"],
                timeout_seconds=request["timeout_seconds"],
                check_exists=True)
            check_executable_hash(binding.executable_path, binding.executable_sha256)
        except BrokerError as exc:
            return self._not_started(intent, grant, exc.code,
                                    {"stage": "PRESTART", "detail": exc.detail},
                                    executor_sid=grant["executor_sid"])
        launch_id = new_launch_id()
        paths = ensure_work_dir(
            self.work_root, grant["attempt_id"],
            world_writable=(grant["execution_mode"] != "TEST_ONLY_SAME_USER"))
        claim = auth["isolation"]["claim"]
        mode = grant["execution_mode"]
        from .backends.base import SpawnContext
        context = SpawnContext(
            launch_id=launch_id, grant_id=grant["grant_id"],
            attempt_id=grant["attempt_id"],
            host_instance_id=self.host_instance_id,
            execution_mode=mode, isolation_claim=claim,
            timeout_seconds=grant["timeout_seconds"],
            job_kill_on_close=self.job_kill_on_close)
        try:
            control = self.backend.spawn(
                binding, context=context, stdout_path=paths["stdout_path"],
                stderr_path=paths["stderr_path"], work_dir=paths["work_dir"])
        except Exception as exc:
            code = getattr(exc, "code", "SPAWN_FAILED")
            detail = getattr(exc, "detail", {"error": str(exc)})
            measured = detail.get("measured") if isinstance(detail, dict) else None
            return self._not_started(intent, grant, code,
                                    {"stage": "SPAWN", "detail": detail},
                                    executor_sid=measured or grant["executor_sid"],
                                    launch_id=launch_id, paths=paths)
        self._controls[launch_id] = control
        try:
            body = build_launch_fact_body(
                grant=grant, binding=binding, observation=control.observation,
                host_instance_id=self.host_instance_id,
                host_key_id=self.host_public.key_id,
                issuer=grant["issuer"], audience=grant["audience"])
            projections = sign_launch_fact(body, self.host_key)
        except Exception as exc:
            control.terminate_tree("FACT_BUILD_FAILED")
            control.close()
            self._controls.pop(launch_id, None)
            return self._not_started(intent, grant, "FACT_BUILD_FAILED",
                                    {"stage": "FACT", "detail": str(exc)},
                                    launch_id=launch_id, paths=paths)
        try:
            self._journal({
                "event": "SPAWNED", "launch_id": launch_id,
                "intent_id": intent["intent_id"], "attempt_id": grant["attempt_id"],
                "grant_id": grant["grant_id"], "pid": control.pid,
                "creation_ticks": control.observation.process_creation_filetime,
                "executor_token_sid": control.observation.executor_token_sid,
                "process_start_time_utc": control.observation.process_start_time_utc,
                "host_instance_id": self.host_instance_id,
                "test_only": True,
            })
        except OSError as exc:
            control.terminate_tree("JOURNAL_FAILED")
            control.close()
            self._controls.pop(launch_id, None)
            return self._unknown(intent, grant, launch_id,
                                "JOURNAL_WRITE_FAILED", {"detail": str(exc)})
        try:
            if self.fault_plan.get("fail_record_launch_fact"):
                raise OSError("injected launch fact persistence failure")
            self.store.record_launch(
                launch={
                    "launch_id": launch_id, "intent_id": intent["intent_id"],
                    "grant_id": grant["grant_id"], "attempt_id": grant["attempt_id"],
                    "started": True, "pid": control.pid,
                    "process_start_time_utc": control.observation.process_start_time_utc,
                    "creation_ticks": control.observation.process_creation_filetime,
                    "executor_token_sid": control.observation.executor_token_sid,
                    "image_path": control.observation.executor_image_path,
                    "job_name": control.observation.job_name,
                    "backend_id": control.observation.backend_id,
                    "execution_mode": control.observation.execution_mode,
                    "isolation_claim": control.observation.isolation_claim,
                    "stdout_path": paths["stdout_path"],
                    "stderr_path": paths["stderr_path"],
                    "artifact_path": paths["artifact_path"],
                    "timeout_seconds": grant["timeout_seconds"],
                    "spawned_at": iso_micro(),
                },
                fact_hex=projections.signed_hex, fact_b64=projections.signed_b64,
                fact_sha256=projections.hex_sha256,
                a6_fact_sha256=projections.b64_sha256)
            if self.fact_store is not None:
                self.fact_store.record_launch_fact(projections.signed_hex)
        except Exception as exc:
            control.terminate_tree("FACT_PERSIST_FAILED")
            control.close()
            self._controls.pop(launch_id, None)
            return self._unknown(intent, grant, launch_id,
                                LAUNCH_FACT_PERSIST_FAILED,
                                {"stage": "LAUNCH_FACT", "detail": str(exc)})
        self.store.set_intent_state(intent["intent_id"], "SPAWNED")
        if self.fault_plan.get("crash_after") == "launch_fact":
            os._exit(9)
        return LaunchReceipt(
            status="STARTED", code="PROCESS_STARTED",
            grant_id=grant["grant_id"], launch_id=launch_id,
            attempt_id=grant["attempt_id"],
            fact_hex=projections.signed_hex, fact_b64=projections.signed_b64,
            fact_sha256=projections.hex_sha256,
            a6_fact_sha256=projections.b64_sha256,
            pid=control.pid,
            process_start_time_utc=control.observation.process_start_time_utc,
            execution_mode=mode, isolation_claim=claim,
            test_only=(mode != "LOCAL_TRUSTED_OWNER"),
            detail={"backend_id": control.observation.backend_id,
                    "job_flags": control.observation.job_limit_flags,
                    "job_active_limit": control.observation.job_active_process_limit,
                    "job_kill_on_close": control.observation.job_kill_on_close,
                    "stdout_path": paths["stdout_path"],
                    "stderr_path": paths["stderr_path"],
                    "artifact_path": paths["artifact_path"]}).as_dict()

    def _not_started(self, intent: dict, grant: dict, reason: str, detail: dict,
                     *, executor_sid: str | None = None,
                     launch_id: str | None = None, paths: dict | None = None) -> dict:
        launch_id = launch_id or new_launch_id()
        paths = paths or work_paths(self.work_root, grant["attempt_id"])
        mode = grant["execution_mode"]
        claim = (self._claim_for(mode))
        obs = build_not_started_observation(
            seal=SEAL, launch_id=launch_id, grant=grant,
            backend_id=self.backend.backend_id, execution_mode=mode,
            isolation_claim=claim, reason=reason,
            host_instance_id=self.host_instance_id,
            executor_sid=executor_sid or grant["executor_sid"])
        body = build_launch_fact_body(
            grant=grant, binding=_GrantBindingView(grant), observation=obs,
            host_instance_id=self.host_instance_id,
            host_key_id=self.host_public.key_id,
            issuer=grant["issuer"], audience=grant["audience"])
        projections = sign_launch_fact(body, self.host_key)
        try:
            if self.fault_plan.get("fail_record_launch_fact"):
                raise OSError("injected NOT_STARTED fact persistence failure")
            self.store.record_launch(
                launch={
                    "launch_id": launch_id, "intent_id": intent["intent_id"],
                    "grant_id": grant["grant_id"], "attempt_id": grant["attempt_id"],
                    "started": False, "pid": 0,
                    "process_start_time_utc": obs.process_start_time_utc,
                    "creation_ticks": 0, "executor_token_sid": obs.executor_token_sid,
                    "image_path": "", "job_name": "",
                    "backend_id": obs.backend_id,
                    "execution_mode": mode, "isolation_claim": claim,
                    "stdout_path": paths["stdout_path"],
                    "stderr_path": paths["stderr_path"],
                    "artifact_path": paths["artifact_path"],
                    "timeout_seconds": grant["timeout_seconds"],
                    "spawned_at": iso_micro(),
                },
                fact_hex=projections.signed_hex, fact_b64=projections.signed_b64,
                fact_sha256=projections.hex_sha256,
                a6_fact_sha256=projections.b64_sha256)
            if self.fact_store is not None:
                self.fact_store.record_launch_fact(projections.signed_hex)
        except Exception as exc:
            self.store.set_intent_state(intent["intent_id"], "UNKNOWN",
                                       detail={"reason": reason,
                                               "persist_error": str(exc)})
            return {"status": "UNKNOWN", "code": LAUNCH_FACT_PERSIST_FAILED,
                    "grant_id": grant["grant_id"], "launch_id": launch_id,
                    "detail": {"reason": reason, "persist_error": str(exc)},
                    "execution_mode": mode, "isolation_claim": claim,
                    "test_only": True}
        self.store.set_intent_state(intent["intent_id"], "PRESTART_BLOCKED",
                                   detail={"reason": reason})
        self.store.append_event(entity="launch", entity_id=launch_id,
                                event_type="NOT_STARTED",
                                detail={"reason": reason, "detail": detail})
        return LaunchReceipt(
            status="NOT_STARTED", code=reason,
            grant_id=grant["grant_id"], launch_id=launch_id,
            attempt_id=grant["attempt_id"],
            fact_hex=projections.signed_hex, fact_b64=projections.signed_b64,
            fact_sha256=projections.hex_sha256,
            a6_fact_sha256=projections.b64_sha256,
            execution_mode=mode, isolation_claim=claim,
            test_only=(mode != "LOCAL_TRUSTED_OWNER"),
            detail={"reason": reason, "detail": detail,
                    "artifact_path": paths["artifact_path"]}).as_dict()

    def _claim_for(self, mode: str) -> str:
        if mode == "TEST_ONLY_SAME_USER":
            return "PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX"
        if mode == "TEST_ONLY_LOW_PRIVILEGE":
            return "PRINCIPAL_SEPARATION_ONLY_NOT_A_SANDBOX"
        if mode == "LOCAL_TRUSTED_OWNER":
            bid = getattr(self.backend, "backend_id", "")
            if bid == "windows-restricted-token":
                return "LOCAL_OWNER_RESTRICTED_TOKEN_NOT_A_SANDBOX"
            if bid == "posix-process-group":
                return "LOCAL_OWNER_PROCESS_GROUP_NOT_A_SANDBOX"
            return "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX"
        return "SECURITY_SANDBOX_VERIFIED"

    def _unknown(self, intent: dict, grant: dict, launch_id: str,
                 code: str, detail: dict) -> dict:
        self.store.set_intent_state(intent["intent_id"], "UNKNOWN",
                                   detail={"code": code, **detail})
        self.store.append_event(entity="launch", entity_id=launch_id,
                                event_type="UNKNOWN",
                                detail={"code": code, **detail})
        return {"status": "UNKNOWN", "code": code,
                "grant_id": grant["grant_id"], "launch_id": launch_id,
                "detail": detail, "execution_mode": grant["execution_mode"],
                "isolation_claim": self._claim_for(grant["execution_mode"]),
                "pid": 0, "test_only": True}

    # -------------------------------------------------------------- monitor
    def monitor(self, launch_id: str) -> dict:
        launch = self.store.get_launch(launch_id)
        if not launch["started"]:
            return {"status": "NOT_STARTED", "code": "LAUNCH_NOT_STARTED",
                    "launch_id": launch_id, "grant_id": launch["grant_id"],
                    "fact_sha256": launch["fact_sha256"],
                    "test_only": True}
        existing = self.store.get_outcome(launch_id)
        if existing:
            return self._outcome_receipt(existing)
        control = self._controls.get(launch_id)
        if control is None:
            return self.reattach(launch_id)
        return self._finish(launch, control, reattached=False)

    def _finish(self, launch: dict, control, *, reattached: bool) -> dict:
        status = control.wait()
        stdout_sha, stdout_size = _hash_file_or_empty(launch["stdout_path"])
        stderr_sha, stderr_size = _hash_file_or_empty(launch["stderr_path"])
        artifact_sha = None
        if os.path.isfile(launch["artifact_path"]):
            artifact_sha = sha256_file(launch["artifact_path"])[0]
        launch_body = verify_dual_launch(launch["fact_hex"], launch["fact_b64"],
                                         self.host_public).body
        from .canonical import parse_json_canonical
        if self._has_grant(launch["grant_id"]):
            grant_body = self.store.get_grant(launch["grant_id"])["body"]
        else:
            # RC1 grant backend path: body is not mirrored in broker store.
            grant_body = self._grant_from_launch(launch_body)
        body = build_outcome_fact_body(
            launch_body=launch_body, grant=grant_body,
            launch_fact_sha256=self._recompute_fact_sha(launch["fact_hex"]),
            exit_status=status.as_dict(), stdout_sha256=stdout_sha,
            stderr_sha256=stderr_sha, artifact_sha256=artifact_sha,
            host_instance_id=self.host_instance_id,
            host_key_id=self.host_public.key_id,
            issuer=grant_body["issuer"], audience=grant_body["audience"], state_version=2,
            reattached=reattached)
        projections = sign_outcome_fact(body, self.host_key)
        try:
            if self.fault_plan.get("fail_record_outcome_fact"):
                raise OSError("injected outcome fact persistence failure")
            self.store.record_outcome(
                launch_id=launch["launch_id"],
                outcome={**status.as_dict(), "stdout_sha256": stdout_sha,
                         "stderr_sha256": stderr_sha,
                         "artifact_sha256": artifact_sha,
                         "launch_fact_sha256": launch["fact_sha256"]},
                fact_hex=projections.signed_hex, fact_b64=projections.signed_b64,
                fact_sha256=projections.hex_sha256,
                a6_fact_sha256=projections.b64_sha256)
            if self.fact_store is not None:
                self.fact_store.record_outcome_fact(projections.signed_hex)
        except Exception as exc:
            control.close()
            self._controls.pop(launch["launch_id"], None)
            self.store.set_intent_state(launch["intent_id"], "UNKNOWN",
                                             detail={"code": OUTCOME_FACT_PERSIST_FAILED,
                                                     "error": str(exc)})
            return {"status": "UNKNOWN", "code": OUTCOME_FACT_PERSIST_FAILED,
                    "launch_id": launch["launch_id"],
                    "grant_id": launch["grant_id"],
                    "launch_fact_sha256": launch["fact_sha256"],
                    "detail": {"error": str(exc)},
                    "outcome": status.as_dict(),
                    "test_only": True}
        control.close()
        self._controls.pop(launch["launch_id"], None)
        self.store.set_intent_state(launch["intent_id"], "COMPLETED",
                                         detail={"outcome": status.outcome})
        return self._outcome_receipt(self.store.get_outcome(launch["launch_id"]))

    def _outcome_receipt(self, outcome: dict) -> dict:
        return {"status": "OUTCOME", "code": outcome["outcome"],
                "launch_id": outcome["launch_id"],
                "grant_id": self.store.get_launch(outcome["launch_id"])["grant_id"],
                "outcome": outcome["outcome"], "exit_code": outcome["exit_code"],
                "timed_out": bool(outcome["timed_out"]),
                "tree_empty": bool(outcome["tree_empty"]),
                "tree_active_processes": outcome["tree_active_processes"],
                "tree_source": outcome["tree_source"],
                "launch_fact_sha256": outcome["launch_fact_sha256"],
                "stdout_sha256": outcome["stdout_sha256"],
                "stderr_sha256": outcome["stderr_sha256"],
                "artifact_sha256": outcome["artifact_sha256"],
                "fact": outcome["fact_hex"], "a6_fact": outcome["fact_b64"],
                "fact_sha256": outcome["fact_sha256"],
                "a6_fact_sha256": outcome["a6_fact_sha256"],
                "test_only": True}

    def _recompute_fact_sha(self, signed: dict) -> str:
        return sha256_hex(canonical_json_bytes(signed))

    def _has_grant(self, grant_id: str) -> bool:
        try:
            self.store.get_grant(grant_id)
            return True
        except BrokerError:
            return False

    def _grant_from_launch(self, launch_body: dict) -> dict:
        return {
            "grant_id": launch_body["grant_id"],
            "plan_id": launch_body["plan_id"], "step_id": launch_body["step_id"],
            "run_id": launch_body["run_id"], "attempt_id": launch_body["attempt_id"],
            "argv_sha256": launch_body["argv_sha256"], "env_sha256": launch_body["env_sha256"],
            "cwd": launch_body["cwd"], "executor_identity": launch_body["executor_identity"],
            "executor_sid": launch_body["executor_sid"],
            "issuer": launch_body["issuer"], "audience": launch_body["audience"],
            "mode": launch_body.get("mode") or "TEST_ONLY",
        }

    # -------------------------------------------------------------- reattach
    def reattach(self, launch_id: str) -> dict:
        launch = self.store.get_launch(launch_id)
        if self.store.get_outcome(launch_id):
            return self._outcome_receipt(self.store.get_outcome(launch_id))
        from .backends.base import SpawnContext
        context = SpawnContext(
            launch_id=launch_id, grant_id=launch["grant_id"],
            attempt_id=launch["attempt_id"],
            host_instance_id=self.host_instance_id,
            execution_mode=launch["execution_mode"],
            isolation_claim=launch["isolation_claim"],
            timeout_seconds=launch["timeout_seconds"], job_kill_on_close=False)
        try:
            control = self.backend.reattach(launch, context=context)
            self._controls[launch_id] = control
            return self._finish(launch, control, reattached=True)
        except Exception as exc:
            code = getattr(exc, "code", "REATTACH_FAILED")
            detail = getattr(exc, "detail", {"error": str(exc)})
            self.store.set_intent_state(
                launch["intent_id"], "UNKNOWN",
                detail={"code": code, "detail": detail})
            self.store.append_event(entity="launch", entity_id=launch_id,
                                    event_type="UNKNOWN_" + code,
                                    detail={"detail": detail})
            return {"status": "UNKNOWN", "code": code,
                    "launch_id": launch_id, "grant_id": launch["grant_id"],
                    "launch_fact_sha256": launch["fact_sha256"],
                    "detail": detail, "test_only": True,
                    "pid": launch["pid"]}

    def recover(self) -> list[dict]:
        """Reconcile only.  Never spawns a new process."""
        results = []
        for launch in self.store.unfinished_launches():
            launch_id = launch["launch_id"]
            if launch_id in self._controls:
                results.append(self.monitor(launch_id))
            else:
                results.append(self.reattach(launch_id))
        for intent in self.store.orphan_intents():
            if intent["state"] == "CONSUMED":
                reason = "UNKNOWN_BEFORE_SPAWN"
            else:
                reason = "UNKNOWN_PRESTART_BLOCKED"
            self.store.set_intent_state(intent["intent_id"], "UNKNOWN",
                                       detail={"reason": reason})
            results.append({"status": "UNKNOWN", "code": reason,
                            "intent_id": intent["intent_id"],
                            "grant_id": intent["grant_id"],
                            "attempt_id": intent["attempt_id"],
                            "test_only": True,
                            "spawn_attempted": False})
        return results

    # ---------------------------------------------------------------- journal
    def _journal(self, record: dict) -> None:
        if self.fault_plan.get("fail_journal"):
            raise OSError("injected journal failure")
        line = (json.dumps(record, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(self.journal_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)

    # ----------------------------------------------------------------- status
    def status(self, launch_id: str) -> dict:
        try:
            launch = self.store.get_launch(launch_id)
        except BrokerError:
            raise BrokerError(LAUNCH_NOT_FOUND, launch_id)
        outcome = self.store.get_outcome(launch_id)
        return {"launch": {k: launch[k] for k in (
            "launch_id", "grant_id", "attempt_id", "started", "pid",
            "process_start_time_utc", "execution_mode", "isolation_claim",
            "fact_sha256")},
            "outcome": None if outcome is None else {
                "outcome": outcome["outcome"], "exit_code": outcome["exit_code"],
                "timed_out": bool(outcome["timed_out"]),
                "tree_empty": bool(outcome["tree_empty"]),
                "fact_sha256": outcome["fact_sha256"]},
            "test_only": True}


class _GrantBindingView:
    """Read-only binding view reconstructed from a verified Grant.

    Used only for NOT_STARTED facts, where no executable/cwd binding was
    completed.  All digests come from the signed Grant.
    """

    def __init__(self, grant: dict):
        self.argv = tuple(grant["argv"])
        self.env = tuple(grant["env"])
        self.cwd = grant["cwd"]
        self.executable_path = grant["executable_path"]
        self.executable_sha256 = grant["executable_sha256"]
        self.executor_identity = grant["executor_identity"]
        self.executor_sid = grant["executor_sid"]
        self.timeout_seconds = grant["timeout_seconds"]

    @property
    def argv_sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(list(self.argv)))

    @property
    def env_sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(list(self.env)))


def _hash_file_or_empty(path: str) -> tuple[str, int]:
    if not os.path.isfile(path):
        return sha256_hex(b""), 0
    digest, size = sha256_file(path)
    return digest, size


