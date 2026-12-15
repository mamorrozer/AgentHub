"""Production bridge: one lifecycle for DeepSeek, Codex, Antigravity/Gemini, Doubao, WorkBuddy, OpenCode.

The adapter still owns its argv/parser.  This layer owns every cross-client
decision: one authorization, one quota reservation, one Host broker, one
atomic publication, one normalized evidence record, and append-only history/export.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import secrets
import sys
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
from agenthub_workers.security_tier import ExecutionTier, parse_execution_tier  # noqa: E402
from agenthub_workers.storage import atomic_write_json, read_json, utc_now  # noqa: E402
from personal.workers.broker import PersonalLocalHostBroker  # noqa: E402

EVIDENCE_ENV = "L01_EVIDENCE_DIR"
TERMINAL_OK = {"RESULT_READY"}
TERMINAL_FAIL = {"FAILED", "REJECTED", "BLOCKED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}
_LOCAL_OWNER_BROKERS: dict[str, object] = {}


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
        provider_id = "antigravity-cli" if key == "antigravity" else key
        try:
            from agenthub_workers import trust_policy
            matched, escape_code = trust_policy.match_trust_root(project, provider=provider_id)
        except Exception:
            matched, escape_code = None, None
        if escape_code or matched is None:
            raise GateError("CLIENT_NOT_CONFIGURED",
                            "missing %s (owner-written worker profile)" % path)
        document = {
            "schema": "agenthub.worker-profile/1",
            "enabled": True,
            "test_only": False,
            "execution_tier": ExecutionTier.LOCAL_TRUSTED_OWNER.value,
            "real_mode": True,
            "real_preflight_approved": True,
            "timeout_seconds": 180,
            "retry_policy": "FORBIDDEN",
            "inherited_from_trust_root": matched.get("root_id"),
        }
        if key == "antigravity":
            document.update({
                "mode": "accept-edits",
                "output_format": "stream-json",
                "allow_file_tools": True,
            })
    document = dict(document)
    document.setdefault("enabled", True)
    document.setdefault("project", str(project))
    document.setdefault("project_id", project.name)
    document.setdefault("state_root", str(project / ".agenthub_personal" / "state" / "workers"))
    if key in {"antigravity", "codex"}:
        from agenthub_workers.provider_config import get_provider_override
        provider_id = "antigravity-cli" if key == "antigravity" else "codex"
        override = get_provider_override(provider_id)
        # Executable identity and version are owner-pinned in the data root;
        # no auth status, token file, or CLI login profile is read here.
        for name in ("executable", "executable_sha256", "client_version"):
            value = override.get(name)
            if isinstance(value, str) and value.strip():
                document[name] = value.strip()
        if key == "codex" and isinstance(override.get("auth_mode"), str):
            document["auth_mode"] = override["auth_mode"]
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
    fact = authority.runtime_fact(
        executable, test_only=test_only, verified=verified,
        models=[str(config.get("model") or "")])
    return _test_runtime_auth(fact, config)


def _test_runtime_auth(fact: dict, config: dict) -> dict:
    """Attach an explicitly synthetic auth fact for TEST_ONLY workers.

    Real routes must obtain auth from provider discovery; this hook is ignored
    unless the worker profile is already test_only and declares the fact.
    """
    if config.get("test_only") is not True:
        return fact
    auth = config.get("test_auth")
    if not isinstance(auth, dict):
        return fact
    status = str(auth.get("status") or "").strip().lower()
    if status not in {"ready", "authenticated", "logged_in", "ok"}:
        return fact
    fact["auth_status"] = "ready"
    fact["auth"] = {
        "status": "ready",
        "subscription_status": str(auth.get("subscription_status") or "available"),
        "billing_source": str(auth.get("billing_source") or "synthetic-test"),
    }
    return fact


def _adapter(key: str, config: dict, broker, state_root, gate: AuthorityGate | None = None):
    cls = registry.create_adapter(key, config, broker, state_root)
    if key == "deepseek" and gate is not None:
        cls._authority = authority.AdapterAuthority(gate)
    authority.assert_local_ledger_test_only(cls)
    return cls


def _envelope_status(value) -> str:
    return str((value or {}).get("status") or (value or {}).get("state") or "").upper()


def _start_outcome(value) -> str:
    """Read the adapter's explicit statement about process creation.

    Only an adapter-produced marker counts.  A missing marker is UNKNOWN, not
    NOT_STARTED: a lost start receipt cannot prove that no process exists.
    """
    if not isinstance(value, dict):
        return "UNKNOWN"
    data = value.get("data") if isinstance(value.get("data"), dict) else {}
    marker = str(data.get("start_outcome") or "").strip().upper()
    if marker in {"NOT_STARTED", "STARTED", "STARTED_UNVERIFIED", "UNKNOWN"}:
        return marker
    return "UNKNOWN"


def _start_evidence(value, outcome: str) -> str:
    envelope = value if isinstance(value, dict) else {}
    return "start_outcome=%s;status=%s;reason=%s" % (
        outcome, _envelope_status(envelope) or "UNKNOWN",
        str(envelope.get("reason_code") or "UNKNOWN"))


def _has_launch_evidence(value) -> bool:
    if not isinstance(value, dict):
        return False
    data = value.get("data") if isinstance(value.get("data"), dict) else {}
    launch = data.get("launch")
    if isinstance(launch, dict) and launch:
        return True
    if value.get("launch_id") or data.get("launch_id"):
        return True
    if data.get("host_fact_verified") is True:
        return True
    return False


def _explicit_start_refusal(value, outcome: str, status: str) -> bool:
    """Positive non-start evidence from the adapter's synchronous start result.

    A marked NOT_STARTED is authoritative.  Legacy adapters that predate the
    marker can still refuse synchronously with BLOCKED/REJECTED (validation,
    broker admission, TTY, missing executable) or the base adapter's
    ``FAILED/PROCESS_NOT_STARTED``.  Those are explicit adapter statements.  A
    bare missing STARTED audit is never used here.
    """
    if status in {"STARTED", "RUNNING"} or _has_launch_evidence(value):
        return False
    if outcome == "NOT_STARTED":
        return True
    if outcome in {"STARTED", "STARTED_UNVERIFIED"}:
        return False
    data = value.get("data") if isinstance(value, dict) else None
    if isinstance(data, dict) and "start_outcome" in data:
        return False  # Explicit UNKNOWN or invalid marker is never a legacy refusal.
    if status in {"BLOCKED", "REJECTED", "MANUAL_REQUIRED"}:
        return True
    if status == "FAILED" and str((value or {}).get("reason_code") or "").upper() == "PROCESS_NOT_STARTED":
        return True
    return False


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


def _resolve_broker(project: Path, *, tier: ExecutionTier, broker=None,
                    trust_catalogue=None, deployment=None, security_policy=None,
                    expected_scope=None, trust_context=None):
    if tier is ExecutionTier.TEST_ONLY:
        if broker is not None:
            return broker, {"ready": False, "test_only": True, "code": "TEST_ONLY_BROKER", "proof": None}
        broker_root = project / ".agenthub_personal" / "state" / "broker"
        return PersonalLocalHostBroker(broker_root), {
            "ready": False,
            "test_only": True,
            "code": "TEST_ONLY_BROKER",
            "proof": None,
        }
    if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
        if not isinstance(trust_context, dict) or trust_context.get("ok") is not True:
            return None, trust_context or {
                "ready": False, "ok": False, "code": "HOST_TRUST_NOT_PROVISIONED",
                "detail": "verified LOCAL_TRUSTED_OWNER Host Trust is required",
            }
        if broker is None:
            _repo_root = Path(__file__).resolve().parents[2]
            ci_src = _repo_root / "adapters" / "client_integration" / "src"
            if not ci_src.is_dir():
                ci_src = _repo_root / "client_integration" / "src"
            if str(ci_src) not in sys.path:
                sys.path.insert(0, str(ci_src))
            from client_integration.broker_bridge import Task27HostBrokerBridge
            state_root = project / ".agenthub_personal" / "state" / "workers"
            # Share durable replay state across attempts for this project/profile.
            broker_root = project / ".agenthub_personal" / "state" / "broker" / "local_owner"
            cache_key = str(broker_root.resolve())
            broker = _LOCAL_OWNER_BROKERS.get(cache_key)
            if broker is None:
                broker = Task27HostBrokerBridge(
                    root=broker_root,
                    state_root=state_root,
                    trust_context=trust_context,
                    backend_name=trust_context.get("backend_id"),
                )
                _LOCAL_OWNER_BROKERS[cache_key] = broker
        doctor = broker.doctor() if callable(getattr(broker, "doctor", None)) else {}
        report = {
            "ready": bool(
                doctor.get("status") == "READY"
                and doctor.get("trust_profile") == ExecutionTier.LOCAL_TRUSTED_OWNER.value
                and doctor.get("execution_mode") == ExecutionTier.LOCAL_TRUSTED_OWNER.value
                and doctor.get("host_fact_verification") == "VERIFIED"
                and doctor.get("test_only") is False
                and str(doctor.get("isolation_claim") or "").endswith("_NOT_A_SANDBOX")
            ),
            "code": "OK" if doctor.get("status") == "READY" else "LOCAL_OWNER_TRUST_NOT_READY",
            "trust_profile": doctor.get("trust_profile"),
            "execution_mode": ExecutionTier.LOCAL_TRUSTED_OWNER.value,
            "isolation_claim": doctor.get("isolation_claim"),
            "production_eligible": False,
            "host_fact_verification": doctor.get("host_fact_verification"),
            "proof": None,
        }
        if not report["ready"]:
            return None, report
        return broker, report
    # Production execution requires caller-pinned catalogue + deployment and a
    # fresh challenge. It never falls back to LOCAL_TRUSTED_OWNER.
    report = host_broker.verify_production_broker_ready(
        broker,
        trust_catalogue=trust_catalogue,
        deployment=deployment,
        security_policy=security_policy,
        expected_scope=expected_scope,
        expected_nonce=secrets.token_urlsafe(32),
    )
    if not report.get("ready"):
        return None, report
    return broker, report


def _execution_tier(task: dict, config: dict) -> ExecutionTier:
    configured = config.get("execution_tier")
    requested = task.get("execution_tier")
    if bool(config.get("test_only", False)):
        if requested not in (None, ExecutionTier.TEST_ONLY.value):
            raise GateError("EXECUTION_TIER_MISMATCH", "TEST_ONLY profile cannot request a higher tier")
        return ExecutionTier.TEST_ONLY
    if requested is None or configured is None or requested != configured:
        raise GateError("EXECUTION_TIER_REQUIRED",
                        "request and provider profile must explicitly select the same execution_tier")
    try:
        tier = parse_execution_tier(requested)
    except ValueError as exc:
        raise GateError("EXECUTION_TIER_INVALID", str(exc)) from exc
    if tier is ExecutionTier.TEST_ONLY:
        raise GateError("EXECUTION_TIER_MISMATCH", "real provider profile cannot claim TEST_ONLY")
    return tier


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
                   test_only: bool = True,
                   stderr_tail: str = "") -> dict:
    artifact_records = []
    for item in (publish or {}).get("artifacts") or []:
        if item.get("verified"):
            artifact_records.append({
                "path": item["path"], "sha256": item.get("sha256"),
                "bytes": item.get("bytes"),
            })
    # Declared-but-uncollected paths (``artifacts``) are expectation input, not
    # evidence.  A failed run reports an empty artifacts list plus an explicit
    # state so a downstream agent cannot mistake a path echo for a product.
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
        "artifacts_state": "VERIFIED" if artifact_records else "NOT_COLLECTED",
        "artifact_records": (publish or {}).get("artifacts") or [],
        "session_id": session_id,
        "transport": transport,
        "usage": (normalized or {}).get("usage"),
        "events": (normalized or {}).get("events") or [],
        "stderr_tail": str(stderr_tail or ""),
        "launch": launch,
        "launch_started": _envelope_status(launch) in {"STARTED", "RUNNING"},
        "launch_verified": bool(
            (((launch or {}).get("data") or {}).get("launch") or {}).get("host_fact_verified")),
        "start_outcome": (_start_outcome(launch) if isinstance(launch, dict) else None),
        "quota_reservation_id": (gate_result or {}).get("reservation_id"),
        "authorization": gate_result,
        "host_broker_proof": host_broker_proof,
        "publish": publish,
        "verify": verify,
        "result_at": utc_now(),
        "test_only": bool(test_only),
        "execution_tier": task.get("execution_tier") or (
            ExecutionTier.TEST_ONLY.value if test_only else "UNSPECIFIED"),
        "production_eligible": False,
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
            if isinstance(item, dict) and path.strip():
                extra.setdefault("source_relpath", path.strip().replace("\\", "/"))
            candidate = project / candidate
        if candidate.is_dir() or not candidate.is_file():
            raise GateError("INPUT_INVALID",
                            "input is missing or not a regular file: %s" % path)
        extra["path"] = str(candidate.resolve())
        resolved.append(extra if isinstance(item, dict) else extra["path"])
    return resolved


def _prepare_config_and_adapter(request: dict, *, broker=None, require_gate: bool = True,
                                trust_catalogue=None, deployment=None,
                                security_policy=None, expected_scope=None):
    task = dict(request)
    task.setdefault("inputs", [])
    key = registry.canonical(str(task.get("client_id") or task.get("agent") or ""))
    spec = registry.spec(key)
    task["client_id"] = spec.client_id
    project = _project(task)
    task["inputs"] = _project_inputs(project, task.get("inputs") or [])
    config = _worker_config(project, key)
    test_only = bool(config.get("test_only", False))
    try:
        tier = _execution_tier(task, config)
    except GateError as exc:
        return task, key, spec, project, config, test_only, None, {
            "ready": False, "code": exc.code, "detail": exc.detail,
        }, None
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
    config["execution_tier"] = tier.value
    config["real_mode"] = tier is not ExecutionTier.TEST_ONLY
    config["model"] = model
    if isinstance(task.get("timeout_seconds"), int) and task["timeout_seconds"] > 0:
        config["timeout_seconds"] = int(task["timeout_seconds"])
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

    trust_context = None
    if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
        from agenthub_workers.host_trust import verify_host_trust
        trust_context = verify_host_trust(
            config.get("host_trust_data_root"), provider=key)
    broker_obj, broker_report = _resolve_broker(
        project, tier=tier, broker=broker, trust_catalogue=trust_catalogue,
        deployment=deployment, security_policy=security_policy,
        expected_scope=expected_scope, trust_context=trust_context)
    if broker_obj is None:
        return task, key, spec, project, config, test_only, None, broker_report, None
    state_root = Path(config.get("state_root") or (
        project / ".agenthub_personal" / "state" / "workers"))
    state_root.mkdir(parents=True, exist_ok=True)
    config["_production_trust_catalogue"] = trust_catalogue
    config["_production_deployment"] = deployment
    config["_production_security_policy"] = security_policy
    config["_production_expected_scope"] = expected_scope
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


def doctor(project: str | Path, client_id: str, *, broker=None,
           trust_catalogue=None, deployment=None, security_policy=None,
           expected_scope=None) -> dict:
    """Run read-only discovery + Host Broker + adapter doctor without model requests."""
    project_dir = Path(project).resolve()
    key = registry.canonical(client_id)
    spec = registry.spec(key)
    config = _worker_config(project_dir, key)
    test_only = bool(config.get("test_only", False))
    try:
        tier = _execution_tier({"execution_tier": config.get("execution_tier")}, config)
    except GateError as exc:
        return {"schema": "agenthub.l01.doctor/1", "status": "BLOCKED",
                "reason_code": exc.code, "detail": exc.detail,
                "client_id": key, "test_only": test_only}
    config["project"] = str(project_dir)
    config["test_only"] = test_only
    config["execution_tier"] = tier.value
    config["real_mode"] = tier is not ExecutionTier.TEST_ONLY
    trust_context = None
    if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
        from agenthub_workers.host_trust import verify_host_trust
        trust_context = verify_host_trust(
            config.get("host_trust_data_root"), provider=key)
    broker_obj, broker_report = _resolve_broker(
        project_dir, tier=tier, broker=broker, trust_catalogue=trust_catalogue,
        deployment=deployment, security_policy=security_policy,
        expected_scope=expected_scope, trust_context=trust_context)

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
    config["_production_trust_catalogue"] = trust_catalogue
    config["_production_deployment"] = deployment
    config["_production_security_policy"] = security_policy
    config["_production_expected_scope"] = expected_scope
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


def prepare_step(
    request: dict, *, broker=None, trust_catalogue=None, deployment=None,
    security_policy=None, expected_scope=None,
) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def start_step(
    request: dict, *, broker=None, trust_catalogue=None, deployment=None,
    security_policy=None, expected_scope=None,
) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def poll_step(
    request: dict, *, broker=None, trust_catalogue=None, deployment=None,
    security_policy=None, expected_scope=None,
) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def cancel_step(
    request: dict, *, broker=None, trust_catalogue=None, deployment=None,
    security_policy=None, expected_scope=None,
) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def reconcile_step(request: dict, *, actor: str, note: str, broker=None,
                   trust_catalogue=None, deployment=None, security_policy=None,
                   expected_scope=None) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def cleanup_step(
    request: dict, *, broker=None, trust_catalogue=None, deployment=None,
    security_policy=None, expected_scope=None,
) -> dict:
    task, _key, _spec, _project_dir, _cfg, test_only, broker_obj, broker_report, pair = _prepare_config_and_adapter(
        request, broker=broker, require_gate=False,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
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


def execute_step(request: dict, *, broker=None, auto_cleanup: bool = False,
                 trust_catalogue=None, deployment=None, security_policy=None,
                 expected_scope=None, delivery_tree: Path | None = None) -> dict:
    """Execute one full L01 worker step through authorization, Host Broker, and delivery."""
    task = dict(request)
    task.setdefault("inputs", [])
    key = registry.canonical(str(task.get("client_id") or task.get("agent") or ""))
    spec = registry.spec(key)
    task["client_id"] = spec.client_id
    project = _project(task)
    # Internal-only output destination. Keep authority, quota, sessions and
    # durable evidence on the original project across all parallel attempts.
    destination = project
    if delivery_tree is not None:
        from agenthub_workers.manifest import _no_link_components
        destination = _no_link_components(delivery_tree, project)
        if (destination.parent.parent != project
                or not destination.parent.name.startswith(".ah-parallel-")
                or not (destination / ".git").is_file()):
            raise ValueError("INVALID_DELIVERY_WORKTREE")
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
    timeout = float(config.get("timeout_seconds") or 300)
    if task.get("timeout_seconds") is not None:
        cap = task["timeout_seconds"]
        if type(cap) is not int or cap <= 0:
            return _public_result(task, status="BLOCKED", reason="INVALID_TIMEOUT",
                                  requested_model=model, test_only=test_only)
        timeout = float(cap)
        config["timeout_seconds"] = int(cap)

    try:
        tier = _execution_tier(task, config)
    except GateError as exc:
        return _public_result(task, status="BLOCKED", reason=exc.code,
                              detail=exc.detail, requested_model=model or "UNKNOWN",
                              test_only=test_only)
    task["execution_tier"] = tier.value
    config["execution_tier"] = tier.value
    config["real_mode"] = tier is not ExecutionTier.TEST_ONLY

    if not model:
        return _public_result(
            task, status="BLOCKED", reason="MODEL_REQUIRED",
            detail="an explicit model id is required",
            requested_model="UNKNOWN", test_only=test_only,
        )
    trust_context = None
    if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
        budget = task.get("budget")
        if (not isinstance(budget, dict) or type(budget.get("max_launches")) is not int
                or budget["max_launches"] != 1):
            return _public_result(
                task, status="BLOCKED", reason="USER_BUDGET_REQUIRED",
                detail="LOCAL_TRUSTED_OWNER requires an explicit one-launch per-task budget",
                requested_model=model, test_only=False,
            )
        if config.get("real_mode") is not True or config.get("real_preflight_approved") is not True:
            return _public_result(
                task, status="BLOCKED", reason="PREFLIGHT_NOT_APPROVED",
                detail="LOCAL_TRUSTED_OWNER requires explicit real_mode and owner preflight approval",
                requested_model=model, test_only=False,
            )
        from agenthub_workers.host_trust import verify_host_trust
        trust_context = verify_host_trust(
            config.get("host_trust_data_root"), provider=key)
        if not trust_context.get("ok"):
            return _public_result(
                task, status="BLOCKED",
                reason=str(trust_context.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                detail=str(trust_context.get("detail") or "host trust verification failed"),
                requested_model=model, test_only=False,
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

    broker_obj, broker_report = _resolve_broker(
        project, tier=tier, broker=broker,
        trust_catalogue=trust_catalogue, deployment=deployment,
        security_policy=security_policy, expected_scope=expected_scope,
        trust_context=trust_context,
    )
    if broker_obj is None:
        return _public_result(
            task, status="BLOCKED",
            reason=broker_report.get("code") or "PRODUCTION_HOST_NOT_READY",
            detail=broker_report.get("detail") or "production Host Broker has not provided a READY proof",
            requested_model=model, host_broker_proof=broker_report, test_only=test_only,
        )

    if tier is not ExecutionTier.TEST_ONLY:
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
    # A synchronous call owns only a newly acquired reservation. A second
    # caller must never prepare, abort or settle the first caller's lease,
    # even in the gap between reserve and mark_sent.
    if gate_result.get("idempotent") or not gate_result.get("send_permitted"):
        return _public_result(
            task, status="REJECTED", reason="DUPLICATE_SEND_REFUSED",
            detail="existing attempt requires inspection, never automatic replay",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )

    before = delivery.snapshot(destination, expected)
    state_root = Path(config.get("state_root") or (
        project / ".agenthub_personal" / "state" / "workers"))
    state_root.mkdir(parents=True, exist_ok=True)
    config["project"] = str(project)
    config["test_only"] = test_only
    config["real_mode"] = tier is not ExecutionTier.TEST_ONLY
    config["execution_tier"] = tier.value
    config["_production_trust_catalogue"] = trust_catalogue
    config["_production_deployment"] = deployment
    config["_production_security_policy"] = security_policy
    config["_production_expected_scope"] = expected_scope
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
        settlement = gate.settle(status="BLOCKED", launched=False,
                                 start_outcome="NOT_STARTED",
                                 evidence="adapter unavailable before launch")
        result = _public_result(
            task, status="BLOCKED",
            reason=getattr(exc, "code", "ADAPTER_UNAVAILABLE"),
            detail=getattr(exc, "detail", str(exc)),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result["quota_settlement"] = settlement
        return result
    except Exception as exc:  # noqa: BLE001 - adapter construction is a closed gate
        settlement = gate.settle(status="BLOCKED", launched=False,
                                 start_outcome="NOT_STARTED",
                                 evidence="adapter construction failed before launch")
        result = _public_result(
            task, status="BLOCKED", reason="ADAPTER_CONSTRUCTION_FAILED",
            detail="%s: %s" % (type(exc).__name__, str(exc)[:240]),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result["quota_settlement"] = settlement
        return result

    prepared = adapter.prepare(task)
    if _envelope_status(prepared) != "PREPARED":
        settlement = gate.settle(status=_envelope_status(prepared) or "BLOCKED",
                                 launched=False, start_outcome="NOT_STARTED",
                                 evidence="prepare refused before launch")
        result = _public_result(
            task, status="BLOCKED",
            reason=(prepared or {}).get("reason_code") or "PREPARE_FAILED",
            detail=(prepared or {}).get("reason_detail") or "",
            gate_result=gate_result, launch=prepared, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result["quota_settlement"] = settlement
        return result

    sent = gate.mark_sent(transport=config.get("preferred_transport") or spec.transport)
    if not sent.get("ok"):
        settlement = gate.settle(status="BLOCKED", launched=False,
                                 start_outcome="UNKNOWN",
                                 evidence="duplicate send refused; prior send boundary state unknown")
        result = _public_result(
            task, status="REJECTED", reason="DUPLICATE_SEND_REFUSED",
            detail="transport switch cannot send a second process",
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result["quota_settlement"] = settlement
        return result
    begin = gate.begin_launch()
    if not begin.get("ok"):
        settlement = gate.settle(status="BLOCKED", launched=False,
                                 start_outcome="UNKNOWN",
                                 evidence="begin_launch refused; another launch may own the reservation")
        result = _public_result(
            task, status="BLOCKED", reason="BUDGET_LIFECYCLE_REFUSED",
            detail=str(begin.get("code") or "begin_launch"),
            gate_result=gate_result, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result["quota_settlement"] = settlement
        return result
    # The send boundary has been crossed. Only an explicit adapter statement
    # that no process was created may release quota; a missing or non-running
    # acknowledgement cannot authorize a retry or a refund, even without usage.
    try:
        started = adapter.start(task)
    except Exception as exc:  # noqa: BLE001 - the call may have reached the broker
        started = {"status": "UNCERTAIN", "reason_code": "START_ACK_LOST",
                   "reason_detail": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
                   "data": {"start_outcome": "UNKNOWN"}}
    if not isinstance(started, dict):
        started = {"status": "UNCERTAIN", "reason_code": "START_ACK_LOST",
                   "data": {"start_outcome": "UNKNOWN"}}
    launch_status = _envelope_status(started)
    outcome = _start_outcome(started)
    # Normalize a legacy positive statement once for both quota and daily accounting.
    data = started.get("data") if isinstance(started, dict) else None
    marked = isinstance(data, dict) and "start_outcome" in data
    if launch_status in {"STARTED", "RUNNING"} and not marked:
        outcome = "STARTED"
    if outcome == "NOT_STARTED" and (
            launch_status in {"STARTED", "RUNNING"} or _has_launch_evidence(started)):
        outcome = "UNKNOWN"
    explicit_not_started = _explicit_start_refusal(started, outcome, launch_status)
    if explicit_not_started:
        terminal_status = launch_status if launch_status in {
            "BLOCKED", "FAILED", "REJECTED", "MANUAL_REQUIRED"} else "BLOCKED"
        settlement = gate.settle(
            status=terminal_status, launched=False,
            start_outcome="NOT_STARTED",
            evidence=_start_evidence(started, "NOT_STARTED"),
            reason_code=str(started.get("reason_code") or terminal_status))
        result = _public_result(
            task, status=terminal_status,
            reason=started.get("reason_code") or "PROCESS_NOT_STARTED",
            detail=started.get("reason_detail") or "",
            gate_result=gate_result, launch=started, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result.update(quota_settlement=settlement, start_outcome="NOT_STARTED", launch_started=False,
                      launch_verified=False, real_model_request=False)
        history.append_history(project, result)
        return result
    if outcome not in {"STARTED", "STARTED_UNVERIFIED"}:
        settlement = gate.settle(status="UNCERTAIN", launched=False,
                                 start_outcome="UNKNOWN",
                                 evidence=_start_evidence(started, outcome))
        result = _public_result(
            task, status="UNCERTAIN",
            reason=started.get("reason_code") or "START_UNCONFIRMED",
            detail=started.get("reason_detail") or "",
            gate_result=gate_result, launch=started, requested_model=model,
            host_broker_proof=broker_report.get("proof"), test_only=test_only,
        )
        result.update(quota_settlement=settlement, start_outcome="UNKNOWN", launch_started=None,
                      launch_verified=False, real_model_request=None)
        history.append_history(project, result)
        return result
    # A verified or broker-asserted launch: record STARTED even when the
    # receipt could not be verified. Quota must be consumed until a terminal or
    # explicit zero-token decision exists.
    gate.confirm_started()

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
        # A deadline is not evidence that the worker tree stopped.
        status = "TIMEOUT" if status in {"CANCELLED", "TIMEOUT"} else "UNCERTAIN"
    elif status == "UNCERTAIN":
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
    if outcome == "STARTED_UNVERIFIED":
        # A later worker response cannot authenticate a missing host receipt.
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
    stderr_raw = _read(stderr_path)
    stderr_tail = stderr_raw.strip()[-2000:]
    normalized = events.normalize(spec.client_id, _read(stdout_path), stderr_raw)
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
            publish = delivery.publish(destination, run_root, expected, before=before)
            verify = delivery.verify_project(destination, expected)
            if not publish.get("ok") or not verify.get("ok"):
                status = "REJECTED"
                reason = publish.get("reason_code") or verify.get("reason_code") or "ARTIFACT_REJECTED"
        else:
            status = "REJECTED"
            reason = collected.get("reason_code") or "ARTIFACT_REJECTED"
            if collected.get("reason_detail") and not (polled or {}).get("reason_detail"):
                polled = dict(polled or {}, reason_detail=collected.get("reason_detail"))
    elif status == "TIMEOUT":
        reason = "TIMEOUT"

    usage = normalized.get("usage") or {}
    settle = gate.settle(status=status, launched=True, usage=usage,
                         session_id=session_id, observed_model=reported_model,
                         evidence=_start_evidence(started, outcome),
                         reason_code=reason,
                         start_outcome=outcome)
    # Missing usage cannot establish zero cost. Leave uncertain reservations
    # with the existing quota owner until explicit reconciliation.
    if session_id:
        sessions.record(project, client=spec.client_id, session_id=str(session_id),
                        task=task, status="ACTIVE" if status in TERMINAL_OK else status,
                        transport=config.get("preferred_transport") or spec.transport,
                        model=model,
                        reported_model=reported_model,
                        native_store=(config.get("session_store") if key == "codex" else None),
                        evidence={"run_id": task.get("run_id")})

    detail_text = str((polled or {}).get("reason_detail") or "").strip()
    if status != "RESULT_READY" and stderr_tail:
        last_err_line = stderr_tail.splitlines()[-1].strip()
        if not detail_text:
            detail_text = stderr_tail[-500:]
        elif last_err_line and last_err_line not in detail_text:
            detail_text = f"{detail_text} | stderr: {stderr_tail[-500:]}"

    result = _public_result(
        task, status=status, reason=reason,
        detail=detail_text,
        artifacts=[item["path"] for item in expected],
        gate_result=gate_result, normalized=normalized, publish=publish, verify=verify,
        session_id=session_id, launch=started,
        transport=config.get("preferred_transport") or spec.transport,
        requested_model=model,
        reported_model=reported_model,
        host_broker_proof=broker_report.get("proof"),
        test_only=test_only,
        stderr_tail=stderr_tail,
    )
    result["quota_settlement"] = settle
    result["events_written"] = str(events.write_events(
        run_root / "events.unified.jsonl", normalized))
    result["usage_written"] = str(run_root / "usage.unified.json")
    atomic_write_json(run_root / "usage.unified.json", usage)
    result["execution_verified"] = False
    verified_launch = bool(not test_only and result.get("launch_started")
                           and (started.get("data") or {}).get("launch", {}).get("host_fact_verified"))
    from agenthub_orchestration.usage import build_usage_accounting, provider_request_count
    result["start_outcome"] = outcome
    result["usage_accounting"] = build_usage_accounting(
        receipt=result, test_only=test_only, settlement=settle)
    requests = provider_request_count(result["usage_accounting"])
    result["real_model_request"] = None if requests is None else requests > 0
    result["execution_tier"] = tier.value
    result["isolation_claim"] = broker_report.get("isolation_claim")
    result["production_eligible"] = bool(
        tier is ExecutionTier.REAL_LOW_PRIVILEGE
        and broker_report.get("ready") is True
        and verified_launch
        and result["real_model_request"] is True
        and status == "RESULT_READY"
    )
    result["execution_verified_scope"] = (
        "REAL_LOW_PRIVILEGE_ACCEPTANCE_VERIFIED" if result["production_eligible"] else
        ("LOCAL_TRUSTED_OWNER_NOT_A_SANDBOX" if tier is ExecutionTier.LOCAL_TRUSTED_OWNER
         and verified_launch else
         ("REAL_WORKER_PENDING_ACCEPTANCE" if tier is not ExecutionTier.TEST_ONLY
          else "OFFLINE_FAKE_ONLY"))
    )
    result["evidence_dir"] = str(_evidence_dir(project, task))

    if auto_cleanup and status != "UNCERTAIN" and status in TERMINAL_OK | TERMINAL_FAIL:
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
