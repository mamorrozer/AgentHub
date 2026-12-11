# AGENTHUB-V05-A / A2: Acceptance & Deterministic Test Matrix

## 1. Verification Summary

| Suite / Check | Command | Result | Evidence Tier |
|---|---|---|---|
| Production Host & A2 Security Qualification | `python.exe -B -m unittest discover -s tests -p "test_production_*.py" -v` | **93/93 PASS** (0 fail, 0 error, 0 skip) | `MIXED_REAL_PRIMITIVES_AND_SYNTHETIC` |
| Core Security Regressions | `python.exe -B -m unittest tests.test_v05_execution_tiers tests.test_v05_binding_scope tests.test_final_core_safety tests.test_h01_authority -v` | **44/44 PASS** (0 fail, 0 error, 0 skip) | `SYNTHETIC_PASS` |
| Default CLI Doctor Fail-Closed | `python.exe -B -m agenthub_host doctor` | **Exit 2 / `BLOCKED`** (`supports_real_mode: false`) | `REAL_VERIFIED` (read-only host check) |

Raw unmodified logs are preserved in `docs/security_qualification/RAW_TEST_LOG.txt`.

---

## 2. A2 Mandatory Counterexamples & Regression Matrix

| # | Requirement / Counterexample | Test Method | Outcome |
|---|---|---|---|
| 1 | `require_live_prerequisites=False` & caller-supplied config SIDs cannot grant `production_eligible=True` | `PolicySignatureAndGateTests.test_require_live_prerequisites_false_cannot_grant_production_eligibility` | `SYNTHETIC_PASS` (real CNG + gate refusal) |
| 2 | Missing/invalid/same-user `executor_token_handle` blocks admission (`DEPLOYMENT_PREREQUISITES_MISSING`, `LIVE_EXECUTOR_TOKEN_UNMEASURED`, `LIVE_EXECUTOR_SID_MISMATCH`) | `PolicySignatureAndGateTests.test_missing_or_unmeasured_live_identity_is_blocked` | `REAL_VERIFIED` (real Windows process token) + `SYNTHETIC_PASS` |
| 3 | `expected_scope=None` is `BLOCKED` (`CANARY_SCOPE_REQUIRED`) in both `verify_canary_qualification` and `CanaryQualificationGate.evaluate` | `PolicySignatureAndGateTests.test_expected_scope_none_is_blocked_in_protocol_and_gate` | `SYNTHETIC_PASS` (real CNG + patched OS boundary) |
| 4 | Mismatch on any of the 9 `VerificationScope` fields (`workspace_root_sha256`, `forbidden_root_sha256`, `forbidden_target_path_sha256`, `probe_executable_sha256`, `loopback_target`, `external_target`, `udp_target`, `os_platform`, `probe_protocol_version`) fails closed | `PolicySignatureAndGateTests.test_all_nine_verification_scope_fields_enforced_including_network_targets` | `SYNTHETIC_PASS` (real CNG + patched OS boundary) |
| 5 | Manual raw dicts (`sign_canary_qualification`) and simulated/fake backends (`IsolationCanaryQualifier(FakeBackend).qualify`) cannot mint `REAL_OS_VERIFIED` | `PolicySignatureAndGateTests.test_manual_dicts_and_simulated_backend_cannot_mint_real_os_verified` | `SYNTHETIC_PASS` |
| 6 | `SYNTHETIC_TEST` passes `CanaryQualificationGate.evaluate_synthetic` (`production_eligible=False`) and is rejected by production gate (`CANARY_SYNTHETIC_NOT_PRODUCTION`) | `PolicySignatureAndGateTests.test_synthetic_test_qualification_passes_synthetic_gate_only_never_production` | `REAL_VERIFIED` (CNG P-256) + `SYNTHETIC_PASS` |
| 7 | End-to-end `IsolationCanaryQualifier.qualify()` -> `verify_canary_qualification` -> `CanaryQualificationGate.evaluate` positive path (with patched OS boundary) + default `ProductionHostBroker().doctor()` stays `BLOCKED` | `PolicySignatureAndGateTests.test_live_os_qualification_positive_path_with_patched_os_boundary` | `SYNTHETIC_PASS` (patched OS boundary) + `REAL_VERIFIED` (default doctor) |

All A1 tests (network error discrimination, live `LoopbackCanaryListener` escape detection, file positive/negative controls, policy drift, legacy v1 rejection, unpinned signer rejection, and 44 core security regressions) continue to pass 100%.
