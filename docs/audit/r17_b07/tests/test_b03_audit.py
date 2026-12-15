"""Regression tests for R17-B07 B03 / B01+B03 merge findings (expected to FAIL).

Target repo selection:
    R17_B07_B03_REPO=<merged-worktree> python -B -m unittest \
        audit.r17_b07.tests.test_b03_audit
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

def _repo_root(start: Path) -> Path:
    """Locate the worktree root in either the old (engine/) or new (src/engine) layout."""
    for parent in (start, *start.parents):
        if (parent / "src" / "agenthub_workers").is_dir() or (parent / "agenthub_workers").is_dir():
            return parent
    return start


TARGET = Path(os.environ.get("R17_B07_B03_REPO") or _repo_root(Path(__file__).resolve())).resolve()
ENGINE_DIR = next((p for p in (TARGET / "src" / "engine", TARGET / "engine") if p.is_dir()),
                  TARGET / "engine")
for _p in (str(TARGET), str(TARGET / "src"), str(ENGINE_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("AGENTHUB_DATA_ROOT_MODE", "test")
os.environ.setdefault("AGENTHUB_TEST_DATA_ROOT",
                      tempfile.mkdtemp(prefix="r17-b07-b03-test-data-"))


class B03RecoveryRegressions(unittest.TestCase):
    def test_quarantine_covers_pending_unfinished_work(self):
        import plan_store as store
        from _orphan_recovery import quarantine_expired
        tmp = Path(tempfile.mkdtemp(prefix="r17-b07-b03-q-"))
        conn = store.connect(store.init_plan_db(str(tmp / "plan.sqlite")))
        self.addCleanup(conn.close)
        with conn:
            conn.execute(
                """INSERT INTO plans (plan_id,plan_version,plan_sha256,plan_md_sha256,
                       total_launches,status,owner_token,lease_expires_at,lease_epoch)
                   VALUES ('p','1','fake','fake',2,'RUNNING','old',?,'1')""",
                (time.time() + 1000,))
            for i, sid in enumerate("ab"):
                conn.execute(
                    """INSERT INTO plan_steps (plan_id,step_id,seq,route_level,execution_mode,
                           task_type,contract_json,status,launches_cap)
                       VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fake',
                               '{"dependencies":[]}','PENDING',1)""", (sid, i))
        store.try_start_step(conn, "p", "a", "old", epoch=1, attempt_id="att-a")
        with conn:
            conn.execute("UPDATE plans SET lease_expires_at=1")
        quarantine_expired(conn, "p", 1)
        statuses = {r["step_id"]: r["status"] for r in store.all_steps(conn, "p")}
        self.assertEqual(statuses["a"], "UNCERTAIN")
        self.assertNotEqual(statuses["b"], "PENDING",
                            "quarantine must fence pending work as well as RUNNING work")
        lease = store.acquire_plan_lease(conn, "p", "new", 60)
        with self.assertRaises(Exception):
            store.try_start_step(conn, "p", "b", "new", epoch=lease["epoch"],
                                 attempt_id="att-b")


class StartAndRefundRegressions(unittest.TestCase):
    def test_explicit_start_refusal_does_not_leave_uncertain_reservation(self):
        repo = TARGET
        root = Path(tempfile.mkdtemp(prefix="r17-b07-b03-start-"))
        data = root / "data"
        data.mkdir()
        saved = {k: os.environ.pop(k, None)
                 for k in ("AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT",
                           "AGENTHUB_DATA_DIR")}

        def restore_env():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore_env)
        os.environ["AGENTHUB_DATA_DIR"] = str(data)
        from agenthub_workers import host_trust, owner_lease
        from agenthub_workers.storage import sha256_file
        from personal import quota
        from l01 import bridge
        proj = root / "proj"
        (proj / "src").mkdir(parents=True)
        (proj / "src" / "a.c").write_text("int main(){return 0;}\n", encoding="utf-8")
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        host_trust.provision_local_owner_trust(
            data, backend=backend, allowed_providers=["antigravity-cli"],
            acknowledgement=host_trust.expected_acknowledgement(backend))
        owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8,
                                data_root=data)
        workers = proj / ".agenthub_personal" / "workers"
        workers.mkdir(parents=True)
        (proj / ".agenthub_personal" / "worker_policy.json").write_text(json.dumps({
            "projects": {proj.name: {"enabled": True, "antigravity": {
                "enabled": True, "auth_status": "logged_in",
                "subscription_status": "available",
                "models": ["claude-sonnet-5-5-medium"]}}}}), encoding="utf-8")
        (workers / "antigravity.json").write_text(json.dumps({
            "enabled": True, "real_mode": True, "real_preflight_approved": True,
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "model": "claude-sonnet-5-5-medium", "timeout_seconds": 180,
            "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable)}), encoding="utf-8")
        quota.grant(str(proj), "antigravity-cli", "execute", 3)

        class DummyBroker:
            is_host_broker = True
            supports_real_mode = True
            test_only = False

            def doctor(self):
                return {"status": "READY", "reason_code": "OK",
                        "trust_profile": "LOCAL_TRUSTED_OWNER",
                        "execution_mode": "LOCAL_TRUSTED_OWNER",
                        "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
                        "test_only": False, "protocol_test_only": False,
                        "host_fact_verification": "VERIFIED",
                        "local_owner_ready": True,
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "production_eligible": False,
                        "key_provider_kind": "windows_dpapi" if os.name == "nt"
                        else "posix_mode0600_local"}

        class FakeAdapter:
            def __init__(self, cfg, run_root_base):
                self.run_root_base = run_root_base

            def _run_root(self, task):
                return self.run_root_base / str(task["run_id"])

            def _state_for(self, task):
                rr = self._run_root(task)
                return SimpleNamespace(get=lambda: {
                    "status": "BLOCKED", "stdout_path": str(rr / "stdout.log"),
                    "stderr_path": str(rr / "stderr.log")})

            def prepare(self, task):
                rr = self._run_root(task)
                rr.mkdir(parents=True, exist_ok=True)
                (rr / "stdout.log").write_text("", encoding="utf-8")
                (rr / "stderr.log").write_text("", encoding="utf-8")
                return {"status": "PREPARED"}

            def start(self, task):
                return {"status": "BLOCKED",
                        "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                        "reason_detail": "broker refused before spawn"}

        task = {
            "project": str(proj), "task_id": "t-block", "plan_id": "p-block",
            "step_id": "s-block", "run_id": "r-block", "attempt": 1,
            "attempt_id": "att-block-1", "agent": "antigravity",
            "client_id": "antigravity-cli", "model": "claude-sonnet-5-5-medium",
            "role": "execute", "origin": "cli",
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "budget": {"unit": "launches", "max_launches": 1},
            "prompt": "Review", "inputs": ["src/a.c"],
            "expected_artifacts": ["outputs/review_report.md"],
            "timeout_seconds": 240,
        }
        with patch.object(bridge, "_adapter",
                          side_effect=lambda key, cfg, broker_obj, state_root, gate:
                          FakeAdapter(cfg, state_root / "runs")), \
                patch("l01.runtime_probe.valid", return_value=True), \
                patch("agenthub_workers.provider_config.get_provider_override",
                      return_value={}):
            result = bridge.execute_step(dict(task), broker=DummyBroker())
        self.assertNotEqual(result["status"], "UNCERTAIN")
        bucket = next(b for b in quota.snapshot(proj)["buckets"]
                      if b["client"] == "antigravity-cli" and b["role"] == "execute")
        self.assertEqual((bucket["spent"], bucket["reserved"]), (0, 0))

    def test_zero_token_release_also_refunds_daily_debit(self):
        from agenthub_orchestration import dispatch
        from agenthub_workers import trust_policy
        from l01 import bridge
        refunds = []

        @contextmanager
        def fake_admission(**kwargs):
            yield {"root_id": "r", "date": "2026-01-01", "project": "p",
                   "provider": "codex", "model": "m", "attempt_id": "a"}

        def fake_refund(debit):
            refunds.append(debit)

        result = {"schema": "agenthub.worker-result/1", "status": "BLOCKED",
                  "reason_code": "UNAUTHENTICATED", "launch_started": True,
                  "usage": None, "artifacts": []}
        request = {"project": "p", "client_id": "codex", "model": "m",
                   "operation_kind": "coding", "inputs": [],
                   "expected_artifacts": ["a"], "attempt_id": "a",
                   "task_id": "T", "plan_id": "P", "step_id": "S", "run_id": "R"}
        with patch.object(trust_policy, "daily_admission", fake_admission), \
                patch.object(trust_policy, "refund_daily_debit", fake_refund), \
                patch.object(bridge, "execute_step", return_value=result):
            dispatch.execute_owner_step(request)
        self.assertEqual(len(refunds), 1,
                         "zero-token auth failure must refund the daily auto-allow debit")


if __name__ == "__main__":
    unittest.main()
