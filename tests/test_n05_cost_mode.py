# -*- coding: utf-8 -*-
"""N05 offline tests.  No network, no real worker launch, no credentials."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "integration" / "l04_collab") not in sys.path:
    sys.path.insert(0, str(ROOT / "integration" / "l04_collab"))

from agenthub_cost import (buckets, context, integration, labels, limits, meter,
                           panel, policy as cost_policy, roles, session)
from agenthub_cost import benchmark as cost_benchmark
from integration.l04_collab.l04_collab import planning
from tools.engineering_ops.budget_policy import Gateway
from tools.engineering_ops.quota_state import QuotaState

OPT_IN = {"cost_mode": {"enabled": True}}


def make_project(tmp, *, with_memory=False, sessions=None):
    project = Path(tmp) / "proj"
    personal = project / ".agenthub_personal"
    personal.mkdir(parents=True, exist_ok=True)
    if with_memory:
        store = personal / "memory_store" / "projects" / "proj-1"
        store.mkdir(parents=True, exist_ok=True)
        (store / "memory.json").write_text(json.dumps({
            "goal": {"text": "build a parser", "version": 1},
            "constraints": [{"id": "C1", "text": "do not touch frozen tree"},
                            {"id": "C2", "text": "no credentials in context"}],
            "decisions": [{"id": "D1", "text": "parser uses a tokenizer"},
                          {"id": "D2", "text": "ui uses a table"}],
            "issues_open": [{"id": "I1", "text": "unicode edge case"}],
            "progress": {"phase": "BUILD", "percent": 40},
            "requirement_changes": [],
        }, ensure_ascii=False), encoding="utf-8")
    if sessions:
        path = personal / "sessions"
        path.mkdir(parents=True, exist_ok=True)
        (path / "client_sessions.json").write_text(
            json.dumps({"entries": sessions}, ensure_ascii=False), encoding="utf-8")
    return project


class PolicyTests(unittest.TestCase):
    def test_opt_in_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            off = cost_policy.load(project)
            self.assertFalse(cost_policy.is_active(off))
            on = cost_policy.load(project, workflow=OPT_IN)
            self.assertTrue(cost_policy.is_active(on))

    def test_codex_role_must_carry_a_selection_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            (project / ".agenthub_personal" / "cost_mode.json").write_text(json.dumps({
                "schema": "agenthub.cost_mode/1", "enabled": True,
                "roles": {"developer": {"client": "codex"}},
            }), encoding="utf-8")
            with self.assertRaises(cost_policy.PolicyError):
                cost_policy.load(project)

    def test_unknown_client_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            (project / ".agenthub_personal" / "cost_mode.json").write_text(json.dumps({
                "schema": "agenthub.cost_mode/1", "enabled": True,
                "roles": {"developer": {"client": "mystery-model"}},
            }), encoding="utf-8")
            with self.assertRaises(cost_policy.PolicyError):
                cost_policy.load(project)


class RoleTests(unittest.TestCase):
    def policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            return cost_policy.load(project, workflow=OPT_IN)

    def test_local_operation_costs_nothing(self):
        shape = roles.plan_shape({"kind": "test", "files_touched": 1},
                                 self.policy())
        self.assertEqual(shape["role"], "local_ops")
        self.assertEqual(shape["model_calls"], 0)
        self.assertEqual(shape["workers"], 0)

    def test_routine_fix_is_one_deepseek_worker_without_review(self):
        shape = roles.plan_shape({"kind": "fix", "files_touched": 2, "risk": "low"},
                                 self.policy())
        self.assertEqual(shape["role"], "fix")
        self.assertEqual(shape["client"], "deepseek")
        self.assertEqual(shape["workers"], 1)
        self.assertEqual(shape["model_calls"], 1)
        self.assertTrue(shape["plan_skipped"])
        self.assertTrue(shape["review_skipped"])
        self.assertFalse(shape["review_required"])

    def test_codex_is_not_selected_implicitly(self):
        shape = roles.plan_shape({"kind": "build", "modules": 4,
                                  "independent_tracks": 4, "risk": "high"},
                                 self.policy())
        self.assertEqual(shape["role"], "developer")
        self.assertEqual(shape["client"], "deepseek")
        self.assertEqual(shape["escalation_suggested"], "codex")
        self.assertTrue(shape["escalation_requires_user_choice"])

    def test_codex_selection_is_allowed_when_explicit(self):
        shape = roles.plan_shape({"kind": "ui", "explicit_codex": True},
                                 self.policy())
        self.assertEqual(shape["role"], "ui_polish")
        decision = roles.select(shape["role"], self.policy(), explicit=True)
        self.assertEqual(decision["decision"], "ALLOW")
        self.assertEqual(decision["client"], "codex")

    def test_codex_select_is_blocked_without_explicit_choice(self):
        decision = roles.select("hard_problem", self.policy(), explicit=False)
        self.assertEqual(decision["decision"], "BLOCKED")
        self.assertEqual(decision["code"], "COST_MODE_CODEX_REQUIRES_USER_SELECTION")

    def test_coordinator_is_external_and_zero_model(self):
        shape = roles.plan_shape({"kind": "requirements"}, self.policy())
        self.assertEqual(shape["role"], "coordinator")
        self.assertEqual(shape["model_calls"], 0)
        decision = roles.select("coordinator", self.policy())
        self.assertEqual(decision["decision"], "EXTERNAL_ONLY")
        self.assertFalse(decision["zero_model"] is False)


class LimitTests(unittest.TestCase):
    def _state(self, project, steps):
        personal = project / ".agenthub_personal"
        personal.mkdir(parents=True, exist_ok=True)
        (personal / "state.json").write_text(json.dumps({"steps": steps}),
                                             encoding="utf-8")

    def test_task_launch_limit_blocks_third_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            self._state(project, [
                {"step_id": "T1", "execution_mode": "CLI_ARTIFACT_WORKER",
                 "attempt": 1, "agent": "deepseek", "status": "FAILED"},
                {"step_id": "T1", "execution_mode": "CLI_ARTIFACT_WORKER",
                 "attempt": 2, "agent": "deepseek", "status": "COMPLETED"},
            ])
            verdict = limits.check(project, task_id="T1", client="deepseek",
                                   policy=cost_policy.load(project, workflow=OPT_IN))
            self.assertEqual(verdict["decision"], "BLOCKED")
            self.assertEqual(verdict["code"], "COST_MODE_TASK_LAUNCH_LIMIT")
            self.assertEqual(verdict["observed"]["task"], 2)

    def test_fresh_task_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            self._state(project, [])
            verdict = limits.check(project, task_id="T9", client="deepseek",
                                   policy=cost_policy.load(project, workflow=OPT_IN))
            self.assertEqual(verdict["decision"], "ALLOW")

    def test_same_launch_is_not_counted_once_per_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, sessions=[
                {"session_id": "S1", "client_id": "deepseek", "task_id": "T1",
                 "status": "COMPLETED"}])
            self._state(project, [
                {"step_id": "T1", "execution_mode": "CLI_ARTIFACT_WORKER",
                 "attempt": 1, "agent": "deepseek", "status": "COMPLETED"}])
            counts = limits.collect(project)
            self.assertEqual(counts["by_task"].get("T1"), 1)
            self.assertEqual(counts["raw_records"], 2)


class BucketTests(unittest.TestCase):
    def test_alias_maps_to_one_bucket(self):
        self.assertEqual(buckets.bucket_for("codex-deep"), "codex")
        self.assertEqual(buckets.bucket_for("CODEX"), "codex")
        self.assertEqual(buckets.bucket_for("deepseek"), "deepseek")

    def test_guard_blocks_when_both_spellings_spent(self):
        policy = {"buckets": {"aliases": {"codex-deep": "codex"}}}
        snapshot = {"buckets": [
            {"client": "codex", "limit": 2, "spent": 1},
            {"client": "codex-deep", "limit": 2, "spent": 1}]}
        guard = buckets.guard("codex-deep", snapshot=snapshot, policy=policy)
        self.assertEqual(guard["decision"], "BLOCKED")
        self.assertEqual(guard["code"], buckets.DUAL_SPENT)

    def test_inspect_reports_duplicate_rows_and_shared_session(self):
        policy = {"buckets": {"aliases": {"codex-deep": "codex"}}}
        snapshot = {"buckets": [
            {"client": "codex", "limit": 1, "spent": 0},
            {"client": "codex-deep", "limit": 1, "spent": 0}],
            "reservations": [
                {"session_id": "S1", "client": "codex", "state": "COMMITTED"},
                {"session_id": "S1", "client": "codex-deep", "state": "COMMITTED"}]}
        sessions = {"entries": [
            {"session_id": "S1", "client_id": "codex"},
            {"session_id": "S1", "client_id": "codex-deep"}]}
        audit = buckets.inspect(snapshot, policy, sessions)
        self.assertEqual(audit["status"], "DUPLICATE_FOUND")
        self.assertIn(buckets.DUPLICATE_ALIAS_ROW, audit["codes"])
        self.assertIn(buckets.SHARED_NATIVE_SESSION, audit["codes"])
        self.assertEqual(len(audit["session_identity_duplicates"]), 1)


class GatewayAliasTests(unittest.TestCase):
    def config(self):
        return {
            "project_allowlist": ["*"], "offline": False,
            "model_catalog": {
                "codex": ["client-default"], "codex-deep": ["client-default"],
                "deepseek": ["deepseek-flash"]},
            "budgets": {"codex": {"execute": 2}, "deepseek": {"execute": 1}},
            "approvals": [],
        }

    def request(self, client, model="client-default", attempt=1):
        return {"entrypoint": "worker", "project": "p", "client": client,
                "model": model, "role": "execute", "task_id": "T1",
                "attempt": attempt, "origin": "worker"}

    def test_offline_blocks_the_native_alias_too(self):
        cfg = dict(self.config(), offline=True)
        verdict = Gateway(cfg).decide(self.request("codex-deep"))
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.code, "OFFLINE_BLOCKS_ONLINE_MODEL")

    def test_alias_and_canonical_share_one_bucket(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "quota.sqlite3"
            state = QuotaState(db)
            gateway = Gateway(self.config(), state)
            first = gateway.decide(self.request("codex-deep"))
            self.assertTrue(first.allowed, first.code)
            self.assertIn("codex.execute", first.remaining)
            self.assertEqual(first.remaining["codex.execute"], 1)
            snap = state.snapshot()
            rows = [(b["client"], b["role"]) for b in snap["buckets"]]
            self.assertIn(("codex", "execute"), rows)
            self.assertNotIn(("codex-deep", "execute"), rows)
            state.close()

    def test_same_physical_launch_spelled_twice_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "quota.sqlite3"
            state = QuotaState(db)
            gateway = Gateway(self.config(), state)
            first = gateway.decide(self.request("codex-deep"))
            self.assertTrue(first.allowed, first.code)
            second = gateway.decide(self.request("codex"))
            self.assertFalse(second.allowed)
            self.assertEqual(second.code, "DUPLICATE_REQUEST")
            snap = state.snapshot()
            spent = [b["spent"] for b in snap["buckets"]
                     if b["client"] == "codex" and b["role"] == "execute"][0]
            self.assertLessEqual(spent, 1)
            state.close()


class MeterTests(unittest.TestCase):
    def _project_with_usage(self, tmp, usage):
        project = make_project(tmp)
        db = project / ".agenthub_personal" / "state" / "quota.sqlite3"
        db.parent.mkdir(parents=True, exist_ok=True)
        state = QuotaState(db)
        state.seed_budget("deepseek", "execute", 1, force=True)
        reservation = state.reserve(client="deepseek", role="execute",
                                    entrypoint="worker", project=str(project),
                                    operation_kind="model_call",
                                    request_key="k1", model="deepseek-flash")
        state.commit(reservation["reservation_id"], usage=usage)
        state.close()
        return project

    def test_absent_measurements_stay_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project_with_usage(tmp, None)
            result = meter.collect(project)
            row = [r for r in result["rows"] if r["client"] == "deepseek"][0]
            self.assertIsNone(row["token"]["value"])
            self.assertEqual(row["token"]["basis"], labels.UNKNOWN)
            self.assertEqual(row["bill"]["basis"], labels.NO_ACTUAL_BILL)
            self.assertIsNone(result["totals"]["bill"]["value"])

    def test_reported_tokens_and_verified_price_make_only_an_estimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project_with_usage(
                tmp, {"input_tokens": 100, "output_tokens": 50})
            pricing = {"verified_prices": {"deepseek": 1.0}, "currency": "CNY"}
            result = meter.collect(project, pricing=pricing)
            row = [r for r in result["rows"] if r["client"] == "deepseek"][0]
            self.assertEqual(row["token"]["value"], 150)
            self.assertEqual(row["token"]["basis"], labels.REPORTED)
            self.assertEqual(row["estimate"]["basis"], labels.ESTIMATED)
            self.assertAlmostEqual(row["estimate"]["value"], 0.15)
            self.assertIsNone(row["bill"]["value"])
            self.assertEqual(row["bill"]["basis"], labels.NO_ACTUAL_BILL)


class ContextTests(unittest.TestCase):
    def test_memory_slice_is_bounded_and_reports_omissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, with_memory=True)
            sliced = context.memory_slice(project, need="credentials", max_chars=600)
            self.assertTrue(sliced["available"])
            self.assertLessEqual(sliced["chars"], 600)
            self.assertEqual(sliced["basis"], labels.CHARS_PROXY)
            self.assertEqual(sliced["token_savings"], labels.UNKNOWN)
            self.assertTrue(any("constraints" in item for item in sliced["omitted"]))

    def test_large_tool_result_becomes_summary_cursor_and_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            raw = "\n".join("line %04d payload" % i for i in range(400))
            digest = context.tool_result_digest(raw, project=project, name="build")
            self.assertEqual(digest["mode"], "SUMMARY_CURSOR_HANDLE")
            self.assertLess(len(digest["inline_text"]), len(raw))
            self.assertTrue(Path(digest["handle"]).is_file())
            delta = context.tool_delta(raw, cursor=digest["cursor_out"])
            self.assertTrue(delta["text"])
            raw_back = context.fetch_raw(digest["handle"])
            self.assertTrue(raw_back["ok"])
            self.assertEqual(raw_back["chars"], len(raw))

    def test_small_tool_result_is_inlined_not_stored_as_bulk(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            digest = context.tool_result_digest("ok: 3 tests passed",
                                                project=project, name="test")
            self.assertEqual(digest["mode"], "INLINE_SMALL")
            self.assertEqual(digest["inline_text"], "ok: 3 tests passed")


class SessionTests(unittest.TestCase):
    def test_same_task_session_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, sessions=[
                {"session_id": "S2", "client_id": "deepseek", "task_id": "T-OTHER",
                 "status": "COMPLETED", "resumable": True},
                {"session_id": "S1", "client_id": "deepseek", "task_id": "T1",
                 "status": "ACTIVE", "resumable": True}])
            choice = session.choose(project, client="deepseek", task_id="T1",
                                    policy=cost_policy.load(project, workflow=OPT_IN))
            self.assertTrue(choice["reused"])
            self.assertEqual(choice["reason_code"], "SAME_TASK_REUSE")
            self.assertEqual(choice["session_id"], "S1")
            self.assertEqual(choice["token_savings"], labels.UNKNOWN)

    def test_uncertain_session_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, sessions=[
                {"session_id": "S3", "client_id": "codex-deep", "task_id": "T1",
                 "status": "UNCERTAIN", "requires_manual_reconcile": True}])
            choice = session.choose(project, client="codex", task_id="T1",
                                    policy=cost_policy.load(project, workflow=OPT_IN))
            self.assertFalse(choice["reused"])
            self.assertEqual(choice["reason_code"], "NO_VALID_SESSION")


class PlanIntegrationTests(unittest.TestCase):
    def test_plan_blocks_when_quota_is_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            db = project / ".agenthub_personal" / "state" / "quota.sqlite3"
            db.parent.mkdir(parents=True, exist_ok=True)
            state = QuotaState(db)
            state.seed_budget("deepseek", "execute", 0, force=True)
            state.close()
            verdict = integration.plan_task(project, {
                "task_id": "T1", "kind": "fix", "files_touched": 1, "risk": "low"},
                workflow=OPT_IN)
            self.assertEqual(verdict["decision"], "BLOCKED")
            codes = [b["code"] for b in verdict["blocks"]]
            self.assertIn("COST_MODE_QUOTA_EXHAUSTED", codes)

    def test_local_task_is_allowed_without_any_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            verdict = integration.plan_task(project, {
                "task_id": "T1", "kind": "test", "files_touched": 1},
                workflow=OPT_IN)
            self.assertEqual(verdict["decision"], "ALLOW")
            self.assertEqual(verdict["shape"]["model_calls"], 0)
            self.assertEqual(verdict["role"]["client"], "local")

    def test_planning_hook_keeps_opt_out_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            baseline = planning.classify({"task": {"kind": "build", "modules": 3}})
            self.assertEqual(baseline["route"], "parallel_dag")
            active = planning.classify({
                "task": {"kind": "build", "modules": 1, "files_touched": 1,
                         "risk": "low"}, "cost_mode": {"enabled": True}}, project)
            self.assertEqual(active["route"], "single_worker")
            self.assertEqual(active["model_calls"], 1)
            self.assertFalse(active["review_required"])

    def test_explicit_review_is_not_removed_by_cost_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            verdict = planning.classify({
                "task": {"kind": "build", "modules": 1, "files_touched": 1,
                         "risk": "low"},
                "review": {"required": True},
                "cost_mode": {"enabled": True}}, project)
            self.assertTrue(verdict["review_required"])

    def test_handoff_never_assumes_an_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            packet = integration.handoff_packet(project, task_id="T1", summary="done")
            self.assertEqual(packet["transport"], "EXTERNAL_READ_ONLY_NO_AUTO_API")
            path = integration.write_handoff(project, packet)
            self.assertTrue(Path(path).is_file())


class CompilePlanIntegrationTests(unittest.TestCase):
    def _workflow(self):
        return {
            "cost_mode": {"enabled": True},
            "goal": "fix one small parser defect",
            "task": {"task_id": "T1", "kind": "fix", "files_touched": 1,
                     "risk": "low", "modules": 1},
            "clients": [
                {"client": "local", "kind": "local", "billing": "none",
                 "vendor": "builtin", "roles": ["verify", "summarize", "deterministic"],
                 "capabilities": ["run", "file_write", "text", "review", "deterministic"],
                 "model": "local/deterministic", "cost_tier": "none"},
                {"client": "deepseek", "kind": "cli", "billing": "quota",
                 "vendor": "deepseek", "roles": ["implement", "execute"],
                 "capabilities": ["text", "file_write"],
                 "model": "deepseek-flash", "cost_tier": "low"},
            ],
            "verify": {"commands": [["python", "-m", "unittest", "tests"]]},
        }

    def test_codex_is_blocked_unless_the_task_asks_for_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            workflow = self._workflow()
            workflow["clients"] = [dict(workflow["clients"][0], client="codex",
                                       model="client-default", kind="cli",
                                       billing="billable", vendor="openai",
                                       roles=["implement", "execute"])]
            (project / ".agenthub_personal" / "worker_policy.json").write_text(
                json.dumps({"schema": "agenthub.external-workers.config/1",
                            "projects": {"proj": {"codex": {"enabled": True}}}},
                           ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(planning.PlanBlocked) as caught:
                planning.compile_plan(project, workflow)
            self.assertIn("NO_DECLARED_CLIENT", str(caught.exception))

    def test_local_task_compiles_with_zero_model_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            workflow = self._workflow()
            workflow["task"] = {"task_id": "T1", "kind": "test",
                                "files_touched": 1, "risk": "low",
                                "modules": 1}
            plan = planning.compile_plan(project, workflow)
            self.assertEqual(plan["route"], "local")
            self.assertEqual(plan["model_calls"], 0)


class PanelAndBenchmarkTests(unittest.TestCase):
    def test_panel_writes_three_views_with_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            written = panel.write(project, policy=cost_policy.load(project, workflow=OPT_IN))
            self.assertEqual(len(written["files"]), 3)
            self.assertTrue(Path(written["files"][2]).is_file())
            text = Path(written["files"][1]).read_text(encoding="utf-8")
            self.assertIn("UNKNOWN", text)
            self.assertIn("launch", text)

    def test_benchmark_makes_no_requests_and_claims_no_percentage(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            out = Path(tmp) / "bench"
            result = cost_benchmark.run(ROOT, policy=cost_policy.load(
                project, workflow=OPT_IN), out_dir=out)
            self.assertFalse(result["limits"]["sends_model_requests"])
            self.assertEqual(result["claims"]["fixed_saving_percentage"],
                             "NOT_CLAIMED")
            self.assertEqual(result["headline"]["money"], labels.UNKNOWN)
            self.assertTrue((out / "BENCHMARK.json").is_file())
            self.assertTrue((out / "BENCHMARK.md").is_file())


if __name__ == "__main__":
    unittest.main()

