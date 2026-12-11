"""Deterministic lifecycle-journal failure injection tests."""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from agenthub_host.state import ReplayJournal, StateError


class MemoryAnchor:
    """Disposable-key anchor; never represents a deployed trust root."""

    def __init__(self, signing_key):
        self.signing_key = signing_key
        self.sequence = 0
        self.head = "0" * 64
        self.fail_append = False
        self.tamper_read = False
        self.tamper_append = False
        self.replay_read = False
        self.last_read = None

    def _envelope(self, journal_id, operation, challenge_nonce):
        now = int(time.time())
        envelope = self.signing_key.sign_envelope({
            "schema": "agenthub.host-replay-anchor/1",
            "journal_id": journal_id,
            "sequence": self.sequence,
            "head": self.head,
            "challenge_nonce": challenge_nonce,
        }, operation=operation, issued_at=now, expires_at=now + 30)
        if (operation == "replay-anchor-head" and self.tamper_read) or (
                operation == "replay-anchor-append" and self.tamper_append):
            envelope["signature"] = "invalid"
        return envelope

    def read_head(self, journal_id, challenge_nonce):
        if self.replay_read and self.last_read is not None:
            return self.last_read
        self.last_read = self._envelope(journal_id, "replay-anchor-head", challenge_nonce)
        return self.last_read

    def compare_and_append(self, journal_id, expected_sequence, expected_head, records,
                           challenge_nonce):
        if self.fail_append:
            raise RuntimeError("injected anchor write failure")
        if (expected_sequence, expected_head) != (self.sequence, self.head):
            raise RuntimeError("injected anchor compare failure")
        for sequence, event_hash in records:
            if sequence != self.sequence + 1:
                raise RuntimeError("non-contiguous anchor append")
            self.sequence, self.head = sequence, event_hash
        return self._envelope(journal_id, "replay-anchor-append", challenge_nonce)


class ReplayJournalReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "journal.sqlite3"

    def journal(self, **kwargs):
        return ReplayJournal(self.path, **kwargs)

    def signed_anchor(self):
        if os.name != "nt":
            self.skipTest("disposable CNG key required to test signed replay-anchor receipts")
        from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue
        now = int(time.time())
        key = CngKeyProvider.provision(
            "disposable-test-" + uuid.uuid4().hex, KeyPurpose.REPLAY_ANCHOR
        )
        self.addCleanup(key.delete_disposable_for_test)
        catalogue = TrustCatalogue([key.trust_record(not_before=now - 30, not_after=now + 3600)])
        return MemoryAnchor(key), catalogue

    def consume(self, journal, launch="l1", service="svc-1"):
        journal.consume("grant-" + launch, "grant-nonce-" + launch, "a" * 64, launch, service)

    def test_lifecycle_is_compare_and_set_and_duplicate_transition_is_rejected(self):
        journal = self.journal()
        self.consume(journal)
        journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        with self.assertRaises(StateError) as duplicate:
            journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        self.assertEqual(duplicate.exception.code, "ILLEGAL_LIFECYCLE_TRANSITION")
        self.assertEqual(journal.get("l1")["state"], "PREPARING")

    def test_signed_fact_envelope_and_lifecycle_state_are_persisted_together(self):
        journal = self.journal()
        self.consume(journal)
        journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        journal.transition("l1", "PREPARED", expected_state="PREPARING", fact_name="resume_permit",
                            fact_envelope={"payload": {"schema": "synthetic"}, "signature": "sig"})
        fact = {"payload": {"schema": "synthetic-launch"}, "signature": "sig-2"}
        journal.transition("l1", "STARTING", expected_state="PREPARED")
        journal.transition("l1", "RUNNING", expected_state="STARTING", fact_name="launch_fact", fact_envelope=fact)
        reopened = ReplayJournal(self.path)
        self.assertEqual(reopened.get("l1")["state"], "RUNNING")
        self.assertEqual(reopened.get_facts("l1"), {"resume_permit": {"payload": {"schema": "synthetic"}, "signature": "sig"}, "launch_fact": fact})
        self.assertTrue(reopened.audit()["valid"])

    def test_fact_without_matching_state_transition_is_rejected(self):
        journal = self.journal()
        self.consume(journal)
        with self.assertRaises(StateError) as caught:
            journal.transition("l1", "RUNNING", expected_state="CONSUMED", fact_sha256="b" * 64)
        self.assertIn(caught.exception.code, {"ILLEGAL_LIFECYCLE_TRANSITION", "LIFECYCLE_FACT_REQUIRED"})

    def test_sqlite_event_write_failure_rolls_back_state_and_fact(self):
        journal = self.journal()
        self.consume(journal)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER fail_event BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'injected'); END")
            db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TRIGGER fail_event")
            db.commit()
        self.assertEqual(journal.get("l1")["state"], "CONSUMED")
        self.assertEqual(journal.get_facts("l1"), {})
        self.assertTrue(journal.audit()["valid"])

    def test_restart_marks_all_inflight_states_unknown_without_releasing_grant(self):
        journal = self.journal()
        self.consume(journal)
        journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        journal.transition("l1", "PREPARED", expected_state="PREPARING", fact_name="resume_permit",
                            fact_envelope={"payload": {}, "signature": "sig"})
        self.assertEqual(journal.recover("svc-2"), ["l1"])
        self.assertEqual(journal.get("l1")["state"], "UNKNOWN")
        with self.assertRaises(StateError):
            journal.transition("l1", "PREPARING", expected_state="CONSUMED")
        with self.assertRaises(StateError):
            journal.consume("grant-l1", "fresh-nonce", "a" * 64, "l2", "svc-2")

    def test_dispatch_nonce_survives_reopen_and_capacity_never_evicts_live_nonce(self):
        anchor, catalogue = self.signed_anchor()
        journal = self.journal(anchor=anchor, anchor_catalogue=catalogue,
                               journal_id="host-1", nonce_capacity=1)
        self.assertTrue(journal.production_anchored)
        journal.burn_dispatch_nonce("nonce-1", 150, "svc-1", now=100)
        with self.assertRaises(StateError) as full:
            journal.burn_dispatch_nonce("nonce-2", 150, "svc-1", now=100)
        self.assertEqual(full.exception.code, "DISPATCH_NONCE_CAPACITY")
        reopened = ReplayJournal(self.path, anchor=anchor, anchor_catalogue=catalogue,
                                 journal_id="host-1", nonce_capacity=1)
        with self.assertRaises(StateError) as replay:
            reopened.burn_dispatch_nonce("nonce-1", 150, "svc-1", now=101)
        self.assertEqual(replay.exception.code, "DISPATCH_NONCE_REPLAYED")
        self.assertEqual(reopened._nonce_count(), 1)

    def test_nonce_expiry_frees_active_capacity_but_never_allows_nonce_reuse(self):
        journal = self.journal(nonce_capacity=1)
        journal.burn_dispatch_nonce("nonce-1", 150, "svc-1", now=100)
        journal.burn_dispatch_nonce("nonce-2", 250, "svc-1", now=151)
        with self.assertRaises(StateError) as replay:
            journal.burn_dispatch_nonce("nonce-1", 200, "svc-1", now=151)
        self.assertEqual(replay.exception.code, "DISPATCH_NONCE_REPLAYED")

    def test_external_anchor_mismatch_blocks_stale_database_snapshot(self):
        anchor, catalogue = self.signed_anchor()
        journal = self.journal(anchor=anchor, anchor_catalogue=catalogue, journal_id="host-1")
        snapshot = Path(self.temp.name) / "snapshot.sqlite3"
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(snapshot)) as dst:
            src.backup(dst)
        self.consume(journal)
        with closing(sqlite3.connect(snapshot)) as src, closing(sqlite3.connect(self.path)) as dst:
            src.backup(dst)
        with self.assertRaises(StateError) as rollback:
            ReplayJournal(self.path, anchor=anchor, anchor_catalogue=catalogue,
                          journal_id="host-1")
        self.assertEqual(rollback.exception.code, "HOST_REPLAY_ANCHOR_MISMATCH")

    def test_anchor_append_failure_rolls_back_local_state(self):
        anchor, catalogue = self.signed_anchor()
        journal = self.journal(anchor=anchor, anchor_catalogue=catalogue, journal_id="host-1")
        anchor.fail_append = True
        with self.assertRaises(StateError) as failed:
            self.consume(journal)
        self.assertEqual(failed.exception.code, "HOST_REPLAY_ANCHOR_WRITE_FAILED")
        self.assertEqual(anchor.sequence, 0)
        self.assertFalse(journal.audit()["valid"] is False)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

    def test_unsigned_anchor_reply_and_missing_anchor_catalogue_fail_closed(self):
        with self.assertRaises(StateError) as missing_catalogue:
            self.journal(anchor=object(), journal_id="host-1")
        self.assertEqual(missing_catalogue.exception.code, "HOST_REPLAY_ANCHOR_TRUST_REQUIRED")
        anchor, catalogue = self.signed_anchor()
        anchor.tamper_read = True
        with self.assertRaises(StateError) as invalid_signature:
            self.journal(anchor=anchor, anchor_catalogue=catalogue, journal_id="host-1")
        self.assertEqual(invalid_signature.exception.code,
                         "HOST_REPLAY_ANCHOR_SIGNATURE_INVALID")

    def test_invalid_append_receipt_rolls_back_local_state(self):
        anchor, catalogue = self.signed_anchor()
        journal = self.journal(anchor=anchor, anchor_catalogue=catalogue, journal_id="host-1")
        anchor.tamper_append = True
        with self.assertRaises(StateError) as invalid_receipt:
            self.consume(journal)
        self.assertEqual(invalid_receipt.exception.code,
                         "HOST_REPLAY_ANCHOR_SIGNATURE_INVALID")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

    def test_replayed_signed_anchor_head_is_rejected_by_fresh_challenge(self):
        anchor, catalogue = self.signed_anchor()
        journal = self.journal(anchor=anchor, anchor_catalogue=catalogue, journal_id="host-1")
        anchor.replay_read = True
        with self.assertRaises(StateError) as replay:
            self.consume(journal)
        self.assertEqual(replay.exception.code, "HOST_REPLAY_ANCHOR_RESPONSE_INVALID")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
