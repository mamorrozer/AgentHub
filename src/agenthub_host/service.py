"""Native Windows SCM lifecycle and authenticated local dispatch endpoint.

The current production broker is blocked. A blocked doctor is a failed service
startup, never SERVICE_RUNNING. Service installation and account/configuration
protection remain separate administrator actions; this module changes none.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading

from .broker import Deployment, ProductionHostBroker
from .keys import CngKeyProvider, KeyPurpose, TrustCatalogue
from .security_policy import DeploymentSecurityPolicy, VerificationScope
from .state import ReplayJournal
from .windows import measure_current_process


STOPPED, START_PENDING, STOP_PENDING, RUNNING = 1, 2, 3, 4
ERROR_SERVICE_SPECIFIC_ERROR = 1066


class ServiceStartupError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def load_pinned_json(path, expected_sha256):
    """Read one bounded public file and authenticate bytes before interpreting."""
    if type(expected_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ServiceStartupError("PUBLIC_CONFIG_DIGEST_PIN_REQUIRED")
    with open(path, "rb") as source:
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ServiceStartupError("PUBLIC_CONFIG_DIGEST_MISMATCH")

    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ServiceStartupError("PUBLIC_CONFIG_DUPLICATE_FIELD")
            result[name] = value
        return result

    def constant(_):
        raise ServiceStartupError("PUBLIC_CONFIG_INVALID_JSON_NUMBER")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, UnicodeError) as exc:
        raise ServiceStartupError("PUBLIC_CONFIG_INVALID_JSON") from exc


class _ReadOnlyJournal(ReplayJournal):
    def __init__(self, path, *, anchor=None, anchor_catalogue=None, journal_id=None):
        self.path = Path(path).resolve(strict=True)
        self.anchor = anchor
        self.anchor_catalogue = anchor_catalogue
        self.journal_id = journal_id
        if not self.path.is_file():
            raise ServiceStartupError("EXISTING_HOST_JOURNAL_REQUIRED")
        wal = Path(str(self.path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise ServiceStartupError("READ_ONLY_JOURNAL_REQUIRES_QUIESCENT_SNAPSHOT")

    @contextmanager
    def _db(self):
        # immutable mode prevents SQLite from making WAL/SHM side files. Use only
        # for offline doctor; service startup uses the normal locking connection.
        connection = sqlite3.connect(self.path.as_uri() + "?mode=ro&immutable=1", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()


class ConfiguredRuntime:
    """Opens only explicitly named keys and existing state; no provisioning."""
    def __init__(self, args, *, read_only=False, dependencies=None):
        self.args, self.read_only = args, read_only
        self.dependencies = dependencies or RuntimeDependencies()
        self.key = None
        self.broker = None
        self.dispatch_server = None
        self.journal = None

    def _pinned_security_inputs(self, deployment):
        args = self.args
        policy_path = getattr(args, "security_policy", None)
        policy_sha = getattr(args, "security_policy_sha256", None)
        scope_path = getattr(args, "verification_scope", None)
        scope_sha = getattr(args, "verification_scope_sha256", None)
        if not all((policy_path, policy_sha, scope_path, scope_sha)):
            raise ServiceStartupError("PINNED_SECURITY_POLICY_AND_SCOPE_REQUIRED")
        try:
            policy = DeploymentSecurityPolicy.from_dict(load_pinned_json(policy_path, policy_sha))
            scope = VerificationScope.from_dict(load_pinned_json(scope_path, scope_sha))
        except (ValueError, TypeError) as exc:
            raise ServiceStartupError("PINNED_SECURITY_CONFIGURATION_INVALID") from exc
        if not policy.matches_deployment(deployment):
            raise ServiceStartupError("PINNED_SECURITY_POLICY_DEPLOYMENT_MISMATCH")
        if not scope.matches_policy(policy)[0]:
            raise ServiceStartupError("PINNED_VERIFICATION_SCOPE_POLICY_MISMATCH")
        return policy, scope

    def startup(self):
        args = self.args
        deployment = Deployment.from_dict(load_pinned_json(args.deployment, args.deployment_sha256))
        if deployment.service_name != args.service_name:
            raise ServiceStartupError("PINNED_SERVICE_NAME_MISMATCH")
        security_policy, expected_scope = self._pinned_security_inputs(deployment)
        current = measure_current_process()
        if current["sid"] != deployment.host_sid or current["token_type"] != "PRIMARY":
            raise ServiceStartupError("PINNED_HOST_TOKEN_MISMATCH")
        records = load_pinned_json(args.authority_trust, args.authority_trust_sha256)
        if (type(records) is not list or not records
                or any(type(record) is not dict or record.get("purpose") != "authority"
                       for record in records)):
            raise ServiceStartupError("PINNED_AUTHORITY_CATALOGUE_REQUIRED")
        catalogue = TrustCatalogue(records)
        if not re.fullmatch(r"[0-9a-f]{64}", args.host_key_fingerprint):
            raise ServiceStartupError("PINNED_HOST_FINGERPRINT_REQUIRED")
        self.key = CngKeyProvider.open(args.host_key_name, KeyPurpose.HOST)
        if self.key.public_identity()["fingerprint"] != args.host_key_fingerprint:
            raise ServiceStartupError("PINNED_HOST_KEY_MISMATCH")
        if not Path(args.journal).is_file():
            raise ServiceStartupError("EXISTING_HOST_JOURNAL_REQUIRED")
        anchor = self.dependencies.external_replay_anchor
        anchor_catalogue = self.dependencies.external_replay_anchor_catalogue
        if self.read_only:
            journal = _ReadOnlyJournal(args.journal, anchor=anchor,
                                       anchor_catalogue=anchor_catalogue,
                                       journal_id=deployment.host_instance if anchor else None)
        else:
            journal = ReplayJournal(
                args.journal, anchor=anchor,
                anchor_catalogue=anchor_catalogue,
                journal_id=deployment.host_instance if anchor else None,
            )
        self.journal = journal
        if not journal.audit()["valid"]:
            raise ServiceStartupError("HOST_JOURNAL_INTEGRITY_FAILED")

        dispatch_pipe = getattr(args, "dispatch_pipe", None)
        authority_sid = getattr(args, "authority_sid", None)
        host_trust_path = getattr(args, "host_trust", None)
        host_trust_sha = getattr(args, "host_trust_sha256", None)
        canary_proof_path = getattr(args, "canary_proof", None)
        canary_proof_sha = getattr(args, "canary_proof_sha256", None)

        host_catalogue = None
        if host_trust_path:
            host_records = load_pinned_json(host_trust_path, host_trust_sha)
            if (type(host_records) is not list or not host_records
                    or any(type(r) is not dict or r.get("purpose") != "host" for r in host_records)):
                raise ServiceStartupError("PINNED_HOST_CATALOGUE_REQUIRED")
            host_catalogue = TrustCatalogue(host_records)
        canary_proof = None
        if canary_proof_path:
            canary_proof = load_pinned_json(canary_proof_path, canary_proof_sha)

        self.broker = ProductionHostBroker(
            deployment=deployment,
            host_key=self.key,
            authority_catalogue=catalogue,
            host_catalogue=host_catalogue,
            grant_provider=self.dependencies.grant_provider,
            executor_token_provider=self.dependencies.executor_token_provider,
            executable_pin_provider=self.dependencies.executable_pin_provider,
            canary_proof_provider=(lambda: canary_proof) if canary_proof is not None else None,
            dispatch_ready=False,
            journal=journal,
            security_policy=security_policy,
            expected_scope=expected_scope,
        )
        recovered = [] if self.read_only else journal.recover(self.broker.service_instance)
        if dispatch_pipe and not self.read_only:
            if not authority_sid or not re.fullmatch(r"S-1-\d+(?:-\d+)+", authority_sid):
                raise ServiceStartupError("PINNED_AUTHORITY_SID_REQUIRED")
            from .dispatch import AuthenticatedDispatchServer, WindowsNamedPipeServer
            dispatch_handler = AuthenticatedDispatchServer(
                self.broker, deployment=deployment, host_key=self.key,
                authority_catalogue=catalogue, expected_authority_sid=authority_sid,
                journal=journal,
            )
            self.dispatch_server = WindowsNamedPipeServer(
                dispatch_pipe, dispatch_handler,
                host_sid=deployment.host_sid, authority_sid=authority_sid,
            )

        # Open IPC only after every other production prerequisite is satisfied.
        # Re-run Doctor against the live listener before any READY result.
        report = self.broker.doctor()
        blockers = list(report.get("blockers", []))
        if (not self.read_only and self.dispatch_server is not None
                and blockers == ["AUTHENTICATED_HOST_IPC_NOT_IMPLEMENTED"]):
            self.start_dispatch()
            report = self.doctor()
        if not (self.dispatch_server is not None and self.dispatch_server.ready):
            report["status"] = "BLOCKED"
            report["supports_real_mode"] = False
            report["blockers"] = list(dict.fromkeys(
                report.get("blockers", []) + ["AUTHENTICATED_DISPATCH_NOT_READY"]
            ))

        report["service_entrypoint"] = "NATIVE_SCM_IMPLEMENTED_DEPLOYMENT_NOT_VERIFIED"
        report["journal_recovery"] = {"mode": "READ_ONLY" if self.read_only else
                                      ("EXTERNAL_ANCHORED" if journal.production_anchored
                                       else "LOCAL_FAIL_CLOSED"),
                                      "unknown_launch_ids": recovered,
                                      "process_cleanup_verified": False,
                                      "automatic_retry_permitted": False}
        return report

    def start_dispatch(self):
        if self.dispatch_server is not None:
            self.dispatch_server.start()
            if not self.dispatch_server.ready:
                self.broker.dispatch_ready = False
                raise ServiceStartupError("AUTHENTICATED_DISPATCH_NOT_READY")
            self.broker.dispatch_ready = True

    def doctor(self):
        if self.broker is None:
            raise ServiceStartupError("SERVICE_RUNTIME_NOT_STARTED")
        self.broker.dispatch_ready = bool(
            self.dispatch_server is not None and self.dispatch_server.ready
        )
        return self.broker.doctor()

    def close(self):
        try:
            if self.dispatch_server is not None:
                self.dispatch_server.stop()
                self.dispatch_server = None
        finally:
            if self.key is not None:
                self.key.close()
                self.key = None


class ServiceController:
    """SCM state machine with short control callbacks and deterministic teardown."""
    def __init__(self, runtime_factory, status_sink):
        self.runtime_factory, self.status_sink = runtime_factory, status_sink
        self.stop_event, self.running_event = threading.Event(), threading.Event()
        self._lock = threading.RLock()
        self.state = STOPPED
        self.last_report = None
        self._checkpoint = 0

    def _status(self, state, win32_exit_code=0, service_specific_exit_code=0):
        with self._lock:
            self.state = state
            pending = state in (START_PENDING, STOP_PENDING)
            self._checkpoint = self._checkpoint + 1 if pending else 0
            self.status_sink({"state": state,
                              "controls_accepted": 5 if state == RUNNING else 0,
                              "win32_exit_code": win32_exit_code,
                              "service_specific_exit_code": service_specific_exit_code,
                              "checkpoint": self._checkpoint,
                              "wait_hint": 10000 if pending else 0})

    def control(self, control):
        if control == 4:  # INTERROGATE: status has not changed.
            return 0
        if control not in (1, 5):  # STOP, SHUTDOWN only; no custom launch controls.
            return 120  # ERROR_CALL_NOT_IMPLEMENTED
        with self._lock:
            self.stop_event.set()
            if self.state not in (STOPPED, STOP_PENDING):
                self._status(STOP_PENDING)
        return 0

    def run(self):
        runtime, failed = None, False
        self._status(START_PENDING)
        try:
            runtime = self.runtime_factory()
            report = runtime.startup()
            self.last_report = report
            if (type(report) is not dict or report.get("status") != "READY"
                    or report.get("supports_real_mode") is not True
                    or report.get("test_only") is not False):
                raise ServiceStartupError("PRODUCTION_STARTUP_BLOCKED")
            if hasattr(runtime, "start_dispatch"):
                runtime.start_dispatch()
                doctor = getattr(runtime, "doctor", None)
                if callable(doctor):
                    report = doctor()
                    self.last_report = report
                    if (type(report) is not dict or report.get("status") != "READY"
                            or report.get("supports_real_mode") is not True
                            or report.get("test_only") is not False):
                        raise ServiceStartupError("PRODUCTION_STARTUP_BLOCKED_AFTER_DISPATCH")
            with self._lock:
                if not self.stop_event.is_set():
                    self._status(RUNNING)
                    self.running_event.set()
            self.stop_event.wait()
        except Exception as exc:
            failed = True
            if type(self.last_report) is not dict:
                self.last_report = {"status": "BLOCKED", "blockers": []}
            self.last_report["status"] = "BLOCKED"
            self.last_report.setdefault("blockers", []).append(
                getattr(exc, "code", "SERVICE_STARTUP_FAILED"))
        finally:
            try:
                if runtime is not None:
                    runtime.close()
            except Exception:
                failed = True
                if type(self.last_report) is not dict:
                    self.last_report = {"status": "BLOCKED", "blockers": []}
                self.last_report["status"] = "BLOCKED"
                self.last_report.setdefault("blockers", []).append("CLEANUP_FAILED")
            self.running_event.clear()
            self._status(STOPPED, ERROR_SERVICE_SPECIFIC_ERROR if failed else 0,
                         1 if failed else 0)


class _ServiceStatus(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "service_type", "state", "controls_accepted", "win32_exit_code",
        "service_specific_exit_code", "checkpoint", "wait_hint")]


class NativeScmService:
    """Windows own-process service. Creating this object does not install it."""
    def __init__(self, service_name, runtime_factory):
        if os.name != "nt":
            raise ServiceStartupError("WINDOWS_SCM_REQUIRED")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", service_name):
            raise ServiceStartupError("INVALID_SERVICE_NAME")
        self.service_name, self.runtime_factory = service_name, runtime_factory
        self.api = ctypes.WinDLL("advapi32.dll", use_last_error=True)
        self._main_type = ctypes.WINFUNCTYPE(None, ctypes.c_uint32,
                                            ctypes.POINTER(ctypes.c_wchar_p))
        self._handler_type = ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32,
                                               ctypes.c_uint32, ctypes.c_void_p,
                                               ctypes.c_void_p)
        main_type = self._main_type

        class ServiceTableEntry(ctypes.Structure):
            _fields_ = [("service_name", ctypes.c_wchar_p), ("service_main", main_type)]

        self._entry_type = ServiceTableEntry
        self.api.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(ServiceTableEntry)]
        self.api.StartServiceCtrlDispatcherW.restype = ctypes.c_int
        self.api.RegisterServiceCtrlHandlerExW.argtypes = [ctypes.c_wchar_p,
                                                          self._handler_type, ctypes.c_void_p]
        self.api.RegisterServiceCtrlHandlerExW.restype = ctypes.c_void_p
        self.api.SetServiceStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ServiceStatus)]
        self.api.SetServiceStatus.restype = ctypes.c_int
        self.status_handle = None
        self.callback_error = None
        self.controller = ServiceController(runtime_factory, self._set_status)
        # Keep callback references alive until StartServiceCtrlDispatcher returns.
        self._handler_callback = self._handler_type(self._control)
        self._main_callback = self._main_type(self._service_main)

    def _set_status(self, value):
        status = _ServiceStatus(0x10, **value)  # SERVICE_WIN32_OWN_PROCESS
        if not self.api.SetServiceStatus(self.status_handle, ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())

    def _control(self, control, event_type, event_data, context):
        try:
            return self.controller.control(control)
        except BaseException as exc:
            self.callback_error = exc
            self.controller.stop_event.set()
            return 1064  # ERROR_EXCEPTION_IN_SERVICE

    def _service_main(self, argc, argv):
        try:
            self.status_handle = self.api.RegisterServiceCtrlHandlerExW(
                self.service_name, self._handler_callback, None)
            if not self.status_handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self.controller.run()
        except BaseException as exc:
            # ctypes callbacks must never leak Python exceptions back to SCM.
            self.callback_error = exc
            if self.status_handle and self.controller.state != STOPPED:
                try:
                    self._set_status({"state": STOPPED, "controls_accepted": 0,
                                      "win32_exit_code": 1066, "service_specific_exit_code": 2,
                                      "checkpoint": 0, "wait_hint": 0})
                except BaseException:
                    pass

    def dispatch(self):
        table = (self._entry_type * 2)()
        table[0].service_name, table[0].service_main = self.service_name, self._main_callback
        if not self.api.StartServiceCtrlDispatcherW(table):
            raise ctypes.WinError(ctypes.get_last_error())
        if self.callback_error:
            raise ServiceStartupError("SCM_CALLBACK_FAILED")
        return self.controller.last_report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("run", "doctor"))
    parser.add_argument("--service-name", required=True)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--deployment-sha256", required=True)
    parser.add_argument("--host-key-name", required=True)
    parser.add_argument("--host-key-fingerprint", required=True)
    parser.add_argument("--authority-trust", required=True)
    parser.add_argument("--authority-trust-sha256", required=True)
    parser.add_argument("--journal", required=True)
    parser.add_argument("--dispatch-pipe", default=None)
    parser.add_argument("--authority-sid", default=None)
    parser.add_argument("--host-trust", default=None)
    parser.add_argument("--host-trust-sha256", default=None)
    parser.add_argument("--canary-proof", default=None)
    parser.add_argument("--canary-proof-sha256", default=None)
    parser.add_argument("--security-policy", default=None)
    parser.add_argument("--security-policy-sha256", default=None)
    parser.add_argument("--verification-scope", default=None)
    parser.add_argument("--verification-scope-sha256", default=None)
    args = parser.parse_args(argv)
    try:
        if args.operation == "run":
            # No configuration, journal or CNG key is opened before SCM dispatch.
            report = NativeScmService(args.service_name, lambda: ConfiguredRuntime(args)).dispatch()
        else:
            runtime = ConfiguredRuntime(args, read_only=True)
            try:
                report = runtime.startup()
            finally:
                runtime.close()
        result = report or {"status": "BLOCKED", "reason_code": "SERVICE_STOPPED"}
        code = 0 if result.get("status") == "READY" else 2
    except Exception as exc:
        winerror = getattr(exc, "winerror", None)
        result = {"status": "BLOCKED", "reason_code": "SCM_DISPATCHER_REQUIRED" if winerror == 1063
                  else getattr(exc, "code", type(exc).__name__), "winerror": winerror}
        code = 2
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return code


@dataclass(frozen=True)
class RuntimeDependencies:
    """Trusted deployment adapters injected by a reviewed service composition root.

    The standalone CLI supplies none. Production composition must provide an
    independently pinned replay anchor, Authority grant channel, Executor token
    provider, and executable hash pin provider.
    """
    external_replay_anchor: object | None = None
    external_replay_anchor_catalogue: TrustCatalogue | None = None
    grant_provider: object | None = None
    executor_token_provider: object | None = None
    executable_pin_provider: object | None = None


if __name__ == "__main__":
    sys.exit(main())
