# AgentHub v0.5 Provider Integration Status

## Integration baseline

- R1 integration base: `acdcb0f509cfce6b50aec0bc6283d245e3a46917`.
- Provider Integration: `def266497e1b5bc6e5acb010165d039c8a96fa66`.
- Real Providers: `408e54bdcfbc128a436005fb9a7cf115986d8e38`, originally based on final8 (`67f6fe11315812b96a676fc81032583ec70ae683`).
- Real Providers was merged with Git's three-way merge against the R1 integration branch. R1 task approval and install lifecycle remain in the merged tree.

## Implemented local preview path

- `LOCAL_TRUSTED_OWNER` uses a locally sealed key (DPAPI on Windows), a real interactive TTY confirmation, a one-launch owner budget, and an explicitly authorized project directory.
- Windows Job Objects provide process-tree lifecycle management. This is explicitly **not a security sandbox** and does not claim filesystem or network isolation.
- Provider binary discovery records version and SHA-256 pin state. Provider-specific local pin overrides live under the selected data root.
- The Host Broker is shared by Gemini/Antigravity and Codex. Launch facts and artifacts are verified; result, quota, cancellation, timeout and process-tree cleanup are represented in the same lifecycle.
- Codex is enabled in the client configuration but has `real_mode=false`, `real_preflight_approved=false` and `auto_dispatch_candidate=false`. Antigravity remains disabled until the user configures and separately approves it.
- Discovery never runs `codex login status` or reads/copies CLI credentials. Authentication is `UNVERIFIED` until a user-approved bounded attempt reports its result.
- Online execution budget remains zero by default. The offline synthetic test harness is separate from real provider authorization.

## Verification boundary

Offline synthetic tests exercise provider protocols and lifecycle behavior. They do not establish a real Gemini or Codex account, model, usage charge, or vendor response. No live model call was made for this integration. See `V05_PROVIDER_READINESS.md` and `V05_REAL_VALIDATION_PLAN.md` for the current statuses and owner-only next steps.

`REAL_LOW_PRIVILEGE` remains blocked. A separate production key provider, independent OS identity, actual filesystem and network boundaries, signed Host READY attestation, complete Launch Fact verification, and production lifecycle/recovery evidence are required before that tier can be enabled.

## Operator sequence for a future approved attempt

1. Review `V05_REAL_VALIDATION_PLAN.md` and prepare a fresh isolated synthetic project for the selected provider.
2. Approve that provider's exact one-launch budget separately. Gemini and Codex require separate approvals.
3. In a local TTY, explicitly provision `LOCAL_TRUSTED_OWNER` Host Trust and acknowledge `LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX`.
4. Review and sync the executable SHA-256 pin. No command should inspect or copy CLI login credentials.
5. Explicitly enable only the selected provider and its exact model in the synthetic project's worker profile. Keep `retry=FORBIDDEN`.
6. Run one `provider-setup.cmd verify-run` from that local TTY and personally confirm its displayed attempt challenge. Do not retry after launch begins.
7. Preserve the report, requested and reported model, result, usage, budget settlement and artifact SHA-256. Leave the other provider `NOT_RUN` until separately approved.

The `verify-plan` command creates a disabled plan only; it does not approve a budget, enable a provider, read credentials or call a model.
