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
    def __init__(self, code, detail=None):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _canonical_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_launch_request(
    task, *, adapter_id, argv, cwd, env, timeout_seconds,
    prompt_sha256, input_manifest_sha256, budget, session_id=None,
    real_mode=False,
):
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
        "test_only": not real_mode,
        "require_host_fact": True,
        "real_mode": bool(real_mode),
    }
    payload["request_sha256"] = _canonical_hash({k: v for k, v in payload.items()
                                                 if k != "request_sha256"})
    return payload


class HostLaunchBrokerPort:
    def __init__(self, broker):
        if broker is None:
            raise BrokerError("LAUNCH_BROKER_UNAVAILABLE", "no broker injected")
        if getattr(broker, "is_host_broker", False) is not True:
            raise BrokerError("LAUNCH_BROKER_UNAVAILABLE",
                              "broker must assert is_host_broker=True")
        self.broker = broker
        self.test_only = bool(getattr(broker, "test_only", False))
        self.name = type(broker).__name__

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
        return verify_production_broker_ready(self.broker)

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
        ready_report = self.production_ready_report()
        return {
            "status": response.get("status", "BLOCKED"),
            "reason_code": response.get("reason_code", "OK"),
            "detail": response.get("detail"),
            "broker": self.name,
            "test_only": self.test_only,
            "host_fact_verification": response.get("host_fact_verification"),
            "protocol_test_only": response.get("protocol_test_only"),
            "execution_mode": response.get("execution_mode"),
            "isolation_claim": response.get("isolation_claim"),
            "production_ready": bool(ready_report.get("ready")),
            "production_blockers": list(ready_report.get("blockers") or []),
            "production_ready_code": ready_report.get("code"),
        }

    def prepare(self, request):
        if self.test_only is True:
            if request.get("test_only") is not True or request.get("real_mode") is True:
                raise BrokerError(
                    "REAL_SEND_DISABLED_PREVIEW",
                    "test-only broker permits launch preparation only for test_only requests",
                )
        else:
            ready_report = self.production_ready_report()
            if not ready_report.get("ready"):
                raise BrokerError(
                    "REAL_SEND_DISABLED_PREVIEW",
                    ready_report.get("detail")
                    or "production Host Broker has not provided a verified READY proof",
                )
            if (request.get("real_mode") is not True
                    or request.get("test_only") is not False
                    or request.get("require_host_fact") is not True):
                raise BrokerError(
                    "REAL_SEND_DISABLED_PREVIEW",
                    "production Host Broker requires real_mode=True, test_only=False, require_host_fact=True",
                )
        if request.get("schema") != LAUNCH_REQUEST_SCHEMA:
            raise BrokerError("LAUNCH_BROKER_REFUSED", "wrong launch request schema")
        response = self._report("prepare", self._call("prepare", request))
        state = str(response.get("state") or response.get("status") or "").upper()
        if state not in {"PREPARED", "READY"}:
            raise BrokerError("LAUNCH_BROKER_REFUSED",
                              "prepare returned %s" % (state or "no state"))
        if not response.get("prepared_id") and not response.get("launch_id"):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "prepare omitted prepared_id")
        if not (response.get("host_authorized") is True or response.get("grant")):
            raise BrokerError("LAUNCH_BROKER_REFUSED", "prepare did not carry host authorization")
        return response

    def start(self, prepared):
        if self.test_only is not True:
            ready_report = self.production_ready_report()
            if not ready_report.get("ready"):
                raise BrokerError(
                    "REAL_SEND_DISABLED_PREVIEW",
                    ready_report.get("detail")
                    or "production Host Broker has not provided a verified READY proof",
                )
        response = self._report("start", self._call("start", prepared))
        state = str(response.get("state") or response.get("status") or "").upper()
        started = bool(response.get("started")) or state in {"STARTED", "RUNNING"}
        if not started:
            return {
                "started": False, "state": state or "NOT_STARTED",
                "reason_code": response.get("reason_code", "PROCESS_NOT_STARTED"),
                "detail": response.get("detail"),
                "response": response,
            }
        verified = response.get("host_fact_verified") is True
        if not verified and callable(getattr(self.broker, "verify_launch_fact", None)):
            try:
                verified = self.broker.verify_launch_fact(response)
            except Exception:
                verified = False
        if not verified and not self.test_only:
            raise BrokerError("HOST_FACT_UNVERIFIED",
                              "broker start lacks a verified host launch fact")
        return {
            "started": True, "state": "STARTED",
            "launch_id": response.get("launch_id") or response.get("handle_id"),
            "pid": response.get("pid"),
            "stdout_path": response.get("stdout_path"),
            "stderr_path": response.get("stderr_path"),
            "launch_fact": response.get("launch_fact"),
            "host_fact_verified": verified,
            "test_only": self.test_only,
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
