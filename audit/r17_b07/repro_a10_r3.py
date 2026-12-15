#!/usr/bin/env python3
"""Repros for A10-R3 (696563a) Canary authorization, one-time revocation and request accounting.

Cases:
  forged_prereq   Canary B preflight accepts a caller-supplied canary_a_record dict.
  revoke_failure  A failed lease revocation is still recorded as one_time_revoked=True.
  subdir_revoke   Running from a subdirectory leaves the lease active (revoke_lease matches exact root).
  lease_crash     Lease-only preflight + crash before finally leaves the gate open for another run.
  maxturns        --max-turns=1 is not a provider-request/cost cap; canary still passes.
  no_model        Canary A passes with reported_model=None / model_matched=False.
  reprovision     Re-provisioning the same paths replaces root_id/lease and resets the one-time gate.

Run against the exact R3 commit worktree:
    python -B audit/r17_b07/repro_a10_r3.py --repo <repo-root> [--case CASE]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

FAKE_A_OK = '''\
import json
payload={"answer":42,"model_note":"hy4flash-canary-a"}
events=[{"type":"system","subtype":"init","session_id":"wb-ca-1","model":"hy4flash","tools":[]},
{"type":"assistant","message":{"model":"hy4flash","content":[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},
{"type":"result","subtype":"success","is_error":False,"num_turns":1,"usage":{"input_tokens":11,"output_tokens":7}}]
for ev in events: print(json.dumps(ev,separators=(",",":")))
'''


def _setup(repo: Path):
    for p in (str(repo), str(repo / "client_integration" / "src"),
              str(repo / "client_integration" / "tests")):
        if p not in sys.path:
            sys.path.insert(0, p)
    for name in ("AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR"):
        os.environ.pop(name, None)


def _base():
    return Path(tempfile.mkdtemp(prefix="r17-b07-a10-"))


def case_forged_prereq(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, CANARY_B_KIND, check_canary_preflight, provision_canary_sandbox)
    base = _base()
    prov = provision_canary_sandbox(data_root=base / "data", work_dir=base / "work",
                                    model="deepseek-v4.1-flash", canary_kind=CANARY_B_KIND)
    forged = {"canary_kind": CANARY_A_KIND, "passed": True}
    pf = check_canary_preflight(
        canary_kind=CANARY_B_KIND, model="deepseek-v4.1-flash",
        project_root=base / "work", data_root=base / "data",
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True, approval_ref="FORGED", canary_a_record=forged)
    return {"ready_to_launch": pf["ready_to_launch"], "blockers": pf["blockers"],
            "canary_a_prerequisite_passed": pf["checks"]["canary_a_prerequisite_passed"],
            "canary_a_evidence_files": [str(p.name) for p in base.glob("*canary*")]}


def case_revoke_failure(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, provision_canary_sandbox, run_workbuddy_cn_canary)
    from agenthub_workers import host_trust, owner_lease
    from agenthub_workers.storage import sha256_file
    from client_integration.broker_bridge import Task27HostBrokerBridge
    base = _base()
    data, work = base / "data", base / "work"
    prov = provision_canary_sandbox(data_root=data, work_dir=work, model="hy4flash",
                                    canary_kind=CANARY_A_KIND)
    script = base / "fake_cli.py"
    script.write_text(FAKE_A_OK, encoding="utf-8")
    trust_ctx = host_trust.verify_host_trust(data, provider="workbuddy-cn")
    bridge = Task27HostBrokerBridge(root=work / "broker", state_root=work / "broker_state",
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
            owner_approved=True, approval_ref="R17-B07-REVOKE",
            dry_run=False, test_only=False)
    lease = owner_lease.verify_active_lease(cwd=work, provider="workbuddy-cn", data_root=data)
    return {"passed": rec["passed"], "one_time_revoked": rec["one_time_revoked"],
            "lease_still_active": lease is not None}


def case_subdir_revoke(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, check_canary_preflight, provision_canary_sandbox,
        run_workbuddy_cn_canary)
    from agenthub_workers import host_trust, owner_lease
    from agenthub_workers.storage import sha256_file
    from client_integration.broker_bridge import Task27HostBrokerBridge
    base = _base()
    data, work, sub = base / "data", base / "work", base / "work" / "project"
    prov = provision_canary_sandbox(data_root=data, work_dir=work, model="hy4flash",
                                    canary_kind=CANARY_A_KIND)
    sub.mkdir(parents=True)
    script = base / "fake_cli.py"
    script.write_text(FAKE_A_OK, encoding="utf-8")
    pf = check_canary_preflight(
        canary_kind=CANARY_A_KIND, model="hy4flash", project_root=sub, data_root=data,
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True)
    trust_ctx = host_trust.verify_host_trust(data, provider="workbuddy-cn")
    bridge = Task27HostBrokerBridge(root=sub / "broker", state_root=sub / "broker_state",
                                    trust_context=trust_ctx)
    rec = run_workbuddy_cn_canary(
        canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
        state_root=sub / "adapter_state",
        adapter_config={"executable": sys.executable,
                        "executable_sha256": sha256_file(sys.executable),
                        "argv_prefix": [str(script)]},
        project_root=sub, data_root=data,
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True, dry_run=False, test_only=False)
    lease = owner_lease.verify_active_lease(cwd=work, provider="workbuddy-cn", data_root=data)
    return {"preflight_ready": pf["ready_to_launch"], "passed": rec["passed"],
            "one_time_revoked": rec["one_time_revoked"],
            "lease_still_active_at_granted_root": lease is not None}


def _child_crash(repo: Path, base: Path) -> int:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, run_workbuddy_cn_canary)
    from agenthub_workers.storage import sha256_file
    from test_client_integration import FixtureBroker
    import client_integration.pipeline as pipeline
    bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")
    script = base / "fake_cli.py"

    def crash(*args, **kwargs):
        os._exit(77)
    pipeline.run_task = crash
    run_workbuddy_cn_canary(
        canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
        state_root=base / "st",
        adapter_config={"executable": sys.executable,
                        "executable_sha256": sha256_file(sys.executable),
                        "argv_prefix": [str(script)]},
        project_root=base / "work", data_root=base / "data",
        quota_policy_path=str(base / "qp.json"),
        personal_local_policy_path=str(base / "pl.json"),
        owner_approved=True, dry_run=False, test_only=False)
    return 0


def case_lease_crash(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, check_canary_preflight, provision_canary_sandbox)
    from agenthub_workers import owner_lease, trust_policy
    base = _base()
    data, work = base / "data", base / "work"
    prov = provision_canary_sandbox(data_root=data, work_dir=work, model="hy4flash",
                                    canary_kind=CANARY_A_KIND)
    trust_policy.remove_trust_root(work, data_root=data)
    (base / "qp.json").write_bytes(Path(prov["quota_policy_path"]).read_bytes())
    (base / "pl.json").write_bytes(Path(prov["personal_local_policy_path"]).read_bytes())
    (base / "fake_cli.py").write_text("print('should not run')\n", encoding="utf-8")
    before = check_canary_preflight(
        canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work, data_root=data,
        quota_policy_path=base / "qp.json", personal_local_policy_path=base / "pl.json",
        owner_approved=True)
    child = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()),
         "--repo", str(repo), "--child-crash", str(base)],
        capture_output=True, text=True)
    lease = owner_lease.verify_active_lease(cwd=work, provider="workbuddy-cn", data_root=data)
    after = check_canary_preflight(
        canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work, data_root=data,
        quota_policy_path=base / "qp.json", personal_local_policy_path=base / "pl.json",
        owner_approved=True)
    qp = json.loads((base / "qp.json").read_text(encoding="utf-8"))
    return {"preflight_before": before["ready_to_launch"],
            "child_exit": child.returncode,
            "lease_active_after_crash": lease is not None,
            "execute_budget_after_crash": qp["budgets"]["workbuddy-cn"]["execute"],
            "preflight_after": after["ready_to_launch"],
            "blockers_after": after["blockers"]}


def case_maxturns(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, run_workbuddy_cn_canary)
    from agenthub_workers.storage import sha256_file
    from test_client_integration import FixtureBroker
    base = _base()
    bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")
    script = base / "fake_cli.py"
    counter = base / "provider_requests.json"
    script.write_text(
        'import json, pathlib, sys\n'
        'counter = pathlib.Path(r"%s")\n'
        'counter.write_text(json.dumps({"requests": 2, "argv": sys.argv}))\n'
        'payload={"answer":42,"model_note":"hy4flash-canary-a"}\n'
        'events=[{"type":"system","subtype":"init","session_id":"wb-ca-mt",'
        '"model":"hy4flash","tools":[]},'
        '{"type":"assistant","message":{"model":"hy4flash","content":'
        '[{"type":"text","text":json.dumps(payload,separators=(",",":"))}]}},'
        '{"type":"result","subtype":"success","is_error":False,"num_turns":1,'
        '"usage":{"input_tokens":11,"output_tokens":7}}]\n'
        'for ev in events: print(json.dumps(ev,separators=(",",":")))\n' % counter,
        encoding="utf-8")
    rec = run_workbuddy_cn_canary(
        canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
        state_root=base / "st",
        adapter_config={"executable": sys.executable,
                        "executable_sha256": sha256_file(sys.executable),
                        "argv_prefix": [str(script)]},
        dry_run=False, test_only=True)
    obs = json.loads(counter.read_text(encoding="utf-8"))
    return {"simulated_provider_requests": obs["requests"],
            "argv_has_max_turns": "--max-turns" in obs["argv"],
            "argv_has_tools_disabled": "--tools=" in obs["argv"],
            "record_passed": rec["passed"],
            "actual_model_requests": rec["verification"]["actual_model_requests"],
            "num_turns": rec["verification"]["num_turns"],
            "total_cost_usd": rec["verification"]["total_cost_usd"]}


def case_no_model(repo: Path) -> dict:
    _setup(repo)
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
    return {"passed": rec["passed"], "status": rec["status"],
            "reported_model": rec["verification"]["reported_model"],
            "model_matched": rec["verification"]["model_matched"]}


def case_reprovision(repo: Path) -> dict:
    _setup(repo)
    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, check_canary_preflight, provision_canary_sandbox,
        run_workbuddy_cn_canary)
    from agenthub_workers import host_trust
    from agenthub_workers.storage import sha256_file
    from client_integration.broker_bridge import Task27HostBrokerBridge
    base = _base()
    data, work = base / "data", base / "work"
    prov = provision_canary_sandbox(data_root=data, work_dir=work, model="hy4flash",
                                    canary_kind=CANARY_A_KIND)
    script = base / "fake_cli.py"
    script.write_text(FAKE_A_OK, encoding="utf-8")
    trust_ctx = host_trust.verify_host_trust(data, provider="workbuddy-cn")
    bridge = Task27HostBrokerBridge(root=work / "broker", state_root=work / "broker_state",
                                    trust_context=trust_ctx)
    run_workbuddy_cn_canary(
        canary_kind=CANARY_A_KIND, model="hy4flash", broker=bridge,
        state_root=work / "adapter_state",
        adapter_config={"executable": sys.executable,
                        "executable_sha256": sha256_file(sys.executable),
                        "argv_prefix": [str(script)]},
        project_root=work, data_root=data,
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True, dry_run=False, test_only=False)
    after = check_canary_preflight(
        canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work, data_root=data,
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True)
    prov2 = provision_canary_sandbox(data_root=data, work_dir=work, model="hy4flash",
                                     canary_kind=CANARY_A_KIND)
    again = check_canary_preflight(
        canary_kind=CANARY_A_KIND, model="hy4flash", project_root=work, data_root=data,
        quota_policy_path=prov2["quota_policy_path"],
        personal_local_policy_path=prov2["personal_local_policy_path"],
        owner_approved=True)
    return {"ready_after_run": after["ready_to_launch"],
            "blockers_after_run": after["blockers"],
            "ready_after_reprovision": again["ready_to_launch"],
            "root_id_changed": prov["trust_root"]["root_id"] != prov2["trust_root"]["root_id"],
            "lease_id_changed": prov["owner_lease"]["lease_id"] != prov2["owner_lease"]["lease_id"]}


CASES = {
    "forged_prereq": case_forged_prereq,
    "revoke_failure": case_revoke_failure,
    "subdir_revoke": case_subdir_revoke,
    "lease_crash": case_lease_crash,
    "maxturns": case_maxturns,
    "no_model": case_no_model,
    "reprovision": case_reprovision,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--case", choices=sorted(CASES), action="append")
    ap.add_argument("--child-crash")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    if args.child_crash:
        return _child_crash(repo, Path(args.child_crash))
    names = args.case or sorted(CASES)
    out = {}
    for name in names:
        out[name] = CASES[name](repo)
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
