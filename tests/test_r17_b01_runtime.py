"""Offline A01 -> A02 -> L01 -> broker/CLI -> verified artifact."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from agenthub_orchestration import (ContractValidationError, HostAttempt, SharedControlPlane,
                                    TaskCenterCollectionAdapter, WorkerExecutor, validate_result_contract)
from tests.test_r17_b01_resources import sample_bindings
from tests.test_r17_orchestration_core import _sample_task


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        from tests import test_v05_provider_integration as fixtures
        from l01 import bridge
        self.bridge = bridge
        f = fixtures.ProviderIntegrationTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        self.project = f.project
        self.task = _sample_task(operation="start")
        self.task["payload"]["expected_artifacts"] = ["out.txt"]
        self.grant = HostAttempt(self.task, "codex/gpt-6.1-sol")
        self.record = {"task_id": "TASK-001", "state": "APPROVED"}
        self.plane = SharedControlPlane(task_center=TaskCenterCollectionAdapter({"tasks": [self.record]}))
        self.runtime = WorkerExecutor(self.project, lookup=lambda _: self.grant,
                                      bindings=lambda: sample_bindings("codex", "gpt-6.1-sol"),
                                      control_plane=self.plane)
        for name in ("codex", "codex-deep"):
            f._allow_project_and_budget(name, limit=2)
        f._write_worker_profile("codex", {
            "enabled": True, "test_only": True, "preflight_approved": True,
            "executable": f.py_exe, "executable_sha256": f.py_sha, "argv_prefix": [str(f.stub_py)],
            "model": "gpt-6.1-sol", "reasoning_effort": "low", "auth_mode": "chatgpt_oauth",
            "subscription_status": "available", "login_verified": True, "timeout_seconds": 15})
        self.enterContext(f._auth_ok_patch())
        self.enterContext(patch.dict(os.environ, {"AH_TEST_PROVIDER": "codex",
                                                 "AH_TEST_REPORT_MODEL": "gpt-6.1-sol"}))
        self.enterContext(patch("agenthub_workers.provider_config.get_provider_override", return_value={}))

    def run_one(self):
        return self.runtime.execute("TASK-001", caller_id="leader-main", layer=self.task["layer"])

    def test_concurrent_start_one_authorization_one_launch(self):
        from personal import authorization, quota
        from l01 import history
        # The idle SQLite keeper must be closed by its creating thread.
        quota.gateway(self.project)
        with patch.object(authorization, "authorize", wraps=authorization.authorize) as auth, \
                ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.run_one(), range(2)))
        self.assertCountEqual([r["status"] for r in results], ["RESULT_READY", "REJECTED"], results)
        auth.assert_called_once()
        result = next(r for r in results if r["status"] == "RESULT_READY")
        validate_result_contract(result)
        self.assertTrue(result["test_only"])
        self.assertEqual(result["data"]["reported_usage"]["input_tokens"], 200)
        self.assertEqual(result["usage"]["state"], "UNKNOWN")
        self.assertFalse(result["verification"]["execution_verified"])
        self.assertEqual(result["evidence"][0]["path"], "out.txt")
        self.assertEqual((self.project / "out.txt").read_text(), "codex-synthetic-output\n")
        self.assertEqual(len(history.read_history(self.project, "TASK-001")), 1)
        self.assertEqual(self.run_one()["reason_code"], "NO_SAFE_REPLAY")

    def test_full_synthetic_epoch_and_cross_layer_duplicate(self):
        self.grant = HostAttempt(self.task, self.grant.service_id, "epoch1")
        self.task["layer"] = "FULL_GOVERNANCE"
        self.task["authority"]["approval_epoch"] = "stale"
        self.assertEqual(self.run_one()["reason_code"], "APPROVAL_EPOCH_REQUIRED")
        self.task["authority"]["approval_epoch"] = "epoch1"
        self.record["state"] = "RECEIVED"
        self.assertEqual(self.run_one()["status"], "BLOCKED")
        self.record["state"] = "APPROVED"
        result = self.run_one()
        self.assertEqual(result["status"], "RESULT_READY", result)
        self.task["layer"] = "LIGHTWEIGHT_INVOKE"
        self.assertEqual(self.run_one()["reason_code"], "NO_SAFE_REPLAY")

    def test_host_lookup_and_identity_required(self):
        with self.assertRaises(ContractValidationError):
            self.runtime.execute("TASK-001", caller_id="someone-else")
        self.grant = None
        with self.assertRaises(ContractValidationError):
            self.run_one()

    def test_authority_claims_do_not_override_policy(self):
        with patch("personal.authorization.authorize", return_value={"allowed": False}), \
                patch.object(self.bridge, "_adapter") as adapter:
            self.assertEqual(self.run_one()["status"], "BLOCKED")
            adapter.assert_not_called()

    def test_unsafe_input_or_unbound_service_never_launches(self):
        with patch.object(self.bridge, "execute_step") as launch:
            self.task["payload"]["inputs"] = ["../outside"]
            self.assertEqual(self.run_one()["status"], "BLOCKED")
            self.task["target"]["service_id"] = "other"
            self.assertEqual(self.run_one()["reason_code"], "RESOURCE_NOT_READY")
            self.record["state"] = "UNCERTAIN"
            self.assertEqual(self.run_one()["status"], "UNCERTAIN")
            launch.assert_not_called()

    def test_lost_start_ack_keeps_reservation_uncertain(self):
        from personal import quota
        with patch("agenthub_codex.adapter.CodexDeepAdapter.start", side_effect=TimeoutError) as start, \
                patch.object(quota, "uncertain", wraps=quota.uncertain) as uncertain:
            first = self.run_one()
            self.assertEqual(first["status"], "UNCERTAIN", first)
            self.assertTrue(first["reconcile_required"])
            self.assertEqual(self.run_one()["status"], "UNCERTAIN")
            self.task["identity"].update(run_id="new", attempt_id="new")
            self.assertEqual(self.run_one()["reason_code"], "UNCERTAIN_REPLAY_FORBIDDEN")
            start.assert_called_once()
            uncertain.assert_called_once()

    def test_malformed_receipt_is_uncertain(self):
        with patch.object(self.bridge, "execute_step", return_value={"status": "RESULT_READY"}):
            result = self.run_one()
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertIsNone(result["usage"]["total_tokens"])


    def test_owner_dispatch_does_not_refund_unknown_usage(self):
        from contextlib import nullcontext
        from agenthub_orchestration import dispatch
        from agenthub_workers import trust_policy
        request = dict(self.task["identity"], project=str(self.project), model="gpt-6.1-sol",
                       operation_kind="coding", inputs=[], expected_artifacts=["out.txt"])
        with patch.object(trust_policy, "daily_admission", return_value=nullcontext({})) as debit, \
                patch.object(trust_policy, "refund_daily_debit") as refund, \
                patch.object(self.bridge, "execute_step", return_value={
                    "status": "UNCERTAIN", "reason_code": "POLL_FAILED", "usage": None}):
            self.assertEqual(dispatch.execute_owner_step(request)["status"], "UNCERTAIN")
            debit.assert_called_once()
            refund.assert_not_called()

    def test_unknown_review_cannot_trigger_auto_repair(self):
        from types import SimpleNamespace
        from agenthub_workers import provider_cli as cli, model_routing
        args = SimpleNamespace(project=self.project, timeout=15, prompt="test",
                               review_model="review", expected_artifact=["out.txt"],
                               auto_repair=True)
        route = {"blocked": False, "provider": "codex", "client_key": "codex",
                 "model": "review", "model_router": {}}
        with patch.object(model_routing, "resolve_provider_and_model", return_value=route), \
                patch.object(cli, "_check_run_prerequisites", return_value=(True, {"allowed_models": ["review"]})), \
                patch.object(cli, "_resolve_cli_inputs", return_value=([], None)), \
                patch.object(cli, "_resolve_prompt_text", return_value="test"), \
                patch.object(cli, "_ensure_project_authorized_and_leased"), \
                patch.object(cli, "_execute_single_run", side_effect=[
                    {"status": "RESULT_READY"}, {"status": "UNCERTAIN"}]) as send:
            receipt = cli.cmd_workflow_run(args)
        self.assertEqual(receipt["status"], "UNCERTAIN")
        self.assertEqual(receipt["failed_stage"], "independent_review")
        self.assertFalse(receipt["replay_allowed"])
        self.assertEqual(send.call_count, 2)

    def test_router_without_host_cannot_launch(self):
        from agenthub_orchestration import OrchestrationRouter
        router = OrchestrationRouter(self.plane)
        self.assertEqual(router.evaluate(self.task)["status"], "PREPARED")
        with self.assertRaisesRegex(ContractValidationError, "PERMISSION_DENIED"):
            router.execute("TASK-001", caller_id="leader-main")
        self.plane.executor = self.runtime
        self.record["state"] = "UNCERTAIN"
        result = router.execute("TASK-001", caller_id="leader-main", layer="LIGHTWEIGHT_INVOKE")
        self.assertEqual(result["status"], "UNCERTAIN")

    def test_owner_route_uses_preflight_and_single_daily_admission(self):
        from tests import test_r17_resource_binding as fixtures
        from agenthub_model_router.resource_binding import build_bindings
        from agenthub_workers import provider_cli, trust_policy
        self.task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
        # R17-C03：真实 owner 路径必须绑定非空审批纪元（F8 双 None 绕过已封堵）。
        self.task["authority"]["approval_epoch"] = "epoch-owner-preflight"
        # R17-E04：真实 owner 路径必须携带服务端 Authority Snapshot；本用例
        # 只验证 preflight/daily 的调用顺序，快照验签由 E04 专项用例覆盖。
        snapshot = {
            "schema": "agenthub.authority-snapshot/1",
            "permission_state": "VERIFIED",
            "approval_epoch": self.task["authority"]["approval_epoch"],
        }
        self.grant = HostAttempt(self.task, self.grant.service_id,
                                 self.task["authority"]["approval_epoch"],
                                 authority_snapshot=snapshot)
        clients = fixtures._verified_clients()
        clients["clients"]["codex"].update(real_mode=True, real_preflight_approved=True,
                                          real_status="VERIFIED_REAL_REQUEST")
        policy = fixtures._verified_quota_policy()
        policy["budgets"]["codex"]["execute"] = 1
        matrix = fixtures._registry_matrix()
        next(r for r in matrix["clients"] if r["client_id"] == "codex")["availability"] = "AVAILABLE"
        service = fixtures._verified_service(client_id="codex", channel_id="codex",
                                             execution_agent="codex", model_id="gpt-6.1-sol")
        self.runtime.bindings = lambda: build_bindings(
            catalog=[service], registry=matrix, clients=clients, quota_policy=policy, now=fixtures.NOW,
            policy={"selection": {"explicit_only_clients": ["workbuddy"]}})
        with patch.object(provider_cli, "inspect_project_authorization",
                          side_effect=[{"authorized": False}, {"authorized": True}]) as preflight, \
                patch.object(trust_policy, "daily_admission",
                             side_effect=trust_policy.DailyAdmissionDenied("LIMIT")) as daily, \
                patch("agenthub_orchestration.runtime.verify_authority_snapshot",
                      return_value=snapshot), \
                patch.object(self.bridge, "execute_step") as send:
            self.assertEqual(self.run_one()["status"], "BLOCKED")
            daily.assert_not_called()
            result = self.run_one()
            self.assertEqual(result["status"], "BLOCKED", result)
            self.assertEqual(result["data"].get("worker_code"), "LIMIT", result)
            self.assertEqual(preflight.call_count, 2)
            daily.assert_called_once()
            send.assert_not_called()

    def test_lightweight_does_not_drop_host_epoch_or_use_other_budget(self):
        self.grant = HostAttempt(self.task, self.grant.service_id, "current")
        with patch.object(self.bridge, "execute_step") as send:
            self.assertEqual(self.run_one()["reason_code"], "APPROVAL_EPOCH_REQUIRED")
            self.task["authority"]["approval_epoch"] = "current"
            self.task["budget"]["unit"] = "tokens"
            self.assertEqual(self.run_one()["status"], "BLOCKED")
            send.assert_not_called()

    def test_duplicate_in_reserve_to_send_gap_does_not_touch_owner(self):
        from l01.authority import AuthorityGate
        prior = {"allowed": True, "idempotent": True, "send_permitted": True}
        with patch.object(AuthorityGate, "reserve", return_value=prior), \
                patch.object(AuthorityGate, "settle") as settle, \
                patch.object(self.bridge, "_adapter") as adapter:
            result = self.run_one()
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["data"]["worker_code"], "DUPLICATE_SEND_REFUSED")
            adapter.assert_not_called()
            settle.assert_not_called()
