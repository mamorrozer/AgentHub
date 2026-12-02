# Small Swarm Template — Code Review & Repair (Preview / Quota-Guarded)

Use in interactive `/swarm` when auditing a multi-module PR where read-only review and targeted repair benefit from isolated ownership. Keep swarm size <= 3 workers.

## Swarm Roster & Ownership

1. `sec-reviewer` (workspace: `inherit`, model: `pro` / cross-family)
   - Owns: read-only security & boundary audit (credentials, path traversal, timeouts).
   - Done: posts compact findings JSON path (`outputs/sec_findings.json`).
2. `logic-reviewer` (workspace: `inherit`, model: `flash`)
   - Owns: read-only correctness, edge-case, and test-coverage audit.
   - Done: posts compact findings JSON path (`outputs/logic_findings.json`).
3. `repair-worker` (workspace: `share`, model: `flash`)
   - Owns: applies minimal patches for critical/high findings referenced by the two JSON files and re-runs tests.
   - Done: writes `outputs/repair_report.json` + passing test log ref.
