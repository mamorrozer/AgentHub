# Changelog

## [1.1.2] - 2026-12-02

### Fixed
- **Codex contract finalization**: `security.forbid_codex=true` remains mandatory for Token-Saver's direct command/model path and implicit worker selection. A separate Controller handoff requires `allow_codex_worker`, a per-run `codex_approved=true`, and H01 authorization (local contract before H01 merges); the shipped default now disables that worker and omits it from `external_workers`. The lower-level `select_subtask_executor` defaults `codex_allowed=False`, so a caller that forgets the authorization result fails closed.
- **Obsolete test expectation revoked**: `test_hybrid_backend_mixes_native_planner_reviewer_with_agenthub_leaf` now asserts non-Codex routing (`implement -> local`) under the current contract; the test id/coverage and historical red-light evidence are preserved.
- **Strict boolean parsing**: `codex_approved="false"` (string) and similar JSON/CLI flags are no longer truthy; the mandatory approval cannot be satisfied by a string typo.
- **Code artifact contract**: code roles must declare a real code path; Markdown-only delivery is rejected at planning and downgraded to `BLOCKED/ARTIFACT_CONTRACT_VIOLATION` at completion.
- **Leaf recursion**: Leader/planner roles, `allow_sub_planning=true` and `planning_depth>1` are rejected before dispatch.

### Added
- `auth_bridge.py` (H01-aligned authorization), `budget_bridge.py` (H02 `consumed/not_started/uncertain` lifecycle), `session_cost.py` (character-proxy resume/fresh choice), `artifact_contract.py`, `sha256_sync.py` (manifest/compare/sync, never deletes).
- Dispatch shape metadata: deterministic local 0 workers, simple 1 worker, complex Hybrid DAG only.
- Cost metrics: one post-dispatch state read, no `ctl.summarize`, no automatic session-index sync, no log file reads.
- New tests in `tests/test_rc12_contracts.py` and `tests/test_sha256_sync.py`.

## [1.1.1] - 2026-12-01

### Fixed
- **Strict criterion-to-check mapping**: Added `criteria_checks` support and stopped mapping arbitrary `exit_code=0` commands across all user `acceptance_criteria` without explicit binding or Reviewer evidence.
- **Read-only per-criterion evidence**: Removed `fallback_summary` auto-pass for `read_only=True`; each criterion now requires explicit `criteria_evidence` (or bound checks / Reviewer verification).
- **Unresolved `security_findings` gate**: Reviewer responses containing unresolved `security_findings` no longer return `PASS` and are surfaced in `deduplicated_errors`.
- **High-risk deterministic security review**: High-risk `deterministic` routes now enforce `pro` security review instead of skipping review unconditionally.
- **Full-file large-file hashing**: Switched default snapshot hashing (`strict` mode) to chunked full-file SHA-256 (always forced for `read_only`, `allowed_paths`, or `high` risk), and added explicit `snapshot_audit_coverage` disclosure when `lightweight` mode is used.
- **`TokenUsageTracker` `PARTIAL` & scope clarity**: Added `PARTIAL` (with `covered_agent_calls` / `total_agent_calls` and `total_tokens=None`) and `ZERO_AGENT_CALLS` statuses, explicitly noting `main_session_tokens="UNKNOWN"` so 0 subagent calls is never misrepresented as 0 main-session tokens.

### Added & Tested
- Expanded `tests/test_token_saver.py` for all v1.1.1 fixes and negative cases.
- Executed live Antigravity `run_workflow` acceptance tests (T1–T4) on isolated temporary directories.

## [1.1.0] - 2026-12-01

### Fixed & Changed
- Fixed P0 security/acceptance issues (`BLOCKED` handling, empty `NEEDS_INPUT`, git+hash snapshots, asymmetric `allowed_paths`, post-stage scope audits, immutable security locks, high-risk downgrade prevention, honest security layering).
- Implemented P1 quota optimizations (`deterministic` route, benign risk exclusions, review budget reservation, subtask-scoped context + file cache, Flash-first repair escalation, targeted re-verify, no-op repair stop).
- Added `tests/test_token_saver.py` and isolated live A/B benchmark.

## [1.0.0] - 2026-12-01

### Added
- Initial release of `token-saver.py`, `config.json`, `SKILL.md`, `README.md`, and `CHANGELOG.md`.
