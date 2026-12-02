---
name: agenthub-python-dev
description: >-
  Use for Python and general software development tasks: implement clean,
  well-typed modules, run local unit tests, and produce verified
  outputs/artifact.json metadata with compact artifact-reference handoffs.
---

# Python & General Development Skill

## Guardrails

- **Outputs scoping**: Write generated source and metadata strictly inside the assigned workspace or `outputs/` directory.
- **Model discipline**: Use `fast_implementation` (`gemini-4-hydrogen-medium`) for routine modules, `complex_coding` (`gemini-4-neon-medium`) for multi-file architecture, and `independent_review` (`claude-sonnet-5-5-medium`) for cross-family review.
- **Artifact-ref handoff**: Pass only output file paths, SHA-256, and concise change summaries to downstream stages.

## Procedure

1. Read only the target specification and directly referenced interfaces.
2. Implement clean, typed code with docstrings and explicit error handling.
3. Run syntax/unit verification locally before finalizing.
4. Emit `outputs/artifact.json` (`agenthub.client-integration.artifact/1`).
