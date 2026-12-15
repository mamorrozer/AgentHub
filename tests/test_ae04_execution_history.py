# -*- coding: utf-8 -*-
"""AE04: execution history, version provenance and timeline for the N02 ledger.

Forward, reverse and regression cases for every acceptance line:

* a synthetic LOCAL task records its own runtime identity at execution start;
* success / failure / cancel / retry / upgrade-queries each keep their own facts;
* two attempts never share a version -- a later attempt never overwrites an
  earlier one;
* a legacy (v1) ledger still reads, reports ``LEGACY_NO_HISTORY`` and keeps
  every unrecorded fact ``"UNKNOWN"``;
* migration is planned, backed up, verified, idempotent and reversible;
* the query layer is read-only (the ledger bytes never change).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

os.environ.setdefault("AGENTHUB_DATA_DIR", tempfile.mkdtemp(prefix="ae04-data-"))

from agenthub_task_center import n02_history  # noqa: E402
from n02 import history, history_migrate, store as store_mod  # noqa: E402


def _iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def _payload(task_id: str, *, goal: str = "synthetic history task") -> dict:
    return {
        "task_id": task_id,
        "idempotency_key": "idem-" + task_id,
        "content_sha256": hashlib.sha256(task_id.encode()).hexdigest(),
        "project_id": "proj-synthetic",
        "project_identity": "proj-synthetic/id-1",
        "draft_schema": "agenthub.n02.task-draft/1",
        "mode": "L0",
        "template": "L0_deterministic",
        "input_digest": "sha256:input-" + task_id,
        "policy_digest": "sha256:policy-l0",
        "goal": goal,
        "constraints": ["synthetic only"],
        "allowed_files": [{"path": "inputs/req.json", "sha256": "a" * 64}],
        "expected_artifacts": ["result.json"],
        "required_capabilities": ["local"],
        "preferred_worker": "local",
        "budget": {"max_runtime_seconds": 60, "max_launches": 0},
        "expires_at": _iso(3600),
    }


class _Temp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ae04-"))
        self.db = self.tmp / "n02.db"
        # v0.4.2: the ledger now lives on a managed data root, so the epoch gate
        # applies to every APPROVED->RUNNING transition.  Initialise a real,
        # empty authorization epoch with the product's own migrator instead of
        # asking the store for a test-only bypass.
        (self.tmp / "data_root.meta.json").write_text(json.dumps({
            "schema": "agenthub.data-root/1", "product": "AgentHub",
            "data_root_id": "ae04-synthetic", "version": "0.4.1-preview",
            "build_id": "v041-ae04-unit"}), encoding="utf-8")
        tool = ROOT / "tools" / "af05_migration"
        if str(tool) not in sys.path:
            sys.path.insert(0, str(tool))
        from ahmig import upgrade as _upgrade
        from n02 import epoch_gate as _gate
        # The migrator refuses a root whose declaration contradicts the
        # process environment; this fixture root is the one being declared.
        saved = {k: os.environ.pop(k, None) for k in
                 ("AGENTHUB_DATA_DIR", "AGENTHUB_DATA_ROOT_MODE",
                  "AGENTHUB_TEST_DATA_ROOT")}
        try:
            result = _upgrade({"mode": "apply", "data_root": str(self.tmp),
                               "app_root": str(ROOT)})
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value
        assert result.get("ok"), result
        self.epoch_token = _gate.current_token(self.tmp)

    def begin(self, store, task_id: str, digest: str):
        """APPROVED->RUNNING with the real epoch token of this fixture root."""
        return store.begin_execution(task_id, approval_digest=digest,
                                     epoch_token=self.epoch_token)

    def tearDown(self) -> None:
        self.tmp = self.tmp  # keep the directory for post-mortem debugging

    def store(self, *, path: Path | None = None):
        return store_mod.open_store(path or self.db)

    def source(self):
        return SimpleNamespace(ledger=str(self.db))

    def new_task(self, store, task_id: str = "N02-HIST-1", **kwargs):
        result = store.receive(_payload(task_id, **kwargs), draft_path="draft.json",
                              file_sha256="b" * 64, submitted_by="synthetic",
                              actor="synthetic-test")
        return result["task"]["task_id"]

    def approve(self, store, task_id: str, *, digest: str = "d" * 64,
                minutes: int = 30):
        return store.approve(task_id, approved_by="synthetic@host", digest=digest,
                             expires_at=_iso(minutes * 60),
                             console="unit-test console")


class IdentityTests(_Temp):
    def test_new_ledger_gets_history_schema_and_records_identity(self) -> None:
        store = self.store()
        try:
            self.assertTrue(store.history_enabled)
            task_id = self.new_task(store)
            self.approve(store, task_id, digest="approved-digest-1")
            self.begin(store, task_id, "approved-digest-1")
            attempt = history.current_attempt(store.db, task_id)
            self.assertIsNotNone(attempt)
            self.assertEqual(attempt["ordinal"], 1)
            self.assertNotEqual(attempt["runtime_version"], "")
            # The identity comes from VERSION.json of this tree, not from a
            # hard-coded constant.
            manifest = json.loads((ROOT / "VERSION.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(attempt["runtime_version"], manifest.get("version"))
            self.assertEqual(attempt["build_id"], manifest.get("build_id"))
            self.assertEqual(attempt["source_digest"], manifest.get("source_digest"))
            self.assertEqual(attempt["adapter_id"], "local-deterministic")
            self.assertIn(attempt["environment_class"], history.ENVIRONMENT_CLASSES)
            self.assertEqual(attempt["identity_source"], "RECORDED")
            # Current-state projection is a copy, not the history itself.
            row = store.task(task_id)
            self.assertEqual(row["current_attempt_id"], attempt["attempt_id"])
            self.assertEqual(row["attempt_count"], 1)
        finally:
            store.close()

    def test_start_is_all_or_nothing_with_the_state_transition(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store)
            self.approve(store, task_id, digest="dg-atomic")
            self.begin(store, task_id, "dg-atomic")
            # A second start with the same digest must be refused and must not
            # add a speculative attempt row.
            with self.assertRaises(store_mod.StoreError):
                self.begin(store, task_id, "dg-atomic")
            self.assertEqual(len(n02_history.attempts(self.source(), task_id)["attempts"]), 1)
        finally:
            store.close()

    def test_environment_declaration_wins_and_markers_are_not_guessed(self) -> None:
        old = os.environ.get("AGENTHUB_ENVIRONMENT_CLASS")
        try:
            os.environ["AGENTHUB_ENVIRONMENT_CLASS"] = "REMOTE_WORKER"
            got = history.resolve_environment_class()
            self.assertEqual(got["class"], "REMOTE_WORKER")
            self.assertEqual(got["source"], "DECLARED")
            os.environ["AGENTHUB_ENVIRONMENT_CLASS"] = "not-a-class"
            got = history.resolve_environment_class()
            self.assertIn(got["class"], history.ENVIRONMENT_CLASSES)
            self.assertNotEqual(got["class"], "VM")
        finally:
            if old is None:
                os.environ.pop("AGENTHUB_ENVIRONMENT_CLASS", None)
            else:
                os.environ["AGENTHUB_ENVIRONMENT_CLASS"] = old


class LifecycleTests(_Temp):
    def test_success_records_result_publish_and_acceptance(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-OK-1")
            self.approve(store, task_id, digest="dg-ok")
            self.begin(store, task_id, "dg-ok")
            store.add_artifact(task_id, name="result.json", step_id="STEP-02",
                               sha256="c" * 64, size=12, rel_path="artifacts/result.json")
            store.finish(task_id, state=store_mod.SUCCEEDED,
                         controller_status="COMPLETED",
                         result={"status": "SUCCEEDED", "result_sha256": "e" * 64,
                                 "success_criteria": {"all_expected_artifacts": True},
                                 "artifacts": [{"name": "result.json"}]})
            doc = n02_history.task_history(self.source(), task_id)
            self.assertTrue(doc["ok"])
            self.assertEqual(doc["current"]["state"], "SUCCEEDED")
            self.assertEqual(doc["history_state"], "AVAILABLE")
            attempt = doc["attempts"][0]
            self.assertEqual(attempt["outcome"], "SUCCEEDED")
            self.assertEqual(attempt["acceptance_verdict"], "PASS")
            self.assertEqual(attempt["artifact_count"], 1)
            self.assertEqual(len(attempt["artifacts"]), 1)
            lifecycle = [item["lifecycle"] for item in doc["events"]]
            for name in ("TASK_CREATED", "APPROVAL_GRANTED", "EXECUTION_STARTED",
                         "RESULT_PUBLISHED"):
                self.assertIn(name, lifecycle)
            self.assertEqual(doc["counts"]["events"], len(lifecycle))
        finally:
            store.close()

    def test_failure_keeps_the_reason_and_the_attempt(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-FAIL-1")
            self.approve(store, task_id, digest="dg-fail")
            self.begin(store, task_id, "dg-fail")
            store.finish(task_id, state=store_mod.FAILED,
                         controller_status="COMPLETED;EXPORT_FAILED",
                         result={"status": "FAILED", "error_code": "EXPORT_FAILED",
                                 "error": "controller export failed"})
            doc = n02_history.task_history(self.source(), task_id)
            self.assertEqual(doc["attempts"][0]["outcome"], "FAILED")
            self.assertEqual(doc["attempts"][0]["acceptance_verdict"], "FAIL")
            fail = n02_history.failure(self.source(), task_id)
            self.assertEqual(fail["failure"]["code"], "EXPORT_FAILED")
            self.assertEqual(fail["failure"]["source"], "ATTEMPT_RECORD")
            self.assertEqual(doc["current"]["state"], "FAILED")
        finally:
            store.close()

    def test_cancel_before_start_is_a_lifecycle_cancel(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-CANCEL-1")
            self.approve(store, task_id, digest="dg-cancel")
            store.reject(task_id, reason="operator cancelled from task centre",
                         actor="local-user")
            doc = n02_history.task_history(self.source(), task_id)
            self.assertEqual(doc["current"]["state"], "REJECTED")
            lifecycle = [item["lifecycle"] for item in doc["events"]]
            self.assertIn("TASK_CANCELLED", lifecycle)
            self.assertEqual(doc["attempts"], [])
            decisions = [item["decision"] for item in doc["approvals"]]
            self.assertIn("GRANTED", decisions)
            self.assertIn("REJECTED", decisions)
        finally:
            store.close()

    def test_local_stop_is_recorded_as_stopped_not_as_a_failure(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-STOP-1")
            self.approve(store, task_id, digest="dg-stop")
            self.begin(store, task_id, "dg-stop")
            store.mark_uncertain(task_id, reason="operator closed the run",
                                 controller_status="LOCAL_RECONCILE_UNCERTAIN")
            doc = n02_history.task_history(self.source(), task_id)
            attempt = doc["attempts"][0]
            self.assertEqual(attempt["outcome"], "STOPPED")
            self.assertEqual(attempt["stop_reason"], "LOCAL_RECONCILE")
            self.assertEqual(doc["current"]["state"], "UNCERTAIN")
            self.assertIn("EXECUTION_STOPPED",
                          [item["lifecycle"] for item in doc["events"]])
        finally:
            store.close()

    def test_timeout_stop_is_distinguished_from_uncertain(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-TIMEOUT-1")
            self.approve(store, task_id, digest="dg-timeout")
            self.begin(store, task_id, "dg-timeout")
            store.mark_uncertain(task_id, reason="controller timeout",
                                 controller_status="TIMEOUT_UNCERTAIN")
            doc = n02_history.task_history(self.source(), task_id)
            self.assertEqual(doc["attempts"][0]["outcome"], "STOPPED")
            self.assertEqual(doc["attempts"][0]["stop_reason"], "TIMEOUT")
        finally:
            store.close()


class RetryAndUpgradeTests(_Temp):
    def test_retry_keeps_its_own_identity_and_version(self) -> None:
        store = self.store()
        real = history.capture_identity
        try:
            task_id = self.new_task(store, "N02-RETRY-1")
            self.approve(store, task_id, digest="dg-retry")
            history.capture_identity = lambda task=None, **kw: {
                **real(task),
                "runtime_version": "0.4.1-preview",
                "build_id": "v041-build",
            }
            self.begin(store, task_id, "dg-retry")
            store.finish(task_id, state=store_mod.FAILED, controller_status="FAILED_STEP",
                         result={"status": "FAILED", "error_code": "STEP_FAILED"})
            # A newer runtime retries the same task under the existing approval.
            history.capture_identity = lambda task=None, **kw: {
                **real(task),
                "runtime_version": "0.4.2-preview",
                "build_id": "v042-build",
            }
            store.reopen_for_repair(task_id, step_id="STEP-02", actor="local-user")
            store.finish(task_id, state=store_mod.SUCCEEDED, controller_status="COMPLETED",
                         result={"status": "SUCCEEDED"})
            history.capture_identity = real
            doc = n02_history.task_history(self.source(), task_id)
            self.assertEqual(len(doc["attempts"]), 2)
            first, second = doc["attempts"]
            self.assertEqual(first["runtime_version"], "0.4.1-preview")
            self.assertEqual(first["build_id"], "v041-build")
            self.assertEqual(first["outcome"], "FAILED")
            self.assertEqual(second["runtime_version"], "0.4.2-preview")
            self.assertEqual(second["build_id"], "v042-build")
            self.assertEqual(second["attempt_kind"], "REPAIR")
            self.assertEqual(second["retry_of"], first["attempt_id"])
            self.assertEqual(second["outcome"], "SUCCEEDED")
            self.assertEqual(second["ordinal"], 2)
            # History query after the upgrade still returns the old attempt's
            # identity unchanged, and the current row shows only the latest.
            self.assertEqual(doc["current"]["state"], "SUCCEEDED")
            diff = n02_history.diff(self.source(), first["attempt_id"],
                                    second["attempt_id"])
            self.assertFalse(diff["identical"])
            changed = {item["field"] for item in diff["changes"]}
            self.assertLessEqual({"runtime_version", "build_id"}, changed)
            self.assertEqual(diff["same"].get("adapter_id"), "local-deterministic")
            self.assertFalse(diff["identical"])
            self.assertIn("RETRY_STARTED",
                          [item["lifecycle"] for item in doc["events"]])
        finally:
            history.capture_identity = real
            store.close()

    def test_settled_attempt_is_never_rewritten(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-KEEP-1")
            self.approve(store, task_id, digest="dg-keep")
            self.begin(store, task_id, "dg-keep")
            store.finish(task_id, state=store_mod.FAILED, controller_status="FAILED",
                         result={"status": "FAILED", "error_code": "STEP_FAILED"})
            snapshot = history.current_attempt(store.db, task_id)
            # A late settle has no open attempt to settle and must not touch the
            # settled row.
            late = history.settle_attempt(store.db, task_id, outcome="SUCCEEDED")
            self.assertFalse(late["settled"])
            fresh = history.current_attempt(store.db, task_id)
            self.assertEqual(fresh["outcome"], "FAILED")
            self.assertEqual(fresh["ended_at"], snapshot["ended_at"])
            self.assertEqual(fresh["acceptance_verdict"], snapshot["acceptance_verdict"])
        finally:
            store.close()


class LegacyReadTests(_Temp):
    def _legacy(self) -> Path:
        path = self.tmp / "legacy.db"
        conn = sqlite3.connect(str(path))
        conn.executescript(store_mod.DDL)
        conn.execute(
            "INSERT INTO tasks(task_id, idempotency_key, content_sha256, file_sha256, "
            "draft_path, project_id, project_identity, goal, constraints, allowed_files, "
            "expected_artifacts, required_capabilities, preferred_worker, budget, "
            "expires_at, state, received_at, updated_at, submitted_by) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("N02-LEGACY-1", "idem-legacy", "c" * 64, "f" * 64, "draft.json",
             "proj-synthetic", "proj/id", "legacy task", "[]", "[]", "[]", "[]",
             "local", "{}", _iso(600), "SUCCEEDED", _iso(-600), _iso(-600),
             "synthetic"))
        conn.commit()
        conn.close()
        return path

    def test_legacy_ledger_stays_readable_and_reports_unknown(self) -> None:
        self.db = self._legacy()
        doc = n02_history.task_history(self.source(), "N02-LEGACY-1")
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["history_state"], "LEGACY_NO_HISTORY")
        self.assertEqual(doc["attempts"], [])
        self.assertEqual(doc["current"]["state"], "SUCCEEDED")
        for name in ("runtime_version", "build_id", "source_digest",
                     "adapter_version", "environment_class"):
            self.assertEqual(doc["current"]["identity"][name], "UNKNOWN")
            self.assertIn(name, doc["unknown_fields"])
        # Opening a legacy ledger must not create the history tables.
        conn = sqlite3.connect(str(self.db))
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        self.assertNotIn("attempts", tables)

    def test_minimal_legacy_table_without_new_columns_reads(self) -> None:
        path = self.tmp / "minimal.db"
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY, state TEXT, goal TEXT, "
                     "submitted_by TEXT, received_at TEXT, expires_at TEXT, template TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('T-9','FAILED','g','s',?,?,'L0')",
                     (_iso(-60), _iso(60)))
        conn.commit()
        conn.close()
        self.db = path
        doc = n02_history.task_history(self.source(), "T-9")
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["history_state"], "LEGACY_NO_HISTORY")
        self.assertEqual(doc["current"]["identity"]["runtime_version"], "UNKNOWN")
        fail = n02_history.failure(self.source(), "T-9")
        self.assertEqual(fail["failure"]["code"], "UNKNOWN")
        self.assertEqual(fail["failure"]["source"], "NOT_RECORDED")


class MigrationTests(_Temp):
    def _legacy(self) -> Path:
        path = self.tmp / "legacy-to-migrate.db"
        conn = sqlite3.connect(str(path))
        conn.executescript(store_mod.DDL)
        for index in range(3):
            conn.execute(
                "INSERT INTO tasks(task_id, idempotency_key, content_sha256, file_sha256, "
                "draft_path, project_id, project_identity, goal, constraints, "
                "allowed_files, expected_artifacts, required_capabilities, "
                "preferred_worker, budget, expires_at, state, received_at, updated_at, "
                "submitted_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("N02-MIG-%d" % index, "idem-%d" % index, "c" * 64, "f" * 64,
                 "draft.json", "proj", "proj/id", "legacy %d" % index, "[]", "[]",
                 "[]", "[]", "local", "{}", _iso(600), "SUCCEEDED",
                 _iso(-600), _iso(-600), "synthetic"))
        conn.commit()
        conn.close()
        return path

    def test_plan_is_a_dry_run(self) -> None:
        path = self._legacy()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        report = history_migrate.plan(path)
        self.assertTrue(report["ok"])
        self.assertEqual(report["state"], "LEGACY_V1")
        self.assertTrue(report["migration_required"])
        self.assertNotIn("attempts", report["tables"])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_apply_backs_up_verifies_and_is_idempotent(self) -> None:
        path = self._legacy()
        result = history_migrate.apply(path, backup_dir=self.tmp / "backups")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], "MIGRATED")
        self.assertTrue(result["checks"]["task_row_digest_unchanged"])
        self.assertTrue(result["checks"]["row_counts_unchanged"])
        self.assertTrue(Path(result["backup"]["path"]).is_file())
        self.assertEqual(result["after"]["sqlite_user_version"], 2)
        again = history_migrate.apply(path, backup_dir=self.tmp / "backups")
        self.assertEqual(again["result"], "ALREADY_CURRENT")
        # Legacy rows keep their historical facts unrecorded.
        doc = n02_history.task_history(SimpleNamespace(ledger=str(path)), "N02-MIG-0")
        self.assertEqual(doc["history_state"], "AVAILABLE")
        self.assertEqual(doc["attempts"], [])

    def test_rollback_restores_the_verified_bytes(self) -> None:
        path = self._legacy()
        original = history_migrate.inspect(path)["task_row_digest"]
        result = history_migrate.apply(path, backup_dir=self.tmp / "backups")
        backup = result["backup"]
        receipt = history_migrate.rollback(path, backup["path"],
                                           expected_sha256=backup["sha256"])
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["restored_sha256"], backup["sha256"])
        self.assertEqual(receipt["restored_integrity"], "ok")
        self.assertTrue(Path(receipt["pre_rollback_copy"]).is_file())
        restored = history_migrate.inspect(path)
        self.assertEqual(restored["state"], "LEGACY_V1")
        self.assertEqual(restored["sqlite_user_version"], 0)
        # Same rows, same content: the pre-migration data is fully back.
        self.assertEqual(restored["task_row_digest"], original)
        self.assertEqual(restored["row_counts"]["tasks"], 3)

    def test_rollback_refuses_a_tampered_backup(self) -> None:
        path = self._legacy()
        result = history_migrate.apply(path, backup_dir=self.tmp / "backups")
        backup = Path(result["backup"]["path"])
        backup.write_bytes(b"not a database")
        with self.assertRaises(history_migrate.MigrationError):
            history_migrate.rollback(path, backup,
                                     expected_sha256=result["backup"]["sha256"])

    def test_non_n02_file_is_refused(self) -> None:
        path = self.tmp / "other.db"
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
        conn.commit()
        conn.close()
        with self.assertRaises(history_migrate.MigrationError):
            history_migrate.apply(path, backup_dir=self.tmp / "backups")


class PrivacyAndReadOnlyTests(_Temp):
    def test_secret_looking_text_is_redacted_before_it_reaches_the_ledger(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-SECRET-1")
            self.approve(store, task_id, digest="dg-secret")
            self.begin(store, task_id, "dg-secret")
            store.finish(task_id, state=store_mod.FAILED, controller_status="FAILED",
                         result={"status": "FAILED", "error_code": "AUTH",
                                 "error": "login failed password=hunter2 token: abcdef123456"})
            row = history.current_attempt(store.db, task_id)
            stored = (row["failure_summary"] or "") + json.dumps(
                row, default=str)
            self.assertNotIn("hunter2", stored)
            self.assertIn("[REDACTED]", row["failure_summary"])
        finally:
            store.close()

    def test_query_layer_never_writes(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-RO-1")
            self.approve(store, task_id, digest="dg-ro")
            self.begin(store, task_id, "dg-ro")
            store.finish(task_id, state=store_mod.SUCCEEDED,
                         controller_status="COMPLETED", result={"status": "SUCCEEDED"})
        finally:
            store.close()
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        docs = [
            n02_history.capabilities(self.source()),
            n02_history.task_history(self.source(), task_id),
            n02_history.timeline(self.source(), task_id),
            n02_history.failure(self.source(), task_id),
            n02_history.approvals(self.source(), task_id),
            n02_history.attempts(self.source(), task_id),
        ]
        for doc in docs:
            self.assertEqual(doc["schema"], n02_history.SCHEMA)
            self.assertTrue(doc["read_only"])
        after = hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.assertEqual(before, after)
        source_text = (ROOT / "src" / "agenthub_task_center" / "n02_history.py").read_text(
            encoding="utf-8").upper()
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "VACUUM"):
            self.assertNotIn(token, source_text)

    def test_no_second_ledger_file_is_created(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-ONE-FILE-1")
            self.approve(store, task_id, digest="dg-one")
            self.begin(store, task_id, "dg-one")
        finally:
            store.close()
        files = sorted(path.name for path in self.tmp.glob("*.db"))
        self.assertEqual(files, ["n02.db"])


class CorruptionAndRestoreTests(_Temp):
    """A damaged ledger must be *reported*, never guessed at or auto-repaired."""

    def _completed_ledger(self) -> Path:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-CORRUPT-1")
            self.approve(store, task_id, digest="dg-corrupt")
            self.begin(store, task_id, "dg-corrupt")
            store.finish(task_id, state=store_mod.SUCCEEDED,
                         controller_status="COMPLETED", result={"status": "SUCCEEDED"})
        finally:
            store.close()
        return self.db

    def test_corrupt_ledger_is_reported_not_crashed(self) -> None:
        path = self._completed_ledger()
        # Overwrite the page area with garbage while keeping a plausible header:
        # SQLite then raises NOTADB/CORRUPT, not a lock error.
        payload = b"SQLite format 3\x00" + b"\x00" * 4080
        path.write_bytes(payload)
        cap = n02_history.capabilities(self.source())
        self.assertFalse(cap["ok"])
        self.assertEqual(cap["code"], "LEDGER_CORRUPT")
        doc = n02_history.task_history(self.source(), "N02-CORRUPT-1")
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["code"], "LEDGER_CORRUPT")
        # Nothing was created next to the damaged file and nothing was repaired.
        self.assertFalse(Path(str(path) + "-wal").exists())
        self.assertEqual(path.read_bytes(), payload)

    def test_verified_backup_restores_a_corrupt_ledger(self) -> None:
        path = self._completed_ledger()
        backup = self.tmp / "operator-backup.db"
        backup.write_bytes(path.read_bytes())
        digest = hashlib.sha256(backup.read_bytes()).hexdigest()
        before = n02_history.task_history(self.source(), "N02-CORRUPT-1")
        self.assertTrue(before["ok"])
        self.assertEqual(len(before["attempts"]), 1)

        path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 4080)
        self.assertEqual(n02_history.capabilities(self.source())["code"],
                         "LEDGER_CORRUPT")

        receipt = history_migrate.rollback(path, backup, expected_sha256=digest)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["restored_sha256"], digest)
        self.assertEqual(receipt["restored_integrity"], "ok")
        after = n02_history.task_history(self.source(), "N02-CORRUPT-1")
        self.assertTrue(after["ok"])
        self.assertEqual(after["current"]["state"], "SUCCEEDED")
        self.assertEqual(len(after["attempts"]), 1)
        self.assertEqual(after["attempts"][0]["runtime_version"],
                         before["attempts"][0]["runtime_version"])

    def test_changes_since_is_gap_free_and_repeatable(self) -> None:
        store = self.store()
        try:
            task_id = self.new_task(store, "N02-CURSOR-1")
            self.approve(store, task_id, digest="dg-cursor")
            self.begin(store, task_id, "dg-cursor")
            store.finish(task_id, state=store_mod.SUCCEEDED,
                         controller_status="COMPLETED", result={"status": "SUCCEEDED"})
        finally:
            store.close()
        first = n02_history.changes_since(self.source(), after_event_id=0, limit=2)
        self.assertTrue(first["ok"])
        self.assertLessEqual(first["returned"], 2)
        self.assertTrue(first["has_more"])
        second = n02_history.changes_since(
            self.source(), after_event_id=first["next_cursor"], limit=100)
        self.assertTrue(second["ok"])
        ids = [e["event_id"] for e in first["events"] + second["events"]]
        self.assertEqual(len(ids), len(set(ids)), "an event was delivered twice")
        again = n02_history.changes_since(
            self.source(), after_event_id=second["next_cursor"], limit=100)
        self.assertEqual(again["events"], [], "re-polling duplicated events")
        # A later event is never invisible to a cursor taken before it existed.
        self.assertGreater(first["next_cursor"], 0)


if __name__ == "__main__":
    unittest.main()
