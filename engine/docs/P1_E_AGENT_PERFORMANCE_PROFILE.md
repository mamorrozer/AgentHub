# AH-NEXT-13 P1-E: Agent Performance Profile

This isolated workstream adds a versioned JSON schema, pure Python profile helpers, a deterministic synthetic fixture, and a read-only report command. It does not connect to clients or modify routing.

## Observation types

Each row has exactly one `observation_type`:

- `USER_OBSERVED`: qualitative user report, always `PROVISIONAL`, with validated source, date, and `USER_REPORT` provenance. It never contributes to measurement denominators.
- `BENCHMARK_MEASURED`: synthetic or benchmark evidence. It appears in statistics only when explicitly selected and is never read by production recommendation logic.
- `PRODUCTION_MEASURED`: measured production evidence. This is the default statistics filter and the only type used for recommendations.

Measured rows require agent/client/model identity, effort, task class, complexity, outcome, raw dimensions, run and attempt references, evidence URI and SHA-256, and either timezone-aware start/finish timestamps or an observed duration. Missing cost, token, or latency values remain null. No unknown provenance is synthesized.

## Statistics

Comparison groups are keyed by agent, model, effort, task class, and complexity. When a query spans multiple groups, per-group statistics are returned and aggregate medians/rates are suppressed.

- Success rate uses resolved `SUCCESS`/`FAILURE` outcomes; acceptance rate uses known boolean observations. Both return sample counts.
- Median values require at least 3 valid samples in that comparison group. P95 uses nearest-rank and requires at least 20 valid latency samples.
- Cost and token values are `UNKNOWN` when no such measurements exist; with one or two samples their medians are withheld as `INSUFFICIENT_SAMPLES`.
- Recommendations require task class, complexity, and effort scope, use only `PRODUCTION_MEASURED` rows with at least 20 resolved outcomes, and return an advisory candidate. This floor is fixed and cannot be lowered by callers. Acceptance rate is reported but does not break recommendation ties. The helper never edits the supplied routing object.
- If eligible candidates have equal success rates, alphabetical agent/model order selects a stable display candidate; that tie-break is not quality evidence.

The initial profile contains exactly the four qualitative observations from `AH_NEXT_13_PLAN_AND_AGENT_PERFORMANCE_PROFILE.md`, dated `2026-11-29`. Relative speed and task fit are not numeric performance or quality claims; all unspecified orderings remain unknown.

## Commands

Run focused tests:

```powershell
python -B tests/run_profile_tests.py
```

Read production measurements without modifying the profile:

```powershell
python -B tools/profile_report.py profiles/initial_profile.json --task-class review --complexity medium --effort medium
```

Inspect the synthetic benchmark explicitly:

```powershell
python -B tools/profile_report.py benchmarks/fixtures/synthetic_profile.json --observation-type BENCHMARK_MEASURED --task-class synthetic_fixture --complexity fixed --effort fixed-medium
```

Build deterministic local synthetic statistics only:

```powershell
python -B -c "from synthetic_benchmark import run_synthetic_benchmark; import json; print(json.dumps(run_synthetic_benchmark(), indent=2))"
```

The synthetic rows use `BENCHMARK_MEASURED`, deterministic fixture identities, and synthetic evidence URIs/hashes. They make no subprocess or network calls and cannot supply production recommendations.

Real-client benchmark status: `NOT_RUN`.
