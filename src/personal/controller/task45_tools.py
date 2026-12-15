# -*- coding: utf-8 -*-
"""TASK45 Controller extensions, merged into the product MCP server.

The base Controller (``personal.controller.mcp_server``) owns the 13 original
tools.  This module adds the five TASK45 tools and upgrades three existing tools
with worker routing, bounded repair and the TASK46 capability view.  It never
loads a module from another checkout: everything is resolved inside this
distribution.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
for _path in (str(_ROOT),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from personal.controller import controller as API  # noqa: E402

EXTRA_TOOLS: list[dict[str, Any]] = [
    {"name": "agenthub_project_init",
     "description": ("Initialize an AgentHub project. `workspace` is the real code "
                     "project; state/artifacts live in `state_root` (default "
                     "<AGENTHUB_DATA_DIR>/projects/<project>). Returns project_id, "
                     "canonical state_root and workspace_root; re-running is idempotent."),
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string", "description": "short name -> <data>/projects/<name>"},
         "goal": {"type": "string"},
         "workspace": {"type": "string", "description": "absolute code project directory"},
         "display_name": {"type": "string"},
         "state_root": {"type": "string", "description": "explicit state directory"},
         "authorize_external": {"type": "boolean"}},
         "required": ["goal"]}},
    {"name": "agenthub_project_locate",
     "description": "Find projects by project_id / short name / alias / registered path.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                     "required": ["query"]}},
    {"name": "agenthub_project_identity",
     "description": "Return the canonical identity (project_id, state_root, workspace_root) for one project reference.",
     "inputSchema": {"type": "object", "properties": {"project": {"type": "string"}},
                     "required": ["project"]}},
    {"name": "agenthub_project_register",
     "description": ("Register an existing (external or legacy) project in place. External "
                     "projects require `authorize: true`. Registration grants identity only, "
                     "not file access."),
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string"},
         "state_root": {"type": "string"},
         "workspace": {"type": "string"},
         "display_name": {"type": "string"},
         "short_name": {"type": "string"},
         "authorize": {"type": "boolean"},
         "origin": {"type": "string"},
         "note": {"type": "string"}},
         # AD06/B6: "one of state_root/project" is expressible in JSON Schema.
         "anyOf": [{"required": ["project"]}, {"required": ["state_root"]}]}},
    {"name": "agenthub_project_migrate",
     "description": ("Preview / apply / roll back a state-root move for a legacy project. "
                     "`apply` requires approve=true and the approval_token from preview."),
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string"},
         "action": {"type": "string", "enum": ["preview", "apply", "rollback"]},
         "approval_token": {"type": "string"},
         "approve": {"type": "boolean"},
         "delete_copy": {"type": "boolean"}},
         "required": ["project"]}},
    {"name": "agenthub_get_status_batch",
     "description": "Query compact Controller status for several projects.",
     "inputSchema": {"type": "object", "properties": {
         "projects": {"type": "array", "items": {"type": "string"}},
         "brief": {"type": "boolean"}}, "required": ["projects"]}},
    {"name": "agenthub_read_memory",
     "description": "Read compact project memory through the MemoryHook.",
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string"}, "query": {"type": "string"},
         "limit": {"type": "integer"}}, "required": ["project"]}},
    {"name": "agenthub_get_execution_evidence",
     "description": "Read bounded execution evidence by step/attempt reference; full logs are never returned by default.",
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string"}, "step_id": {"type": "string"},
         "attempt": {"type": "integer"},
         "kind": {"type": "string",
                  "enum": ["summary", "stdout", "stderr", "codex_message"]},
         "max_chars": {"type": "integer"}},
         "required": ["project", "step_id", "attempt"]}},
]


def _project(value: str) -> Path:
    return API._proj(value)


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": False,
    }


def _fail(code: str, message: str) -> dict[str, Any]:
    payload = {"ok": False, "error": {"code": code, "message": message}}
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": True,
    }


def _codex_caps(project: str | Path | None = None) -> dict[str, Any]:
    """One capability view, served by the same bounded Codex state cache.

    H05: when the project policy disables Codex, never spawn a Codex probe.
    Provider discovery never queries CLI authentication state; a disabled
    worker needs no runtime probe to be reported as disabled.
    """
    anchor = Path(project).resolve() if project else _ROOT
    policy_path = anchor / ".agenthub_personal" / "worker_policy.json"
    if not policy_path.is_file():
        policy_path = _ROOT / "config" / "worker_policy.json"
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
        project_key = str(policy.get("default_project") or "agenthub")
        project_policy = (policy.get("projects") or {}).get(project_key) or {}
        codex_policy = project_policy.get("codex") or {}
        if codex_policy.get("enabled") is not True:
            return {"codex": {
                "client_id": "codex",
                "available": False,
                "verified": False,
                "enabled": False,
                "status": "DISABLED_BY_POLICY",
                "real_request_status": "DISABLED_BY_POLICY",
                "adapter_stage": "H05_NO_RECURSIVE_CODEX_WORKER",
                "subscription_status": codex_policy.get("subscription_status"),
                "block_reason": "Codex worker disabled by project worker policy",
                "capability_snapshot_at": None,
                "snapshot_fresh": False,
                "evidence": [],
            }}
    except (OSError, ValueError):
        pass
    from personal.workers import codex_bridge

    state = codex_bridge.state(anchor)
    codex = dict(state.get("codex_discovery") or {})
    codex.update({
        "available": state.get("available") is True,
        "verified": (state.get("capability", {}).get("entry", {})
                     .get("verified", {}).get("execute") is True),
        "enabled": state.get("gate", {}).get("enabled") is True,
        "subscription_status": state.get("gate", {}).get("subscription_status"),
        "block_reason": state.get("blocker"),
        "capability_snapshot_at": (
            (state.get("capability", {}).get("entry") or {}).get("generated_at")),
        "snapshot_fresh": state.get("capability", {}).get("fresh"),
        "verification_source": state.get("capability", {}).get("source"),
        "ttl_seconds": state.get("ttl_seconds"),
        "evidence": [],
    })
    return {"codex": codex}


def _worker_caps(project: str | Path | None = None) -> dict[str, dict[str, Any]]:
    caps = _codex_caps(project)
    try:
        core_caps = API.client_capabilities(include_models=False).get("clients") or {}
    except Exception:
        core_caps = {}
    for client, record in core_caps.items():
        if client == "local" and "local" not in caps:
            caps[client] = {**record, "verified": record.get("available") is True}
    return caps


def _normalize_specs(project: str, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply routing defaults; an explicit valid worker choice stays intact.

    H05: if every spec already names a concrete worker, return immediately.
    This prevents an all-Local task from probing Codex merely to discard the
    result, and is the first line of defence against a Codex Leader recursively
    starting a Codex Worker.
    """
    if all(str(raw.get("agent") or "").strip().lower() not in {"", "auto"}
           for raw in specs if isinstance(raw, dict)):
        return [dict(raw) for raw in specs]

    from personal.controller.execution import select_worker

    caps = _worker_caps(project)
    policy_path = Path(project).resolve() / ".agenthub_personal" / "worker_policy.json"
    if not policy_path.is_file():
        policy_path = _ROOT / "config" / "worker_policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
    project_key = str(policy.get("default_project") or "agenthub")
    allowed = set((policy.get("projects", {}).get(project_key, {})
                   .get("preferred_clients") or ["codex", "local"]))
    output = []
    for raw in specs:
        spec = dict(raw)
        role = str(spec.get("role") or "implement").lower()
        evidence = {key: spec.get(key) for key in
                    ("test_mode", "run_only", "existing_tests_only", "analysis_mode")
                    if key in spec}
        current = str(spec.get("agent") or "").strip().lower()
        if not current or current == "auto":
            chosen = select_worker(role, allowed=allowed, capabilities=caps,
                                   evidence=evidence)
            spec["agent"] = chosen.get("agent") or (
                "codex" if role in {"implement", "repair", "complex_coding", "code"} else "local")
            spec["task45_assignment"] = chosen.get("reason")
        output.append(spec)
    return output


def _dispatch_one(project: str, *, wait: bool, step_ids: list[str] | None,
                  timeout: int) -> dict[str, Any]:
    from personal.controller.execution import dispatch_with_repair

    return dispatch_with_repair(
        API, project, wait=wait, step_ids=step_ids, timeout=timeout,
        fallback_resolver=lambda record: _safe_fallback(record),
    )


def _safe_fallback(record: dict[str, Any]) -> str | None:
    """Only another enabled+verified mainline worker, only after safe reconcile."""
    from personal.controller.execution import _worker_usable

    try:
        caps = API.client_capabilities(include_models=False).get("clients") or {}
    except Exception:
        return None
    record_project = record.get("project")
    policy_path = ((Path(record_project).resolve()
                    / ".agenthub_personal" / "worker_policy.json")
                   if record_project else _ROOT / "config" / "worker_policy.json")
    if not policy_path.is_file():
        policy_path = _ROOT / "config" / "worker_policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
    project_policy = (policy.get("projects") or {}).get(
        str(policy.get("default_project") or "agenthub"), {})
    if project_policy.get("automatic_fallback") is not True:
        return None
    for client in (policy.get("defaults", {}).get("fallback_order") or []):
        client = str(client).lower()
        if client == "codex":
            continue
        configured = project_policy.get(client) or {}
        if configured.get("enabled") is not True or configured.get("verified") is not True:
            continue
        cap = caps.get(client) or {}
        if cap.get("real_client_status") == "VERIFIED" or str(
                cap.get("real_request_status", "")).startswith("VERIFIED"):
            if cap.get("available") is True and _worker_usable(cap):
                return client
    return None


def _brief_dispatch(result: dict[str, Any], project: str) -> dict[str, Any]:
    summary = API.summarize(project)
    state = API.status(project, brief=True)
    return {
        "ok": bool(result.get("ok")), "project": str(_project(project)),
        "run_id": (result.get("run") or {}).get("run_id"),
        "finished": (result.get("wait") or {}).get("finished"),
        "status": state.get("counts"), "summary": summary,
        "recovery": result.get("task45_recovery"),
        "next_action": ("retrieve artifacts by reference"
                        if summary.get("artifacts_total")
                        else "inspect status"),
    }


def _execution_record(project: Path, step_id: str, attempt: int) -> dict[str, Any] | None:
    from personal.controller.execution import load_worker_record

    record = load_worker_record(project, step_id, attempt)
    if record is not None:
        return record
    # H05: Local steps are executed through PersonalLocalHostBroker and write
    # their evidence under <data root>/workers/evidence, not task45_worker_runs.
    # V08: resolve through personal.runtime so an external AGENTHUB_DATA_DIR is
    # honoured; the old hard-coded program-root path made every Local lookup
    # return "not found".
    from personal import runtime as _runtime
    base = (_runtime.workers_root() / "evidence").resolve()
    if not base.is_dir():
        return None
    candidates = []
    for state_path in base.glob("*/state.json"):
        try:
            document = json.loads(state_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        identity = document.get("identity") or {}
        if str(identity.get("step_id") or "") != step_id:
            continue
        request = ((document.get("prepared") or {}).get("launch_request")
                   or (document.get("prepared") or {}).get("request") or {})
        artifact_root = str(request.get("artifact_root") or "")
        cwd = str(request.get("cwd") or "")
        leader_task = str(identity.get("leader_task_id") or "")
        anchored = artifact_root or cwd
        # V08: Local workers run inside an isolated
        # <data>/workers/runs/runs/<run>/work directory, so artifact_root is
        # never the project path. Match on the leader task id (which embeds the
        # project name) first, then fall back to the artifact root.
        if project.name and project.name in leader_task:
            pass
        elif anchored:
            if Path(anchored).resolve() != Path(project).resolve():
                continue
        elif project.name not in leader_task:
            continue
        try:
            stamp = state_path.parent.stat().st_mtime
        except OSError:
            stamp = 0.0
        candidates.append((stamp, state_path.parent, document))
    if not candidates:
        return None
    _, evidence_dir, document = max(candidates, key=lambda item: item[0])
    outcome = document.get("outcome") or {}
    launch = document.get("launch") or {}
    artifacts = []
    for item in outcome.get("artifacts") or []:
        path = str(item.get("path") or "")
        digest = item.get("sha256")
        if path and isinstance(digest, str):
            artifacts.append({"path": path, "sha256": digest, "verified": True})
    return {
        "schema": "agenthub.h05.local-evidence/1",
        "status": document.get("status"),
        "reason_code": document.get("reason_code") or "OK",
        "reason_detail": document.get("detail"),
        "artifacts": artifacts,
        "launch_fact": launch.get("launch_fact") or {},
        "outcome_fact": outcome,
        "evidence_ref": "local-evidence://%s" % evidence_dir.name,
        "duration_seconds": None,
        "_local_evidence_dir": str(evidence_dir),
    }


def _read_evidence(args: dict[str, Any]) -> dict[str, Any]:
    proj = _project(args["project"])
    step_id = str(args["step_id"])
    attempt = max(0, int(args["attempt"]))
    kind = str(args.get("kind") or "summary")
    limit = max(200, min(8000, int(args.get("max_chars") or 2000)))
    record = _execution_record(proj, step_id, attempt)
    if record is None:
        return {"ok": False, "error": "execution evidence not found",
                "step_id": step_id, "attempt": attempt}
    if kind == "summary":
        keep = ("schema", "status", "reason_code", "reason_detail", "session_id",
                "model_id", "usage", "launch_started", "launch_id", "artifacts",
                "artifacts_before", "artifacts_after", "input_sha256",
                "evidence_ref", "duration_seconds")
        launch_fact = record.get("launch_fact") if isinstance(
            record.get("launch_fact"), dict) else {}
        outcome_fact = record.get("outcome_fact") if isinstance(
            record.get("outcome_fact"), dict) else {}
        summary_record = {key: record.get(key) for key in keep if key in record}
        if launch_fact:
            summary_record["launch_fact"] = {
                key: launch_fact.get(key)
                for key in ("launch_id", "pid", "started", "started_at",
                            "fact_sha256", "verified") if key in launch_fact}
        if outcome_fact:
            summary_record["outcome_fact"] = {
                key: outcome_fact.get(key)
                for key in ("state", "status", "exit_code", "returncode",
                            "fact_sha256", "verified") if key in outcome_fact}
        return {"ok": True, "step_id": step_id, "attempt": attempt,
                "record": summary_record}
    run_root_raw = record.get("task46_run_root")
    local_evidence_raw = record.get("_local_evidence_dir")
    if local_evidence_raw:
        from personal import runtime as _runtime
        evidence_root = Path(local_evidence_raw).resolve()
        allowed_root = (_runtime.workers_root() / "evidence").resolve()
        if not evidence_root.is_relative_to(allowed_root):
            return {"ok": False, "error": "evidence reference outside distribution"}
        files = {"stdout": evidence_root / "stdout.log",
                 "stderr": evidence_root / "stderr.log",
                 "codex_message": evidence_root / "codex_last_message.json"}
    elif run_root_raw:
        run_root = Path(run_root_raw).resolve()
        allowed_root = (proj / ".agenthub_personal" / "task45_worker_runs"
                        / step_id / "worker_state" / "runs").resolve()
        if not run_root.is_relative_to(allowed_root):
            return {"ok": False, "error": "evidence reference outside project"}
        evidence_root = run_root
        files = {"stdout": run_root / "stdout.log",
                 "stderr": run_root / "stderr.log",
                 "codex_message": run_root / "work" / "codex_last_message.json"}
    else:
        build_root = (proj / ".agenthub_personal" / "task45_worker_runs"
                      / step_id / ("build_attempt_%02d" % attempt)).resolve()
        allowed_root = (proj / ".agenthub_personal" / "task45_worker_runs"
                        / step_id).resolve()
        if not build_root.is_relative_to(allowed_root):
            return {"ok": False, "error": "evidence reference outside project"}
        evidence_root = build_root
        files = {"stdout": build_root / "00.stdout.log",
                 "stderr": build_root / "00.stderr.log"}
    path = files.get(kind)
    if path is None or not path.is_file() or path.is_symlink():
        return {"ok": False, "error": "requested evidence is unavailable", "kind": kind}
    if not path.resolve().is_relative_to(evidence_root):
        return {"ok": False, "error": "unsafe evidence path"}
    file_size = path.stat().st_size
    with path.open("rb") as stream:
        stream.seek(max(0, file_size - limit * 4))
        text = stream.read().decode("utf-8", errors="replace")[-limit:]
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"ok": True, "kind": kind,
            "path_ref": "task45://%s/%02d/%s" % (step_id, attempt, kind),
            "sha256": digest.hexdigest(), "truncated": file_size > limit,
            "text": text}


def _resolver():
    from agenthub_project_identity import Resolver
    return Resolver()


def _identity_error(exc: Exception) -> dict[str, Any]:
    from agenthub_project_identity import errors as identity_errors
    if isinstance(exc, identity_errors.IdentityError):
        payload = {"ok": False, "error": str(exc), "code": exc.code, "detail": exc.detail}
    else:
        payload = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                   "code": "E_UNEXPECTED", "detail": {}}
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "structuredContent": payload, "isError": True}


def _project_init(args: dict[str, Any]) -> dict[str, Any]:
    project = args.get("project") or None
    workspace = args.get("workspace") or None
    goal = str(args.get("goal") or "")
    if not project and not workspace and not args.get("state_root"):
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", goal)[:40].strip("-._") or "project"
        project = slug
    result = API.project_init(project, goal, workspace=workspace,
                              display_name=args.get("display_name") or None,
                              state_root=args.get("state_root") or None,
                              authorize_external=bool(args.get("authorize_external", False)))
    try:
        write_project_mcp_config(result["state_root"])
    except Exception:  # noqa: BLE001 - config write is a convenience, not the contract
        pass
    return result


def _project_register(args: dict[str, Any]) -> dict[str, Any]:
    from agenthub_project_identity import MissingArgument
    from agenthub_project_identity import paths as _paths
    state_root = args.get("state_root") or args.get("project")
    if not state_root:
        # W08/AD06: the schema now declares the union with anyOf; keep the
        # runtime failure a typed contract error for clients that send neither.
        raise MissingArgument("state_root or project is required")
    text = _paths.clean(state_root)
    if not _paths.is_absolute(text) or _paths.has_separator(text):
        # a bare name is allowed only when it already lives in the projects root
        resolved = _resolver().resolve(text, allow_unregistered_path=True)
        text = resolved["state_root"]
    record = _resolver().register(
        state_root=text, workspace_root=args.get("workspace") or None,
        display_name=args.get("display_name") or None,
        short_name=args.get("short_name") or None,
        authorize=bool(args.get("authorize", False)),
        origin=str(args.get("origin") or "mcp_register"),
        note=args.get("note") or None)
    return {"ok": True, "project": record}


def _project_migrate(args: dict[str, Any]) -> dict[str, Any]:
    from agenthub_project_identity import Migrator
    action = str(args.get("action") or "preview").lower()
    migrator = Migrator(_resolver())
    project = args["project"]
    if action == "preview":
        return migrator.preview(project)
    if action == "apply":
        return migrator.apply(project, approval_token=str(args.get("approval_token") or ""),
                              approve=bool(args.get("approve", False)))
    if action == "rollback":
        return migrator.rollback(project, delete_copy=bool(args.get("delete_copy", False)))
    raise ValueError("unknown action: %s" % action)


def call(name: str, args: dict[str, Any], base: Any) -> tuple[bool, dict[str, Any]]:
    """Handle a TASK45 tool; return (handled, response)."""
    args = args if isinstance(args, dict) else {}
    if name == "agenthub_project_init":
        try:
            return True, _ok(_project_init(args))
        except Exception as exc:  # noqa: BLE001 - identity codes must reach the caller
            return True, _identity_error(exc)
    if name == "agenthub_project_register":
        try:
            return True, _ok(_project_register(args))
        except Exception as exc:  # noqa: BLE001
            return True, _identity_error(exc)
    if name == "agenthub_project_migrate":
        try:
            return True, _ok(_project_migrate(args))
        except Exception as exc:  # noqa: BLE001
            return True, _identity_error(exc)
    if name == "agenthub_project_identity":
        try:
            return True, _ok({"ok": True, "project": API.project_identity(args["project"])})
        except Exception as exc:  # noqa: BLE001
            return True, _identity_error(exc)
    if name == "agenthub_project_locate":
        try:
            located = _resolver().locate(str(args.get("query") or ""))
        except Exception as exc:  # noqa: BLE001
            return True, _identity_error(exc)
        projects = located.get("matches") or []
        return True, _ok({"count": len(projects), "projects": projects,
                          "exact": located.get("exact"), "query": located.get("query")})
    if name == "agenthub_get_status_batch":
        projects = [str(item) for item in (args.get("projects") or [])][:50]
        return True, _ok({"count": len(projects), "results": [
            {"project": str(_project(item)),
             "status": API.status(item, brief=bool(args.get("brief", True)))}
            for item in projects
        ]})
    if name == "agenthub_read_memory":
        from personal.v14 import memory
        proj = _project(args["project"])
        hook = memory.hook_for(proj)
        return True, _ok(hook.recall(str(args.get("query") or ""),
                                     limit=max(1, min(30, int(args.get("limit") or 8)))))
    if name == "agenthub_get_execution_evidence":
        return True, _ok(_read_evidence(args))
    if name == "agenthub_client_capabilities":
        result = API.client_capabilities(include_models=bool(args.get("include_models", False)))
        ext = _codex_caps(args.get("project")).get("codex") or {}
        result.setdefault("clients", {})["codex"] = {
            "client_id": "codex", "available": ext.get("available") is True,
            "verified": ext.get("verified") is True,
            "status": "TASK46_VERIFIED" if ext.get("verified") else "BLOCKED",
            "real_request_status": ext.get("real_request_status") or ext.get("status") or "UNKNOWN",
            "adapter_stage": "TASK46_CODEX_EXEC_VIA_TASK27_HOST_BROKER",
            "subscription_status": ext.get("subscription_status"),
            "block_reason": ext.get("block_reason") or ext.get("blocker"),
            "capability_snapshot_at": ext.get("capability_snapshot_at"),
            "snapshot_fresh": ext.get("snapshot_fresh"),
        }
        return True, _ok(result)
    if name == "agenthub_create_task":
        if args.get("specs"):
            args = dict(args)
            args["specs"] = _normalize_specs(args["project"], list(args["specs"]))
        return False, base.call_tool(name, args)
    if name == "agenthub_dispatch_batch":
        timeout = max(1, min(3600, int(args.get("timeout") or 900)))
        wait = bool(args.get("wait", True))
        if args.get("projects"):
            projects = [str(value) for value in args["projects"]]
            results = [_brief_dispatch(
                _dispatch_one(item, wait=wait, step_ids=None, timeout=timeout), item)
                for item in projects]
            return True, _ok({"ok": all(item.get("ok") for item in results),
                              "count": len(results), "results": results})
        project = args.get("project")
        if not project:
            return True, _fail("INVALID_ARGUMENT", "project or projects is required")
        result = _dispatch_one(project, wait=wait, step_ids=args.get("step_ids"),
                               timeout=timeout)
        return True, _ok(_brief_dispatch(result, project))
    return False, {}


def write_project_mcp_config(project_dir: str | Path, *,
                            python_exe: str | None = None) -> Path:
    proj = Path(project_dir).resolve()
    target = proj / ".agents" / "mcp_config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = {}
    servers = existing.setdefault("mcpServers", {})
    server_py = _ROOT / "src" / "personal" / "controller" / "mcp_server.py"
    if not server_py.is_file():
        server_py = _ROOT / "personal" / "controller" / "mcp_server.py"
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(_ROOT / "src") + os.pathsep + str(_ROOT),
           "AGENTHUB_HOME": str(_ROOT)}
    servers["agenthub-controller"] = {
        "command": python_exe or sys.executable,
        "args": ["-u", str(server_py)],
        "env": env,
    }
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    agy = proj / ".mcp.json"
    agy_existing: dict[str, Any] = {}
    if agy.is_file():
        try:
            agy_existing = json.loads(agy.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            agy_existing = {}
    agy_existing.setdefault("mcpServers", {})["agenthub-controller"] = servers["agenthub-controller"]
    agy.write_text(json.dumps(agy_existing, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    policy_target = proj / ".agenthub_personal" / "worker_policy.json"
    if not policy_target.is_file():
        policy_source = _ROOT / "config" / "worker_policy.json"
        policy = json.loads(policy_source.read_text(encoding="utf-8-sig"))
        project_key = "project-" + hashlib.sha1(str(proj).lower().encode("utf-8")).hexdigest()[:10]
        template = dict(policy.get("projects", {}).get(
            policy.get("default_project") or "agenthub", {}))
        template["project_id"] = str(proj)
        policy["default_project"] = project_key
        policy["projects"] = {project_key: template}
        policy_target.parent.mkdir(parents=True, exist_ok=True)
        policy_target.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
    return target


__all__ = ["EXTRA_TOOLS", "call", "write_project_mcp_config"]
