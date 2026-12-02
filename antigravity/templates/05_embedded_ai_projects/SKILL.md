---
name: agenthub-embedded-ai
description: >-
  Use for embedded AI / TinyML / Edge NPU projects (CMSIS-NN, TFLite Micro,
  K230/ONNX int8): compute SRAM/Flash tensor arena budgets, validate int8/fp32
  quantization parity, and emit compact artifact references.
---

# Embedded AI Projects Skill

## Guardrails

- **Hard memory ceiling**: Verify peak tensor arena SRAM + weight Flash against target MCU/NPU limits before approving any pipeline.
- **No dataset dump**: Never load full calibration datasets or model weights into conversation context; pass schema/shape summaries and parity error metrics only.
- **Zero secret access / no paid overages**: Keep `paid_overage_enabled=false`.

## Procedure

1. Parse model input/output shapes, operator list, and target SRAM/Flash budget.
2. Generate deterministic pre/post-processing + int8 quantization parity harness (`outputs/infer_pipeline.py`) and memory report (`outputs/budget_report.json`).
3. Run host parity tests comparing float32 reference vs quantized output within specified tolerance.
4. Emit `outputs/artifact.json` (`agenthub.client-integration.artifact/1`).
