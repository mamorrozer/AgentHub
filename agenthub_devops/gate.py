# -*- coding: utf-8 -*-
"""The integration gate: a real L04 run, not a bespoke test harness.

S09 does not schedule anything itself.  When a merge candidate tree is ready,
the gate builds a two-step L04 workflow (Local regression + durable summary) and
hands it to ``l04_collab.orchestrator.Orchestrator``, which uses the production
Controller and ``BoundedDagExecutor``.  If the runtime is unavailable (for
example a standalone demo copy without the install tree), the gate degrades to
a single direct subprocess and says so in its result — it never pretends an
orchestration happened.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from agenthub_devops import compat, util

LOCAL = "local"


def _local_spec() -> dict:
    return {"client": LOCAL, "kind": "local", "billing": "none",
            "vendor": "builtin",
            "roles": ["verify", "summarize", "deterministic"],
            "capabilities": ["test_run", "file_write", "text"],
            "model": "local/deterministic", "cost_tier": "none"}


def workflow(goal_id: str, command: list, timeout: int) -> dict:
    return {
        "schema": "l04.collaboration.workflow/1",
        "name": "S09_INTEGRATION_GATE",
        "execution": "lab",
        "mode": "saver",
        "goal": "S09 集成门：在合成树上跑真实回归并落盘交付摘要",
        "constraints": ["python 3", "standard library only", "no network",
                        "local deterministic steps only"],
        "inputs": [],
        "task": {"kind": "test", "modules": 1, "independent_tracks": 1,
                 "dependency_depth": 2, "risk": "low", "needs_review": False},
        "launch_budget": 2,
        "reuse_plan": {"enabled": True},
        "clients": [_local_spec()],
        "steps": [
            {"step_id": "G1_TESTS", "title": "合成工程回归测试", "role": "verify",
             "agent": LOCAL, "depends_on": [],
             "expected_artifacts": ["results/logs/G1_TESTS.out"],
             "command": list(command), "actions": [],
             "timeout": int(timeout)},
            {"step_id": "G2_SUMMARY", "title": "从耐久状态汇总交付", "role": "summarize",
             "agent": LOCAL, "depends_on": ["G1_TESTS"],
             "expected_artifacts": ["results/FINAL_DELIVERY.md"],
             "command": [], "actions": [{"op": "compose_summary"}],
             "timeout": 60},
        ],
        "review": {"required": False},
    }


TEST_COUNT = re.compile(r"Ran (\d+) tests?")
FAIL_COUNT = re.compile(r"failures=(\d+)")


def parse_outcome(result: dict) -> dict:
    text = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
    ran = TEST_COUNT.search(text)
    fails = FAIL_COUNT.search(text)
    ok = "OK" in text.splitlines()[-1:] or (result.get("exit_code") == 0)
    return {"ran": int(ran.group(1)) if ran else 0,
            "failed": int(fails.group(1)) if fails else (0 if ok else 1),
            "passed": (int(ran.group(1)) if ran else 0) - (int(fails.group(1)) if fails else 0),
            "exit_code": result.get("exit_code"),
            "status": "PASS" if result.get("exit_code") == 0 else "FAIL"}


def _bootstrap():
    module = compat.load()
    if not module.get("available"):
        raise RuntimeError("n04_workflows unavailable: %s" % module.get("reason"))
    from n04_workflows import runtime  # noqa: WPS433
    runtime.bootstrap()


def run(tree, goal_id: str, command: list, timeout: int = 120) -> dict:
    """Execute the gate; returns verdict, evidence and the executor actually used."""
    tree = Path(tree).resolve()
    doc = workflow(goal_id, command, timeout)
    try:
        _bootstrap()
        from l04_collab import orchestrator  # noqa: WPS433
        engine = orchestrator.Orchestrator(tree, doc)
        prepared = engine.prepare(replace=False, reuse=True)
        report = engine.run(resume=True)
        steps = []
        state = util.read_json(tree / ".agenthub_personal" / "state.json", {})
        for step in state.get("steps") or []:
            steps.append({"step_id": step.get("step_id"),
                          "status": step.get("status"),
                          "reason_code": step.get("reason_code")})
        log = tree / "results" / "logs" / "G1_TESTS.out"
        err_log = tree / "results" / "logs" / "G1_TESTS.err"
        text = ""
        for item in (log, err_log):
            if item.is_file():
                text += item.read_text(encoding="utf-8", errors="replace") + "\n"
        outcome = parse_outcome({"stdout": text, "exit_code": 0 if
                                  report.get("status") == "COMPLETED" else 1})
        return {"schema": "s09.gate/1", "executor": "l04_orchestrator",
                "plan_id": prepared.get("plan_id"), "route": prepared.get("route"),
                "status": report.get("status"), "steps": steps,
                "tests": outcome, "workflow": doc,
                "log": util.to_posix(log.relative_to(tree)),
                "at": util.now()}
    except Exception as exc:  # noqa: BLE001 - runtime is optional
        result = util.run([sys.executable] + [part for part in command
                                              if part != "@PYTHON@"],
                          tree, timeout=timeout)
        outcome = parse_outcome(result)
        return {"schema": "s09.gate/1", "executor": "fallback_subprocess",
                "status": "COMPLETED" if outcome["status"] == "PASS" else "FAILED",
                "reason": "%s: %s" % (type(exc).__name__, exc),
                "tests": outcome, "workflow": doc, "at": util.now(),
                "log": "", "stdout_tail": util.tail(result.get("stdout"), 8)}
