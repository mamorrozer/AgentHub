# -*- coding: utf-8 -*-
"""C04 regression suite: durable Canary authorization, honest proof, explicit roots."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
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


ROOT = _repo_root(Path(__file__).resolve())
_CLIENT = next((p for p in (ROOT / "client_integration", ROOT / "adapters" / "client_integration")
                if p.is_dir()), ROOT / "client_integration")
CLIENT_SRC = _CLIENT / "src"
CLIENT_TESTS = _CLIENT / "tests"
for path in (str(ROOT), str(ROOT / "src"), str(CLIENT_SRC), str(CLIENT_TESTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from agenthub_workers import canary_gate, host_trust  # noqa: E402
from agenthub_workers.adapters.workbuddy_cn_canary import (  # noqa: E402
    CANARY_A_KIND,
    CANARY_B_KIND,
    check_canary_preflight,
    provision_canary_sandbox,
    run_workbuddy_cn_canary,
)
from agenthub_workers.adapters.workbuddy_usage import summarize_usage  # noqa: E402
from agenthub_workers.broker_port import BrokerError, HostLaunchBrokerPort  # noqa: E402
from agenthub_workers.storage import sha256_file  # noqa: E402
from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402
from test_client_integration import FixtureBroker  # noqa: E402

FAKE_A_OK = '''\
import json
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-ca-1","model":"hy4flash","tools":[]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''

FAKE_A_TWO_REQUESTS = '''\
import json, pathlib, sys
counter = pathlib.Path(r"%s")
counter.write_text(json.dumps({"requests": 2, "argv": sys.argv}))
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-ca-2","model":"hy4flash","tools":[]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''


def _base(testcase):
    path = Path(tempfile.mkdtemp(prefix="r17-c04-"))
    testcase.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


class C04SecurityTests(unittest.TestCase):
    # ---------------------------------------------------------- signed evidence
    def test_canary_b_loads_and_authenticates_signed_canary_a_evidence(self):
        base = _base(self)
        data, work_a = base / "data", base / "work_a"
        prov_a = provision_canary_sandbox(
            data_root=data, work_dir=work_a, model="hy4flash", canary_kind=CANARY_A_KIND)
        rec_a = self._run_real_a(base, data, work_a, prov_a)
        self.assertTrue(rec_a["passed"], rec_a)
        evidence = rec_a["signed_evidence"]
        self.assertTrue(evidence and evidence.get("ok"), rec_a)
        verified = canary_gate.verify_canary_evidence(
            data_root=data, evidence_path=evidence["path"],
            expected_canary_kind=CANARY_A_KIND)
        self.assertTrue(verified["ok"], verified)

        work_b = base / "work_b"
        prov_b = provision_canary_sandbox(
            data_root=data, work_dir=work_b, model="deepseek-v4.1-flash",
            canary_kind=CANARY_B_KIND)
        pf = check_canary_preflight(
            canary_kind=CANARY_B_KIND, model="deepseek-v4.1-flash",
            project_root=work_b, data_root=data,
            quota_policy_path=prov_b["quota_policy_path"],
            personal_local_policy_path=prov_b["personal_local_policy_path"],
            owner_approved=True, canary_a_record=rec_a)
        self.assertTrue(pf["ready_to_launch"], pf)

        forged = check_canary_preflight(
            canary_kind=CANARY_B_KIND, model="deepseek-v4.1-flash",
            project_root=work_b, data_root=data,
            quota_policy_path=prov_b["quota_policy_path"],
            personal_local_policy_path=prov_b["personal_local_policy_path"],
            owner_approved=True,
            canary_a_record={"canary_kind": CANARY_A_KIND, "passed": True})
        self.assertFalse(forged["ready_to_launch"])
        self.assertIn("CANARY_A_PREREQUISITE_NOT_PASSED", forged["blockers"])

        path = Path(evidence["path"])
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        document["signature_b64url"] = "tampered"
        path.write_text(json.dumps(document), encoding="utf-8")
        tampered = check_canary_preflight(
            canary_kind=CANARY_B_KIND, model="deepseek-v4.1-flash",
            project_root=work_b, data_root=data,
            quota_policy_path=prov_b["quota_policy_path"],
            personal_local_policy_path=prov_b["personal_local_policy_path"],
            owner_approved=True, canary_a_record=rec_a)
        self.assertFalse(tampered["ready_to_launch"])
        self.assertIn("CANARY_A_PREREQUISITE_NOT_PASSED", tampered["blockers"])

    # -------------------------------------------------------- crash durability
    def test_crash_after_claim_keeps_the_one_time_gate_closed(self):
        base = _base(self)
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        before = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True)
        self.assertTrue(before["ready_to_launch"], before)

        child = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "crash_child.py"),
             str(ROOT), str(base)],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(child.returncode, 77, child.stderr)

        claim = canary_gate.read_claim(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertIsNotNone(claim, "the claim must survive os._exit")

        # Re-provision resets the lease, trust root, daily budget and policy.
        prov2 = provision_canary_sandbox(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertTrue(prov2["one_time_claim"]["consumed"])
        after = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov2["quota_policy_path"],
            personal_local_policy_path=prov2["personal_local_policy_path"],
            owner_approved=True)
        self.assertFalse(after["ready_to_launch"])
        self.assertIn("CANARY_ALREADY_CONSUMED", after["blockers"])

    # --------------------------------------------------------- concurrency
    def test_concurrent_claims_admit_exactly_one_runner(self):
        base = _base(self)
        data, work = base / "data", base / "work"
        data.mkdir(parents=True)
        work.mkdir(parents=True)
        worker = Path(__file__).resolve().parents[1] / "claim_worker.py"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        processes = [
            subprocess.Popen(
                [sys.executable, "-B", str(worker), str(ROOT), str(data), str(work),
                 "hy4flash", CANARY_A_KIND],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            for _ in range(4)
        ]
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=120)
            self.assertEqual(process.returncode, 0, stderr)
            results.append(json.loads(stdout.strip().splitlines()[-1]))
        self.assertEqual(sum(1 for item in results if item["ok"]), 1, results)
        self.assertEqual(
            sum(1 for item in results if item["code"] == "CANARY_ALREADY_CONSUMED"),
            3, results)
        claim = canary_gate.read_claim(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertIsNotNone(claim)

    def test_truncated_claim_file_still_closes_the_gate(self):
        base = _base(self)
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        first = canary_gate.claim_execution(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertTrue(first["ok"])
        Path(first["path"]).write_text("", encoding="utf-8")
        again = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov["quota_policy_path"],
            personal_local_policy_path=prov["personal_local_policy_path"],
            owner_approved=True)
        self.assertFalse(again["ready_to_launch"])
        self.assertIn("CANARY_ALREADY_CONSUMED", again["blockers"])
        second = canary_gate.claim_execution(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertFalse(second["ok"])
        self.assertEqual(second["code"], "CANARY_ALREADY_CONSUMED")

    # ------------------------------------------------- duplicate provision
    def test_duplicate_provision_does_not_reopen_a_consumed_scope(self):
        base = _base(self)
        data, work = base / "data", base / "work"
        prov = provision_canary_sandbox(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        first = canary_gate.claim_execution(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertTrue(first["ok"])
        prov2 = provision_canary_sandbox(
            data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
        self.assertTrue(prov2["one_time_claim"]["consumed"])
        again = check_canary_preflight(
            canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work,
            data_root=data, quota_policy_path=prov2["quota_policy_path"],
            personal_local_policy_path=prov2["personal_local_policy_path"],
            owner_approved=True)
        self.assertFalse(again["ready_to_launch"])
        self.assertIn("CANARY_ALREADY_CONSUMED", again["blockers"])
        self.assertEqual(
            canary_gate.read_claim(
                data_root=data, work_dir=work, model="hy4flash",
                canary_kind=CANARY_A_KIND)["claim_id"],
            first["claim"]["claim_id"])

    # ---------------------------------------------------------- explicit root
    def test_broker_data_root_has_no_silent_fallback(self):
        base = _base(self)
        data = base / "data"
        provision_canary_sandbox(
            data_root=data, work_dir=base / "work", model="hy4flash",
            canary_kind=CANARY_A_KIND)
        trust = host_trust.verify_host_trust(data, provider="workbuddy-cn")
        missing = dict(trust)
        missing.pop("data_root", None)
        with self.assertRaises(ValueError) as raised:
            Task27HostBrokerBridge(
                root=base / "bridge", state_root=base / "state",
                trust_context=missing)
        self.assertIn("BROKER_DATA_ROOT_UNBOUND", str(raised.exception))

        class LocalBrokerWithoutRoot:
            is_host_broker = True
            test_only = False
            supports_real_mode = True
            trust_profile = "LOCAL_TRUSTED_OWNER"
            data_root = None

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data)}):
            with self.assertRaises(BrokerError) as port_error:
                HostLaunchBrokerPort(LocalBrokerWithoutRoot())
        self.assertEqual(port_error.exception.code, "BROKER_DATA_ROOT_UNBOUND")

    # --------------------------------------------------- unknown accounting
    def test_unknown_and_partial_credits_are_not_written_as_zero(self):
        unknown = summarize_usage([self._stage_event("r1", "s1", None)])
        self.assertEqual(unknown["credit_status"], "unknown")
        self.assertIsNone(unknown["credits"])
        self.assertIsNone(unknown["by_turn"][0]["credits"])

        partial = summarize_usage([
            self._stage_event("r2", "s1", None),
            self._stage_event("r2", "s2", 0.5),
        ])
        self.assertEqual(partial["credit_status"], "partial")
        self.assertIsNone(partial["credits"])

        known = summarize_usage([
            self._stage_event("r3", "s1", 0.25),
            self._stage_event("r3", "s2", 0.25),
        ])
        self.assertEqual(known["credit_status"], "known")
        self.assertEqual(known["credits"], 0.5)

    def test_num_turns_and_max_turns_are_not_provider_request_proof(self):
        base = _base(self)
        counter = base / "requests.json"
        script = base / "fake_cli.py"
        script.write_text(FAKE_A_TWO_REQUESTS % counter, encoding="utf-8")
        bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")
        record = run_workbuddy_cn_canary(
            canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
            state_root=base / "st",
            adapter_config={
                "executable": sys.executable,
                "executable_sha256": sha256_file(sys.executable),
                "argv_prefix": [str(script)],
            },
            dry_run=False, test_only=True)
        observed = json.loads(counter.read_text(encoding="utf-8"))
        self.assertEqual(observed["requests"], 2)
        self.assertIn("--max-turns", observed["argv"])
        self.assertTrue(record["passed"], record)
        self.assertIsNone(record["verification"]["actual_model_requests"])
        self.assertEqual(record["verification"]["request_count_status"], "UNKNOWN")
        self.assertFalse(record["verification"]["num_turns_is_provider_request_count"])
        self.assertIsNone(record["request_and_cost"]["actual_cost_usd"])
        self.assertEqual(record["request_and_cost"]["cost_status"], "UNKNOWN")
        self.assertNotEqual(record["proof"]["overall"], "PROVEN")

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _stage_event(request_id, stage_id, credits):
        return {
            "type": "system",
            "subtype": "usage_update",
            "_requestId": request_id,
            "_meta": {
                "codebuddy.ai/turnRequest": None,
                "codebuddy.ai/turnUsage": {
                    "requestId": request_id,
                    "kind": "stage",
                    "stage": {
                        "id": stage_id,
                        "credits": credits,
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                },
            },
        }

    @staticmethod
    def _run_real_a(base, data, work, prov):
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
            owner_approved=True, approval_ref="C04-REAL-A",
            dry_run=False, test_only=False)


if __name__ == "__main__":
    unittest.main()
