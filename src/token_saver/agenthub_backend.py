# -*- coding: utf-8 -*-
"""External AgentHub execution backend for Token-Saver Dynamic Workflow.

Bridges Token-Saver (token_saver/token-saver.py) with the integrated
AgentHub Controller (personal.controller) without rewriting Token-Saver.

Supports:
  * execution_backend = "antigravity_native" | "agenthub" | "hybrid"
  * Gemini Neon ("pro") for high-level planning & high-risk review
  * External workers (doubao, local, agy CLI) for normal / bulk / test subtasks
  * Compact handoffs (task_id, file_refs, contract_ref, summary — no full history)
  * Anti-recursion guard (planning_depth <= 1, allow_sub_planning=False)
  * Honest token/telemetry propagation (UNKNOWN when client omits usage)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


# token_saver/ lives directly under the distribution root.
DEFAULT_AGENTHUB_ROOT = str(Path(__file__).resolve().parents[2])
SUPPORTED_BACKENDS: Tuple[str, ...] = ("antigravity_native", "agenthub", "hybrid")
_SIBLING_CACHE: Dict[str, Any] = {}
LEADER_ROLES = {"leader", "planner", "orchestrator", "architect", "plan"}


def _load_sibling(name: str) -> Optional[Any]:
    """Load a sibling token_saver module without requiring package installation."""
    if name in _SIBLING_CACHE:
        return _SIBLING_CACHE[name]
    try:
        import importlib.util

        candidate = Path(__file__).resolve().parent / f"{name}.py"
        if not candidate.is_file():
            return None
        spec = importlib.util.spec_from_file_location(f"token_saver_{name}", str(candidate))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _SIBLING_CACHE[name] = mod
        return mod
    except Exception:  # noqa: BLE001 - optional adapters must fail soft
        return None


def _artifact_contract() -> Optional[Any]:
    return _load_sibling("artifact_contract")


def _budget_bridge() -> Optional[Any]:
    return _load_sibling("budget_bridge")


def _session_cost() -> Optional[Any]:
    return _load_sibling("session_cost")


def assert_leaf_subtask(subtask: Dict[str, Any], index: int = 0) -> None:
    """Reject any leaf that would create a Leader/planner or deeper planning."""
    role = str(subtask.get("role") or "implement").strip().lower()
    if role in LEADER_ROLES:
        raise ValueError(
            "LEAF_RECURSION_FORBIDDEN: subtask %s role=%s must run as a leaf, not a Leader"
            % (subtask.get("id") or index, role)
        )
    if subtask.get("allow_sub_planning") is True:
        raise ValueError(
            "LEAF_RECURSION_FORBIDDEN: subtask %s requested allow_sub_planning=true"
            % (subtask.get("id") or index)
        )
    try:
        depth = int(subtask.get("planning_depth") or 1)
    except (TypeError, ValueError):
        depth = 1
    if depth > 1:
        raise ValueError(
            "LEAF_RECURSION_FORBIDDEN: subtask %s planning_depth=%s (max leaf depth=1)"
            % (subtask.get("id") or index, depth)
        )


def _compact_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    """Build a summary from the already-loaded state (no second state read)."""
    steps = list(state.get("steps") or [])
    counts: Dict[str, int] = {}
    for step in steps:
        status = str(step.get("status") or "UNKNOWN")
        counts[status] = counts.get(status, 0) + 1
    return {
        "ok": True,
        "schema": "agenthub.token-saver.compact-summary/1",
        "source": "SINGLE_STATE_READ",
        "project": str(state.get("project") or ""),
        "goal": str(state.get("goal") or "")[:300],
        "counts": counts,
        "all_completed": bool(steps) and all(s.get("status") == "COMPLETED" for s in steps),
        "failed": [
            {"step_id": s.get("step_id"), "reason": s.get("reason_code"),
             "error": str(s.get("error") or "")[:160]}
            for s in steps if s.get("status") in ("FAILED", "BLOCKED")
        ],
        "uncertain": [s.get("step_id") for s in steps if s.get("status") == "UNCERTAIN"],
        "artifacts_declared": sum(len(s.get("artifacts") or []) for s in steps),
        "token_note": "tokens stay UNKNOWN when the client does not report usage",
    }


def _session_refs_from_state(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read session references from the already-loaded state; no index sync."""
    refs = []
    for step in state.get("steps") or []:
        sid = str(step.get("antigravity_session_id") or "").strip()
        if not sid:
            continue
        refs.append({
            "client_id": step.get("agent") or "antigravity",
            "session_id": sid,
            "step_id": step.get("step_id"),
            "status": step.get("status"),
        })
    return refs[:10]


def _session_entries_from_state(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Session-index shaped entries from the state already in memory."""
    entries = []
    for step in state.get("steps") or []:
        sid = str(step.get("antigravity_session_id") or "").strip()
        if not sid:
            continue
        entries.append({
            "client_id": step.get("agent") or "antigravity",
            "session_id": sid,
            "step_id": step.get("step_id"),
            "status": step.get("status"),
            "updated_at": step.get("finished_at") or step.get("started_at") or "",
        })
    return entries


def _ensure_agenthub_import(agenthub_root: str) -> Tuple[Any, Any, Any]:
    root = Path(agenthub_root).resolve()
    base = root / "src" if (root / "src" / "personal" / "controller" / "controller.py").is_file() else root
    if not (base / "personal" / "controller" / "controller.py").is_file():
        raise FileNotFoundError(f"AgentHub controller not found under: {root}")
    for _entry in (str(base), str(root)):
        if _entry not in sys.path:
            sys.path.insert(0, _entry)
    from personal.controller import controller, handoff_contract, session_index  # type: ignore

    return controller, handoff_contract, session_index


def probe_backend(agenthub_root: str = DEFAULT_AGENTHUB_ROOT) -> Dict[str, Any]:
    """Read-only availability check for the external AgentHub backend."""
    try:
        ctl, _, _ = _ensure_agenthub_import(agenthub_root)
        caps = ctl.client_capabilities(include_models=False)
        if (Path(agenthub_root) / "config" / "worker_policy.json").is_file():
            try:
                from personal.workers import codex_bridge

                cs = codex_bridge.state(Path(agenthub_root))
                entry = (cs.get("capability") or {}).get("entry") or {}
                caps.setdefault("clients", {})["codex"] = {
                    "available": bool(cs.get("available")),
                    "verified": bool((entry.get("verified") or {}).get("execute") is True),
                    "status": str((cs.get("codex_discovery") or {}).get("status") or
                                  ("AVAILABLE" if cs.get("available") else "UNAVAILABLE")),
                    "blocker": cs.get("blocker"),
                    "adapter": "CodexExecAdapter via TASK27 Host Broker",
                }
            except Exception as exc:
                caps.setdefault("clients", {})["codex"] = {"available": False, "status": "DISCOVERY_ERROR", "error": str(exc)[:240]}
        return {
            "available": True,
            "agenthub_root": str(Path(agenthub_root).resolve()),
            "clients": {
                cid: {"available": c.get("available"), "status": c.get("status")}
                for cid, c in (caps.get("clients") or {}).items()
            },
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "agenthub_root": str(agenthub_root),
            "error": f"{type(exc).__name__}: {exc}",
        }


def select_subtask_executor(
    subtask: Dict[str, Any],
    route: Dict[str, Any],
    execution_backend: str,
    *,
    is_critical: bool = False,
    external_workers: Optional[List[str]] = None,
    codex_allowed: bool = False,
) -> Dict[str, Any]:
    """Decide whether a leaf subtask runs on native Antigravity or external AgentHub.

    Policy:
      - High-risk tasks or security-critical steps stay on native Antigravity ("native")
        when execution_backend == "hybrid".
      - Read-only / test_authoring / document_work / simple / normal subtasks in "hybrid"
        can be offloaded to external AgentHub workers (e.g., doubao, local, agy CLI).
      - "agenthub" backend routes all leaf subtasks through AgentHub Controller.
      - Never allows recursive multi-layer planning (allow_sub_planning=False).
      - ``codex_allowed=False`` removes Codex from routing; this is the H01
        authorization gate, not a Hybrid allow override.
    """
    backend = str(execution_backend or "antigravity_native").lower()
    if backend == "antigravity_native":
        return {"channel": "native", "agent": "antigravity", "reason": "native_backend_default"}

    explicit_agent = str(subtask.get("agent") or "").strip().lower()
    if (explicit_agent and explicit_agent != "native"
            and not (explicit_agent == "codex" and codex_allowed)
            and not _worker_is_authorized(explicit_agent)):
        return {
            "channel": "native", "agent": "antigravity",
            "reason": "GLOBAL_FORBID_OVERRIDES_HYBRID_ALLOW",
            "requested_agent": explicit_agent,
        }
    role = str(subtask.get("role") or "implement").strip().lower()
    task_type = str(subtask.get("task_type") or "").strip().lower()
    goal_low = str(subtask.get("goal") or "").lower()
    risk = str(route.get("risk") or "low").lower()

    allowed_workers = list(external_workers if external_workers is not None
                           else ["codex", "local", "antigravity"])
    if not codex_allowed:
        allowed_workers = [w for w in allowed_workers if str(w).strip().lower() != "codex"]
        if explicit_agent == "codex":
            explicit_agent = ""

    if backend == "agenthub":
        chosen_agent = explicit_agent or _pick_agenthub_agent(
            role, task_type, goal_low, allowed_workers, codex_allowed=codex_allowed)
        return {
            "channel": "agenthub",
            "agent": chosen_agent,
            "reason": "explicit_agenthub_backend",
            "allow_sub_planning": False,
            "codex_allowed": bool(codex_allowed),
        }

    # Hybrid mode: Leader/Neon plans & reviews natively; offload non-high-risk leaf work
    if explicit_agent == "native":
        return {"channel": "native", "agent": "antigravity", "reason": "explicit_native_subtask"}
    if explicit_agent in ("doubao", "local", "agenthub"):
        target = "doubao" if explicit_agent == "agenthub" else explicit_agent
        return {
            "channel": "agenthub",
            "agent": target,
            "reason": "explicit_external_worker",
            "allow_sub_planning": False,
        }
    if role in ("tests", "test", "build", "verify", "test_authoring") or task_type in (
        "test_authoring", "deterministic"
    ):
        chosen_agent = _pick_agenthub_agent(role, task_type, goal_low, allowed_workers,
                                            codex_allowed=codex_allowed)
        return {"channel": "agenthub", "agent": chosen_agent,
                "reason": "hybrid_local_validation_default", "allow_sub_planning": False}
    if risk == "high" and not subtask.get("read_only"):
        return {"channel": "native", "agent": "antigravity", "reason": "high_risk_stays_native"}
    if role in ("complex_coding", "architect", "plan") or is_critical:
        return {"channel": "native", "agent": "antigravity", "reason": "critical_or_architect_stays_native"}
    if role in ("verify", "summarize", "analyze") or task_type in (
        "document_work", "deterministic"
    ):
        chosen_agent = _pick_agenthub_agent(role, task_type, goal_low, allowed_workers,
                                            codex_allowed=codex_allowed)
        return {
            "channel": "agenthub",
            "agent": chosen_agent,
            "reason": "hybrid_offload_leaf_role",
            "allow_sub_planning": False,
        }
    if not subtask.get("read_only") and any(k in goal_low for k in ("test", "unittest", "doc", "readme", "测试", "文档")):
        chosen_agent = _pick_agenthub_agent(role, task_type, goal_low, allowed_workers,
                                            codex_allowed=codex_allowed)
        return {
            "channel": "agenthub",
            "agent": chosen_agent,
            "reason": "hybrid_offload_bulk_test_or_doc",
            "allow_sub_planning": False,
        }
    if role in ("implement", "repair", "code"):
        chosen_agent = _pick_agenthub_agent(role, task_type, goal_low, allowed_workers,
                                            codex_allowed=codex_allowed)
        return {"channel": "agenthub", "agent": chosen_agent,
                "reason": "hybrid_codex_ordinary_implementation", "allow_sub_planning": False}
    return {"channel": "native", "agent": "antigravity", "reason": "hybrid_critical_native"}


def _worker_is_authorized(worker: str) -> bool:
    """Ask the one authoritative policy; never let a Hybrid allow win.

    ``security.forbid_codex`` blocks implicit Token-Saver selection. The
    explicitly authorized Controller handoff is admitted separately only after
    the per-run approval and H01 checks; its allow flag/list alone is not enough.
    If the policy module cannot be imported, the gate fails closed rather than
    defaulting to an allow.
    """
    name = str(worker or "").strip().lower()
    try:
        from personal import authorization

        result = authorization.decide(
            client=name, origin="token_saver", entrypoint="hybrid",
            model=None, allow_deferred_model=True)
        return bool(result["allowed"])
    except Exception:
        return name == "local"


def _pick_agenthub_agent(
    role: str,
    task_type: str,
    goal_low: str,
    external_workers: Optional[List[str]] = None,
    *, codex_allowed: bool = False,
) -> str:
    allowed = [w.lower() for w in (external_workers if external_workers is not None
                                    else ["codex", "local", "antigravity"])]
    allowed = [w for w in allowed if (w == "codex" and codex_allowed)
               or _worker_is_authorized(w)]
    if not allowed:
        allowed = ["local"]
    if role in ("verify", "summarize", "analyze", "requirements", "import_audit") or task_type == "deterministic":
        return "local" if "local" in allowed else allowed[0]
    if role in ("tests", "test", "build", "verify", "test_authoring"):
        return "local" if "local" in allowed else allowed[0]
    if any(k in goal_low for k in ("test", "unittest", "测试", "回归", "build", "构建")):
        return "local" if "local" in allowed else allowed[0]
    if role in ("implement", "repair", "code", "complex_coding") and "codex" in allowed:
        return "codex"
    if (
        role in ("tests", "test_authoring")
        or task_type in ("test_authoring", "document_work")
        or any(k in goal_low for k in ("test", "unittest", "doc", "readme", "测试", "文档"))
    ):
        if "doubao" in allowed:
            return "doubao"
    for cand in ("codex", "local", "antigravity", "doubao"):
        if cand in allowed:
            return cand
    return allowed[0] if allowed else "local"


def _subtask_expected_artifacts(subtask: Dict[str, Any], index: int) -> List[str]:
    role = str(subtask.get("role") or "implement").strip().lower()
    explicit = [str(p).strip().replace("\\", "/") for p in (subtask.get("expected_artifacts") or []) if str(p).strip()]
    owned = [str(p).strip().replace("\\", "/") for p in (subtask.get("owned_paths") or []) if str(p).strip()]
    files = [p for p in owned if p != "." and not p.endswith("/") and "." in Path(p).name]
    contract = _artifact_contract()
    if contract is not None:
        if explicit:
            return contract.validate_expected_artifacts(role, explicit, files)
        if files:
            return contract.validate_expected_artifacts(role, files, files)
    elif explicit:
        return explicit
    elif files:
        return files
    if role in {"implement", "repair", "code", "complex_coding", "test_authoring",
                "test", "tests"}:
        raise ValueError("ARTIFACT_CONTRACT_REQUIRED: code tasks need expected_artifacts or file owned_paths")
    sid = str(subtask.get("id") or f"sub_{index + 1}").strip().replace(" ", "_")
    return [f"results/ts_{sid}_output.md"]


def _subtask_to_step_spec(
    subtask: Dict[str, Any],
    index: int,
    *,
    chosen_agent: str,
    criteria: List[str],
    route: Dict[str, Any],
    compact_prompt: str,
) -> Dict[str, Any]:
    raw_id = str(subtask.get("id") or f"TS-{index + 1:02d}").strip()
    step_id = raw_id if raw_id.upper().startswith("STEP-") else f"TS-{index + 1:02d}"
    role = str(subtask.get("role") or ("tests" if "test" in str(subtask.get("goal") or "").lower() else "implement"))
    if role not in ("requirements", "implement", "tests", "test", "build", "verify", "review", "summarize", "repair", "complex_coding", "test_authoring", "code"):
        role = "implement"
    model = subtask.get("model")
    if not model and chosen_agent == "antigravity":
        model = "gemini-4-neon-high" if route.get("risk") == "high" else "gemini-4-hydrogen-medium"
    return {
        "step_id": step_id,
        "title": str(subtask.get("goal") or step_id)[:80],
        "agent": chosen_agent,
        "role": role,
        "model": model,
        "reasoning_effort": subtask.get("reasoning_effort"),
        "depends_on": list(subtask.get("depends_on") or []),
        "expected_artifacts": _subtask_expected_artifacts(subtask, index),
        "prompt": compact_prompt,
    }


def _safe_fallback_resolver(ctl, agenthub_root: str, project: Path):
    """Resolve only explicitly enabled and currently verified TASK43 clients."""
    try:
        project_policy = project / ".agenthub_personal" / "task45_worker_policy.json"
        policy_path = project_policy if project_policy.is_file() else Path(agenthub_root) / "config" / "worker_policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        project = str(policy.get("default_project") or "task45")
        project_cfg = (policy.get("projects") or {}).get(project, {})
        order = policy.get("defaults", {}).get("fallback_order") or []
        caps = ctl.client_capabilities(include_models=False).get("clients") or {}
    except Exception:
        return lambda _record: None

    def resolve(_record):
        for client in order:
            client = str(client).lower()
            cfg = project_cfg.get(client) or {}
            cap = caps.get(client) or {}
            verified = (cap.get("real_client_status") == "VERIFIED"
                        or str(cap.get("real_request_status") or "").startswith("VERIFIED"))
            if cfg.get("enabled") is True and cfg.get("verified") is True and cap.get("available") is True and verified:
                return client
        return None
    return resolve


def _apply_result_contract(
    spec: Dict[str, Any],
    item: Dict[str, Any],
    *,
    launched: bool,
    evidence: str = "",
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Attach code-artifact and H02 budget-status checks to a result item."""
    contract = _artifact_contract()
    status = str(item.get("status") or "").upper()
    if status in ("DONE", "COMPLETED", "PASS", "SUCCESS") and contract is not None:
        ok, reason = contract.result_has_code_evidence(
            spec.get("role"),
            spec.get("expected_artifacts") or [],
            item.get("files_modified") or [],
            project_root=project_root,
        )
        if not ok:
            item = dict(item)
            item["status"] = "BLOCKED"
            item["reason_code"] = "ARTIFACT_CONTRACT_VIOLATION"
            item["artifact_contract"] = reason
            item["summary"] = "%s | %s" % (item.get("summary") or "", reason)
    budget = _budget_bridge()
    if budget is not None:
        item["budget_lifecycle"] = budget.classify_result(
            item.get("status"),
            item.get("reason_code") or "",
            launched=launched,
            evidence=evidence,
            artifacts=item.get("files_modified") or [],
        )
    return item


def execute_subtasks_via_agenthub(
    *,
    workdir: Path,
    task_text: str,
    subtasks: List[Dict[str, Any]],
    criteria: List[str],
    route: Dict[str, Any],
    agenthub_root: str = DEFAULT_AGENTHUB_ROOT,
    agenthub_project: Optional[str] = None,
    chosen_agents: Optional[Dict[str, str]] = None,
    max_handoff_chars: int = 2400,
    timeout_sec: int = 300,
    custom_executor: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    sync_sessions: bool = False,
) -> Dict[str, Any]:
    """Execute leaf subtasks via AgentHub Controller with compact handoffs & honest telemetry.

    Cost notes (RC1.2):
      * post-dispatch reads state exactly once; ``ctl.summarize`` and the extra
        state load inside session-index sync are no longer on the hot path.
      * session resume is chosen only when its character estimate beats a
        compact fresh session; the choice is reported, never assumed.
      * every leaf is checked for recursion and code-artifact delivery.
    """
    t0 = time.monotonic()
    ctl, handoff_mod, sess_mod = _ensure_agenthub_import(agenthub_root)

    # Keep AgentHub state inside workdir (never escape into frozen V1.3 release)
    if agenthub_project:
        proj_dir = Path(agenthub_project).resolve()
    elif (workdir / ".agenthub_personal" / "state.json").is_file():
        proj_dir = workdir.resolve()
    else:
        proj_dir = workdir.resolve()

    init_result = ctl.project_init(proj_dir, task_text)
    if not init_result.get("ok"):
        return {"exec_outputs": [{"status": "BLOCKED", "summary": "AgentHub project initialization failed",
                                  "files_modified": []}], "handoff_metrics": [], "step_ids": [],
                "agenthub_summary": init_result, "session_refs": [],
                "session_strategy": {"choice": "fresh", "reason_code": "NO_PROJECT"},
                "metrics": {"summarize_calls": 0, "state_loads_after_dispatch": 0,
                            "session_sync_calls": 0, "log_files_read": 0}}
    fresh_project = not init_result.get("already_initialized", False)
    try:
        from personal.controller.task45_tools import write_project_mcp_config
        write_project_mcp_config(proj_dir)
    except Exception:
        # MCP config is a convenience; a missing writer must not block dispatch.
        pass
    (proj_dir / "inputs").mkdir(parents=True, exist_ok=True)
    contract_path = proj_dir / "inputs" / "contract.md"
    if not contract_path.is_file():
        lines = [
            "# Token-Saver External AgentHub Contract",
            "",
            f"Goal: {task_text}",
            "",
            "Acceptance Criteria:",
            *[f"- {c}" for c in criteria],
            "",
            "Rule: Leaf execution only (allow_sub_planning=false). Do not duplicate history.",
        ]
        contract_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    specs: List[Dict[str, Any]] = []
    handoff_records: List[Dict[str, Any]] = []
    state_before = ctl.core.load_state(proj_dir)
    session_mod = _session_cost()
    if session_mod is not None:
        session_choice = session_mod.choose_session_strategy(
            proj_dir, fresh_chars=max_handoff_chars,
            entries=_session_entries_from_state(state_before))
    else:
        session_choice = {
            "schema": "agenthub.token-saver.session-strategy/1",
            "choice": "fresh",
            "reason_code": "SESSION_COST_MODULE_MISSING",
            "basis": "CHARS_PROXY_NOT_TOKENS",
        }
    # A new project has a placeholder DAG; replace it with these explicit tasks.
    # Existing projects are append-only and must retain their original steps.
    existing_ids = set() if fresh_project else {s["step_id"] for s in state_before.get("steps") or []}
    seq_offset = len(existing_ids)

    generated_ids = {
        str(st.get("id") or f"sub_{idx + 1}"): f"TS-{seq_offset + idx + 1:02d}"
        for idx, st in enumerate(subtasks)
    }
    for idx, st in enumerate(subtasks):
        assert_leaf_subtask(st, idx)
        st_id = str(st.get("id") or f"sub_{idx + 1}")
        agent = (chosen_agents or {}).get(st_id) or _pick_agenthub_agent(
            str(st.get("role") or "implement"),
            str(st.get("task_type") or ""),
            str(st.get("goal") or "").lower(),
        )
        step_id = f"TS-{seq_offset + idx + 1:02d}"
        dependencies = [generated_ids.get(str(dep), str(dep)) for dep in (st.get("depends_on") or [])]
        temp_step = {
            "step_id": step_id,
            "role": st.get("role") or "implement",
            "agent": agent,
            "model": st.get("model") or "",
            "title": str(st.get("goal") or step_id)[:80],
            "custom_prompt": str(st.get("goal") or task_text),
            "depends_on": dependencies,
            "inputs": list(st.get("owned_paths") or []),
            "expected_artifacts": _subtask_expected_artifacts(st, idx),
            "acceptance_criteria": list(criteria),
        }
        hoff = handoff_mod.build_worker_handoff(proj_dir, temp_step, max_chars=max_handoff_chars, planning_depth=1)
        handoff_records.append({"subtask_id": st_id, "step_id": step_id, **hoff["metrics"]})
        compact_prompt = handoff_mod.format_worker_prompt(hoff)
        spec = _subtask_to_step_spec(
            st,
            seq_offset + idx,
            chosen_agent=agent,
            criteria=criteria,
            route=route,
            compact_prompt=compact_prompt,
        )
        spec["step_id"] = step_id
        spec["depends_on"] = dependencies
        spec["inputs"] = list(st.get("owned_paths") or [])
        spec["acceptance_criteria"] = list(criteria)
        if (str(agent).lower() == "antigravity"
                and session_choice.get("choice") == "resume"
                and session_choice.get("step_id")
                and session_choice["step_id"] in {s.get("step_id") for s in state_before.get("steps") or []}):
            spec["session_from"] = session_choice["step_id"]
        specs.append(spec)

    if custom_executor is not None:
        # Deterministic test hook (no real subprocess spawn)
        exec_outputs: List[Dict[str, Any]] = []
        for spec, hoff in zip(specs, handoff_records):
            res = custom_executor({"project": str(proj_dir), "spec": spec, "handoff": hoff})
            if not isinstance(res, dict):
                res = {"status": "BLOCKED", "summary": "custom executor returned non-dict",
                       "files_modified": []}
            exec_outputs.append(_apply_result_contract(
                spec, res, launched=False,
                evidence="custom_executor deterministic hook",
                project_root=proj_dir,
            ))
        return {
            "exec_outputs": exec_outputs,
            "handoff_metrics": handoff_records,
            "step_ids": [s["step_id"] for s in specs],
            "agenthub_summary": {"mode": "custom_executor",
                                 "duration_ms": int((time.monotonic() - t0) * 1000)},
            "session_refs": [],
            "session_strategy": session_choice,
            "metrics": {
                "summarize_calls": 0,
                "state_loads_after_dispatch": 0,
                "session_sync_calls": 0,
                "log_files_read": 0,
                "mode": "custom_executor",
            },
        }

    try:
        create_res = ctl.task_create(proj_dir, specs, replace=fresh_project, auto_assign=False)
    except (KeyError, ValueError) as exc:
        create_res = {"ok": False, "error": f"Controller rejected existing task state: {exc}"}
    if not create_res.get("ok"):
        return {
            "exec_outputs": [{
                "status": "BLOCKED",
                "summary": f"AgentHub task_create failed: {create_res.get('error')}",
                "files_modified": [],
            }],
            "handoff_metrics": handoff_records,
            "step_ids": [],
            "agenthub_summary": create_res,
            "session_refs": [],
            "session_strategy": session_choice,
            "metrics": {"summarize_calls": 0, "state_loads_after_dispatch": 0,
                        "session_sync_calls": 0, "log_files_read": 0},
        }

    step_ids = [s["step_id"] for s in specs]
    # Same integrated tree: TASK42 bounded diagnosis/repair around the TASK43
    # Controller dispatch. The native Antigravity backend remains selectable.
    from personal.controller.execution import dispatch_with_repair
    disp = dispatch_with_repair(ctl, proj_dir, wait=True, step_ids=step_ids,
                                timeout=timeout_sec,
                                fallback_resolver=_safe_fallback_resolver(ctl, agenthub_root, proj_dir))
    # RC1.2 cost cut: one state read after dispatch, no ctl.summarize() and no
    # automatic session-index sync (each of those previously read state again).
    state_after = ctl.core.load_state(proj_dir)
    summary = _compact_summary(state_after)
    steps_by_id = {s["step_id"]: s for s in state_after.get("steps") or []}
    session_sync_calls = 0
    if sync_sessions:
        sess_mod.sync_from_project_state(proj_dir)
        sess_list = sess_mod.list_client_sessions(proj_dir).get("entries") or []
        session_sync_calls = 1
    else:
        sess_list = _session_refs_from_state(state_after)

    exec_outputs = []
    for spec in specs:
        s_row = steps_by_id.get(spec["step_id"], {})
        st_status = str(s_row.get("status") or "UNKNOWN")
        mapped_status = "DONE" if st_status == "COMPLETED" else "BLOCKED"
        arts = [str(a.get("path")) for a in (s_row.get("artifacts") or []) if a.get("path") and not a.get("missing")]
        launched = bool(
            s_row.get("run_id")
            or s_row.get("antigravity_session_id")
            or s_row.get("started_at")
            or s_row.get("attempt_history")
        )
        out_item: Dict[str, Any] = {
            "status": mapped_status,
            "reason_code": str(s_row.get("reason_code") or ""),
            "summary": (
                f"[{s_row.get('agent')}] {spec['step_id']} -> {st_status}"
                + (f" ({s_row.get('reason_code')})" if s_row.get("reason_code") else "")
            ),
            "files_modified": arts,
            "agenthub_step_id": spec["step_id"],
            "agenthub_status": st_status,
            "agenthub_agent": s_row.get("agent"),
            "agenthub_model_observed": s_row.get("model_observed") or "UNKNOWN",
            "agenthub_session_id": s_row.get("antigravity_session_id") or "",
            "duration_seconds": (s_row.get("metrics") or {}).get("duration_seconds"),
        }
        toks = s_row.get("tokens")
        if isinstance(toks, dict):
            out_item["usage"] = toks
        out_item = _apply_result_contract(
            spec, out_item,
            launched=launched,
            evidence="controller step %s status=%s" % (spec["step_id"], st_status),
            project_root=proj_dir,
        )
        exec_outputs.append(out_item)

    return {
        "exec_outputs": exec_outputs,
        "handoff_metrics": handoff_records,
        "step_ids": step_ids,
        "agenthub_summary": summary,
        "dispatch": disp,
        "session_refs": sess_list[:10],
        "session_strategy": session_choice,
        "metrics": {
            "summarize_calls": 0,
            "state_loads_after_dispatch": 1,
            "session_sync_calls": session_sync_calls,
            "log_files_read": 0,
            "mode": "controller",
        },
        "duration_ms": int((time.monotonic() - t0) * 1000),
    }
