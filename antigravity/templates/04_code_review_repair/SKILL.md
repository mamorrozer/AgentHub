---
name: agenthub-code-review-repair
description: >-
  Use for cross-family independent code review and targeted repair: audit
  correctness, edge cases, and security boundaries, emit findings JSON, apply
  minimal repairs, and verify fixes.
---

# Code Review & Repair Skill

## Guardrails

- **Cross-family independence**: Prefer `claude-sonnet-5-5-medium` (`mode: plan`) to review Gemini-authored code, and `gemini-4-neon-medium` to review Claude-authored code.
- **No silent approval**: Report only verified findings with file path, line range, severity, and concrete fix guidance.
- **Artifact-ref handoff**: Repair receives only `outputs/review.json` ref, not full conversation history.

## Procedure

1. Inspect target files and tests in read-only/plan mode.
2. Write structured findings to `outputs/review.json` (`severity: critical|high|medium|low`, `file`, `lines`, `issue`, `fix`).
3. Apply targeted repairs for `critical`/`high` findings, run local tests, and emit `outputs/repair_report.json` + `outputs/artifact.json`.
