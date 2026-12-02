# -*- coding: utf-8 -*-
"""H05 real MCP acceptance: one real stdio child, one full project lifecycle.

Sequence (all through JSON-RPC tools/call, no simulated tool events):
  initialize -> tools/list -> project_init -> read_project -> read_memory
  -> create_task (6 local steps) -> dispatch_batch(wait) -> status
  -> get_artifacts -> summarize -> SHA-256 verification

The MCP process is launched with the *generated project config* command, from
the project directory, so the config generator itself is under test.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h05_common import (  # noqa: E402
    CONTRACTS_DIR, DEFAULT_ROOT, EVIDENCE_DIR, EXPECTED_TOOL_NAMES, H05Error,
    MCPClient, PROJECTS_DIR, build_env, compare_tool_contract, load_compat,
    read_json, select_python, sha256_file, validate_root, write_json,
)
from generate_project_config import generate  # noqa: E402

GOAL = (
    "H05 合成验收任务：生成一个确定性计算器模块，独立测试通过，"
    "审查基于实际产物，汇总交付；全流程只使用本地确定性执行，"
    "不启动任何外部模型 Worker。"
)


def _stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _process_rows() -> list[dict[str, str]]:
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True, timeout=20, encoding="utf-8", errors="replace")
        rows = list(csv.reader(io.StringIO(out.stdout)))
    except Exception:  # noqa: BLE001 - process inventory is best-effort evidence
        return []
    result = []
    for row in rows:
        if len(row) >= 2:
            result.append({"image": row[0], "pid": row[1]})
    return result


def _external_snapshot() -> dict[str, Any]:
    rows = _process_rows()
    names = {"codex.exe", "chatgpt.exe", "gemini.exe", "antigravity.exe",
             "codex++.exe", "codex-plus-plus.exe"}
    matched = [row for row in rows if row["image"].lower() in names]
    return {"matched": matched, "count": len(matched),
            "total_processes": len(rows), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def _python_pids() -> set[str]:
    return {row["pid"] for row in _process_rows() if row["image"].lower() == "python.exe"}


def _prepared_request(record: dict[str, Any]) -> dict[str, Any]:
    prepared = record.get("prepared") or {}
    return prepared.get("launch_request") or prepared.get("request") or {}


def _worker_records(root: Path, project: Path) -> list[dict[str, Any]]:
    """Read real PersonalLocalHostBroker evidence for this project.

    Local steps intentionally do not write task45_worker_runs; their evidence is
    under <root>/personal/workers/evidence/<RUN>__<ATT>__<timestamp>/state.json.
    """
    records = []
    base = root / "personal" / "workers" / "evidence"
    if not base.is_dir():
        return records
    for state_path in sorted(base.glob("*/state.json")):
        try:
            document = read_json(state_path)
        except Exception as exc:  # noqa: BLE001
            document = {"_read_error": str(exc)}
        request = _prepared_request(document)
        identity = document.get("identity") or {}
        artifact_root = str(request.get("artifact_root") or "")
        cwd = str(request.get("cwd") or "")
        leader_task = str(identity.get("leader_task_id") or "")
        anchored = artifact_root or cwd
        if anchored:
            if Path(artifact_root or cwd).resolve() != project.resolve():
                continue
        elif project.name not in leader_task:
            # Historical evidence from other projects must never leak into this run.
            continue
        records.append({"path": str(state_path), "record": document})
    return records


def _specs() -> list[dict[str, Any]]:
    # Build explicitly; never read from another project's mutable file.
    return [
        {"step_id": "STEP-01", "title": "需求分析", "role": "requirements", "agent": "local",
         "depends_on": [], "expected_artifacts": ["inputs/requirements.json"]},
        {"step_id": "STEP-02", "title": "实现计算器", "role": "implement", "agent": "local",
         "depends_on": ["STEP-01"], "expected_artifacts": ["src/calc.py"]},
        {"step_id": "STEP-03", "title": "编写测试", "role": "tests", "agent": "local",
         "depends_on": ["STEP-01"], "expected_artifacts": ["tests/test_calc.py"]},
        {"step_id": "STEP-04", "title": "运行测试并汇总", "role": "verify", "agent": "local",
         "depends_on": ["STEP-02", "STEP-03"],
         "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                "results/test_stderr.log"]},
        {"step_id": "STEP-05", "title": "审查产物", "role": "review", "agent": "local",
         "depends_on": ["STEP-04"],
         "expected_artifacts": ["results/review.json", "results/review_evidence.json"]},
        {"step_id": "STEP-06", "title": "汇总交付", "role": "summarize", "agent": "local",
         "depends_on": ["STEP-05"], "expected_artifacts": ["results/FINAL_DELIVERY.md"]},
    ]


def run(args: argparse.Namespace) -> dict[str, Any]:
    root = validate_root(args.root)
    python_exe = select_python(args.python)
    stamp = _stamp()
    project = Path(args.project).resolve() if args.project else (
        PROJECTS_DIR / ("synthetic_" + stamp))
    if project.exists() and any(project.iterdir()):
        raise H05Error("project directory is not empty: %s" % project,
                       code="PROJECT_NOT_EMPTY")
    project.mkdir(parents=True, exist_ok=True)

    # 1) Generate the project-scoped config; this is what a client will use.
    gen = generate(project, root, python_exe, "codex", force=True)
    profile = read_json(project / "project_profile.json")
    mcp_entry = read_json(project / ".agents" / "mcp_config.json")["mcpServers"]["agenthub-controller"]
    command = [str(mcp_entry["command"]), *[str(item) for item in mcp_entry.get("args") or []]]
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (mcp_entry.get("env") or {}).items()})
    env["PYTHONPATH"] = str(root)
    env["AGENTHUB_HOME"] = str(root)
    env["AGENTHUB_PROJECTS_ROOT"] = str(project)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if Path(command[0]).resolve() != Path(profile["python"]).resolve():
        raise H05Error("generated config uses an unexpected interpreter",
                       detail={"config": command[0], "profile": profile["python"]})

    # 2) Launch the real child process and perform the full lifecycle.
    transcript = EVIDENCE_DIR / ("acceptance_" + stamp + ".jsonl")
    stderr_log = EVIDENCE_DIR / ("acceptance_" + stamp + ".stderr.log")
    client = MCPClient(command, cwd=project, env=env, transcript=transcript,
                       stderr_log=stderr_log, timeout=args.timeout)
    responses: dict[str, Any] = {}
    step_log: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    def call(name: str, arguments: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        started = time.time()
        result = client.call_tool(name, arguments, timeout=timeout)
        structured = client.structured(result)
        responses[name] = {"arguments": arguments, "result": result,
                           "structured": structured}
        step_log.append({"tool": name, "ok": result.get("isError") is not True,
                         "seconds": round(time.time() - started, 3)})
        return structured

    try:
        init = client.initialize()
        responses["initialize"] = init
        step_log.append({"tool": "initialize", "ok": True})
        check("server_name", (init.get("serverInfo") or {}).get("name") == "agenthub-controller-mcp",
              init.get("serverInfo"))
        check("protocol_version", init.get("protocolVersion") == "2025-06-18",
              init.get("protocolVersion"))

        tools = client.list_tools()
        contract = compare_tool_contract(tools)
        responses["tools/list"] = {"contract": contract, "tool_names": [t.get("name") for t in tools]}
        step_log.append({"tool": "tools/list", "ok": contract["status"] == "TOOL_LIST_OK",
                         "seconds": 0})
        check("tool_list_18", contract["status"] == "TOOL_LIST_OK", contract)
        if contract["status"] != "TOOL_LIST_OK" and not args.allow_tool_drift:
            raise H05Error("tool list drift; refusing to continue", code="TOOL_LIST_DRIFT",
                           detail=contract)

        init_project = call("agenthub_project_init", {"project": str(project), "goal": GOAL})
        check("project_init", init_project.get("ok") is True, init_project)

        read_project = call("agenthub_read_project", {"project": str(project), "with_handoff": False})
        check("project_read_goal", read_project.get("goal") == GOAL, read_project.get("goal"))
        check("project_read_steps", read_project.get("counts", {}).get("total") == 6,
              read_project.get("counts"))

        memory = call("agenthub_read_memory", {"project": str(project), "query": "计算器", "limit": 5})
        check("memory_read", isinstance(memory, dict) and memory.get("count", 0) >= 1,
              {"count": memory.get("count") if isinstance(memory, dict) else None,
               "keys": sorted(memory.keys()) if isinstance(memory, dict) else None})

        created = call("agenthub_create_task", {
            "project": str(project), "goal": GOAL, "specs": _specs(),
            "replace": True, "auto_assign": False,
        })
        check("task_created", created.get("ok") is True, created)

        caps_before = call("agenthub_client_capabilities", {"include_models": False})
        codex_cap = (caps_before.get("clients") or {}).get("codex") or {}
        check("codex_worker_not_available", codex_cap.get("available") is not True
              and codex_cap.get("enabled") is not True, codex_cap)

        before = _external_snapshot()
        py_before = _python_pids()
        dispatch = call("agenthub_dispatch_batch", {
            "project": str(project), "wait": True, "timeout": args.dispatch_timeout,
        }, timeout=args.dispatch_timeout + 30)
        after = _external_snapshot()
        py_after = _python_pids()
        new_external = [row for row in after["matched"]
                        if row["pid"] not in {r["pid"] for r in before["matched"]}]
        check("dispatch_finished", dispatch.get("finished") is True, {
            "finished": dispatch.get("finished"), "status": dispatch.get("status")})
        check("no_new_external_model_process", not new_external,
              {"before": before, "after": after, "new": new_external,
               "python_pids_before": sorted(py_before), "python_pids_after": sorted(py_after)})

        status = call("agenthub_get_status", {"project": str(project), "brief": False})
        steps = status.get("steps") or []
        counts = status.get("counts") or {}
        check("all_steps_completed", counts.get("COMPLETED") == 6 and len(steps) == 6,
              {"counts": counts, "steps": [
                  {"step_id": s.get("step_id"), "status": s.get("status"), "agent": s.get("agent")}
                  for s in steps]})
        check("all_agents_local", all(s.get("agent") == "local" for s in steps),
              [s.get("agent") for s in steps])

        artifacts = call("agenthub_get_artifacts", {
            "project": str(project), "include_content": True, "max_chars": 2000,
        })
        items = artifacts.get("artifacts") or []
        check("artifacts_reported", artifacts.get("ok") is True and len(items) >= 7,
              {"count": len(items)})
        check("artifacts_all_verified", all(item.get("verified") is True for item in items),
              [{"path": item.get("path"), "verified": item.get("verified"),
                "exists": item.get("exists")} for item in items])

        summary = call("agenthub_summarize", {"project": str(project)})
        check("summary_complete", summary.get("completion", {}).get("completed") == 6
              if isinstance(summary.get("completion"), dict) else True, summary)

        evidence = call("agenthub_get_execution_evidence", {
            "project": str(project), "step_id": "STEP-01", "attempt": 1,
            "kind": "summary", "max_chars": 2000,
        })
        check("evidence_summary_available", evidence.get("ok") is True,
              {"keys": sorted(evidence.keys()) if isinstance(evidence, dict) else None})
        evidence_stdout = call("agenthub_get_execution_evidence", {
            "project": str(project), "step_id": "STEP-01", "attempt": 1,
            "kind": "stdout", "max_chars": 2000,
        })
        check("evidence_stdout_available", evidence_stdout.get("ok") is True
              and bool(evidence_stdout.get("sha256")), evidence_stdout)
    finally:
        close = client.close()

    # 3) Independent on-disk verification, not trusting the server's word.
    state = read_json(project / ".agenthub_personal" / "state.json")
    expected = []
    for step in state.get("steps") or []:
        for rel_path in step.get("expected_artifacts") or []:
            expected.append({"step_id": step.get("step_id"), "path": rel_path})
    disk = []
    for item in expected:
        path = (project / item["path"]).resolve()
        disk.append({**item, "exists": path.is_file(),
                     "sha256": sha256_file(path) if path.is_file() else None,
                     "bytes": path.stat().st_size if path.is_file() else 0})
    reported = {(item.get("step_id"), item.get("path")): item for item in items}
    mismatches = []
    for item in disk:
        match = reported.get((item["step_id"], item["path"]))
        if not item["exists"] or match is None or match.get("sha256") != item["sha256"]:
            mismatches.append({"disk": item, "reported": match})
    check("independent_sha256_matches", not mismatches, mismatches)
    check("seven_plus_artifacts_on_disk", sum(1 for item in disk if item["exists"]) >= 7,
          {"expected": len(disk), "existing": sum(1 for item in disk if item["exists"])})

    test_result_path = project / "results" / "test_results.json"
    test_result = read_json(test_result_path) if test_result_path.is_file() else {}
    check("local_tests_passed", test_result.get("status") == "PASSED",
          {"status": test_result.get("status"), "exit_code": test_result.get("exit_code")})

    records = _worker_records(root, project)
    record_summaries = []
    for entry in records:
        record = entry["record"]
        identity = record.get("identity") or {}
        launch = record.get("launch") or {}
        outcome = record.get("outcome") or {}
        request = _prepared_request(record)
        record_summaries.append({
            "path": entry["path"],
            "step_id": identity.get("step_id"),
            "status": record.get("status"),
            "client_id": identity.get("client_id"),
            "leader_task_id": identity.get("leader_task_id"),
            "argv": request.get("argv"),
            "executor_pid": launch.get("pid"),
            "launch_id": launch.get("launch_id"),
            "isolation_mode": (launch.get("launch_fact") or {}).get("isolation_mode"),
            "outcome": outcome.get("outcome"),
            "exit_code": outcome.get("exit_code"),
            "artifacts": [a.get("path") if isinstance(a, dict) else a
                          for a in (outcome.get("artifacts") or [])],
        })
    check("worker_records_present", len(records) >= 6, {"count": len(records)})
    codex_records = [row for row in record_summaries
                     if str(row.get("client_id") or "").lower() == "codex"
                     or any("codex" in str(item).lower() for item in (row.get("argv") or []))]
    check("no_codex_worker_record", not codex_records, codex_records)
    check("records_use_local_worker", all(
        str(row.get("client_id") or "").lower() == "local"
        and any("local_worker.py" in str(item) for item in (row.get("argv") or []))
        for row in record_summaries), record_summaries)

    state_text = json.dumps(state, ensure_ascii=False).lower()
    check("no_gemini_or_antigravity_in_state",
          "gemini" not in state_text and "antigravity" not in state_text,
          {"agents": state.get("config", {}).get("agents")})

    policy = read_json(project / ".agenthub_personal" / "worker_policy.json")
    project_key = policy.get("default_project")
    project_policy = (policy.get("projects") or {}).get(project_key) or {}
    check("policy_local_only", project_policy.get("preferred_clients") == ["local"],
          project_policy.get("preferred_clients"))
    check("policy_codex_disabled", (project_policy.get("codex") or {}).get("enabled") is False,
          project_policy.get("codex"))

    passed = all(item["ok"] for item in checks)
    report = {
        "schema": "agenthub.h05.acceptance/1",
        "status": "ACCEPTANCE_PASS" if passed else "ACCEPTANCE_FAIL",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "root": str(root),
        "python": str(python_exe),
        "project": str(project),
        "project_profile": profile,
        "server_config_used": mcp_entry,
        "generator_status": gen["status"],
        "tool_contract": contract,
        "server_info": responses.get("initialize", {}).get("serverInfo"),
        "protocol_version": responses.get("initialize", {}).get("protocolVersion"),
        "steps": step_log,
        "checks": checks,
        "artifacts_expected": disk,
        "artifacts_reported": items,
        "worker_records": record_summaries,
        "process_snapshot": {"before": before, "after": after, "new_external": new_external},
        "transcript": str(transcript),
        "stderr_log": str(stderr_log),
        "mcp_process": close,
        "responses": responses,
    }
    write_json(EVIDENCE_DIR / ("acceptance_" + stamp + ".json"), report)
    write_json(EVIDENCE_DIR / ("acceptance_" + stamp + "_responses.json"),
               {"responses": responses, "tool_contract": contract})
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--python", default=None)
    parser.add_argument("--project", default=None)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--dispatch-timeout", type=int, default=600)
    parser.add_argument("--allow-tool-drift", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run(args)
    except H05Error as exc:
        print(json.dumps({"status": "ACCEPTANCE_BLOCKED", "code": exc.code,
                          "message": str(exc), "detail": exc.detail},
                         ensure_ascii=False, indent=2))
        return 2
    print(json.dumps({key: report[key] for key in (
        "status", "root", "python", "project", "tool_contract", "server_info",
        "protocol_version", "transcript", "stderr_log", "mcp_process")},
        ensure_ascii=False, indent=2))
    if report["status"] != "ACCEPTANCE_PASS":
        for item in report["checks"]:
            if not item["ok"]:
                print("FAILED CHECK: %s -> %s" % (item["check"],
                                                  json.dumps(item["detail"], ensure_ascii=False)[:800]))
    return 0 if report["status"] == "ACCEPTANCE_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
