# -*- coding: utf-8 -*-
"""N02 handoff: turn one approved draft into one Controller L0 plan.

Division of labour, deliberately narrow:

  * N02 builds the plan (pinned inputs, fixed two-step DAG, zero launches),
    calls the existing authorization/quota gate once, starts the frozen
    Controller, and packages the result.
  * The Controller owns execution: plan lease, step state, artifacts, budget
    invariants, ``NO_AUTOMATIC_REPLAY`` on orphans, export.

There is no second scheduler here: no worker table, no lease token, no claim,
no requeue.  N02 never re-runs an UNCERTAIN or orphaned plan.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

from . import approval, protocol
from .config import Config
from .store import (FAILED, SUCCEEDED, UNCERTAIN, TaskStore, open_store, write_json)


class ControllerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


SUCCEEDED_STATUSES = ("COMPLETED", "COMPLETED_WITH_REVIEW_REQUIRED")
SATISFIED_STEP_STATUSES = ("COMPLETED", "COMPLETED_REVIEW_REQUIRED", "ACCEPTED")
UNCERTAIN_STATUSES = ("PARTIAL_UNCERTAIN", "RECOVERY_REQUIRED", "UNCERTAIN", "ERROR", "UNKNOWN")

LIMITATIONS = [
    "Deterministic L0 only: declared input hashes, requirement ids and fixed arithmetic. "
    "No project-supplied code was executed.",
    "Content review stays REVIEW_REQUIRED; this is not a business acceptance.",
    "Zero model launches: no online model and no online worker was started.",
    "One Controller instance per task workspace; no second scheduler, queue, lease or replay.",
    "OS isolation is not verified; arbitrary project execution stays blocked by the Controller "
    "(OS_ISOLATION_UNAVAILABLE).",
]


def plan_id_for(task_id: str) -> str:
    return "P-N02-" + protocol.sha256_text(task_id)[:12].upper()


def workspace_for(config: Config, task: dict) -> Path:
    return config.project_root(task["project_id"]) / "tasks" / task["task_id"]


def authorize(config: Config, task: dict, workspace: Path) -> dict:
    """One authorization + one quota reservation, through the existing gate.

    AF05-R2: the migration epoch is checked before the existing
    ``personal.authorization`` gate.  This is the "send" authority of the
    product, so a legacy approval must not obtain a grant here either - and it
    must not spend a unit of budget while doing so.
    """
    from . import epoch_gate
    state = epoch_gate.status(config)
    if not state.get("ok"):
        return {"allowed": False, "code": state["code"], "reason": state.get("detail"),
                "authorization_epoch": state, "granted": False}
    verdict = epoch_gate.check_task(task, config)
    if not verdict.get("ok"):
        return {"allowed": False, "code": verdict["code"], "reason": verdict.get("detail"),
                "authorization_epoch": state, "granted": False}
    for path in (str(config.tree), str(config.tree / "src"), str(config.engine)):
        if path not in sys.path:
            sys.path.insert(0, path)
    from personal import authorization  # noqa: E402  (frozen tree)
    decision = authorization.authorize(
        project=str(workspace), client="local", entrypoint="controller",
        role="execute", acquire=True, task_id=task["task_id"],
        explicit_local=True)
    return decision


def _engine_import(config: Config):
    if str(config.engine) not in sys.path:
        sys.path.insert(0, str(config.engine))
    from plan_model import load_plan, validate_plan  # noqa: E402
    return load_plan, validate_plan


def build_plan(config: Config, task: dict) -> dict:
    """Create the per-task Controller workspace and its single pending plan."""
    workspace = workspace_for(config, task)
    if workspace.exists():
        raise ControllerError("EXECUTION_WORKSPACE_EXISTS",
                              "task workspace already exists; inspect it instead of replaying: %s"
                              % workspace)
    plan_id = plan_id_for(task["task_id"])
    plan_dir = workspace / "plans" / plan_id
    inputs_dir = plan_dir / "inputs"
    inputs_dir.mkdir(parents=True)

    content_root = config.project_root(task["project_id"]) / "files"
    pinned = []
    for item in task["allowed_files"]:
        source = protocol.resolve_file(content_root, item["path"])
        if not source.is_file() or protocol.sha256_file(source) != item["sha256"]:
            raise ControllerError("INPUT_CHANGED",
                                  "declared input changed before staging: %s" % item["path"])
        target = inputs_dir / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if protocol.sha256_file(target) != item["sha256"]:
            raise ControllerError("INPUT_COPY_MISMATCH",
                                  "staged copy does not match the approved hash: %s" % item["path"])
        pinned.append({"path": "inputs/" + item["path"], "sha256": item["sha256"]})

    md_lines = [
        "# N02 task %s" % task["task_id"],
        "",
        "plan_id: %s" % plan_id,
        "plan_version: 1.0.0",
        "",
        "## Goal",
        "",
        task["goal"],
        "",
        "## Constraints",
        "",
    ]
    md_lines += ["- %s" % item for item in task["constraints"]] or ["- (none declared)"]
    md_lines += ["", "## Pinned inputs", ""]
    md_lines += ["- %s  sha256=%s" % (item["path"], item["sha256"]) for item in pinned]
    md_lines += ["", "## Acceptance", "",
                 "Two deterministic L0 steps. Model launch budget is zero.",
                 "A passing artifact is not a business acceptance; content review is required.",
                 ""]
    md_text = "\n".join(md_lines)
    (plan_dir / "PLAN.md").write_text(md_text, encoding="utf-8", newline="\n")

    steps = []
    for seq, (step_id, handler, schema, task_type, depends, objective) in enumerate((
        ("STEP-01", "requirement_intake", "requirement_intake/v1",
         "requirement_analysis", [],
         "Verify every pinned input hash and extract requirement ids from the declared text input"),
        ("STEP-02", "synthetic_fixture_check", "synthetic_fixture_check/v1",
         "test_case_validation", ["STEP-01"],
         "Re-verify pinned input hashes and fixed arithmetic without executing project code"),
    ), 1):
        steps.append({
            "step_id": step_id, "seq": seq,
            "task_id": "%s.%s" % (plan_id, step_id),
            "execution_mode": "LOCAL_DETERMINISTIC", "route_level": "L0",
            "task_type": task_type, "handler": handler,
            "input_files": [dict(item) for item in pinned], "objective": objective,
            "output_schema": schema, "acceptance_checks": [],
            "dependencies": depends, "model_profile": None,
            "budget": {"max_launches": 0, "timeout_seconds": min(30, task["budget"]["max_runtime_seconds"])},
            "escalation_conditions": ["UNCERTAIN must be reconciled by a human; never replay"],
        })

    payload = {
        "plan_id": plan_id, "plan_version": "1.0.0",
        "objective": task["goal"][:600],
        "data_class": "SYNTHETIC_TEXT", "plan_md": "PLAN.md",
        "plan_md_sha256": protocol.sha256_file(plan_dir / "PLAN.md"),
        "budget": {"total_launches": 0, "per_step_max_launches": 1, "max_timeout_seconds": 30},
        "acceptance_authority": ["user", "independent-reviewer"],
        "steps": steps,
    }
    write_json(plan_dir / "PLAN.json", payload)

    write_json(workspace / ".agenthub" / "config.json", {
        "schema": "agenthub.project/1", "version": "0.2.0-n02",
        "active_plan": "plans/%s/PLAN.json" % plan_id, "adapter": "local",
        "models_path": None, "adapter_config": None, "max_remediations": 1,
        "data_policy": "SYNTHETIC_ONLY_UNTIL_OS_ISOLATION",
        "created_at": protocol.iso(protocol.now_utc()),
    })

    load_plan, validate_plan = _engine_import(config)
    spec = load_plan(str(plan_dir / "PLAN.json"))
    order = validate_plan(spec)
    return {"workspace": workspace, "plan_dir": plan_dir, "plan_id": plan_id,
            "plan_sha256": spec.fingerprint, "order": order, "inputs": pinned}


def write_handoff(config: Config, task: dict, plan: dict) -> dict:
    """L04-shaped, hash-referenced handoff (no conversation history is copied)."""
    document = {
        "schema": protocol.HANDOFF_SCHEMA,
        "task_id": task["task_id"],
        "plan_id": plan["plan_id"],
        "plan_sha256": plan["plan_sha256"],
        "role": "execute",
        "agent": "local",
        "model": "local/deterministic",
        "contract_ref": None,
        "file_refs": [{"path": item["path"], "sha256": item["sha256"]}
                      for item in plan["inputs"]],
        "expected_artifacts": task["expected_artifacts"],
        "compact_summary": {
            "goal": task["goal"][:300],
            "constraints": [item[:160] for item in task["constraints"]],
            "approval_digest": task["approval_digest"],
        },
        "anti_recursion": {
            "planning_depth": 1,
            "allow_sub_planning": False,
            "rule": "Execute this leaf plan directly; do not create nested plans.",
        },
        "metrics": {"history_duplicated": False, "full_history_included": False},
    }
    path = Path(plan["workspace"]) / "N02_EXECUTION_HANDOFF.json"
    write_json(path, document)
    return {"path": str(path), "sha256": protocol.sha256_file(path)}


def _decode_json(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {"value": value}
    except ValueError:
        pass
    start = text.find("{")
    while start >= 0:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(value, dict):
                return value
        except ValueError:
            start = text.find("{", start + 1)
    return {"unparsed_stdout": text[:4000]}


def _kill_process_tree(pid: int) -> None:
    """Kill the Controller and every descendant.

    ``subprocess.run(timeout=...)`` only kills the direct child.  A Controller
    that spawned helpers leaves them holding the stdout pipe, which both
    survives the timeout and blocks ``communicate()`` until they exit.
    """
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
        return
    try:
        import signal
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def run_controller(config: Config, workspace: Path, command: str, timeout: int) -> dict:
    args = [str(config.python), "-X", "utf8", "-B",
            str(config.engine / "agenthub.py"), "--project", str(workspace), command]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AH_")}
    # v0.3.0: the Controller runs from a per-task workspace, so the program
    # root and its src/ shim must be explicit on PYTHONPATH.  Never rely on
    # the caller's working directory or a lab tree being importable.
    roots = [str(config.tree), str(config.tree / "src")]
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([p for p in roots + [existing] if p])
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.Popen(
        args, cwd=str(workspace), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        stdout, stderr = completed.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(completed.pid)
        try:
            completed.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            completed.kill()
            completed.communicate()
        raise ControllerError("CONTROLLER_TIMEOUT",
                              "Controller exceeded %d s; the plan lease is left to the "
                              "existing NO_AUTOMATIC_REPLAY policy" % timeout)
    payload = _decode_json(stdout)
    return {"returncode": completed.returncode, "payload": payload,
            "stdout": stdout, "stderr": stderr,
            "argv": args}


def _log(config: Config, task_id: str, name: str, text: str) -> Path:
    path = config.logs / task_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or "", encoding="utf-8", newline="\n")
    return path


def collect_artifacts(config: Config, task: dict, workspace: Path, report: dict) -> dict:
    """Re-hash every Controller artifact, then copy it into the outbox."""
    root = workspace / ".agenthub"
    out_dir = config.outbox / task["task_id"]
    artifacts, steps = [], []
    for step in report.get("steps") or []:
        artifact_path = step.get("artifact_path")
        declared = str(step.get("artifact_sha256") or "")
        entry = {"step_id": step.get("step_id"), "status": step.get("status"),
                 "verdict": step.get("verdict"), "review_status": step.get("review_status"),
                 "artifact": None, "sha256": None}
        if artifact_path:
            if os.path.isabs(str(artifact_path)) or ".." in PurePosixPath(str(artifact_path).replace("\\", "/")).parts:
                raise ControllerError("ARTIFACT_PATH_ESCAPE",
                                      "Controller reported an out-of-scope artifact path: %s"
                                      % artifact_path)
            source = root / artifact_path
            if not protocol.within(str(root), str(source)):
                raise ControllerError("ARTIFACT_PATH_ESCAPE",
                                      "artifact resolves outside the Controller workspace: %s"
                                      % artifact_path)
            if not source.is_file():
                raise ControllerError("ARTIFACT_MISSING", "artifact vanished: %s" % artifact_path)
            actual = protocol.sha256_file(source)
            if declared and actual != declared:
                raise ControllerError("ARTIFACT_INTEGRITY",
                                      "artifact hash mismatch: %s declared=%s actual=%s"
                                      % (artifact_path, declared, actual))
            name = source.name
            target = out_dir / "artifacts" / str(step.get("step_id")) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if protocol.sha256_file(target) != actual:
                raise ControllerError("ARTIFACT_COPY_MISMATCH",
                                      "copied artifact differs: %s" % target)
            artifacts.append({"step_id": step.get("step_id"), "name": name,
                              "sha256": actual, "size": target.stat().st_size,
                              "rel_path": target.relative_to(out_dir).as_posix()})
            entry.update({"artifact": name, "sha256": actual})
        steps.append(entry)
    return {"artifacts": artifacts, "steps": steps}


def result_markdown(task: dict, report: dict, bundle: dict) -> str:
    lines = [
        "# N02 task result — %s" % task["task_id"],
        "",
        "| field | value |",
        "| --- | --- |",
        "| task_id | %s |" % task["task_id"],
        "| project | %s |" % task["project_id"],
        "| state | %s |" % bundle["status"],
        "| controller status | %s |" % bundle["controller_status"],
        "| plan | %s |" % bundle["plan_id"],
        "| plan sha256 | %s |" % bundle["plan_sha256"],
        "| model launches | 0 |",
        "| approved by | %s |" % task.get("approved_by"),
        "| approval digest | %s |" % task.get("approval_digest"),
        "| executed at | %s |" % bundle["executed_at"],
        "",
        "## Steps",
        "",
        "| step | status | verdict | review | artifact | sha256 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in bundle["steps"]:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            step.get("step_id"), step.get("status"), step.get("verdict"),
            step.get("review_status"), step.get("artifact") or "-",
            (step.get("sha256") or "-")[:16]))
    lines += ["", "## Artifacts", ""]
    for item in bundle["artifacts"]:
        lines.append("- `%s` (%s bytes) sha256=%s" % (item["name"], item["size"], item["sha256"]))
    if bundle.get("missing_expected_artifacts"):
        lines += ["", "Declared but not produced: %s"
                  % ", ".join(bundle["missing_expected_artifacts"])]
    if bundle.get("success_rejection"):
        lines += ["", "Not accepted as success: %s" % ", ".join(bundle["success_rejection"])]
        lines += ["", "This result is not replayed automatically; a new task_id and a new "
                       "approval are required for any retry."]
    lines += ["", "## Limitations", ""]
    lines += ["- %s" % item for item in LIMITATIONS]
    lines += ["", "Goal: %s" % task["goal"], ""]
    return "\n".join(lines)


def execute(config: Config, store: TaskStore, task_id: str) -> dict:
    """Run the approved task exactly once through the existing Controller.

    Order matters: the atomic APPROVED -> RUNNING transition happens before
    any workspace is created or any authorization is requested.  If the
    process dies after that transition the task stays RUNNING and can only be
    closed by an explicit local ``task-reconcile``; it is never replayed.
    """
    task = store.task(task_id)
    if task.get("handoff"):
        # A v3 online-worker declaration is never executed by N02.  The task may
        # still be approved (the approval binds the declaration), but execution
        # belongs to a separate, explicitly approved runner.
        raise ControllerError(
            "HANDOFF_REQUIRES_DEDICATED_RUNNER",
            "task %s declares an online worker (%s/%s); N02 starts no online worker"
            % (task_id, task["handoff"].get("client"), task["handoff"].get("model")))
    check = approval.check_executable(config, store, task_id)
    if not check.get("ok"):
        code = check.get("code")
        if code == "APPROVAL_INVALIDATED":
            store.invalidate(task_id, reason="bound content changed after approval",
                             actor="local-user")
        raise ControllerError(code or "APPROVAL_REQUIRED", check.get("detail") or "")

    if task.get("mode") == "WORKFLOW":
        from .workflow import WorkflowBridgeError, execute_workflow
        try:
            return execute_workflow(config, store, task_id,
                                    epoch_token=(check.get("authorization_epoch") or {}).get("marker_sha256"))
        except WorkflowBridgeError as exc:
            raise ControllerError(exc.code, exc.message)

    try:
        store.begin_execution(task_id, approval_digest=task["approval_digest"],
                              epoch_token=(check.get("authorization_epoch") or {}).get("marker_sha256"))
    except Exception as exc:
        # Re-read through the same preflight so the caller sees the real reason
        # (expired approval, concurrent run, changed state).
        again = approval.check_executable(config, store, task_id)
        if not again.get("ok"):
            if again.get("code") == "APPROVAL_INVALIDATED":
                store.invalidate(task_id, reason="bound content changed after approval",
                                 actor="local-user")
            raise ControllerError(again.get("code") or "STATE_TRANSITION_REFUSED",
                                  again.get("detail") or str(exc))
        raise ControllerError("STATE_TRANSITION_REFUSED", str(exc))

    try:
        plan = build_plan(config, task)
        workspace = Path(plan["workspace"])
        store.attach_plan(task_id, plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"])
        handoff = write_handoff(config, task, plan)
        _log(config, task_id, "handoff.json", json.dumps(handoff, indent=2))
        decision = authorize(config, task, workspace)
    except Exception as exc:
        code = str(getattr(exc, "code", exc.__class__.__name__))
        store.finish(task_id, state=FAILED, controller_status="NOT_STARTED",
                     result={"status": FAILED, "error_code": code,
                             "error": str(exc)[:600]})
        if isinstance(exc, ControllerError):
            raise
        raise ControllerError(code or "STAGING_FAILED", str(exc))

    _log(config, task_id, "authorization.json", json.dumps(decision, indent=2))
    if not decision.get("allowed"):
        store.finish(task_id, state=FAILED, controller_status="NOT_STARTED",
                     result={"status": FAILED,
                             "error_code": str(decision.get("code") or "AUTHORIZATION_DENIED"),
                             "error": str(decision.get("reason") or "authorization denied")})
        raise ControllerError(decision.get("code") or "AUTHORIZATION_DENIED",
                              decision.get("reason") or "authorization denied")
    store.attach_plan(task_id, plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"],
                      authorization={k: decision.get(k) for k in
                                     ("allowed", "code", "reason", "model", "client",
                                      "reservation_id", "operation_kind")})

    # Cancellation during staging is authoritative until launch intent.
    # After intent, only a supervisor with a bound handle can attest a stop.
    if getattr(store, "job_binding", None):
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            job = store.db.execute("SELECT owner,digest,cancelled FROM controller_jobs "
                                   "WHERE task_id=?", (task_id,)).fetchone()
            if (not job or (task_id, job["owner"]) != store.job_binding
                    or job["digest"] != task["approval_digest"]
                    or job["cancelled"] or store.task(task_id)["state"] != "RUNNING"):
                store.finish(task_id, state=FAILED, controller_status="STOPPED_BEFORE_LAUNCH",
                             result={"status": FAILED, "error_code": "LAUNCH_REFUSED"})
                raise ControllerError("LAUNCH_REFUSED", "job no longer eligible")
            store.event(task_id, "job_launch_intent", actor=job["owner"], state="RUNNING",
                        attempt_id=store.task(task_id)["current_attempt_id"],
                        detail={"plan_id": plan["plan_id"], "plan_sha256": plan["plan_sha256"]})

    timeout = task["budget"]["max_runtime_seconds"] + config.timeout_grace
    try:
        run = run_controller(config, workspace, "run", timeout)
    except ControllerError as exc:
        # A timeout leaves the Controller's own lease/step state unknown.  The
        # honest local outcome is UNCERTAIN, never a replay.
        status = "TIMEOUT_UNCERTAIN" if exc.code == "CONTROLLER_TIMEOUT" else exc.code
        store.mark_uncertain(task_id, reason=str(exc), controller_status=status)
        raise
    except OSError as exc:
        store.finish(task_id, state=FAILED, controller_status="NOT_STARTED",
                     result={"status": FAILED, "error_code": "CONTROLLER_START_FAILED",
                             "error": str(exc)[:600]})
        raise ControllerError("CONTROLLER_START_FAILED", str(exc))

    _log(config, task_id, "controller-run.json", run["stdout"])
    _log(config, task_id, "controller-run.stderr.txt", run["stderr"])
    controller_status = str((run["payload"].get("status") or "UNKNOWN"))
    base_status = controller_status.split(";")[0]

    export_path = None
    if run["returncode"] == 0 or base_status in (
            SUCCEEDED_STATUSES + ("PARTIAL_BLOCKED", "PARTIAL_UNCERTAIN", "RECOVERY_REQUIRED")):
        exported = run_controller(config, workspace, "export", min(timeout, 120))
        _log(config, task_id, "controller-export.json", exported["stdout"])
        if exported["returncode"] == 0 and exported["payload"].get("status") == "EXPORTED":
            export_path = Path(str(exported["payload"].get("json") or ""))
            _log(config, task_id, "controller-export.stderr.txt", exported["stderr"])
        else:
            controller_status = "%s;EXPORT_FAILED" % controller_status

    report = {}
    if export_path and export_path.is_file():
        try:
            report = json.loads(export_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            report = {}
            controller_status = "%s;EXPORT_UNREADABLE" % controller_status

    produced, steps = [], []
    missing = sorted(set(task["expected_artifacts"]))
    if report:
        try:
            collected = collect_artifacts(config, task, workspace, report)
        except ControllerError as exc:
            store.finish(task_id, state=FAILED, controller_status=controller_status,
                         result={"status": FAILED, "error_code": exc.code,
                                 "error": exc.message[:600]})
            raise
        produced = [item["name"] for item in collected["artifacts"]]
        steps = collected["steps"]
        missing = sorted(set(task["expected_artifacts"]) - set(produced))

    step_ok = (bool(steps)
               and all(str(step.get("status")) in SATISFIED_STEP_STATUSES for step in steps))
    controller_completed = base_status in SUCCEEDED_STATUSES
    report_exported = bool(report)
    rejection = []
    if not controller_completed:
        rejection.append("CONTROLLER_NOT_COMPLETED")
    if not report_exported:
        rejection.append("REPORT_NOT_EXPORTED")
    if missing:
        rejection.append("MISSING_EXPECTED_ARTIFACTS")
    if report_exported and not step_ok:
        rejection.append("STEP_STATUS_NOT_SATISFIED")
    success = not rejection

    if success:
        state = SUCCEEDED
    elif controller_completed and report_exported:
        state = FAILED
    elif base_status in ("FAILED", "PARTIAL_BLOCKED", "ERROR"):
        state = FAILED
    else:
        state = UNCERTAIN

    started_task = store.task(task_id)
    bundle = {
        "status": state,
        "controller_status": controller_status,
        "plan_id": plan["plan_id"],
        "plan_sha256": plan["plan_sha256"],
        "plan_order": plan["order"],
        "executed_at": protocol.iso(protocol.now_utc()),
        "execution_started_at": started_task.get("execution_started_at"),
        "handoff": handoff,
        "authorization": {"code": decision.get("code"),
                          "reservation_id": decision.get("reservation_id")},
        "model_launches": 0,
        "limitations": LIMITATIONS,
        "steps": steps,
        "artifacts": [],
        "declared_expected_artifacts": task["expected_artifacts"],
        "missing_expected_artifacts": missing,
        "success_criteria": {
            "controller_completed": controller_completed,
            "report_exported": report_exported,
            "all_expected_artifacts": not missing,
            "all_steps_satisfied": step_ok,
        },
        "success_rejection": rejection,
        "replay_allowed": False,
    }
    if report:
        bundle["artifacts"] = collected["artifacts"]
        bundle["controller_report"] = str(export_path.relative_to(workspace))
        bundle["controller_report_sha256"] = protocol.sha256_file(export_path)
    else:
        bundle["controller_error"] = (run["payload"].get("error_code")
                                      or run["payload"].get("error") or None)
        bundle["controller_error_summary"] = run["payload"].get("error_summary")

    out_dir = config.outbox / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    readme = result_markdown(task, report, bundle)
    md_path = out_dir / "RESULT.md"
    md_path.write_text(readme, encoding="utf-8", newline="\n")
    bundle["result_sha256"] = protocol.sha256_file(md_path)
    bundle["result_bytes"] = md_path.stat().st_size
    bundle["result_rel_path"] = md_path.relative_to(out_dir).as_posix()

    envelope = {
        "schema": protocol.RESULT_SCHEMA,
        "task_id": task["task_id"],
        "project_id": task["project_id"],
        "status": bundle["status"],
        "controller_status": controller_status,
        "plan": {"plan_id": plan["plan_id"], "sha256": plan["plan_sha256"],
                 "steps": plan["order"]},
        "execution": {"started_at": started_task.get("execution_started_at"),
                      "finished_at": protocol.iso(protocol.now_utc()),
                      "model_launches": 0,
                      "authorization": bundle["authorization"],
                      "workspace": str(workspace.relative_to(config.project_root(task["project_id"]))).replace("\\", "/")},
        "steps": bundle["steps"],
        "artifacts": bundle["artifacts"],
        "declared_expected_artifacts": task["expected_artifacts"],
        "missing_expected_artifacts": bundle["missing_expected_artifacts"],
        "success_criteria": bundle["success_criteria"],
        "success_rejection": bundle["success_rejection"],
        "replay_allowed": False,
        "result": {"path": bundle["result_rel_path"], "sha256": bundle["result_sha256"],
                   "bytes": bundle["result_bytes"]},
        "handoff": bundle["handoff"],
        "limitations": LIMITATIONS,
        "no_online_model": True,
        "no_worker_queue": True,
    }
    if bundle.get("controller_error"):
        envelope["controller_error"] = bundle["controller_error"]
        envelope["controller_error_summary"] = bundle.get("controller_error_summary")
    envelope_path = out_dir / "N02_RESULT.json"
    write_json(envelope_path, envelope)
    bundle["export_rel_path"] = envelope_path.relative_to(out_dir).as_posix()
    bundle["export_sha256"] = protocol.sha256_file(envelope_path)

    for item in bundle["artifacts"]:
        store.add_artifact(task["task_id"], name=item["name"], step_id=item["step_id"],
                           sha256=item["sha256"], size=item["size"], rel_path=item["rel_path"])
    # Write the manifest before recording a terminal state: a terminal ledger
    # row must never point at a bundle that has no full hash list.
    _write_sums(out_dir)
    store.finish(task_id, state=state, controller_status=controller_status, result=bundle)
    return {**bundle, "outbox": str(out_dir)}


def _write_sums(out_dir: Path) -> Path:
    lines = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            lines.append("%s  %s" % (protocol.sha256_file(path),
                                     path.relative_to(out_dir).as_posix()))
    sums = out_dir / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return sums


def _bundle_rel(config: Config, bundle_root: Path, bundle_rel: str) -> str | None:
    """Validate one bundle-relative ledger path (v0.3.0 outbox layout).

    The outbox lives outside the program root, so ledger paths are recorded
    relative to the result bundle itself (``artifacts/...``, ``RESULT.md``,
    ``N02_RESULT.json``) rather than relative to a lab workspace.
    """
    if not bundle_rel:
        return None
    candidate = Path(os.path.realpath(str(bundle_root / bundle_rel)))
    if not protocol.within(str(bundle_root), str(candidate)):
        return None
    try:
        rel = candidate.relative_to(Path(os.path.realpath(str(bundle_root)))).as_posix()
    except ValueError:
        return None
    return rel or None


def _manifest_failure(failures: list, path: str, code: str, **extra) -> None:
    failures.append({"path": path, "code": code, **extra})


def _read_manifest(row: Path, failures: list) -> dict:
    sums_path = row / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise ControllerError("NO_SUMS", "SHA256SUMS.txt is missing in %s" % row)
    entries: dict[str, str] = {}
    lines = sums_path.read_text(encoding="utf-8-sig").splitlines()
    if not any(line.strip() for line in lines):
        _manifest_failure(failures, "SHA256SUMS.txt", "EMPTY_MANIFEST")
        return entries
    row_real = Path(os.path.realpath(str(row)))
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-fA-F]{64})  (.+)", line)
        if not match:
            _manifest_failure(failures, "SHA256SUMS.txt#%d" % number, "MANIFEST_LINE_INVALID",
                              line=line[:160])
            continue
        digest, rel_text = match.group(1).lower(), match.group(2).strip()
        rel_text = rel_text.replace("\\", "/")
        parts = [part for part in PurePosixPath(rel_text).parts if part not in ("", ".")]
        if (not parts or rel_text.startswith("/") or re.match(r"^[A-Za-z]:", rel_text)
                or ".." in parts):
            _manifest_failure(failures, rel_text[:200], "PATH_ESCAPE")
            continue
        rel = "/".join(parts)
        target = Path(os.path.realpath(str(row_real.joinpath(*parts))))
        if not protocol.within(str(row_real), str(target)):
            _manifest_failure(failures, rel, "PATH_ESCAPE")
            continue
        if rel in entries:
            _manifest_failure(failures, rel, "DUPLICATE_MANIFEST_ENTRY")
            continue
        entries[rel] = digest
    return entries


def verify_export(config: Config, task_id: str, store: TaskStore | None = None) -> dict:
    """Cross-verify the exported bundle against the local ledger.

    The ledger (written only by the local Controller handoff) is the trusted
    record.  ``SHA256SUMS.txt`` is treated as untrusted input: it must be
    non-empty, every entry must map inside the bundle, and it must match both
    the ledger hashes and the bytes actually on disk.  This is what catches an
    attacker who changes an artifact *and* rewrites the manifest to agree with
    it.
    """
    owns_store = store is None
    if store is None:
        store = open_store(config.ledger)
    try:
        task = store.task(task_id)
        if task["state"] not in ("SUCCEEDED", "FAILED", "UNCERTAIN"):
            raise ControllerError("NO_EXPORT", "task %s has no terminal export (state=%s)"
                                  % (task_id, task["state"]))
        row = Path(os.path.realpath(str(config.outbox / task_id)))
        if not row.is_dir():
            raise ControllerError("NO_EXPORT", "no export bundle for %s" % task_id)

        failures: list[dict] = []
        expected: dict[str, dict] = {}
        ledger_artifacts = store.artifacts(task_id)
        if not ledger_artifacts:
            _manifest_failure(failures, "artifacts", "NO_LEDGER_ARTIFACTS")
        produced_names = set()
        for art in ledger_artifacts:
            rel = _bundle_rel(config, row, art.get("rel_path") or "")
            if rel is None:
                _manifest_failure(failures, art.get("name") or "?", "PATH_ESCAPE")
                continue
            if PurePosixPath(rel).name != art["name"]:
                _manifest_failure(failures, rel, "LEDGER_NAME_MISMATCH",
                                  ledger_name=art["name"])
            produced_names.add(art["name"])
            expected[rel] = {"sha256": art["sha256"], "size": art["size"],
                             "kind": "artifact", "name": art["name"]}

        missing_expected = sorted(set(task["expected_artifacts"]) - produced_names)
        if missing_expected:
            _manifest_failure(failures, "expected_artifacts", "EXPECTED_ARTIFACT_MISSING",
                              missing=missing_expected)

        result_rel = _bundle_rel(config, row, task.get("result_rel_path") or "")
        if result_rel is None or PurePosixPath(result_rel).name != "RESULT.md":
            _manifest_failure(failures, "RESULT.md", "RESULT_NOT_RECORDED")
        else:
            expected[result_rel] = {"sha256": task.get("result_sha256") or "",
                                    "size": task.get("result_bytes"),
                                    "kind": "result", "name": "RESULT.md"}
        export_rel = _bundle_rel(config, row, task.get("export_rel_path") or "")
        if export_rel is None or PurePosixPath(export_rel).name != "N02_RESULT.json":
            _manifest_failure(failures, "N02_RESULT.json", "EXPORT_NOT_RECORDED")
        else:
            expected[export_rel] = {"sha256": task.get("export_sha256") or "",
                                    "size": None, "kind": "export",
                                    "name": "N02_RESULT.json"}

        entries = _read_manifest(row, failures)
        for rel in sorted(set(expected) - set(entries)):
            _manifest_failure(failures, rel, "MANIFEST_MISSING")
        for rel in sorted(set(entries) - set(expected)):
            _manifest_failure(failures, rel, "MANIFEST_EXTRA")
        for rel in sorted(set(expected) & set(entries)):
            if entries[rel] != expected[rel]["sha256"]:
                _manifest_failure(failures, rel, "MANIFEST_MISMATCH",
                                  declared=entries[rel], ledger=expected[rel]["sha256"])

        checked = 0
        actual_files = {path.relative_to(row).as_posix()
                        for path in row.rglob("*")
                        if path.is_file() and path.name != "SHA256SUMS.txt"}
        for rel in sorted(actual_files - set(expected)):
            _manifest_failure(failures, rel, "UNEXPECTED_FILE")
        for rel, item in sorted(expected.items()):
            target = row.joinpath(*PurePosixPath(rel).parts)
            if not target.is_file():
                _manifest_failure(failures, rel, "MISSING")
                continue
            actual = protocol.sha256_file(target)
            checked += 1
            size = target.stat().st_size
            if item["sha256"] and actual != item["sha256"]:
                _manifest_failure(failures, rel, "HASH_MISMATCH",
                                  declared=item["sha256"], actual=actual)
            if item["size"] is not None and size != item["size"]:
                _manifest_failure(failures, rel, "SIZE_MISMATCH",
                                  declared=item["size"], actual=size)
            if rel in entries and entries[rel] != actual:
                _manifest_failure(failures, rel, "MANIFEST_HASH_MISMATCH",
                                  manifest=entries[rel], actual=actual)

        envelope_path = row / "N02_RESULT.json"
        envelope = {}
        if envelope_path.is_file():
            try:
                envelope = json.loads(envelope_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                _manifest_failure(failures, "N02_RESULT.json", "EXPORT_JSON_INVALID",
                                  detail=str(exc)[:200])
        else:
            _manifest_failure(failures, "N02_RESULT.json", "EXPORT_MISSING")
        if envelope:
            expected_schema = (protocol.RESULT_SCHEMA_V2
                               if task.get("draft_schema") == protocol.SCHEMA_V2
                               else protocol.RESULT_SCHEMA)
            checks = [
                ("schema", expected_schema,
                 envelope.get("schema") != expected_schema),
                ("task_id", task["task_id"], envelope.get("task_id") != task["task_id"]),
                ("project_id", task["project_id"],
                 envelope.get("project_id") != task["project_id"]),
                ("status", task.get("result_status") or task["state"],
                 envelope.get("status") != (task.get("result_status") or task["state"])),
                ("plan.plan_id", task.get("plan_id") or "",
                 (envelope.get("plan") or {}).get("plan_id") != (task.get("plan_id") or "")),
                ("plan.sha256", task.get("plan_sha256") or "",
                 (envelope.get("plan") or {}).get("sha256") != (task.get("plan_sha256") or "")),
                ("declared_expected_artifacts", task["expected_artifacts"],
                 envelope.get("declared_expected_artifacts") != task["expected_artifacts"]),
                ("missing_expected_artifacts", missing_expected,
                 envelope.get("missing_expected_artifacts") != missing_expected),
                ("execution.model_launches", 0,
                 (envelope.get("execution") or {}).get("model_launches") != 0),
                ("no_online_model", True, envelope.get("no_online_model") is not True),
                ("no_worker_queue", True, envelope.get("no_worker_queue") is not True),
                ("replay_allowed", False,
                 envelope.get("replay_allowed") is True),
            ]
            for field, wanted, broken in checks:
                if broken:
                    _manifest_failure(failures, "N02_RESULT.json", "ENVELOPE_MISMATCH",
                                      field=field, expected=wanted,
                                      actual=envelope.get(field))
            env_artifacts = envelope.get("artifacts") or []
            env_triples = sorted((str(item.get("step_id")), str(item.get("name")),
                                  str(item.get("sha256")))
                                 for item in env_artifacts if isinstance(item, dict))
            ledger_triples = sorted((art["step_id"], art["name"], art["sha256"])
                                    for art in ledger_artifacts)
            if env_triples != ledger_triples:
                _manifest_failure(failures, "N02_RESULT.json", "ENVELOPE_ARTIFACTS_MISMATCH")
            env_result = envelope.get("result") or {}
            result_actual = row / "RESULT.md"
            if (env_result.get("path") != task.get("result_rel_path")
                    or env_result.get("sha256") != task.get("result_sha256")
                    or env_result.get("bytes") != task.get("result_bytes")
                    or not result_actual.is_file()
                    or protocol.sha256_file(result_actual) != task.get("result_sha256")):
                _manifest_failure(failures, "N02_RESULT.json", "ENVELOPE_RESULT_MISMATCH")

        if task["state"] == "SUCCEEDED" and missing_expected:
            _manifest_failure(failures, "expected_artifacts",
                              "SUCCEEDED_WITH_MISSING_EXPECTED", missing=missing_expected)
        return {"ok": not failures, "checked": checked, "failures": failures,
                "expected_files": len(expected), "manifest_entries": len(entries),
                "missing_expected_artifacts": missing_expected,
                "state": task["state"], "bundle": str(row)}
    finally:
        if owns_store:
            store.close()
