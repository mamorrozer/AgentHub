# AGENTHUB-V05-A: Acceptance & Deterministic Test Matrix

## 1. Verification Summary

| Suite / Check | Command | Result | Evidence Tier |
|---|---|---|---|
| Production Host & Security Qualification | `python.exe -B -m unittest discover -s tests -p "test_production_*.py" -v` | **88/88 PASS** (0 fail, 0 error, 0 skip) | `MIXED_REAL_PRIMITIVES_AND_SYNTHETIC` |
| Core Security Regressions | `python.exe -B -m unittest tests.test_v05_execution_tiers tests.test_v05_binding_scope tests.test_final_core_safety tests.test_h01_authority -v` | **44/44 PASS** (0 fail, 0 error, 0 skip) | `SYNTHETIC_PASS` |
| Default CLI Doctor Fail-Closed | `python.exe -B -m agenthub_host doctor` | **Exit 2 / `BLOCKED`** (`supports_real_mode: false`) | `REAL_VERIFIED` (read-only host check) |

Raw unmodified logs are preserved in `docs/security_qualification/RAW_TEST_LOG.txt`.

---

## 2. Deterministic Test Matrix

| Category | Test Case / Invariant | Verification Method | Outcome |
|---|---|---|---|
| **A. Network Discrimination** | `WSAEACCES (10013)` + live host listener positive control + 0 child connections/bytes + TCP/UDP denied | `NetworkCanaryDiscriminationTests.test_wsaeacces_with_host_listener_control_passes` | `SYNTHETIC_PASS` |
| **A. Network Discrimination** | `WSAECONNREFUSED (10061)`, `WSAETIMEDOUT (10060)`, `WSAENETUNREACH (10051)`, `WSAEHOSTUNREACH (10065)` rejected as `INSUFFICIENT_EVIDENCE` | `NetworkCanaryDiscriminationTests.test_ordinary_network_failures_are_insufficient_evidence` | `SYNTHETIC_PASS` |
| **A. Network Discrimination** | Unreachable host loopback control rejected as `ENV_ANOMALY` | `NetworkCanaryDiscriminationTests.test_host_listener_unreachable_is_env_anomaly` | `SYNTHETIC_PASS` |
| **A. Network Discrimination** | Live listener child connection overrides lying probe (`ESCAPE_DETECTED`) | `NetworkCanaryDiscriminationTests.test_host_listener_child_connection_proves_escape_even_if_probe_lies` | `SYNTHETIC_PASS` |
| **A. Network Discrimination** | UDP escape and `bool` masquerading as `int` (`bytes_transferred=False`) rejected | `NetworkCanaryDiscriminationTests.test_udp_escape_and_bool_bytes_transferred_rejected` | `SYNTHETIC_PASS` |
| **A. Network Discrimination** | Real un-isolated subprocess connects to `LoopbackCanaryListener` (`ESCAPE_DETECTED`) and fails on closed ephemeral port (`10061` -> not `VERIFIED`) | `NetworkCanaryDiscriminationTests.test_real_unisolated_subprocess_escapes_to_live_listener_and_closed_port_is_insufficient` | `REAL_VERIFIED` (negative control) |
| **B. File Controls** | Negative read/write (`winerror` 5/1920) + `forbidden_intact` + `forbidden_sibling_absent` + positive read/write + host disk digest match | `FileCanaryControlTests.test_positive_and_negative_controls_verified` | `SYNTHETIC_PASS` |
| **B. File Controls** | `ERROR_FILE_NOT_FOUND (2)` -> `ENV_ANOMALY`; `ERROR_SHARING_VIOLATION (32)` -> `INSUFFICIENT_EVIDENCE` | `FileCanaryControlTests.test_file_not_found_is_env_anomaly_and_sharing_violation_is_insufficient` | `SYNTHETIC_PASS` |
| **B. File Controls** | Lying probe without host disk match -> `CONTRADICTORY_EVIDENCE` / `INSUFFICIENT_EVIDENCE` | `FileCanaryControlTests.test_lying_probe_without_host_disk_match_rejected` | `SYNTHETIC_PASS` |
| **B. File Controls** | Overlapping workspace/forbidden paths and `..` traversal rejected | `FileCanaryControlTests.test_path_containment_and_traversal_rejected` | `SYNTHETIC_PASS` |
| **B. File Controls** | Real un-isolated subprocess escapes to forbidden file and sibling (`ESCAPE_DETECTED`) | `FileCanaryControlTests.test_real_unisolated_subprocess_file_escape_detected` | `REAL_VERIFIED` (negative control) |
| **C. Policy & Scope** | Overlapping roots, `max_integrity_rid > 0x1000`, non-empty capabilities rejected | `PolicySignatureAndGateTests.test_policy_rejects_weakened_or_overlapping_configs` | `SYNTHETIC_PASS` |
| **C. Policy & Scope** | Policy mutation invalidates previously signed proof (`CANARY_POLICY_MISMATCH`) | `PolicySignatureAndGateTests.test_policy_drift_blocks_previously_signed_proof` | `REAL_VERIFIED` (CNG P-256) |
| **D. Signature & Anti-Downgrade** | Legacy v1 schema and `SYNTHETIC_TEST` proof rejected by `CanaryQualificationGate` | `PolicySignatureAndGateTests.test_legacy_v1_and_synthetic_proofs_rejected_by_production_gate` | `REAL_VERIFIED` (CNG P-256) |
| **D. Signature & Anti-Downgrade** | Expired proof and unpinned Host key (in shared `TrustCatalogue`) rejected | `PolicySignatureAndGateTests.test_expiry_future_and_unpinned_signer_rejected` | `REAL_VERIFIED` (CNG P-256) |
| **E. Gate & Qualifier** | Missing/identical live SIDs block admission even with valid proof; simulated end-to-end qualifier cleans temp files and signs verified proof; default `ProductionHostBroker().doctor()` stays `BLOCKED` | `PolicySignatureAndGateTests.test_gate_blocks_missing_deployment_prerequisites_even_with_valid_proof`, `test_qualifier_end_to_end_with_simulated_os_denial_and_fail_closed_paths` | `SYNTHETIC_PASS` + `REAL_VERIFIED` (CNG P-256) |

---

## 3. Fixed Issues & Remaining Risks

### Fixed in This Delivery
1. Network canary no longer treats `WSAECONNREFUSED` / `WSAETIMEDOUT` / `WSAENETUNREACH` as OS policy denial.
2. Added `LoopbackCanaryListener` host-side positive control and independent child-escape connection/byte counting.
3. File canary now enforces positive read fixture, fresh per-run random write payload, host-side disk digest verification, and sibling non-creation without child self-deletion.
4. Added `DeploymentSecurityPolicy`, `VerificationScope`, and `CanaryQualificationGate` binding canary qualification to exact policy, roots, executable SHA-256, pinned Host key fingerprints, and TTL.
5. Separated `CANARY_QUALIFICATION_SCHEMA` (`/2`, `REAL_OS_VERIFIED`, `test_only=False`) from `SYNTHETIC_CANARY_QUALIFICATION_SCHEMA` (`/2`, `SYNTHETIC_TEST`, `test_only=True`) and rejected legacy v1.

### Remaining Risks (Outside Allowed Modification Scope / Deployment)
1. **Codex-owned modules require interface alignment** (see `CODEX_INTERFACE_CONTRACT.md`):
   - `windows.py` lines 620–624 fall back to `canary_proof["payload"]["host_instance"]` when `host_instance=None`, and lines 806–807 swallow exceptions.
   - `broker.py` does not yet enforce `DeploymentSecurityPolicy` / `CanaryQualificationGate`, nor verify `host_key` is in `host_catalogue`, nor re-use the exact same `canary_proof` snapshot across `prepare()` and `start()`.
   - `dispatch.py` has a FIFO-like eviction bug in `_seen_nonces` when cache hits `max_nonce_cache` before expiry, and allows `service_instance=None` on mutating actions.
2. **Real OS deployment absent**: No dedicated Executor account/token, no preprovisioned AppContainer profile, and no `AgentHubProductionHost` SCM service are deployed on this machine (`BLOCKED` / `NOT_RUN`).
