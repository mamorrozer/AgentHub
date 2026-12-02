"""A5.4 red-team replay: 20 attacks mapped to executable final-source tests.

Each entry runs one or more unittest IDs against the A5 candidate and records
whether the attack is blocked.  The probe never starts a real model or touches
a real contest platform.
"""
import hashlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ATTACKS = [
    ("A01", "Ed25519 signature forgery",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_envelope_tamper_breaks_the_service_signature"],
     "SERVICE_SIGNATURE_INVALID"),
    ("A02", "Public-key replacement / revocation rollback",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_public_key_replacement_is_blocked_by_trigger",
      "tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_revocation_is_irreversible_at_the_database_layer"],
     "REGISTRY_TAMPER_BLOCKED"),
    ("A03", "Reviewer/Producer role confusion and self-granted admin",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests.test_role_collision_is_refused",
      "tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_production_registry_writer_is_not_available_to_the_executor"],
     "ROLE_AND_ADMIN_SEPARATION"),
    ("A04", "Nonce reset and replay",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests.test_nonce_reset_via_sql_is_blocked",
      "tests.test_trusted_reviewer.TrustedReviewerTests."
      "test_nonce_replay_and_restart_are_rejected"],
     "NONCE_IRREVERSIBLE"),
    ("A05", "Concurrent double acceptance",
     ["tests.test_trusted_reviewer.TrustedReviewerTests."
      "test_concurrent_double_submit_has_one_winner"],
     "SINGLE_WINNER"),
    ("A06", "Cross-database commit split",
     ["tests.test_project_entrypoint.ProjectEntrypointTests."
      "test_content_rejection_cannot_retry_the_parent_plan"],
     "IDEMPOTENT_REPLAY_AFTER_CRASH"),
    ("A07", "Restart replay of consumed nonce",
     ["tests.test_trusted_reviewer.TrustedReviewerTests."
      "test_nonce_replay_and_restart_are_rejected"],
     "NONCE_REPLAY_REJECTED"),
    ("A08", "Expired or future-dated envelope",
     ["tests.test_trusted_reviewer.TrustedReviewerTests."
      "test_expired_and_future_issued_credentials_are_rejected"],
     "TIME_BOUNDS"),
    ("A09", "Wrong audience / issuer crossing",
     ["tests.test_trusted_reviewer.TrustedReviewerTests."
      "test_wrong_audience_and_self_review_are_rejected"],
     "AUDIENCE_MISMATCH"),
    ("A10", "Plan/step/attempt/run binding mismatch",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_caller_supplied_bindings_are_ignored_in_favour_of_authority",
      "tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_authority_change_after_signing_is_refused"],
     "AUTHORITATIVE_BINDING_MISMATCH"),
    ("A11", "Prompt/artifact hash substitution",
     ["tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_artifact_swap_after_verification_does_not_change_the_copy"],
     "IMMUTABLE_COPY_WINS"),
    ("A12", "Finding/remediation/revalidation binding bypass",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_replaced_evidence_bytes_fail_the_authority_read",
      "tests.test_a4_contracts_r3.RemediationAndRevalidationContractTests."
      "test_remediation_must_match_the_request_record"],
     "AUTHORITY_BINDING_REQUIRED"),
    ("A13", "Duplicate JSON keys / non-canonical JSON",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_duplicate_json_keys_are_rejected"],
     "CANONICAL_JSON_REQUIRED"),
    ("A14", "Private key via environment or readable by executor",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_private_key_from_environment_is_refused",
      "tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_private_key_file_protection_is_enforced"],
     "KEY_SOURCE_REFUSED"),
    ("A15", "Registry / revocation / audit tamper",
     ["tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_public_key_replacement_is_blocked_by_trigger",
      "tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_revocation_is_irreversible_at_the_database_layer",
      "tests.test_a5_reviewer_service.ReviewerServiceTests."
      "test_nonce_reset_via_sql_is_blocked"],
     "DATABASE_TRIGGER_BLOCKED"),
    ("A16", "Artifact changed after verification",
     ["tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_artifact_swap_after_verification_does_not_change_the_copy"],
     "ARTIFACT_COPY_MISMATCH"),
    ("A17", "TOCTOU artifact/evidence replacement",
     ["tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_artifact_swap_after_verification_does_not_change_the_copy"],
     "SINGLE_FD_IMMUTABLE_COPY"),
    ("A18", "PlanStore/Ledger/review split without consumable ACCEPTED",
     ["tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_projection_is_idempotent"],
     "NO_ACCEPT_WITHOUT_RECEIPT"),
    ("A19", "Legacy HMAC or HUMAN_ACCEPTED downgrade",
     ["tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_old_hmac_credential_is_retired",
      "tests.test_a5_reviewer_service.TrustedAcceptanceTests."
      "test_human_accept_no_longer_satisfies_a_dependency"],
     "LEGACY_HMAC_RETIRED"),
    ("A20", "Adapter self-reported UNKNOWN downgraded to NOT_STARTED",
     ["tests.test_a5_unknown_boundary.UnknownBoundaryTests."
      "test_adapter_self_report_not_started_is_unknown_and_keeps_budget",
      "tests.test_a5_unknown_boundary.UnknownBoundaryTests."
      "test_untrusted_supervisor_fact_is_still_unknown",
      "tests.test_a5_unknown_boundary.UnknownBoundaryTests."
      "test_unknown_is_never_replayed_automatically"],
     "UNKNOWN_BUDGET_RETAINED"),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def production_hash():
    files = ["sqlite_init.py", "dispatch_authority.py", "plan_store.py",
             "acceptance_provenance.py", "review_authority.py",
             "trusted_acceptance.py", "trusted_reviewer.py",
             "reviewer_service.py", "plan_runner.py"]
    return {name: sha256(os.path.join(ROOT, name)) for name in files}


def run_group(test_ids):
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(loader.loadTestsFromName(test_id) for test_id in test_ids)
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)
    return {
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "passed": result.wasSuccessful() and result.testsRun == len(test_ids),
        "detail": stream.getvalue()[-2000:] if not result.wasSuccessful() else "",
    }


def main():
    records = []
    for attack_id, name, test_ids, expected_code in ATTACKS:
        outcome = run_group(test_ids)
        records.append({
            "attack_id": attack_id,
            "name": name,
            "test_ids": test_ids,
            "expected_block_code": expected_code,
            "status": "BLOCKED" if outcome["passed"] else "NOT_BLOCKED",
            "outcome": outcome,
        })
    blocked = sum(1 for record in records if record["status"] == "BLOCKED")
    payload = {
        "schema": "ah-a5-redteam-results/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "platform": sys.platform,
        "python_version": sys.version.split()[0],
        "candidate_root": ROOT,
        "production_file_hashes": production_hash(),
        "test_id_sha256": hashlib.sha256("\n".join(
            sorted(test_id for _, _, ids, _ in ATTACKS for test_id in ids)
        ).encode("utf-8")).hexdigest(),
        "attacks_total": len(records),
        "attacks_blocked": blocked,
        "attacks_not_blocked": len(records) - blocked,
        "classification": "MOCK_PASS" if blocked == len(records) else "FAIL",
        "records": records,
    }
    out = os.path.join(ROOT, "A5_REDTEAM_RESULTS.json")
    with open(out, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
    print(json.dumps({"blocked": blocked, "total": len(records)}, indent=2))
    for record in records:
        print(record["attack_id"], record["status"])


if __name__ == "__main__":
    main()
