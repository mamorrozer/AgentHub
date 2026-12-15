"""Host Launch Broker boundary.

Adapters do not import a process-spawn library and never construct a process
directly.
They submit an immutable launch request to an injected broker that must assert
``is_host_broker is True``.  The only production-safe path is a broker-issued
launch fact that the broker verifies.  The synthetic broker used by the tests
sets both ``is_host_broker`` and ``test_only`` and is therefore never
production-eligible.

The interface deliberately mirrors the TASK 27 lifecycle names
``prepare/start/poll/cancel/reconcile/cleanup`` and also accepts the
``prepare_launch/start_launch/...`` spelling used by earlier host prototypes.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

from .security_tier import ExecutionTier, parse_execution_tier, tier_contract

LAUNCH_REQUEST_SCHEMA = "agenthub.launch-request/1"
LAUNCH_RESPONSE_SCHEMA = "agenthub.launch-response/1"
_METHOD_ALIASES = {
    "prepare": ("prepare", "prepare_launch"),
    "start": ("start", "start_launch"),
    "poll": ("poll", "poll_launch"),
    "cancel": ("cancel", "cancel_launch"),
    "reconcile": ("reconcile", "reconcile_launch"),
    "cleanup": ("cleanup", "cleanup_launch"),
    "doctor": ("doctor", "broker_doctor"),
}


class BrokerError(RuntimeError):
    def __init__(self, code, detail=None, *, start_outcome=None):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail
        # Optional execution fact for start(): NOT_STARTED is a positive
        # refusal; STARTED_UNVERIFIED means the broker asserted a launch but
        # the host receipt failed verification; UNKNOWN means the call may or
        # may not have reached the host.
        self.start_outcome = start_outcome


def _canonical_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_launch_request(
    task, *, adapter_id, argv, cwd, env, timeout_seconds,
    prompt_sha256, input_manifest_sha256, budget, session_id=None,
    real_mode=None, execution_tier=None,
):
    if execution_tier is None:
        execution_tier = (ExecutionTier.REAL_LOW_PRIVILEGE.value if real_mode is True
                          else ExecutionTier.TEST_ONLY.value)
    try:
        contract = tier_contract(execution_tier)
    except ValueError as exc:
        raise BrokerError("EXECUTION_TIER_INVALID", str(exc)) from exc
    if (real_mode is not None
            and bool(real_mode) != (contract["execution_tier"] != ExecutionTier.TEST_ONLY.value)):
        raise BrokerError("EXECUTION_TIER_MISMATCH",
                          "real_mode and explicit execution_tier disagree")
    payload = {
        "schema": LAUNCH_REQUEST_SCHEMA,
        "adapter_id": adapter_id,
        "client_id": task["client_id"],
        "task_id": task["task_id"],
        "leader_task_id": task.get("leader_task_id") or task["task_id"],
        "plan_id": task["plan_id"],
        "step_id": task["step_id"],
        "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "session_id": session_id,
        "argv": list(argv),
        "cwd": str(cwd),
        "env": dict(env),
        "timeout_seconds": timeout_seconds,
        "prompt_sha256": prompt_sha256,
        "input_manifest_sha256": input_manifest_sha256,
        "budget": budget,
        "execution_tier": contract["execution_tier"],
        "execution_mode": contract["execution_mode"],
        "production_eligible": contract["production_eligible"],
        "test_only": contract["test_only"],
        "require_host_fact": True,
        "real_mode": contract["execution_tier"] != ExecutionTier.TEST_ONLY.value,
    }
    if task.get("model"):
        payload["model"] = str(task["model"])
    if task.get("operation_kind"):
        payload["operation_kind"] = str(task["operation_kind"])
    if task.get("expected_artifacts"):
        payload["expected_artifacts"] = list(task["expected_artifacts"])
    payload["request_sha256"] = _canonical_hash({k: v for k, v in payload.items()
                                                 if k != "request_sha256"})
    return payload


def _coerce_data_root(value):
    """Return a normalized explicit data root, or ``None``.

    Mock/callable objects must never be silently stringified into a path; an
    unusable value is simply unbound, which the admission path rejects.
    """
    if value is None or not isinstance(value, (str, os.PathLike)):
        return None
    try:
        text = os.fspath(value)
    except TypeError:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    return str(Path(text).resolve())


class HostLaunchBrokerPort:
    def __init__(self, broker, *, trust_catalogue=None, deployment=None,
                 security_policy=None, expected_scope=None, data_root=None):
        if broker is None:
            raise BrokerError("LAUNCH_BROKER_UNAVAILABLE", "no broker injected")
        if getattr(broker, "is_host_broker", False) is not True:
            raise BrokerError("LAUNCH_BROKER_UNAVAILABLE",
                              "broker must assert is_host_broker=True")
        self.broker = broker
        self.test_only = bool(getattr(broker, "test_only", False))
        bound_root = data_root if data_root is not None else getattr(broker, "data_root", None)
        self.data_root = _coerce_data_root(bound_root)
        if (not self.test_only
                and getattr(broker, "supports_real_mode", False) is True
                and getattr(broker, "trust_profile", "") == ExecutionTier.LOCAL_TRUSTED_OWNER.value
                and self.data_root is None):
            raise BrokerError(
                "BROKER_DATA_ROOT_UNBOUND",
                "LOCAL_TRUSTED_OWNER broker must explicitly bind the authorization data root",
            )
        self.name = type(broker).__name__
        self.trust_catalogue = trust_catalogue
        self.deployment = deployment
        self.security_policy = security_policy
        self.expected_scope = expected_scope
        if not hasattr(broker, "_agenthub_prepared_requests"):
            broker._agenthub_prepared_requests = {}
        if not hasattr(broker, "_agenthub_owner_tty_confirmed"):
            broker._agenthub_owner_tty_confirmed = set()
        self._prepared_requests = broker._agenthub_prepared_requests
        self._owner_tty_confirmed = broker._agenthub_owner_tty_confirmed

    def _call(self, operation, *args):
        for name in _METHOD_ALIASES[operation]:
            method = getattr(self.broker, name, None)
            if callable(method):
                return method(*args)
        raise BrokerError("LAUNCH_BROKER_UNAVAILABLE",
                          "broker has no %s method" % operation)

    def _report(self, operation, response):
        if not isinstance(response, dict):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "%s returned non-object" % operation)
        response.setdefault("schema", LAUNCH_RESPONSE_SCHEMA)
        return response

    def production_ready_report(self):
        if self.test_only:
            return {
                "ready": False,
                "code": "TEST_ONLY_BROKER_REFUSED",
                "detail": "test-only broker cannot authorize production execution",
                "blockers": ["TEST_ONLY_BROKER_REFUSED"],
                "proof": None,
            }
        nonce = secrets.token_urlsafe(32)
        try:
            from l01.host_broker import verify_production_broker_ready
        except Exception as exc:  # pragma: no cover - defensive fail-closed
            return {
                "ready": False,
                "code": "PRODUCTION_HOST_DOCTOR_FAILED",
                "detail": f"production READY verifier unavailable: {exc}",
                "blockers": ["PRODUCTION_HOST_DOCTOR_FAILED"],
                "proof": None,
            }
        return verify_production_broker_ready(
            self.broker,
            trust_catalogue=self.trust_catalogue,
            deployment=self.deployment,
            security_policy=self.security_policy,
            expected_scope=self.expected_scope,
            expected_nonce=nonce,
        )

    def _local_owner_report(self):
        try:
            doc = self._report("doctor", self._call("doctor"))
        except Exception as exc:  # fail closed on all doctor failures
            return {"ready": False, "code": "LOCAL_OWNER_HOST_DOCTOR_FAILED",
                    "detail": str(exc)[:200], "blockers": ["LOCAL_OWNER_HOST_DOCTOR_FAILED"]}
        claim = str(doc.get("isolation_claim") or "")
        valid = (
            getattr(self.broker, "supports_real_mode", False) is True
            and getattr(self.broker, "test_only", True) is False
            and doc.get("status") == "READY"
            and doc.get("trust_profile") == ExecutionTier.LOCAL_TRUSTED_OWNER.value
            and doc.get("execution_mode") == ExecutionTier.LOCAL_TRUSTED_OWNER.value
            and doc.get("test_only") is False
            and doc.get("protocol_test_only") is False
            and doc.get("host_fact_verification") == "VERIFIED"
            and doc.get("key_provider_kind") not in (None, "", "ephemeral_memory")
            and claim.startswith("LOCAL_OWNER_")
            and claim.endswith("_NOT_A_SANDBOX")
        )
        if not valid:
            return {"ready": False, "code": "LOCAL_OWNER_TRUST_NOT_READY",
                    "detail": doc.get("detail") or "LOCAL_TRUSTED_OWNER trust is not verified",
                    "blockers": ["LOCAL_OWNER_TRUST_NOT_READY"], "doctor": doc}
        return {"ready": True, "code": "OK", "detail": doc.get("detail"),
                "blockers": [], "proof": {
                    "trust_profile": doc["trust_profile"],
                    "execution_mode": doc["execution_mode"],
                    "isolation_claim": claim,
                    "host_fact_verification": "VERIFIED",
                    "production_eligible": False,
                }, "doctor": doc}

    @staticmethod
    def _request_tier(request):
        value = request.get("execution_tier")
        if value is None and request.get("test_only") is True and request.get("real_mode") is not True:
            value = ExecutionTier.TEST_ONLY.value
        try:
            return parse_execution_tier(value)
        except ValueError as exc:
            raise BrokerError("EXECUTION_TIER_INVALID", str(exc)) from exc

    @staticmethod
    def _check_request_hash(request, *, required):
        claimed = request.get("request_sha256")
        body = {key: value for key, value in request.items() if key != "request_sha256"}
        actual = _canonical_hash(body)
        if required and (not isinstance(claimed, str) or claimed.lower() != actual.lower()):
            raise BrokerError("LAUNCH_REQUEST_HASH_INVALID",
                              "launch request hash is missing or does not match the request")
        if claimed is not None and claimed != actual:
            raise BrokerError("LAUNCH_REQUEST_HASH_INVALID",
                              "launch request hash does not match the request")
        return actual

    def _admit(self, request):
        requested_real = (isinstance(request, dict)
                          and (request.get("real_mode") is True
                               or request.get("test_only") is False))
        if requested_real and self.test_only:
            raise BrokerError("TEST_ONLY_BROKER_REFUSED",
                              "TEST_ONLY broker cannot authorize any real provider execution")
        declared_tier = request.get("execution_tier") if isinstance(request, dict) else None
        if (requested_real and declared_tier in (None, "", "REAL_LOW_PRIVILEGE")
                and getattr(self.broker, "supports_real_mode", False) is not True):
            raise BrokerError("REAL_SEND_DISABLED_PREVIEW",
                              "this Host Broker does not support real-mode launches")
        tier = self._request_tier(request)
        contract = tier_contract(tier)
        if (request.get("test_only") is not contract["test_only"]
                or request.get("real_mode") is not (tier is not ExecutionTier.TEST_ONLY)
                or request.get("production_eligible") is not contract["production_eligible"]
                or request.get("execution_mode") != contract["execution_mode"]):
            raise BrokerError("EXECUTION_TIER_MISMATCH",
                              "launch flags do not match the explicit execution tier")
        self._check_request_hash(request, required=tier is not ExecutionTier.TEST_ONLY)
        if tier is ExecutionTier.TEST_ONLY:
            if not self.test_only:
                raise BrokerError("TEST_ONLY_BROKER_REQUIRED",
                                  "TEST_ONLY requests require a synthetic TEST_ONLY broker")
            return {"tier": tier, "report": {"ready": True, "proof": None}}
        if self.test_only:
            raise BrokerError("TEST_ONLY_BROKER_REFUSED",
                              "TEST_ONLY broker cannot authorize any real provider execution")
        if request.get("require_host_fact") is not True:
            raise BrokerError("HOST_FACT_REQUIRED", "real execution requires a verified launch fact")
        if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
            report = self._local_owner_report()
            if not report.get("ready"):
                raise BrokerError(report.get("code") or "LOCAL_OWNER_TRUST_NOT_READY",
                                  report.get("detail"))
            self._confirm_local_owner_tty(request)
            return {"tier": tier, "report": report}
        report = self.production_ready_report()
        if not report.get("ready"):
            raise BrokerError(report.get("code") or "PRODUCTION_HOST_NOT_READY",
                              report.get("detail"))
        return {"tier": tier, "report": report}

    def _confirm_local_owner_tty(self, request):
        digest = request.get("request_sha256")
        if digest in self._owner_tty_confirmed:
            return
        broker_data_root = self.data_root
        if not broker_data_root:
            # No silent fallback to AGENTHUB_DATA_DIR/the default data root.
            raise BrokerError(
                "BROKER_DATA_ROOT_UNBOUND",
                "LOCAL_TRUSTED_OWNER authorization requires an explicit data root",
            )
        from .owner_lease import verify_active_lease
        if verify_active_lease(
            cwd=request.get("cwd"),
            provider=request.get("client_id") or request.get("adapter_id"),
            data_root=broker_data_root,
        ) is not None:
            self._owner_tty_confirmed.add(digest)
            return
        from .trust_policy import verify_broker_auto_allow
        if verify_broker_auto_allow(request, data_root=broker_data_root) is not None:
            self._owner_tty_confirmed.add(digest)
            return
        if not sys.stdin.isatty():
            raise BrokerError("TTY_REQUIRED",
                              "LOCAL_TRUSTED_OWNER requires a real interactive TTY")
        challenge = "RUN %s %s" % (
            str(request.get("adapter_id") or request.get("client_id") or "PROVIDER").upper(),
            str(request.get("attempt_id") or ""),
        )
        try:
            answer = input("LOCAL_TRUSTED_OWNER will run one provider attempt. Type '%s': " % challenge)
        except (EOFError, OSError) as exc:
            raise BrokerError("TTY_CONFIRMATION_REQUIRED",
                              "owner confirmation could not be read from TTY") from exc
        if answer.strip() != challenge:
            raise BrokerError("TTY_CONFIRMATION_REQUIRED",
                              "owner TTY confirmation did not match the attempt")
        self._owner_tty_confirmed.add(digest)

    def doctor(self):
        try:
            response = self._report("doctor", self._call("doctor"))
        except (BrokerError, TypeError, ValueError) as exc:
            return {
                "status": "BLOCKED", "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                "detail": str(exc), "broker": self.name,
                "test_only": self.test_only,
                "production_ready": False,
                "production_blockers": ["LAUNCH_BROKER_UNAVAILABLE"],
            }
        local_report = self._local_owner_report() if not self.test_only else {"ready": False}
        ready_report = self.production_ready_report()
        return {
            "status": response.get("status", "BLOCKED"),
            "reason_code": response.get("reason_code", "OK"),
            "detail": response.get("detail"),
            "broker": self.name,
            "test_only": self.test_only,
            "supports_real_mode": getattr(self.broker, "supports_real_mode", False) is True,
            "trust_profile": response.get("trust_profile"),
            "execution_mode": response.get("execution_mode"),
            "isolation_claim": response.get("isolation_claim"),
            "key_provider_kind": response.get("key_provider_kind"),
            "host_key_id": response.get("host_key_id"),
            "host_fact_verification": response.get("host_fact_verification"),
            "protocol_test_only": response.get("protocol_test_only"),
            "production_ready": bool(ready_report.get("ready")),
            "production_blockers": list(ready_report.get("blockers") or []),
            "production_ready_code": ready_report.get("code"),
            "local_owner_ready": bool(local_report.get("ready")),
            "execution_tier": (ExecutionTier.LOCAL_TRUSTED_OWNER.value
                               if local_report.get("ready") else
                               (ExecutionTier.TEST_ONLY.value if self.test_only else None)),
            "production_eligible": False,
        }

    def prepare(self, request):
        if not isinstance(request, dict):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "launch request must be an object")
        declared_tier = request.get("execution_tier")
        if ((request.get("real_mode") is True or request.get("test_only") is False)
                and declared_tier in (None, "", "REAL_LOW_PRIVILEGE")
                and getattr(self.broker, "supports_real_mode", False) is not True):
            raise BrokerError("REAL_SEND_DISABLED_PREVIEW",
                              "this Host Broker does not support real-mode launches")
        if request.get("schema") != LAUNCH_REQUEST_SCHEMA:
            raise BrokerError("LAUNCH_BROKER_REFUSED", "wrong launch request schema")
        admitted = self._admit(request)
        response = self._report("prepare", self._call("prepare", request))
        state = str(response.get("state") or response.get("status") or "").upper()
        if state not in {"PREPARED", "READY"}:
            raise BrokerError("LAUNCH_BROKER_REFUSED",
                              "prepare returned %s" % (state or "no state"))
        if not response.get("prepared_id") and not response.get("launch_id"):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "prepare omitted prepared_id")
        if not (response.get("host_authorized") is True or response.get("grant")):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "prepare did not carry host authorization")
        if admitted["tier"] is not ExecutionTier.TEST_ONLY:
            grant = response.get("grant") or {}
            if grant.get("request_sha256") != request.get("request_sha256"):
                raise BrokerError("LAUNCH_REQUEST_HASH_UNBOUND",
                                  "Host grant does not bind the canonical launch request hash")
        prepared_id = response.get("prepared_id") or response.get("launch_id")
        self._prepared_requests[str(prepared_id)] = dict(request)
        return response

    def start(self, prepared):
        prepared_id = str((prepared or {}).get("prepared_id") or (prepared or {}).get("launch_id") or "")
        original_request = self._prepared_requests.get(prepared_id)
        if original_request is None and not self.test_only:
            raise BrokerError("PREPARED_REQUEST_UNKNOWN",
                              "real launch start requires the original prepared request",
                              start_outcome="NOT_STARTED")
        if original_request is not None:
            try:
                self._admit(original_request)
            except BrokerError as exc:
                if getattr(exc, "start_outcome", None) is None:
                    exc.start_outcome = "NOT_STARTED"
                raise
        try:
            response = self._report("start", self._call("start", prepared))
        except BrokerError as exc:
            if getattr(exc, "start_outcome", None) is None:
                exc.start_outcome = "UNKNOWN"
            raise
        except Exception as exc:  # noqa: BLE001 - transport outcome is unknown
            raise BrokerError("START_OUTCOME_UNKNOWN", str(exc)[:240],
                              start_outcome="UNKNOWN") from exc
        state = str(response.get("state") or response.get("status") or "").upper()
        started = bool(response.get("started")) or state in {"STARTED", "RUNNING"}
        if not started:
            outcome = str(response.get("start_outcome") or "").upper()
            if outcome not in {"NOT_STARTED", "UNKNOWN", "STARTED_UNVERIFIED"}:
                outcome = "NOT_STARTED" if state in {"NOT_STARTED", "PREPARED"} else "UNKNOWN"
            return {
                "started": False, "state": state or "NOT_STARTED",
                "reason_code": response.get("reason_code", "PROCESS_NOT_STARTED"),
                "detail": response.get("detail"),
                "start_outcome": outcome,
                "response": response,
            }
        verified = False
        verify_fn = getattr(self.broker, "verify_launch_fact", None)
        if callable(verify_fn):
            try:
                verified = self.broker.verify_launch_fact(response)
            except Exception:
                verified = False
        tier = (self._request_tier(original_request)
                if original_request is not None else ExecutionTier.TEST_ONLY)
        if tier is not ExecutionTier.TEST_ONLY:
            if response.get("request_sha256") != original_request.get("request_sha256"):
                verified = False
        if not verified and tier is not ExecutionTier.TEST_ONLY:
            raise BrokerError("HOST_FACT_UNVERIFIED",
                              "launch fact did not verify against pinned keys, grant, request, attempt, run and launch IDs",
                              start_outcome="STARTED_UNVERIFIED")
        return {
            "started": True, "state": "STARTED",
            "start_outcome": "STARTED",
            "launch_id": response.get("launch_id") or response.get("handle_id"),
            "pid": response.get("pid"),
            "stdout_path": response.get("stdout_path"),
            "stderr_path": response.get("stderr_path"),
            "launch_fact": response.get("launch_fact"),
            "host_fact_verified": verified,
            "test_only": self.test_only,
            "execution_tier": tier.value,
            "production_eligible": tier_contract(tier)["production_eligible"],
            "response": response,
        }

    def poll(self, handle):
        return self._report("poll", self._call("poll", handle))

    def cancel(self, handle):
        return self._report("cancel", self._call("cancel", handle))

    def reconcile(self, handle):
        return self._report("reconcile", self._call("reconcile", handle))

    def cleanup(self, handle):
        return self._report("cleanup", self._call("cleanup", handle))
