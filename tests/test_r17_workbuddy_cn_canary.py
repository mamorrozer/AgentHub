# -*- coding: utf-8 -*-
"""Targeted tests for WorkBuddy CN Canary A/B preflight gate and runner (R17-A10)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_SRC = ROOT / "adapters" / "client_integration" / "src"
CLIENT_TESTS = ROOT / "adapters" / "client_integration" / "tests"
for p in (str(ROOT), str(CLIENT_SRC), str(CLIENT_TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from client_integration import bootstrap  # noqa: E402, F401
from test_client_integration import FixtureBroker  # noqa: E402
from client_integration.pipeline import ARTIFACT_SCHEMA  # noqa: E402
from agenthub_workers.adapters.workbuddy_cn_canary import (  # noqa: E402
    CANARY_A_KIND,
    CANARY_B_KIND,
    check_canary_preflight,
    provision_canary_sandbox,
    run_workbuddy_cn_canary,
)
from agenthub_workers import host_trust  # noqa: E402
from agenthub_workers.owner_lease import canonical_provider  # noqa: E402
from agenthub_workers.storage import sha256_file  # noqa: E402
from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402


FAKE_CANARY_CLI = '''\
import json, pathlib, sys
mode = sys.argv[1]
work = pathlib.Path.cwd()
if mode == "canary_a_ok":
    import os
    assert os.environ.get("NO_COLOR") == os.environ.get("CODEBUDDY_DISABLE_AUTOUPDATE") == "1"
    if os.name == "nt":
        assert all(os.environ.get(k) for k in ("USERPROFILE", "APPDATA", "LOCALAPPDATA"))
    payload = {"answer": 42, "model_note": "hy4flash-canary-a"}
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-ca-1", "model": "hy4flash", "tools": []},
        {"type": "assistant", "message": {"model": "hy4flash", "content": [{"type": "text", "text": json.dumps(payload, separators=(",", ":"))}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "usage": {"input_tokens": 11, "output_tokens": 7}},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
elif mode == "canary_a_mismatch":
    payload = {"answer": 42, "model_note": "wrong-model"}
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-ca-m", "model": "other-model", "tools": []},
        {"type": "assistant", "message": {"model": "other-model", "content": [{"type": "text", "text": json.dumps(payload, separators=(",", ":"))}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "usage": {"input_tokens": 11, "output_tokens": 7}},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
elif mode == "canary_b_ok":
    out = work / "outputs"
    out.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": %r,
        "task_id": "T-WB-CN-CANARY-B",
        "run_id": "R-WB-CN-CANARY-B",
        "attempt_id": "T-WB-CN-CANARY-B-a1",
        "status": "OK",
        "result": {"answer": 42, "note": "deepseek-v4.1-flash isolated edit"},
    }
    (out / "artifact.json").write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-cb-1", "model": "deepseek-v4.1-flash", "tools": ["Read", "Edit", "Write"]},
        {"type": "assistant", "message": {"model": "deepseek-v4.1-flash", "content": [{"type": "text", "text": json.dumps(doc, separators=(",", ":"))}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "usage": {"input_tokens": 20, "output_tokens": 14}},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
''' % ARTIFACT_SCHEMA


class WorkBuddyCnCanaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-canary-test-")
        self.base = Path(self.tmp.name)
        self.bridge = FixtureBroker(root=self.base / "bridge", state_root=self.base / "state")
        self.script = self.base / "fake_canary_cli.py"
        self.script.write_text(FAKE_CANARY_CLI, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_provider_alias_normalization(self):
        self.assertEqual(canonical_provider("workbuddy-cn"), "workbuddy-cn")
        self.assertEqual(canonical_provider("workbuddy-headless"), "workbuddy-cn")
        self.assertEqual(canonical_provider("workbuddy-cn-headless-adapter"), "workbuddy-cn")

    def test_preflight_fails_closed_without_owner_authorization_or_budget(self):
        empty_data = self.base / "empty_data"
        empty_data.mkdir()
        preflight = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            project_root=ROOT,
            data_root=empty_data,
            owner_approved=False,
        )
        self.assertFalse(preflight["ready_to_launch"])
        self.assertIn("HOST_TRUST_NOT_PROVISIONED", preflight["blockers"])
        self.assertIn("OWNER_LEASE_OR_TRUST_ROOT_MISSING", preflight["blockers"])
        self.assertIn("QUOTA_POLICY_EXECUTE_BUDGET_ZERO", preflight["blockers"])
        self.assertIn("QUOTA_POLICY_MODEL_UNDECLARED", preflight["blockers"])
        self.assertIn("PERSONAL_LOCAL_ADAPTER_NOT_ALLOWED", preflight["blockers"])
        self.assertIn("OWNER_EXPLICIT_APPROVAL_REQUIRED", preflight["blockers"])
        self.assertFalse(preflight["cost_and_safety"]["zero_cost_assumed"])
        self.assertFalse(preflight["cost_and_safety"]["paid_fallback"])

        # Attempting real run without approval must refuse without launching.
        rec = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            data_root=empty_data,
            owner_approved=False,
            dry_run=False,
            test_only=False,
        )
        self.assertFalse(rec["executed"])
        self.assertFalse(rec["passed"])
        self.assertEqual(rec["status"], "APPROVAL_REQUIRED")

    def test_canary_a_model_only_and_canary_b_agent_runtime_separate_acceptance(self):
        # Canary B must refuse before Canary A passes.
        blocked_b = run_workbuddy_cn_canary(
            canary_kind=CANARY_B_KIND,
            model="deepseek-v4.1-flash",
            broker=self.bridge,
            state_root=self.base / "st-b-blocked",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(self.script), "canary_b_ok"],
            },
            dry_run=False,
            test_only=True,
            canary_a_record=None,
        )
        self.assertFalse(blocked_b["executed"])
        self.assertEqual(blocked_b["status"], "BLOCKED")
        self.assertIn("CANARY_A_PREREQUISITE_NOT_PASSED", blocked_b["blockers"])

        # Run Canary A (Model-only, hy4flash).
        ev_a = self.base / "canary_a_record.json"
        rec_a = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            broker=self.bridge,
            state_root=self.base / "st-a",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(self.script), "canary_a_ok"],
            },
            dry_run=False,
            test_only=True,
            evidence_path=ev_a,
        )
        self.assertTrue(rec_a["executed"])
        self.assertTrue(rec_a["passed"], rec_a)
        self.assertEqual(rec_a["acceptance_scope"], "MODEL_ONLY_NOT_AGENT_RUNTIME")
        self.assertEqual(rec_a["execution_form"], "model_only")
        self.assertEqual(rec_a["verification"]["task_status"], "RESULT_READY")
        self.assertFalse(rec_a["zero_cost_assumed"])
        self.assertTrue(ev_a.is_file())

        # Run Canary B (Agent Runtime, deepseek-v4.1-flash) after Canary A passes.
        ev_b = self.base / "canary_b_record.json"
        rec_b = run_workbuddy_cn_canary(
            canary_kind=CANARY_B_KIND,
            model="deepseek-v4.1-flash",
            broker=self.bridge,
            state_root=self.base / "st-b",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(self.script), "canary_b_ok"],
            },
            dry_run=False,
            test_only=True,
            canary_a_record=rec_a,
            evidence_path=ev_b,
        )
        self.assertTrue(rec_b["executed"])
        self.assertTrue(rec_b["passed"], rec_b)
        self.assertEqual(rec_b["acceptance_scope"], "AGENT_RUNTIME_FILE_EDIT")
        self.assertEqual(rec_b["execution_form"], "agent_runtime")
        self.assertEqual(rec_b["run_summary"]["collect_status"], "RESULT_READY")
        self.assertTrue(ev_b.is_file())

    def test_canary_a_model_mismatch_is_rejected(self):
        rec = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            broker=self.bridge,
            state_root=self.base / "st-a-mis",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(self.script), "canary_a_mismatch"],
            },
            dry_run=False,
            test_only=True,
        )
        self.assertTrue(rec["executed"])
        self.assertFalse(rec["passed"])
        self.assertEqual(rec["status"], "REJECTED")
        self.assertEqual(rec["verification"]["reason_code"], "MODEL_MISMATCH")

    def test_provision_canary_sandbox_signed_auth_and_one_time_revocation(self):
        canary_data = self.base / "canary_data_root"
        canary_work = self.base / "canary_work_dir"
        prov = provision_canary_sandbox(
            data_root=canary_data,
            work_dir=canary_work,
            model="hy4flash",
            canary_kind=CANARY_A_KIND,
        )
        self.assertTrue(prov["host_trust"]["ok"])
        self.assertEqual(prov["host_trust"]["allowed_providers"], ["workbuddy-cn"])
        self.assertEqual(prov["trust_root"]["auto_allow_models"], ["hy4flash"])
        self.assertEqual(prov["trust_root"]["daily_auto_limit"], 1)

        # Preflight passes for scoped work_dir + hy4flash + explicit approval.
        pf_ok = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            project_root=canary_work,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            approval_ref="R17-A10-R3-UNIT",
        )
        self.assertTrue(pf_ok["ready_to_launch"], pf_ok)
        self.assertEqual(pf_ok["blockers"], [])
        self.assertEqual(pf_ok["cost_and_safety"]["max_launches"], 1)
        self.assertEqual(pf_ok["cost_and_safety"]["max_turns"], 1)
        self.assertIsNotNone(pf_ok["checks"]["authoritative_facts"]["lease_id"])
        self.assertIsNotNone(pf_ok["checks"]["authoritative_facts"]["trust_root_id"])

        # Out-of-scope model or directory must still fail closed.
        pf_wrong_model = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="deepseek-v4.1-flash",
            project_root=canary_work,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
        )
        self.assertFalse(pf_wrong_model["ready_to_launch"])
        self.assertIn("QUOTA_POLICY_MODEL_UNDECLARED", pf_wrong_model["blockers"])

        other_dir = self.base / "outside_dir"
        other_dir.mkdir()
        pf_wrong_dir = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            project_root=other_dir,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
        )
        self.assertFalse(pf_wrong_dir["ready_to_launch"])
        self.assertIn("OWNER_LEASE_OR_TRUST_ROOT_MISSING", pf_wrong_dir["blockers"])

        outside = self.base / "outside-policy.json"
        outside.write_bytes(Path(prov["quota_policy_path"]).read_bytes())
        shared = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=canary_work,
            data_root=canary_data, quota_policy_path=outside,
            personal_local_policy_path=prov["personal_local_policy_path"], owner_approved=True,
        )
        self.assertIn("CANARY_SCOPED_EXECUTE_POLICY_REQUIRED", shared["blockers"])

        # Real-mode one-time execution via Task27HostBrokerBridge with signed Host Trust.
        trust_ctx = host_trust.verify_host_trust(canary_data, provider="workbuddy-cn")
        real_bridge = Task27HostBrokerBridge(
            root=canary_work / "broker",
            state_root=canary_work / "broker_state",
            trust_context=trust_ctx,
        )
        rec = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            broker=real_bridge,
            state_root=canary_work / "adapter_state",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(self.script), "canary_a_ok"],
            },
            project_root=canary_work,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            approval_ref="R17-A10-R3-UNIT",
            dry_run=False,
            test_only=False,
        )
        self.assertTrue(rec["executed"], rec)
        self.assertTrue(rec["passed"], rec)
        self.assertTrue(rec["one_time_revoked"])
        self.assertEqual(rec["verification"]["num_turns"], 1)
        self.assertIsNone(rec["verification"]["actual_model_requests"])
        self.assertEqual(rec["verification"]["process_observation"]["exit_code"], 0)

        # Second attempt in the same sandbox must be blocked on all one-time gates.
        pf_after = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            project_root=canary_work,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
        )
        self.assertFalse(pf_after["ready_to_launch"])
        self.assertIn("DAILY_AUTO_BUDGET_EXHAUSTED", pf_after["blockers"])
        self.assertIn("QUOTA_POLICY_EXECUTE_BUDGET_ZERO", pf_after["blockers"])
        self.assertFalse(pf_after["checks"]["owner_lease_active"])

    def test_unsigned_trust_root_is_rejected(self):
        canary_data = self.base / "unsigned_data"
        canary_work = self.base / "unsigned_work"
        prov = provision_canary_sandbox(
            data_root=canary_data,
            work_dir=canary_work,
            model="hy4flash",
            canary_kind=CANARY_A_KIND,
        )
        # Tamper with trust_roots.json signature and revoke lease.
        from agenthub_workers import owner_lease
        owner_lease.revoke_lease(canary_work, data_root=canary_data)
        tr_path = canary_data / "config" / "trust_roots.json"
        doc = json.loads(tr_path.read_text(encoding="utf-8"))
        doc["roots"][0]["signature_b64url"] = "tampered-invalid-signature"
        tr_path.write_text(json.dumps(doc), encoding="utf-8")

        pf = check_canary_preflight(
            canary_kind=CANARY_A_KIND,
            model="hy4flash",
            project_root=canary_work,
            data_root=canary_data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
        )
        self.assertFalse(pf["ready_to_launch"])
        self.assertIn("OWNER_LEASE_OR_TRUST_ROOT_MISSING", pf["blockers"])


if __name__ == "__main__":
    unittest.main()
