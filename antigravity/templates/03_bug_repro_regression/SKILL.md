---
name: agenthub-bug-repro
description: >-
  Use when reproducing a reported defect, isolating the minimal failing test,
  applying a surgical repair, and running regression verification with compact
  artifact-reference handoffs.
---

# Bug Reproduction & Regression Testing Skill

## Procedure

1. **Reproduce first**: Write a minimal deterministic failing test (`outputs/repro_test.py`) that fails before any code edit, and record the exact failure signature in `outputs/repro_ref.json`.
2. **Surgical repair**: Fix the root cause only (avoid unrelated refactors) using the `repro_ref.json` summary rather than loading full history.
3. **Regression check**: Re-run `repro_test.py` plus adjacent tests; confirm 0 failures and write `outputs/regression.json` + `outputs/artifact.json`.
4. **Handoff**: Pass only artifact paths, SHA-256 digests, and pass/fail counts.
