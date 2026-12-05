# Paper Provenance and Traceability Guide (`paper/`)

This directory contains the Track C submission manuscript for the **MapleLeaf / AdaptiveFlow** SDN routing research project (`docs/m6a2-submission-contract.md`, base commit `244f4d15fdb0c93d0a96844c7214d63b42d24f6b`, contract commit `368e2d2`).

## Files in `paper/`

| File | Purpose |
| :--- | :--- |
| `paper/paper.md` | Complete 10-section academic manuscript (~6,300 words) with LaTeX math, 7 tables, strict evidence labels, and Section 7.6 stating that no additional measured results were obtained before submission. |
| `paper/references.md` | Companion standalone list of all 23 references, checked against Crossref, USENIX and JSTOR records (`0` unverified). |
| `paper/claims-ledger.md` | Exhaustive audit table mapping **every numerical claim** in `paper/paper.md` to its exact repository file (path + key/line) and evidence label. |
| `paper/README.md` | This provenance, section-mapping, and offline-reproduction guide. |

## Strict Evidence Labels

Every number in `paper/paper.md` and `paper/claims-ledger.md` carries one of four mutually exclusive provenance labels:

1. **`measured (operator-reported recorded summary)`** — The *only* measured Mininet values present in the repository: the operator-reported summary numbers in `adaptiveflow/validation.py:RECORDED_M4B` (lines 58–74) and `docs/m4c-model-refinement.md` §1 (lines 19–22), representing historical Ubuntu runs `m2b-run-001/002` (conventional: `31.70 %` congested-phase loss, `0` route changes) and `m3.2-run-006/007` (reactive: `0.0 %` / `"0 %"` congested-phase loss, `15` route changes). Raw per-run recordings reside solely on the operator's Ubuntu host and are not in the repository. Interpretation caveats from `RECORDED_M4B` (congested-phase loss only; single trial vs. mean of two unstated) are reproduced verbatim in Section 7.1.
2. **`simulated`** — Outputs of the offline queue-less fluid model (`adaptiveflow/network.py`) or zero-fitted-parameter queue-aware model (`adaptiveflow/queueing.py`) documented in `docs/m4a-adaptiveflow-design.md`, `docs/m4b-model-validation.md`, `docs/m4c-model-refinement.md`, and computed by `adaptiveflow/validation.py`.
3. **`pre-registered prediction (simulated)`** — Frozen queue- and fluid-model predictions generated before any prospective live trial in `protocol/m4c/predictions.json` (primary seeds `3001`–`3020`, SHA-256 `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8`) and `protocol/m4c/predictions-reserve-3021-3040.json` (reserve seeds `3021`–`3040`, SHA-256 `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2`), summarized in `docs/m4c-experimental-protocol.md` §9.
4. **`protocol/design constant`** — Frozen algorithm parameters, topology capacities/delays, workload schedules, statistical thresholds, test counts, and emulator constants specified directly in repository code/protocol files.

### Excluded Synthetic Fixtures (`/tmp/mdemo-study-artifacts`)

During provenance auditing, `/tmp/mdemo-study-artifacts/{m2b-run-001,m2b-run-002,m3.2-run-006,m3.2-run-007}/summary.json` were verified to carry `"execution_mode": "offline-dry-run"` and `"experiment_id": "m3.3-synthetic-fixture"`, and `/tmp/mdemo-study-artifacts/m4b-study-001` is a synthetic extract. **Zero numbers from `/tmp/mdemo-study-artifacts` are reported as empirical results anywhere in `paper/paper.md`.**

## Section- and Table-to-Source Map

| Paper Location | Primary Repository Sources |
| :--- | :--- |
| Section 3 (Motivation, `diamond-v1`, reactive oscillation) | `scenarios/diamond-v1.json`, `mapleleaf/workload.py`, `mapleleaf/reactive.py`, `adaptiveflow/validation.py` |
| Section 5 & Table 1 (Algorithm, frozen parameters, G1–G3) | `docs/m4a-adaptiveflow-design.md`, `adaptiveflow/policies.py`, `adaptiveflow/predictor.py`, `tests/test_adaptiveflow.py` |
| Section 5.4 (Fluid vs. queue model, `1,000`-pkt netem, `1,066`-B frame) | `adaptiveflow/network.py`, `adaptiveflow/queueing.py`, `docs/m4c-model-refinement.md` §2 |
| Section 5.5 (Offline-verified M5A–M6A.1 integration & capture) | `docs/m5a-adaptiveflow-integration.md` through `docs/m6a1-operator-runbook.md`, `docs/m6a2-submission-contract.md` |
| Section 6 (Suite, seed split, historical setup, protocol + Amendment 1) | `adaptiveflow/suite.py`, `adaptiveflow/m4c.py`, `docs/m4c-experimental-protocol.md`, `docs/m4c-protocol-amendment-1.md`, `docs/m5f-numerical-reproducibility.md` |
| Section 7.1 & Table 2 (Historical baselines) | `adaptiveflow/validation.py:RECORDED_M4B`, `docs/m4c-model-refinement.md` §1, `docs/m5c-instrumentation-readiness.md` |
| Section 7.2 & Table 3 (Calibration/evaluation & outage bound) | `adaptiveflow/validation.py`, `docs/m4c-model-refinement.md` §3, `docs/m4c-recorded-validation.md` |
| Section 7.3 & Tables 4–5 (Four-arm comparison & ranking reversal) | `docs/m4b-model-validation.md` §4 & §6.2, `docs/m4c-model-refinement.md` §4 |
| Section 7.4 & Table 6 (Ablation, `r1` adoption, overshoot, negative cases) | `docs/m4b-model-validation.md` §5 & §7, `docs/m4c-model-refinement.md` §5–6, `docs/m4a-adaptiveflow-design.md` |
| Section 7.5 & Table 7 (Pre-registered predictions) | `protocol/m4c/predictions.json`, `protocol/m4c/predictions-reserve-3021-3040.json`, `docs/m4c-experimental-protocol.md` §9 |
| Section 7.6 (Pending prospective study) | `docs/m6a2-submission-contract.md`, `docs/m6a1-operator-runbook.md` |

## Reproducing Offline Numbers Locally

All simulated numbers and frozen prediction digests can be verified offline from the repository root without Mininet:

```bash
# 1. Verify frozen pre-registered prediction SHA-256 digests
sha256sum protocol/m4c/predictions.json protocol/m4c/predictions-reserve-3021-3040.json

# 2. Reproduce Table 3 validation and swap-outage bounds directly from code
python3 -c "from adaptiveflow.validation import validate_against_reported, outage_bound; \
import json; print(json.dumps(validate_against_reported(), indent=2)); \
print(outage_bound(recorded_loss_pct=0.0, resolution_pct=0.005)); \
print(outage_bound(recorded_loss_pct=0.0, resolution_pct=0.5))"

# 3. Regenerate full M4B and M4C offline studies (fresh run, never /tmp extracts)
python3 scripts/run_m4b_study.py --output-dir /tmp/repro-m4b --jobs 4
python3 scripts/run_m4c.py --output-dir /tmp/repro-m4c --jobs 4
```
