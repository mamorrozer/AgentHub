"""TASK45 routing and bounded recovery over the TASK43 Controller state.

This module never creates a task store. It reads the project state owned by
``personal.core`` and submits every start/repair through the TASK43 Controller.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


REPAIR_LIMIT = 2
# A role name is not proof of determinism.  Only operations that RUN an existing
# test/build/verify command are zero-model; authoring a test is model work.
_LOCAL_ROLES = frozenset({"build", "test_run", "tests_run", "verify_run",
                          "benchmark_run", "format", "lint", "hash",
                          "deterministic", "local"})
_CODEX_ROLES = frozenset({"implement", "repair", "complex_coding", "code",
                          "test", "tests", "test_authoring", "test_generate",
                          "analyze", "analyse", "verify", "review", "audit"})
_SAFE_PRECHECK_BLOCKS = frozenset({
    "CODEX_SUBSCRIPTION_UNAVAILABLE", "CODEX_SUBSCRIPTION_UNKNOWN",
    "PROJECT_DISABLED_CODEX", "CLIENT_NOT_AVAILABLE", "CODEX_NOT_LOGGED_IN",
    "CODEX_CAPABILITY_SNAPSHOT_STALE", "CODEX_EXECUTABLE_UNAVAILABLE",
})


def _worker_usable(capability: dict[str, Any] | None) -> bool:
    cap = capability or {}
    if cap.get("available") is True and cap.get("verified") is True:
        return True
    if cap.get("availability") == "AVAILABLE" and (cap.get("verified") or {}).get("execute") is True:
        return True
    return cap.get("available") is True and str(cap.get("real_request_status", "")).startswith("VERIFIED")


def _is_deterministic_execution(role: str, evidence: dict[str, Any] | None) -> bool:
    """True only when the task is execution of an already existing artifact.

    ``role=test`` alone is ambiguous: generating tests needs a model, running an
    existing suite does not.  The caller must pass ``test_mode=run`` /
    ``run_only=true`` (or an explicit ``existing_tests_only``), otherwise the
    safe default is a model route.
    """
    role_key = str(role or "implement").strip().lower()
    if role_key in {"test", "tests"}:
        ev = evidence or {}
        mode = str(ev.get("test_mode") or "").strip().lower()
        return mode in {"run", "execute", "existing"} or bool(
            ev.get("run_only") is True or ev.get("existing_tests_only") is True)
    if role_key in {"verify", "analyze", "analyse"}:
        ev = evidence or {}
        return bool(ev.get("run_only") is True or ev.get("existing_tests_only") is True
                    or str(ev.get("analysis_mode") or "").lower() == "static_report")
    return role_key in _LOCAL_ROLES


def select_worker(role: str, *, allowed: set[str], capabilities: dict[str, dict[str, Any]],
                  reconciled_fallback: str | None = None,
                  evidence: dict[str, Any] | None = None) -> dict[str, str]:
    """Apply the requested Codex/Local defaults, failing closed when unavailable."""
    role_key = str(role or "implement").strip().lower()
    allow = {str(item).strip().lower() for item in allowed}
    if _is_deterministic_execution(role_key, evidence):
        if "local" in allow and _worker_usable(capabilities.get("local")):
            return {"agent": "local", "reason": "local_deterministic_default"}
        return {"agent": "", "reason": "LOCAL_UNAVAILABLE_OR_DISABLED"}
    if role_key in {"test", "tests", "test_authoring", "test_generate"} and "local" in allow \
            and not _is_deterministic_execution(role_key, evidence):
        # Test authoring is model work even though the word "test" appears.
        if "codex" in allow and _worker_usable(capabilities.get("codex")):
            return {"agent": "codex", "reason": "test_authoring_requires_model"}
    if role_key in _CODEX_ROLES:
        if "codex" in allow and _worker_usable(capabilities.get("codex")):
            return {"agent": "codex", "reason": "codex_implementation_default"}
        fallback = str(reconciled_fallback or "").strip().lower()
        if fallback and fallback in allow and _worker_usable(capabilities.get(fallback)):
            return {"agent": fallback, "reason": "verified_fallback_after_reconcile"}
        return {"agent": "", "reason": "CODEX_UNAVAILABLE_REQUIRES_SAFE_RECONCILE"}
    if "local" in allow and _worker_usable(capabilities.get("local")):
        return {"agent": "local", "reason": "local_safe_default"}
    return {"agent": "", "reason": "NO_ENABLED_VERIFIED_WORKER"}


def may_switch_after_reconcile(worker_record: dict[str, Any],
                               project_status: dict[str, Any]) -> bool:
    """Allow fallback only for a known pre-launch block with unchanged outputs."""
    record = worker_record or {}
    status = project_status or {}
    reason = str(record.get("reason_code") or "").upper()
    return bool(
        record.get("status") == "BLOCKED"
        and reason in _SAFE_PRECHECK_BLOCKS
        and record.get("launch_started") is False
        and not record.get("launch_id")
        and not record.get("session_id")
        and record.get("artifacts_before") == record.get("artifacts_after")
        and status.get("running") is False
        and not status.get("uncertain")
        and not status.get("running_steps")
    )


def map_worker_result(record: dict[str, Any]) -> dict[str, Any]:
    """Translate TASK46 evidence to the small result envelope consumed by core."""
    source = record if isinstance(record, dict) else {}
    raw_status = str(source.get("status") or "UNKNOWN").upper()
    status = {
        "RESULT_READY": "RESULT_READY",
        "FAILED": "REJECTED",
        "REJECTED": "REJECTED",
        "BLOCKED": "BLOCKED",
        "MANUAL_REQUIRED": "BLOCKED",
        "CANCELLED": "CANCELLED",
        "TIMEOUT": "UNCERTAIN",
        "UNCERTAIN": "UNCERTAIN",
        "ERROR": "UNCERTAIN",
    }.get(raw_status, "UNCERTAIN")
    artifacts = []
    for item in source.get("artifacts") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").replace("\\", "/")
        digest = item.get("sha256") or item.get("sha256_actual")
        if path and isinstance(digest, str):
            artifacts.append({"path": path, "sha256": digest,
                              "verified": item.get("verified") is True or item.get("status") == "VERIFIED"})
    return {
        "status": status,
        "reason_code": str(source.get("reason_code") or "OK"),
        "detail": str(source.get("reason_detail") or "")[:400],
        "artifacts": artifacts,
        "codex_session_id": source.get("session_id"),
        "model_observed": source.get("model_id") or "UNKNOWN",
        "usage": source.get("usage") if source.get("usage") is not None else "UNKNOWN",
        "evidence_ref": source.get("evidence_ref"),
        "launch_started": source.get("launch_started") is True,
        "session_id": source.get("session_id"),
        "model_id": source.get("model_id") or "UNKNOWN",
        "launch_fact": source.get("launch_fact"),
        "outcome_fact": source.get("outcome_fact"),
    }


def failure_signature(step: dict[str, Any]) -> str:
    content = "|".join((str(step.get("step_id") or ""),
                        str(step.get("reason_code") or ""),
                        str(step.get("error") or "")[:500]))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def load_worker_record(project: str | Path, step_id: str, attempt: int) -> dict[str, Any] | None:
    target = (Path(project) / ".agenthub_personal" / "task45_worker_runs"
              / step_id / ("attempt_%02d.json" % int(attempt or 0)))
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _task42_planner() -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Load the vendored TASK42 classifier from this distribution, not the lab.

    H05: import it as the real package (``tools.adaptive_repair.bridge``).
    Loading ``bridge.py`` as a standalone module made its relative import
    (``from .classify import ...``) fail, which blocked every MCP dispatch.
    """
    try:
        from tools.adaptive_repair import bridge
    except ImportError as exc:
        raise RuntimeError("TASK42 adaptive bridge could not be imported: %s" % exc)
    return bridge.plan_repairs


def _local_regression(controller_api, project: str | Path, step_id: str) -> dict[str, Any]:
    """Run the Local acceptance regression after a Codex repair.

    Regression is always Local: it executes existing acceptance commands and
    never authorises another model call.  A missing hook is reported, not
    silently treated as a pass.
    """
    hook = getattr(controller_api, "regress_step", None)
    if not callable(hook):
        return {"status": "SKIPPED", "reason": "LOCAL_REGRESSION_HOOK_MISSING"}
    try:
        result = hook(project, step_id) or {}
    except Exception as exc:  # noqa: BLE001 - a failed regression must be visible
        return {"status": "UNCERTAIN", "reason_code": "LOCAL_REGRESSION_ERROR",
                "detail": "%s: %s" % (type(exc).__name__, exc)}
    if not isinstance(result, dict):
        return {"status": "UNCERTAIN", "reason_code": "LOCAL_REGRESSION_INVALID"}
    return result


def dispatch_with_repair(controller_api, project: str | Path, *, wait: bool = True,
                         step_ids: list[str] | None = None, timeout: int = 900,
                         max_repairs: int = REPAIR_LIMIT,
                         planner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                         fallback_resolver: Callable[[dict[str, Any]], str | None] | None = None) -> dict[str, Any]:
    """Start/repair through AgentHub Controller only; UNCERTAIN never replays."""
    limit = max(0, min(int(max_repairs), REPAIR_LIMIT))
    # W08: resolve the reference once. Every later local file access must use the
    # state root, otherwise a short-name / project_id dispatch succeeds and then
    # fails in load_state(Path(project)) or load_worker_record(Path(project)).
    project_root = controller_api._proj(project)
    result = controller_api.dispatch_batch(project, wait=wait, step_ids=step_ids, timeout=timeout)
    recovery = {"source": "TASK42_ADAPTIVE", "repair_rounds": 0,
                "repaired_steps": [], "fallbacks": [], "regressions": [],
                "stopped_reason": ""}
    if not result.get("ok") or not wait:
        result["task45_recovery"] = recovery
        return result

    task42 = planner or _task42_planner()
    seen_signatures: dict[str, int] = {}
    for round_no in range(1, limit + 1):
        state = controller_api.core.load_state(project_root)
        steps = list(state.get("steps") or [])
        uncertain = [s.get("step_id") for s in steps if s.get("status") == "UNCERTAIN"]
        if uncertain:
            recovery["stopped_reason"] = "PAUSED_RECONCILE"
            recovery["uncertain"] = uncertain
            break
        failed = [s for s in steps if s.get("status") in {"FAILED", "BLOCKED"}]
        if not failed:
            break

        repaired = []
        repaired_by_fallback = []
        safe_unavailable_without_fallback = []
        for step in failed:
            record = load_worker_record(project_root, step["step_id"], int(step.get("attempt") or 0))
            if not record:
                continue
            status = controller_api.status(project, brief=False)
            status_view = {
                "running": status.get("running") is True,
                "uncertain": [s.get("step_id") for s in status.get("steps", [])
                              if s.get("status") == "UNCERTAIN"],
                "running_steps": [s.get("step_id") for s in status.get("steps", [])
                                  if s.get("status") == "RUNNING"],
            }
            if not may_switch_after_reconcile(record, status_view):
                continue
            fallback = fallback_resolver(record) if fallback_resolver else None
            if not fallback or fallback == "codex":
                safe_unavailable_without_fallback.append(step["step_id"])
                continue
            note = ("[TASK45 safe fallback] Codex returned a pre-launch block; "
                    "Controller state is terminal and declared artifact hashes are unchanged. "
                    "Retry with verified worker %s." % fallback)
            outcome = controller_api.repair(project, step["step_id"], note,
                                            agent=fallback, model=None)
            if outcome.get("ok"):
                controller_api.core.append_event(project_root, {
                    "kind": "TASK45_FALLBACK_RECONCILED", "step_id": step["step_id"],
                    "from": "codex", "to": fallback,
                    "reason_code": record.get("reason_code"),
                })
                repaired.append(step["step_id"])
                repaired_by_fallback.append({"step_id": step["step_id"], "agent": fallback})
                recovery["regressions"].append({
                    "step_id": step["step_id"],
                    "after": "fallback",
                    "result": _local_regression(controller_api, project_root, step["step_id"]),
                })

        if not repaired:
            if safe_unavailable_without_fallback:
                recovery["stopped_reason"] = "CODEX_PRELAUNCH_BLOCK_NO_VERIFIED_FALLBACK"
                recovery["safe_prelaunch_blocks"] = safe_unavailable_without_fallback
                break
            context_steps = [
                {"step_id": s.get("step_id"), "title": s.get("title"),
                 "role": s.get("role"), "agent": s.get("agent"),
                 "model": s.get("model"), "attempt": s.get("attempt"),
                 "reason_code": s.get("reason_code"), "error": s.get("error"),
                 "expected_artifacts": s.get("expected_artifacts"),
                 "depends_on": s.get("depends_on")}
                for s in failed
            ]
            proposal = task42({"mode": "balanced", "goal": state.get("goal", ""),
                               "steps": context_steps,
                               "failed": [s.get("step_id") for s in failed]})
            repair_map = {p.get("step_id"): p for p in (proposal.get("repairs") or [])}
            for step in failed:
                repair = repair_map.get(step.get("step_id"))
                if not repair:
                    continue
                signature = failure_signature(step)
                seen_signatures[signature] = seen_signatures.get(signature, 0) + 1
                if seen_signatures[signature] > 1:
                    recovery["stopped_reason"] = "PAUSED_REPEATED_FAILURE"
                    continue
                current = controller_api.core.load_state(project_root)
                budget = current.get("budget") or {}
                if int(budget.get("used", 0)) + int(budget.get("reserved", 0)) >= int(budget.get("max", 0)):
                    recovery["stopped_reason"] = "STOPPED_BUDGET"
                    continue
                outcome = controller_api.repair(
                    project, step["step_id"], str(repair.get("prompt") or ""),
                    agent="codex", model=None,
                )
                if outcome.get("ok"):
                    repaired.append(step["step_id"])
                    recovery["regressions"].append({
                        "step_id": step["step_id"],
                        "after": "codex_repair",
                        "result": _local_regression(controller_api, project_root, step["step_id"]),
                    })

        if not repaired:
            if not recovery["stopped_reason"]:
                recovery["stopped_reason"] = "NO_SAFE_REPAIR_PROPOSAL"
            break
        recovery["repair_rounds"] = round_no
        recovery["repaired_steps"].extend(repaired)
        recovery["fallbacks"].extend(repaired_by_fallback)
        result = controller_api.dispatch_batch(project, wait=True, timeout=timeout)
        if not result.get("ok"):
            recovery["stopped_reason"] = "DISPATCH_FAILED"
            break
    else:
        recovery["stopped_reason"] = "STOPPED_MAX_REPAIRS"

    result["task45_recovery"] = recovery
    result["summary"] = controller_api.summarize(project)
    return result
