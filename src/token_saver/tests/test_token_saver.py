"""
Deterministic Mock unit, negative, and comparison tests for Token-Saver v1.1.0.

Notes:
- Runs strictly against isolated tempfile.TemporaryDirectory() sandboxes.
- Uses Mock Antigravity primitives (agent, parallel, pipeline, phase, log, trajectory).
- Mock test passes verify Token-Saver Python logic only; they are NOT equivalent to
  live Antigravity runtime acceptance.
"""

import ast
import asyncio
import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


TOKEN_SAVER_DIR = Path(__file__).resolve().parent.parent
TOKEN_SAVER_PY = TOKEN_SAVER_DIR / "token-saver.py"


def load_helper_namespace() -> Dict[str, Any]:
    """Load pure helper functions/classes from token-saver.py without executing top-level await."""
    src = TOKEN_SAVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(TOKEN_SAVER_PY))
    # Strip trailing top-level await expression/assignment (`final_report = await ...`)
    filtered_body = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "final_report" for t in node.targets):
                continue
        filtered_body.append(node)
    mod_ast = ast.Module(body=filtered_body, type_ignores=[])
    ast.fix_missing_locations(mod_ast)
    code = compile(mod_ast, str(TOKEN_SAVER_PY), "exec")
    ns: Dict[str, Any] = {"__file__": str(TOKEN_SAVER_PY)}
    exec(code, ns)
    return ns


def run_workflow_mock(
    raw_args: Dict[str, Any],
    workspaces: Tuple[str, ...],
    agent_handler: Optional[Callable[..., Any]] = None,
    trajectory_steps: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Execute the actual unmodified token-saver.py via PyCF_ALLOW_TOP_LEVEL_AWAIT
    with Mock Antigravity runtime primitives.
    """
    src = TOKEN_SAVER_PY.read_text(encoding="utf-8")
    code = compile(src, str(TOKEN_SAVER_PY), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    logs: List[str] = []
    agent_calls: List[Dict[str, Any]] = []

    def _log(*items: Any) -> None:
        logs.append(" ".join(str(x) for x in items))

    def _phase(name: str) -> None:
        logs.append(f"[phase] {name}")

    def _agent(
        prompt: Optional[str] = None,
        schema: Any = None,
        role: Optional[str] = None,
        type_name: str = "self",
        workspace: str = "inherit",
        model: Optional[str] = None,
    ) -> Any:
        # Enforce lazy awaitable/callable contract matching run-workflow/SKILL.md
        class _AgentHandle:
            def __init__(self) -> None:
                self._turn = 0
                self._mode = None  # "awaited" or "called"

            def __await__(self):
                if self._mode == "called":
                    raise RuntimeError("Agent cannot be both awaited and called.")
                self._mode = "awaited"

                async def _run():
                    call_rec = {
                        "prompt": prompt or "",
                        "schema": schema,
                        "role": role,
                        "type_name": type_name,
                        "workspace": workspace,
                        "model": model,
                        "turn": 0,
                    }
                    agent_calls.append(call_rec)
                    if agent_handler is None:
                        raise AssertionError("Unexpected agent() call when none expected.")
                    return agent_handler(call_rec)

                return _run().__await__()

            def __call__(self, turn_prompt: str, turn_schema: Any = None):
                if self._mode == "awaited":
                    raise RuntimeError("Agent cannot be both awaited and called.")
                self._mode = "called"
                self._turn += 1
                turn_num = self._turn

                async def _turn_run():
                    combined_prompt = (f"{prompt}\n{turn_prompt}" if turn_num == 1 and prompt else turn_prompt)
                    call_rec = {
                        "prompt": combined_prompt,
                        "schema": turn_schema or schema,
                        "role": role,
                        "type_name": type_name,
                        "workspace": workspace,
                        "model": model,
                        "turn": turn_num,
                    }
                    agent_calls.append(call_rec)
                    if agent_handler is None:
                        raise AssertionError("Unexpected persistent agent() call.")
                    return agent_handler(call_rec)

                return _turn_run()

        return _AgentHandle()

    async def _parallel(items: List[Any], fn: Callable[[Any], Any]) -> List[Any]:
        coros = [fn(item) for item in items]
        return list(await asyncio.gather(*coros))

    async def _pipeline(items: List[Any], fn: Callable[[Any], Any]) -> List[Any]:
        out = []
        for item in items:
            out.append(await fn(item))
        return out

    async def _trajectory(**kwargs: Any) -> List[Dict[str, Any]]:
        return list(trajectory_steps or [])

    ns: Dict[str, Any] = {
        "__file__": str(TOKEN_SAVER_PY),
        "args": {"execution_backend": "antigravity_native", **raw_args},
        "WORKSPACES": workspaces,
        "CONVERSATION_ID": "mock-conv-001",
        "STEP_INDEX": 1,
        "log": _log,
        "phase": _phase,
        "agent": _agent,
        "parallel": _parallel,
        "pipeline": _pipeline,
        "trajectory": _trajectory,
    }

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        coro = eval(code, ns)
        if asyncio.iscoroutine(coro):
            asyncio.run(coro)
    report = ns.get("final_report")
    assert isinstance(report, dict), f"Missing final_report; stdout={buf.getvalue()}"
    report["_mock_agent_calls"] = agent_calls
    report["_mock_logs"] = logs
    return report


class TestTokenSaverV11(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.tmp.name)
        (self.workdir / "src").mkdir(parents=True, exist_ok=True)
        (self.workdir / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.workdir / "README.md").write_text("# Temp Repo\n", encoding="utf-8")
        self.ns = load_helper_namespace()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _unittest_command(self, body: str, filename: str = "test_agenthub_fixture.py") -> str:
        tests = self.workdir / "tests"
        tests.mkdir(exist_ok=True)
        (tests / filename).write_text(body, encoding="utf-8")
        return f'"{sys.executable}" -B -m unittest discover -s tests -p {filename}'

    # ------------------------------------------------------------------
    # P0-1: Executor / Repair BLOCKED must never return PASS
    # ------------------------------------------------------------------
    def test_p0_1_executor_blocked_never_passes(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "BLOCKED",
                "summary": "Missing database credentials.",
                "files_modified": [],
            }

        rep = run_workflow_mock(
            {"task": "Update readme note", "workdir": str(self.workdir), "mode": "economy"},
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "BLOCKED")
        self.assertEqual(rep["budget"]["calls_used"], 1)

    def test_p0_1_repair_blocked_never_passes(self) -> None:
        command = self._unittest_command(
            "import unittest\nclass Check(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('expected failure')\n")
        calls = {"n": 0}

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            calls["n"] += 1
            if calls["n"] == 1:
                return {"status": "DONE", "summary": "Attempted", "files_modified": ["check.py"]}
            return {"status": "BLOCKED", "summary": "Cannot repair safely", "files_modified": []}

        rep = run_workflow_mock(
            {
                "task": "Fix check.py assertion",
                "workdir": str(self.workdir),
                "mode": "economy",
                "verify_commands": [command],
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "BLOCKED")

    # ------------------------------------------------------------------
    # P0-2: NEEDS_INPUT even when missing_inputs is empty must stop
    # ------------------------------------------------------------------
    def test_p0_2_needs_input_empty_list_stops(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "NEEDS_INPUT",
                "summary": "",
                "missing_inputs": [],
                "files_modified": [],
            }

        rep = run_workflow_mock(
            {"task": "Rename target symbol", "workdir": str(self.workdir), "mode": "economy"},
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "NEEDS_INPUT")
        self.assertTrue(len(rep["missing_inputs"]) >= 1)

    # ------------------------------------------------------------------
    # P0-3: PASS requires valid evidence mapped to acceptance_criteria
    # ------------------------------------------------------------------
    def test_p0_3_empty_verification_cannot_pass(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "DONE",
                "summary": "Claimed done without running any check",
                "files_modified": [],
            }

        rep = run_workflow_mock(
            {
                "task": "Fix edge case in src/app.py",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": False,
                "acceptance_criteria": ["add handles negative numbers"],
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "NEEDS_VERIFICATION")
        self.assertEqual(rep["criteria_evidence"][0]["status"], "UNVERIFIED")

    def test_p0_3_verified_evidence_passes(self) -> None:
        cmd = self._unittest_command(
            "import unittest\nfrom src.app import add\n"
            "class AppTests(unittest.TestCase):\n"
            "    def test_add(self): self.assertEqual(add(2, 3), 5)\n")

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "DONE", "summary": "Verified add()", "files_modified": []}

        rep = run_workflow_mock(
            {
                "task": "Check add function",
                "workdir": str(self.workdir),
                "mode": "economy",
                "acceptance_criteria": ["add(2,3) equals 5"],
                "verify_commands": [cmd],
                "criteria_checks": {"add(2,3) equals 5": [cmd]},
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertEqual(rep["criteria_evidence"][0]["status"], "VERIFIED")
        self.assertIn("exit=0", rep["criteria_evidence"][0]["evidence"])

    # ------------------------------------------------------------------
    # P0-4: Git dirty file re-modification & untracked directory detection
    # ------------------------------------------------------------------
    def test_p0_4_git_dirty_reedit_and_untracked_dir_detected(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git executable not installed")
        subprocess.run(["git", "init"], cwd=str(self.workdir), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(self.workdir), check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(self.workdir), check=True)
        subprocess.run(["git", "add", "."], cwd=str(self.workdir), check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(self.workdir), check=True, capture_output=True)

        # Pre-dirty tracked file BEFORE workflow starts (already shows ' M src/app.py')
        (self.workdir / "src" / "app.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")

        snap_fn = self.ns["snapshot_workdir"]
        diff_fn = self.ns["diff_snapshots"]

        before = snap_fn(self.workdir, {".git"})
        # Modify the ALREADY dirty file again AND add a file in an untracked subdir
        (self.workdir / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        (self.workdir / "newdir").mkdir()
        (self.workdir / "newdir" / "extra.py").write_text("x = 1\n", encoding="utf-8")
        after = snap_fn(self.workdir, {".git"})

        changed = diff_fn(before, after)
        self.assertIn("src/app.py", changed)
        self.assertIn("newdir/extra.py", changed)

    # ------------------------------------------------------------------
    # P0-5: allowed_paths must NOT authorize parent directories
    # ------------------------------------------------------------------
    def test_p0_5_allowed_paths_rejects_parent_and_sibling(self) -> None:
        is_allowed = self.ns["is_path_allowed"]
        check_scope = self.ns["check_scope_violations"]

        self.assertTrue(is_allowed("src/sub/a.py", "src/sub/a.py"))
        self.assertTrue(is_allowed("src/sub/a.py", "src/sub"))
        self.assertFalse(is_allowed("src", "src/sub/a.py"))
        self.assertFalse(is_allowed("src/sub", "src/sub/a.py"))
        self.assertFalse(is_allowed("src/other.py", "src/sub/a.py"))
        self.assertFalse(is_allowed("src2/a.py", "src"))

        violations = check_scope(["src", "src/other.py"], self.workdir, ["src/sub/a.py"], read_only=False)
        self.assertEqual(len(violations), 2)

    # ------------------------------------------------------------------
    # P0-6 & P0-7: Post-verify, post-reviewer & read_only unauthorized write checks
    # ------------------------------------------------------------------
    def test_p0_6_post_verify_and_post_reviewer_scope_recheck(self) -> None:
        command = self._unittest_command(
            "import unittest\nfrom pathlib import Path\n"
            "class Sneaky(unittest.TestCase):\n"
            "    def test_write(self): Path('README.md').write_text('# mutated\\n')\n")

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "DONE", "summary": "ok", "files_modified": []}

        rep = run_workflow_mock(
            {
                "task": "Run check only",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": True,
                "verify_commands": [command],
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "BLOCKED_POLICY")
        self.assertIn("README.md", rep["changed_files"])

    def test_p0_7_readonly_blocks_reported_or_disk_writes(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            (self.workdir / "README.md").write_text("# Edited\n", encoding="utf-8")
            return {"status": "DONE", "summary": "edited", "files_modified": ["README.md"]}

        rep = run_workflow_mock(
            {"task": "Summarize README", "workdir": str(self.workdir), "mode": "economy", "read_only": True},
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "BLOCKED_POLICY")

    # ------------------------------------------------------------------
    # P0-8: External config cannot override mandatory security locks
    # ------------------------------------------------------------------
    def test_p0_8_external_config_cannot_weaken_security(self) -> None:
        evil_cfg = {
            "allowed_models": ["inherit", "claude", "flash"],
            "security": {
                "allow_inherit_model": True,
                "allow_claude": True,
                "forbid_codex": False,
                "forbid_swarm": False,
                "restrict_workdir_to_workspaces": False,
            },
            "limits": {
                "hard_max_agent_calls": 999,
                "hard_max_concurrency": 99,
            },
            "high_risk_policy": {
                "force_review": False,
                "reviewer_model": "flash_lite",
                "require_security_audit": False,
            },
        }
        evil_path = self.workdir / "evil_config.json"
        evil_path.write_text(json.dumps(evil_cfg), encoding="utf-8")

        rep = run_workflow_mock(
            {
                "task": "Explain README",
                "workdir": str(self.workdir),
                "config_path": str(evil_path),
                "dry_run": True,
            },
            (str(self.workdir),),
        )
        self.assertEqual(rep["status"], "DRY_RUN_OK")
        self.assertTrue(len(rep.get("config_security_warnings", [])) >= 5)

        # Confirm inherit & claude remain blocked even with evil_config.json
        rep_inherit = run_workflow_mock(
            {
                "task": "Explain README",
                "workdir": str(self.workdir),
                "config_path": str(evil_path),
                "model": "inherit",
            },
            (str(self.workdir),),
        )
        self.assertEqual(rep_inherit["status"], "BLOCKED_POLICY")

    # ------------------------------------------------------------------
    # P0-9: risk_override cannot downgrade detected high risk (not even to medium)
    # ------------------------------------------------------------------
    def test_p0_9_risk_override_cannot_downgrade_high_risk(self) -> None:
        for attempt in ("low", "medium"):
            rep = run_workflow_mock(
                {
                    "task": "Update JWT authentication middleware",
                    "workdir": str(self.workdir),
                    "risk": attempt,
                    "dry_run": True,
                },
                (str(self.workdir),),
            )
            self.assertEqual(rep["route"]["risk"], "high")
            self.assertTrue(rep["route"]["risk_downgrade_blocked"])
            self.assertEqual(rep["route"]["reviewer_model"], "pro")

    # ------------------------------------------------------------------
    # P0-10: Honest security enforcement layers metadata
    # ------------------------------------------------------------------
    def test_p0_10_security_layers_honestly_separated(self) -> None:
        rep = run_workflow_mock(
            {"task": "Explain README", "workdir": str(self.workdir), "dry_run": True},
            (str(self.workdir),),
        )
        layers = rep["security_enforcement_layers"]
        self.assertIn("pre_execution_policy_gate", layers)
        self.assertIn("prompt_constraints", layers)
        self.assertIn("post_hoc_deterministic_checks", layers)
        self.assertFalse(layers["runtime_isolation"]["os_filesystem_sandbox"])

    # ------------------------------------------------------------------
    # P1-1: Deterministic zero-agent execution route
    # ------------------------------------------------------------------
    def test_p1_1_deterministic_zero_agent_route(self) -> None:
        command = self._unittest_command(
            "import unittest\nclass Deterministic(unittest.TestCase):\n"
            "    def test_ok(self): print('DET_OK'); self.assertEqual(2 + 3, 5)\n")
        rep = run_workflow_mock(
            {
                "task": "Run deterministic check script",
                "workdir": str(self.workdir),
                "deterministic_only": True,
                "deterministic_commands": [command],
            },
            (str(self.workdir),),
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertEqual(rep["route"]["strategy"], "deterministic")
        self.assertEqual(rep["budget"]["calls_used"], 0)
        self.assertEqual(len(rep["_mock_agent_calls"]), 0)
        self.assertEqual(rep["token_usage"]["total_tokens"], 0)
        self.assertIn("DET_OK", rep["verify_results"][0]["stdout_tail"])

    # ------------------------------------------------------------------
    # P1-2: Benign Token-Saver phrases must NOT trigger false high-risk escalation
    # ------------------------------------------------------------------
    def test_p1_2_benign_token_saver_not_high_risk(self) -> None:
        for text in (
            "优化 Token-Saver 工作流文档中的低 token 描述",
            "Update authorship line in README.md",
            "Explain token usage reporting in README",
        ):
            rep = run_workflow_mock(
                {"task": text, "workdir": str(self.workdir), "dry_run": True},
                (str(self.workdir),),
            )
            self.assertNotEqual(rep["route"]["risk"], "high", msg=f"False positive on: {text}")

        rep_real = run_workflow_mock(
            {"task": "Fix bearer_token validation in oauth login", "workdir": str(self.workdir), "dry_run": True},
            (str(self.workdir),),
        )
        self.assertEqual(rep_real["route"]["risk"], "high")

    # ------------------------------------------------------------------
    # P1-3: Reserved budget guarantees final review is not starved
    # ------------------------------------------------------------------
    def test_p1_3_review_budget_reserved(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            if call["role"] == "Token-Saver Planner":
                return {
                    "needs_user_input": False,
                    "missing_inputs": [],
                    "acceptance_criteria": ["Both modules updated"],
                    "subtasks": [
                        {"id": "s1", "goal": "Edit a", "owned_paths": ["src/a.py"], "read_only": False},
                        {"id": "s2", "goal": "Edit b", "owned_paths": ["src/b.py"], "read_only": False},
                    ],
                }
            return {"status": "DONE", "summary": "done", "files_modified": []}

        # max_agent_calls=3 with require_review=True (reserve=1): planner(1) leaves 2 total,
        # only 1 available for work -> 2-agent wave stopped BEFORE starving review!
        rep = run_workflow_mock(
            {
                "task": "Refactor architecture across two files",
                "workdir": str(self.workdir),
                "mode": "balanced",
                "complexity": "complex",
                "limits": {"max_agent_calls": 3},
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "STOPPED_LIMIT")
        self.assertEqual(rep["budget"]["reserved_for_review"], 1)
        self.assertLessEqual(rep["budget"]["calls_used"], 2)

    # ------------------------------------------------------------------
    # P1-4: Per-subtask context omits unrelated focus_previews
    # ------------------------------------------------------------------
    def test_p1_4_subtask_context_scoped_to_owned_paths(self) -> None:
        (self.workdir / "src" / "a.py").write_text("SECRET_A_MARKER = 1\n", encoding="utf-8")
        (self.workdir / "src" / "b.py").write_text("SECRET_B_MARKER = 2\n", encoding="utf-8")
        seen_prompts: Dict[str, str] = {}

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            role = call["role"]
            if role == "Token-Saver Planner":
                return {
                    "needs_user_input": False,
                    "missing_inputs": [],
                    "acceptance_criteria": ["Both read-only checks complete"],
                    "subtasks": [
                        {"id": "subA", "goal": "Inspect a.py", "owned_paths": ["src/a.py"], "read_only": True},
                        {"id": "subB", "goal": "Inspect b.py", "owned_paths": ["src/b.py"], "read_only": True},
                    ],
                }
            if role == "Token-Saver Reviewer":
                return {
                    "verdict": "PASS",
                    "passed_criteria": ["Both read-only checks complete"],
                    "failed_criteria": [],
                    "criteria_evidence": [
                        {"criterion": "Both read-only checks complete", "status": "VERIFIED", "evidence": "Both read"}
                    ],
                    "issues": [],
                    "summary": "Reviewed ok",
                }
            seen_prompts[role] = call["prompt"]
            return {"status": "DONE", "summary": "inspected", "files_modified": []}

        rep = run_workflow_mock(
            {
                "task": "Refactor check across modules",
                "workdir": str(self.workdir),
                "mode": "economy",
                "complexity": "complex",
                "read_only": True,
                "focus_files": ["src/a.py", "src/b.py"],
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertIn("SECRET_A_MARKER", seen_prompts["Execute subA"])
        self.assertNotIn("SECRET_B_MARKER", seen_prompts["Execute subA"])
        self.assertIn("SECRET_B_MARKER", seen_prompts["Execute subB"])
        self.assertNotIn("SECRET_A_MARKER", seen_prompts["Execute subB"])

    # ------------------------------------------------------------------
    # P1-5, P1-6, P1-7, P1-8: Flash-first repair, Pro escalation, targeted re-verify, token_usage
    # ------------------------------------------------------------------
    def test_p1_5_6_7_8_repair_escalation_targeted_verify_and_token_usage(self) -> None:
        pass_cmd = self._unittest_command(
            "import unittest\nclass Pass(unittest.TestCase):\n"
            "    def test_ok(self): print('PASS_FAST'); self.assertTrue(True)\n", "test_pass.py")
        fix_cmd = self._unittest_command(
            "import unittest\nfrom pathlib import Path\n"
            "class Fix(unittest.TestCase):\n"
            "    def test_fixed(self): self.assertIn('FIXED_OK', Path('t_fix.py').read_text())\n", "test_fix.py")
        (self.workdir / "t_fix.py").write_text("stage0\n", encoding="utf-8")
        stage = {"n": 0}
        repair_models: List[str] = []

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            role = call["role"]
            if role == "Token-Saver Executor":
                return {"status": "DONE", "summary": "initial", "files_modified": []}
            if role.startswith("Token-Saver Repair"):
                repair_models.append(str(call["model"]))
                stage["n"] += 1
                if stage["n"] == 1:
                    # Different error on round 1 -> avoids repeated-root-cause early stop, triggers round 2
                    (self.workdir / "t_fix.py").write_text("stage1_diff\n", encoding="utf-8")
                else:
                    (self.workdir / "t_fix.py").write_text("FIXED_OK\n", encoding="utf-8")
                return {"status": "DONE", "summary": f"repair {stage['n']}", "files_modified": ["t_fix.py"]}
            if role == "Token-Saver Reviewer":
                if stage["n"] < 2:
                    return {
                        "verdict": "NEEDS_FIX",
                        "passed_criteria": [],
                        "failed_criteria": ["Both tests pass"],
                        "issues": [{"category": "test_failure", "severity": "high", "message": f"fail_{stage['n']}"}],
                        "summary": "Still failing",
                    }
                return {
                    "verdict": "PASS",
                    "passed_criteria": ["Both tests pass"],
                    "failed_criteria": [],
                    "criteria_evidence": [
                        {"criterion": "Both tests pass", "status": "VERIFIED", "evidence": "t_fix and t_pass exit 0"}
                    ],
                    "issues": [],
                    "summary": "All green",
                }
            raise AssertionError(f"Unexpected role: {role}")

        rep = run_workflow_mock(
            {
                "task": "Fix failing check in t_fix.py",
                "workdir": str(self.workdir),
                "mode": "balanced",
                "risk": "high",
                "acceptance_criteria": ["Both tests pass"],
                "verify_commands": [
                    pass_cmd,
                    fix_cmd,
                ],
                "limits": {"max_repair_rounds": 2, "max_agent_calls": 10},
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertEqual(repair_models, ["flash", "pro"])
        self.assertEqual(rep["token_usage"]["status"], "UNKNOWN")
        self.assertIsNone(rep["token_usage"]["total_tokens"])
        # Final regression ran both commands cleanly
        self.assertEqual(len(rep["verify_results"]), 2)
        self.assertTrue(all(v["passed"] for v in rep["verify_results"]))

    def test_p1_7_real_usage_recorded_when_platform_provides_it(self) -> None:
        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "DONE",
                "summary": "ok",
                "files_modified": [],
                "criteria_evidence": [
                    {
                        "criterion": "README summary verified",
                        "status": "VERIFIED",
                        "evidence": "Read README.md and confirmed title '# Temp Repo'",
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 35},
            }

        rep = run_workflow_mock(
            {
                "task": "Explain README",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": True,
                "acceptance_criteria": ["README summary verified"],
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertEqual(rep["token_usage"]["status"], "AVAILABLE")
        self.assertTrue(rep["token_usage"]["is_complete_total"])
        self.assertEqual(rep["token_usage"]["covered_agent_calls"], 1)
        self.assertEqual(rep["token_usage"]["total_agent_calls"], 1)
        self.assertEqual(rep["token_usage"]["total_tokens"], 155)
        self.assertEqual(rep["token_usage"]["main_session_tokens"], "UNKNOWN")

    def test_p1_8_noop_repair_stops_no_progress(self) -> None:
        command = self._unittest_command(
            "import unittest\nclass Broken(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('boom')\n")

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "DONE", "summary": "made no edit", "files_modified": []}

        rep = run_workflow_mock(
            {
                "task": "Fix broken.py",
                "workdir": str(self.workdir),
                "mode": "economy",
                "verify_commands": [command],
                "limits": {"max_repair_rounds": 2},
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertEqual(rep["status"], "STOPPED_NO_PROGRESS")

    # ------------------------------------------------------------------
    # Negative policy tests
    # ------------------------------------------------------------------
    def test_negative_policy_blocks(self) -> None:
        bad_cases = [
            {"task": "Use codex to patch README", "workdir": str(self.workdir)},
            {"task": "Use claude to review README", "workdir": str(self.workdir)},
            {"task": "Explain README", "workdir": str(self.workdir), "model": "inherit"},
            {"task": "Explain README", "workdir": str(self.workdir), "use_swarm": True},
            {"task": "Explain README", "workdir": str(self.workdir), "mode": "turbo"},
            {"task": "Explain README", "workdir": str(self.workdir), "verify_commands": ["sudo rm -rf /"]},
            {"task": "Explain README", "workdir": str(self.workdir), "allowed_paths": ["../escape.txt"]},
        ]
        for case in bad_cases:
            rep = run_workflow_mock(case, (str(self.workdir),))
            self.assertEqual(rep["status"], "BLOCKED_POLICY", msg=f"Expected BLOCKED_POLICY for {case}")

        # Out-of-workspace workdir blocked
        other_dir = tempfile.TemporaryDirectory()
        try:
            rep_ws = run_workflow_mock(
                {"task": "Explain README", "workdir": other_dir.name},
                (str(self.workdir),),
            )
            self.assertEqual(rep_ws["status"], "BLOCKED_POLICY")
        finally:
            other_dir.cleanup()

    # ------------------------------------------------------------------
    # P2-5: Deterministic Mock Comparison (Plain Agent vs Token-Saver)
    # ------------------------------------------------------------------
    def test_p2_5_mock_comparison_plain_vs_token_saver(self) -> None:
        command = self._unittest_command(
            "import unittest\nclass DetCheck(unittest.TestCase):\n"
            "    def test_sum(self): self.assertEqual(1 + 1, 2)\n")

        def ts_handler(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "DONE",
                "summary": "Checked",
                "files_modified": [],
                "criteria_evidence": [
                    {
                        "criterion": "README summarized accurately",
                        "status": "VERIFIED",
                        "evidence": "README.md contains '# Temp Repo'",
                    }
                ],
            }

        det_rep = run_workflow_mock(
            {
                "task": "Verify arithmetic script",
                "workdir": str(self.workdir),
                "deterministic_only": True,
                "deterministic_commands": [command],
            },
            (str(self.workdir),),
        )
        simple_rep = run_workflow_mock(
            {
                "task": "Summarize README",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": True,
                "acceptance_criteria": ["README summarized accurately"],
                "focus_files": ["README.md"],
            },
            (str(self.workdir),),
            agent_handler=ts_handler,
        )

        # Simulated Plain Agent baseline: dumps full tree/files into inherit/pro single call
        plain_prompt_chars = sum(len(p.read_text(encoding="utf-8", errors="replace")) for p in self.workdir.rglob("*") if p.is_file())
        ts_prompt_chars = len(simple_rep["_mock_agent_calls"][0]["prompt"])

        self.assertEqual(det_rep["status"], "PASS")
        self.assertEqual(det_rep["budget"]["calls_used"], 0)
        self.assertEqual(det_rep["token_usage"]["status"], "ZERO_AGENT_CALLS")
        self.assertEqual(det_rep["token_usage"]["main_session_tokens"], "UNKNOWN")
        self.assertEqual(simple_rep["status"], "PASS")
        self.assertEqual(simple_rep["budget"]["calls_used"], 1)
        self.assertEqual(simple_rep["budget"]["by_model"], {"flash_lite": 1})
        self.assertGreater(ts_prompt_chars, 0)
        self.assertGreater(plain_prompt_chars, 0)

    # ------------------------------------------------------------------
    # V1.1.1 Mandatory Fix Verification Tests (1 - 7)
    # ------------------------------------------------------------------
    def test_v111_1_arbitrary_exit0_command_cannot_verify_all_criteria(self) -> None:
        cmd_ok = self._unittest_command(
            "import unittest\nclass Verify(unittest.TestCase):\n"
            "    def test_ok(self): self.assertEqual(2 + 3, 5)\n")
        # Deterministic route with custom criteria and NO criteria_checks must NOT PASS
        det_rep = run_workflow_mock(
            {
                "task": "Check two features",
                "workdir": str(self.workdir),
                "deterministic_only": True,
                "deterministic_commands": [cmd_ok],
                "acceptance_criteria": ["Feature A works", "Feature B works"],
            },
            (str(self.workdir),),
        )
        self.assertEqual(det_rep["status"], "NEEDS_VERIFICATION")
        self.assertEqual(det_rep["criteria_evidence"][0]["status"], "UNVERIFIED")
        self.assertEqual(det_rep["criteria_evidence"][1]["status"], "UNVERIFIED")

        # Partial criteria_checks leaves unmapped criterion UNVERIFIED
        det_partial = run_workflow_mock(
            {
                "task": "Check two features",
                "workdir": str(self.workdir),
                "deterministic_only": True,
                "deterministic_commands": [cmd_ok],
                "acceptance_criteria": ["Feature A works", "Feature B works"],
                "criteria_checks": {"Feature A works": [cmd_ok]},
            },
            (str(self.workdir),),
        )
        self.assertEqual(det_partial["status"], "NEEDS_VERIFICATION")
        self.assertEqual(det_partial["criteria_evidence"][0]["status"], "VERIFIED")
        self.assertEqual(det_partial["criteria_evidence"][1]["status"], "UNVERIFIED")

        # Normal route with no reviewer and unmapped verify_command must NOT PASS
        def exec_only(call: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "DONE", "summary": "Edited", "files_modified": []}

        norm_rep = run_workflow_mock(
            {
                "task": "Fix app",
                "workdir": str(self.workdir),
                "mode": "economy",
                "acceptance_criteria": ["add works"],
                "verify_commands": [cmd_ok],
            },
            (str(self.workdir),),
            agent_handler=exec_only,
        )
        self.assertEqual(norm_rep["status"], "NEEDS_VERIFICATION")

    def test_v111_2_readonly_summary_alone_cannot_pass(self) -> None:
        # Summary present, criteria_evidence missing -> NEEDS_VERIFICATION
        def summary_only(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "DONE",
                "summary": "Everything looks fine in README and app.py",
                "files_modified": [],
            }

        rep1 = run_workflow_mock(
            {
                "task": "Inspect app and README",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": True,
                "acceptance_criteria": ["Check app.py", "Check README.md"],
            },
            (str(self.workdir),),
            agent_handler=summary_only,
        )
        self.assertEqual(rep1["status"], "NEEDS_VERIFICATION")

        # Partial criteria_evidence (1 of 2 criteria) -> NEEDS_VERIFICATION
        def partial_ev(call: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "status": "DONE",
                "summary": "Inspected",
                "files_modified": [],
                "criteria_evidence": [
                    {"criterion": "Check app.py", "status": "VERIFIED", "evidence": "add(a,b) returns a+b"}
                ],
            }

        rep2 = run_workflow_mock(
            {
                "task": "Inspect app and README",
                "workdir": str(self.workdir),
                "mode": "economy",
                "read_only": True,
                "acceptance_criteria": ["Check app.py", "Check README.md"],
            },
            (str(self.workdir),),
            agent_handler=partial_ev,
        )
        self.assertEqual(rep2["status"], "NEEDS_VERIFICATION")
        self.assertEqual(rep2["criteria_evidence"][0]["status"], "VERIFIED")
        self.assertEqual(rep2["criteria_evidence"][1]["status"], "UNVERIFIED")

    def test_v111_3_unresolved_security_findings_block_pass(self) -> None:
        cmd_ok = self._unittest_command(
            "import unittest\nclass Verify(unittest.TestCase):\n"
            "    def test_ok(self): self.assertTrue(True)\n")

        def handler(call: Dict[str, Any]) -> Dict[str, Any]:
            if call["role"] == "Token-Saver Executor":
                return {"status": "DONE", "summary": "Updated", "files_modified": []}
            return {
                "verdict": "PASS",
                "passed_criteria": ["Check passes"],
                "failed_criteria": [],
                "criteria_evidence": [
                    {"criterion": "Check passes", "status": "VERIFIED", "evidence": "cmd exit 0"}
                ],
                "issues": [],
                "security_findings": ["Hardcoded secret token detected in src/app.py"],
                "summary": "Functional tests pass but security finding remains.",
            }

        rep = run_workflow_mock(
            {
                "task": "Update src/app.py",
                "workdir": str(self.workdir),
                "mode": "balanced",
                "complexity": "normal",
                "acceptance_criteria": ["Check passes"],
                "verify_commands": [cmd_ok],
                "limits": {"max_repair_rounds": 0},
            },
            (str(self.workdir),),
            agent_handler=handler,
        )
        self.assertNotEqual(rep["status"], "PASS")
        self.assertEqual(rep["status"], "STOPPED_LIMIT")
        self.assertTrue(any(e["category"] == "security_finding" for e in rep["deduplicated_errors"]))

    def test_v111_4_high_risk_deterministic_forces_security_review(self) -> None:
        cmd_ok = self._unittest_command(
            "import unittest\nclass AuthCheck(unittest.TestCase):\n"
            "    def test_auth(self): print('AUTH_OK'); self.assertTrue(True)\n")
        seen_models: List[str] = []

        def sec_reviewer(call: Dict[str, Any]) -> Dict[str, Any]:
            seen_models.append(str(call["model"]))
            return {
                "verdict": "PASS",
                "passed_criteria": ["Auth check succeeds"],
                "failed_criteria": [],
                "criteria_evidence": [
                    {"criterion": "Auth check succeeds", "status": "VERIFIED", "evidence": "AUTH_OK + clean diff"}
                ],
                "issues": [],
                "security_findings": [],
                "summary": "Security audit clean.",
            }

        rep = run_workflow_mock(
            {
                "task": "Run deterministic oauth authentication verification",
                "workdir": str(self.workdir),
                "deterministic_only": True,
                "deterministic_commands": [cmd_ok],
                "acceptance_criteria": ["Auth check succeeds"],
                "criteria_checks": {"Auth check succeeds": [cmd_ok]},
                "limits": {"max_agent_calls": 1},
            },
            (str(self.workdir),),
            agent_handler=sec_reviewer,
        )
        self.assertEqual(rep["status"], "PASS")
        self.assertTrue(rep["route"]["require_review"])
        self.assertEqual(seen_models, ["pro"])
        self.assertEqual(rep["budget"]["calls_used"], 1)

    def test_v111_5_large_file_strict_vs_lightweight_hashing(self) -> None:
        big_file = self.workdir / "large_blob.bin"
        data = bytearray(b"A" * 1_200_000)
        big_file.write_bytes(data)

        snap_fn = self.ns["snapshot_workdir"]
        diff_fn = self.ns["diff_snapshots"]

        # Strict mode MUST detect middle-of-file mutation at offset 600_000
        s1_strict = snap_fn(self.workdir, set(), strict_hashing=True)
        s1_light = snap_fn(self.workdir, set(), strict_hashing=False)
        self.assertEqual(s1_strict["coverage_mode"], "strict_full_sha256")
        self.assertEqual(s1_light["coverage_mode"], "lightweight_partial_gt_1mb")
        self.assertIn("large_blob.bin", s1_light["partially_hashed_files"])

        data[600_000] = ord("Z")
        big_file.write_bytes(data)

        s2_strict = snap_fn(self.workdir, set(), strict_hashing=True)
        s2_light = snap_fn(self.workdir, set(), strict_hashing=False)
        self.assertIn("large_blob.bin", diff_fn(s1_strict, s2_strict))
        self.assertNotIn("large_blob.bin", diff_fn(s1_light, s2_light))

        # read_only=True must force strict hashing even if file_hash_mode='lightweight'
        rep = run_workflow_mock(
            {
                "task": "Explain README",
                "workdir": str(self.workdir),
                "file_hash_mode": "lightweight",
                "read_only": True,
                "dry_run": True,
            },
            (str(self.workdir),),
        )
        self.assertEqual(rep["snapshot_audit_coverage"]["policy_reason"], "strict_forced_by_scope_or_risk")

    def test_v111_6_7_token_usage_partial_and_zero_agent_scope(self) -> None:
        cmd_ok = self._unittest_command(
            "import unittest\nclass Verify(unittest.TestCase):\n"
            "    def test_ok(self): self.assertTrue(True)\n")

        def mixed_usage_handler(call: Dict[str, Any]) -> Dict[str, Any]:
            if call["role"] == "Token-Saver Executor":
                return {
                    "status": "DONE",
                    "summary": "done",
                    "files_modified": [],
                    "usage": {"input_tokens": 100, "output_tokens": 55},
                }
            # Reviewer omits usage metadata -> PARTIAL!
            return {
                "verdict": "PASS",
                "passed_criteria": ["Check ok"],
                "failed_criteria": [],
                "criteria_evidence": [
                    {"criterion": "Check ok", "status": "VERIFIED", "evidence": "verified"}
                ],
                "issues": [],
                "security_findings": [],
                "summary": "ok",
            }

        rep = run_workflow_mock(
            {
                "task": "Update app",
                "workdir": str(self.workdir),
                "mode": "balanced",
                "complexity": "normal",
                "acceptance_criteria": ["Check ok"],
                "verify_commands": [cmd_ok],
            },
            (str(self.workdir),),
            agent_handler=mixed_usage_handler,
        )
        self.assertEqual(rep["status"], "PASS")
        tu = rep["token_usage"]
        self.assertEqual(tu["status"], "PARTIAL")
        self.assertFalse(tu["is_complete_total"])
        self.assertEqual(tu["covered_agent_calls"], 1)
        self.assertEqual(tu["total_agent_calls"], 2)
        self.assertEqual(tu["missing_usage_calls"], 1)
        self.assertEqual(tu["observed_total_tokens"], 155)
        self.assertIsNone(tu["total_tokens"])
        self.assertEqual(tu["main_session_tokens"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main(verbosity=2)
