# -*- coding: utf-8 -*-
"""Unit & negative tests for Token-Saver external AgentHub / hybrid backend."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOKEN_SAVER_DIR = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(TOKEN_SAVER_DIR) not in sys.path:
    sys.path.insert(0, str(TOKEN_SAVER_DIR))

import agenthub_backend  # noqa: E402
from test_token_saver import run_workflow_mock  # noqa: E402
try:
    from tests.agenthub_test_support import owner_enable_codex  # noqa: E402
except ModuleNotFoundError:
    from agenthub_test_support import owner_enable_codex  # noqa: E402


class TokenSaverAgentHubBackendTests(unittest.TestCase):
    def test_real_controller_appends_to_existing_legacy_steps(self) -> None:
        root = Path(agenthub_backend.DEFAULT_AGENTHUB_ROOT)
        if not (root / "personal" / "controller" / "controller.py").is_file():
            self.skipTest("release Controller unavailable")
        ctl, _, _ = agenthub_backend._ensure_agenthub_import(str(root))
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            ctl.project_init(project, "Existing legacy project")
            legacy_state = ctl.core.load_state(project)
            legacy = legacy_state["steps"][0]
            legacy.update(role="requirements", agent="local",
                          expected_artifacts=["inputs/requirements.json"])
            legacy_state["steps"] = [legacy]
            ctl.core.save_state(project, legacy_state)
            before = ctl.core.load_state(project)["steps"]
            self.assertTrue(before)
            self.assertTrue(any("model" not in row for row in before))
            with patch("personal.controller.execution.dispatch_with_repair",
                       return_value={"ok": True}):
                result = agenthub_backend.execute_subtasks_via_agenthub(
                    workdir=project, task_text="Append a task",
                    subtasks=[{"id": "next", "goal": "Analyze", "role": "verify",
                               "owned_paths": ["results/next.txt"]}],
                    criteria=["output produced"], route={"risk": "low"},
                    agenthub_root=str(root), chosen_agents={"next": "local"})
            after = ctl.core.load_state(project)["steps"]
            self.assertTrue(result["step_ids"], result)
            self.assertEqual(after[:len(before)], before)
            self.assertEqual(after[-1]["step_id"], result["step_ids"][0])

    def test_real_controller_initializes_then_appends_tasks(self) -> None:
        root = Path(agenthub_backend.DEFAULT_AGENTHUB_ROOT)
        if not (root / "personal" / "controller" / "controller.py").is_file():
            self.skipTest("release Controller unavailable")
        ctl, _, _ = agenthub_backend._ensure_agenthub_import(str(root))
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            def run(task_id):
                return agenthub_backend.execute_subtasks_via_agenthub(
                    workdir=project, task_text="Exercise Controller task creation",
                    subtasks=[{"id": task_id, "goal": "Analyze sample", "role": "verify",
                               "owned_paths": [f"results/{task_id}.txt"]}],
                    criteria=["artifact exists"], route={"risk": "low"},
                    agenthub_root=str(root), chosen_agents={task_id: "local"})
            with patch("personal.controller.execution.dispatch_with_repair",
                       return_value={"ok": True}):
                first = run("one")
                state1 = ctl.core.load_state(project)
                second = run("two")
                state2 = ctl.core.load_state(project)
            self.assertEqual(first["step_ids"], ["TS-01"])
            self.assertEqual(second["step_ids"], ["TS-02"])
            self.assertEqual([s["step_id"] for s in state2["steps"]], ["TS-01", "TS-02"])
            self.assertEqual(state1["steps"][0], state2["steps"][0])
            self.assertEqual(state2["steps"][1]["agent"], "local")

    def test_hybrid_routes_normal_implementation_to_local_under_global_codex_forbid(self) -> None:
        # RC1.2: the old assertion expected Codex here. That assertion is
        # obsolete because security.forbid_codex is a mandatory lock and the
        # unified authorization policy outranks Hybrid's allow_codex_worker.
        # This lower-level router is fail-closed by default; the explicitly
        # authorized Codex path is covered by test_rc12_contracts.
        selected = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement a small parser",
             "owned_paths": ["src/parser.py"]},
            {"risk": "low", "complexity": "normal"},
            "hybrid",
            external_workers=["codex", "local"],
        )
        self.assertEqual(selected["channel"], "agenthub")
        self.assertEqual(selected["agent"], "local")
        self.assertFalse(selected["allow_sub_planning"])

    def test_policy_blocks_invalid_backend_and_escaping_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj"
            ws.mkdir()
            rep = run_workflow_mock(
                {
                    "task": "Fix bug in module",
                    "workdir": str(ws),
                    "execution_backend": "unknown_backend",
                },
                (str(ws),),
            )
            self.assertEqual(rep["status"], "BLOCKED_POLICY")

            outside = Path(tmp) / "outside_proj"
            outside.mkdir()
            rep2 = run_workflow_mock(
                {
                    "task": "Fix bug in module",
                    "workdir": str(ws),
                    "execution_backend": "hybrid",
                    "agenthub_project": str(outside),
                },
                (str(ws),),
            )
            self.assertEqual(rep2["status"], "BLOCKED_POLICY")

    def test_anti_recursion_prevents_nested_planning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj_rec"
            ws.mkdir()
            (ws / "app.py").write_text("def x():\n    return 1\n", encoding="utf-8")

            calls = []

            def _handler(call):
                calls.append(call)
                return {
                    "status": "DONE",
                    "summary": "Implemented leaf change",
                    "files_modified": ["app.py"],
                }

            rep = run_workflow_mock(
                {
                    "task": "Refactor multi-file architecture across pipeline",
                    "workdir": str(ws),
                    "mode": "balanced",
                    "execution_backend": "hybrid",
                    "planning_depth": 1,
                    "acceptance_criteria": ["Leaf execution completes without recursive planner"],
                    "verify_commands": ["python -m unittest discover -s tests -q"],
                },
                (str(ws),),
                agent_handler=_handler,
            )
            self.assertTrue(rep.get("recursion_prevented"))
            self.assertEqual(rep["route"]["strategy"], "execute_review")
            # Note: Reviewer still runs (execute_review), but Planner must NOT run
            roles = [c["role"] for c in calls]
            self.assertNotIn("Token-Saver Planner", roles)

    def test_hybrid_backend_mixes_native_planner_reviewer_with_agenthub_leaf(self) -> None:
        """RC1.2 contract revision: keep the scenario, update the obsolete Codex expectation.

        Original RC1.1 expectation was ``{"implement": "codex", "tests": "local"}``
        while ``security.forbid_codex=true``; that encoded the pre-RC1.1 behavior.
        Under the RC1.1/RC1.2 contract a Hybrid allow can never override the
        mandatory forbid, so the same workflow must route the implementation to
        a non-Codex leaf (local) and still use native planner/reviewer.
        The test id and coverage are preserved; only the invalid expectation is
        updated. Original red-light evidence remains in
        reports/V142_RC1_1_evidence/.
        """
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj_hybrid"
            ws.mkdir()
            (ws / "src").mkdir()
            (ws / "tests").mkdir()
            (ws / "src" / "math_ops.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            (ws / "tests" / "test_math.py").write_text(
                "import unittest\nfrom src.math_ops import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(add(1, 2), 3)\n",
                encoding="utf-8",
            )

            dispatched_external = []

            def _custom_ah_executor(ctx):
                dispatched_external.append(ctx)
                spec = ctx["spec"]
                expected = list(spec.get("expected_artifacts") or [])
                return {
                    "status": "DONE",
                    "summary": f"Executed {spec['step_id']} via AgentHub ({spec['agent']})",
                    "files_modified": expected[:1] or ["tests/test_math.py"],
                    "usage": {"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
                }

            def _native_handler(call):
                role = call["role"]
                if role == "Token-Saver Planner":
                    return {
                        "needs_user_input": False,
                        "missing_inputs": [],
                        "acceptance_criteria": ["tests pass"],
                        "subtasks": [
                            {
                                "id": "sub_impl",
                                "goal": "Update core implementation",
                                "owned_paths": ["src/math_ops.py"],
                                "read_only": False,
                            },
                            {
                                "id": "sub_tests",
                                "goal": "Write unit tests for math_ops",
                                "owned_paths": ["tests/test_math.py"],
                                "read_only": False,
                            },
                        ],
                    }
                if role in ("Token-Saver Reviewer",):
                    return {
                        "verdict": "PASS",
                        "passed_criteria": ["tests pass"],
                        "failed_criteria": [],
                        "criteria_evidence": [
                            {"criterion": "tests pass", "status": "VERIFIED", "evidence": "unittest exited 0"}
                        ],
                        "issues": [],
                        "security_findings": [],
                        "summary": "All criteria verified.",
                    }
                return {
                    "status": "DONE",
                    "summary": "Updated math_ops natively",
                    "files_modified": ["src/math_ops.py"],
                }

            rep = run_workflow_mock(
                {
                    "task": "Refactor multi-file math_ops and write tests",
                    "workdir": str(ws),
                    "mode": "balanced",
                    "execution_backend": "hybrid",
                    "acceptance_criteria": ["tests pass"],
                    "verify_commands": ["python -m unittest discover -s tests -q"],
                    "agenthub_executor": _custom_ah_executor,
                },
                (str(ws),),
                agent_handler=_native_handler,
            )
            self.assertEqual(rep["status"], "PASS")
            self.assertEqual(rep["execution_backend"], "hybrid")
            self.assertEqual(len(dispatched_external), 2)
            by_role = {item["spec"]["role"]: item["spec"]["agent"] for item in dispatched_external}
            self.assertEqual(by_role, {"implement": "local", "tests": "local"})
            self.assertNotIn("codex", by_role.values())
            self.assertFalse(rep["codex_authorization"]["allowed"])
            self.assertTrue(rep.get("handoff_metrics"))
            # Contract revision consequence: the non-Codex route no longer spends
            # an extra Codex budget slot, so the two covered leaves are 2/2 and the
            # tracker reports AVAILABLE instead of the old PARTIAL/3-call state.
            self.assertEqual(rep["token_usage"]["status"], "AVAILABLE")
            self.assertEqual(rep["token_usage"]["total_tokens"], 330)

    def test_hybrid_explicit_approval_and_budget_routes_code_task_to_codex(self) -> None:
        """Positive RC1.2 path: explicit per-run approval + Hybrid allow + budget."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj_hybrid_codex"
            ws.mkdir()
            owner_enable_codex(ws)
            explicit_cfg = ws / "token_saver_explicit_worker.json"
            explicit_cfg.write_text(json.dumps({
                "agenthub_backend": {"enabled": True, "allow_codex_worker": True,
                                     "external_workers": ["codex", "local"]},
                "security": {"forbid_codex": True},
            }), encoding="utf-8")
            (ws / "src").mkdir()
            (ws / "tests").mkdir()
            (ws / "src" / "math_ops.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            (ws / "tests" / "test_math.py").write_text(
                "import unittest\nfrom src.math_ops import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(add(1, 2), 3)\n",
                encoding="utf-8",
            )

            dispatched_external = []

            def _custom_ah_executor(ctx):
                dispatched_external.append(ctx)
                spec = ctx["spec"]
                expected = list(spec.get("expected_artifacts") or [])
                return {
                    "status": "DONE",
                    "summary": f"Executed {spec['step_id']} via AgentHub ({spec['agent']})",
                    "files_modified": expected[:1] or ["src/math_ops.py"],
                    "usage": {"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
                }

            def _native_handler(call):
                role = call["role"]
                if role == "Token-Saver Planner":
                    return {
                        "needs_user_input": False,
                        "missing_inputs": [],
                        "acceptance_criteria": ["tests pass"],
                        "subtasks": [
                            {
                                "id": "sub_impl",
                                "goal": "Update core implementation",
                                "owned_paths": ["src/math_ops.py"],
                                "read_only": False,
                            },
                            {
                                "id": "sub_tests",
                                "goal": "Write unit tests for math_ops",
                                "owned_paths": ["tests/test_math.py"],
                                "read_only": False,
                            },
                        ],
                    }
                if role in ("Token-Saver Reviewer",):
                    return {
                        "verdict": "PASS",
                        "passed_criteria": ["tests pass"],
                        "failed_criteria": [],
                        "criteria_evidence": [
                            {"criterion": "tests pass", "status": "VERIFIED", "evidence": "unittest exited 0"}
                        ],
                        "issues": [],
                        "security_findings": [],
                        "summary": "All criteria verified.",
                    }
                return {"status": "DONE", "summary": "Updated math_ops natively",
                        "files_modified": ["src/math_ops.py"]}

            with patch("personal.authorization.decide", return_value={
                    "allowed": True, "code": "ALLOW", "reason": "offline owner fixture"}):
                rep = run_workflow_mock(
                    {
                        "task": "Refactor multi-file math_ops and write tests",
                        "workdir": str(ws),
                        "mode": "balanced",
                        "execution_backend": "hybrid",
                        "codex_approved": True,
                        "config_path": str(explicit_cfg),
                        "limits": {"max_agent_calls": 8},
                        "acceptance_criteria": ["tests pass"],
                        "verify_commands": ["python -m unittest discover -s tests -q"],
                        "agenthub_executor": _custom_ah_executor,
                        },
                        (str(ws),),
                        agent_handler=_native_handler,
                    )
            self.assertEqual(rep["status"], "PASS")
            self.assertEqual(len(dispatched_external), 2)
            by_role = {item["spec"]["role"]: item["spec"]["agent"] for item in dispatched_external}
            self.assertEqual(by_role, {"implement": "codex", "tests": "local"})
            self.assertTrue(rep["codex_authorization"]["allowed"])
            self.assertIn("AUTHORIZED", rep["codex_authorization"]["code"])
            self.assertEqual(rep["token_usage"]["observed_total_tokens"], 330)

    def test_test_goal_defaults_to_local_even_without_explicit_role(self) -> None:
        selected = agenthub_backend.select_subtask_executor(
            {"goal": "Write unit tests for the implementation", "owned_paths": ["tests/test_app.py"]},
            {"risk": "low", "complexity": "normal"}, "hybrid",
            external_workers=["codex", "local"],
        )
        self.assertEqual(selected["channel"], "agenthub")
        self.assertEqual(selected["agent"], "local")

    def test_high_risk_hybrid_keeps_execution_native_and_enforces_pro_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj_hr"
            ws.mkdir()
            (ws / "auth.py").write_text("def check(): return True\n", encoding="utf-8")

            sel = agenthub_backend.select_subtask_executor(
                {"id": "s1", "goal": "Update jwt auth check", "owned_paths": ["auth.py"], "read_only": False},
                {"risk": "high", "complexity": "normal"},
                "hybrid",
            )
            self.assertEqual(sel["channel"], "native")

            rep = run_workflow_mock(
                {
                    "task": "Audit jwt authentication boundary",
                    "workdir": str(ws),
                    "execution_backend": "hybrid",
                    "dry_run": True,
                },
                (str(ws),),
            )
            self.assertEqual(rep["status"], "DRY_RUN_OK")
            self.assertEqual(rep["route"]["risk"], "high")
            self.assertTrue(rep["route"]["require_review"])
            self.assertEqual(rep["route"]["reviewer_model"], "pro")


if __name__ == "__main__":
    unittest.main()




