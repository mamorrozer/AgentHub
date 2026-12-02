---
name: agenthub-embedded-testing
description: >-
  Use for embedded software testing (STM32/RTOS/HAL/drivers): build host-side
  unit tests, mock registers/ISR boundaries, verify DMA/ring-buffer limits, and
  emit compact artifact-reference outputs without loading full project history.
---

# Embedded Software Testing Skill

Use this skill for deterministic host-side verification of C/C++/MicroPython firmware modules.

## Guardrails

- **Host-safe boundaries**: Test firmware logic on host via mock HAL/registers, Unity/Ceedling, or Python `ctypes` harnesses; never flash hardware or access serial/COM devices without explicit user instruction.
- **Artifact-reference handoff**: Pass only `path` + `sha256` + concise summary between test generation and review stages.
- **Zero secrets / no paid overages**: Never inspect credentials or `~/.gemini/`; keep `paid_overage_enabled=false`.

## Procedure

1. Read only the target header/source files and peripheral register map (skip unrelated build artifacts).
2. Enumerate boundary conditions: ISR re-entrancy, DMA buffer wrap, integer overflow, null pointers, timeout watchdog, and error return codes.
3. Generate host-runnable unit tests under `outputs/emb_test_harness.py` (or `tests/`) and run them locally.
4. Emit `outputs/emb_test_report.json` and `outputs/artifact.json` (`agenthub.client-integration.artifact/1`).
