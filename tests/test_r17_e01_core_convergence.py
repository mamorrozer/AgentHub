# -*- coding: utf-8 -*-
"""R17-E01 core convergence regressions.

These tests pin the invariants that only exist after the two R17 integration
lines were reconciled onto the src/ product layout:

* ``src/engine`` is an importable namespace package, and every consumer shares
  one ``plan_store`` module object (no duplicated store instances).
* Product code never imports its own modules through the ``src.`` alias, so a
  process cannot end up with two copies of ``n02.*`` (types/patches diverge).
* A zero-token, pre-inference refusal still refunds the L01 daily debit.
* A lost workflow-state write is projected UNCERTAIN with the anti-replay
  surface, and disk-only QUEUED/RUNNING rows are never live ownership.
* Every A12 contract marked AVAILABLE resolves to a real object, so the
  acceptance ledger cannot silently drift back to PENDING placeholders.

All tests are offline and synthetic: no provider call, no real budget, no
real user data root.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _env_with_product_path() -> dict:
    env = dict(os.environ)
    parts = [str(ROOT), str(ROOT / "src")]
    env["PYTHONPATH"] = os.pathsep.join(parts + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


class EngineNamespacePackage(unittest.TestCase):
    def test_engine_plan_store_imports_as_namespace_package(self):
        code = (
            "import engine.plan_store as store\n"
            "from engine import _orphan_recovery as orphan\n"
            "assert store.__name__ == 'engine.plan_store', store.__name__\n"
            "assert orphan.store is store, 'orphan recovery must share the store module'\n"
            "print('OK')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code],
                              cwd=str(ROOT), env=_env_with_product_path(),
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)

    def test_legacy_top_level_import_still_works(self):
        code = (
            "import plan_store, _orphan_recovery\n"
            "assert _orphan_recovery.store is plan_store\n"
            "print('OK')\n"
        )
        env = _env_with_product_path()
        env["PYTHONPATH"] = str(ROOT / "src" / "engine") + os.pathsep + env["PYTHONPATH"]
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code],
                              cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)

    def test_quarantine_fences_pending_work_through_namespace_import(self):
        from engine import plan_store as store
        from engine._orphan_recovery import quarantine_expired

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = store.connect(store.init_plan_db(str(Path(tmp.name) / "plan.sqlite")))
        self.addCleanup(conn.close)
        with conn:
            conn.execute(
                """INSERT INTO plans
                   (plan_id,plan_version,plan_sha256,plan_md_sha256,total_launches,
                    status,owner_token,lease_expires_at,lease_epoch)
                   VALUES ('p','1','fake','fake',2,'RUNNING','old',?, '1')""",
                (__import__("time").time() + 600,))
            for seq, step in enumerate(("started", "pending")):
                conn.execute(
                    """INSERT INTO plan_steps
                       (plan_id,step_id,seq,route_level,execution_mode,task_type,
                        contract_json,status,launches_cap)
                       VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fixture',
                               '{"dependencies":[]}','PENDING',1)""", (step, seq))
        store.try_start_step(conn, "p", "started", "old", epoch=1, attempt_id="att-1")
        with conn:
            conn.execute("UPDATE plans SET lease_expires_at=1")

        quarantine_expired(conn, "p", 1)

        statuses = {row["step_id"]: row["status"] for row in store.all_steps(conn, "p")}
        self.assertEqual(statuses["started"], "UNCERTAIN")
        self.assertEqual(statuses["pending"], "BLOCKED",
                         "quarantine must fence never-started work too")
        self.assertEqual(store.get_plan(conn, "p")["status"], store.QUARANTINED_PLAN_STATUS)


class NoSourceAliasDuplicates(unittest.TestCase):
    def test_product_code_never_imports_through_src_alias(self):
        """src/ is the single product import root.

        Importing a product module through the ``src.`` alias loads the *same
        files* under a second module name, so ``n02.config`` and
        ``src.n02.config`` become different classes and patches/``isinstance``
        silently stop matching.  There is no supported run configuration that
        needs the alias: every launcher and ``sitecustomize`` put ``src/`` on
        ``sys.path``, and the packages themselves use absolute sibling imports.
        """
        offenders = []
        for path in (ROOT / "src").rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError):  # pragma: no cover - non source
                continue
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                for module in modules:
                    if module == "src" or module.startswith("src."):
                        offenders.append("%s:%s:%s" % (
                            path.relative_to(ROOT).as_posix(), node.lineno, module))
        self.assertEqual(offenders, [], "product modules must not import through the 'src.' "
                                        "alias: %s" % offenders)

    def test_orchestration_uses_one_n02_copy(self):
        from agenthub_orchestration import jobs, local

        self.assertTrue(jobs.controller.__name__.startswith("n02."),
                        jobs.controller.__name__)
        self.assertTrue(local.Config.__module__.startswith("n02."),
                        local.Config.__module__)
        loaded = sorted(k for k in sys.modules if k.startswith("src.n02"))
        self.assertEqual(loaded, [], "duplicate n02 module copies loaded: %s" % loaded)


class BudgetSettlement(unittest.TestCase):
    def test_zero_token_refusal_refunds_daily_debit(self):
        from agenthub_orchestration import dispatch
        from agenthub_workers import trust_policy
        from l01 import bridge

        refunds = []

        @contextmanager
        def fake_admission(**kwargs):
            yield {"root_id": "r", "date": "2026-01-01", "project": "p",
                   "provider": "codex", "model": "m", "attempt_id": "a"}

        result = {"schema": "agenthub.worker-result/1", "status": "BLOCKED",
                  "reason_code": "UNAUTHENTICATED", "launch_started": True,
                  "usage": None, "artifacts": []}
        request = {"project": "p", "client_id": "codex", "model": "m",
                   "operation_kind": "coding", "inputs": [],
                   "expected_artifacts": ["a"], "attempt_id": "a",
                   "task_id": "T", "plan_id": "P", "step_id": "S", "run_id": "R"}
        with patch.object(trust_policy, "daily_admission", fake_admission), \
                patch.object(trust_policy, "refund_daily_debit", refunds.append), \
                patch.object(bridge, "execute_step", return_value=result):
            settled = dispatch.execute_owner_step(request)

        self.assertEqual(len(refunds), 1,
                         "a zero-token pre-inference refusal must refund the daily debit")
        self.assertEqual(settled["daily_billing_disposition"], "NON_BILLABLE_ZERO_TOKEN")

    def test_launch_without_settlement_does_not_refund(self):
        from agenthub_orchestration import dispatch
        from agenthub_workers import trust_policy
        from l01 import bridge

        refunds = []

        @contextmanager
        def fake_admission(**kwargs):
            yield {"root_id": "r"}

        result = {"schema": "agenthub.worker-result/1", "status": "FAILED",
                  "reason_code": "UNKNOWN_REQUIRES_RECONCILE", "launch_started": True,
                  "launch": {"status": "STARTED"}, "usage": None, "artifacts": []}
        request = {"project": "p", "client_id": "codex", "model": "m",
                   "operation_kind": "coding", "inputs": [],
                   "expected_artifacts": ["a"], "attempt_id": "a",
                   "task_id": "T", "plan_id": "P", "step_id": "S", "run_id": "R"}
        with patch.object(trust_policy, "daily_admission", fake_admission), \
                patch.object(trust_policy, "refund_daily_debit", refunds.append), \
                patch.object(bridge, "execute_step", return_value=result):
            dispatch.execute_owner_step(request)

        self.assertEqual(refunds, [], "a confirmed launch must never be refunded")


class WorkflowUncertain(unittest.TestCase):
    def test_write_failure_projects_uncertain_without_replay(self):
        from agenthub_workers import agenthub_mcp

        sdir_tmp = tempfile.TemporaryDirectory(prefix="e01-wf-")
        self.addCleanup(sdir_tmp.cleanup)
        sdir = Path(sdir_tmp.name)
        record = {"run_id": "wf-e01", "status": "RUNNING"}
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir), \
                patch.object(agenthub_mcp, "atomic_write_json", side_effect=OSError("disk full")):
            self.assertFalse(agenthub_mcp._persist_workflow_state(record, sdir))
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir):
            projected = agenthub_mcp._load_workflow_record("wf-e01")
        self.assertEqual(projected["status"], "UNCERTAIN")
        self.assertEqual(projected["reason_code"], "WORKFLOW_STATE_WRITE_FAILED")
        self.assertFalse(projected["replay_allowed"])
        self.assertTrue(projected["reconcile_required"])

    def test_disk_running_row_is_historical_not_live(self):
        from agenthub_workers import agenthub_mcp

        sdir_tmp = tempfile.TemporaryDirectory(prefix="e01-wf-disk-")
        self.addCleanup(sdir_tmp.cleanup)
        sdir = Path(sdir_tmp.name)
        (sdir / "wf-disk.json").write_text(json.dumps(
            {"run_id": "wf-disk", "status": "RUNNING", "host_pid": os.getpid()}),
            encoding="utf-8")
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir):
            projected = agenthub_mcp._load_workflow_record("wf-disk")
        self.assertEqual(projected["status"], "UNCERTAIN")
        self.assertEqual(projected["reason_code"], "WORKFLOW_OWNER_UNVERIFIED")
        self.assertFalse(projected["replay_allowed"])


class SourceDigestStability(unittest.TestCase):
    """Identity must not depend on how git materialized the checkout."""

    def test_crlf_and_lf_trees_hash_the_same(self):
        from agenthub_runtime.version import digest_files

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        lf = base / "lf"
        crlf = base / "crlf"
        for target in (lf, crlf):
            (target / "pkg").mkdir(parents=True)
        (lf / "pkg" / "mod.py").write_bytes(b"a = 1\nb = 2\n")
        (crlf / "pkg" / "mod.py").write_bytes(b"a = 1\r\nb = 2\r\n")
        (lf / "README.md").write_bytes(b"line1\nline2\nline3\n")
        (crlf / "README.md").write_bytes(b"line1\r\nline2\r\nline3\r\n")

        def digest(root):
            files = [(p, p.relative_to(root).as_posix())
                     for p in sorted(root.rglob("*")) if p.is_file()]
            return digest_files(files)["sha256"]

        self.assertEqual(digest(lf), digest(crlf))

    def test_binary_files_stay_byte_exact(self):
        from agenthub_runtime.version import digest_files

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        one = Path(tmp.name) / "a.bin"
        two = Path(tmp.name) / "b.bin"
        one.write_bytes(b"\x00\x01\r\n\x02")
        two.write_bytes(b"\x00\x01\n\x02")
        self.assertNotEqual(digest_files([(one, "a.bin")])["sha256"],
                            digest_files([(two, "b.bin")])["sha256"])

    def test_release_denied_docs_do_not_move_the_digest(self):
        """Audit/archive docs are never shipped, so they must not be identity."""
        from agenthub_runtime.version import source_digest

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for rel in ("src/pkg/__init__.py", "VERSION.json"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x = 1\n", encoding="utf-8")
        before = source_digest(root)["sha256"]
        for rel in ("docs/audit/RUN.md", "docs/internal/NOTES.md", "docs/archive/OLD.md"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("evidence\n", encoding="utf-8")
        self.assertEqual(before, source_digest(root)["sha256"])
        (root / "src" / "pkg" / "more.py").write_text("y = 2\n", encoding="utf-8")
        self.assertNotEqual(before, source_digest(root)["sha256"])


class AcceptanceLedger(unittest.TestCase):
    def test_every_available_contract_resolves(self):
        from tests.a12 import contracts

        unresolved = []
        for name, contract in contracts.CONTRACTS.items():
            if contract.status != contracts.AVAILABLE:
                continue
            if isinstance(contracts.resolve(name), contracts.Contract):
                unresolved.append(name)
        self.assertEqual(unresolved, [],
                         "AVAILABLE contracts must resolve: %s" % unresolved)

    def test_only_unproven_contracts_stay_pending(self):
        from tests.a12 import contracts

        pending = {name for name, c in contracts.CONTRACTS.items()
                   if c.status == contracts.PENDING}
        self.assertEqual(pending, set())
        for name in ("b01.authority_snapshot", "b01.usage_accounting", "b03.async_submit",
                     "b03.session_disconnect", "mcp.entry_parity"):
            self.assertEqual(contracts.CONTRACTS[name].status, contracts.AVAILABLE)


if __name__ == "__main__":
    unittest.main()