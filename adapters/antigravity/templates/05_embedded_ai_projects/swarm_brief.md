# Small Swarm Template — Embedded AI Projects (Preview / Quota-Guarded)

Use in interactive `/swarm` for edge-AI deployment split across preprocessing/quantization, memory verification, and host parity testing. Keep swarm size <= 3 workers.

## Swarm Roster & Ownership

1. `quant-pipeline` (workspace: `share`, model: `pro`)
   - Owns: `src/infer_pipeline.py` / `src/preproc.c` + `outputs/budget_report.json` (operator map + SRAM/Flash ceiling).
   - Done: quantized pipeline + `budget_report.json` ref posted.
2. `parity-tester` (workspace: `share`, model: `flash`)
   - Owns: `tests/test_infer_pipeline.py` (host int8 vs fp32 tolerance & edge-case tests).
   - Done: parity test report ref (`outputs/parity_report.json`).
3. `edge-reviewer` (workspace: `inherit`, model: `pro` / cross-family)
   - Owns: verifies `peak_arena_kb <= target_sram_kb` and zero dynamic heap allocation in inference hot path.
   - Done: writes `outputs/review.json` and closes board.
