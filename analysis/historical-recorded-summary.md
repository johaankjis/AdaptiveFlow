# M6A.2 recorded summary (operator-reported, descriptive)

Analysis kind: **measured-operator-reported-summary** (schema `mapleleaf.m6a2-historical-recorded-summary-v1`).
Source: `adaptiveflow/validation.py` (sha256 `cc175df3a8d90813df26dbd7b0b98cf027469b684063af58264d210c74fc00d4`), recorded by the operator, 2026-11-30 (as frozen in RECORDED_M4B).
Only the operator-reported recorded M4B values frozen in `adaptiveflow/validation.py` `RECORDED_M4B` appear here; the raw recordings are on the operator's Ubuntu host and are **not** in this repository.

| arm | set | runs | recorded congested-phase loss % | recorded route changes |
|---|---|---|---|---|
| conventional | calibration | m2b-run-001, m2b-run-002 | 31.7 | 0 |
| reactive | evaluation | m3.2-run-006, m3.2-run-007 | 0.0 | 15 |

## Interpretation caveats

- loss is the congested-phase loss (the quantity the M4B discrepancy table reports); each value describes the policy's trials as a whole (a single trial or the mean of two is not stated)
- these are operator-reported summary values, not raw traces: the raw recordings are on the operator's Ubuntu host and are not in this repository
- run directories of the same names under /tmp/mdemo-study-artifacts are synthetic fixtures (execution_mode offline-dry-run, experiment_id m3.3-synthetic-fixture) and are NOT the source of these values

## Confirmatory eligibility: NOT eligible

- operator-reported summary values only: no raw per-trial recordings exist in this repository, so no M4C capture metric can be recomputed and no capture can be collected
- these are separate single-policy recordings (conventional and reactive), not complete four-arm (seed, topology) M4C blocks
- the recorded trials are historical (M4B) and are not protocol seeds 3001-3040
- descriptive summary only (preliminary): no p-values, no significance claims
- Note: every value is quoted verbatim from adaptiveflow/validation.py RECORDED_M4B; the frozen module is the single source and it is never modified
- Note: the M4B fluid-model replay values in the same constant are simulated, are not repeated here, and never enter any measured summary
