# Submission checklist and manifest

Nothing is pushed, merged or submitted without Johaan's approval
([submission contract](docs/m6a2-submission-contract.md)). The manager
(Claude Code) integrates the tracks on `m6a2-submission` and fills in the
final commit below.

## Identity

| Field | Value |
|---|---|
| Repository | MapleLeaf / AdaptiveFlow |
| Integration branch | `m6a2-submission` |
| Base commit | `244f4d15fdb0c93d0a96844c7214d63b42d24f6b` (M6A.1) |
| Contract commit | `368e2d2` (M6A.2 submission contract) |
| Final submission commit | `<FINAL SHA: filled in by the manager>` |
| Approved by | `<Johaan, date: filled in on approval>` |

## What is included

| Item | Location |
|---|---|
| Source code | `mapleleaf/`, `adaptiveflow/`, `visualization/`, `scripts/` |
| Offline test suite and synthetic fixtures | `tests/` |
| Frozen protocol, predictions and reserve companion | `protocol/m4c/`, `docs/m4c-experimental-protocol.md`, `docs/m4c-protocol-amendment-1.md` |
| Topology and schemas | `scenarios/`, `schemas/` |
| Front page, architecture, reproducibility, evidence index | `README.md`, `docs/architecture.md`, `docs/reproducibility.md`, `docs/evidence-index.md` |
| Design notes, milestone reports, runbooks | `docs/`, `ROADMAP.md` |
| Dependency pins | `requirements-emulation.txt`, `requirements-visualization.txt` |
| Operator validation log (Track A) | `docs/m6a2-operator-log.md`, if committed by the manager |
| Measured-data analysis (Track B) | `adaptiveflow/measured_analysis.py`, `scripts/run_m6a2_analysis.py`, `tests/test_m6a2_analysis.py`, `analysis/`, if integrated |
| Paper (Track C) | `paper/`, if integrated |

## What is excluded

- **Recorded Mininet runs.** `m2b-run-001/002` and `m3.2-run-006/007`
  stay on the operator's Ubuntu host under `artifacts/`, which `.gitignore`
  now ignores. The copies in `/tmp/mdemo-study-artifacts` on the
  development host are synthetic fixtures, not the recordings
  ([evidence index](docs/evidence-index.md#the-copies-in-tmpmdemo-study-artifacts-are-not-measured)).
- **Generated outputs.** Simulated study outputs, offline trial outputs
  and rendered figures are regenerated, not committed
  ([reproducibility](docs/reproducibility.md)).
- **Environments and private files.** `.venv/`, caches, keys and local
  settings (see `.gitignore`).

## Verification (at `368e2d2`, Track D)

| Check | Command | Result |
|---|---|---|
| Full suite, Python 3.11.2, standard library only | `PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg python3 -m unittest discover -s tests` | 1346 tests, OK, 39 skipped |
| Full suite, Ubuntu `.venv` at `244f4d1` | same | 1346 tests: 1308 passed, 38 skipped (contract) |
| Prediction fingerprint | `sha256sum protocol/m4c/predictions.json` | `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8` |
| Reserve companion fingerprint | `sha256sum protocol/m4c/predictions-reserve-3021-3040.json` | `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2` |
| Prediction regeneration | `compare_predictions(...)` ([reproducibility §4](docs/reproducibility.md#4-verify-the-frozen-predictions)) | `exact` |
| Reserve companion | `verify_reserve_companion(...)` | `verified` |
| M4C pipeline | `scripts/run_m4c.py --no-figures` | exit 0, `prediction_agreement: exact`, `r1_adopted: true` |
| M4B study | `scripts/run_m4b_study.py --no-figures` | exit 0, 30 evaluation seeds |
| Offline trial, block, purpose gate, collector | [reproducibility §5](docs/reproducibility.md#5-offline-trials-blocks-and-sessions) | exit 0, 0, 2 (refused) and 0 (`synthetic`) |
| Whitespace | `git diff --check 368e2d2 HEAD` | clean |

The manager repeats the suite and the fingerprint checks on the final
commit:

- [ ] full suite passes on Python 3.11 (and on the Ubuntu `.venv`);
- [ ] both prediction fingerprints match the values above;
- [ ] `git diff --stat 244f4d1 <final>` touches no frozen path
      (`protocol/`, `scenarios/`, existing `schemas/`, the frozen
      `adaptiveflow` modules, `docs/m4c-*.md`, `mapleleaf/`,
      `tests/fixtures/`);
- [ ] every figure and number in `paper/` traces to the
      [evidence index](docs/evidence-index.md) with its label;
- [ ] Johaan approves the submission.

## Known limitations

- Measured data: two historical trials each for conventional and reactive
  routing (seed 42, `diamond-v1`). No AdaptiveFlow trial has been measured.
- The registered prospective study (pilot and formal) has not been run. No
  statistical significance is claimed.
- AdaptiveFlow's integration with the controller and runner is verified
  offline only. M6A.2 operator validation results, if any, are in
  `docs/m6a2-operator-log.md`.
- Simulated results depend on fluid and queue models whose comparison with
  the recorded aggregates was not blind.
- The full list is in the [README](README.md#limitations) and the
  [operator runbook](docs/m6a1-operator-runbook.md#6-readiness-verdict-for-the-prospective-pilot).

## Contact and approval

Johaan approves the submission. Questions about the code go to the
integration manager through the project thread.
