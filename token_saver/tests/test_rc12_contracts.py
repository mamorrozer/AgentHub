# -*- coding: utf-8 -*-
"""RC1.2 contract tests for Token-Saver.

Covers:
* forbid_codex=true cannot be overridden by a Hybrid allow;
* explicit approval + sufficient budget can hand a code task to Codex;
* H01 authorization denial wins over local approval;
* code artifacts cannot be markdown-only;
* leaf workers cannot recursively create Leaders;
* simple/deterministic/complex dispatch shapes;
* H02 budget outcomes never release after launch;
* cost-aware session resume choice;
* single post-dispatch state read and no summarize call.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
TOKEN_SAVER_DIR = TESTS_DIR.parent
REPO_TESTS_DIR = TOKEN_SAVER_DIR.parent / "tests"
for path in (TESTS_DIR, TOKEN_SAVER_DIR, REPO_TESTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import agenthub_backend  # noqa: E402
import artifact_contract  # noqa: E402
import auth_bridge  # noqa: E402
import budget_bridge  # noqa: E402
import session_cost  # noqa: E402
from test_token_saver import load_helper_namespace  # noqa: E402
from agenthub_test_support import owner_enable_codex  # noqa: E402


def _write_config(workdir: Path, *, allow_codex: bool, forbid_codex: bool = True) -> Path:
    path = workdir / "token_saver_config.json"
    path.write_text(json.dumps({
        "agenthub_backend": {
            "enabled": True,
            "allow_codex_worker": allow_codex,
            "external_workers": ["codex", "local"],
        },
        "security": {"forbid_codex": forbid_codex},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _validate(ns, workdir: Path, config: Path, *, approved: bool, task: str = "Write a small parser"):
    args = {
        "task": task,
        "workdir": str(workdir),
        "config_path": str(config),
        "execution_backend": "hybrid",
    }
    if approved:
        args["codex_approved"] = True
    return ns["validate_inputs_and_policy"](args, (str(workdir),))


class CodexAuthorizationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_helper_namespace()

    def test_hybrid_allow_without_explicit_approval_never_adds_codex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=True)
            ctx, report = _validate(self.ns, ws, cfg, approved=False)
            self.assertIsNone(report)
            self.assertNotIn("codex", ctx["external_workers"])
            self.assertFalse(ctx["codex_authorization"]["allowed"])
            self.assertEqual(ctx["codex_authorization"]["code"], "EXPLICIT_APPROVAL_REQUIRED")

        # Defense in depth: even a caller that passes forbid=False to the
        # bridge cannot turn a bare Hybrid allow into a Codex approval.
        decision = auth_bridge.authorize_codex_handoff(
            backend="hybrid", explicit_approval=False, hybrid_allow=True, forbid=False,
        )
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "EXPLICIT_APPROVAL_REQUIRED")

    def test_string_false_approval_is_not_treated_as_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=True)
            args = {
                "task": "Write a small parser",
                "workdir": str(ws),
                "config_path": str(cfg),
                "execution_backend": "hybrid",
                "codex_approved": "false",
            }
            ctx, report = self.ns["validate_inputs_and_policy"](args, (str(ws),))
            self.assertIsNone(report)
            self.assertNotIn("codex", ctx["external_workers"])
            self.assertFalse(ctx["codex_authorization"]["allowed"])

    def test_explicit_approval_without_hybrid_allow_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=False)
            ctx, report = _validate(self.ns, ws, cfg, approved=True)
            self.assertIsNone(report)
            self.assertNotIn("codex", ctx["external_workers"])
            self.assertEqual(ctx["codex_authorization"]["code"], "HYBRID_ALLOW_DISABLED")

    def test_config_forbid_false_is_relocked_and_still_requires_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=True, forbid_codex=False)
            ctx, report = _validate(self.ns, ws, cfg, approved=False)
            self.assertIsNone(report)
            self.assertTrue(ctx["config"]["security"]["forbid_codex"])
            self.assertTrue(any("security.forbid_codex" in w and "forced back" in w
                                for w in ctx["config_security_warnings"]))
            self.assertEqual(ctx["codex_authorization"]["code"], "EXPLICIT_APPROVAL_REQUIRED")

    def test_explicit_approval_and_hybrid_allow_authorize_codex_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            owner_enable_codex(ws)
            cfg = _write_config(ws, allow_codex=True)
            with patch("personal.authorization.decide", return_value={
                    "allowed": True, "code": "ALLOW", "reason": "offline owner fixture"}):
                ctx, report = _validate(self.ns, ws, cfg, approved=True)
            self.assertIsNone(report)
            self.assertIn("codex", ctx["external_workers"])
            self.assertTrue(ctx["codex_authorization"]["allowed"])
            self.assertIn("AUTHORIZED", ctx["codex_authorization"]["code"])

    def test_task_directive_is_blocked_without_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=True)
            ctx, report = _validate(self.ns, ws, cfg, approved=False, task="Use codex to implement the parser")
            self.assertIsNone(ctx)
            self.assertEqual(report["status"], "BLOCKED_POLICY")

    def test_h01_denial_wins_over_local_approval(self) -> None:
        decision = auth_bridge.authorize_codex_handoff(
            backend="hybrid", explicit_approval=True, hybrid_allow=True, forbid=True,
            project="C:/synthetic/project",
            h01_decide=lambda **_kw: {"allowed": False, "code": "TOKEN_SAVER_CODEX_FORBIDDEN",
                                      "reason": "origin token_saver forbids codex"},
        )
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["auth_source"], "H01")
        self.assertIn("H01_DENIED", decision["code"])

    def test_h01_allow_is_propagated(self) -> None:
        seen = {}
        def allow(**kwargs):
            seen.update(kwargs)
            return {"allowed": True, "code": "ALLOW"}
        decision = auth_bridge.authorize_codex_handoff(
            backend="hybrid", explicit_approval=True, hybrid_allow=True, forbid=True,
            project="C:/synthetic/project",
            h01_decide=allow,
        )
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["code"], "AUTHORIZED_H01")
        self.assertEqual(decision["auth_source"], "H01")
        self.assertEqual(seen["origin"], "token_saver")

    def test_handoff_requires_explicit_project(self) -> None:
        decision = auth_bridge.authorize_codex_handoff(
            backend="hybrid", explicit_approval=True, hybrid_allow=True,
            project=None, h01_decide=lambda **_kw: {"allowed": True, "code": "ALLOW"})
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "PROJECT_REQUIRED")

    def test_missing_h01_fails_closed_in_production_path(self) -> None:
        with patch.object(auth_bridge, "_load_h01_decide", return_value=None):
            decision = auth_bridge.authorize_codex_handoff(
                backend="hybrid", explicit_approval=True, hybrid_allow=True,
                forbid=True, project="C:/synthetic/project", model="codex-local")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "H01_UNAVAILABLE")
        self.assertEqual(decision["auth_source"], "NONE")

    def test_codex_gate_removes_codex_from_routing(self) -> None:
        selected = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement parser",
             "owned_paths": ["src/parser.py"]},
            {"risk": "low", "complexity": "normal"}, "hybrid",
            external_workers=["codex", "local"], codex_allowed=False,
        )
        self.assertEqual(selected["agent"], "local")

        selected_ok = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement parser",
             "owned_paths": ["src/parser.py"]},
            {"risk": "low", "complexity": "normal"}, "hybrid",
            external_workers=["codex", "local"], codex_allowed=True,
        )
        self.assertEqual(selected_ok["agent"], "codex")

        # Fail-closed default: a caller that forgets to pass the H01 result
        # must not inherit Codex merely because the Hybrid allow list has it.
        selected_default = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement parser",
             "owned_paths": ["src/parser.py"]},
            {"risk": "low", "complexity": "normal"}, "hybrid",
            external_workers=["codex", "local"],
        )
        self.assertEqual(selected_default["agent"], "local")


class ArtifactContractTests(unittest.TestCase):
    def test_markdown_only_code_artifact_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "CODE_ARTIFACT_REQUIRED"):
            artifact_contract.validate_expected_artifacts("implement", ["docs/report.md"])

    def test_code_artifact_is_accepted(self) -> None:
        self.assertEqual(
            artifact_contract.validate_expected_artifacts("implement", ["src/parser.py"]),
            ["src/parser.py"],
        )

    def test_document_role_can_deliver_markdown(self) -> None:
        self.assertEqual(
            artifact_contract.validate_expected_artifacts("verify", ["results/report.md"]),
            ["results/report.md"],
        )

    def test_markdown_only_completed_result_is_a_violation(self) -> None:
        ok, reason = artifact_contract.result_has_code_evidence(
            "implement", ["src/parser.py"], ["docs/implementation.md"])
        self.assertFalse(ok)
        self.assertIn("ARTIFACT_CONTRACT_VIOLATION", reason)

    def test_agenthub_artifact_helper_rejects_markdown_only_code_task(self) -> None:
        with self.assertRaisesRegex(ValueError, "CODE_ARTIFACT_REQUIRED"):
            agenthub_backend._subtask_expected_artifacts(
                {"role": "implement", "expected_artifacts": ["docs/implementation.md"]}, 0)

    def test_agenthub_artifact_helper_accepts_code_path(self) -> None:
        self.assertEqual(
            agenthub_backend._subtask_expected_artifacts(
                {"role": "implement", "expected_artifacts": ["src/parser.py"]}, 0),
            ["src/parser.py"],
        )


class LeafRecursionTests(unittest.TestCase):
    def test_leader_role_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "LEAF_RECURSION_FORBIDDEN"):
            agenthub_backend.assert_leaf_subtask({"id": "x", "role": "leader"})

    def test_allow_sub_planning_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "LEAF_RECURSION_FORBIDDEN"):
            agenthub_backend.assert_leaf_subtask(
                {"id": "x", "role": "implement", "allow_sub_planning": True})

    def test_deeper_planning_depth_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "LEAF_RECURSION_FORBIDDEN"):
            agenthub_backend.assert_leaf_subtask(
                {"id": "x", "role": "implement", "planning_depth": 2})

    def test_ordinary_leaf_passes(self) -> None:
        agenthub_backend.assert_leaf_subtask(
            {"id": "x", "role": "implement", "planning_depth": 1})


class DispatchShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_helper_namespace()

    def test_simple_task_is_one_worker(self) -> None:
        shape = self.ns["dispatch_shape_for_route"]({"strategy": "single"})
        self.assertEqual(shape["shape"], "single_worker")
        self.assertEqual(shape["max_workers"], 1)
        self.assertFalse(shape["dag"])

    def test_deterministic_task_is_local(self) -> None:
        shape = self.ns["dispatch_shape_for_route"](
            {"strategy": "deterministic", "require_review": False})
        self.assertEqual(shape["shape"], "deterministic_local")
        self.assertEqual(shape["max_workers"], 0)
        self.assertFalse(shape["review_only_model_call"])

    def test_only_complex_task_enters_hybrid_dag(self) -> None:
        shape = self.ns["dispatch_shape_for_route"](
            {"strategy": "plan_execute_review", "max_subtasks": 3})
        self.assertEqual(shape["shape"], "hybrid_dag")
        self.assertEqual(shape["max_workers"], 3)
        self.assertTrue(shape["dag"])

    def test_simple_route_keeps_single_worker_even_with_hybrid_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_config(ws, allow_codex=False)
            ctx, report = self.ns["validate_inputs_and_policy"]({
                "task": "Fix a small typo",
                "workdir": str(ws),
                "config_path": str(cfg),
                "execution_backend": "hybrid",
            }, (str(ws),))
            self.assertIsNone(report)
            route = self.ns["classify_and_route"](ctx)
            self.assertEqual(route["strategy"], "single")
            self.assertEqual(route["dispatch_shape"]["shape"], "single_worker")
            self.assertEqual(route["dispatch_shape"]["max_workers"], 1)


class H02BudgetContractTests(unittest.TestCase):
    def test_failed_after_launch_is_uncertain_and_not_released(self) -> None:
        item = budget_bridge.classify_result("FAILED", launched=True)
        self.assertEqual(item["outcome"], "uncertain")
        self.assertFalse(item["release_allowed"])

    def test_prelaunch_block_with_evidence_is_not_started(self) -> None:
        item = budget_bridge.classify_result(
            "BLOCKED", "QUOTA_PRELAUNCH", launched=False, evidence="quota gate denied before spawn")
        self.assertEqual(item["outcome"], "not_started")
        self.assertTrue(item["release_allowed"])

    def test_prelaunch_marker_without_evidence_stays_uncertain(self) -> None:
        item = budget_bridge.classify_result("BLOCKED", "QUOTA_PRELAUNCH", launched=False)
        self.assertEqual(item["outcome"], "uncertain")
        self.assertFalse(item["release_allowed"])

    def test_lifecycle_uses_h02_methods_and_never_releases_after_launch(self) -> None:
        class FakeQuota:
            def __init__(self):
                self.calls = []

            def reserve(self, **kwargs):
                self.calls.append(("reserve", kwargs))
                return {"ok": True, "reservation_id": "R1"}

            def begin_launch(self, rid):
                self.calls.append(("begin_launch", rid))
                return {"ok": True}

            def confirm_started(self, rid):
                self.calls.append(("confirm_started", rid))
                return {"ok": True}

            def uncertain(self, rid):
                self.calls.append(("uncertain", rid))
                return {"ok": True}

            def resolve(self, rid, outcome, *, evidence):
                self.calls.append(("resolve", rid, outcome, evidence))
                return {"ok": True}

            def release(self, rid, reason):
                self.calls.append(("release", rid))
                return {"ok": True}

        quota = FakeQuota()
        life = budget_bridge.QuotaLifecycle(quota)
        life.reserve("codex", role="implement", project="p", request_key="k")
        life.mark_launching("R1")
        life.mark_started("R1")
        settled = life.settle("R1", "uncertain", evidence="session timeout")
        self.assertTrue(settled["ok"])
        self.assertNotIn("release", [c[0] for c in quota.calls])
        self.assertIn("uncertain", [c[0] for c in quota.calls])
        blocked = life.settle("R1", "not_started", evidence="late release attempt")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "H02_RELEASE_AFTER_LAUNCH_FORBIDDEN")


class SessionCostTests(unittest.TestCase):
    def _make_project(self, status: str = "COMPLETED", session_bytes: int = 120) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = Path(tmp.name)
        sessions = project / ".agenthub_personal" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "S1.json").write_text("x" * session_bytes, encoding="utf-8")
        (sessions / "client_sessions.json").write_text(json.dumps({
            "entries": [{"client_id": "antigravity", "session_id": "S1",
                         "step_id": "STEP-01", "status": status}]
        }), encoding="utf-8")
        return project

    def test_small_session_resumes(self) -> None:
        project = self._make_project()
        choice = session_cost.choose_session_strategy(project, fresh_chars=2400)
        self.assertEqual(choice["choice"], "resume")
        self.assertEqual(choice["reason_code"], "RESUME_WITHIN_CHAR_BUDGET")
        self.assertEqual(choice["basis"], "CHARS_PROXY_NOT_TOKENS")

    def test_uncertain_session_never_resumes(self) -> None:
        project = self._make_project(status="UNCERTAIN")
        choice = session_cost.choose_session_strategy(project, fresh_chars=2400)
        self.assertEqual(choice["choice"], "fresh")
        self.assertEqual(choice["reason_code"], "NO_RESUMABLE_SESSION")

    def test_expensive_session_starts_fresh(self) -> None:
        project = self._make_project(session_bytes=6000)
        choice = session_cost.choose_session_strategy(project, fresh_chars=2400)
        self.assertEqual(choice["choice"], "fresh")
        self.assertEqual(choice["reason_code"], "RESUME_TOO_EXPENSIVE")


class CompactStateReadTests(unittest.TestCase):
    def test_post_dispatch_single_state_read_and_no_summarize(self) -> None:
        root = Path(agenthub_backend.DEFAULT_AGENTHUB_ROOT)
        if not (root / "personal" / "controller" / "controller.py").is_file():
            self.skipTest("release Controller unavailable")
        ctl, _, _ = agenthub_backend._ensure_agenthub_import(str(root))
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            with patch("personal.controller.execution.dispatch_with_repair",
                       return_value={"ok": True}), \
                 patch("personal.controller.controller.summarize",
                       side_effect=AssertionError("summarize must not be called")):
                result = agenthub_backend.execute_subtasks_via_agenthub(
                    workdir=project, task_text="Compact state read",
                    subtasks=[{"id": "next", "goal": "Analyze", "role": "verify",
                               "owned_paths": ["results/next.txt"]}],
                    criteria=["output produced"], route={"risk": "low"},
                    agenthub_root=str(root), chosen_agents={"next": "local"},
                )
            self.assertTrue(result["step_ids"], result)
            self.assertEqual(result["metrics"]["state_loads_after_dispatch"], 1)
            self.assertEqual(result["metrics"]["summarize_calls"], 0)
            self.assertEqual(result["metrics"]["session_sync_calls"], 0)
            self.assertEqual(result["metrics"]["log_files_read"], 0)
            self.assertIn("counts", result["agenthub_summary"])


if __name__ == "__main__":
    unittest.main()



