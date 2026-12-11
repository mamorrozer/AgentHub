# Codex Interface Contract & Security Audit Proposals

This document specifies interface changes and security fixes discovered during `AGENTHUB-V05-A` for modules owned by Codex (`windows.py`, `broker.py`, `dispatch.py`, `service.py`, `keys.py`, `state.py`, `l01/host_broker.py`). Per task boundaries, none of these files were modified in `feat/v05-security-qualification-hardening`.

---

## 1. `agenthub_host/windows.py`

### Finding 1.1 (High): Self-attested `host_instance` fallback in `_SuspendedControl.resume()` (Lines 620–624)
- **Evidence**:
  ```python
  resolved_host_instance = host_instance
  if resolved_host_instance is None and isinstance(canary_proof, dict):
      resolved_host_instance = (canary_proof.get("payload") or {}).get("host_instance")
  ```
- **Risk**: If a caller omits `host_instance`, `resume()` extracts `host_instance` from the untrusted `canary_proof` itself, defeating host-instance binding against cross-host proof replay.
- **Proposed Contract Change**: Require explicit `host_instance` (non-empty `str`) and fail closed with `WindowsHostBlocked("ISOLATION_CANARIES_NOT_QUALIFIED")` if `host_instance is None`.

### Finding 1.2 (Medium): `WindowsIsolationBackend.preflight()` swallows verification errors (Lines 806–807)
- **Evidence**: `except Exception: canary_verified = False` discards the exact `SecurityError.code` (e.g. `CANARY_SYNTHETIC_NOT_PRODUCTION`, `CANARY_POLICY_MISMATCH`).
- **Proposed Contract Change**: Propagate the specific error code into `blockers` and accept optional `security_policy: DeploymentSecurityPolicy` and `expected_scope: VerificationScope` parameters, delegating to `CanaryQualificationGate.evaluate(...)`.

### Finding 1.3 (Medium): `resume_canary_probe()` lacks explicit caller-capability guard (Lines 580–586)
- **Proposed Contract Change**: Ensure `resume_canary_probe()` is only callable from `IsolationCanaryQualifier` or an explicit internal capability token, and attach `executable_sha256`, `pid`, `creation_ticks`, `elevated`, `integrity_rid`, `measurement_source`, `job_assigned`, `job_kill_on_close` to the returned observation (already populated by `prepare_suspended` at lines 942–955).

---

## 2. `agenthub_host/broker.py`

### Finding 2.1: Integrate `DeploymentSecurityPolicy`, `VerificationScope`, and `CanaryQualificationGate`
- **Proposed Contract Change**:
  1. Add optional `security_policy: DeploymentSecurityPolicy | None = None` and `expected_scope: VerificationScope | None = None` to `ProductionHostBroker.__init__`.
  2. In `doctor()`, require `security_policy` and `expected_scope` (non-`None`), acquire the live `executor_token_handle`, and call `CanaryQualificationGate.evaluate(canary_proof, host_catalogue=self.host_catalogue, security_policy=self.security_policy, expected_scope=self.expected_scope, executor_token_handle=token_handle, now=current_time)`. Never pass `require_live_prerequisites=False` or config-string SIDs.
  3. Verify `self.host_key.public_identity()["fingerprint"]` is in `self.host_catalogue` and in `security_policy.pinned_host_key_fingerprints`.
  4. Pin the verified `canary_proof` digest from `prepare()` into `self._active[launch_id]` and verify `start()` uses the same non-expired proof with `expected_scope` and `security_policy`.
  5. Add `security_policy_sha256` and `canary_qualification_id` to `ready_attestation` payload when `security_policy` is configured.
  6. Keep `KeyPurpose.HOST` CNG key provisioning strictly restricted to the dedicated Host service account (`host_sid`), never accessible to worker/executor accounts or test harnesses.

---

## 3. `agenthub_host/dispatch.py`

### Finding 3.1 (High): Nonce cache eviction allows replay before expiry (Lines 134–136)
- **Evidence**:
  ```python
  if len(self._seen_nonces) >= self.max_nonce_cache:
      oldest = min(self._seen_nonces, key=self._seen_nonces.get)
      del self._seen_nonces[oldest]
  ```
- **Risk**: An attacker or burst of >4096 valid requests within `MAX_DISPATCH_LIFETIME` (60s) evicts still-unexpired nonces, enabling replay of captured envelopes within their validity window.
- **Proposed Contract Change**: Reject new requests fail-closed (`SecurityError("DISPATCH_NONCE_CACHE_SATURATED")`) if cache remains full after purging expired entries (`exp <= now`), or persist nonces in `ReplayJournal`.

### Finding 3.2 (Medium): `service_instance=None` accepted on mutating actions (Lines 188–190)
- **Proposed Contract Change**: Allow `service_instance is None` ONLY for `doctor`; require exact match to `self.broker.service_instance` for `prepare`, `start`, `poll`, `cancel`, `reconcile`, `cleanup`.

### Finding 3.3 (Low): Named Pipe SDDL uses `GA` (Generic All) (Lines 319–320)
- **Proposed Contract Change**: Grant `GA` only to `host_sid` (pipe creator/server) and `GRGW` (Generic Read + Generic Write) to `authority_sid` (client).

---

## 4. `agenthub_host/service.py`, `keys.py`, `l01/host_broker.py`

- **`service.py`**: Add `--security-policy` and `--security-policy-sha256` CLI flags to `ConfiguredRuntime`, load via `load_pinned_json` + `DeploymentSecurityPolicy.from_dict`, and pass into `ProductionHostBroker`.
- **`l01/host_broker.py`**: Verify `observations.isolation.evidence_tier == "REAL_OS_VERIFIED"` and `security_policy_sha256` binding when `DeploymentSecurityPolicy` is supplied.
- **`keys.py`**: Consider adding optional `max_lifetime` enforcement on `verify_envelope` and principal-bound metadata in `TrustCatalogue` records.
