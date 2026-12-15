"""Stable personal-edition entry point: ``execute_step(request) -> dict``.

One call runs the full eight-method worker lifecycle against a real
PERSONAL_LOCAL Host Launch Broker. There is no synthetic scheduler: ``start``
is the broker's ``start`` and creates a real OS process. A missing declared
artifact can never produce RESULT_READY. UNCERTAIN never triggers a replay.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
_CI_SRC = _ROOT / "adapters" / "client_integration" / "src"
for _path in (str(_ROOT), str(_CI_SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from agenthub_workers.ids import require_id
from agenthub_workers.storage import atomic_write_json, sha256_file

from .broker import ISOLATION_CLAIM, MODE, PersonalLocalHostBroker
from .worker import PersonalLocalWorker
from .. import runtime as _runtime

_HERE = Path(__file__).resolve().parent
_DEFAULT_STATE_ROOT = _runtime.workers_root() / "runs"
_EVIDENCE_ROOT = _runtime.workers_root() / "evidence"
_REQUEST_FIELDS = (
    "leader_task_id", "plan_id", "step_id", "run_id", "attempt_id", "task_id",
    "client_id", "agent", "command", "cwd", "timeout_seconds",
    "expected_artifacts", "prompt",
)
_REL_ARTIFACT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")

# Active launches are registered only between a real broker start and the end
# of execute_step. cancel_active() uses this registry to reach the same broker
# handle that owns the real process; it never synthesizes a cancellation.
_ACTIVE_LOCK = threading.RLock()
_ACTIVE_RUNS: dict[str, dict] = {}


def _register_active(run_id, broker, launch_id, worker):
    with _ACTIVE_LOCK:
        _ACTIVE_RUNS[run_id] = {
            "broker": broker, "launch_id": launch_id, "worker": worker,
            "run_root": str(worker.run_root), "registered_at": time.time(),
        }


def _unregister_active(run_id, launch_id):
    with _ACTIVE_LOCK:
        entry = _ACTIVE_RUNS.get(run_id)
        if entry is not None and entry["launch_id"] == launch_id:
            del _ACTIVE_RUNS[run_id]


def cancel_active(run_id: str) -> dict:
    """Cancel a running launch from outside execute_step.

    The local PERSONAL_LOCAL launch is looked up in the in-process registry
    first.  A Codex launch is not in that registry: it is owned by the TASK27
    Host broker and is found through the durable active-run index, so a restart
    or a second process can cancel the same process tree.
    """
    result = {
        "status": "NOT_FOUND", "reason_code": "NOT_FOUND", "run_id": run_id,
        "launch_id": None, "pid": None, "exit_code": None, "tree_empty": None,
        "reason_detail": None, "test_only": True, "isolation_claim": ISOLATION_CLAIM,
        "is_sandbox": False,
    }
    if not isinstance(run_id, str) or not run_id:
        result["reason_detail"] = "run_id must be a non-empty string"
        result["reason_code"] = "INPUT_INVALID"
        return result
    local = _cancel_local_active(run_id, result)
    if local["status"] != "NOT_FOUND":
        return local
    try:
        from . import codex_bridge
        codex = codex_bridge.cancel(run_id)
    except Exception as exc:  # noqa: BLE001 - a failed cancel is never success
        result.update(status="UNCERTAIN", reason_code="CANCEL_FAILED",
                      reason_detail="%s: %s" % (type(exc).__name__, exc))
        return result
    if codex is None:
        return result
    result.update(codex)
    result.setdefault("test_only", True)
    result.setdefault("isolation_claim", ISOLATION_CLAIM)
    result.setdefault("is_sandbox", False)
    return result


def _cancel_local_active(run_id: str, result: dict) -> dict:
    with _ACTIVE_LOCK:
        entry = _ACTIVE_RUNS.get(run_id)
    if entry is None:
        result["reason_detail"] = "no active PERSONAL_LOCAL or Codex launch for this run_id"
        return result
    handle_ref = {"launch_id": entry["launch_id"]}
    result["launch_id"] = entry["launch_id"]
    try:
        response = entry["broker"].cancel(handle_ref)
    except Exception as exc:
        result.update(status="UNCERTAIN", reason_code="CANCEL_FAILED",
                      reason_detail="%s: %s" % (type(exc).__name__, exc))
        return result
    state = str(response.get("state") or response.get("status") or "").upper()
    result.update({
        "pid": response.get("pid"), "exit_code": response.get("exit_code"),
        "tree_empty": response.get("tree_empty"),
        "reason_code": response.get("reason_code"),
        "reason_detail": response.get("detail"),
    })
    if state == "CANCELLED":
        result["status"] = "CANCELLED"
    elif state in {"SUCCEEDED", "FAILED", "TIMEOUT", "OUTPUT_LIMIT_EXCEEDED",
                   "UNCERTAIN"}:
        result["status"] = "NOT_RUNNING"
        result["reason_detail"] = (response.get("detail") or
                                   "process already reached a terminal state")
    else:
        result["status"] = "UNCERTAIN"
    try:
        marker = Path(entry["run_root"]) / "CANCEL_REQUEST.json"
        atomic_write_json(marker, {
            "schema": "agenthub.external-cancel-request/1",
            "run_id": run_id, "launch_id": entry["launch_id"],
            "status": result["status"], "reason_code": result["reason_code"],
            "pid": result["pid"], "tree_empty": result["tree_empty"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "test_only": True,
        })
        result["audit_path"] = str(marker)
    except OSError:
        pass
    return result


def _state_root() -> Path:
    override = os.environ.get("AGENTHUB_PERSONAL_WORKERS_STATE")
    return Path(override).resolve() if override else _DEFAULT_STATE_ROOT.resolve()


def _blank_result(request):
    return {
        "status": "UNCERTAIN",
        "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
        "reason_detail": None,
        "artifacts": [],
        "stdout_sha256": None,
        "stderr_sha256": None,
        "launch_fact": None,
        "outcome_fact": None,
        "evidence": [],
        "operation_results": [],
        "schema": "agenthub.personal-local-execute-step/1",
        "mode": MODE,
        "isolation_claim": ISOLATION_CLAIM,
        "is_sandbox": False,
        "test_only": True,
        "production_eligible": False,
        "replay_allowed": False,
        "auto_replay_performed": False,
        "request_echo": {k: request.get(k) for k in _REQUEST_FIELDS
                         if isinstance(request, dict)},
    }


def _validate(request):
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    missing = [name for name in _REQUEST_FIELDS if name not in request]
    if missing:
        raise ValueError("missing request fields: %s" % ", ".join(missing))
    task = {
        "leader_task_id": require_id(request["leader_task_id"], "leader_task_id"),
        "plan_id": require_id(request["plan_id"], "plan_id"),
        "step_id": require_id(request["step_id"], "step_id"),
        "run_id": require_id(request["run_id"], "run_id"),
        "attempt_id": require_id(request["attempt_id"], "attempt_id"),
        "task_id": require_id(request["task_id"], "task_id"),
        "client_id": require_id(request["client_id"], "client_id"),
    }
    agent = request["agent"]
    if not isinstance(agent, str) or not agent.strip():
        raise ValueError("agent must be non-empty text")
    command = request["command"]
    if not isinstance(command, list) or not command or not all(
            isinstance(x, str) and x for x in command):
        raise ValueError("command must be a non-empty list of strings")
    cwd = request["cwd"]
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        raise ValueError("cwd must be an existing absolute directory")
    timeout = request["timeout_seconds"]
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not (1 <= timeout <= 3600):
        raise ValueError("timeout_seconds must be an int in [1, 3600]")
    expected = request["expected_artifacts"]
    if not isinstance(expected, list) or not expected or not all(
            isinstance(x, str) and _REL_ARTIFACT.fullmatch(x) and ".." not in
            Path(x).parts and "\\" not in x and ":" not in x for x in expected):
        raise ValueError("expected_artifacts must be non-empty relative POSIX paths")
    if not isinstance(request["prompt"], str) or not request["prompt"].strip():
        raise ValueError("prompt must be non-empty text")
    prompt_sha = hashlib.sha256(request["prompt"].encode("utf-8")).hexdigest()
    return {
        "task": {**task, "prompt": request["prompt"], "inputs": [],
                 "expected_artifacts": list(expected)},
        "command": list(command), "cwd": cwd, "timeout": timeout,
        "expected": list(expected), "agent": agent, "prompt_sha256": prompt_sha,
    }


def _status_of(document):
    status = document.get("status")
    reason = document.get("reason_code")
    if status == "RESULT_READY":
        return "RESULT_READY", reason or "OK"
    if status == "CANCELLED":
        return "CANCELLED", reason or "CANCELLED"
    if status == "BLOCKED":
        return "BLOCKED", reason or "BLOCKED"
    if status in {"TIMEOUT", "UNCERTAIN", "MANUAL_REQUIRED"}:
        return "UNCERTAIN", reason or "UNKNOWN_REQUIRES_RECONCILE"
    if status in {"FAILED", "REJECTED"}:
        return "REJECTED", reason or "ARTIFACT_MISSING"
    return "UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE"


def _public_artifacts(document):
    records = (document.get("artifacts") or {}).get("artifacts") or []
    return [{
        "path": record.get("path"),
        "sha256": record.get("sha256"),
        "present": bool(record.get("present")),
        "verified": bool(record.get("verified")),
        "reason": record.get("reason"),
    } for record in records]


def _write_evidence(request, result, envelopes, document, evidence_dir):
    """Persist raw output and every operation envelope; never delete evidence."""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    for index, envelope in enumerate(envelopes):
        name = "%02d_%s.json" % (index, envelope.get("operation", "op"))
        (evidence_dir / name).write_text(
            json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8", newline="\n")
    launch = (document or {}).get("launch") or {}
    for key in ("stdout", "stderr", "launch_fact", "outcome_fact"):
        path = launch.get(key + "_path") if key in ("stdout", "stderr") else None
        if path and Path(path).is_file():
            target = evidence_dir / (key + ".log")
            shutil.copyfile(path, target)
    for name, payload in (("launch_fact.json", launch.get("launch_fact")),
                          ("outcome_fact.json", document.get("outcome")),
                          ("response.json", result), ("state.json", document)):
        if payload is not None:
            (evidence_dir / name).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True,
                           default=str), encoding="utf-8", newline="\n")
    return sorted(str(p) for p in evidence_dir.iterdir() if p.is_file())


# ---------------------------------------------------------------------------
# Verified real-client chain (TASK27 Host Launch Broker).
#
# The TASK30 execution chain is reused *directly*: Task27HostBrokerBridge is a
# facade over the frozen TASK27 Host broker (Windows Job Object on Windows,
# POSIX process group on POSIX, Ed25519-signed launch fact verified by
# verify_launch_fact before start is accepted).  Unlike PersonalLocalHostBroker,
# its terminal disposition is derived from the Host-signed outcome fact,
# exit code, bounded evidence-hash re-check and independent artifact
# verification -- never from an ad-hoc parent-PID descendant snapshot.  That
# is why a real Node/Electron CLI (doubao) reaches RESULT_READY here while the
# PERSONAL_LOCAL path reports CHILD_TREE_RESIDUAL_UNCERTAIN.
#
# PROCESS SAFETY BOUNDARY:
#   * Task27HostBrokerBridge creates a NEW Job Object per launch via
#     HostBroker.launch -> backend.spawn, and stores the *only* control handle
#     in HostBroker._controls[launch_id].  Cancellation (CancellableHostBroker)
#     and cleanup operate strictly on that attempt-owned handle.
#   * WindowsJobBackend.tree_state() uses job_active_processes(spawn.job) (the
#     kernel's membership list for this job) and terminate_job(spawn.job) kills
#     only members of that job.  It never runs taskkill by parent PID and never
#     enumerates/kills unrelated software or a shared daemon.
#   * close() only terminates when is_process_alive(spawn.process), then closes
#     the handles this backend created.  No ACL/registry/service/account change,
#     no credential read, no Codex, no cross-account access, no replay.
#   * The adapter inside the frozen broker keeps execution/reconciliation
#     state only.  The single business state source remains personal/core.py
#     `_apply_result`; this bridge only returns a stable envelope.
#
# pipeline.make_task()/artifact_prompt() are deliberately NOT used: they are
# TASK30's "17+25 -> outputs/artifact.json" fixture.  The launch request below
# uses the exact argv/cwd/ids/expected_artifacts that core._request_for already
# produced (including doubao's --permission-mode ask_always).
# ---------------------------------------------------------------------------

# Agents that are real, verified external CLI clients.  "local" (the synthetic
# project worker) stays on the original PersonalLocalHostBroker path.  A future
# real CLI is opted in by adding its id here; nothing is inferred from argv.
_VERIFIED_CLI_IDS = frozenset({"doubao", "doubao-cli"})


def _uses_verified_chain(request: dict) -> bool:
    """True only for an explicitly verified real external CLI client.

    Both client_id and agent must point at the same verified CLI: core.py sets
    them from the same `step['agent']`, so a mismatch is treated as untrusted
    and falls back to the conservative PERSONAL_LOCAL path.
    """
    if not isinstance(request, dict):
        return False
    client_id = request.get("client_id")
    agent = request.get("agent")
    return (isinstance(client_id, str) and isinstance(agent, str)
            and client_id in _VERIFIED_CLI_IDS and agent in _VERIFIED_CLI_IDS
            and client_id == agent)


def _verified_launch_request(request, validated, build_environment):
    """Build the TASK27 launch request from core.py's already-built fields.

    argv is the exact `command` from core._request_for (registry.build_command
    output, prompt included); cwd, ids, timeout and expected_artifacts are also
    passed through verbatim.  No command is re-inferred and no permission flag
    is stripped or added.
    """
    env = build_environment({}, test_only=True)
    payload = {
        "schema": "agenthub.launch-request/1",
        "adapter_id": "personal-verified-command-adapter",
        "client_id": request["client_id"],
        "task_id": request["task_id"],
        "leader_task_id": request["leader_task_id"],
        "plan_id": request["plan_id"],
        "step_id": request["step_id"],
        "run_id": request["run_id"],
        "attempt_id": request["attempt_id"],
        "session_id": None,
        # TASK27 binding.validate_argv() rejects control characters in any
        # argv item. core._prompt_for() produces a multi-line prompt, so we
        # flatten CR/LF to a single space before handing the *same* command
        # to the verified chain. prompt_sha256 still binds the original text.
        "argv": [re.sub(r"[\r\n]+", " ", str(item)).replace("\x00", "")
                 for item in request["command"]],
        "cwd": request["cwd"],
        "env": env,
        "timeout_seconds": int(request["timeout_seconds"]),
        "prompt_sha256": validated["prompt_sha256"],
        "input_manifest_sha256": hashlib.sha256(b"[]").hexdigest(),
        "budget": {"unit": "launches", "max_launches": 1, "reserved": 1,
                   "consumed": 0, "released": 0, "test_only": True},
        "execution_tier": "TEST_ONLY",
        "execution_mode": "TEST_ONLY",
        "production_eligible": False,
        "test_only": True,
        "real_mode": False,
        "require_host_fact": True,
        "expected_artifacts": list(request["expected_artifacts"]),
    }
    bound = {k: v for k, v in payload.items() if k != "request_sha256"}
    payload["request_sha256"] = hashlib.sha256(json.dumps(
        bound, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()
    return payload


def _verify_project_artifacts(project, expected):
    """Hash declared artifacts under core.py's project root (one source of truth).

    core._apply_result independently checks the same `project / rel` paths, so
    verification here must use the identical root; a missing or unsafe path can
    never become RESULT_READY.
    """
    root = Path(project).resolve()
    records = []
    for entry in expected:
        rel = entry["path"] if isinstance(entry, dict) else str(entry)
        record = {"path": rel, "sha256": None, "present": False,
                  "verified": False, "reason": None}
        try:
            candidate = (root / rel).resolve()
            candidate.relative_to(root)
            unsafe = (".." in Path(rel).parts or Path(rel).is_absolute()
                      or "\\" in rel or ":" in rel)
            if unsafe:
                record["reason"] = "ARTIFACT_UNSAFE_PATH"
            elif candidate.is_file() and not candidate.is_symlink():
                record["sha256"] = sha256_file(candidate)
                record["present"] = True
                record["verified"] = True
            else:
                record["reason"] = "ARTIFACT_MISSING"
        except (OSError, ValueError):
            record["reason"] = "ARTIFACT_UNSAFE_PATH"
        records.append(record)
    return {"artifacts": records,
            "verified": bool(records) and all(r["verified"] for r in records)}


def _execute_via_verified_chain(request, validated, evidence_dir, result,
                                started, guard=None):
    """Drive the TASK27 Host broker chain; return (result, envelopes, doc, launch_id).

    This function never declares business status beyond the stable envelope
    consumed by core._apply_result.  Internal broker state is execution and
    reconciliation evidence only.
    """
    import sys
    from types import SimpleNamespace

    from agenthub_workers.broker_port import BrokerError, HostLaunchBrokerPort
    from agenthub_workers.commands import build_environment

    # client_integration is a package only under <root>/client_integration/src,
    # not at the project root.  Inject that path, then bootstrap installs the
    # vendored TASK27 broker and .deps paths.  No system/global state is changed.
    # A real model step can run far longer than the legacy 120 s fact lifetime;
    # raise it for the personal bridge before the vendored broker is imported.
    os.environ.setdefault("AGENTHUB_FACT_TTL_SECONDS", "1800")
    _repo_root = Path(__file__).resolve().parents[3]
    ci_src = _repo_root / "adapters" / "client_integration" / "src"
    if not ci_src.is_dir():
        ci_src = _repo_root / "client_integration" / "src"
    if str(ci_src) not in sys.path:
        sys.path.insert(0, str(ci_src))
    from client_integration import bootstrap  # noqa: F401 - installs TASK27 paths
    from client_integration.broker_bridge import Task27HostBrokerBridge

    task = validated["task"]
    envelopes = []
    launch_id = None
    document = {"status": "NEW", "reason_code": None, "launch": {},
                "outcome": {}, "artifacts": {"artifacts": []}}
    launch_request = _verified_launch_request(request, validated,
                                              build_environment)
    bridge = Task27HostBrokerBridge(
        root=evidence_dir / "task27" / "bridge",
        state_root=evidence_dir / "task27" / "state",
        host_instance_id="AH-PERSONAL-%s" % str(task["run_id"])[:24],
        consumer_id="AH-PERSONAL-CORE",
    )
    port = HostLaunchBrokerPort(bridge)

    def _finish(status, reason, *, detail=None):
        # Keep the same stable envelope core.py::_apply_result consumes.  The
        # adapter/broker internal document is never a second business state;
        # these fields are only the public execution/reconciliation evidence.
        artifacts = (document.get("artifacts") or {}).get("artifacts") or []
        result.update({
            "status": status, "reason_code": reason, "reason_detail": detail,
            "artifacts": artifacts,
            "launch_fact": (document.get("launch") or {}).get("launch_fact"),
            "outcome_fact": document.get("outcome"),
            "verified_chain": "TASK27_HOST_JOB_OBJECT",
        })
        return result, envelopes, document, launch_id

    # --- doctor -----------------------------------------------------------
    doctor = port.doctor()
    envelopes.append(doctor)
    if doctor.get("status") in {"BLOCKED", "REJECTED"}:
        document["status"] = "BLOCKED"
        document["reason_code"] = doctor.get("reason_code")
        return _finish("BLOCKED", doctor.get("reason_code")
                       or "LAUNCH_BROKER_UNAVAILABLE", detail=doctor.get("detail"))

    # --- prepare ----------------------------------------------------------
    try:
        prepared = port.prepare(launch_request)
    except BrokerError as exc:
        document["status"] = "BLOCKED"
        document["reason_code"] = exc.code
        return _finish("BLOCKED", exc.code, detail=exc.detail)
    envelopes.append(prepared)

    # --- start ------------------------------------------------------------
    if guard:
        from .. import quota
        lifecycle = quota.begin_launch(guard["decision"])
        if not lifecycle.get("ok"):
            document["status"] = "BLOCKED"
            document["reason_code"] = lifecycle.get("code", "LIFECYCLE_RECORD_FAILED")
            return _finish("BLOCKED", document["reason_code"])
    try:
        started_op = port.start(prepared)
    except BrokerError as exc:
        if guard:
            from .. import quota
            quota.uncertain(guard["decision"])
        document["status"] = "BLOCKED"
        document["reason_code"] = exc.code
        return _finish("BLOCKED", exc.code, detail=exc.detail)
    envelopes.append(started_op)
    if not started_op.get("started"):
        if guard:
            from .. import quota
            quota.resolve(guard["decision"], "not_started", evidence="TASK27 start returned started=false")
        document["status"] = "REJECTED"
        document["reason_code"] = started_op.get("reason_code") or "PROCESS_NOT_STARTED"
        return _finish("REJECTED", document["reason_code"],
                       detail=started_op.get("detail"))

    launch_id = started_op.get("launch_id")
    if guard:
        from .. import quota
        marked = quota.confirm_started(guard["decision"])
        if not marked.get("ok"):
            quota.uncertain(guard["decision"])
    launch_fact = started_op.get("launch_fact") or {}
    stdout_path = started_op.get("stdout_path")
    stderr_path = started_op.get("stderr_path")
    document["launch"] = {
        "launch_id": launch_id, "stdout_path": stdout_path,
        "stderr_path": stderr_path, "launch_fact": launch_fact,
        "host_fact_verified": started_op.get("host_fact_verified") is True,
    }
    document["status"] = "RUNNING"
    if launch_id:
        # cancel_active() reaches this exact launch through the bridge's own
        # per-launch control handle; never a synthetic flag flip.
        _register_active(task["run_id"], bridge, launch_id,
                         SimpleNamespace(run_root=str(evidence_dir)))

    # --- bounded poll + explicit reconcile fallback -----------------------
    handle = {"launch_id": launch_id}
    deadline = started + int(request["timeout_seconds"]) + 15
    cancel_after = request.get("cancel_after_seconds")
    cancel_deadline = None
    if isinstance(cancel_after, (int, float)) and not isinstance(cancel_after, bool):
        if 0 < cancel_after < int(request["timeout_seconds"]):
            cancel_deadline = started + float(cancel_after)
    final = None
    while True:
        poll = port.poll(handle)
        envelopes.append(poll)
        state = str(poll.get("state") or poll.get("status") or "").upper()
        if state in {"EXITED", "CANCELLED", "UNKNOWN", "NOT_STARTED", "TIMEOUT"}:
            final = poll
            break
        if cancel_deadline is not None and time.monotonic() >= cancel_deadline:
            cancel = port.cancel(handle)
            envelopes.append(cancel)
            final = {"state": "CANCELLED", "reason_code": "CANCELLED",
                     "detail": cancel.get("detail")}
            break
        if time.monotonic() >= deadline:
            # Bounded supervision ends in an explicit cancel, never success.
            cancel = port.cancel(handle)
            envelopes.append(cancel)
            final = {"state": "TIMEOUT", "reason_code": "TIMEOUT",
                     "detail": "bounded supervision deadline exceeded"}
            break
        time.sleep(0.2)

    # A non-terminal observation requires a receipt-bearing reconcile before
    # any result may be accepted (pipeline.run_task does the same).  No replay.
    if str(final.get("state") or "").upper() not in {"EXITED", "CANCELLED", "TIMEOUT"}:
        try:
            reconciled = port.reconcile(handle)
            envelopes.append(reconciled)
            if str(reconciled.get("state") or "").upper() in {"EXITED", "CANCELLED"}:
                final = reconciled
        except Exception as exc:
            envelopes.append({"operation": "reconcile", "state": "UNKNOWN",
                              "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
                              "detail": "%s: %s" % (type(exc).__name__, exc)})

    stdout_sha = final.get("stdout_sha256")
    stderr_sha = final.get("stderr_sha256")
    if not stdout_sha and stdout_path and Path(stdout_path).is_file():
        stdout_sha = sha256_file(stdout_path)
    if not stderr_sha and stderr_path and Path(stderr_path).is_file():
        stderr_sha = sha256_file(stderr_path)
    result["stdout_sha256"] = stdout_sha
    result["stderr_sha256"] = stderr_sha

    # Retrieve the real Host-signed outcome fact (never synthesize one).
    outcome_fact = None
    try:
        outcome_fact = bridge.host.store.get_outcome(launch_id) if launch_id else None
    except Exception:
        outcome_fact = None
    document["outcome"] = outcome_fact or {}

    state = str(final.get("state") or "").upper()
    # A bridge-confirmed cancel (cancel_active during a blocking host.wait())
    # is authoritative even if the Host recorded an EXITED fact afterwards.
    # Never turn a cancellation into a success or a replay.
    bridge_cancelled = bool(launch_id and launch_id in getattr(
        bridge, "cancelled_launches", set()))
    if bridge_cancelled:
        document["status"] = "CANCELLED"
        document["reason_code"] = "CANCELLED"
        return _finish("CANCELLED", "CANCELLED",
                       detail="operator cancel confirmed by bridge")
    if state == "EXITED":
        if final.get("timed_out") is True:
            # A Host timeout never becomes RESULT_READY even if the process
            # happened to write a plausible artifact before it was killed.
            document["status"] = "UNCERTAIN"
            document["reason_code"] = "TIMEOUT"
            return _finish("UNCERTAIN", "TIMEOUT", detail=final.get("detail"))
        exit_code = final.get("exit_code")
        if exit_code not in (None, 0):
            document["status"] = "FAILED"
            document["reason_code"] = "PROCESS_EXITED_NONZERO"
            return _finish("REJECTED", "PROCESS_EXITED_NONZERO",
                           detail="client exit code %s" % exit_code)
        verified = _verify_project_artifacts(request["cwd"],
                                             request["expected_artifacts"])
        document["artifacts"] = verified
        document["status"] = "RESULT_READY" if verified["verified"] else "REJECTED"
        if verified["verified"]:
            document["reason_code"] = "OK"
            return _finish("RESULT_READY", "OK")
        reason = next((a["reason"] for a in verified["artifacts"]
                       if a.get("reason")), "ARTIFACT_MISSING")
        document["reason_code"] = reason
        return _finish("REJECTED", reason,
                       detail="declared artifact verification failed")
    if state == "CANCELLED":
        document["status"] = "CANCELLED"
        document["reason_code"] = "CANCELLED"
        return _finish("CANCELLED", "CANCELLED", detail=final.get("detail"))
    if state == "TIMEOUT":
        document["status"] = "UNCERTAIN"
        document["reason_code"] = "TIMEOUT"
        return _finish("UNCERTAIN", "TIMEOUT", detail=final.get("detail"))
    document["status"] = "UNCERTAIN"
    document["reason_code"] = final.get("reason_code") or "UNKNOWN_REQUIRES_RECONCILE"
    return _finish("UNCERTAIN", document["reason_code"], detail=final.get("detail"))


def _quota_client(agent: Any) -> str:
    text = str(agent or "").strip().lower()
    for key in ("codex", "doubao", "opencode", "workbuddy", "antigravity"):
        if text.startswith(key):
            return key
    return text


def _zero_model(agent: Any) -> bool:
    return str(agent or "").strip().lower() in {
        "local", "local-only", "local_deterministic", "localdeterministic"}


def _blocked(request: dict, reason: str, detail: str) -> dict:
    return {
        "status": "BLOCKED", "reason_code": reason, "reason_detail": detail,
        "artifacts": [], "stdout_sha256": None, "stderr_sha256": None,
        "launch_fact": None, "outcome_fact": None, "evidence": [],
        "operation_results": [], "schema": "agenthub.personal-local-execute-step/1",
        "mode": MODE, "isolation_claim": ISOLATION_CLAIM, "is_sandbox": False,
        "test_only": True, "production_eligible": False, "replay_allowed": False,
        "auto_replay_performed": False,
    }


def _begin_external_guard(request: dict) -> dict[str, Any] | None:
    """Fail fast on an open circuit, then reserve quota for one send."""
    if _zero_model(request.get("agent")):
        return None
    project_value = request.get("project")
    if not project_value:
        return {"blocked": _blocked(request, "PROJECT_REQUIRED",
                                   "A project is required for the durable quota ledger.")}
    try:
        from personal import authorization, quota
    except ImportError:
        return {"blocked": _blocked(request, "QUOTA_UNAVAILABLE",
                                   "The durable quota guard is unavailable.")}
    project = Path(str(project_value)).resolve()
    client = _quota_client(request.get("agent"))
    origin = str(request.get("origin") or request.get("entrypoint") or "worker")
    preflight = authorization.evaluate(
        project=project, client=client,
        entrypoint=str(request.get("entrypoint") or request.get("origin") or "worker"),
        role=str(request.get("role") or "execute"), model=request.get("model"),
        origin=origin)
    if not preflight.get("allowed"):
        return {"blocked": _blocked(
            request, str(preflight.get("reason_code") or preflight.get("code")
                         or "AUTHORIZATION_DENIED"),
            str(preflight.get("reason_detail") or preflight.get("reason")
                or "project authorization denied"))}
    circuit = quota.circuit_allow(project, client)
    if not circuit.get("allowed"):
        return {"blocked": _blocked(
            request, "CLIENT_CIRCUIT_OPEN",
            "client %s is in %s (%s); retry_after=%s" % (
                client, circuit.get("state"), circuit.get("reason"),
                circuit.get("retry_after")))}
    decision = quota.acquire(
        entrypoint=str(request.get("entrypoint") or request.get("origin") or "worker"),
        project=project, client=client, model=request.get("model"),
        role=str(request.get("role") or "execute"),
        task_id=request.get("task_id"), step_id=request.get("step_id"),
        origin=origin)
    if not decision.get("allowed"):
        return {"blocked": _blocked(
            request, str(decision.get("reason_code") or "QUOTA_DENIED"),
            "quota denied: %s" % (decision.get("reason_detail")
                                  or decision.get("reason_code")))}
    return {"decision": decision, "project": project, "client": client}


def _settle_external_guard(guard: dict[str, Any] | None, result: dict | None) -> None:
    if not guard or "decision" not in guard:
        return
    try:
        from personal import quota
    except ImportError:
        return
    decision = guard["decision"]
    project = guard["project"]
    client = guard["client"]
    status = str((result or {}).get("status") or "UNCERTAIN").upper()
    launched = bool((result or {}).get("launch_fact")
                    or (result or {}).get("launch_started"))
    if status == "RESULT_READY":
        usage = (result or {}).get("usage")
        quota.complete(decision, usage=usage if isinstance(usage, dict) else None,
                       session_id=(result or {}).get("session_id"),
                       observed_model=(result or {}).get("model_id"))
        quota.circuit_success(project, client)
        return
    if status not in {"BLOCKED", "FAILED", "REJECTED", "CANCELLED"}:
        # UNCERTAIN: the provider may have received the request; keep the
        # durable reservation until an explicit human reconciliation.
        if status == "UNCERTAIN":
            quota.uncertain(decision)
        quota.circuit_failure(project, client, "UNKNOWN")
        return
    if launched:
        # Fail-closed spend: a failed/cancelled call that actually started
        # still consumed a model request and must not release its reservation.
        quota.complete(decision, observed_model=(result or {}).get("model_id")
                       or decision.get("model"))
        if status in {"FAILED", "REJECTED"}:
            quota.circuit_failure(project, client, "DETERMINISTIC")
        return
    quota.abort(decision, status or "UNCERTAIN")
    if status == "BLOCKED":
        # A policy/prelaunch block is not a client outage; do not open the
        # circuit for it.  It is recorded in the quota audit instead.
        return
    if status in {"FAILED", "REJECTED"}:
        quota.circuit_failure(project, client, "DETERMINISTIC")


def _execute_codex(request: dict) -> dict:
    """Codex is a different lifecycle, but the quota guard is the same one."""
    guard = _begin_external_guard(request)
    if guard and guard.get("blocked"):
        return guard["blocked"]
    result = None
    started = time.monotonic()
    try:
        if guard and "decision" in guard:
            from personal import quota
            lifecycle = quota.begin_launch(guard["decision"])
            if not lifecycle.get("ok"):
                result = _blocked(request, lifecycle.get("code", "LIFECYCLE_RECORD_FAILED"),
                                  "could not persist launch intent")
                return result
        from . import codex_bridge
        result = codex_bridge.run(request)
        if guard and "decision" in guard:
            from personal import quota
            if (result or {}).get("launch_started"):
                quota.confirm_started(guard["decision"])
                if str((result or {}).get("status") or "").upper() == "UNCERTAIN":
                    quota.uncertain(guard["decision"])
            else:
                quota.resolve(guard["decision"], "not_started", evidence="Codex adapter returned no launch_started fact")
        return result
    except Exception as exc:  # noqa: BLE001 - a bridge error is never success
        if guard and "decision" in guard:
            try:
                from personal import quota
                quota.uncertain(guard["decision"])
            except Exception:
                pass
        result = {
            "status": "UNCERTAIN", "reason_code": "TASK45_CODEX_BRIDGE_ERROR",
            "reason_detail": "%s: %s" % (type(exc).__name__, str(exc)[:300]),
            "artifacts": [], "launch_fact": None, "outcome_fact": None,
            "evidence_ref": "task45://%s/%s" % (request.get("step_id"),
                                                request.get("attempt_id")),
        }
        return result
    finally:
        _settle_external_guard(guard, result)


def execute_step(request: dict) -> dict:
    """Run one personal-local step and return a stable, JSON-safe result dict."""
    started = time.monotonic()
    result = _blank_result(request)
    envelopes = []
    document = None
    evidence_dir = None
    registered_launch_id = None
    if str(request.get("agent") or "").strip().lower() == "codex":
        return _execute_codex(request)
    guard = _begin_external_guard(request)
    if guard and guard.get("blocked"):
        return guard["blocked"]
    try:
        validated = _validate(request)
        task = validated["task"]
        evidence_dir = _EVIDENCE_ROOT / ("%s__%s__%s" % (
            task["run_id"], task["attempt_id"],
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")))
        if _uses_verified_chain(request):
            # Real external CLI: use the TASK30-verified TASK27 Host chain.
            # The synthetic/local worker keeps the original broker path below.
            (result, envelopes, document,
             registered_launch_id) = _execute_via_verified_chain(
                request, validated, evidence_dir, result, started, guard)
            return result
        broker = PersonalLocalHostBroker(_state_root())
        worker = PersonalLocalWorker(
            broker, _state_root(), task, command=validated["command"],
            cwd=validated["cwd"], timeout_seconds=validated["timeout"],
            expected_artifacts=validated["expected"],
        )

        envelope = worker.doctor()
        envelopes.append(envelope)
        if envelope.get("status") != "SUPPORTED_TEST_ONLY":
            document = worker.snapshot()
            status, reason = _status_of(document or {"status": "BLOCKED"})
            result.update(status=status, reason_code=envelope.get("reason_code") or reason)
            return result

        envelope = worker.prepare()
        envelopes.append(envelope)
        document = worker.snapshot() or {}
        if document.get("status") != "PREPARED":
            result.update(status="BLOCKED" if document.get("status") == "BLOCKED"
                          else "REJECTED",
                          reason_code=document.get("reason_code") or "INPUT_INVALID")
            return result

        envelope = worker.start()
        envelopes.append(envelope)
        document = worker.snapshot() or {}
        if document.get("status") != "RUNNING":
            status, reason = _status_of(document)
            result.update(status=status, reason_code=reason)
            return result

        registered_launch_id = (document.get("launch") or {}).get("launch_id")
        if registered_launch_id:
            _register_active(task["run_id"], broker, registered_launch_id, worker)

        deadline = started + validated["timeout"] + 15
        cancel_after = request.get("cancel_after_seconds")
        cancel_deadline = None
        if isinstance(cancel_after, (int, float)) and not isinstance(cancel_after, bool):
            if 0 < cancel_after < validated["timeout"]:
                cancel_deadline = started + float(cancel_after)
        while True:
            envelope = worker.poll()
            envelopes.append(envelope)
            document = worker.snapshot() or {}
            if document.get("status") in {"RESULT_READY", "FAILED", "REJECTED",
                                          "CANCELLED", "TIMEOUT", "UNCERTAIN",
                                          "BLOCKED"}:
                break
            if cancel_deadline is not None and time.monotonic() >= cancel_deadline:
                envelope = worker.cancel()
                envelopes.append(envelope)
                document = worker.snapshot() or {}
                break
            if time.monotonic() >= deadline:
                # Bounded supervision: never poll forever. Turn an inconclusive
                # wait into an explicit cancellation, never into a success.
                envelope = worker.cancel()
                envelopes.append(envelope)
                document = worker.snapshot() or {}
                if document.get("status") == "RUNNING":
                    document["status"] = "UNCERTAIN"
                    document["reason_code"] = "UNKNOWN_REQUIRES_RECONCILE"
                break
            time.sleep(0.1)

        envelopes.append(worker.collect_artifacts())
        document = worker.snapshot() or document
        # Snapshot the terminal document first; cleanup only releases the
        # supervisor's file handles and never removes evidence.
        envelopes.append(worker.cleanup())
        status, reason = _status_of(document)
        launch = document.get("launch") or {}
        outcome = document.get("outcome") or {}
        stdout_sha = document.get("stdout_sha256") or outcome.get("stdout_sha256")
        stderr_sha = document.get("stderr_sha256") or outcome.get("stderr_sha256")
        stdout_path = launch.get("stdout_path")
        stderr_path = launch.get("stderr_path")
        if stdout_path and not stdout_sha and Path(stdout_path).is_file():
            stdout_sha = hashlib.sha256(Path(stdout_path).read_bytes()).hexdigest()
        if stderr_path and not stderr_sha and Path(stderr_path).is_file():
            stderr_sha = hashlib.sha256(Path(stderr_path).read_bytes()).hexdigest()
        result.update({
            "status": status, "reason_code": reason,
            "reason_detail": document.get("detail"),
            "artifacts": _public_artifacts(document),
            "stdout_sha256": stdout_sha, "stderr_sha256": stderr_sha,
            "launch_fact": launch.get("launch_fact"),
            "outcome_fact": outcome,
        })
        return result
    except Exception as exc:  # fail closed; a local error is never a success
        result.update(status="UNCERTAIN", reason_code="UNKNOWN_REQUIRES_RECONCILE",
                      reason_detail="%s: %s" % (type(exc).__name__, exc))
        return result
    finally:
        _settle_external_guard(guard, result)
        if registered_launch_id:
            _unregister_active(task["run_id"], registered_launch_id)
        if document is not None and envelopes:
            try:
                files = _write_evidence(request, result, envelopes, document,
                                        evidence_dir or (_EVIDENCE_ROOT / "incomplete"))
                evidence_records = []
                for envelope in envelopes:
                    evidence_records.append({
                        "operation": envelope.get("operation"),
                        "status": envelope.get("status"),
                        "reason_code": envelope.get("reason_code"),
                    })
                evidence_records.append({"evidence_dir": str(evidence_dir),
                                         "files": files,
                                         "elapsed_seconds": round(
                                             time.monotonic() - started, 3)})
                result["evidence"] = evidence_records
                result["operation_results"] = envelopes
                response_path = (evidence_dir or (_EVIDENCE_ROOT / "incomplete")) / "response.json"
                response_path.write_text(
                    json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True,
                               default=str), encoding="utf-8", newline="\n")
            except OSError:
                pass


__all__ = ["execute_step"]
