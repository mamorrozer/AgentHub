# -*- coding: utf-8 -*-
"""Launch Broker integration helpers and AgentHub V1.2 registration factories."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from antigravity_worker import bootstrap  # noqa: F401
from agenthub_workers.ids import run_dir_name
from client_integration.personal_local import PersonalLocalPolicy

from .adapter import AntigravityCliWorkerAdapter, AntigravityLocalSessionAdapter
from .commands import build_agy_cli_argv
from .discovery import discover_antigravity, locate_agy_cli
from .models import resolve_model_config
from .routing import resolve_route

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"


def build_antigravity_config(clients_doc: dict[str, Any], client_id: str) -> dict[str, Any]:
    """Merge shared ``antigravity`` base profile + routing profiles into a client entry."""
    entry = dict(clients_doc["clients"][client_id])
    kind = entry.get("adapter_kind")
    if kind in {"antigravity-cli", "antigravity-local"}:
        base = dict(clients_doc.get("antigravity", {}))
        base.update(dict(clients_doc.get(kind, {})))
        for key, value in base.items():
            entry.setdefault(key, value)
        if "routing_profiles" in clients_doc and "routing_profiles" not in entry:
            entry["routing_profiles"] = clients_doc["routing_profiles"]
    entry["enabled"] = entry.get("enabled") is True
    return entry


def create_antigravity_adapter(
    client_id: str,
    clients_doc: dict[str, Any],
    policy: PersonalLocalPolicy | dict[str, Any] | None,
    broker: Any,
    state_root: Path | str,
    *,
    http_client: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> AntigravityCliWorkerAdapter | AntigravityLocalSessionAdapter:
    """Create a policy-checked Antigravity adapter bound to the Launch Broker."""
    if isinstance(policy, dict):
        policy = PersonalLocalPolicy(policy)
    if policy is not None:
        policy.assert_allowed(client_id)

    config = build_antigravity_config(clients_doc, client_id)
    if config.get("enabled") is not True:
        raise PermissionError(f"client is disabled: {client_id} ({config.get('reason_code')})")

    kind = config.get("adapter_kind")
    if kind == "antigravity-cli":
        return AntigravityCliWorkerAdapter(config, broker, state_root, client_id=client_id)
    if kind == "antigravity-local":
        return AntigravityLocalSessionAdapter(
            config, broker, state_root, client_id=client_id, http_client=http_client,
        )
    raise ValueError(f"unsupported Antigravity adapter_kind: {kind!r}")


def run_antigravity_task(
    adapter: AntigravityCliWorkerAdapter | AntigravityLocalSessionAdapter,
    task: dict[str, Any],
    *,
    poll_attempts: int = 30,
    poll_interval: float = 0.5,
) -> dict[str, Any]:
    """Drive the exact 8-method TASK28 lifecycle without replaying consumed grants."""
    started = time.time()
    result: dict[str, Any] = {
        "schema": "agenthub.antigravity.run-result/2",
        "task_id": task["task_id"],
        "run_id": task["run_id"],
        "client_id": adapter.client_id,
        "adapter_id": adapter.adapter_id,
        "operations": [],
        "started_epoch": started,
    }

    def _brief(env: dict[str, Any]) -> dict[str, Any]:
        report = (env.get("data") or {}).get("client_report") or {}
        return {
            "operation": env.get("operation"),
            "status": env.get("status"),
            "reason_code": env.get("reason_code"),
            "session_id": env.get("session_id"),
            "requested_model": report.get("requested_model") or env.get("model_id"),
            "reported_model": report.get("reported_model") or "unknown",
            "evidence_count": len(env.get("evidence") or []),
        }

    doc = adapter.doctor()
    result["doctor"] = doc
    result["operations"].append(_brief(doc))
    if doc.get("status") in {"BLOCKED", "REJECTED"}:
        result["final_status"] = doc.get("status")
        return result

    prep = adapter.prepare(task)
    result["prepare"] = prep
    result["operations"].append(_brief(prep))
    if prep.get("status") in {"BLOCKED", "REJECTED"}:
        result["final_status"] = prep.get("status")
        return result

    st = adapter.start(task)
    result["start"] = st
    result["operations"].append(_brief(st))
    if st.get("status") in {"BLOCKED", "REJECTED", "FAILED", "UNCERTAIN"}:
        result["final_status"] = st.get("status")
        return result

    polls: list[dict[str, Any]] = []
    terminal_env = st
    for _ in range(max(1, int(poll_attempts))):
        p = adapter.poll(task)
        polls.append(p)
        result["operations"].append(_brief(p))
        terminal_env = p
        if p.get("status") not in {"RUNNING", "PREPARED"}:
            break
        time.sleep(poll_interval)
    result["polls"] = [_brief(p) for p in polls]
    result["last_poll"] = terminal_env
    result["final_status"] = terminal_env.get("status")

    if result["final_status"] in {"UNCERTAIN", "UNKNOWN", "PREPARED", "RUNNING"}:
        rec = adapter.reconcile(
            task,
            actor="agenthub-antigravity-pipeline",
            note="automatic reconcile after non-terminal poll",
        )
        result["reconcile"] = rec
        result["operations"].append(_brief(rec))
        if rec.get("status") in {"RESULT_READY", "FAILED", "CANCELLED", "TIMEOUT", "REJECTED", "BLOCKED"}:
            result["final_status"] = rec.get("status")

    col = adapter.collect_artifacts(task)
    result["collect_artifacts"] = col
    result["operations"].append(_brief(col))
    if col.get("status") == "RESULT_READY" and result["final_status"] != "RESULT_READY":
        result["final_status"] = "RESULT_READY"

    cln = adapter.cleanup(task)
    result["cleanup"] = cln
    result["operations"].append(_brief(cln))
    result["finished_epoch"] = time.time()
    result["duration_seconds"] = round(result["finished_epoch"] - started, 3)
    return result


def verify_workspace_with_broker(
    broker: Any,
    state_root: Path | str,
    *,
    task_id: str,
    run_id: str,
    work_dir: Path | str,
    test_command: list[str],
    expected_artifacts: list[dict[str, Any]],
    timeout_seconds: int = 30,
    trust_catalogue: Any = None,
    deployment: Any = None,
    security_policy: Any = None,
    expected_scope: Any = None,
) -> dict[str, Any]:
    """Execute a verification script (e.g. unittest) through the real Launch Broker."""
    from agenthub_workers.broker_port import HostLaunchBrokerPort, build_launch_request
    from agenthub_workers.commands import build_environment
    from agenthub_workers.manifest import collect_artifacts, normalize_expected_artifacts

    normalized_expected = normalize_expected_artifacts(expected_artifacts)
    port = HostLaunchBrokerPort(
        broker,
        trust_catalogue=trust_catalogue,
        deployment=deployment,
        security_policy=security_policy,
        expected_scope=expected_scope,
    )
    task = {
        "task_id": task_id,
        "leader_task_id": task_id,
        "plan_id": "PL-ANTIGRAVITY-VERIFY",
        "step_id": "ST-VERIFY",
        "run_id": run_id,
        "attempt_id": f"{task_id}-verify-a1",
        "client_id": "antigravity-verify",
        "prompt": "Run automated verification for Antigravity generated files.",
        "inputs": [],
        "expected_artifacts": expected_artifacts,
        "real_mode": True,
    }
    run_root = Path(state_root).resolve() / "runs" / run_dir_name(task)
    (run_root / "outputs").mkdir(parents=True, exist_ok=True)
    env = build_environment({"env_allowlist": []}, test_only=False)
    req = build_launch_request(
        task,
        adapter_id="antigravity-broker-verifier",
        argv=list(test_command),
        cwd=Path(work_dir).resolve(),
        env=env,
        timeout_seconds=timeout_seconds,
        prompt_sha256="0" * 64,
        input_manifest_sha256="0" * 64,
        budget={"unit": "launches", "max_launches": 1, "reserved": 1, "consumed": 0, "released": 0},
        real_mode=True,
    )
    prep = port.prepare(req)
    start_resp = port.start(prep)
    poll_resp: dict[str, Any] = {}
    for _ in range(max(1, int(timeout_seconds * 4))):
        poll_resp = port.poll(start_resp)
        if str(poll_resp.get("state") or "").upper() not in {"RUNNING", "STARTED", "ALIVE"}:
            break
        time.sleep(0.25)
    port.cleanup(start_resp)
    verified = collect_artifacts(run_root, normalized_expected, task)
    return {
        "task_id": task_id,
        "run_id": run_id,
        "pid": start_resp.get("pid"),
        "host_fact_verified": start_resp.get("host_fact_verified"),
        "broker_state": poll_resp.get("state"),
        "exit_code": poll_resp.get("exit_code"),
        "stdout_path": poll_resp.get("stdout_path"),
        "stderr_path": poll_resp.get("stderr_path"),
        "stdout_sha256": poll_resp.get("stdout_sha256"),
        "outcome_fact_sha256": poll_resp.get("outcome_fact_sha256"),
        "artifacts_verified": verified.get("verified"),
    }


def build_personal_registry_entry(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return discovery + argv-builder metadata compatible with ``personal/clients/registry.py``."""
    report = discover_antigravity(run_probes=False)
    agy_exe_path = locate_agy_cli()
    agy_exe = str(agy_exe_path) if agy_exe_path else report["interfaces"]["agy_cli"]["executable"]
    agentapi_bat = report["interfaces"]["agentapi_cli"]["executable"]
    cfg = dict(config or {})

    def _build_command(
        prompt: str,
        workdir: str,
        model: str | None = None,
        *,
        routing_profile: str | None = None,
        session_id: str | None = None,
    ) -> list[str] | None:
        if not agy_exe:
            return None
        if routing_profile and not model:
            resolved = resolve_route(routing_profile, config=cfg)
        else:
            resolved = resolve_model_config(cfg, {"model": model} if model else None)
        return build_agy_cli_argv(
            {**cfg, "executable": agy_exe, "model": resolved["model_id"]},
            cwd=workdir,
            prompt=prompt,
            session_id=session_id,
            effort=resolved.get("effort"),
        )

    return {
        "agent": "antigravity",
        "agy_cli_installed": bool(agy_exe),
        "agy_executable": agy_exe,
        "agentapi_installed": bool(agentapi_bat),
        "conversation_service_protocol": "Connect HTTP+JSON",
        "discovery": report,
        "build_command": _build_command,
    }


__all__ = [
    "ARTIFACT_SCHEMA",
    "build_antigravity_config",
    "build_personal_registry_entry",
    "create_antigravity_adapter",
    "run_antigravity_task",
    "verify_workspace_with_broker",
]
