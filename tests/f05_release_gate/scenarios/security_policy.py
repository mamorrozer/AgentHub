"""Security policy: command allowlist, shell rejection, traversal, redaction, client blocking."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import types
from pathlib import Path

from .common import ROOT, Assertions


def _load_token_saver():
    path = ROOT / "src" / "token_saver" / "token-saver.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    body = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "final_report"
                   for t in node.targets):
                continue
        body.append(node)
    module = types.ModuleType("f05_token_saver_main")
    module.__file__ = str(path)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"),
         module.__dict__)
    return module


def run(work: Path, a: Assertions) -> dict:
    from personal import core, quota
    from personal.panel import task_store
    from personal.mcp import gateway

    ts = _load_token_saver()
    policy = ts.enforce_mandatory_security({
        "security": {"forbid_codex": False, "forbid_swarm": False,
                     "forbid_privilege_escalation": False},
        "limits": {"max_files": 999999},
        "high_risk_policy": {"force_review": False, "reviewer_model": "flash"},
    })
    hardened, warnings = policy
    a.eq("security.forbid_codex.forced", True, hardened["security"]["forbid_codex"])
    a.eq("security.forbid_swarm.forced", True, hardened["security"]["forbid_swarm"])
    a.eq("security.forbid_priv.forced", True, hardened["security"]["forbid_privilege_escalation"])
    a.eq("security.review.forced", True, hardened["high_risk_policy"]["force_review"])
    a.eq("security.reviewer.pro", "pro", hardened["high_risk_policy"]["reviewer_model"])
    a.true("security.warnings", len(warnings) >= 3, detail=str(warnings)[:600])

    a.true("security.codex.command_rejected",
           bool(ts.check_command_safety("codex --model gpt-5", True, True)))
    a.true("security.codex.resolved_rejected",
           bool(ts.check_command_safety(r"C:\tools\codex\codex.exe --model gpt-5", True, True)))  # portability:ignore: synthetic command-safety fixture
    a.true("security.shell.rejected",
           bool(ts.check_command_safety("powershell -Command calc", True, True)))
    a.true("security.python.rejected",
           bool(ts.check_command_safety('python -c "print(1)"', True, True)))
    a.raises("security.shell.argv_rejected", ValueError,
             lambda: ts.command_arguments("python -c \"a && b\""))

    a.raises("security.traversal.rejected", ValueError, lambda: core.build_steps(
        [{"step_id": "STEP-01", "role": "implement", "agent": "local",
          "expected_artifacts": ["../../outside.txt"]}], "security"))

    redacted = gateway._redact({  # noqa: SLF001 - explicit redaction contract
        "api_key": "sk-live-secret", "authorization": "Bearer abc",
        "nested": {"password": "p@ss", "safe": "visible"},
        "normal": "ok",
    })
    a.eq("security.redact.api_key", "***REDACTED***", redacted["api_key"])
    a.eq("security.redact.authorization", "***REDACTED***", redacted["authorization"])
    a.eq("security.redact.nested_password", "***REDACTED***", redacted["nested"]["password"])
    a.eq("security.redact.safe", "visible", redacted["nested"]["safe"])

    home = os.path.expanduser("~")
    a.eq("security.panel.redact_home", "~", task_store.redact(home))
    a.contains("security.panel.redact_workspace", "<workspace>",
               task_store.redact(str(ROOT)))

    project = work / "project_security"
    project.mkdir(parents=True, exist_ok=True)
    decision = quota.acquire(entrypoint="cli", project=project,
                             client="doubao", model="seed-lite-7b",
                             role="execute", amount=1)
    a.eq("security.zero_budget.blocked", False, decision.get("allowed"))
    a.eq("security.zero_budget.reason", "BUDGET_ZERO", decision.get("reason_code"))

    # Review finding, not a hard failure: the baseline policy loader always adds
    # "*" to project_allowlist, so a project cannot be narrowed by config alone.
    original_path = quota.policy_path
    temp_policy = work / "quota_narrow.json"
    temp_policy.write_text(json.dumps({
        "schema": "agenthub.personal.quota/1",
        "project_allowlist": ["ONLY-THIS-PROJECT"],
        "budgets": {"codex": {"execute": 1}},
    }), encoding="utf-8")
    quota.policy_path = lambda: temp_policy  # noqa: SLF001 - read-only policy probe
    try:
        loaded = quota.load_policy()
    finally:
        quota.policy_path = original_path
    wildcard_injected = "*" in (loaded.get("project_allowlist") or [])
    findings = [{
        "id": "security.project_allowlist.wildcard",
        "severity": "review",
        "observed": wildcard_injected,
        "detail": "load_policy() appends '*' to project_allowlist; a config cannot narrow it.",
    }]
    return {"findings": findings,
            "codex_rejected": True, "shell_rejected": True,
            "zero_budget_reason": decision.get("reason_code")}
