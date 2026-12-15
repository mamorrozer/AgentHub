"""Regression tests for R17-B07 A10-R3 findings (expected to FAIL before the fix).

Target repo selection:
    R17_B07_A10_REPO=<a10-r3-worktree> python -B -m unittest \
        audit.r17_b07.tests.test_a10_audit
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

def _repo_root(start: Path) -> Path:
    for parent in (start, *start.parents):
        if (parent / "src" / "agenthub_workers").is_dir() or (parent / "agenthub_workers").is_dir():
            return parent
    return start


TARGET = Path(os.environ.get("R17_B07_A10_REPO") or _repo_root(Path(__file__).resolve())).resolve()
_CLIENT_DIRS = [TARGET / "client_integration", TARGET / "adapters" / "client_integration"]
for _p in (str(TARGET), str(TARGET / "src"),
           *[str(d / sub) for d in _CLIENT_DIRS for sub in ("src", "tests")]):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_ENV_KEYS = ("AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR")

FAKE_A_OK = '''\
import json
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-ca-1","model":"hy4flash","tools":[]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''


def _base():
    return Path(tempfile.mkdtemp(prefix="r17-b07-a10-test-"))


class A10AuditRegressions(unittest.TestCase):
    def setUp(self):
        # Isolate this module's canary fixtures from any ambient data root without
        # poisoning the rest of the process (other audit modules still need theirs).
        self._saved_env = {k: os.environ.pop(k, None) for k in _ENV_KEYS}

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is not None:
                os.environ[key] = value

    def test_canary_b_requires_authenticated_canary_a_evidence(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, CANARY_B_KIND, check_canary_preflight,
            provision_canary_sandbox)
        base = _base()
        prov = provision_canary_sandbox(data_root=base / "data", work_dir=base / "work",
                                        model="deepseek-v4.1-flash",
                                        canary_kind=CANARY_B_KIND)
        forged = {"canary_kind": CANARY_A_KIND, "passed": True}
        pf = check_canary_preflight(
            canary_kind=CANARY_B_KIND, model="deepseek-v4.1-flash",
            project_root=base / "work", data_root=base / "data",
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True, approval_ref="FORGED",
            canary_a_record=forged)
        self.assertFalse(pf["ready_to_launch"],
                         "a caller-supplied dict must not satisfy the Canary A prerequisite")
        self.assertIn("CANARY_A_PREREQUISITE_NOT_PASSED", pf["blockers"])

    def test_failed_revocation_is_not_reported_as_revoked(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, provision_canary_sandbox, run_workbuddy_cn_canary)
        from agenthub_workers import host_trust, owner_lease
        from agenthub_workers.storage import sha256_file
        from client_integration.broker_bridge import Task27HostBrokerBridge
        base = _base()
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(data_root=data, work_dir=work,
                                        model="hy4flash", canary_kind=CANARY_A_KIND)
        script = base / "fake_cli.py"
        script.write_text(FAKE_A_OK, encoding="utf-8")
        trust_ctx = host_trust.verify_host_trust(data, provider="workbuddy-cn")
        bridge = Task27HostBrokerBridge(root=work / "broker",
                                        state_root=work / "broker_state",
                                        trust_context=trust_ctx)
        with patch.object(owner_lease, "revoke_lease",
                          return_value={"ok": False, "revoked": 0, "remaining": 1}):
            rec = run_workbuddy_cn_canary(
                canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
                state_root=work / "adapter_state",
                adapter_config={"executable": sys.executable,
                                "executable_sha256": sha256_file(sys.executable),
                                "argv_prefix": [str(script)]},
                project_root=work, data_root=data,
                quota_policy_path=prov["quota_policy_path"],
                personal_local_policy_path=prov["personal_local_policy_path"],
                owner_approved=True, dry_run=False, test_only=False)
        self.assertFalse(rec["one_time_revoked"])
        self.assertFalse(rec["passed"])

    def test_subdirectory_run_revokes_the_granted_lease(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, provision_canary_sandbox, run_workbuddy_cn_canary)
        from agenthub_workers import host_trust, owner_lease
        from agenthub_workers.storage import sha256_file
        from client_integration.broker_bridge import Task27HostBrokerBridge
        base = _base()
        data, work, sub = base / "data", base / "work", base / "work" / "project"
        prov = provision_canary_sandbox(data_root=data, work_dir=work,
                                        model="hy4flash", canary_kind=CANARY_A_KIND)
        sub.mkdir(parents=True)
        script = base / "fake_cli.py"
        script.write_text(FAKE_A_OK, encoding="utf-8")
        trust_ctx = host_trust.verify_host_trust(data, provider="workbuddy-cn")
        bridge = Task27HostBrokerBridge(root=sub / "broker",
                                        state_root=sub / "broker_state",
                                        trust_context=trust_ctx)
        run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=sub / "adapter_state",
            adapter_config={"executable": sys.executable,
                            "executable_sha256": sha256_file(sys.executable),
                            "argv_prefix": [str(script)]},
            project_root=sub, data_root=data,
            quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True, dry_run=False, test_only=False)
        lease = owner_lease.verify_active_lease(
            cwd=work, provider="workbuddy-cn", data_root=data)
        self.assertIsNone(lease, "the granted lease must be revoked after the run")

    def test_lease_only_preflight_is_not_a_one_time_gate(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, check_canary_preflight, provision_canary_sandbox)
        from agenthub_workers import trust_policy
        base = _base()
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(data_root=data, work_dir=work,
                                        model="hy4flash", canary_kind=CANARY_A_KIND)
        trust_policy.remove_trust_root(work, data_root=data)
        pf = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True)
        self.assertFalse(pf["ready_to_launch"],
                         "a lease alone has no durable one-time debit and must not authorize a canary")

    def test_canary_a_requires_reported_model_match(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, run_workbuddy_cn_canary)
        from agenthub_workers.storage import sha256_file
        from test_client_integration import FixtureBroker
        base = _base()
        bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")
        script = base / "fake_cli.py"
        script.write_text(
            'import json\n'
            'payload={"answer":42,"model_note":"no-model"}\n'
            'events=[{"type":"system","subtype":"init","session_id":"wb-ca-nm","tools":[]},'
            '{"type":"assistant","message":{"content":'
            '[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},'
            '{"type":"result","subtype":"success","is_error":False,"num_turns":1,'
            '"usage":{"input_tokens":11,"output_tokens":7}}]\n'
            'for ev in events: print(json.dumps(ev,separators=(",",":")))\n',
            encoding="utf-8")
        rec = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=base / "st",
            adapter_config={"executable": sys.executable,
                            "executable_sha256": sha256_file(sys.executable),
                            "argv_prefix": [str(script)]},
            dry_run=False, test_only=True)
        self.assertFalse(rec["verification"]["model_matched"])
        self.assertFalse(rec["passed"], "a run without a matching reported model must not pass")

    def test_actual_model_requests_not_inferred_from_num_turns(self):
        from agenthub_workers.adapters.workbuddy_cn_canary import (
            CANARY_A_KIND, run_workbuddy_cn_canary)
        from agenthub_workers.storage import sha256_file
        from test_client_integration import FixtureBroker
        base = _base()
        bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")
        script = base / "fake_cli.py"
        script.write_text(FAKE_A_OK, encoding="utf-8")
        rec = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=base / "st",
            adapter_config={"executable": sys.executable,
                            "executable_sha256": sha256_file(sys.executable),
                            "argv_prefix": [str(script)]},
            dry_run=False, test_only=True)
        self.assertNotEqual(rec["verification"]["actual_model_requests"], 1,
                            "num_turns is CLI history length, not a provider request count")


if __name__ == "__main__":
    unittest.main()
