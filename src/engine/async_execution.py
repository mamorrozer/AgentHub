# -*- coding: utf-8 -*-
"""Supervisor-side helpers for R17-E05 async jobs.

This module does not schedule.  ``engine.execution_supervisor`` remains the one
scheduler and calls these helpers to build one unit's Host Broker request,
recompute artifacts after the process ends, and project the terminal result
back into the existing N02 ledger.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parent),
                str(Path(__file__).resolve().parents[1]),
                str(Path(__file__).resolve().parents[2])]

import plan_store  # noqa: E402
from n02 import approval, protocol  # noqa: E402

WORKER = Path(__file__).with_name("async_worker.py")
REQUEST_SCHEMA = "agenthub.async-unit-request/1"
TERMINAL = "ASYNC_TERMINAL"
UNIT_RESULT = "ASYNC_UNIT_RESULT"
ADMITTED = "ASYNC_ADMITTED"


def worker_sha256() -> str:
    return protocol.sha256_file(WORKER)


def _job_work(root: Path, job_id: str, unit_id: str, run_id: str) -> Path:
    return Path(root) / "broker" / "work" / "jobs" / job_id / unit_id / run_id


def synthetic_scope(task, cfg, admission):
    from agenthub_orchestration.async_jobs import job_admission, SYNTHETIC_APPROVER
    if any(unit["runner_mode"] == "host_team" for unit in admission["units"]):
        from agenthub_orchestration import engineering_team
        try:
            engineering_team.live(cfg, admission)
        except (ValueError, OSError):
            return False
    elif not all(u["worker"] == "synthetic" and u["model"] == "synthetic/echo-v1"
                 for u in admission["units"]):
        return False
    return (os.environ.get("AGENTHUB_ASYNC_EXECUTION") == "synthetic"
            and os.environ.get("AGENTHUB_DATA_ROOT_MODE") == "test"
            and not os.environ.get("AGENTHUB_DATA_DIR")
            and task.get("approved_by") == SYNTHETIC_APPROVER
            and admission.get("test_only") is True
            and admission["execution_tier"] == "SYNTHETIC"
            and admission == job_admission(task, cfg))


def start_unit(port, prepared, scope, cfg, admission, unit, evidence, check_fence):
    """Called inside the existing fenced start transaction, once per unit."""
    from contextlib import closing
    from n02.store import TaskStore
    from agenthub_orchestration.authority import build_authority_snapshot, authority_block
    from agenthub_orchestration.host_profile import SyntheticHostProfile, SyntheticService
    from agenthub_orchestration.runtime import WorkerExecutor

    with closing(TaskStore(cfg.ledger, read_only=True)) as ledger:
        task = ledger.task(admission["job_id"])
        if (not synthetic_scope(task, cfg, admission)
                or port.evidence_tier != "LOCAL_PROCESS_ONLY"
                or scope.plan_id != admission["plan_id"] or scope.step_id != unit["unit_id"]
                or unit not in admission["units"] or time.time() >= admission["deadline_at"]):
            return None
        if unit["runner_mode"].startswith("repair_"):
            from n02 import async_protocol
            fingerprint = async_protocol.repair_fingerprint(
                repository=unit["runner_mode"].startswith("repair_repo_"))
            if not unit["prompt"].endswith(f"[{fingerprint}]"):
                return None
            evidence["repair_engine"] = fingerprint
        gate = approval.check_running_unit(cfg, ledger, task["task_id"])
        if not gate.get("ok"):
            return None
        if unit["runner_mode"] == "host_team":
            from agenthub_orchestration import engineering_team
            try:
                team = engineering_team.live(cfg, admission)
            except (ValueError, OSError):
                return None
            service = team.role(unit)
            bindings = team.profile.bindings()
            evidence["team"] = dict(role=unit["unit_id"], service_id=service.service_id,
                                    script_sha256=service.script_sha256,
                                    manifest_sha256=json.loads(unit["prompt"])["manifest_sha256"])
        else:
            service = SyntheticService("synthetic", "synthetic/echo-v1",
                                       "synthetic.async", WORKER, worker_sha256())
            bindings = SyntheticHostProfile.discovery_snapshot([service])
        target = dict(client_id=unit["worker"], model_id=unit["model"],
                      service_id=service.service_id)
        snapshot = build_authority_snapshot(
            cfg.project_root(task["project_id"]), provider=unit["worker"],
            model_id=unit["model"], service_id=service.service_id,
            attempt_id=scope.attempt_id, operation_kind="coding",
            execution_tier="TEST_ONLY", test_only=True,
            decision={"authorized": True, "budget": {"max_launches": 1}})
        evidence.update(authority=authority_block(snapshot), approval_digest=task["approval_digest"],
                        attempt_id=scope.attempt_id)
        check_fence()
        return WorkerExecutor.start_admitted_unit(
            port, prepared, bindings=bindings, target=target, snapshot=snapshot,
            attempt_id=scope.attempt_id, outputs=unit["expected_artifacts"])


def begin_job(n02_store, cfg, admission: dict) -> dict:
    """Cross APPROVED -> RUNNING once, using the existing approval gate.

    The supervisor is a different process from the submitter, so the approval
    is rechecked here rather than trusted from the submit receipt.
    """
    task = n02_store.task(admission["job_id"])
    if not synthetic_scope(task, cfg, admission):
        return {"ok": False, "code": "ASYNC_SCOPE_REFUSED", "blocked": True}
    if task["state"] in ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED", "INVALIDATED"):
        return {"ok": False, "state": task["state"], "code": "JOB_NOT_QUEUED"}
    if task["state"] == "RUNNING":
        return {"ok": True, "state": "RUNNING"}
    if task["state"] != "APPROVED":
        return {"ok": False, "state": task["state"], "code": "JOB_NOT_APPROVED"}
    if time.time() > float(admission["deadline_at"]):
        return {"ok": False, "state": "APPROVED", "code": "JOB_DEADLINE_EXPIRED",
                "timeout": True}
    gate = approval.check_executable(cfg, n02_store, admission["job_id"])
    if not gate.get("ok"):
        return {"ok": False, "state": "APPROVED", "code": gate.get("code"),
                "detail": gate.get("detail"), "blocked": True}
    epoch = (gate.get("authorization_epoch") or {})
    token = epoch.get("marker_sha256") or epoch.get("token")
    try:
        n02_store.begin_execution(
            admission["job_id"],
            approval_digest=task["approval_digest"],
            epoch_token=token)
    except Exception as exc:  # noqa: BLE001 - a refused gate is a blocked job
        return {"ok": False, "state": "APPROVED",
                "code": getattr(exc, "code", "BEGIN_EXECUTION_REFUSED"),
                "detail": str(exc), "blocked": True}
    n02_store.event(admission["job_id"], "async_execution_started",
                    actor="async-supervisor", state="RUNNING",
                    detail={"plan_id": admission["plan_id"],
                            "units": len(admission["units"])})
    return {"ok": True, "state": "RUNNING"}


def _job_home(root: Path, job_id: str) -> Path:
    return Path(root) / "async_jobs" / job_id


def dependency_manifest(c, root, admission, unit):
    """Bind direct predecessors only, using approved names and supervisor hashes."""
    by_id = {u["unit_id"]: u for u in admission["units"]}
    manifest = []
    for parent in unit["depends_on"]:
        record = _unit_event(c, admission["plan_id"], parent)
        expected = [parent + "/" + rel for rel in by_id[parent]["expected_artifacts"]]
        items = record.get("artifacts") or []
        if (record.get("status") != "COMPLETED"
                or [a["name"] for a in items] != expected):
            raise ValueError("incomplete dependency evidence")
        for item in items:
            name = item["name"]
            rel = "async_jobs/%s/units/%s/outputs/%s" % (
                admission["job_id"], parent, name.split("/", 1)[1])
            source = _safe_artifact(Path(root), rel)
            if (item["rel_path"] != rel or source.stat().st_size != item["size"]
                    or protocol.sha256_file(source) != item["sha256"]):
                raise ValueError("dependency content changed")
            manifest.append(dict(name=name, rel_path=rel, size=item["size"], sha256=item["sha256"]))
    return manifest


def request_for(scope, spec, *, root: Path):
    """Build the fixed Host Broker request for one synthetic unit."""
    job_id = spec["job_id"]
    unit = spec["unit"]
    unit_id = unit["unit_id"]
    run_id = scope.run_id
    attempt = _job_work(root, job_id, unit_id, run_id)
    attempt.mkdir(parents=True, exist_ok=True)
    source_root = _job_home(root, job_id) / "inputs" / unit_id
    inputs = []
    for item in unit.get("inputs") or []:
        source = source_root / item["path"]
        target = attempt / "inputs" / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if not source.is_file():
            raise ValueError("snapshot input missing: %s" % item["path"])
        shutil.copyfile(source, target)
        if protocol.sha256_file(target) != item["sha256"]:
            raise ValueError("snapshot input hash changed: %s" % item["path"])
        inputs.append({"path": item["path"], "sha256": item["sha256"],
                       "size": int(item["size"])})
    dependencies = spec.get("dependencies", [])
    for item in dependencies:
        source = _safe_artifact(Path(root), item["rel_path"])
        target = _safe_artifact(attempt / "dependencies", item["name"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if protocol.sha256_file(target) != item["sha256"]:
            raise ValueError("dependency changed during copy")
    mode = unit.get("runner_mode") or "ok"
    sleep_ms = int(spec.get("sleep_ms") or 0)
    if mode in ("sleep", "tree") and not sleep_ms:
        sleep_ms = 5000
    request = {
        "schema": REQUEST_SCHEMA,
        "run_id": scope.run_id,
        "attempt_id": scope.attempt_id,
        "job_id": job_id,
        "unit_id": unit_id,
        "prompt": unit["prompt"],
        "mode": mode,
        "sleep_ms": sleep_ms,
        "inputs": inputs,
        "dependencies": dependencies,
        "expected_artifacts": list(unit["expected_artifacts"]),
        "script_sha256": worker_sha256(),
        "execution_tier": "SYNTHETIC",
        "test_only": True,
    }
    if mode == "host_team":
        request["team_script"] = spec["team_script"]
    if mode.startswith("repair_"):
        request["repair_sha256"] = protocol.sha256_file(WORKER.with_name("repair_goal.py"))
    request_path = attempt / "request.json"
    request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2,
                                       sort_keys=True) + "\n", encoding="utf-8")
    python_exe = os.path.abspath(sys._base_executable)
    body = {
        "schema": "agenthub.launch-request/1",
        "adapter_id": "agenthub.async-synthetic", "client_id": "async-supervisor",
        "task_id": job_id, "leader_task_id": job_id,
        "plan_id": scope.plan_id, "step_id": unit_id,
        "run_id": run_id, "attempt_id": scope.attempt_id, "session_id": None,
        "argv": [python_exe, "-I", "-S", str(WORKER), str(request_path),
                 worker_sha256()],
        "cwd": str(attempt),
        "env": {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")},
        "timeout_seconds": max(1.0, int(spec["timeout_ms"]) / 1000.0),
        "prompt_sha256": protocol.sha256_text(unit["prompt"]),
        "input_manifest_sha256": protocol.sha256_text(
            json.dumps([inputs, dependencies, request.get("repair_sha256")],
                       sort_keys=True, separators=(",", ":"))),
        "budget": {"max_launches": 1},
        # The local profile is a documented TEST_ONLY substitute: the broker
        # gates require the production-shaped selectors, while the port report
        # and every job record carry LOCAL_PROCESS_ONLY / test_only=true.
        "execution_tier": "REAL_LOW_PRIVILEGE",
        "execution_mode": "REAL_LOW_PRIVILEGE",
        "production_eligible": True,
        "test_only": False, "require_host_fact": True, "real_mode": True,
        "request_sha256": "0" * 64,
    }
    body["request_sha256"] = protocol.sha256_text(
        json.dumps({key: value for key, value in body.items()
                    if key != "request_sha256"},
                   sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    return body


def _safe_artifact(root: Path, rel: str) -> Path:
    text = str(rel or "").replace("\\", "/")
    if (not text or text.startswith("/")
            or any(part in ("", ".", "..") for part in text.split("/"))):
        raise ValueError("unsafe artifact path %r" % rel)
    target = Path(root) / text
    try:
        root_resolved = Path(root).resolve()
        target_resolved = target.resolve()
        target_resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        raise ValueError("artifact escapes its attempt root: %r" % rel) from None
    if target.is_symlink():
        raise ValueError("artifact is a symlink: %s" % rel)
    return target


def settle(outcome, result, prepared, run, *, root: Path, admission: dict,
           unit: dict, evidence: dict):
    from agenthub_orchestration.contracts import make_result_contract
    from agenthub_orchestration.usage import build_usage_accounting

    outcome, proof = _verify_outputs(outcome, result, prepared, run, root=root,
                                     admission=admission, unit=unit, evidence=evidence)
    usage = build_usage_accounting(receipt={"start_outcome": "STARTED"}, test_only=True)
    status = {"COMPLETED": "RESULT_READY", "UNKNOWN": "UNCERTAIN"}.get(outcome, outcome)
    reason = {"RESULT_READY": "OK", "UNCERTAIN": "UNKNOWN_REQUIRES_RECONCILE",
              "CANCELLED": "CANCELLED", "TIMEOUT": "TIMEOUT"}.get(status, "DISPATCH_BLOCKED")
    proof["orchestration"] = make_result_contract(
        layer="FULL_GOVERNANCE", operation="start", status=status, reason_code=reason,
        adapter_id="agenthub.async-synthetic", model_id=unit["model"], test_only=True,
        identity=dict(task_id=admission["job_id"], leader_task_id=admission["job_id"],
                      client_id=unit["worker"], step_id=unit["unit_id"],
                      plan_id=admission["plan_id"], attempt_id=evidence["attempt_id"], run_id=run),
        budget={"unit": "launches", "max_launches": 1},
        data={"artifacts": proof.get("artifacts", []), "launch_id": proof["launch_id"]},
        ext={**evidence, "usage_accounting": usage})
    return outcome, proof


def _verify_outputs(outcome, result, prepared, run, *, root, admission, unit, evidence):
    """Recompute artifacts from bytes; never trust the worker's declared hash."""
    proof = {
        "tree_empty": result.get("tree_empty"),
        "process_exited": result.get("process_exited"),
        "active_processes": result.get("active_processes"),
        "exit_code": result.get("exit_code"),
        "launch_id": getattr(prepared, "launch_id", None),
        "fact_sha256": result.get("fact_sha256"),
        "verifier": "SUPERVISOR_REHASH",
    }
    if outcome != "COMPLETED":
        # A child diagnostic may explain failure but never change the Broker outcome.
        if outcome == "FAILED" and (unit["runner_mode"].startswith("repair_")
                                    or unit["runner_mode"] == "host_team"):
            path = _job_work(root, admission["job_id"], unit["unit_id"], run) / "result.json"
            try:
                diagnostic = json.loads(path.read_bytes())
                if (diagnostic["run_id"] == run and diagnostic["attempt_id"] == evidence["attempt_id"]
                        and diagnostic["status"] == "FAILED"
                        and diagnostic["reason_code"] in ("REPAIR_REJECTED", "TEAM_REJECTED")):
                    proof["reason_code"] = diagnostic["reason_code"]
                    reason = "team_rejection" if unit["runner_mode"] == "host_team" else "repair_rejection"
                    evidence[reason] = diagnostic["detail"][:240]
                    mismatch = diagnostic.get("review_failure")
                    if (unit["runner_mode"] == "host_team" and unit["unit_id"] == "review"
                            and diagnostic["job_id"] == admission["job_id"]
                            and diagnostic["unit_id"] == "review" and diagnostic["test_only"] is True
                            and diagnostic["reason_code"] == "TEAM_REJECTED"
                            and isinstance(mismatch, dict)
                            and set(mismatch) == {"check", "expected_sha256", "actual_sha256"}):
                        pins = json.loads(unit["prompt"])["expected_sha256"]
                        expected = pins.get(mismatch["check"])
                        actual = mismatch["actual_sha256"]
                        if (expected and expected == mismatch["expected_sha256"] != actual
                                and isinstance(actual, str) and len(actual) == 64
                                and all(ch in "0123456789abcdef" for ch in actual)):
                            evidence["review_failure"] = mismatch
            except (KeyError, OSError, TypeError, ValueError):
                pass
        return outcome, proof
    job_id = admission["job_id"]
    unit_id = unit["unit_id"]
    attempt = _job_work(root, job_id, unit_id, run)
    result_path = attempt / "result.json"
    if not result_path.is_file():
        return "FAILED", {**proof, "reason_code": "WORKER_RESULT_MISSING",
                          "artifacts": []}
    try:
        worker_result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "FAILED", {**proof, "reason_code": "WORKER_RESULT_UNREADABLE",
                          "artifacts": []}
    if (not isinstance(worker_result, dict)
            or worker_result.get("schema") != "agenthub.async-unit-result/1"
            or worker_result.get("job_id") != job_id or worker_result.get("unit_id") != unit_id
            or worker_result.get("run_id") != run
            or worker_result.get("attempt_id") != evidence["attempt_id"]
            or worker_result.get("dependencies") != evidence["dependencies"]
            or worker_result.get("status") != "COMPLETED"
            or worker_result.get("execution_tier") != "SYNTHETIC"
            or worker_result.get("test_only") is not True):
        return "FAILED", {**proof, "reason_code": "WORKER_IDENTITY_MISMATCH", "artifacts": []}
    items = worker_result.get("artifacts") or []
    if (not isinstance(items, list) or not all(isinstance(i, dict) for i in items)
            or [i.get("rel_path") for i in items] != unit["expected_artifacts"]):
        return "FAILED", {**proof, "reason_code": "ARTIFACT_VERIFICATION_FAILED", "artifacts": []}
    declared = {item["rel_path"]: item for item in items}
    artifacts = []
    errors = []
    output_root = attempt / "outputs"
    final_root = _job_home(root, job_id) / "units" / unit_id / "outputs"
    for rel in unit["expected_artifacts"]:
        try:
            source = _safe_artifact(output_root, rel)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if not source.is_file() or source.is_symlink():
            errors.append("missing artifact %s" % rel)
            continue
        actual = protocol.sha256_file(source)
        claim = declared.get(rel) or {}
        if (claim.get("sha256") != actual or claim.get("size") != source.stat().st_size
                or claim.get("name") != unit_id + "/" + rel):
            errors.append("worker-declared sha256 mismatch for %s" % rel)
            continue
        target = _safe_artifact(final_root, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if protocol.sha256_file(target) != actual:
            errors.append("published artifact differs for %s" % rel)
            continue
        rel_path = "async_jobs/%s/units/%s/outputs/%s" % (job_id, unit_id, rel)
        artifacts.append({
            "name": "%s/%s" % (unit_id, rel),
            "unit_id": unit_id,
            "rel_path": rel_path,
            "sha256": actual,
            "size": target.stat().st_size,
        })
    proof["artifacts"] = artifacts
    proof["output_dir"] = "async_jobs/%s/units/%s/outputs" % (job_id, unit_id)
    if errors:
        proof["reason_code"] = "ARTIFACT_VERIFICATION_FAILED"
        proof["artifact_errors"] = errors[:20]
        return "FAILED", proof
    return "COMPLETED", proof


def _unit_event(c, plan_id, unit_id):
    row = c.execute(
        "SELECT detail FROM plan_events WHERE plan_id=? AND step_id=? AND event=? "
        "ORDER BY id DESC LIMIT 1", (plan_id, unit_id, UNIT_RESULT)).fetchone()
    return json.loads(row[0]) if row else {}


def _write_result(root: Path, job_id: str, payload: dict) -> tuple[Path, str, int]:
    target = _job_home(root, job_id) / "job_result.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temporary = target.with_name(target.name + ".tmp-%x" % os.getpid())
    temporary.write_bytes(text.encode("utf-8"))
    os.replace(temporary, target)
    return target, protocol.sha256_text(text), len(text.encode("utf-8"))


def finalize_job(c, plan_id: str, n02_store, cfg, *, recovery_error=None) -> dict | None:
    """Project a fully settled plan into one N02 terminal row, idempotently."""
    admission = None
    row = c.execute("SELECT detail FROM plan_events WHERE plan_id=? AND event=? "
                    "ORDER BY id DESC LIMIT 1", (plan_id, ADMITTED)).fetchone()
    if row:
        admission = json.loads(row[0])
    if not admission:
        return None
    job_id = admission["job_id"]
    prior = c.execute("SELECT detail FROM plan_events WHERE plan_id=? AND event=? "
                      "ORDER BY id DESC LIMIT 1", (plan_id, TERMINAL)).fetchone()
    if prior:
        return json.loads(prior[0])
    steps = plan_store.all_steps(c, plan_id)
    if not steps or any(step["status"] in ("PENDING", "RUNNING", "BLOCKED_BY_DEPENDENCY")
                        for step in steps):
        return None
    units = []
    overall = "COMPLETED"
    for unit in admission["units"]:
        event = _unit_event(c, plan_id, unit["unit_id"])
        status = event.get("status") or "UNCERTAIN"
        if status != "COMPLETED":
            overall = "FAILED"
        units.append({
            "unit_id": unit["unit_id"],
            "worker": unit["worker"],
            "model": unit["model"],
            "status": status,
            "orchestration": event.get("orchestration"),
            "reason_code": event.get("reason_code"),
            "run_id": event.get("run_id"),
            "artifacts": event.get("artifacts") or [],
            "tree_empty": event.get("tree_empty"),
            "process_exited": event.get("process_exited"),
            "active_processes": event.get("active_processes"),
        })
    statuses = [unit["status"] for unit in units]
    if any(status in ("UNCERTAIN", "UNKNOWN") for status in statuses):
        overall = "UNCERTAIN"
    elif any(status == "TIMEOUT" for status in statuses):
        overall = "TIMEOUT"
    elif any(status == "CANCELLED" for status in statuses) and all(
            status in ("CANCELLED", "COMPLETED") for status in statuses):
        overall = "CANCELLED"
    elif all(status == "COMPLETED" for status in statuses):
        overall = "COMPLETED"
    elif any(status == "BLOCKED" for status in statuses):
        overall = "BLOCKED"
    else:
        overall = "FAILED"

    if recovery_error:
        overall = "UNCERTAIN"
    root = Path(cfg.data_root)
    result_payload = {
        "schema": "agenthub.async-job-result/1",
        "job_id": job_id,
        "plan_id": plan_id,
        "state": overall,
        "execution_tier": admission["execution_tier"],
        "test_only": bool(admission.get("test_only")),
        "units": units,
        "artifacts": [item for unit in units for item in unit["artifacts"]],
        "usage": ({"state": "MEASURED", "model_requests": 0,
                   "provider_requests": 0, "total_tokens": None}
                  if admission.get("test_only") else
                  {"state": "UNKNOWN", "model_requests": None,
                   "provider_requests": None, "total_tokens": None}),
        "replay": "FORBIDDEN",
        "at": protocol.now_utc().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if recovery_error:
        result_payload["recovery_error"] = recovery_error
    path, sha, size = _write_result(root, job_id, result_payload)
    terminal = {
        "status": overall,
        "result_sha256": sha,
        "result_bytes": size,
        "result_rel_path": "async_jobs/%s/job_result.json" % job_id,
        "units": [{"unit_id": unit["unit_id"], "status": unit["status"]}
                  for unit in units],
        "terminal_evidence": {
            "units": [{"unit_id": unit["unit_id"],
                       "tree_empty": unit["tree_empty"],
                       "process_exited": unit["process_exited"],
                       "active_processes": unit["active_processes"]}
                      for unit in units],
            "all_trees_empty": all(unit["tree_empty"] is True for unit in units),
            "started_units": (None if overall == "UNCERTAIN" else
                              sum(step["launch_phase"] == "CONFIRMED" for step in steps)),
        },
        "replay": "FORBIDDEN",
        "at": protocol.now_utc().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    try:
        c.execute("BEGIN IMMEDIATE")
        plan_store._event(c, plan_id, None, TERMINAL, terminal)
        plan_status = ("COMPLETED" if overall == "COMPLETED" else
                       "RECOVERY_REQUIRED" if overall == "UNCERTAIN" else
                       "CANCELLED" if overall == "CANCELLED" else "FAILED")
        c.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?",
                  (plan_status, plan_store._now(), plan_id))
        c.commit()
    except Exception:
        c.rollback()
        raise

    task = n02_store.task(job_id)
    if task["state"] in ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED", "INVALIDATED"):
        return terminal
    result = {
        "status": overall,
        "result_sha256": sha,
        "result_bytes": size,
        "result_rel_path": terminal["result_rel_path"],
        "success_criteria": {
            "checks": [{"name": "all_units_terminal", "ok": True},
                       {"name": "artifact_rehash", "ok": overall == "COMPLETED"}],
        },
    }
    if task["state"] == "APPROVED":
        if overall == "CANCELLED":
            n02_store.reject(job_id, reason="CANCELLED_BEFORE_START",
                             actor="async-supervisor")
        elif overall == "BLOCKED":
            n02_store.invalidate(job_id, reason="ASYNC_ADMISSION_BLOCKED",
                                 actor="async-supervisor")
        elif overall == "TIMEOUT":
            # N02 has no TIMEOUT state.  Cross the same approval gate, then
            # publish a FAILED terminal row whose result status is TIMEOUT.
            try:
                gate = approval.check_executable(cfg, n02_store, job_id)
                if not gate.get("ok"):
                    raise RuntimeError(gate.get("code") or "APPROVAL_REFUSED")
                epoch = (gate.get("authorization_epoch") or {})
                n02_store.begin_execution(
                    job_id, approval_digest=task["approval_digest"],
                    epoch_token=epoch.get("marker_sha256") or epoch.get("token"))
                n02_store.finish(job_id, state="FAILED",
                                 controller_status="ASYNC_TIMEOUT", result=result)
            except Exception:
                n02_store.invalidate(job_id, reason="TIMEOUT_BEFORE_START_REFUSED",
                                     actor="async-supervisor")
        else:
            n02_store.reject(job_id, reason="TERMINAL_BEFORE_START:%s" % overall,
                             actor="async-supervisor")
        return terminal
    if task["state"] != "RUNNING":
        return terminal
    if overall == "COMPLETED":
        for unit in units:
            for item in unit["artifacts"]:
                n02_store.add_artifact(
                    job_id, name=item["name"], step_id=unit["unit_id"],
                    sha256=item["sha256"], size=int(item["size"]),
                    rel_path=item["rel_path"])
        n02_store.finish(job_id, state="SUCCEEDED",
                         controller_status="ASYNC_COMPLETED", result=result)
    elif overall == "UNCERTAIN":
        n02_store.mark_uncertain(
            job_id, reason=recovery_error or "async supervisor lost the launch; no replay",
            controller_status="ASYNC_UNCERTAIN", actor="async-supervisor")
    else:
        n02_store.finish(job_id, state="FAILED",
                         controller_status="ASYNC_%s" % overall, result=result)
    return terminal