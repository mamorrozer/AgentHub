"""Execution runners for the 4 benchmark paths across all 10 scenarios.

Paths:
  1. direct_single_agent
  2. native_subsession
  3. agenthub_fastpath
  4. agenthub_hybrid

Every path runs against a fresh isolated workspace copy, executes deterministic
fake workers (0 real LLM calls), writes real A01/B04 artifacts, runs A03/A04/B01/B04/B05
modules, and executes the unified local quality gate (py_compile + unittest + mutation).
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from .fake_workers import apply_scenario_solution, emit_run_artifacts
from .scenarios import run_quality_gate, stage_workspace

PATHS = (
    "direct_single_agent",
    "native_subsession",
    "agenthub_fastpath",
    "agenthub_hybrid",
)


def _build_prompt(
    scenario: dict[str, Any],
    workspace: Path,
    *,
    compact: bool,
    effops: dict[str, Any],
    include_history_noise: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Assemble worker prompt and audit it using A03 context_audit."""
    context_audit = effops["context_audit"]
    contract = scenario["contract"]
    goal = scenario["goal"]

    files_map: dict[str, str] = {}
    for p in sorted(workspace.rglob("*")):
        if not p.is_file() or ".g02_runs" in p.parts:
            continue
        rel = p.relative_to(workspace).as_posix()
        files_map[rel] = p.read_text(encoding="utf-8", errors="replace")

    if compact:
        terms = list(scenario.get("required_facts") or []) + ["src", "test"]
        selection = context_audit.select_files(files_map, terms, budget_chars=3000, max_files=4)
        selected_blocks = [
            f"### File: {rel}\n{files_map[rel]}" for rel in selection["selected"] if rel in files_map
        ]
        prompt = (
            f"# Goal\n{goal}\n\n"
            f"# Contract\n{contract}\n\n"
            f"# Files\n" + ("\n\n".join(selected_blocks) if selected_blocks else "(none)")
        )
    else:
        history_block = ""
        if include_history_noise and "docs/long_transcript.log" in files_map:
            history_block = f"\n\n# History\n{files_map['docs/long_transcript.log']}"
        file_blocks = [f"### File: {k}\n{v}" for k, v in files_map.items() if k != "docs/long_transcript.log"]
        prompt = (
            f"# Goal\n{goal}\n\n"
            f"# Contract\n{contract}\n\n"
            f"# Files\n" + ("\n\n".join(file_blocks) if file_blocks else "(none)")
            + history_block
        )

    audit = context_audit.audit(
        prompt,
        contract=contract,
        budget_chars=24000,
        required_facts=scenario.get("required_facts") or [],
        observed_tokens=None,
    )
    return prompt, audit


def _run_a04_polling(effops: dict[str, Any], *, incremental_mode: bool, steps: int = 3) -> dict[str, Any]:
    """Measure controller polling bytes & cursor resume via A04 incremental."""
    incremental = effops["incremental"]
    events = incremental.events_from_lines([
        json.dumps({
            "seq": idx,
            "task_id": f"STEP-{(idx % max(1, steps)) + 1:02d}",
            "event": "STATE_TRANSITION" if idx % 10 else "ARTIFACT",
            "values": {"to": "RUNNING" if idx < 995 else "RESULT_READY"},
        })
        for idx in range(1, 101)
    ])
    poll_calls = 4
    total_bytes = 0
    cursor = 0
    missed = 0
    for poll_idx in range(poll_calls):
        mode = "delta" if incremental_mode else "full"
        use_cursor = cursor if incremental_mode else 0
        resp = incremental.query(events, use_cursor, mode=mode)
        total_bytes += resp["bytes"]
        cursor = resp["cursor"]
        if poll_idx == 1 and incremental_mode:
            # simulate disconnect & resume from cursor with 1 new event appended
            events.append(incremental.Event(
                seq=101, step_id="STEP-01", kind="STATE_TRANSITION",
                values={"to": "RESULT_READY"}, raw='{"seq":101}'
            ))
            resumed = incremental.query(events, cursor, mode="delta")
            total_bytes += resumed["bytes"]
            if resumed["cursor"] != 101:
                missed += 1
            cursor = resumed["cursor"]
    return {
        "poll_calls": poll_calls,
        "poll_bytes": total_bytes,
        "cursor_resumed": incremental_mode,
        "missed_events": missed,
    }


def _simulate_path(
    scenario: dict[str, Any],
    path_name: str,
    effops: dict[str, Any],
    cost_model: dict[str, float],
) -> dict[str, Any]:
    """Compute SIMULATED column metrics via B01 + B04 + B05 (PREDICTED_NOT_MEASURED)."""
    fastpath = effops["fastpath"]
    schedule_sim = effops["schedule_sim"]
    dispatch_queue = effops["dispatch_queue"]

    comp = scenario["complexity"]
    task = fastpath.Task(
        task_id=scenario["id"],
        kind=comp["kind"],
        modules=comp["modules"],
        files_touched=comp["files_touched"],
        independent_tracks=comp["independent_tracks"],
        dependency_depth=comp["dependency_depth"],
        risk=comp["risk"],
        has_user_plan=comp.get("has_user_plan", False),
        needs_review=comp.get("needs_review", False),
        shared_write_target=comp.get("shared_write_target", False),
        tags=list(comp.get("tags") or []),
    )
    b01_route = fastpath.decide(task)
    agy_s = float(cost_model["agy_step_seconds"])
    ext_s = float(cost_model["external_worker_seconds"])
    loc_s = float(cost_model["local_step_seconds"])
    sid = scenario["id"]

    if sid == "S10_offline_deterministic":
        if path_name in ("agenthub_fastpath", "agenthub_hybrid"):
            nodes = [schedule_sim.Node("LOCAL-VERIFY", loc_s, client="local")]
            sim_critical = schedule_sim.simulate(nodes, policy="critical")
            sim_fifo = schedule_sim.simulate(nodes, policy="fifo")
            return {
                "evidence_kind": "PREDICTED_NOT_MEASURED",
                "route": "local",
                "predicted_wall_seconds": sim_critical["makespan"],
                "predicted_critical_path_seconds": sim_critical["makespan"],
                "predicted_fifo_seconds": sim_fifo["makespan"],
                "predicted_model_calls": 0,
                "predicted_antigravity_calls": 0,
                "b01_decision": b01_route.as_dict(),
            }
        # direct / native_subsession still invoke AI
        startup = cost_model["direct_startup_seconds"] if path_name == "direct_single_agent" else cost_model["native_subsession_spawn_seconds"]
        nodes = [schedule_sim.Node("AI-RUN", agy_s * 0.4 + startup, client="antigravity")]
        sim_critical = schedule_sim.simulate(nodes, policy="critical")
        return {
            "evidence_kind": "PREDICTED_NOT_MEASURED",
            "route": path_name,
            "predicted_wall_seconds": sim_critical["makespan"],
            "predicted_critical_path_seconds": sim_critical["makespan"],
            "predicted_fifo_seconds": sim_critical["makespan"],
            "predicted_model_calls": 1 if path_name == "direct_single_agent" else 2,
            "predicted_antigravity_calls": 1 if path_name == "direct_single_agent" else 2,
            "b01_decision": b01_route.as_dict(),
        }

    if sid == "S08_multi_project_concurrent":
        if path_name == "direct_single_agent":
            nodes = [
                schedule_sim.Node("A1", 12.0, client="antigravity"),
                schedule_sim.Node("A2", 10.0, deps=("A1",), client="antigravity"),
                schedule_sim.Node("B1", 15.0, deps=("A2",), client="antigravity"),
                schedule_sim.Node("B2", 8.0, deps=("B1",), client="antigravity"),
                schedule_sim.Node("C1", 8.0, deps=("B2",), client="antigravity"),
            ]
            sim = schedule_sim.simulate(nodes, policy="fifo", client_limit=1)
            return {
                "evidence_kind": "PREDICTED_NOT_MEASURED",
                "route": "sequential_single_agent",
                "predicted_wall_seconds": sim["makespan"],
                "predicted_critical_path_seconds": sim["makespan"],
                "predicted_fifo_seconds": sim["makespan"],
                "predicted_model_calls": 1,
                "predicted_antigravity_calls": 1,
                "b01_decision": b01_route.as_dict(),
            }
        # Use B05 dispatch_queue simulation for concurrent multi-project paths
        if path_name == "native_subsession":
            tasks = [
                dispatch_queue.Task("A1", "Alpha", "agy", duration=12.0, priority=2),
                dispatch_queue.Task("A2", "Alpha", "agy", duration=10.0, priority=1, deps=("A1",)),
                dispatch_queue.Task("B1", "Beta", "agy", duration=15.0, priority=5, resources=("desk-1",)),
                dispatch_queue.Task("B2", "Beta", "agy", duration=8.0, priority=4, resources=("desk-1",)),
                dispatch_queue.Task("C1", "Gamma", "agy", duration=8.0, priority=0),
            ]
            qres = dispatch_queue.simulate(tasks, global_limit=2, client_limits={"agy": 2})
            wall = round(qres["makespan"] + cost_model["native_subsession_spawn_seconds"], 3)
            return {
                "evidence_kind": "PREDICTED_NOT_MEASURED",
                "route": "native_subsession",
                "predicted_wall_seconds": wall,
                "predicted_critical_path_seconds": wall,
                "predicted_fifo_seconds": wall,
                "predicted_model_calls": 6,
                "predicted_antigravity_calls": 6,
                "b05_baseline": dispatch_queue.baseline_metrics(qres),
                "b01_decision": b01_route.as_dict(),
            }
        # agenthub_fastpath / agenthub_hybrid with B05 fairness + local Gamma
        tasks = [
            dispatch_queue.Task("A1", "Alpha", "agy", duration=12.0, priority=2),
            dispatch_queue.Task("A2", "Alpha", "agy", duration=10.0, priority=1, deps=("A1",)),
            dispatch_queue.Task("B1", "Beta", "codex", duration=10.0, priority=5, resources=("desk-1",)),
            dispatch_queue.Task("B2", "Beta", "codex", duration=6.0, priority=4, resources=("desk-1",)),
            dispatch_queue.Task("C1", "Gamma", "local", duration=2.0, priority=0),
        ]
        qres = dispatch_queue.simulate(tasks, global_limit=3, client_limits={"codex": 1, "agy": 1})
        startup = cost_model["fastpath_startup_seconds"] if path_name == "agenthub_fastpath" else cost_model["dag_startup_seconds"]
        wall = round(qres["makespan"] + startup, 3)
        return {
            "evidence_kind": "PREDICTED_NOT_MEASURED",
            "route": path_name,
            "predicted_wall_seconds": wall,
            "predicted_critical_path_seconds": wall,
            "predicted_fifo_seconds": wall,
            "predicted_model_calls": 5,
            "predicted_antigravity_calls": 3,
            "b05_baseline": dispatch_queue.baseline_metrics(qres),
            "b01_decision": b01_route.as_dict(),
        }

    # General DAG simulation via B04 schedule_sim
    tracks = max(1, comp["independent_tracks"])
    if path_name == "direct_single_agent":
        nodes = [
            schedule_sim.Node(f"TRACK-{i}", agy_s * (0.5 if sid in ("S01_single_file_simple_edit", "S02_single_module_bugfix") else 1.0),
                              deps=(f"TRACK-{i-1}",) if i > 0 else (), client="antigravity")
            for i in range(tracks)
        ]
        sim_c = schedule_sim.simulate(nodes, policy="critical", client_limit=1)
        return {
            "evidence_kind": "PREDICTED_NOT_MEASURED",
            "route": "direct",
            "predicted_wall_seconds": sim_c["makespan"],
            "predicted_critical_path_seconds": sim_c["makespan"],
            "predicted_fifo_seconds": sim_c["makespan"],
            "predicted_model_calls": 1,
            "predicted_antigravity_calls": 1,
            "b01_decision": b01_route.as_dict(),
        }

    if path_name == "native_subsession":
        spawn = cost_model["native_subsession_spawn_seconds"]
        step_dur = agy_s * (0.5 if sid in ("S01_single_file_simple_edit", "S02_single_module_bugfix") else 1.0)
        nodes = [schedule_sim.Node("LEADER-SPAWN", spawn, client="antigravity")]
        for i in range(tracks):
            nodes.append(schedule_sim.Node(f"SUB-{i}", step_dur, deps=("LEADER-SPAWN",), client="antigravity"))
        sim_c = schedule_sim.simulate(nodes, policy="critical")
        sim_f = schedule_sim.simulate(nodes, policy="fifo")
        return {
            "evidence_kind": "PREDICTED_NOT_MEASURED",
            "route": "native_subsession",
            "predicted_wall_seconds": sim_c["makespan"],
            "predicted_critical_path_seconds": sim_c["makespan"],
            "predicted_fifo_seconds": sim_f["makespan"],
            "predicted_model_calls": 1 + tracks,
            "predicted_antigravity_calls": 1 + tracks,
            "b01_decision": b01_route.as_dict(),
        }

    if path_name == "agenthub_fastpath":
        if b01_route.route == "fastpath":
            dur = agy_s * 0.5 + cost_model["fastpath_startup_seconds"]
            nodes = [
                schedule_sim.Node("FASTPATH-EXEC", dur, client="antigravity"),
                schedule_sim.Node("LOCAL-VERIFY", loc_s, deps=("FASTPATH-EXEC",), client="local"),
            ]
            sim_c = schedule_sim.simulate(nodes, policy="critical")
            return {
                "evidence_kind": "PREDICTED_NOT_MEASURED",
                "route": "fastpath",
                "predicted_wall_seconds": sim_c["makespan"],
                "predicted_critical_path_seconds": sim_c["makespan"],
                "predicted_fifo_seconds": sim_c["makespan"],
                "predicted_model_calls": 1,
                "predicted_antigravity_calls": 1,
                "b01_decision": b01_route.as_dict(),
                "b01_predicted_seconds": fastpath.predicted_seconds(task, b01_route),
            }
        # Escalated to DAG
        nodes = [schedule_sim.Node("PLAN-FAST", cost_model["fastpath_startup_seconds"], client="antigravity")]
        for i in range(tracks):
            client = "antigravity" if i == 0 else "codex"
            dur = agy_s if client == "antigravity" else ext_s
            nodes.append(schedule_sim.Node(f"STEP-{i}", dur, deps=("PLAN-FAST",), client=client))
        nodes.append(schedule_sim.Node("VERIFY", loc_s, deps=tuple(f"STEP-{i}" for i in range(tracks)), client="local"))
        sim_c = schedule_sim.simulate(nodes, policy="critical")
        sim_f = schedule_sim.simulate(nodes, policy="fifo")
        return {
            "evidence_kind": "PREDICTED_NOT_MEASURED",
            "route": "dag",
            "predicted_wall_seconds": sim_c["makespan"],
            "predicted_critical_path_seconds": sim_c["makespan"],
            "predicted_fifo_seconds": sim_f["makespan"],
            "predicted_model_calls": 1 + tracks,
            "predicted_antigravity_calls": 2,
            "b01_decision": b01_route.as_dict(),
        }

    # agenthub_hybrid
    startup = cost_model["dag_startup_seconds"] + cost_model["dag_handoff_seconds"]
    repair = cost_model["repair_overhead_seconds"] if scenario["fault_mode"] in ("auth_failure", "timeout") else 0.0
    nodes = [schedule_sim.Node("DAG-INIT", startup, client="local")]
    agy_workers = 0
    ext_workers = 0
    if sid in ("S01_single_file_simple_edit", "S02_single_module_bugfix"):
        nodes.append(schedule_sim.Node("STEP-IMPL", agy_s * 0.5, deps=("DAG-INIT",), client="antigravity"))
        agy_workers = 1
    elif sid == "S04_bulk_test_generation":
        nodes.append(schedule_sim.Node("STEP-TESTS", ext_s, deps=("DAG-INIT",), client="codex"))
        ext_workers = 1
    elif sid == "S05_worker_auth_failure":
        nodes.append(schedule_sim.Node("STEP-AUTH-FAIL-FAST", 1.0, deps=("DAG-INIT",), client="doubao"))
        nodes.append(schedule_sim.Node("STEP-CODEX-FB", ext_s, deps=("STEP-AUTH-FAIL-FAST",), client="codex"))
        ext_workers = 2
    elif sid == "S06_worker_timeout":
        nodes.append(schedule_sim.Node("STEP-TIMEOUT", repair, deps=("DAG-INIT",), client="doubao"))
        nodes.append(schedule_sim.Node("STEP-AGY-FB", agy_s, deps=("STEP-TIMEOUT",), client="antigravity"))
        ext_workers = 1
        agy_workers = 1
    elif sid == "S07_codex_unavailable_fallback":
        nodes.append(schedule_sim.Node("STEP-FALLBACK", agy_s * 0.8, deps=("DAG-INIT",), client="antigravity"))
        agy_workers = 1
    else:
        for i in range(tracks):
            client = "antigravity" if i == 0 else "codex"
            dur = (agy_s if client == "antigravity" else ext_s) + (repair if i == tracks - 1 else 0.0)
            if client == "antigravity":
                agy_workers += 1
            else:
                ext_workers += 1
            nodes.append(schedule_sim.Node(f"TRACK-{i}", dur, deps=("DAG-INIT",), client=client))
    deps = tuple(n.node_id for n in nodes if n.node_id != "DAG-INIT")
    nodes.append(schedule_sim.Node("LOCAL-VERIFY", loc_s, deps=deps, client="local"))
    sim_c = schedule_sim.simulate(nodes, policy="critical")
    sim_f = schedule_sim.simulate(nodes, policy="fifo")
    return {
        "evidence_kind": "PREDICTED_NOT_MEASURED",
        "route": "dag_hybrid",
        "predicted_wall_seconds": sim_c["makespan"],
        "predicted_critical_path_seconds": sim_c["makespan"],
        "predicted_fifo_seconds": sim_f["makespan"],
        "predicted_model_calls": 1 + agy_workers + ext_workers,
        "predicted_antigravity_calls": 1 + agy_workers,
        "b01_decision": b01_route.as_dict(),
    }


def run_scenario_path(
    scenario: dict[str, Any],
    path_name: str,
    effops: dict[str, Any],
    cost_model: dict[str, float],
) -> dict[str, Any]:
    """Execute one (scenario, path) pair in an isolated temp workspace and collect all metrics."""
    cost_ledger = effops["cost_ledger"]
    fastpath = effops["fastpath"]
    capability_gate = effops["capability_gate"]
    circuit = effops["circuit"]
    incremental = effops["incremental"]
    schedule_sim = effops["schedule_sim"]
    dispatch_queue = effops["dispatch_queue"]

    sid = scenario["id"]
    comp = scenario["complexity"]
    fault_mode = scenario.get("fault_mode", "none")

    with tempfile.TemporaryDirectory(prefix=f"g02_{sid}_{path_name}_") as tmp_dir:
        workspace = Path(tmp_dir)
        spec = stage_workspace(sid, workspace)

        t0 = time.perf_counter()
        leader_calls = 0
        agy_worker_calls = 0
        ext_worker_calls = 0
        local_launches = 0
        retries = 0
        wasted_codex_calls = 0
        auth_retries = 0
        invariants_ok = True
        invariant_details: list[str] = []

        compact_prompt = path_name in ("agenthub_fastpath", "agenthub_hybrid")
        _, prompt_audit = _build_prompt(
            scenario,
            workspace,
            compact=compact_prompt,
            effops=effops,
            include_history_noise=(not compact_prompt and sid == "S09_long_session_resume"),
        )

        # Path-specific execution + real artifact generation
        if path_name == "direct_single_agent":
            agy_worker_calls = 1
            apply_scenario_solution(sid, workspace, part="all")
            emit_run_artifacts(
                workspace,
                run_id=f"RUN-{sid}-DIRECT",
                attempt_id=f"ATT-{sid}-DIRECT-1",
                client_id="antigravity-cli",
                step_id="STEP-01",
                status="RESULT_READY",
                exec_seconds=0.015,
                role="worker",
                model_id="gemini-4-hydrogen-medium",
                usage=None,
            )
            poll_stats = {"poll_calls": 0, "poll_bytes": 0, "cursor_resumed": False, "missed_events": 0}
            if scenario.get("offline_only"):
                invariant_details.append("DIRECT_PATH_CALLED_ONLINE_MODEL_ON_OFFLINE_TASK")

        elif path_name == "native_subsession":
            leader_calls = 1
            sub_count = max(1, comp["independent_tracks"])
            agy_worker_calls = sub_count
            if sid == "S03_multi_module_parallel":
                parts = ["parser", "formatter", "validator"]
            elif sid == "S08_multi_project_concurrent":
                parts = ["alpha", "beta", "gamma"]
            else:
                parts = ["all"] * sub_count
            for idx, part in enumerate(parts, start=1):
                apply_scenario_solution(sid, workspace, part=part)
                emit_run_artifacts(
                    workspace,
                    run_id=f"RUN-{sid}-SUB-{idx}",
                    attempt_id=f"ATT-{sid}-SUB-{idx}-1",
                    client_id="antigravity-cli",
                    step_id=f"STEP-{idx:02d}",
                    status="RESULT_READY",
                    exec_seconds=0.012,
                    role="worker",
                    model_id="gemini-4-hydrogen-medium",
                    usage=None,
                    start_offset=idx * 0.02,
                )
            poll_stats = _run_a04_polling(effops, incremental_mode=False, steps=sub_count)

        elif path_name == "agenthub_fastpath":
            task = fastpath.Task(
                task_id=sid,
                kind=comp["kind"],
                modules=comp["modules"],
                files_touched=comp["files_touched"],
                independent_tracks=comp["independent_tracks"],
                dependency_depth=comp["dependency_depth"],
                risk=comp["risk"],
                has_user_plan=comp.get("has_user_plan", False),
                needs_review=comp.get("needs_review", False),
                shared_write_target=comp.get("shared_write_target", False),
                tags=list(comp.get("tags") or []),
            )
            route = fastpath.decide(task)
            if route.route != scenario["expected_fastpath_route"]:
                invariants_ok = False
                invariant_details.append(f"FASTPATH_ROUTE_MISMATCH:{route.route}!={scenario['expected_fastpath_route']}")

            if route.route == "local":
                local_launches = 1
                apply_scenario_solution(sid, workspace, part="all")
                emit_run_artifacts(
                    workspace,
                    run_id=f"RUN-{sid}-LOCAL",
                    attempt_id=f"ATT-{sid}-LOCAL-1",
                    client_id="local",
                    step_id="STEP-01",
                    status="RESULT_READY",
                    exec_seconds=0.005,
                    role="worker",
                    model_id=None,
                    usage=None,
                )
                poll_stats = {"poll_calls": 0, "poll_bytes": 0, "cursor_resumed": True, "missed_events": 0}
            elif route.route == "fastpath":
                agy_worker_calls = 1
                local_launches = 1
                apply_scenario_solution(sid, workspace, part="all")
                emit_run_artifacts(
                    workspace,
                    run_id=f"RUN-{sid}-FP",
                    attempt_id=f"ATT-{sid}-FP-1",
                    client_id="antigravity-cli",
                    step_id="STEP-01",
                    status="RESULT_READY",
                    exec_seconds=0.010,
                    role="worker",
                    model_id="gemini-4-hydrogen-medium",
                    usage=None,
                )
                poll_stats = _run_a04_polling(effops, incremental_mode=True, steps=1)
            else:
                # DAG escalated by B01
                leader_calls = 1
                agy_worker_calls = 1
                local_launches = 1
                apply_scenario_solution(sid, workspace, part="all")
                emit_run_artifacts(
                    workspace,
                    run_id=f"RUN-{sid}-FP-DAG",
                    attempt_id=f"ATT-{sid}-FP-DAG-1",
                    client_id="antigravity-cli",
                    step_id="STEP-01",
                    status="RESULT_READY",
                    exec_seconds=0.012,
                    role="worker",
                    model_id="gemini-4-hydrogen-medium",
                    usage=None,
                )
                poll_stats = _run_a04_polling(effops, incremental_mode=True, steps=comp["independent_tracks"])

        elif path_name == "agenthub_hybrid":
            if scenario.get("offline_only"):
                # Enforce A05 offline policy: 0 online model calls
                gw = effops["budget_policy"].Gateway()
                dec = gw.decide({
                    "entrypoint": "cli",
                    "project": "AgentHub",
                    "client": "antigravity",
                    "model": "gemini-4-hydrogen-low",
                    "role": "execute",
                })
                if dec.allowed:
                    invariants_ok = False
                    invariant_details.append("OFFLINE_GATEWAY_ALLOWED_ONLINE")
                local_launches = 1
                apply_scenario_solution(sid, workspace, part="all")
                emit_run_artifacts(
                    workspace,
                    run_id=f"RUN-{sid}-HYBRID-LOCAL",
                    attempt_id=f"ATT-{sid}-HYBRID-LOCAL-1",
                    client_id="local",
                    step_id="STEP-01",
                    status="RESULT_READY",
                    exec_seconds=0.005,
                    role="worker",
                    model_id=None,
                    usage=None,
                )
                poll_stats = {"poll_calls": 0, "poll_bytes": 0, "cursor_resumed": True, "missed_events": 0}
            else:
                leader_calls = 1
                local_launches = 2  # requirements/setup + deterministic verify

                if sid == "S03_multi_module_parallel":
                    agy_worker_calls = 1
                    ext_worker_calls = 2
                    apply_scenario_solution(sid, workspace, part="parser")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S03-1", attempt_id="ATT-S03-1-1",
                        client_id="antigravity-cli", step_id="STEP-01", status="RESULT_READY",
                        exec_seconds=0.012, model_id="gemini-4-hydrogen-medium", start_offset=0.0,
                    )
                    apply_scenario_solution(sid, workspace, part="formatter")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S03-2", attempt_id="ATT-S03-2-1",
                        client_id="codex", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.010, model_id="codex-local", start_offset=0.0,
                    )
                    apply_scenario_solution(sid, workspace, part="validator")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S03-3", attempt_id="ATT-S03-3-1",
                        client_id="codex", step_id="STEP-03", status="RESULT_READY",
                        exec_seconds=0.010, model_id="codex-local", start_offset=0.0,
                    )

                elif sid == "S04_bulk_test_generation":
                    agy_worker_calls = 0
                    ext_worker_calls = 1
                    apply_scenario_solution(sid, workspace, part="all")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S04-EXT", attempt_id="ATT-S04-EXT-1",
                        client_id="codex", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.015, model_id="codex-local",
                    )

                elif fault_mode == "auth_failure":
                    # B03 circuit: AUTH must NOT auto-retry, opens breaker, switches to fallback
                    breaker = circuit.Breaker("doubao", threshold=2, cooldown_seconds=120)
                    fclass = circuit.classify("401 unauthorized login required", status_code=401)
                    breaker.record_failure(fclass, now=1.0)
                    rdec = circuit.retry_decision(
                        fclass, reconciled=True, attempt_started=True,
                        breaker_allowed=breaker.allow(now=2.0)["allowed"],
                    )
                    if rdec["allow_new_attempt"]:
                        invariants_ok = False
                        invariant_details.append("AUTH_FAILURE_TRIGGERED_RETRY")
                    ext_worker_calls = 2  # 1 failed doubao + 1 fallback codex
                    emit_run_artifacts(
                        workspace, run_id="RUN-S05-FAIL", attempt_id="ATT-S05-1",
                        client_id="doubao", step_id="STEP-02", status="FAILED",
                        exec_seconds=0.008, error_code="AUTH",
                    )
                    apply_scenario_solution(sid, workspace, part="all")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S05-OK", attempt_id="ATT-S05-2",
                        client_id="codex", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.012, model_id="codex-local", start_offset=0.02,
                    )

                elif fault_mode == "timeout":
                    # A04 Waiter bounded wait + cancel + reconcile before fallback attempt
                    waiter = incremental.Waiter()
                    w_res = waiter.wait(0.02)
                    waiter.cancel()
                    if w_res["reason"] != "timeout":
                        invariants_ok = False
                        invariant_details.append("WAITER_DID_NOT_TIMEOUT")
                    pending_reconcile = circuit.retry_decision(
                        circuit.TIMEOUT, reconciled=False, attempt_started=True, breaker_allowed=True
                    )
                    if pending_reconcile["allow_new_attempt"]:
                        invariants_ok = False
                        invariant_details.append("UNRECONCILED_ATTEMPT_REPLAYED")
                    retries = 1
                    ext_worker_calls = 1
                    agy_worker_calls = 1
                    emit_run_artifacts(
                        workspace, run_id="RUN-S06-TIMEOUT", attempt_id="ATT-S06-1",
                        client_id="doubao", step_id="STEP-02", status="TIMEOUT",
                        exec_seconds=0.020, error_code="TIMEOUT",
                    )
                    apply_scenario_solution(sid, workspace, part="all")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S06-OK", attempt_id="ATT-S06-2",
                        client_id="antigravity-cli", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.012, model_id="gemini-4-hydrogen-medium", start_offset=0.03,
                    )

                elif fault_mode == "codex_unavailable":
                    # B02 capability_gate blocks codex BEFORE dispatching, so 0 wasted codex calls
                    clients = [
                        capability_gate.Client("codex", authorized=True, logged_in=True, health="EXPIRED",
                                               subscription="CLOSED", capabilities=("text", "file_write", "code")),
                        capability_gate.Client("antigravity", capabilities=("text", "file_write", "code")),
                    ]
                    cache = capability_gate.ProbeCache(ttl_seconds=30)
                    assign = capability_gate.assign(["code", "file_write"], clients, prefer=["codex", "antigravity"], cache=cache)
                    if assign.client_id != "antigravity":
                        invariants_ok = False
                        invariant_details.append(f"FALLBACK_EXPECTED_ANTIGRAVITY_GOT_{assign.client_id}")
                    wasted_codex_calls = 0
                    agy_worker_calls = 1
                    apply_scenario_solution(sid, workspace, part="all")
                    emit_run_artifacts(
                        workspace, run_id="RUN-S07-FB", attempt_id="ATT-S07-1",
                        client_id="antigravity-cli", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.012, model_id="gemini-4-hydrogen-medium",
                    )

                elif sid == "S08_multi_project_concurrent":
                    # Run B05 ReadyQueue to enforce global/client limits, mutex, aging, no dupes
                    tasks = dispatch_queue.three_projects()
                    qres = dispatch_queue.simulate(tasks, global_limit=2, client_limits={"codex": 1, "agy": 1})
                    metrics = dispatch_queue.baseline_metrics(qres)
                    if metrics["completed"] != 5 or metrics["duplicates"] != 0:
                        invariants_ok = False
                        invariant_details.append(f"B05_QUEUE_INVARIANT_FAIL:{metrics}")
                    # Verify duplicate rejection explicitly
                    rq = dispatch_queue.ReadyQueue(global_limit=2)
                    dup_t = dispatch_queue.Task("DUP-1", "Alpha", "codex")
                    rq.enqueue(dup_t, now=0.0)
                    dup_res = rq.enqueue(dup_t, now=0.0)
                    if dup_res["code"] != "DUPLICATE_TASK":
                        invariants_ok = False
                        invariant_details.append("DUPLICATE_TASK_NOT_REJECTED")
                    agy_worker_calls = 1
                    ext_worker_calls = 1
                    apply_scenario_solution(sid, workspace, part="all")
                    for idx, (cid, step) in enumerate((("antigravity-cli", "A1"), ("codex", "B1"), ("local", "C1")), start=1):
                        emit_run_artifacts(
                            workspace, run_id=f"RUN-S08-{idx}", attempt_id=f"ATT-S08-{idx}-1",
                            client_id=cid, step_id=step, status="RESULT_READY",
                            exec_seconds=0.010, model_id="gemini-4-hydrogen-medium" if cid == "antigravity-cli" else None,
                            start_offset=idx * 0.01,
                        )

                else:
                    # S01, S02, S09
                    agy_worker_calls = 1
                    apply_scenario_solution(sid, workspace, part="all")
                    emit_run_artifacts(
                        workspace, run_id=f"RUN-{sid}-HYB", attempt_id=f"ATT-{sid}-HYB-1",
                        client_id="antigravity-cli", step_id="STEP-02", status="RESULT_READY",
                        exec_seconds=0.012, model_id="gemini-4-hydrogen-medium",
                    )

                poll_stats = _run_a04_polling(effops, incremental_mode=True, steps=max(1, comp["independent_tracks"]))

        else:
            raise ValueError(f"Unknown path_name: {path_name}")

        # Ingest emitted run_result.json + events.jsonl through A01 cost_ledger
        ledger_records, dropped = cost_ledger.dedupe(cost_ledger.scan(workspace / ".g02_runs", include_aggregate=False))
        ledger_summary = cost_ledger.aggregate(ledger_records)

        # Replay events via B04 schedule_sim.replay()
        raw_events = []
        for ev_file in sorted((workspace / ".g02_runs").rglob("events.jsonl")):
            for line in ev_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    raw_events.append(json.loads(line))
        replay = schedule_sim.replay(raw_events)

        # Run unified real quality gate (py_compile + unittest + assertion/skip/mutation + invariants)
        if poll_stats["missed_events"] > 0:
            invariants_ok = False
            invariant_details.append(f"MISSED_EVENTS:{poll_stats['missed_events']}")
        if compact_prompt and prompt_audit["required_facts_missing"]:
            invariants_ok = False
            invariant_details.append(f"REQUIRED_FACTS_LOST:{prompt_audit['required_facts_missing']}")
        if compact_prompt and prompt_audit["contract_occurrences"] != 1:
            invariants_ok = False
            invariant_details.append(f"CONTRACT_OCCURRENCES:{prompt_audit['contract_occurrences']}")

        quality = run_quality_gate(
            workspace, scenario, spec,
            invariants_ok=invariants_ok,
            invariant_details=invariant_details,
        )
        wall_seconds = round(time.perf_counter() - t0, 4)

    total_antigravity_calls = leader_calls + agy_worker_calls
    total_calls = total_antigravity_calls + ext_worker_calls + local_launches

    # Strictly keep missing/unreported tokens as UNKNOWN
    tokens_known = ledger_summary["usage_known_attempts"]
    total_tokens_val: Any = (
        ledger_summary["totals"]["total_tokens"] if tokens_known > 0 else "UNKNOWN"
    )

    measured = {
        "evidence_column": "LOCAL_HARNESS_MEASURED",
        "measurement_scope": "LOCAL_HARNESS_FAKE_WORKER",
        "online_model_calls": 0,
        "wall_seconds": wall_seconds,
        "critical_path_seconds": replay.get("makespan") if replay.get("makespan") is not None else wall_seconds,
        "call_counts": {
            "total_calls": total_calls,
            "leader_calls": leader_calls,
            "antigravity_worker_calls": agy_worker_calls,
            "antigravity_calls": total_antigravity_calls,
            "external_worker_calls": ext_worker_calls,
            "local_launches": local_launches,
            "poll_calls": poll_stats["poll_calls"],
        },
        "retries": retries,
        "auth_retries": auth_retries,
        "wasted_codex_calls": wasted_codex_calls,
        "context": {
            "actual_prompt_chars_total": prompt_audit["chars"],
            "duplicated_chars": prompt_audit["duplicated_chars"],
            "contract_occurrences": prompt_audit["contract_occurrences"],
            "required_facts_missing": prompt_audit["required_facts_missing"],
            "budget_ok": prompt_audit["budget_ok"],
            "poll_bytes": poll_stats["poll_bytes"],
            "cursor_resumed": poll_stats["cursor_resumed"],
            "missed_events": poll_stats["missed_events"],
        },
        "tokens": {
            "antigravity_tokens": total_tokens_val,
            "external_worker_tokens": "UNKNOWN",
            "leader_tokens": "UNKNOWN",
            "total_observable_tokens": total_tokens_val,
            "usage_known_attempts": ledger_summary["usage_known_attempts"],
            "usage_unknown_attempts": ledger_summary["usage_unknown_attempts"],
            "coverage": ledger_summary["coverage"],
            "duplicates_dropped": dropped,
            "note": "Fake workers emit no LLM usage; missing tokens stay UNKNOWN and char compression is never treated as token savings.",
        },
        "quality": quality,
    }

    simulated = _simulate_path(scenario, path_name, effops, cost_model)

    return {
        "scenario_id": sid,
        "path": path_name,
        "measured": measured,
        "simulated": simulated,
    }
