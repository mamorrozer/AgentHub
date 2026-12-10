# AgentHub v0.5 core test report

Baseline: `67f6fe11315812b96a676fc81032583ec70ae683`. Build: `v05-core-20261210-r1`.

Full Python regression: **541 run / 536 pass / 5 existing skips / 0 failures / 0 errors**. All 492 baseline cases remain; the existing 487 passes have no regression. New cases: 49 (11 sessions, 13 onboarding, 18 lifecycle, 5 migration, 2 binding scope).

| Suite | Outcome | Counts |
|---|---|---|
| doctor | PASS | {"reported": false} |
| focused | PASS | {"reported": true, "run": 50, "pass": 50, "failures": 0, "errors": 0, "skipped": 0, "expected failures": 0, "unexpected successes": 0} |
| key_subset | PASS | {"reported": true, "run": 38, "pass": 38, "failures": 0, "errors": 0, "skipped": 0, "expected failures": 0, "unexpected successes": 0} |
| full_unit | PASS | {"reported": true, "run": 541, "pass": 536, "failures": 0, "errors": 0, "skipped": 5, "expected failures": 0, "unexpected successes": 0} |
| antigravity | PASS | {"reported": true, "run": 19, "pass": 19, "failures": 0, "errors": 0, "skipped": 0, "expected failures": 0, "unexpected successes": 0} |
| af05_recovery | PASS | {"reported": true, "run": 22, "pass": 22, "failures": 0, "errors": 0, "skipped": 0, "basis": "suite JSON summary"} |
| af05_integration | PASS | {"reported": true, "run": 10, "pass": 10, "failures": 0, "errors": 0, "skipped": 0, "basis": "suite JSON summary"} |
| af05_bypass | PASS | {"reported": true, "run": 10, "pass": 10, "failures": 0, "errors": 0, "skipped": 0, "basis": "suite JSON summary"} |
| ui_time | PASS | {"reported": true, "tests": 2, "pass": 2, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| ui_lifecycle | PASS | {"reported": true, "tests": 4, "pass": 4, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| browser_probe_contract | PASS | {"reported": true, "tests": 4, "pass": 4, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| panel_browser | PASS | {"reported": true, "tests": 4, "pass": 4, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| local_bridge | PASS | {"reported": true, "tests": 45, "pass": 45, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| unified_tools | PASS | {"reported": true, "tests": 15, "pass": 15, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |
| browser_adapter | PASS | {"reported": true, "tests": 23, "pass": 23, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0} |

Exit codes and original log hashes: [V05_TEST_RESULTS.json](V05_TEST_RESULTS.json). Test-source snapshot: `sha256:05e25dd2b6bf4d4e3d0d110f91f116055eafb1ac9d87cb47ef001d83841e3ea2`.

The original final8 evidence remains unchanged. The first v0.5 freeze was retained after independent installation exposed ancestor MCP diagnostics; R1 narrows default diagnostics and preserves explicit external inspection and stale-binding checks. The original stale-binding test still executes against an actual stale local config; no test was skipped to obtain a pass.

Candidate installation and real TTY acceptance are NOT_RUN at this source freeze. Post-freeze actual results live in the final local delivery report and the branch delivery status. Frozen archive bytes are never overwritten by later report updates.

All synthetic tests are TEST_ONLY. Production Gemini/Codex Workers remain BLOCKED in this core workstream; their integration belongs to Gemini. License is UNRESOLVED_PENDING_OWNER_DECISION; publishable=false.
