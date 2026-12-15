# R17-C04 — WorkBuddy Canary one-time authorization hardening

Base: `9a8a3aa` (A10-R4). Branch: `r17/c04-workbuddy-security`.
This round fixes B07 findings **F2, F5, F6, F7, F10** and hardens A12-010B.
No real model request, Canary A retry, Canary B run, account change or install
change was performed. All results below are **SYNTHETIC** unless marked
otherwise.

## What changed

| Finding | Fix |
| --- | --- |
| F2 revoked-but-reported-success | `owner_lease.revoke_lease` accepts an exact `lease_id`; Canary revocation requires `revoked > 0`, a verified execute-zero policy readback and no active lease at the granted root. `passed` requires the verified revocation, not a caller flag or `finally` block. |
| F2 subdirectory revocation | Fallback revocation uses the same containment rule as `verify_active_lease`; the preflight-provided `lease_id` is revoked first. |
| F5 forged Canary A prerequisite | Canary B only accepts signed evidence loaded from the explicit data root. Signature, host instance, authority key, data root, canary kind, TTL, `passed`, `executed`, `test_only=false` and `model_matched=true` are verified. A caller-supplied dict is never proof. |
| F6 `max_turns` / model / cost overclaim | A missing reported model is `MODEL_UNVERIFIED`; `model_status` stays `UNKNOWN`; `passed` requires a concrete matched model and, for Canary A, structured output. `actual_model_requests`, `actual_cost_usd`, provider request count and overall proof stay `UNKNOWN` / `NOT_PROVEN`. `max_turns` is labelled as an agentic-turn cap, not a provider-request cap. |
| F7 crash / concurrency / duplicate provision | A durable claim is created with `O_EXCL` + `fsync` before launch under `<data_root>/state/canary_claims`, one per `(data_root, work_dir, model, canary_kind)`. It is never removed. Re-provisioning cannot reopen it; a truncated claim file still closes the gate. |
| F10 implicit broker data root | `HostLaunchBrokerPort` binds an explicit `data_root` (argument or broker attribute) and raises `BROKER_DATA_ROOT_UNBOUND` instead of falling back to `AGENTHUB_DATA_DIR` / the default root. `Task27HostBrokerBridge` rejects a `LOCAL_TRUSTED_OWNER` trust context without `data_root`. |
| A12-010B unknown credits | `summarize_usage` reports top-level credits only when the overall status is fully `known`; `partial` and `unknown` stay `None`. |

Signed evidence is stored under `<data_root>/evidence/canary` and bound to at
most one Canary B `(data_root, work_dir, model)` scope under
`<data_root>/state/canary_evidence_bindings`. The binding is created with
`O_EXCL`; an evidence record cannot authorize a second scope.

## Original vulnerability reproduction

Preserved without modification from B07:

```powershell
$py = "<python-3.12.10>"
$env:PYTHONPATH = "<repo-root>"
& $py -B -X utf8 audit/r17_c04/repro_a10_r3.py --repo "<repo-root>"
```

Base `9a8a3aa` (before this round) showed the vulnerable behaviour:

- `forged_prereq`: `ready_to_launch=true`, empty `canary_a_evidence_files`;
- `no_model`: `passed=true`;
- `maxturns`: a simulated 2 provider requests with `num_turns=1` and
  `total_cost_usd=null`, yet `record_passed=true`;
- `reprovision`: `ready_after_reprovision=true` after a new root/lease;
- `revoke_failure`: `one_time_revoked=false` while the lease was still active;
- `subdir_revoke`: the granted-root lease was not revoked.

After this round:

- `forged_prereq`: `ready_to_launch=false`, blocker
  `CANARY_A_PREREQUISITE_NOT_PASSED`;
- `no_model`: `passed=false`, `model_matched=false`;
- `maxturns`: `actual_model_requests=null`, `total_cost_usd=null`,
  `request_count_status=UNKNOWN`, overall proof `SYNTHETIC_ONLY`;
- `reprovision`: `ready_after_reprovision=false`, blocker
  `CANARY_ALREADY_CONSUMED`;
- `revoke_failure`: `one_time_revoked=false` and `passed=false` while the
  injected lease remains active;
- `subdir_revoke`: `one_time_revoked=true`, `passed=true`, and no active lease
  at the granted root.

Note: the B07 `lease_crash` case copies its quota policy outside the data
root, so A10-R4 rejects it at `CANARY_SCOPED_EXECUTE_POLICY_REQUIRED` before any
claim. The replacement crash test (`crash_child.py`) keeps the policy inside the
data root and crashes with `os._exit(77)` after the claim.

## Dedicated fault and regression tests

```powershell
$py = "<python-3.12.10>"
$env:PYTHONPATH = "<repo-root>"
& $py -B -X utf8 -m unittest audit.r17_c04.tests.test_c04_security -v
& $py -B -X utf8 audit/r17_c04/tests/test_a10_audit.py -v
& $py -B -X utf8 -m unittest tests.test_r17_workbuddy_cn_canary -v
& $py -B -X utf8 -m unittest tests.test_v052_trust_tiers tests.test_v05_execution_tiers -v
```

`test_c04_security` covers:

1. signed Canary A evidence loads for Canary B, forged dict and a tampered
   signature are rejected;
2. a child process that consumes the claim and dies with `os._exit(77)` leaves
   the scope consumed even after re-provisioning;
3. four concurrent claim processes admit exactly one runner;
4. duplicate provisioning does not reopen a consumed scope;
5. a truncated claim file still blocks a second execution;
6. `HostLaunchBrokerPort` and `Task27HostBrokerBridge` reject an unbound data
   root;
7. partial/unknown credits are not written as numeric zero;
8. `--max-turns` / `num_turns` do not become provider-request or cost proof.

## Results

Environment: CPython **3.12.10**, `cryptography==50.0.2`, Windows.
Dedicated suites: **7 C04 + 6 Canary + 6 A10 audit + 26 client/headless tests,
all green**. Targeted trust-tier and execution-tier suites: 23 tests green
(one pre-existing Windows symlink teardown warning, test passes).

Full `unittest discover -s tests -t .`: 933 tests run, 5 skipped, 5 expected
failures. The base commit already fails 8 tests / 3 errors in this environment
(missing `.venv`, packaging/vendor snapshot, license guard, doctor/preflight
fixtures, one real-provider timeout fixture). After this round the same
pre-existing set remains; one Windows temporary-directory teardown error
(`test_cancel_kills_the_process_tree…`) appeared once and passes in isolation.

## Still UNKNOWN / NOT_PROVEN

- No real provider request, cost, credit count or model identity was verified.
- The Canary A/B acceptance scopes remain **MODEL_ONLY_NOT_AGENT_RUNTIME** and
  **AGENT_RUNTIME_FILE_EDIT**; text-only success never proves file editing.
- `test_only=true` runs are synthetic and their `passed` value is not real
  execution proof. Real mode requires signed evidence, a consumed claim and a
  verified lease revocation.
- No Canary B real run was attempted. Production remains BLOCKED until a real
  authenticated execution with verified request/cost evidence exists.
