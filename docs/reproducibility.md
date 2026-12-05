# Reproducibility

This document lists the environments and the exact commands that reproduce
the repository's offline results: the test suite, the simulated studies,
the frozen predictions and the figures. Live emulation commands are in the
[M6A.1 operator runbook](m6a1-operator-runbook.md) and are summarised in
section 7.

Every offline command below was run on 2026-12-04 on an earlier development snapshot in the
development container (Debian 12, Python 3.11.2, no Matplotlib, no
jsonschema). The recorded outputs and timings come from that run. Commands
that need Matplotlib or recorded Mininet artifacts were not run there; this
is stated next to each of them.

## 1. Environments

| Environment | Use | Requirements |
|---|---|---|
| Development (any OS) | Offline tests, simulated studies, offline trials, blocks and sessions, prediction checks | CPython 3.11 or later (3.11.2 and 3.14.10 are the tested versions), standard library only. Nothing to install |
| Figures | All rendered figures | `pip install -r requirements-visualization.txt` (`matplotlib==3.9.2`; `networkx==3.4.2` is pinned but not imported, see [section 8](#9-dependency-notes)). Matplotlib 3.11.2 on Python 3.14.10 also passes the rendering tests |
| Optional schema check | One test in `tests/test_m6a1_measurement_fixes.py` validates the collected fixture against the JSON Schema | `jsonschema` (any recent version). The test is skipped without it |
| Live emulation | Mininet trials | Ubuntu 24.04.5 LTS (amd64) with root; kernel modules `openvswitch`, `sch_htb`, `sch_netem`, `veth`; APT `mininet` 2.3.0-1.1, `openvswitch-switch` 3.3.9, `iperf3` 3.16, `iproute2` newer than 6.1.0 (for `tc -j class` JSON), `iputils-ping` with `-D`; a `.venv` made with `python3 -m venv --system-site-packages .venv` holding `os-ken==5.0.0` (`requirements-emulation.txt`). [`scripts/setup_ubuntu.sh`](../scripts/setup_ubuntu.sh) installs all of it; see [ubuntu-install.md](ubuntu-install.md) and [m6a1-ubuntu-tool-compatibility.md](m6a1-ubuntu-tool-compatibility.md) |

No command in sections 2–6 needs root, a network namespace, a switch or a
controller.

## 2. Run the full test suite

From the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg python3 -m unittest discover -s tests
```

| Environment | Tests | Skipped | Result | Source |
|---|---:|---:|---|---|
| Python 3.11.2 and 3.12.16, standard library only (clean clone of this release) | 1412 | 39 | OK, about 160 s | Release verification |
| Python 3.14.10 with Matplotlib and `jsonschema` (clean clone of this release) | 1412 | 0 | OK, about 280 s | Release verification |
| Python 3.11.2, standard library only (development container, earlier development snapshot) | 1346 | 39 | OK, 134–137 s (two runs) | Historical run |
| Ubuntu 24.04 `.venv` (earlier development snapshot) | 1346 | 38 | OK | Operator report, historical |

The 39 skips in the container run are all optional tests: 38 Matplotlib
rendering tests (`matplotlib not installed`) and the one `jsonschema` check
(`jsonschema is not installed`). With Matplotlib
installed the rendering tests run; M5F recorded zero Matplotlib skips on
Python 3.11.2 (Matplotlib 3.9.2) and 3.14.10 (Matplotlib 3.11.2)
([numerical reproducibility](m5f-numerical-reproducibility.md#4-cross-version-plotting-and-full-suite-execution)).

A subset runs with a file pattern, for example
`python3 -B -m unittest discover -s tests -p 'test_m6a1_*.py'`.

## 3. Reproduce the simulated studies

All output in this section is **simulated** (fluid or queue model). None
of it is a measurement. Each command refuses to write into a non-empty
directory, so give it a new path.

### 3.1 M4B study (fluid model, synthetic demand)

```sh
python3 -B scripts/run_m4b_study.py --output-dir out/m4b --jobs 4
```

- Writes `study.json` (`"kind": "simulated-synthetic"`) and `report.md`,
  plus `figures/` (seven `m4b-*` figures in PDF, SVG and PNG) when
  Matplotlib is installed. `--no-figures` skips them.
- Defaults: all 30 evaluation seeds (1000–1029), 10 sweep seeds, 4
  topologies × 6 workloads.
- Recorded run (`--no-figures --jobs 4`): exit 0, 2 min 17 s, stdout
  `{"evaluation_seeds": 30, "recorded_trials": 0, "figures": "skipped (--no-figures)"}`.
  `study.json` SHA-256 was
  `b95546858d198570ee1b2cb93126ba03e69c37db5a7df407aa36d4a46caec46a`.
  The overall table in `report.md` matches
  [m4b-model-validation.md](m4b-model-validation.md) (for example reactive
  15.10 % loss and 58.48 route changes; AdaptiveFlow 7.75 % and 1.87).
- `study.json` is byte-identical when the same command runs again at the
  same commit (`run_m4b_study.py` docstring). The M5F audit classified the
  study's statistical summaries as tolerance-level sums that were not made
  order-defined, so compare bytes only on one interpreter.
- `--recorded RUN_DIR` (repeatable) adds the simulated-versus-recorded
  discrepancy report (`discrepancy.json`, `discrepancy.md`). It needs the
  recorded run directories, which are not in the repository
  ([evidence index](evidence-index.md)).

### 3.2 M4C model validation, r1 confirmation and protocol check

Without recordings:

```sh
python3 -B scripts/run_m4c.py --output-dir out/m4c --jobs 4 --no-figures
```

With the four recorded baseline trials (on the Ubuntu host, as in
[m4c-recorded-validation.md](m4c-recorded-validation.md)):

```sh
.venv/bin/python3 scripts/run_m4c.py \
  --calibration artifacts/m2b-run-001 --calibration artifacts/m2b-run-002 \
  --evaluation artifacts/m3.2-run-006 --evaluation artifacts/m3.2-run-007 \
  --output-dir artifacts/m4c-001 --jobs 4
```

- Writes `validation.json`, `confirmation.json`, `report.md` and, with
  recordings, `recorded_validation.json` and `recorded_validation.md`;
  `figures/` holds seven `m4c-*` figures and `captions.md` when Matplotlib
  is installed.
- The runner regenerates the registered predictions and compares them with
  `protocol/m4c/predictions.json`. Only `"prediction_agreement": "exact"`
  passes; `roundoff-equivalent` and `substantive-mismatch` exit 1.
- The recorded values in the report's first table (31.70 % conventional and
  0 % reactive congested loss, 15 reactive route changes) are the aggregates
  the operator reported on 2026-11-30. They are constants in
  `adaptiveflow/validation.py` (`RECORDED_M4B`), not values read from files.
- Recorded run in the container, against the dry-run fixture copies with
  `--allow-offline-fixtures --no-figures --jobs 4`: exit 0, 1 min 22 s,
  stdout `{"recorded_trials": 4, "r1_adopted": true, "predictions_match_frozen": true, "prediction_agreement": "exact", ...}`.
  Those inputs are synthetic fixtures, so the per-trial
  `recorded_validation.*` values from that run have no evidential value.
  It only shows the pipeline works.
- Recorded run without recordings (`--no-figures --jobs 4`): exit 0,
  1 min 34 s, `"recorded_trials": 0`, `"prediction_agreement": "exact"`.
  Its `validation.json` and `confirmation.json` were byte-identical to the
  run with fixture inputs: those two files do not depend on the recordings.

### 3.3 Other offline replays

```sh
python3 -B scripts/evaluate_adaptiveflow_offline.py --output-dir out/m4a   # M4A evaluation
python3 -B scripts/run_m5a.py RUN_DIR [RUN_DIR ...]                         # M5A replay, JSON on stdout
python3 -B scripts/audit_m5b.py RUN_DIR [RUN_DIR ...]                       # read-only evidence audit
```

`run_m5a.py` labels every evaluation `"evidence_kind": "simulated"`, even
when its input is a recording. `audit_m5b.py` exits 2 when the gate is
blocked; on the historical format it is always blocked, because those runs
lack the captures the prospective protocol needs
([m5b-measurement-readiness.md](m5b-measurement-readiness.md)).

## 4. Verify the frozen predictions

The pre-registered predictions and the reserve-seed companion are frozen.
Their fingerprints are:

| File | SHA-256 |
|---|---|
| `protocol/m4c/predictions.json` | `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8` |
| `protocol/m4c/predictions-reserve-3021-3040.json` | `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2` |

```sh
sha256sum protocol/m4c/predictions.json protocol/m4c/predictions-reserve-3021-3040.json

# Regenerate the registered predictions and compare (about 3 s). Prints: exact
python3 -B -c "import json; from adaptiveflow.m4c import pre_registered_predictions as p, compare_predictions as c; print(c(json.load(open('protocol/m4c/predictions.json')), p()).value)"

# Verify the reserve companion. Prints: verified
python3 -B -c "from adaptiveflow.reserve_companion import verify_reserve_companion as v; print(v('protocol/m4c/predictions-reserve-3021-3040.json')['status'])"
```

All three were run for this document: the hashes match, the comparison
printed `exact` and the companion printed `verified`. The tests
`test_frozen_predictions_are_reproducible` (`tests/test_adaptiveflow_m4c.py`)
and `test_reserve_companion_sha256_and_verification`
(`tests/test_m5f_reproducibility.py`) check the same things in the suite.

## 5. Offline trials, blocks and sessions

These run the real runner with the offline mock backend on a virtual clock.
Their output is `offline-dry-run` with synthetic telemetry and a
`capture/FIXTURE` marker; it is never measured. Validation purposes accept
only seeds outside 3001–3040.

```sh
# One trial of one arm (0.35 s). Exit 0 and execution_verified: true
python3 -B scripts/run_m6a_trial.py --arm adaptiveflow-r1 --seed 9001 \
  --mode offline --purpose non-pilot-validation --output-dir out/trial

# One block: four arms in the frozen order, cooldowns recorded, not slept (0.8 s)
python3 -B scripts/run_m6a_block.py --seed 9001 --topology diamond-v1 \
  --mode offline --purpose non-pilot-validation --output-dir out/block

# The purpose gate: exit 2, nothing created
python3 -B scripts/run_m6a_block.py --seed 3001 --topology diamond-v1 \
  --mode offline --purpose pilot --output-dir out/refused; echo "exit=$?"

# Collect the trial's capture; labelled synthetic because of the fixture marker
python3 -B scripts/collect_m5e_capture.py --run-dir out/trial \
  --output out/capture --source-execution-mode offline-dry-run
```

Recorded results: the trial exited 0 with
`execution_verified: true` (120 decision records, 1 route change). The
block exited 0 with `status: eligible`, `evidence_kind: synthetic`,
`measured: false` and the arm order `adaptiveflow-r1-no-forecast`,
`reactive-congestion-v1`, `adaptiveflow-r1`, `conventional-shortest-path`
for seed 9001. The gate printed
`purpose 'pilot' runs only in live mode, not 'offline'; nothing was created`
and exited 2. The collector exited 0 with `status: ready`,
`capture_kind: synthetic`, schema `mapleleaf.instrumentation-capture-v3`.

`scripts/run_m6a_session.py --seeds 9001 9002 --mode offline --purpose non-pilot-validation --output-dir out/session`
runs both topologies per seed in the same way.

## 6. Regenerate figures

All figure commands need Matplotlib (section 1) and were not run in the
development container. Figures carry their evidence label in the footer.

| Figures | Command | Inputs | Evidence label |
|---|---|---|---|
| M4B, 7 figures (+ `m4b-recorded-vs-simulated` with `--recorded`) | `scripts/run_m4b_study.py` (section 3.1) | none | simulated |
| M4C, 7 figures + `captions.md` | `scripts/run_m4c.py` (section 3.2) | optional recordings | simulated (recorded values are labelled RECORDED) |
| M2C, 5 figures (topology, goodput, loss, RTT, bottleneck utilisation) | `scripts/generate_figures.py --summary artifacts/m2b-run-001/summary.json --summary artifacts/m2b-run-002/summary.json --output-dir artifacts/figures` | recorded `summary.json` files | measured when every input is `live-mininet`, otherwise synthetic |
| M3, 3 figures | `scripts/generate_figures.py --decision-log ... --compare-baseline ... --compare-reactive ...` | recorded summaries and decision log | as above |
| M3.3, 7 figures + `captions.md` + `comparison_data.json` | `scripts/generate_comparative_figures.py --conventional artifacts/m2b-run-001 --conventional artifacts/m2b-run-002 --reactive artifacts/m3.2-run-006 --reactive artifacts/m3.2-run-007 --output-dir artifacts/figures-m3.3` | four recorded run directories | measured or synthetic, per input |

Details: [figure-generation.md](figure-generation.md) and
[m3.3-comparative-figures.md](m3.3-comparative-figures.md). Rendered bytes
differ between Matplotlib versions and builds; no test compares image
bytes. Compare `comparison_data.json`, `study.json` and the JSON reports
instead.

## 6a. Measured-results analysis (M6A.2)

`adaptiveflow/measured_analysis.py` analyses live trial run directories, or
block and session logs, with the frozen statistical procedures. Inputs that
are not unmarked `live-mininet` captures are never labelled measured. Until
live trials exist, the only committed output is the operator-reported
recorded summary, which this command regenerates byte for byte:

```sh
python3 -B scripts/run_m6a2_analysis.py --recorded-summary --output-dir "$(mktemp -d)/summary"
```

Run `python3 -B scripts/run_m6a2_analysis.py --help` for the run-directory
and log forms.

## 7. Live emulation (not run here)

Live commands need root on the Ubuntu host and Johaan's authorisation. The
[operator runbook](m6a1-operator-runbook.md#4-ubuntu-validation-commands)
lists them with non-pilot seeds 9001 and 9002, and section 5 of it lists the
acceptance criteria. No AdaptiveFlow trial and no protocol seed has been
run live.

## 8. Cross-version determinism

- CPython 3.12 changed the algorithm of the built-in `sum()` for floats.
  Every float sum that reaches serialised output uses a fixed left-to-right
  order (`mapleleaf.numeric.sequential_float_sum`,
  `adaptiveflow.simulator.plain_sum`, `adaptiveflow.m4c._registered_sum`).
- Both frozen prediction files and all 2,880 files of 480 mock runs are
  byte-identical on Python 3.11.2 and 3.14.10; the committed fixture
  capture is byte-identical too
  ([m5f-numerical-reproducibility.md](m5f-numerical-reproducibility.md)).
- Two queue-model route sums in `adaptiveflow/queueing.py` still use the
  built-in `sum`; they are exact because every diamond route has two core
  links. A topology with three or more core links per route would need the
  same fix.
- Statistical summaries in the M4B study and figure display values are
  compared with tolerances, not bytes.

## 9. Dependency notes

An import audit of every tracked `.py` file at `368e2d2` found these
third-party imports:

| Package | Imported by | Declared in |
|---|---|---|
| `os_ken` | `mapleleaf/controller.py` (guarded), `scripts/osken_launcher.py` | `requirements-emulation.txt` (`os-ken==5.0.0`) |
| `mininet` | `mapleleaf/mininet_adapter.py` (lazy, live only) | APT package `mininet`, visible through `--system-site-packages` |
| `matplotlib` | `visualization/`, `adaptiveflow/figures.py`, `adaptiveflow/m4c_figures.py` (lazy) and rendering tests | `requirements-visualization.txt` |
| `jsonschema` | one optional test | not declared; optional |
| `networkx` | nothing | `requirements-visualization.txt` (pinned, unused) |

`tests/fixtures/fake_osken/` is a test stand-in for `os_ken`, not a
dependency.
