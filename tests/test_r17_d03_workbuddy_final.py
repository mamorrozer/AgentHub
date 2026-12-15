# -*- coding: utf-8 -*-
"""R17-D03 suite: merged WorkBuddy CN dual-channel + one-time authorization.

Every case here is SYNTHETIC: the CLI is a mock script, the HTTP endpoint is a
loopback fixture, and no real WorkBuddy CN request, Canary A/B run or account
change is performed.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_SRC = ROOT / "adapters" / "client_integration" / "src"
CLIENT_TESTS = ROOT / "adapters" / "client_integration" / "tests"
for path in (str(ROOT), str(CLIENT_SRC), str(CLIENT_TESTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from agenthub_workers import canary_gate, cost_boundary, host_trust  # noqa: E402
from agenthub_workers.adapters.workbuddy_cn_canary import (  # noqa: E402
    CANARY_A_KIND,
    CANARY_B_KIND,
    check_canary_preflight,
    provision_canary_sandbox,
    run_workbuddy_cn_canary,
)
from agenthub_workers.adapters.workbuddy_dual_channel import (  # noqa: E402
    build_next_real_acceptance_plan,
)
from agenthub_workers.adapters.workbuddy_http import WorkBuddyHttpModelAdapter  # noqa: E402
from agenthub_workers.storage import sha256_file  # noqa: E402
from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402
from client_integration.pipeline import make_task  # noqa: E402

FAKE_A_OK = '''\
import json
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-d03-1","model":"hy4flash","tools":[]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''

BASE_CAP = {
    "verified": True,
    "kind": "requests",
    "value": 1,
    "evidence_ref": "contract://workbuddy-cn/rate-limit/1-req-hard-cap",
}


def _tmp(testcase):
    path = Path(tempfile.mkdtemp(prefix="r17-d03-"))
    testcase.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


class CostBoundaryApprovalTests(unittest.TestCase):
    def test_caller_booleans_are_never_proof(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        decision = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={
                "server_side_cap_verified": True,
                "owner_accepted_unbounded_risk": True,
                "approval_ref": "self-declared",
            },
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertFalse(decision["ok"])
        self.assertEqual(decision["code"], "COST_BOUNDARY_APPROVAL_REQUIRED")
        self.assertEqual(decision["mode"], cost_boundary.MODE_UNKNOWN)

    def test_approval_requires_host_trust(self):
        base = _tmp(self)
        with self.assertRaises(cost_boundary.CostBoundaryError) as raised:
            cost_boundary.write_cost_boundary_approval(
                data_root=base / "bare",
                channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
                client_id="workbuddy-cn",
                approved_by="owner",
                server_side_cap=BASE_CAP,
            )
        self.assertIn("HOST_TRUST", str(raised.exception))

    def test_approval_must_authorise_something(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        with self.assertRaises(cost_boundary.CostBoundaryError) as raised:
            cost_boundary.write_cost_boundary_approval(
                data_root=data,
                channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
                client_id="workbuddy-cn",
                approved_by="owner",
            )
        self.assertEqual(raised.exception.code, "COST_BOUNDARY_APPROVAL_EMPTY")

    def test_signed_server_side_cap_verifies_and_binds_channel_model(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            model="hy4flash",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
            max_requests=1,
            max_cost_usd=0.05,
        )
        approval_id = written["approval_id"]
        self.assertTrue(approval_id.startswith("cbappr-"))

        ok = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": approval_id},
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["mode"], cost_boundary.MODE_VERIFIED_SERVER_CAP)
        self.assertIs(ok["server_side_cap_verified"], True)
        self.assertEqual(ok["max_requests"], 1)
        self.assertEqual(ok["provider_metering"], "UNKNOWN")
        self.assertIs(ok["zero_cost_assumed"], False)

        # Same approval on the other channel is refused.
        wrong_channel = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_MODEL_ONLY_HTTP,
            claim={"approval_id": approval_id},
            client_id="workbuddy-cn-http",
            model="hy4flash",
        )
        self.assertFalse(wrong_channel["ok"])
        self.assertEqual(wrong_channel["code"], "COST_BOUNDARY_CHANNEL_MISMATCH")

        # A different model pin is refused.
        wrong_model = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": approval_id},
            client_id="workbuddy-cn",
            model="deepseek-v4.1-flash",
        )
        self.assertFalse(wrong_model["ok"])
        self.assertEqual(wrong_model["code"], "COST_BOUNDARY_MODEL_MISMATCH")

        # Claiming a cap that the record does not carry fails closed.
        escalation = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": approval_id, "max_cost_usd": 999.0},
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertFalse(escalation["ok"])
        self.assertEqual(escalation["code"], "COST_BOUNDARY_CLAIM_MISMATCH")
        self.assertIn("max_cost_usd", escalation["claims_rejected"])

    def test_waiver_approval_is_a_waiver_not_a_cap(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            approved_by="owner:violet-7",
            owner_accepted_unbounded_risk=True,
            note="accepted unknown upstream cost for one bounded run",
        )
        decision = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": written["approval_id"]},
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertTrue(decision["ok"], decision)
        self.assertEqual(decision["mode"], cost_boundary.MODE_OWNER_RISK_WAIVER)
        # A waiver never turns into a verified server-side cap.
        self.assertIs(decision["server_side_cap_verified"], False)
        claim_cap = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": written["approval_id"], "server_side_cap_verified": True},
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertFalse(claim_cap["ok"])
        self.assertEqual(claim_cap["code"], "COST_BOUNDARY_CLAIM_MISMATCH")

    def test_tampered_and_expired_and_foreign_root_approvals_fail(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        path = Path(written["path"])
        original = path.read_text(encoding="utf-8")

        document = json.loads(original)
        document["server_side_cap"]["value"] = 1_000_000
        path.write_text(json.dumps(document), encoding="utf-8")
        tampered = cost_boundary.verify_cost_boundary_approval(
            data_root=data, approval_id=written["approval_id"],
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI)
        self.assertFalse(tampered["ok"])
        self.assertEqual(tampered["code"], "COST_BOUNDARY_SIGNATURE_INVALID")
        path.write_text(original, encoding="utf-8")

        expired = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
            expires_in_hours=-1,
        )
        stale = cost_boundary.resolve_cost_boundary(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            claim={"approval_id": expired["approval_id"]},
            client_id="workbuddy-cn",
            model="hy4flash",
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "COST_BOUNDARY_UNKNOWN")
        self.assertEqual(stale["upstream_code"], "COST_BOUNDARY_APPROVAL_EXPIRED")

        # Copying the signed approval into a second, independently provisioned
        # data root must not carry the authorization across trust domains.
        other = base / "other_data"
        provision_canary_sandbox(data_root=other, work_dir=base / "other_work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        target_dir = cost_boundary.approval_dir(other)
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target_dir / (written["approval_id"] + ".json"))
        foreign = cost_boundary.verify_cost_boundary_approval(
            data_root=other, approval_id=written["approval_id"],
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI)
        self.assertFalse(foreign["ok"])
        self.assertIn(foreign["code"], {
            "COST_BOUNDARY_HOST_MISMATCH",
            "COST_BOUNDARY_AUTHORITY_MISMATCH",
            "COST_BOUNDARY_DATA_ROOT_MISMATCH",
            "COST_BOUNDARY_SIGNATURE_INVALID",
        })

    def test_approval_dir_is_inside_the_explicit_data_root(self):
        base = _tmp(self)
        data = base / "data"
        provision_canary_sandbox(data_root=data, work_dir=base / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        self.assertEqual(Path(written["path"]).parent,
                         cost_boundary.approval_dir(data))
        with self.assertRaises(cost_boundary.CostBoundaryError):
            cost_boundary.approval_dir(None)  # type: ignore[arg-type]


class PreflightCostBoundaryTests(unittest.TestCase):
    def _prov(self, base, model="hy4flash", kind=CANARY_A_KIND, work_name="work"):
        return provision_canary_sandbox(
            data_root=base / "data", work_dir=base / work_name,
            model=model, canary_kind=kind,
        )

    def test_preflight_uses_signed_approval_and_keeps_proof_unknown(self):
        base = _tmp(self)
        prov = self._prov(base)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=base / "data",
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            model="hy4flash",
            execution_form="model_only",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
            max_requests=1,
        )
        pf = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash",
            project_root=base / "work", data_root=base / "data",
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"approval_id": written["approval_id"]},
            enforce_cost_boundary=True,
        )
        self.assertNotIn("COST_BOUNDARY_UNKNOWN", pf["blockers"], pf["blockers"])
        self.assertEqual(pf["checks"]["cost_boundary"]["mode"],
                         cost_boundary.MODE_VERIFIED_SERVER_CAP)
        self.assertEqual(pf["cost_and_safety"]["provider_request_count_proof"], "UNKNOWN")
        self.assertEqual(pf["cost_and_safety"]["cost_proof"], "UNKNOWN")

    def test_preflight_blocks_without_an_approval(self):
        base = _tmp(self)
        prov = self._prov(base)
        pf = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash",
            project_root=base / "work", data_root=base / "data",
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"server_side_cap_verified": True},
            enforce_cost_boundary=True,
        )
        self.assertIn("COST_BOUNDARY_UNKNOWN", pf["blockers"])
        self.assertIn("COST_BOUNDARY_APPROVAL_REQUIRED", pf["blockers"])

    def test_preflight_blocks_on_channel_mismatch(self):
        base = _tmp(self)
        prov = self._prov(base)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=base / "data",
            channel=cost_boundary.CHANNEL_MODEL_ONLY_HTTP,
            client_id="workbuddy-cn-http",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        pf = check_canary_preflight(
            canary_kind=CANARY_B_KIND, model="hy4flash",
            project_root=base / "work", data_root=base / "data",
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"approval_id": written["approval_id"]},
            enforce_cost_boundary=True,
        )
        self.assertIn("COST_BOUNDARY_CHANNEL_MISMATCH", pf["blockers"])


class OneTimeReuseTests(unittest.TestCase):
    def test_scope_fingerprint_separates_root_dir_and_model(self):
        base = _tmp(self)
        root_a, root_b = base / "a", base / "b"
        fp = canary_gate.scope_fingerprint
        base_fp = fp(data_root=root_a, work_dir=base / "w1", model="hy4flash",
                     canary_kind=CANARY_A_KIND)
        self.assertEqual(base_fp, fp(data_root=root_a, work_dir=base / "w1",
                                     model="hy4flash", canary_kind=CANARY_A_KIND))
        self.assertNotEqual(base_fp, fp(data_root=root_a, work_dir=base / "w2",
                                        model="hy4flash", canary_kind=CANARY_A_KIND))
        self.assertNotEqual(base_fp, fp(data_root=root_a, work_dir=base / "w1",
                                        model="deepseek-v4.1-flash",
                                        canary_kind=CANARY_A_KIND))
        self.assertNotEqual(base_fp, fp(data_root=root_b, work_dir=base / "w1",
                                        model="hy4flash", canary_kind=CANARY_A_KIND))
        self.assertNotEqual(base_fp, fp(data_root=root_a, work_dir=base / "w1",
                                        model="hy4flash", canary_kind=CANARY_B_KIND))

    def test_consumed_scope_is_not_reopened_by_new_work_dir_or_model(self):
        base = _tmp(self)
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(data_root=data, work_dir=work,
                                        model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            model="hy4flash",
            execution_form="model_only",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        record = self._run_real_a(base, data, work, prov, written["approval_id"])
        self.assertTrue(record["passed"], record)
        self.assertIs(record["one_time_revoked"], True, record["revocation"])
        self.assertEqual(record["proof"]["overall"], "NOT_PROVEN")
        self.assertIsNone(record["request_and_cost"]["actual_model_requests"])
        self.assertEqual(record["proof"]["provider_request_count"], "UNKNOWN")

        # The same scope is closed forever.
        again = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"approval_id": written["approval_id"]},
            enforce_cost_boundary=True,
        )
        self.assertFalse(again["ready_to_launch"])
        self.assertIn("CANARY_ALREADY_CONSUMED", again["blockers"])

        # A different work directory under the same root has no live lease:
        # the one-time approval does not travel with the caller.
        other_work = base / "work_other"
        other_work.mkdir()
        moved = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=other_work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"approval_id": written["approval_id"]},
            enforce_cost_boundary=True,
        )
        self.assertFalse(moved["ready_to_launch"])
        self.assertIn("OWNER_LEASE_OR_TRUST_ROOT_MISSING", moved["blockers"])

        # A different model is blocked by the same revoked authorization.
        other_model = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="other-model", project_root=work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True,
            cost_boundary={"approval_id": written["approval_id"]},
            enforce_cost_boundary=True,
        )
        self.assertFalse(other_model["ready_to_launch"])

    def _run_real_a(self, base, data, work, prov, approval_id):
        script = base / "fake_a.py"
        script.write_text(FAKE_A_OK, encoding="utf-8")
        trust = host_trust.verify_host_trust(data, provider="workbuddy-cn")
        bridge = Task27HostBrokerBridge(
            root=work / "broker", state_root=work / "broker_state",
            trust_context=trust)
        return run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=work / "adapter_state",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(script)],
            },
            project_root=work, data_root=data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True, approval_ref="D03-REAL-A",
            cost_boundary={"approval_id": approval_id},
            enforce_cost_boundary=True,
            dry_run=False, test_only=False)


class HttpRouteGateTests(unittest.TestCase):
    def _adapter(self, tmp, **overrides):
        config = {
            "client_id": "workbuddy-cn-http",
            "enabled": True,
            "real_mode": True,
            "real_preflight_approved": True,
            "endpoint": "http://127.0.0.1:8790",
            "model": "hy4flash",
            "max_launches": 1,
            "retry": "FORBIDDEN",
        }
        config.update(overrides)
        return WorkBuddyHttpModelAdapter(config, None, tmp / "state")

    def test_real_mode_boolean_claim_is_blocked_and_sends_nothing(self):
        tmp = _tmp(self)
        adapter = self._adapter(tmp, cost_boundary={
            "server_side_cap_verified": True,
            "owner_accepted_unbounded_risk": True,
            "approval_ref": "self-declared",
        })
        doc = adapter.doctor()
        self.assertEqual(doc["status"], "BLOCKED")
        self.assertEqual(doc["reason_code"], "COST_BOUNDARY_UNKNOWN")
        task = self._task()
        prep = adapter.prepare(task)
        self.assertEqual(prep["status"], "BLOCKED")
        self.assertEqual(prep["reason_code"], "COST_BOUNDARY_UNKNOWN")

    def test_real_mode_needs_an_explicit_data_root(self):
        tmp = _tmp(self)
        adapter = self._adapter(tmp, cost_boundary={"approval_id": "cbappr-deadbeef"})
        doc = adapter.doctor()
        self.assertEqual(doc["reason_code"], "COST_BOUNDARY_UNKNOWN")
        ok, code, detail = adapter._check_cost_boundary()
        self.assertFalse(ok)
        self.assertEqual(code, "COST_BOUNDARY_UNKNOWN")
        self.assertIn("COST_BOUNDARY_DATA_ROOT_UNSET", detail)

    def test_real_mode_unlocks_only_with_a_signed_route_scoped_approval(self):
        tmp = _tmp(self)
        data = tmp / "data"
        provision_canary_sandbox(data_root=data, work_dir=tmp / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        written = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_MODEL_ONLY_HTTP,
            client_id="workbuddy-cn-http",
            model="hy4flash",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
            max_requests=1,
        )
        adapter = self._adapter(
            tmp, data_root=str(data),
            cost_boundary={"approval_id": written["approval_id"]})
        doc = adapter.doctor()
        self.assertEqual(doc["status"], "SUPPORTED", doc)
        self.assertEqual(doc["reason_code"], "OK")
        self.assertEqual(adapter._cost_boundary_state["mode"],
                         cost_boundary.MODE_VERIFIED_SERVER_CAP)
        self.assertEqual(adapter._cost_boundary_state["max_requests"], 1)

        # A CLI-scoped approval must not unlock the HTTP route.
        cli_approval = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_AGENT_RUNTIME_CLI,
            client_id="workbuddy-cn",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        blocked = self._adapter(
            tmp, data_root=str(data),
            cost_boundary={"approval_id": cli_approval["approval_id"]})
        self.assertEqual(blocked.doctor()["reason_code"], "COST_BOUNDARY_UNKNOWN")

    def _task(self):
        task = make_task(task_id="T-D03-HTTP", run_id="R-D03-HTTP",
                         prompt="summarise", answer=42,
                         client_id="workbuddy-cn-http")
        task["real_mode"] = True
        task["expected_artifacts"] = [{
            "path": "client_report.json",
            "schema": "agenthub.client-report/1",
            "required": True,
        }]
        return task


class AcceptancePlanTests(unittest.TestCase):
    def test_plan_is_blocked_without_signed_approvals(self):
        plan = build_next_real_acceptance_plan()
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertEqual(plan["reason_code"], "COST_BOUNDARY_UNKNOWN")
        self.assertIn("COST_BOUNDARY_UNKNOWN",
                      plan["routes"]["model_only_http"]["blockers"])
        self.assertIn("COST_BOUNDARY_UNKNOWN",
                      plan["routes"]["agent_runtime_cli"]["blockers"])
        self.assertIs(plan["routes"]["model_only_http"]["cost_boundary"]["verified"], False)

    def test_plan_unlocks_per_route_only(self):
        tmp = _tmp(self)
        data = tmp / "data"
        provision_canary_sandbox(data_root=data, work_dir=tmp / "work",
                                 model="hy4flash", canary_kind=CANARY_A_KIND)
        http_approval = cost_boundary.write_cost_boundary_approval(
            data_root=data,
            channel=cost_boundary.CHANNEL_MODEL_ONLY_HTTP,
            client_id="workbuddy-cn-http",
            model="hy4flash",
            approved_by="owner:violet-7",
            server_side_cap=BASE_CAP,
        )
        plan = build_next_real_acceptance_plan(
            data_root=data, http_approval_id=http_approval["approval_id"])
        self.assertEqual(plan["routes"]["model_only_http"]["status"], "READY")
        self.assertEqual(plan["routes"]["agent_runtime_cli"]["status"], "BLOCKED")
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertIs(plan["real_generation_executed"], False)


class CliIdentityAndToolCapabilityTests(unittest.TestCase):
    """A text-only Canary must not pass on a CLI that had real tools."""

    FAKE_A_WITH_TOOLS = '''\
import json
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-d03-tools","model":"hy4flash","tools":["Edit","Write","Bash"]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}],"tool_calls":[{"name":"Edit"}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''

    def test_canary_a_fails_closed_when_cli_advertises_tools(self):
        from test_client_integration import FixtureBroker

        base = _tmp(self)
        script = base / "fake_a_tools.py"
        script.write_text(self.FAKE_A_WITH_TOOLS, encoding="utf-8")
        bridge = FixtureBroker(root=base / "bridge", state_root=base / "bstate")
        record = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=base / "astate",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(script)],
            },
            dry_run=False, test_only=True)
        self.assertFalse(record["passed"], record)
        self.assertEqual(record["acceptance_status"],
                         "NOT_PROVEN_TOOL_CAPABILITY_CONFLICT")
        self.assertTrue(record["verification"]["tool_capability_conflict"])
        self.assertEqual(record["verification"]["tools_advertised"],
                         ["Edit", "Write", "Bash"])
        self.assertEqual(record["proof"]["cli_tool_capability"],
                         "CONFLICT_TOOLS_ADVERTISED")

    def test_canary_a_passes_when_no_tools_are_advertised(self):
        from test_client_integration import FixtureBroker

        base = _tmp(self)
        script = base / "fake_a.py"
        script.write_text(FAKE_A_OK, encoding="utf-8")
        bridge = FixtureBroker(root=base / "bridge", state_root=base / "bstate")
        record = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=base / "astate",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(script)],
            },
            dry_run=False, test_only=True)
        self.assertTrue(record["passed"], record)
        self.assertFalse(record["verification"]["tool_capability_conflict"])
        self.assertEqual(record["verification"]["tool_capability_status"],
                         "NO_TOOLS_ADVERTISED")


if __name__ == "__main__":
    unittest.main()