# Gemini / Codex provider readiness — 2026-12-09

Current classification: **BLOCKED for real AgentHub Worker execution; SYNTHETIC adapter regression only**. No model is marked verified. Codex remains explicit-only; online budgets remain zero.

The current production boundary is a missing trusted host, not merely the preview default: `agenthub_workers/broker_port.py` and `l01/bridge.py` reject production launches; `client_integration/src/client_integration/broker_bridge.py` uses a same-user Windows Job backend, ephemeral TEST_ONLY signing key and TEST_ONLY_SAME_USER evidence. The vendored isolation implementation reports PRODUCTION_KEY_PROVIDER_ABSENT and no independent principal. Removing the preview rejection would not supply those guarantees. Implementing and validating a production identity/KeyProvider and OS isolation requires additional host provisioning, outside this task's permission to alter system security settings.

Real Windows TTY approval authorizes the task; it does not establish a production host identity or model execution. Gemini account eligibility has not been retried; the earlier eligibility error remains historical evidence. No account bypass, credential copy or authentication configuration change occurred.

This closure fixed quota lifecycle and cross-project settlement, Codex configuration/timeout/terminal state, pin fail-closed behavior, stderr draining and environment/argv boundaries. Raw evidence: `runtime/provider-closure-20261209/result.json`; final integrated counts belong to `CODEX_ACCEPTANCE_RESULTS.json`.

Historical provider observations below are retained as observations, not current capability verification.

<details><summary>Historical observations and catalog</summary>

# Gemini + Codex provider readiness — 2026-12-09

**Catalog delivered; provider execution NOT_RUN.** These adapters are not
AgentHub E2E-ready. The five bundled declarations are visible to offline
catalog/preview consumers; none is eligible for automatic routing or execution,
including when explicitly chosen. No vendor request, credential read, account
change, paid overage, or project enablement was performed for this change.

## Model identity and adapter mapping

| Full model ID | channel_id | client_id | execution_agent |
|---|---|---|---|
| gemini-4-hydrogen-medium | antigravity-cli | antigravity-cli | antigravity |
| gemini-4-neon-medium | antigravity-cli | antigravity-cli | antigravity |
| gemini-4-neon-high | antigravity-cli | antigravity-cli | antigravity |
| gemini-4-carbon-medium | antigravity-cli | antigravity-cli | antigravity |
| gpt-6.1-sol | codex-cli | codex | codex |

All use `channel_kind=CLI`; `text`, `code`, and `review` are capability
declarations, not measured execution results. `config/model_resources.json`
omits `model_family`, so `identity.model_family` retains each full model ID.
Different Gemini models therefore remain five distinct model identities with
Codex, rather than sharing one inferred family or quota pool.

The service client ID identifies the CLI channel; `execution_agent` is the
name accepted by the existing personal routing interface. The default
`allowed_auto_agents` includes `antigravity`, not `antigravity-cli` or `codex`.
No allowlist or gate was relaxed. The Antigravity worker still rejects OpenAI
models; Codex uses its own adapter.

## REAL local observations and their exact scope

The following are the owner's supplied, verified local observations from
2026-12-09. This offline implementation did not repeat login/model probes or
read account files. `provenance.grade=REAL` refers only to these observations.

- `agy.exe` 1.5.21: Authenticode **Valid**, signer **Google LLC**;
  SHA-256 `937CB9AE141B4FF2E0488BBDFE348E534728F5A16FFF3241B162B6D23A4C74E4`.
- `agy models` discovered all four full Gemini IDs above. Discovery establishes
  names only; authentication, availability and execution remain unverified.
- One earlier standalone smoke used **gemini-4-hydrogen-low only**. It does not
  verify any of these four catalog models, the AgentHub Worker lifecycle,
  approval/execution/export, or current authorization.
- Codex CLI **0.172.0** and `codex login status=Logged in` are local observations.
  They do not verify AgentHub auth, model execution, subscription or billing.

The SHA above is the 64-digit value supplied with the catalog evidence. The pin
instruction also contained a 65-digit transcription with an extra `8` after
`...4728`; it is not a SHA-256 value and was not used.

## Gates and unknowns

Every bundled service has the exact states below:

```json
{
  "auth": {"state": "UNVERIFIED"},
  "quota": {"source": "UNKNOWN", "sharing": "UNKNOWN", "remaining": null, "unit": "UNKNOWN"},
  "price": {"model": "UNKNOWN", "verified": false},
  "execution": {"verified": false, "auto_executable": false, "scope": "NOT_RUN", "evidence": []},
  "availability": "UNKNOWN"
}
```

No quota, price, subscription inclusion, free tier, or shared pool is inferred
from login, model naming, older routing `cost_tier` hints, or CLI discovery.
`MODEL_ROUTER_EXECUTION_NOT_VERIFIED` is a HARD block even for explicit choice
with unknowns acknowledged. Only a SYNTHETIC fixture with all other gates
satisfied can demonstrate unknown quota/price requiring confirmation; that
fixture never updates the bundled declarations or authorizes a launch.

The model router defaults to **disabled**, requiring explicit project opt-in.
Codex remains **explicit-only**, is excluded from default automatic agents,
and project/client enablement remains **disabled** with `subscription_status`
**unknown**. The catalog does not change those settings. A local login status
does not enable Codex or satisfy AgentHub's authorization gate.

## Current toolchain pins versus history

The top-level `antigravity-cli` blocks in
`client_integration/configs/clients.json` and
`antigravity/configs/antigravity.json` now pin 1.5.21 and the SHA above. The
registry continues to refuse a mismatching executable hash.

The nested `clients.antigravity-cli` historical record in the first file stays
at **1.5.20**, `real_status=VERIFIED_REAL_REQUEST`, `live_request_sent=true`.
Its original status is historical evidence, not proof for this catalog.
The `complex`, `review`, and `test` entries have `live_request_sent=false` and
`real_status=AVAILABLE_ROUTING_PROFILE`; they describe current routing
configuration, so their client version was synchronized to 1.5.21. Their
models, enablement, request flags, and other policy settings were preserved.
Historical fixtures, upstream documentation and recorded test logs were not
rewritten.

## Verification boundary and next safe step

The offline regression tests cover the five declarations, identity and adapter
mapping, unknown states, absence of credential fields, routing confirmation,
explicit-only Codex, current pins, historical preservation and fail-closed pin
mismatch. Browser tests use real isolated browser processes and local synthetic
sites or mocked HTTP responses: they are **SYNTHETIC**, not provider E2E tests.
Full run counts and environment blockers are in
[PROVIDER_ACCEPTANCE_FINAL_20261209.md](PROVIDER_ACCEPTANCE_FINAL_20261209.md).

The next safe step is to run the supplied Python 3.12 acceptance command in an
environment that can execute its base interpreter, with the explicit local
Playwright cache and disposable program/data roots. Review the offline packet
with Gemini in an already authorized review session. No callable offline
Gemini reviewer is available here; a new CLI model request would conflict with
this task's no-live-vendor constraint, so **Gemini re-review is NOT_RUN**.

After offline acceptance, a separately authorized, bounded AgentHub Worker
trial for each chosen full model ID would need valid project authorization,
approval, quota/price confirmation and lifecycle evidence. It must separately
record requested versus reported model, output/artifact validation and cleanup.
Until that evidence exists, keep provider execution **NOT_RUN** and all catalog
auth/execution fields unverified.

</details>
