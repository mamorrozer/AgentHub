# -*- coding: utf-8 -*-
"""AgentHub Controller API: project read, task create, batch dispatch, status,
artifacts, cancel, resume, summarize. All state stays in personal.core state.json."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personal import core, telemetry
from personal.controller import client_adapters, handoff_contract, scheduler, session_index

WORKSPACE = Path(__file__).resolve().parents[3]
STATE_NAME = ".agenthub_personal"
TERMINAL = {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "UNCERTAIN"}
MAX_ARTIFACT_CHARS = 4000
_PROCS: dict[int, subprocess.Popen] = {}
_RUNTIME_IDENTITY: dict | None = None


def data_root() -> Path:
    """Diagnostic surface: controller state is inherited from the one authority."""
    from agenthub_data_root import resolve
    return resolve("controller")


def _runtime_module():
    """N01：版本握手模块；旧安装缺失时返回 None，不阻断控制面。"""
    try:
        from agenthub_runtime import handshake
    except Exception:  # pragma: no cover - 兼容未带 runtime 包的旧发行包
        return None
    return handshake


def runtime_identity(*, fresh: bool = False) -> dict:
    """当前 Controller 进程的产品版本 / 构建号 / 实际加载路径。"""
    global _RUNTIME_IDENTITY
    if _RUNTIME_IDENTITY is not None and not fresh:
        return _RUNTIME_IDENTITY
    helper = _runtime_module()
    if helper is None:
        doc = {"schema": "agenthub.runtime.handshake/1", "component": "controller",
               "status": "UNAVAILABLE", "compatible": True,
               "detail": "运行环境未安装 agenthub_runtime（旧安装）"}
    else:
        doc = helper.hello("controller")
    doc["controller"] = {"file": str(Path(__file__).resolve()),
                         "root": str(WORKSPACE)}
    if not fresh:
        _RUNTIME_IDENTITY = doc
    return doc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolver():
    """U07: the one resolver shared with Panel / CLI / MCP."""
    from agenthub_project_identity import Resolver
    return Resolver()


def project_identity(project) -> dict:
    """Return the canonical identity for any supported project reference."""
    record = _resolver().resolve(project, allow_unregistered_path=True)
    return {"project_id": record["project_id"],
            "display_name": record["display_name"],
            "short_name": record["short_name"],
            "state_root": record["state_root"],
            "workspace_root": record["workspace_root"],
            "kind": record["kind"],
            "registered": record["registered"],
            "resolution": record["resolution"]}


def _proj(project) -> Path:
    """Resolve any reference to the *state root*.

    U07: relative paths are resolved against the AgentHub data root explicitly
    (Panel's documented base), never against the distribution root or the
    process cwd.  A short name resolves to ``<data>/projects/<name>``.
    """
    if isinstance(project, Path):
        if (project / STATE_NAME).exists() or not project.exists():
            return project.resolve()
    from agenthub_project_identity import paths as _paths
    text = _paths.clean(project)
    if isinstance(text, str) and text.startswith("s03-"):
        # AD06/B3: N02 names a project ``s03-prj-...``; map that alias onto the
        # S03 canonical id before resolving, otherwise a tool call carrying the
        # id N02 just printed fails with E_PROJECT_NOT_FOUND.  The alias table is
        # project_bridge's, not a second identity store.
        try:
            from agenthub_integration import project_bridge

            text = project_bridge.from_n02_id(text)
        except Exception:  # noqa: BLE001 - fall through to the resolver's error
            pass
    cwd = None
    if text and not _paths.is_absolute(text) and _paths.has_separator(text):
        cwd = str(_resolver().data_root)
    try:
        record = _resolver().resolve(text, cwd=cwd, allow_unregistered_path=True)
    except Exception as exc:  # noqa: BLE001 - surface the identity code
        code = getattr(exc, "code", "E_PROJECT_IDENTITY")
        raise ValueError("PROJECT_RESOLVE_FAILED[%s]: %s" % (code, exc)) from exc
    return Path(record["state_root"]).resolve()


def _ctl_dir(project: Path) -> Path:
    d = project / STATE_NAME / "controller"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _runs_doc(project: Path) -> dict:
    try:
        return json.loads((_ctl_dir(project) / "runs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"runs": []}


def _save_runs(project: Path, doc: dict) -> None:
    (_ctl_dir(project) / "runs.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    proc = _PROCS.get(int(pid))
    if proc is not None:
        if proc.poll() is None:
            return True
        _PROCS.pop(int(pid), None)
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _active_run(project: Path) -> dict | None:
    for r in reversed(_runs_doc(project)["runs"]):
        if r.get("ended_at") is None and _pid_alive(int(r.get("pid") or 0)):
            return r
    return None


def _counts(state: dict) -> dict:
    c: dict[str, int] = {}
    for s in state.get("steps") or []:
        c[s.get("status")] = c.get(s.get("status"), 0) + 1
    c["total"] = len(state.get("steps") or [])
    return c


def _ledger_budget(project) -> dict:
    """Budget shown to business callers comes from the durable SQLite ledger."""
    from personal import quota
    snap = quota.snapshot(project)
    buckets = [b for b in snap.get("buckets", []) if b.get("client") != "local"]
    if not buckets:
        return {"source": "sqlite_ledger", "limit": 0, "spent": 0,
                "reserved": 0, "remaining": 0, "buckets": []}
    limit = sum(max(0, int(b.get("limit", 0))) for b in buckets)
    spent = sum(int(b.get("spent", 0)) for b in buckets)
    reserved = sum(int(b.get("reserved", 0)) for b in buckets)
    return {"source": "sqlite_ledger", "limit": limit, "spent": spent,
            "reserved": reserved, "remaining": limit - spent - reserved,
            "buckets": buckets}


# ---------------------------------------------------------------- project
def list_projects() -> dict:
    from personal import workbench
    return workbench.list_projects()


def project_read(project, *, with_handoff: bool = False) -> dict:
    p = _proj(project)
    if not (p / STATE_NAME / "state.json").is_file():
        return {"ok": False, "status": "NOT_INITIALIZED", "project": str(p),
                "hint": "call project_init(goal)"}
    state = core.load_state(p)
    out = {
        "ok": True, "schema": "agenthub.controller.project/1", "project": str(p),
        "identity": project_identity(p),
        "goal": state.get("goal", ""), "counts": _counts(state),
        "budget": _ledger_budget(p), "control": state.get("control"),
        "steps": [{"step_id": s["step_id"], "agent": s.get("agent"), "role": s.get("role"),
                   "status": s.get("status"), "depends_on": s.get("depends_on")}
                  for s in state.get("steps") or []],
        "active_run": _active_run(p),
        "resume": session_index.get_resume_plan(p)["can_auto_resume"],
    }
    if with_handoff:
        out["handoff"] = _handoff_pack(p)
    return out


def _handoff_pack(p: Path) -> dict:
    try:
        from personal.v14 import memory as m
        mod = m._load_upstream()
        if mod is not None and hasattr(mod, "build_handoff"):
            pack = mod.build_handoff(str(p), to_model="leader", from_model="controller")
            return {"source": "TASK41", "pack_id": pack.get("pack_id"),
                    "chars": len(pack.get("text", "")), "text": pack.get("text", "")[:3600]}
    except Exception as exc:  # noqa: BLE001
        return {"source": "UNAVAILABLE", "error": f"{type(exc).__name__}: {exc}"}
    return {"source": "UNAVAILABLE"}


def project_init(project=None, goal: str = "", *, workspace=None, display_name=None,
                 state_root=None, authorize_external: bool = False) -> dict:
    """Initialize a project.

    U07 contract:
      * ``workspace`` is the *code* directory and is never used as the state root;
      * ``project`` stays a short name (-> ``<data>/projects/<name>``) or, for
        legacy callers, an explicit directory that becomes both roots;
      * the project is registered before this call returns, and re-running it
        is idempotent (same project_id).
    """
    from agenthub_project_identity import paths as _paths
    r = _resolver()
    short = None
    legacy_inplace = False
    explicit_state = state_root
    resolved_ws = workspace
    if project is not None and explicit_state is None:
        text = _paths.clean(project)
        if _paths.is_absolute(text) or _paths.has_separator(text):
            if workspace is None:
                # legacy caller: the given directory is the project
                legacy_inplace = True
                explicit_state = text
                resolved_ws = None
            else:
                # explicit state directory + separate code workspace
                explicit_state = text
        else:
            short = text

    result = r.init_project(goal=goal, project=short, workspace=resolved_ws,
                            display_name=display_name, state_root=explicit_state,
                            authorize_external=authorize_external or legacy_inplace)
    p = Path(result["state_root"])
    if not result["already_initialized"]:
        try:
            from personal.v14 import memory
            memory.remember(p, "goal", goal)
        except Exception:  # noqa: BLE001 - memory is optional for the control plane
            pass
    return {"ok": True,
            "already_initialized": bool(result["already_initialized"]),
            "project": str(p),
            "project_id": result["project_id"],
            "display_name": result["display_name"],
            "short_name": result["short_name"],
            "state_root": result["state_root"],
            "workspace_root": result["workspace_root"],
            "registered": True,
            "legacy_in_place": legacy_inplace,
            "binding": "state_root" if _paths.norm_key(result["state_root"]) != _paths.norm_key(result["workspace_root"])
            else "in_place"}


# ------------------------------------------------------------------ tasks
def task_create(project, specs: list[dict], *, replace: bool = False, goal: str | None = None,
                auto_assign: bool = False, entrypoint: str = "controller") -> dict:
    """Create tasks (DAG steps). Default appends to the existing DAG."""
    p = _proj(project)
    state = core.load_state(p)
    if any(s["status"] == "RUNNING" for s in state["steps"]):
        return {"ok": False, "error": "RUNNING steps exist; cancel or wait first"}
    if auto_assign:
        specs = _apply_assignment(p, specs, state)
    if replace:
        return {"ok": True, **core.configure_steps(p, specs, goal=goal,
                                                    entrypoint=entrypoint)}
    new = core.build_steps(specs, state.get("goal", ""), entrypoint=entrypoint,
                           project=p)
    have = {s["step_id"] for s in state["steps"]}
    dup = [s["step_id"] for s in new if s["step_id"] in have]
    if dup:
        return {"ok": False, "error": f"duplicate step ids: {dup}"}
    # validate deps/cycle across merged set via build_steps on merged specs
    # Legacy TASK43 steps may omit optional keys; normalize instead of KeyError.
    merged_specs = [{"step_id": s.get("step_id"),
                     "role": s.get("role") or "implement",
                     "agent": s.get("agent"),
                     "model": s.get("model") or None,
                     "reasoning_effort": s.get("reasoning_effort") or None,
                     "depends_on": s.get("depends_on") or [],
                     "expected_artifacts": s.get("expected_artifacts") or [],
                     "title": s.get("title") or s.get("step_id")}
                    for s in state["steps"]] + specs
    try:
        core.build_steps(merged_specs, state.get("goal", ""), entrypoint=entrypoint,
                         project=p)
    except (ValueError, PermissionError) as exc:
        return {"ok": False, "error": str(exc)}
    state["steps"].extend(new)
    state["config"]["agents"] = sorted({s["agent"] for s in state["steps"]})
    core.save_state(p, state)
    core.append_event(p, {"kind": "CONTROLLER_TASKS_CREATED", "steps": [s["step_id"] for s in new]})
    return {"ok": True, "created": [s["step_id"] for s in new], "total": len(state["steps"])}


def _health() -> dict:
    caps = client_adapters.list_client_capabilities(include_models=False)["clients"]
    return caps


def _apply_assignment(p: Path, specs: list[dict], state: dict) -> list[dict]:
    budget = _ledger_budget(p)
    left = int(budget.get("remaining", 0))
    steps_for_cp = [{"step_id": s["step_id"], "depends_on": s.get("depends_on") or [],
                     "role": s.get("role", "implement"), "agent": s.get("agent")} for s in specs]
    plan = scheduler.assign_plan(p, steps_for_cp, _health(), budget_left=left)
    chosen = {d["step_id"]: d for d in plan}
    out = []
    for s in specs:
        d = chosen.get(s["step_id"]) or {}
        s = dict(s)
        if d.get("chosen"):
            s["agent"] = d["chosen"]
            s.setdefault("_assignment", d)
        out.append({k: v for k, v in s.items() if not k.startswith("_")})
    return out


def assignment_preview(project, specs: list[dict]) -> dict:
    p = _proj(project)
    state = core.load_state(p)
    b = _ledger_budget(p)
    left = int(b.get("remaining", 0))
    return {"ok": True, "budget_left": left,
            "assignments": scheduler.assign_plan(p, [dict(s) for s in specs], _health(),
                                                 budget_left=left)}


# --------------------------------------------------------------- dispatch
OFFLINE_AGENTS = {"", "local", "host", "l0", "deterministic"}


def preflight_online_steps(project: Path, state: dict) -> dict:
    """Project an execution-eligibility verdict onto the DAG *before* launch.

    A disabled, unverified or otherwise unauthorised online client is a known
    state, not "still waiting": it is marked BLOCKED with the authorization
    code and detail so no step sits in PENDING forever and no CLI process is
    started for it.  Local (zero-model) steps are never gated here, and this
    function changes no send path: the bridge guard keeps its own hard block.
    """
    completed = {s["step_id"] for s in state["steps"] if s["status"] == "COMPLETED"}
    ready = [s for s in state["steps"]
             if s["status"] == "PENDING"
             and all(dep in completed for dep in s["depends_on"])]
    blocked = []
    for step in ready:
        agent = str(step.get("agent") or "local").strip().lower()
        if agent in OFFLINE_AGENTS:
            continue
        try:
            from personal import authorization
            decision = authorization.evaluate(
                project=project, client=agent, entrypoint="controller",
                role=str(step.get("role") or "execute"),
                model=step.get("model") or None, origin="controller")
        except Exception as exc:  # noqa: BLE001 - a preflight must fail closed
            decision = {"allowed": False, "code": "AUTHORIZATION_UNAVAILABLE",
                        "reason": "authorization preflight failed: %s: %s"
                                  % (type(exc).__name__, exc)}
        if decision.get("allowed"):
            continue
        code = str(decision.get("code") or decision.get("reason_code")
                   or "AUTHORIZATION_DENIED")
        detail = str(decision.get("reason") or decision.get("reason_detail") or code)
        step["status"] = "BLOCKED"
        step["reason_code"] = code
        step["reason_detail"] = ("%s（在线能力预检：未启动任何进程）" % detail)
        step["error"] = step["reason_detail"]
        step["finished_at"] = _now()
        blocked.append({"step_id": step["step_id"], "agent": agent,
                        "reason_code": code, "reason_detail": step["reason_detail"]})
    return {"checked": len(ready), "blocked": blocked,
            "rule": "在线能力不具备执行资格时在启动前标记 BLOCKED，不启动供应商"}


def _dispatch_batch_locked(project, *, wait: bool = False, step_ids: list[str] | None = None,
                   timeout: int = 900) -> dict:
    """Start the DAG (all ready steps, parallel per config). Background by default."""
    p = _proj(project)
    if _active_run(p):
        return {"ok": False, "error": "a dispatch is already running", "run": _active_run(p)}
    state = core.load_state(p)
    if step_ids:  # restrict: park other PENDING steps so they are not launched
        keep = set(step_ids)
        parked = []
        for s in state["steps"]:
            if s["status"] == "PENDING" and s["step_id"] not in keep:
                s["status"] = "PAUSED_BY_CONTROLLER"
                parked.append(s["step_id"])
        core.save_state(p, state)
        core.append_event(p, {"kind": "CONTROLLER_PARKED", "steps": parked})
    state["control"] = {"paused": False, "stop_requested": False}
    core.save_state(p, state)
    # Pre-launch eligibility: a disabled/unverified online client is BLOCKED
    # here, before the runner can spawn a CLI process.  Local steps are untouched.
    preflight = preflight_online_steps(p, state)
    if preflight["blocked"]:
        core.save_state(p, state)
        core.append_event(p, {"kind": "ONLINE_PREFLIGHT_BLOCKED",
                              "steps": preflight["blocked"]})
    completed = {s["step_id"] for s in state["steps"] if s["status"] == "COMPLETED"}
    still_ready = [s for s in state["steps"]
                   if s["status"] == "PENDING"
                   and all(dep in completed for dep in s["depends_on"])]
    if not still_ready:
        # Nothing executable is left; do not start a runner that could only
        # re-park the same steps.
        return {"ok": True, "run": None, "handoffs": [], "preflight": preflight,
                "wait": {"finished": True, **status(p, brief=True)}}
    # compact handoff written per ready step (contract+hashes, no history)
    handoffs = []
    for s in state["steps"]:
        if s["status"] == "PENDING" and all(
                d in {x["step_id"] for x in state["steps"] if x["status"] == "COMPLETED"}
                for d in s["depends_on"]):
            h = handoff_contract.build_worker_handoff(p, s)
            handoffs.append({"step_id": s["step_id"], **h["metrics"]})
    cmd = [sys.executable, "-B", "-X", "utf8", str(WORKSPACE / "src" / "personal" / "cli.py"),
           "--project", str(p), "--json", "run"]
    log = _ctl_dir(p) / f"dispatch_{int(time.time())}.log"
    env = {**os.environ, "PYTHONPATH": str(WORKSPACE), "PYTHONIOENCODING": "utf-8",
           "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
    with log.open("a", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=str(WORKSPACE), stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, creationflags=flags)
    _PROCS[proc.pid] = proc
    run = {"run_id": f"CTL-{int(time.time())}", "pid": proc.pid, "log": str(log),
           "started_at": _now(), "ended_at": None}
    doc = _runs_doc(p)
    doc["runs"] = (doc["runs"] + [run])[-30:]
    _save_runs(p, doc)
    core.append_event(p, {"kind": "CONTROLLER_DISPATCH", "pid": proc.pid, "run_id": run["run_id"]})
    out = {"ok": True, "run": run, "handoffs": handoffs, "preflight": preflight}
    if wait:
        out["wait"] = wait_for(p, timeout=timeout)
    return out


def dispatch_batch(project, *, wait: bool = False, step_ids: list[str] | None = None,
                   timeout: int = 900) -> dict:
    # Publish the child PID before another process can start the same project.
    from personal.state_lock import state_lock
    p = _proj(project)
    with state_lock(p):
        result = _dispatch_batch_locked(p, wait=False, step_ids=step_ids, timeout=timeout)
    if wait and result.get("run"):
        result["wait"] = wait_for(p, timeout=timeout)
    return result


def wait_for(project, *, timeout: int = 600, poll: float = 1.0) -> dict:
    p = _proj(project)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not _active_run(p):
            _finalize_runs(p)
            return {"finished": True, **status(p, brief=True)}
        time.sleep(poll)
    return {"finished": False, "timeout": timeout, **status(p, brief=True)}


def _finalize_runs(p: Path) -> None:
    doc = _runs_doc(p)
    for r in doc["runs"]:
        if r.get("ended_at") is None and not _pid_alive(int(r.get("pid") or 0)):
            r["ended_at"] = _now()
    _save_runs(p, doc)
    scheduler.refresh_stats_from_state(p)
    session_index.sync_from_project_state(p)


def status(project, *, brief: bool = False) -> dict:
    p = _proj(project)
    state = core.load_state(p)
    active = _active_run(p)
    dead_running = []
    if not active:
        for s in state["steps"]:
            if s["status"] == "RUNNING":
                dead_running.append(s["step_id"])
        if dead_running:  # orphaned: never replay; mark UNCERTAIN
            for s in state["steps"]:
                if s["step_id"] in dead_running:
                    s["status"] = "UNCERTAIN"
                    s["reason_code"] = "CONTROLLER_RUN_LOST"
            core.save_state(p, state)
            core.append_event(p, {"kind": "CONTROLLER_ORPHAN_UNCERTAIN", "steps": dead_running})
    rows = []
    for s in state["steps"]:
        row = {"step_id": s["step_id"], "agent": s["agent"], "status": s["status"]}
        if not brief:
            row.update(title=s.get("title"), reason_code=s.get("reason_code"),
                       attempt=s.get("attempt"), error=str(s.get("error") or "")[:200],
                       artifacts=[a.get("path") for a in s.get("artifacts") or []],
                       duration_seconds=(s.get("metrics") or {}).get("duration_seconds"))
        rows.append(row)
    c = _counts(state)
    done = c.get("COMPLETED", 0) == c["total"] and c["total"] > 0
    return {"ok": True, "project": str(p), "identity": project_identity(p),
            "running": bool(active), "counts": c,
            "all_completed": done, "budget": _ledger_budget(p), "steps": rows,
            "runtime": runtime_identity(),
            "needs_attention": [r["step_id"] for r in rows
                                if r["status"] in ("FAILED", "BLOCKED", "UNCERTAIN")]}


# -------------------------------------------------------------- artifacts
def artifacts(project, step_id: str | None = None, *, include_content: bool = False,
              max_chars: int = MAX_ARTIFACT_CHARS) -> dict:
    """AG02: one projection for Controller / N02 / N04 task records.

    v0.4.1 enumerated ``state.json`` only, so a task executed by N02 (whose
    Controller artifact ledger is empty by design) answered ``count=0``
    while the task centre report showed its artifacts.  The unified query
    reads the authoritative ledger and result documents instead, keeps the
    legacy response keys, and reports registered / present / verified apart.
    """
    p = _proj(project)
    from agenthub_task_center.unified_query import legacy_artifacts
    return legacy_artifacts(p, step_id or "", include_content=include_content,
                            max_chars=max_chars)


# ----------------------------------------------------------- cancel/resume
def _kill_tree(pid: int) -> bool:
    if not _pid_alive(pid):
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.kill(pid, 15)
    return True


def cancel(project, *, grace: float = 3.0) -> dict:
    p = _proj(project)
    core.set_control(p, "stop")  # dispatch loop sees stop_requested; in-proc cancel if available
    run = _active_run(p)
    killed = False
    if run:
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and _pid_alive(int(run["pid"])):
            time.sleep(0.2)
        killed = _kill_tree(int(run["pid"]))
        _finalize_runs(p)
    state = core.load_state(p)
    for s in state["steps"]:
        if s["status"] == "RUNNING":  # killed mid-flight: outcome unknown => UNCERTAIN, no replay
            s["status"] = "UNCERTAIN"
            s["reason_code"] = "CONTROLLER_CANCEL_MIDFLIGHT"
    core.save_state(p, state)
    core.append_event(p, {"kind": "CONTROLLER_CANCEL", "killed": killed})
    return {"ok": True, "killed_process": killed, **status(p, brief=True)}


def regress_step(project, step_id: str) -> dict:
    """Local-only regression hook used after a Codex repair."""
    return core.regress_step(_proj(project), step_id)


def resume(project, *, reopen_cancelled: bool = True, wait: bool = False) -> dict:
    """Clear stop/pause, re-open CANCELLED/PARKED steps, dispatch. UNCERTAIN is never replayed."""
    p = _proj(project)
    if _active_run(p):
        return {"ok": False, "error": "already running"}
    state = core.load_state(p)
    reopened, skipped = [], []
    for s in state["steps"]:
        if s["status"] == "PAUSED_BY_CONTROLLER" or (reopen_cancelled and s["status"] == "CANCELLED"):
            s["status"] = "PENDING"
            s["reason_code"] = "CONTROLLER_RESUME"
            reopened.append(s["step_id"])
        elif s["status"] == "UNCERTAIN":
            skipped.append(s["step_id"])
    state["control"] = {"paused": False, "stop_requested": False}
    core.save_state(p, state)
    out = dispatch_batch(p, wait=wait)
    out.update(reopened=reopened, uncertain_not_replayed=skipped)
    return out


def repair(project, step_id: str, prompt: str, *, agent: str | None = None,
           model: str | None = None) -> dict:
    """Explicit single repair (FAILED/BLOCKED only). Never auto-invoked on UNCERTAIN."""
    return {"ok": True, **core.repair_step(_proj(project), step_id, prompt=prompt,
                                           agent=agent, model=model, note="controller")}


# -------------------------------------------------------------- summarize
def summarize(project) -> dict:
    p = _proj(project)
    # AG02: a read must not write the project. refresh_stats_from_state
    # rewrote .agenthub_personal/controller/agent_stats.json behind summarize;
    # stats are now read as-is and refreshed only by an explicit call.
    state = core.load_state(p)
    snap = telemetry.project_snapshot(state)
    arts = artifacts(p)
    return {
        "ok": True, "schema": "agenthub.controller.summary/1", "project": str(p),
        "goal": state.get("goal", "")[:300], "counts": _counts(state),
        "all_completed": all(s["status"] == "COMPLETED" for s in state["steps"]) and bool(state["steps"]),
        "failed": [{"step_id": s["step_id"], "reason": s.get("reason_code"),
                    "error": str(s.get("error") or "")[:160]}
                   for s in state["steps"] if s["status"] in ("FAILED", "BLOCKED")],
        "uncertain": [s["step_id"] for s in state["steps"] if s["status"] == "UNCERTAIN"],
        "artifacts_verified": sum(1 for a in arts["artifacts"] if a["verified"]),
        "artifacts_total": arts["count"],
        "telemetry": {k: snap.get(k) for k in ("model_requests", "local_launches",
                                               "total_duration_seconds", "tokens",
                                               "tokens_known_steps", "tokens_unknown_steps")},
        "agent_stats": scheduler.load_stats(p),
        "token_note": "tokens stay UNKNOWN when the client does not report usage",
    }


def sessions(project) -> dict:
    p = _proj(project)
    # AG02: querying resume state no longer syncs the session index (that write
    # touched the project). A caller that needs a sync must trigger it explicitly;
    # this patch adds no new write path.
    return session_index.get_resume_plan(p)


_FASTPATH_HOLD_MARKERS = (
    "同时", "分别", "并行", "并且", "另外", "以及", "批量", "多模块", "跨模块",
    "重构", "架构", "并发", "状态机", "审查", "复核", "审计", "review", "设计", "迁移",
)
_FASTPATH_LOCAL_MARKERS = (
    "运行测试", "执行测试", "跑测试", "执行现有测试", "格式检查", "静态检查",
    "语法检查", "健康检查", "列出文件",
)


def _fastpath_plan(goal: str, *, mode_key: str, constraints, project):
    """B01 单目标快路径：只有能证明是单目标时才绕过完整 DAG。

    复用 ``tools/engineering_ops.fastpath`` 的规则表，不另建一套调度判定。
    返回 ``(steps, info)``；判不准或规则表给出 dag 时返回 ``(None, info)``，
    由现有 planner 生成完整计划。
    """
    if os.environ.get("AGENTHUB_FASTPATH", "on").strip().lower() in {"off", "0", "false"}:
        return None, {"enabled": False}
    from personal.v14 import modes, planner
    from tools.engineering_ops import fastpath

    text = str(goal or "").strip()
    parsed = planner.parse_goal(text)
    if constraints or parsed.get("complex"):
        return None, {"route": "dag", "reason": "complex or constrained"}
    if any(marker in text for marker in _FASTPATH_HOLD_MARKERS):
        return None, {"route": "dag", "reason": "multiple objectives or review"}
    if len(re.findall(r"[A-Za-z0-9_./-]+\.(?:py|md|json|html|js|ts|txt|yaml|yml)", text)) >= 2:
        return None, {"route": "dag", "reason": "multiple artifact paths"}
    local = any(marker in text for marker in _FASTPATH_LOCAL_MARKERS) and not any(
        word in text for word in ("实现", "编写", "新增", "生成", "修改", "修复", "创建"))
    task = fastpath.Task(task_id="goal", kind="test_run" if local else "build",
                         modules=1, independent_tracks=1, dependency_depth=1,
                         run_only=local)
    route = fastpath.decide(task)
    if route.route not in ("local", "fastpath"):
        return None, route.as_dict()
    artifacts = planner._artifacts_for(parsed)
    if local:
        step = {"step_id": "STEP-01", "title": "执行目标中的确定性命令",
                "role": "execute", "agent": "local", "task_type": "deterministic_execution",
                "expected_artifacts": ["outputs/command.log"], "depends_on": [],
                "prompt": text + "\n执行后把输出写入 outputs/command.log（目录不存在时创建）。"}
    else:
        agent = (modes.get(mode_key) or {}).get("default_implement_agent") or "codex"
        step = {"step_id": "STEP-01", "title": "实现 %s" % artifacts["impl"],
                "role": "implement", "agent": agent, "task_type": "simple_implementation",
                "expected_artifacts": [artifacts["impl"]], "depends_on": [],
                "prompt": "总体目标：%s\n只完成这一个目标，产物：%s。\n%s" % (
                    parsed["goal"], artifacts["impl"],
                    planner._constraints_block(parsed["constraints"]))}
    steps = planner._with_contract([step], mode_key, parsed["constraints"])
    return steps, {"route": route.route, "model_calls": route.model_calls,
                   "reasons": route.reasons, "source": "FASTPATH_B01",
                   "dag_bypassed": True}



def create_from_goal(
    project,
    goal: str,
    *,
    mode: str = "balanced",
    constraints: list[str] | None = None,
    auto_assign: bool = True,
    replace: bool = True,
    entrypoint: str = "controller",
) -> dict:
    """Create/plan a project DAG from natural language using v14.planner + scheduler."""
    from personal.v14 import conversation, modes, planner

    p = _proj(project)
    init_res = project_init(p, goal)
    mode_key = modes.normalize(mode)
    fast_steps, fast_info = _fastpath_plan(
        goal, mode_key=mode_key, constraints=(constraints or []), project=p)
    if fast_steps:
        plan_doc = {"source": "FASTPATH_B01", "steps": fast_steps,
                    "notes": ["B01 单目标快路径：跳过完整 DAG 规划"],
                    "step_count": len(fast_steps)}
        auto_assign = False
    else:
        plan_doc = planner.plan(goal, mode=mode_key, constraints=constraints or [], project=p)
    specs = list(plan_doc.get("steps") or [])
    if auto_assign:
        state = core.load_state(p)
        specs = _apply_assignment(p, specs, state)
    # Enforce Gemini Neon on complex/review Antigravity steps if not explicitly set
    for s in specs:
        if s.get("agent") == "antigravity" and not s.get("model"):
            if s.get("role") in ("complex_coding", "architect") or mode_key == "deep":
                s["model"] = "gemini-4-neon-high"
            elif s.get("role") == "review":
                s["model"] = "claude-sonnet-5-5-medium"
            else:
                s["model"] = "gemini-4-hydrogen-medium"
    res = task_create(p, specs, replace=replace, goal=goal, auto_assign=False,
                      entrypoint=entrypoint)
    state = core.load_state(p)
    modes.apply_to_state(state, mode_key)
    core.save_state(p, state)
    conversation.write_contract(p, goal, constraints or [], state["steps"])
    return {
        "ok": bool(res.get("ok")),
        "project": str(p),
        "initialized": not init_res.get("already_initialized", True),
        "mode": mode_key,
        "planner_source": plan_doc.get("source"),
        "fastpath": fast_info,
        "steps": [s["step_id"] for s in state["steps"]],
        "assignments": [{"step_id": s["step_id"], "agent": s["agent"], "model": s.get("model") or ""} for s in state["steps"]],
    }


def dispatch_projects_batch(
    projects: list[str | Path],
    *,
    max_concurrent_projects: int = 2,
    wait: bool = True,
    timeout: int = 900,
) -> dict:
    """Dispatch multiple projects concurrently bounded by max_concurrent_projects."""
    import concurrent.futures

    cap = max(1, min(4, int(max_concurrent_projects)))
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=cap, thread_name_prefix="ah-ctl-batch") as pool:
        futs = {pool.submit(dispatch_batch, proj, wait=wait, timeout=timeout): str(proj) for proj in projects}
        for fut in concurrent.futures.as_completed(futs):
            proj_ref = futs[fut]
            try:
                res = fut.result()
                results.append({"project": proj_ref, **res})
            except Exception as exc:  # noqa: BLE001
                results.append({"project": proj_ref, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return {
        "ok": all(r.get("ok") for r in results),
        "count": len(results),
        "max_concurrent_projects": cap,
        "results": results,
    }


def reconcile(project, step_id: str, *, by: str = "leader", reason: str = "explicit reconcile",
              launch_evidence: bool | None = None) -> dict:
    """Explicitly reconcile an UNCERTAIN step before resuming."""
    p = _proj(project)
    res = core.reconcile_manual(p, step_id, by, reason,
                                launch_evidence=launch_evidence)
    session_index.sync_from_project_state(p)
    return {"ok": True, **res}


def client_capabilities(*, include_models: bool = False) -> dict:
    return client_adapters.list_client_capabilities(include_models=include_models)

