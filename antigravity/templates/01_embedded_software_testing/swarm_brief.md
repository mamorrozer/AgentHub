# Small Swarm Template — Embedded Software Testing (Preview / Quota-Guarded)

Use only in an interactive `/swarm` session when multiple independent firmware modules need parallel host-side harness creation. Keep swarm size <= 3 workers.

## Swarm Roster & Ownership

1. `hal-mock` (workspace: `share`, model: `flash`)
   - Owns: `tests/mocks/` (register stubs, DMA/ISR mock headers, deterministic fault injection).
   - Done: host-compilable mock headers + summary artifact ref (`outputs/mock_ref.json`).
2. `unit-cases` (workspace: `share`, model: `flash`)
   - Owns: `tests/unit/` (ring-buffer, state-machine, error-path tests consuming `hal-mock` artifact ref).
   - Done: all host tests pass locally + `outputs/test_report.json`.
3. `emb-reviewer` (workspace: `inherit`, model: `pro` or cross-family)
   - Owns: read-only verification of `outputs/mock_ref.json` + `outputs/test_report.json` against MISRA/ISR safety rules.
   - Done: writes `outputs/review.json` and reports concise verdict on the board.

## Quota & Handoff Rules

- Never transfer full source trees or chat logs on the board; pass only file paths, SHA-256, and <= 300-char summaries.
- Kill workers immediately after landing their artifact refs (`swarm` `kill`).
