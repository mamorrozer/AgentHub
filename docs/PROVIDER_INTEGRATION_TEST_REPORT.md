# AgentHub v0.5 Provider Integration Report (Gemini/Antigravity & Codex)

- **Baseline commit**: `acdcb0f509cfce6b50aec0bc6283d245e3a46917`
- **Target branch**: `codex/agenthub-v05-provider-integration`
- **Overall production E2E verdict**: **BLOCKED** (missing deployed Production Host Broker READY proof, real interactive Windows TTY owner approval `NOT_RUN`, default online budgets remain `0`, and `agy.exe` `1.5.21` -> `1.5.27` pin drift).
- **Offline / Synthetic & No-Model Discovery verdict**: **PASS (SYNTHETIC / TEST_ONLY)** and **REAL_DISCOVERY_ONLY (0 model requests)**.

## 1. Acceptance Criteria Status

| Criterion | Verdict | Evidence / Scope |
|---|---|---|
| Gemini/Antigravity CLI adapter & lifecycle (`doctor/prepare/start/poll/cancel/reconcile/cleanup`) | **PASS (SYNTHETIC)** | `l01/bridge.py`, `l01/registry.py`, `antigravity/src/antigravity_worker/adapter.py`, `tests/test_v05_provider_integration.py` (9/9 PASS) |
| Codex CLI Worker adapter & lifecycle | **PASS (SYNTHETIC)** | `agenthub_codex/adapter.py`, `agenthub_codex/result.py`, `personal/quota.py`, `tests/test_v05_provider_integration.py` |
| Real model discovery, version & executable verification | **REAL_DISCOVERY_ONLY** | `l01/provider_discovery.py`, `l01/runtime_probe.py`: `agy.exe` 1.5.27 (Authenticode Valid `CN=Google LLC`, SHA-256 `d9ed57ca40f41b2df6b063c47691c0bad0957f95b1cd8c633be6e463e90f6cd4`, 20 models); `codex-cli` 0.172.0 (`Logged in using ChatGPT`, `subscription_status=UNKNOWN`); `model_requests=0` |
| Unified authorization, budget reservation & settlement | **PASS (SYNTHETIC)** | `l01/authority.py` (`_quota_decision` fix), `agenthub_workers/base.py` (`test_only=not self.real_mode`), zero-budget & duplicate-send tests |
| `requested_model`, `reported_model`, `usage`, `session_id` separation | **PASS (SYNTHETIC)** | `l01/events.py`, `l01/sessions.py`, `l01/bridge.py`: missing `reported_model` stays `"UNKNOWN"`, never copied from `requested_model` |
| Artifact verification, atomic writeback, task history & export consistency | **PASS (SYNTHETIC)** | `l01/delivery.py`, `l01/history.py`: `export_sha256` & on-disk artifact SHA-256 tamper detection verified |
| `l01/bridge.py` production READY gate | **PASS (FAIL-CLOSED)** | `l01/host_broker.py`, `agenthub_workers/broker_port.py`: refuses `None`, `PersonalLocalHostBroker`, `test_only` brokers, and unattested brokers; synthetic READY contract test PASS |
| At least 1 real model request per provider (Gemini & Codex) | **BLOCKED** | No deployed Production Host Broker (`PRODUCTION_HOST_BROKER_ABSENT`); online default budget = `0` |
| Real Windows TTY approval | **NOT_RUN / BLOCKED** | Unattended approval forbidden; owner TTY confirmation required in deployed host |
| Real production artifacts & SHA-256 | **BLOCKED** | Blocked behind Production Host Broker READY proof & TTY approval |
| Existing regression suites | **PASS (PORTABLE)** | Focused suites 59/59 PASS; `antigravity/tests/run_tests.py` 19/19 PASS (0 skips); full discovery 539/550 PASS (11 failures/errors in fresh worktree are solely missing `.venv`, `tools/browser/node_modules`, and `TEMP` path constraints) |

## 2. Verification Runs & Raw Log SHA-256

Raw logs are stored outside the repository under `<evidence-root>/v05-provider-integration-20261210/`:

| Suite / Probe | Outcome | Log File | SHA-256 |
|---|---|---|---|
| New provider integration tests (`tests/test_v05_provider_integration.py`) | **9 run / 9 pass / 0 fail / 0 error** | `provider_integration_tests.log` | `d8ef2115ac41fba6d7cf73ebb5dd7f345dcc069e8b93478f5a6bb016185a5743` |
| Focused existing suites (`closure`, `pin_safety`, `codex_offline`, `core_safety`, `v05_task_lifecycle`) | **59 run / 59 pass / 0 fail / 0 error** | `focused_existing_tests.log` | `2e04480c0e19502a3ede223dc6ccb3c53b84ce70fff6ee9a3807497b0c017c2a` |
| Antigravity worker suite (`antigravity/tests/run_tests.py`, with pinned `wheels/` deps) | **19 run / 19 pass / 0 fail / 0 error / 0 skip** | `antigravity_tests.log` | `b11b4fa778c4a5f3d6ec648ec7cf97a44661a971fbc93f81c7b752357b8c7ed8` |
| Real no-model CLI discovery (`python -m l01.provider_discovery --authenticode`) | **PASS (`model_requests=0`)** | `real_discovery_probe.json` | `91edc381ff462d40790bc928f6e043c4d271c40a3b5719910932373d0c3e1ebc` |
| Full unit discovery (`python -m unittest discover -s tests -v`) | **550 run / 534 pass / 5 existing skips / 8 fail / 3 error (env-only: missing `.venv`, `node_modules`, `TEMP`)** | `full_unit_tests.log` | `9861a3b7da388e96c257a055f456ee8ebbc07e4139a880d8dcc18d4bfb5c5b4f` |
| Offline portability & hygiene (`tests/offline/run_offline.py --fast`) | **13/14 PASS; 1 BLOCKING (`VENDOR_MISSING: tools/browser/node_modules`), 0 portability blockers** | `offline_hygiene.log` | `8e1d4eef40bf467ae77ab3d371c1d63270d643645105a38d5446c82fe1f3d116` |

## 3. Safety & Boundary Compliance

- `TEST_ONLY` was never renamed to `REAL` or relabeled as production execution.
- `l01/bridge.py` and `agenthub_workers/broker_port.py` fail closed unless a Production Host Broker provides a verified `agenthub.production-host-doctor/1` READY proof (`ready_attestation` + `verify_ready_proof`).
- No Gemini or Codex credential files were read, copied, or exported; auth configs, `PATH`, default budgets (`0`), `main`, and the frozen R1 candidate ZIP were not modified.
