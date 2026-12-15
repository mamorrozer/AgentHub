"""R17-D07 acceptance cases.

Every case returns a dict:
    {"status": PASS|FAIL|BLOCKED|ERROR, "detail": str, "checks": [...], "data": {...}}

Status meanings:
    PASS     the asserted contract held on the candidate commit
    FAIL     the candidate violates an acceptance requirement (defect)
    BLOCKED  the case cannot establish an outcome (missing merge, human gate, ...)
    ERROR    the harness itself failed to run the case
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .harness.env import REPO, PYTHON, CaseWorkspace, format_env, test_env
from .harness import fixtures
from .harness.mcp import MCPError, MCPProcess

PASS, FAIL, BLOCKED, ERROR = "PASS", "FAIL", "BLOCKED", "ERROR"


def _checks(pairs):
    return [{"name": name, "ok": bool(ok), "detail": detail} for name, ok, detail in pairs]


def _status(checks):
    return PASS if all(item["ok"] for item in checks) else FAIL


def _run_python(code: str, env: dict, *, timeout: int = 180, args: list[str] | None = None) -> dict:
    proc = subprocess.run([PYTHON, "-B", "-X", "utf8", "-c", code, *(args or [])],
                          cwd=str(REPO), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    out = {"returncode": proc.returncode, "stdout": proc.stdout[-8000:],
           "stderr": proc.stderr[-4000:]}
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if lines:
        try:
            out["json"] = json.loads(lines[-1])
        except json.JSONDecodeError:
            pass
    return out


# --------------------------------------------------------------------- protocol
def case_p01_protocol(ctx):
    ws = CaseWorkspace("p01")
    transcript = ctx.transcript("P01", "mcp.log")
    with MCPProcess(test_env(ws.data_root), transcript) as mcp:
        info = mcp.initialize()
        tools = mcp.list_tools()
        ping = mcp.request("ping", {})
    names = {t.get("name") for t in tools}
    expected = {"ah_status", "ah_authorize_check", "ah_review_git_diff", "ah_read_review_report",
                "ah_run_local_check", "ah_dispatch_task", "ah_workflow_run", "ah_task_status",
                "ah_parallel_dispatch", "ah_execution_resources",
                "ah_job_submit", "ah_job_status", "ah_job_list", "ah_job_collect",
                "ah_job_verify", "ah_job_disconnect", "ah_job_cancel", "ah_job_reconcile",
                "ah_job_rework"}
    checks = _checks([
        ("protocol_version", info.get("protocolVersion") == "2025-06-18", info.get("protocolVersion")),
        ("server_identity", (info.get("serverInfo") or {}).get("name") == "agenthub-mcp",
         info.get("serverInfo")),
        ("tool_count", len(tools) == 19, len(tools)),
        ("tool_names", names == expected, sorted(names ^ expected)),
        ("ping", ping.get("result") == {}, ping.get("result")),
        ("transport", True, f"real child process, line-delimited JSON-RPC, pid={mcp.proc.pid if mcp.proc else None}"),
    ])
    return {"status": _status(checks), "detail": "MCP handshake, tool discovery and ping over real stdio",
            "checks": checks, "data": {"serverInfo": info.get("serverInfo"), "tools": sorted(names),
                                       "transcript": str(transcript)}}


def case_p02_protocol_errors(ctx):
    ws = CaseWorkspace("p02")
    transcript = ctx.transcript("P02", "mcp.log")
    with MCPProcess(test_env(ws.data_root), transcript) as mcp:
        mcp.initialize()
        malformed = mcp.raw("{this is not json")
        unknown_method = mcp.request("d07/unknown")
        unknown_tool = mcp.call_tool("ah_does_not_exist", {})
    checks = _checks([
        ("parse_error", (malformed.get("error") or {}).get("code") == -32700, malformed.get("error")),
        ("method_not_found", (unknown_method.get("error") or {}).get("code") == -32601,
         unknown_method.get("error")),
        ("unknown_tool", unknown_tool.get("ok") is False
         and (unknown_tool.get("error") or {}).get("code") == "UNKNOWN_TOOL", unknown_tool.get("error")),
    ])
    return {"status": _status(checks), "detail": "malformed input and unknown method/tool are refused",
            "checks": checks, "data": {"transcript": str(transcript)}}


def case_p03_data_root_failclosed(ctx):
    ws = CaseWorkspace("p03")
    transcript = ctx.transcript("P03", "mcp.log")
    with MCPProcess(format_env(), transcript) as mcp:
        mcp.initialize()
        out = mcp.call_tool("ah_status", {"project": str(ws.project)})
    blob = json.dumps(out, ensure_ascii=False)
    trust = out.get("host_trust") or {}
    checks = _checks([
        ("status_reports_refusal", out.get("ok") is True and trust.get("ok") is False,
         {"ok": out.get("ok"), "host_trust_ok": trust.get("ok")}),
        ("stable_code", trust.get("code") == "DATA_ROOT_UNSET" and "DATA_ROOT_UNSET" in blob,
         trust.get("code")),
        ("no_silent_default", not (REPO / "config" / "data_root.json").exists(),
         "no config/data_root.json created by the refusal"),
        ("zero_model_requests", out.get("model_requests") == 0, out.get("model_requests")),
    ])
    return {"status": _status(checks), "detail": "missing data-root declaration is a refusal, not a fallback",
            "checks": checks, "data": {"response": out}}


def case_p04_local_check_guards(ctx):
    ws = CaseWorkspace("p04")
    (ws.project / "tests").mkdir(parents=True, exist_ok=True)
    (ws.project / "tests" / "test_local.py").write_text(
        "import unittest\n\nclass Local(unittest.TestCase):\n"
        "    def test_zero_token(self):\n        self.assertEqual(2 + 2, 4)\n", encoding="utf-8")
    transcript = ctx.transcript("P04", "mcp.log")
    with MCPProcess(test_env(ws.data_root), transcript) as mcp:
        mcp.initialize()
        good = mcp.call_tool("ah_run_local_check", {
            "project": str(ws.project),
            "command": ["python", "-m", "unittest", "discover", "-s", "tests"]})
        dangerous = mcp.call_tool("ah_run_local_check", {
            "project": str(ws.project), "command": ["curl", "http://example.com"]})
        inline = mcp.call_tool("ah_run_local_check", {
            "project": str(ws.project), "command": ["python", "-c", "print(1)"]})
        traversal = mcp.call_tool("ah_run_local_check", {
            "project": str(ws.project / ".." / ".."), "command": ["python", "-m", "unittest"]})
    checks = _checks([
        ("local_check_ok", good.get("ok") is True, good.get("reason_code") or good.get("error")),
        ("zero_model_requests", good.get("model_requests") == 0, good.get("model_requests")),
        ("tests_executed", "Ran 1 test" in json.dumps(good), (good.get("summary") or "")[:200]),
        ("dangerous_command_blocked", dangerous.get("ok") is False, dangerous.get("reason_code")),
        ("inline_python_blocked", inline.get("ok") is False, inline.get("reason_code")),
        ("traversal_blocked", traversal.get("ok") is False, traversal.get("reason_code")),
    ])
    return {"status": _status(checks), "detail": "0-token local check runs tests, dangerous command, inline -c and path escape are blocked",
            "checks": checks, "data": {"good": good, "dangerous": dangerous, "inline": inline,
                                       "traversal": traversal}}


# ---------------------------------------------------------------- discovery/local
def case_r01_status_discovery(ctx):
    ws = CaseWorkspace("r01")
    prepared = fixtures.prepare_dispatch_case(ws)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}",
                "data": prepared}
    transcript = ctx.transcript("R01", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        status = mcp.call_tool("ah_status", {"project": str(ws.project)}, timeout=120)
    providers = (status.get("providers") or {})
    agy = providers.get("antigravity-cli") or {}
    project = status.get("project") or {}
    checks = _checks([
        ("status_ok", status.get("ok") is True, status.get("error")),
        ("read_only", status.get("read_only") is True, status.get("read_only")),
        ("zero_model_requests", status.get("model_requests") == 0, status.get("model_requests")),
        ("host_trust", (status.get("host_trust") or {}).get("ok") is True,
         (status.get("host_trust") or {}).get("code")),
        ("provider_pin", agy.get("pin_ok") is True, {"pin": agy.get("pin_sha256"), "sha": agy.get("sha256")}),
        ("project_budget", isinstance((project.get("budgets") or {}).get("antigravity-cli"), dict),
         project.get("budgets")),
        ("trust_root_listed", isinstance(status.get("trust_roots"), list) and bool(status.get("trust_roots")),
         len(status.get("trust_roots") or [])),
    ])
    return {"status": _status(checks), "detail": "resource/host/lease discovery through ah_status",
            "checks": checks, "data": {"status": status}}


def case_r02_status_project_policy_defect(ctx):
    """A project policy written exactly the way ``provider-setup authorize`` writes it."""
    ws = CaseWorkspace("r02")
    prepared = fixtures.prepare_dispatch_case(ws)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}",
                "data": prepared}
    fixtures.write_project_policy(ws.project, "antigravity", ["gemini-4-neon-high"],
                                  default_project=False)
    transcript = ctx.transcript("R02", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        status = mcp.call_tool("ah_status", {"project": str(ws.project)}, timeout=120)
    checks = _checks([
        ("status_ok", status.get("ok") is True, status.get("error")),
    ])
    return {"status": _status(checks),
            "detail": "ah_status on a project-scoped policy without default_project",
            "checks": checks, "data": {"status": status, "policy": json.loads(
                (ws.project / ".agenthub_personal" / "worker_policy.json").read_text(encoding="utf-8"))},
            "finding": None if checks[0]["ok"] else {
                "id": "D07-F01",
                "severity": "MEDIUM",
                "summary": "ah_status crashes with ConfigError('unknown project: agenthub') for a project policy that has no default_project/agenthub block",
                "root_cause": "agenthub_workers/provider_cli.py:181 defaults worker_proj to the literal 'agenthub' and agenthub_ext.config.codex_gate raises instead of degrading",
                "impact": "the first read-only tool an external agent calls fails on ordinary project-scoped authorization",
            }}


def case_r03_local_check_zero_model(ctx):
    ws = CaseWorkspace("r03")
    prepared = fixtures.prepare_dispatch_case(ws, launches=2)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}",
                "data": prepared}
    (ws.project / "tests").mkdir(parents=True, exist_ok=True)
    (ws.project / "tests" / "test_zero.py").write_text(
        "import unittest\n\nclass Zero(unittest.TestCase):\n"
        "    def test_ok(self):\n        self.assertTrue(True)\n", encoding="utf-8")
    transcript = ctx.transcript("R03", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        out = mcp.call_tool("ah_run_local_check", {
            "project": str(ws.project),
            "command": ["python", "-m", "unittest", "discover", "-s", "tests"]})
    counter = Path(prepared["counter"]).read_text(encoding="utf-8")
    checks = _checks([
        ("ok", out.get("ok") is True, out.get("reason_code")),
        ("zero_model_requests", out.get("model_requests") == 0, out.get("model_requests")),
        ("no_worker_launch", counter.strip() == "", counter),
    ])
    return {"status": _status(checks), "detail": "local-first path launches no worker",
            "checks": checks, "data": {"result": out, "launch_counter": counter}}


def case_r04_fastpath_routing(ctx):
    code = (
        "import json;"
        "from tools.engineering_ops.fastpath import Task, decide;"
        "o={k:decide(Task(task_id=k,kind=k)).as_dict() for k in ('format','fix')};"
        "o['run_only_test']=decide(Task(task_id='t',kind='test',run_only=True)).as_dict();"
        "o['test_no_run']=decide(Task(task_id='t2',kind='test')).as_dict();"
        "print(json.dumps(o))"
    )
    out = _run_python(code, format_env())
    data = out.get("json") or {}
    checks = _checks([
        ("format_local", (data.get("format") or {}).get("route") == "local"
         and data["format"]["model_calls"] == 0, data.get("format")),
        ("fix_requires_model", (data.get("fix") or {}).get("model_calls") == 1, data.get("fix")),
        ("run_only_test_local", (data.get("run_only_test") or {}).get("route") == "local",
         data.get("run_only_test")),
        ("bare_test_not_local", (data.get("test_no_run") or {}).get("route") != "local",
         data.get("test_no_run")),
    ])
    return {"status": _status(checks), "detail": "fastpath keeps deterministic work local and ambiguous work on a model route",
            "checks": checks, "data": data}


def case_r05_resource_binding(ctx):
    code = r'''
import json
from agenthub_orchestration import resolve_binding, ContractValidationError
from agenthub_model_router import resource_binding as rb

def row(service_id="svc-1", model="m-1", extra=None):
    info = {"client_id": "c1", "model_id": model, "service_id": service_id,
            "channel_id": "ch-1", "channel_kind": "LOCAL", "model_family": "fam"}
    if extra:
        info.update(extra)
    return {"model_service": info,
            "agent_runtime": {"client_id": "c1", "adapter_id": "a1", "adapter_enabled": True,
                              "adapter_real_mode": True, "registry_availability": "AVAILABLE"},
            "binding_key": service_id,
            "levels": {"discoverable": {"state": rb.YES, "ok": True, "reasons": [],
                                        "blocked_by_previous": False}},
            "dispatch_facts": {}}

out = {}
target = {"client_id": "c1", "model_id": "m-1", "service_id": "svc-1"}
bindings = {"schema": rb.SCHEMA, "bindings": [row()]}
out["exact"] = resolve_binding(bindings, target, test_only=True)["binding_key"]

for name, payload, tgt in (
    ("missing", {"schema": rb.SCHEMA, "bindings": []}, target),
    ("ambiguous", {"schema": rb.SCHEMA, "bindings": [row(), row("svc-2")]},
     {"client_id": "c1", "model_id": "m-1"}),
    ("carbon", {"schema": rb.SCHEMA, "bindings": [row(model="gemini-4-carbon-medium")]},
     {"client_id": "c1", "model_id": "gemini-4-carbon-medium"}),
):
    try:
        resolve_binding(payload, tgt, test_only=True)
        out[name] = "NO_ERROR"
    except ContractValidationError as exc:
        out[name] = exc.reason_code
print(json.dumps(out))
'''
    out = _run_python(code, format_env())
    data = out.get("json") or {}
    checks = _checks([
        ("exact_selection", data.get("exact") == "svc-1", data.get("exact")),
        ("missing_refused", data.get("missing") == "RESOURCE_NOT_FOUND", data.get("missing")),
        ("ambiguous_refused", data.get("ambiguous") == "RESOURCE_AMBIGUOUS", data.get("ambiguous")),
        ("carbon_refused", data.get("carbon") == "CARBON_AUTO_ROUTE_FORBIDDEN", data.get("carbon")),
    ])
    return {"status": _status(checks), "detail": "resource discovery selects exactly one binding and refuses ambiguity/carbon",
            "checks": checks, "data": data, "tier": "SYNTHETIC"}


# ---------------------------------------------------------------------- dispatch
def _dispatch(mcp, ws, *, expected="outputs/out.txt", model="gemini-4-neon-high",
              provider="antigravity-cli", timeout=30, project=None):
    return mcp.call_tool("ah_dispatch_task", {
        "project": str(project or ws.project),
        "provider": provider,
        "model": model,
        "prompt": "Write the expected artifact",
        "expected_artifacts": [expected],
        "task_kind": "coding",
        "from_git_diff": False,
        "timeout": timeout,
    }, timeout=max(120, timeout * 4))


def case_d01_dispatch_success(ctx):
    ws = CaseWorkspace("d01")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3, timeout=30)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}",
                "data": prepared}
    transcript = ctx.transcript("D01", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        result = _dispatch(mcp, ws)
    artifact = ws.project / "outputs" / "out.txt"
    files = result.get("artifacts") or []
    digest = files[0].get("sha256") if files else None
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("status", result.get("status") == "RESULT_READY", result.get("status")),
        ("auth_source", result.get("auth_source") == "trust_root", result.get("auth_source")),
        ("artifact_reported", bool(files) and files[0].get("path") == "outputs/out.txt", files),
        ("artifact_on_disk", artifact.is_file(), str(artifact)),
        ("artifact_hash", digest == fixtures.sha256_file(artifact) if artifact.is_file() else False,
         {"reported": digest, "actual": fixtures.sha256_file(artifact) if artifact.is_file() else None}),
        ("model_identity", result.get("model_match") is True
         and result.get("reported_model") == "gemini-4-neon-high",
         {"reported": result.get("reported_model"), "match": result.get("model_match")}),
        ("single_launch", len(counter) == 1, len(counter)),
        ("daily_debit", ((result.get("quota_status") or {}).get("daily_budget") or {}).get("used") == 1,
         result.get("quota_status")),
    ])
    return {"status": _status(checks), "detail": "real MCP -> trust root -> L01 -> broker -> synthetic worker -> verified artifact",
            "checks": checks, "data": {"result": result, "launch_counter": counter},
            "tier": "SYNTHETIC"}


def case_d02_missing_artifact(ctx):
    ws = CaseWorkspace("d02")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    env = test_env(ws.data_root, dict(prepared["env"], AH_TEST_MODE="missing_artifact"))
    transcript = ctx.transcript("D02", "mcp.log")
    with MCPProcess(env, transcript) as mcp:
        mcp.initialize()
        result = _dispatch(mcp, ws)
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("not_success", result.get("status") != "RESULT_READY", result.get("status")),
        ("worker_reached", len(counter) == 1, counter),
        ("no_verified_artifact", not any(a.get("sha256") for a in (result.get("artifacts") or [])),
         result.get("artifacts")),
        ("no_artifact_on_disk", not (ws.project / "outputs" / "out.txt").exists(),
         "no artifact file"),
    ])
    return {"status": _status(checks), "detail": "a receipt without the declared artifact is never accepted",
            "checks": checks, "data": {"result": result}, "tier": "SYNTHETIC",
            "finding": None if checks[1]["ok"] else {
                "id": "D07-F02",
                "severity": "LOW",
                "summary": "dispatch result echoes declared artifact paths with sha256:null when collection fails (ARTIFACT_MISSING / TIMEOUT / INVALID_JSON)",
                "root_cause": "agenthub_workers/provider_cli.py builds the artifacts list from expected_artifacts before verification; the failed result keeps path-only entries",
                "impact": "a downstream agent that reads only paths may treat an unverified/missing artifact as produced evidence; status is correct but the evidence block is not explicit about 'not collected'",
                "repro": "MCP tools/call ah_dispatch_task with AH_TEST_MODE=missing_artifact -> status REJECTED/ARTIFACT_MISSING, artifacts[0]={'path':'outputs/out.txt','sha256':None}",
            }}


def case_d03_model_identity_forgery(ctx):
    ws = CaseWorkspace("d03")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    env = test_env(ws.data_root, dict(prepared["env"], AH_TEST_REPORT_MODEL="gemini-4-neon-low"))
    transcript = ctx.transcript("D03", "mcp.log")
    with MCPProcess(env, transcript) as mcp:
        mcp.initialize()
        result = _dispatch(mcp, ws)
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("not_success", result.get("status") != "RESULT_READY", result.get("status")),
        ("worker_reached", len(counter) == 1, counter),
        ("mismatch_exposed", result.get("model_match") is False, result.get("model_match")),
    ])
    return {"status": _status(checks),
            "detail": "a worker that reports a different model cannot produce RESULT_READY",
            "checks": checks, "data": {"result": result}, "tier": "SYNTHETIC"}


def case_d04_timeout(ctx):
    ws = CaseWorkspace("d04")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    env = test_env(ws.data_root, dict(prepared["env"], AH_TEST_MODE="sleep"))
    transcript = ctx.transcript("D04", "mcp.log")
    import time
    started = time.time()
    with MCPProcess(env, transcript) as mcp:
        mcp.initialize()
        result = _dispatch(mcp, ws, timeout=3)
    elapsed = round(time.time() - started, 1)
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("terminal_status", result.get("status") in ("TIMEOUT", "FAILED", "UNCERTAIN", "BLOCKED"),
         result.get("status")),
        ("bounded", elapsed < 60, elapsed),
        ("no_verified_artifact", not any(a.get("sha256") for a in (result.get("artifacts") or [])),
         result.get("artifacts")),
        ("single_launch", len(counter) == 1, counter),
    ])
    return {"status": _status(checks), "detail": "timeout is terminal, bounded, and does not fabricate artifacts",
            "checks": checks, "data": {"result": result, "elapsed_seconds": elapsed}, "tier": "SYNTHETIC"}


def case_d05_missing_receipt(ctx):
    ws = CaseWorkspace("d05")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    env = test_env(ws.data_root, dict(prepared["env"], AH_TEST_MODE="silent"))
    transcript = ctx.transcript("D05", "mcp.log")
    with MCPProcess(env, transcript) as mcp:
        mcp.initialize()
        result = _dispatch(mcp, ws)
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("not_success", result.get("status") != "RESULT_READY", result.get("status")),
        ("worker_reached", len(counter) == 1, counter),
        ("no_verified_artifact", not any(a.get("sha256") for a in (result.get("artifacts") or [])),
         result.get("artifacts")),
    ])
    return {"status": _status(checks),
            "detail": "worker output without a protocol receipt is not treated as success",
            "checks": checks, "data": {"result": result}, "tier": "SYNTHETIC"}


def case_d06_identity_and_scope_forgery(ctx):
    ws = CaseWorkspace("d06")
    prepared = fixtures.prepare_dispatch_case(ws, launches=5)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    outsider = ws.root / "outsider"
    outsider.mkdir()
    transcript = ctx.transcript("D06", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        carbon = _dispatch(mcp, ws, model="gemini-4-carbon-medium")
        outside = _dispatch(mcp, ws, project=outsider)
        codex = _dispatch(mcp, ws, provider="codex", model="gpt-6.1-sol")
    checks = _checks([
        ("carbon_blocked", carbon.get("status") == "BLOCKED", carbon.get("reason_code")),
        ("outside_project_blocked", outside.get("status") == "BLOCKED", outside.get("reason_code")),
        ("forbidden_client_blocked", codex.get("status") == "BLOCKED", codex.get("reason_code")),
        ("no_launches", Path(prepared["counter"]).read_text(encoding="utf-8").strip() == "",
         "launch counter"),
    ])
    return {"status": _status(checks), "detail": "carbon routing, unauthorized project and globally forbidden client are refused",
            "checks": checks, "data": {"carbon": carbon, "outside": outside, "codex": codex},
            "tier": "SYNTHETIC"}


# ----------------------------------------------------------------- cross-session
def case_x01_cross_session_continuity(ctx):
    ws = CaseWorkspace("x01")
    prepared = fixtures.prepare_dispatch_case(ws, launches=3)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    env = test_env(ws.data_root, prepared["env"])
    first_transcript = ctx.transcript("X01", "session-a.log")
    with MCPProcess(env, first_transcript, name="session-a") as mcp:
        mcp.initialize()
        first = _dispatch(mcp, ws)
    second_transcript = ctx.transcript("X01", "session-b.log")
    with MCPProcess(env, second_transcript, name="session-b") as mcp:
        mcp.initialize()
        auth = mcp.call_tool("ah_authorize_check", {
            "project": str(ws.project), "provider": "antigravity-cli",
            "model": "gemini-4-neon-high", "operation_kind": "coding"}, timeout=120)
        tasks = mcp.call_tool("ah_task_status", {}, timeout=60)
        second = _dispatch(mcp, ws)
    counter = Path(prepared["counter"]).read_text(encoding="utf-8").split()
    checks = _checks([
        ("first_session_success", first.get("status") == "RESULT_READY", first.get("status")),
        ("state_visible_in_new_process", auth.get("authorized") is True, auth.get("reason_code")),
        ("budget_persisted", ((auth.get("budget") or {}).get("remaining")) == 2,
         auth.get("budget")),
        ("status_readable", tasks.get("ok") is True, tasks.get("error")),
        ("second_session_success", second.get("status") == "RESULT_READY", second.get("status")),
        ("two_distinct_launches", len(counter) == 2, counter),
    ])
    return {"status": _status(checks),
            "detail": "quota/authorization state survives process exit; a new attempt is admitted, not an implicit retry",
            "checks": checks,
            "data": {"first": first.get("status"), "second": second.get("status"),
                     "authorize": auth, "tasks": tasks}, "tier": "SYNTHETIC"}


# --------------------------------------------------------------------- parallel
def _parallel_project(ws, launches, tasks):
    fixtures.init_git_project(ws.project)
    (ws.project / "tests").mkdir(exist_ok=True)
    (ws.project / "tests" / "test_smoke.py").write_text(
        "import unittest\n\nclass Smoke(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
        encoding="utf-8")
    subprocess.run(["git", "-C", str(ws.project), "-c", "user.name=D07", "-c", "user.email=d07@localhost",
                    "add", "tests/test_smoke.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(ws.project), "-c", "user.name=D07", "-c", "user.email=d07@localhost",
                    "commit", "-q", "-m", "add smoke test"], check=True, capture_output=True)
    prepared = fixtures.prepare_dispatch_case(ws, launches=launches)
    if prepared.get("ok"):
        # Policy/budget/ledger are local state: keep them out of the tracked
        # tree so the parallel dispatcher's HEAD/tracked-clean guard holds
        # while the quota ledger is being written during the run.
        (ws.project / ".gitignore").write_text(
            ".agenthub_personal/\n.ah-parallel-*/\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(ws.project), "-c", "user.name=D07", "-c", "user.email=d07@localhost",
                        "add", ".gitignore"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(ws.project), "-c", "user.name=D07", "-c", "user.email=d07@localhost",
                        "commit", "-q", "-m", "ignore local agent state"], check=True, capture_output=True)
    return prepared


def case_b01_parallel_budget_contention(ctx):
    ws = CaseWorkspace("b01")
    tasks = [{"prompt": "write a", "expected_artifacts": ["outputs/a.txt"],
              "provider": "antigravity-cli", "model": "gemini-4-neon-high"},
             {"prompt": "write b", "expected_artifacts": ["outputs/b.txt"],
              "provider": "antigravity-cli", "model": "gemini-4-neon-high"}]
    prepared = _parallel_project(ws, launches=1, tasks=tasks)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    transcript = ctx.transcript("B01", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        result = mcp.call_tool("ah_parallel_dispatch", {
            "project": str(ws.project), "tasks": tasks,
            "regression_command": ["python", "-m", "unittest", "discover", "-s", "tests"],
            "dry_run": True})
    checks = _checks([
        ("refused", result.get("ok") is False, result.get("status")),
        ("budget_reason", "INSUFFICIENT_LAUNCH_BUDGET" in str(result.get("reason_code")),
         result.get("reason_code")),
        ("no_launch", Path(prepared["counter"]).read_text(encoding="utf-8").strip() == "",
         "launch counter empty"),
    ])
    return {"status": _status(checks), "detail": "two jobs against a one-launch budget are refused before any worker starts",
            "checks": checks, "data": {"result": result}, "tier": "SYNTHETIC"}


def case_b02_parallel_real_integration(ctx):
    ws = CaseWorkspace("b02")
    tasks = [{"prompt": "write a", "expected_artifacts": ["outputs/a.txt"],
              "provider": "antigravity-cli", "model": "gemini-4-neon-high"},
             {"prompt": "write b", "expected_artifacts": ["outputs/b.txt"],
              "provider": "antigravity-cli", "model": "gemini-4-neon-high"}]
    prepared = _parallel_project(ws, launches=4, tasks=tasks)
    if not prepared.get("ok"):
        return {"status": BLOCKED, "detail": f"fixture setup failed at {prepared.get('stage')}", "data": prepared}
    transcript = ctx.transcript("B02", "mcp.log")
    with MCPProcess(test_env(ws.data_root, prepared["env"]), transcript) as mcp:
        mcp.initialize()
        result = mcp.call_tool("ah_parallel_dispatch", {
            "project": str(ws.project), "tasks": tasks,
            "regression_command": ["python", "-m", "unittest", "discover", "-s", "tests"],
            "dry_run": False}, timeout=300)
    commit = result.get("commit")
    branch = result.get("branch")
    contains_a = False
    if commit:
        show = subprocess.run(["git", "-C", str(ws.project), "show", f"{commit}:outputs/a.txt"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        contains_a = show.returncode == 0 and "parallel-a.txt" in show.stdout
    checks = _checks([
        ("candidate_ready", result.get("status") == "CANDIDATE_READY", result.get("status")),
        ("branch_created", bool(branch) and bool(commit), {"branch": branch, "commit": commit}),
        ("integrated_artifact", contains_a, "outputs/a.txt in candidate commit"),
        ("regression_ran", ((result.get("regression") or {}).get("ok")) is True,
         result.get("regression")),
        ("two_launches", len(Path(prepared["counter"]).read_text(encoding="utf-8").split()) == 2,
         "launch counter"),
    ])
    return {"status": _status(checks),
            "detail": "two workers run in isolated worktrees, integrate, pass regression, and create a local candidate",
            "checks": checks, "data": {"result": result}, "tier": "SYNTHETIC"}


# --------------------------------------------------------------- governance gates
def case_g01_unknown_no_replay(ctx):
    code = r'''
import json
from agenthub_orchestration import (ContractValidationError, OrchestrationRouter,
                                    SharedControlPlane, TaskCenterCollectionAdapter,
                                    can_replay, validate_transition)
from tests.test_r17_orchestration_core import _sample_task

task = _sample_task(operation="start")
task_id = task["identity"]["task_id"]
router = OrchestrationRouter(SharedControlPlane(task_center=TaskCenterCollectionAdapter(
    {"tasks": [{"task_id": task_id, "state": "UNCERTAIN"}]})))
result = router.evaluate(task)
out = {"can_replay_uncertain": can_replay("UNCERTAIN"),
       "can_replay_prepared": can_replay("PREPARED"),
       "router_status": result["status"], "router_reason": result["reason_code"],
       "replay_allowed": result.get("replay_allowed"),
       "reconcile_required": result.get("reconcile_required")}
try:
    validate_transition("UNCERTAIN", "RUNNING", operation="start")
    out["transition"] = "NO_ERROR"
except ContractValidationError as exc:
    out["transition"] = exc.reason_code
print(json.dumps(out))
'''
    out = _run_python(code, format_env())
    data = out.get("json") or {}
    checks = _checks([
        ("can_replay_uncertain_false", data.get("can_replay_uncertain") is False, data.get("can_replay_uncertain")),
        ("can_replay_prepared_true", data.get("can_replay_prepared") is True, data.get("can_replay_prepared")),
        ("router_uncertain", data.get("router_status") == "UNCERTAIN", data.get("router_status")),
        ("replay_forbidden_reason", data.get("router_reason") == "UNCERTAIN_REPLAY_FORBIDDEN",
         data.get("router_reason")),
        ("replay_allowed_false", data.get("replay_allowed") is False, data.get("replay_allowed")),
        ("transition_refused", data.get("transition") == "UNCERTAIN_REPLAY_FORBIDDEN", data.get("transition")),
    ])
    return {"status": _status(checks), "detail": "UNCERTAIN can only be reconciled, never started again",
            "checks": checks, "data": data, "tier": "SYNTHETIC"}


CASES = [
    ("P01", "MCP handshake, tool discovery, ping", "REAL_LOCAL", case_p01_protocol),
    ("P02", "Malformed JSON-RPC, unknown method/tool", "REAL_LOCAL", case_p02_protocol_errors),
    ("P03", "Missing data root fails closed", "REAL_LOCAL", case_p03_data_root_failclosed),
    ("P04", "Local check guards (0-token, dangerous, traversal)", "REAL_LOCAL", case_p04_local_check_guards),
    ("R01", "ah_status resource/host/lease discovery", "REAL_LOCAL", case_r01_status_discovery),
    ("R02", "ah_status on product-shaped project policy", "REAL_LOCAL", case_r02_status_project_policy_defect),
    ("R03", "Local-first executes with zero worker launches", "REAL_LOCAL", case_r03_local_check_zero_model),
    ("R04", "Fastpath local-vs-model routing", "REAL_LOCAL", case_r04_fastpath_routing),
    ("R05", "A02 binding discovery/ambiguity/carbon", "SYNTHETIC", case_r05_resource_binding),
    ("D01", "Dispatch success with verified artifact", "SYNTHETIC", case_d01_dispatch_success),
    ("D02", "Receipt without declared artifact", "SYNTHETIC", case_d02_missing_artifact),
    ("D03", "Worker model identity mismatch", "SYNTHETIC", case_d03_model_identity_forgery),
    ("D04", "Worker timeout is terminal and bounded", "SYNTHETIC", case_d04_timeout),
    ("D05", "Missing launch/result receipt", "SYNTHETIC", case_d05_missing_receipt),
    ("D06", "Carbon/project/client identity forgery", "SYNTHETIC", case_d06_identity_and_scope_forgery),
    ("X01", "Cross-process authorization/quota continuity", "SYNTHETIC", case_x01_cross_session_continuity),
    ("B01", "Parallel budget contention refuses over-budget batch", "SYNTHETIC", case_b01_parallel_budget_contention),
    ("B02", "Parallel isolated workers integrate and pass regression", "SYNTHETIC", case_b02_parallel_real_integration),
    ("G01", "UNKNOWN/UNCERTAIN never auto-replays", "SYNTHETIC", case_g01_unknown_no_replay),
]