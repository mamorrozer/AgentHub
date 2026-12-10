"""Production bridge: one lifecycle for DeepSeek, Codex, Antigravity/Gemini, Doubao, WorkBuddy, OpenCode.

The adapter still owns its argv/parser.  This layer owns every cross-client
decision: one authorization, one quota reservation, one Host broker, one
atomic publication, one normalized evidence record, and append-only history/export.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from . import (
    authority,
    bootstrap,
    capabilities,
    delivery,
    events,
    history,
    host_broker,
    provider_discovery,
    registry,
    runtime_probe,
    sessions,
)
from .authority import AuthorityGate, GateError
from .registry import ClientUnavailable

_bootstrap = bootstrap.install()

from agenthub_workers.manifest import normalize_expected_artifacts  # noqa: E402
from agenthub_workers.storage import atomic_write_json, read_json, utc_now  # noqa: E402
from personal.workers.broker import PersonalLocalHostBroker  # noqa: E402

EVIDENCE_ENV = "L01_EVIDENCE_DIR"
TERMINAL_OK = {"RESULT_READY"}
TERMINAL_FAIL = {"FAILED", "REJECTED", "BLOCKED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}


def _sha_path(path: Path) -> str:
    if not Path(path).is_file():
        return ""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project(request) -> Path:
    value = request.get("project")
    if not value:
        raise GateError("PROJECT_REQUIRED", "request.project is required")
    path = Path(str(value)).resolve()
    if not path.is_dir():
        raise GateError("PROJECT_REQUIRED", "project directory does not exist")
    return path


def _worker_config(project: Path, key: str) -> dict:
    path = project / ".agenthub_personal" / "workers" / ("%s.json" % key)
    document = read_json(path)
    if not isinstance(document, dict):
        raise GateError("CLIENT_NOT_CONFIGURED",
                        "missing %s (owner-written worker profile)" % path)
    document = dict(document)
    document.setdefault("enabled", True)
    document.setdefault("project", str(project))
    document.setdefault("project_id", project.name)
    document.setdefault("state_root", str(project / ".agenthub_personal" / "state" / "workers"))
    return document


def _runtime(config: dict, key: str, *, test_only: bool) -> dict:
    executable = str(config.get("executable") or "")
    if test_only:
        verified = bool(config.get("test_runtime_verified", True))
    else:
        # Runtime presence is a no-model discovery fact, not execution proof.
        verified = runtime_probe.valid(
            key, executable, expected_sha256=config.get("executable_sha256")
        ) if executable else False
    return authority.runtime_fact(
        executable, test_only=test_only, verified=verified,
        models=[str(config.get("model") or "")])


def _adapter(key: str, config: dict, broker, state_root, gate: AuthorityGate | None = None):
    cls = registry.create_adapter(key, config, broker, state_root)
    if key == "deepseek" and gate is not None:
        cls._authority = authority.AdapterAuthority(gate)
    authority.assert_local_ledger_test_only(cls)
    return cls


def _envelope_status(value) -> str:
    return str((value or {}).get("status") or (value or {}).get("state") or "").upper()


def _run_root(adapter, task) -> Path:
    return Path(adapter._run_root(task))


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _evidence_dir(project: Path, task: dict) -> Path:
    root = os.environ.get(EVIDENCE_ENV)
    base = Path(root) if root else project / ".agenthub_personal" / "l01" / "evidence"
    return base / str(task.get("run_id") or "run") / str(task.get("attempt_id") or "attempt")


def _resolve_broker(project: Path, *, test_only: bool, broker=None):
    if test_only:
        if broker is not None:
            return broker, {"ready": False, "test_only": True, "code": "TEST_ONLY_BROKER", "proof": None}
        broker_root = project / ".agenthub_personal" / "state" / "broker"
        return PersonalLocalHostBroker(broker_root), {
            "ready": False,
            "test_only": True,
            "code": "TEST_ONLY_BROKER",
            "proof": None,
        }
    # Production execution NEVER falls back to PersonalLocalHostBroker.
    report = host_broker.verify_production_broker_ready(broker)
    if not report.get("ready"):
        return None, report
    return broker, report


def _verify_n02_approval_if_present(task: dict) -> None:
    ledger_path = task.get("n02_ledger")
    n02_task_id = task.get("n02_task_id")
    if not ledger_path and not n02_task_id:
        return
    if not ledger_path or not n02_task_id:
        raise GateError("N02_APPROVAL_INVALID", "both n02_ledger and n02_task_id are required")
    db_file = Path(str(ledger_path)).resolve()
    if not db_file.is_file():
        raise GateError("N02_APPROVAL_REQUIRED", f"N02 ledger does not exist: {db_file}")
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT task_id, state, approval_digest, approval_expires_at FROM tasks WHERE task_id = ?",
            (str(n02_task_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise GateError("N02_APPROVAL_REQUIRED", f"N02 task {n02_task_id!r} not found in ledger")
    if str(row["state"] or "").upper() != "APPROVED" or not row["approval_digest"]:
        raise GateError("N02_APPROVAL_REQUIRED", f"N02 task {n02_task_id!r} is not APPROVED (state={row['state']!r})")
    expires = row["approval_expires_at"]
    if expires:
        try:
            exp_dt = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt <= datetime.now(timezone.utc):
                raise GateError("N02_APPROVAL_EXPIRED", f"N02 approval expired at {expires}")
        except ValueError as exc:
            raise GateError("N02_APPROVAL_INVALID", f"invalid approval_expires_at: {exc}") from exc


def _resolve_reported_model(normalized: dict | None, state_document: dict | None) -> str:
    rep = (normalized or {}).get("reported_model")
    if not rep and isinstance(state_document, dict):
        rep = ((state_document.get("client_report") or {}).get("reported_model"))
    text = str(rep or "").strip()
    return text if text and text.upper() != "UNKNOWN" else "UNKNOWN"


def _public_result(task: dict, *, status: str, reason: str, detail: str = "",
                   artifacts=None, gate_result=None, normalized=None,
                   publish=None, verify=None, session_id=None,
                   launch=None, transport: str = "unknown",
                   requested_model: str | None = None,
                   reported_model: str | None = None,
                   host_broker_proof: dict | None = None,
                   test_only: bool = True) -> dict:
    published = {item["path"]: item for item in (publish or {}).get("published") or []}
    artifact_records = []
    for item in (publish or {}).get("artifacts") or []:
        if item.get("verified"):
            artifact_records.append({
                "path": item["path"], "sha256": item.get("sha256"),
                "bytes": item.get("bytes"),
            })
    if not artifact_records:
        for item in (artifacts or []):
            rel = item.get("path") if isinstance(item, dict) else str(item)
            record = published.get(rel) or {}
            artifact_records.append({
                "path": rel, "sha256": record.get("sha256"),
                "bytes": record.get("bytes"),
            })
    req_model = str(requested_model or task.get("model") or "UNKNOWN")
    rep_model = str(reported_model or "UNKNOWN")
    model_source = "reported" if rep_model != "UNKNOWN" else "unreported"
    model_match = (rep_model == req_model) if rep_model != "UNKNOWN" else None
    return {
        "schema": "agenthub.worker-result/1",
        "task_id": task.get("task_id"),
        "plan_id": task.get("plan_id"),
        "step_id": task.get("step_id"),
        "run_id": task.get("run_id"),
        "attempt_id": task.get("attempt_id"),
        "client_id": task.get("client_id"),
        "status": status,
        "reason_code": reason,
        "detail": detail,
        "requested_model": req_model,
        "reported_model": rep_model,
        "model_source": model_source,
        "model_match": model_match,
        "artifacts": artifact_records,
        "artifact_records": (publish or {}).get("artifacts") or [],
        "session_id": session_id,
        "transport": transport,
        "usage": (normalized or {}).get("usage"),
        "events": (normalized or {}).get("events") or [],
        "launch": launch,
        "launch_started": _envelope_status(launch) in {"STARTED", "RUNNING"},
        "quota_reservation_id": (gate_result or {}).get("reservation_id"),
        "authorization": gate_result,
        "host_broker_proof": host_broker_proof,
        "publish": publish,
        "verify": verify,
        "result_at": utc_now(),
        "test_only": bool(test_only),
        "real_model_request": False,
        "execution_verified": False,
        "execution_verified_scope": "OFFLINE_FAKE_ONLY" if test_only else "REAL_WORKER_PENDING_ACCEPTANCE",
    }


def _settle_status(status: str) -> bool:
    return status in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT"}


def _project_inputs(project: Path, inputs) -> list:
    """Resolve project-relative input paths before an adapter stages them."""
    resolved = []
    for item in inputs:
        if isinstance(item, str):
            path, extra = item, {}
        elif isinstance(item, dict):
            path = str(item.get("path") or "")
            extra = dict(item)
        else:
            resolved.append(item)
            continue
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = project / candidate
        if candidate.is_dir() or not candidate.is_file():
            raise GateError("INPUT_INVALID",
                            "input is missing or not a regular file: %s" % path)
        extra["path"] = str(candidate.resolve())
        resolved.append(extra if isinstance(item, dict) else extra["path"])
    return resolved


def _prepare_config_and_adapter(request: dict, *, broker=None, require_gate: bool = True):
    task = dict(request)
    task.setdefault("inputs", [])
    key = registry.canonical(str(task.get("client_id") or task.get("agent") or ""))
    spec = registry.spec(key)
    task["client_id"] = spec.client_id
    project = _project(task)
    task["inputs"] = _project_inputs(project, task.get("inputs") or [])
    config = _worker_config(project, key)
    test_only = bool(config.get("test_only", False))
    model = str(task.get("model") or config.get("model") or "")
    effort = task.get("reasoning_effort") or task.get("effort") or config.get("reasoning_effort") \
        or config.get("effort")
    expected = normalize_expected_artifacts(task.get("expected_artifacts") or [])
    task["expected_artifacts"] = expected
    task["model"] = model
    task["reasoning_effort"] = effort
    task["effort"] = effort
    config["project"] = str(project)
    config["test_only"] = test_only
    config["real_mode"] = not test_only
    config["model"] = model
    if effort:
        config["reasoning_effort"] = effort
        config["effort"] = effort
    if key == "codex":
        config.setdefault("session_store", str(
            project / ".agenthub_personal" / "state" / "codex_sessions.sqlite3"))
        config.setdefault("session_key", str(task.get("task_id")))
    if key == "deepseek":
        from k01.config import normalize_config
        config = normalize_config(config)
    if key in {"doubao", "workbuddy", "opencode"}:
        config.setdefault("env_extra", {})
        config.setdefault("effort", effort)
        config.setdefault("output_format", "json")

    broker_obj, broker_report = _resolve_broker(project, test_only=test_only, broker=broker)
    if broker_obj is None:
        return task, key, spec, project, config, test_only, None, broker_report, None
    state_root = Path(config.get("state_root") or (
        project / ".agenthub_personal" / "state" / "workers"))
    state_root.mkdir(parents=True, exist_ok=True)
    gate = None
    if require_gate:
        runtime = _runtime(config, key, test_only=test_only)
        role = str(task.get("role") or "execute")
        origin = str(task.get("origin") or "controller")
        gate = AuthorityGate(task, client=spec.client_id, role=role, model=model,
                             reasoning_effort=effort, origin=origin, runtime=runtime,
                             test_only=test_only)
    adapter = _adapter(key, config, broker_obj, state_root, gate)
    return task, key, spec, project, config, test_only, broker_obj, broker_report, (adapter, gate)


def doctor(project: str | Path, client_id: str, *, broker=None) -> dict:
    """Run read-only discovery + Host Broker + adapter doctor without model requests."""
    project_dir = Path(project).resolve()
    key = registry.canonical(client_id)
    spec = registry.spec(key)
    config = _worker_config(project_dir, key)
    test_only = bool(config.get("test_only", False))
    config["project"] = str(project_dir)
    config["test_only"] = test_only
    config["real_mode"] = not test_only
    broker_obj, broker_report = _resolve_broker(project_dir, test_only=test_only, broker=broker)

    discovery_report = None
    if key == "antigravity":
        discovery_report = provider_discovery.discover_antigravity_cli(
            executable=config.get("executable"),
            expected_sha256=config.get("executable_sha256"),
            expected_version=config.get("client_version"),
            require_pin=not test_only,
            run_probes=False,
        )
    elif key == "codex":
        discovery_report = provider_discovery.discover_codex_cli(
            executable=config.get("executable"),
            expected_sha256=config.get("executable_sha256"),
            expected_version=config.get("client_version"),
            require_pin=not test_only,
            run_probes=False,
        )

    if broker_obj is None:
        return {
            "schema": "agenthub.l01.doctor/1",
            "status": "BLOCKED",
            "reason_code": broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            "detail": broker_report.get("detail") or "production Host Broker is not READY",
            "client_id": spec.client_id,
            "test_only": test_only,
            "host_broker": broker_report,
            "discovery": discovery_report,
            "adapter": None,
        }

    state_root = Path(config.get("state_root") or (
        project_dir / ".agenthub_personal" / "state" / "workers"))
    state_root.mkdir(parents=True, exist_ok=True)
    adapter = _adapter(key, config, broker_obj, state_root, None)
    adapter_doc = adapter.doctor()
    return {
        "schema": "agenthub.l01.doctor/1",
        "status": adapter_doc.get("status"),
        "reason_code": adapter_doc.get("reason_code"),
        "detail": adapter_doc.get("reason_detail"),
        "client_id": spec.client_id,
        "test_only": test_only,
        "host_broker": broker_report,
        "discovery": discovery_report,
        "adapter": adapter_doc,
    }


def prepare_step(request: dict, *, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.prepare(task)


def start_step(request: dict, *, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.start(task)


def poll_step(request: dict, *, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.poll(task)


def cancel_step(request: dict, *, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.cancel(task)


def reconcile_step(request: dict, *, actor: str, note: str, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.reconcile(task, actor=actor, note=note)


def cleanup_step(request: dict, *, broker=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False
    )
    if broker_obj is None or pair is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "",
            host_broker_proof=broker_report,
            test_only=test_only,
        )
    adapter, _ = pair
    return adapter.cleanup(task)


def execute_step(request: dict, *, broker=None, auto_cleanup: bool = False) -> dict:
    """Execute one full L01 worker step through authorization, Host Broker, and delivery."""
    task = dict(request)
    task.setdefault("inputs", [])
    key = registry.canonical(str(task.get("client_id") or task.get("agent") or ""))
    spec = registry.spec(key)
    task["client_id"] = spec.client_id
    project = _project(task)
    task["inputs"] = _project_inputs(project, task.get("inputs") or [])
    config = _worker_config(project, key)
    test_only = bool(config.get("test_only", False))
    model = str(task.get("model") or config.get("model") or "")
    effort = task.get("reasoning_effort") or task.get("effort") or config.get("reasoning_effort") \
        or config.get("effort")
    role = str(task.get("role") or "execute")
    origin = str(task.get("origin") or "controller")
    expected = normalize_expected_artifacts(task.get("expected_artifacts") or [])
    task["expected_artifacts"] = expected
    task["model"] = model
    task["reasoning_effort"] = effort
    task["effort"] = effort

    if not model:
        return _public_result(
            task, status="BLOCKED", reason="MODEL_REQUIRED",
            detail="an explicit model id is required",
            requested_model="UNKNOWN", test_only=test_only,
        )

    if not test_only and key in {"workbuddy", "opencode"}:
        cap = (capabilities.load().get("clients") or {}).get(key) or {}
        return _public_result(
            task, status="BLOCKED",
            reason=str((cap.get("blockers") or ["CLIENT_NOT_AVAILABLE"])[0]),
            detail="K03 client is not an automatic dispatch candidate",
            requested_model=model, test_only=test_only,
        )
    if not test_only and expected and key == "doubao":
        return _public_result(
            task, status="BLOCKED", reason="FILE_WRITE_NOT_REAL_VERIFIED",
            detail="K03 AUTO is a transport candidate, not verified artifact execution",
            requested_model=model, test_only=test_only,
        )

    broker_obj, broker_report = _resolve_broker(project, test_only=test_only, broker=broker)
    if broker_obj is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "production Host Broker has not provided a READY proof",
            requested_model=model, host_broker_proof=broker_report, test_only=test_only,
        )

    if not test_only:
        if config.get("real_preflight_approved") is not True:
            return _public_result(
                task, status="BLOCKED", reason="PREFLIGHT_NOT_APPROVED",
                detail="real_preflight_approved must be explicitly enabled by owner config",
                requested_model=model, host_broker_proof=broker_report.get("proof"),
                test_only=test_only,
            )
        try:
            _verify_n02_approval_if_present(task)
        except GateError as exc:
            return _public_result(
                task, status="BLOCKED", reason=exc.code, detail=exc.detail,
                requested_model=model, host_broker_proof=broker_report.get("proof"),
                test_only=test_only,
            )

    runtime = _runtime(config, key, test_only=test_only)
    gate = AuthorityGate(task, client=spec.client_id, role=role, model=model,
                         reasoning_effort=effort, origin=origin, runtime=runtime,
                         test_only=test_only)
    try:
        gate_result = gate.reserve(transport=config.get("preferred_transport") or spec.transport)
    except GateError as exc:
        return _public_result(
            task, status="BLOCKED", reason=exc.code, detail=exc.detail,
            requested_model=model, host_broker_proof=broker_report.get("proof"),
            test_only=test_only,
        )
    if not gate_result.get("allowed"):
        return _public_result(
            task, status="BLOCKED",
            reason=gate_result.get("code") or "AUTHORIZATION_DENIED",
            detail=gate_result.get("reason") or "policy denied",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
    if not gate_result.get("send_permitted") and not gate_result.get("idempotent"):
        return _public_result(
            task, status="REJECTED", reason="DUPLICATE_SEND_REFUSED",
            detail="this attempt already holds a sent reservation",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
    if gate_result.get("idempotent") and not gate_result.get("send_permitted"):
        return _public_result(
            task, status="REJECTED", reason="DUPLICATE_SEND_REFUSED",
            detail="the reservation was already sent by another transport",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )

    before = delivery.snapshot(project, expected)
    state_root = Path(config.get("state_root") or (
        project / ".agenthub_personal" / "state" / "workers"))
    state_root.mkdir(parents=True, exist_ok=True)
    config["project"] = str(project)
    config["test_only"] = test_only
    config["real_mode"] = not test_only
    config["model"] = model
    if effort:
        config["reasoning_effort"] = effort
        config["effort"] = effort
    if key == "codex":
        config.setdefault("session_store", str(
            project / ".agenthub_personal" / "state" / "codex_sessions.sqlite3"))
        config.setdefault("session_key", str(task.get("task_id")))
    if key == "deepseek":
        from k01.config import normalize_config
        config = normalize_config(config)
    if key in {"doubao", "workbuddy", "opencode"}:
        config.setdefault("env_extra", {})
        config.setdefault("effort", effort)
        config.setdefault("output_format", "json")

    try:
        adapter = _adapter(key, config, broker_obj, state_root, gate)
    except (ClientUnavailable, GateError) as exc:
        gate.settle(status="BLOCKED", launched=False, evidence="adapter unavailable")
        return _public_result(
            task, status="BLOCKED",
            reason=getattr(exc, "code", "ADAPTER_UNAVAILABLE"),
            detail=getattr(exc, "detail", str(exc)),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
    except Exception as exc:  # noqa: BLE001 - adapter construction is a closed gate
        gate.settle(status="BLOCKED", launched=False, evidence="adapter construction failed")
        return _public_result(
            task, status="BLOCKED", reason="ADAPTER_CONSTRUCTION_FAILED",
            detail="%s: %s" % (type(exc).__name__, str(exc)[:240]),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )

    prepared = adapter.prepare(task)
    if _envelope_status(prepared) != "PREPARED":
        gate.settle(status=_envelope_status(prepared) or "BLOCKED", launched=False,
                    evidence="prepare refused")
        return _public_result(
            task, status="BLOCKED",
            reason=(prepared or {}).get("reason_code") or "PREPARE_FAILED",
            detail=(prepared or {}).get("reason_detail") or "",
            gate_result=gate_result, launch=prepared, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )

    sent = gate.mark_sent(transport=config.get("preferred_transport") or spec.transport)
    if not sent.get("ok"):
        gate.settle(status="BLOCKED", launched=False, evidence="duplicate send refused")
        return _public_result(
            task, status="REJECTED", reason="DUPLICATE_SEND_REFUSED",
            detail="transport switch cannot send a second process",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
    begin = gate.begin_launch()
    if not begin.get("ok"):
        gate.settle(status="BLOCKED", launched=False, evidence="begin_launch refused")
        return _public_result(
            task, status="BLOCKED", reason="BUDGET_LIFECYCLE_REFUSED",
            detail=str(begin.get("code") or "begin_launch"),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
    started = adapter.start(task)
    launched = _envelope_status(started) in {"STARTED", "RUNNING"}
    if launched:
        gate.confirm_started()
    if not launched:
        gate.settle(status="UNCERTAIN", launched=False, evidence="start refused")
        return _public_result(
            task, status="FAILED",
            reason=(started or {}).get("reason_code") or "START_FAILED",
            detail=(started or {}).get("reason_detail") or "",
            gate_result=gate_result, launch=started, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )

    timeout = float(config.get("timeout_seconds") or 300)
    deadline = time.monotonic() + timeout
    polled = started
    timed_out = False
    while True:
        status = _envelope_status(polled)
        if status in TERMINAL_OK or status in TERMINAL_FAIL:
            break
        if time.monotonic() >= deadline:
            timed_out = True
            try:
                cancelled = adapter.cancel(task)
            except Exception as exc:  # noqa: BLE001
                cancelled = {"status": "UNCERTAIN", "reason_detail": str(exc)}
            polled = cancelled
            break
        time.sleep(0.15)
        try:
            polled = adapter.poll(task)
        except Exception as exc:  # noqa: BLE001 - broker/transport uncertainty
            polled = {"status": "UNCERTAIN", "reason_code": "POLL_FAILED",
                      "reason_detail": str(exc)[:200]}

    status = _envelope_status(polled)
    if timed_out:
        status = "TIMEOUT"
    if status == "UNCERTAIN":
        try:
            reconciled = adapter.reconcile(
                task,
                actor="l01.bridge",
                note="post-poll uncertain reconciliation",
            )
            reconciled_status = _envelope_status(reconciled)
            if reconciled_status in TERMINAL_OK | TERMINAL_FAIL:
                polled = reconciled
                status = reconciled_status
        except Exception:  # noqa: BLE001 - keep UNCERTAIN
            pass
    if status not in TERMINAL_OK | TERMINAL_FAIL:
        status = "UNCERTAIN"
    reason = "TIMEOUT" if timed_out else ((polled or {}).get("reason_code") or status)
    run_root = _run_root(adapter, task)
    state_document = {}
    try:
        state_document = adapter._state_for(task).get()
    except Exception:  # noqa: BLE001 - diagnostics only
        state_document = {}
    stdout_path = state_document.get("stdout_path") or (run_root / "stdout.log")
    stderr_path = state_document.get("stderr_path") or (run_root / "stderr.log")
    normalized = events.normalize(spec.client_id, _read(stdout_path), _read(stderr_path))
    session_id = normalized.get("session_id") or state_document.get("session_id")
    reported_model = _resolve_reported_model(normalized, state_document)

    publish = None
    verify = None
    if status in TERMINAL_OK:
        try:
            collected = adapter.collect_artifacts(task)
        except Exception as exc:  # noqa: BLE001
            collected = {"status": "REJECTED", "reason_code": "COLLECT_FAILED",
                         "reason_detail": str(exc)[:200]}
        if _envelope_status(collected) in TERMINAL_OK:
            publish = delivery.publish(project, run_root, expected, before=before)
            verify = delivery.verify_project(project, expected)
            if not publish.get("ok") or not verify.get("ok"):
                status = "REJECTED"
                reason = publish.get("reason_code") or verify.get("reason_code") or "ARTIFACT_REJECTED"
        else:
            status = "REJECTED"
            reason = collected.get("reason_code") or "ARTIFACT_REJECTED"
    elif status == "TIMEOUT":
        reason = "TIMEOUT"

    usage = normalized.get("usage") or {}
    settle = gate.settle(status=status, launched=True, usage=usage,
                         session_id=session_id, observed_model=reported_model,
                         evidence="l01 bridge terminal")
    if session_id:
        sessions.record(project, client=spec.client_id, session_id=str(session_id),
                        task=task, status="ACTIVE" if status in TERMINAL_OK else status,
                        transport=config.get("preferred_transport") or spec.transport,
                        model=model,
                        reported_model=reported_model,
                        native_store=(config.get("session_store") if key == "codex" else None),
                        evidence={"run_id": task.get("run_id")})

    result = _public_result(
        task, status=status, reason=reason,
        detail=(polled or {}).get("reason_detail") or "",
        artifacts=[item["path"] for item in expected],
        gate_result=gate_result, normalized=normalized, publish=publish, verify=verify,
        session_id=session_id, launch=started,
        transport=config.get("preferred_transport") or spec.transport,
        requested_model=model,
        reported_model=reported_model,
        host_broker_proof=broker_report.get("proof"),
        test_only=test_only,
    )
    result["quota_settlement"] = settle
    result["events_written"] = str(events.write_events(
        run_root / "events.unified.jsonl", normalized))
    result["usage_written"] = str(run_root / "usage.unified.json")
    atomic_write_json(run_root / "usage.unified.json", usage)
    result["execution_verified"] = False
    result["real_model_request"] = bool(not test_only)
    result["execution_verified_scope"] = "REAL_WORKER_PENDING_ACCEPTANCE" if not test_only \
        else "OFFLINE_FAKE_ONLY"
    result["evidence_dir"] = str(_evidence_dir(project, task))

    if auto_cleanup and status in TERMINAL_OK | TERMINAL_FAIL:
        try:
            result["cleanup"] = adapter.cleanup(task)
        except Exception as exc:  # noqa: BLE001
            result["cleanup"] = {"status": "UNCERTAIN", "reason_detail": str(exc)[:200]}

    hist_path = history.append_history(project, result)
    exp_doc = history.export_task(project, str(task.get("task_id") or ""))
    result["history_path"] = str(hist_path)
    result["export_path"] = str(exp_doc.get("export_path") or "")
    result["export_sha256"] = exp_doc.get("export_sha256")

    atomic_write_json(run_root / "l01_result.json", result)
    atomic_write_json(_evidence_dir(project, task) / "result.json", result)
    return result
