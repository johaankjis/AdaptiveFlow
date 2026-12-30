# M5F Numerical Reproducibility and Cross-Version Verification

This note records the M5F worker C numerical reproducibility audit, the
distinction between Python floating-point summation algorithms, the
classification and remediation of production float-summation sites, the
frozen M4C prediction verification on Python 3.11 and 3.14, and the
cross-version Matplotlib test execution.

**Independent review correction (M5F integration).** The first version of
this note classified the simulator's summary sums as tolerance-only. They
are not: offline mock runs serialise them into `summary.json`. Section 2
now records the fix. The manager repeated the reviewer's experiment with
480 mock runs (2,880 files) under Python 3.11.2 and 3.14.10:

| Code | Files that differ, 3.11 vs 3.14 |
|---|---|
| Before the fix | 64 (32 `summary.json` and their 32 manifests) |
| After the fix | 0 |

On Python 3.11, every one of the 2,880 files is unchanged by the fix. The
regression tests are in `tests/test_m5f_review_fixes.py`.

## 1. Plain vs Neumaier vs `math.fsum`

Three distinct IEEE-754 binary64 summation algorithms appear in Python
codebases and tests, and they can return **three different floats** on
the same input:

| Algorithm | Where used | Behaviour |
|---|---|---|
| Plain left-to-right binary64 | Python <= 3.11 built-in `sum()`, [`mapleleaf.numeric.sequential_float_sum`](../mapleleaf/numeric.py), `adaptiveflow.m4c._registered_sum` | Starts at `0.0` and folds `total += float(x)` left to right. Order-dependent; loses low-order bits when a large accumulator absorbs a small addend. |
| Neumaier compensated summation | CPython >= 3.12 built-in `sum()` (improved Kahan-Babuška with one running sum and one compensation term) | Tracks a single compensation variable `c` alongside the running sum `s`, returning `s + c`. Recovers single-scale rounding/cancellation errors that plain addition loses, but can still lose bits when three distinct magnitude scales interact. |
| Shewchuk exact-rounded summation | `math.fsum()` (and `statistics.fmean()`) | Maintains an exact non-overlapping floating-point expansion and rounds once at the end. Strictly more accurate than Neumaier and **not** the algorithm implemented by CPython 3.12+ built-in `sum()`. |

### Concrete separating witnesses

1. **Three-way separation (`[1e100, 1e50, 1.0, -1e100, -1e50]`):**
   - Plain left-to-right (`sequential_float_sum` / Python 3.11 `sum`): `-1e+50`
   - Neumaier (`neumaier_float_sum` / CPython 3.14 `sum`): `0.0`
   - Exact-rounded (`math.fsum`): `1.0`
2. **Committed fixture congested flow losses (`[12.003641, 12.000443, 12.002601, 12.001638]`):**
   - Plain left-to-right: sum `48.008323`, mean `12.00208075` (committed fixture value).
   - Neumaier (Python 3.12+ `sum`) and `math.fsum`: sum `48.008323000000004`, mean `12.002080750000001`.
3. **Committed fixture uncongested probe mean (40 replies of `1.0` ms, summed as `rtt / 40`):**
   - Plain left-to-right: `1.0000000000000004` (Python 3.11 `collect_capture` output).
   - Neumaier (Python 3.12+ `sum`) and `math.fsum`: `1.0`.
   - Before M5F worker C, `mapleleaf.measurement_collection.collect_capture`
     serialized different `capture.json` bytes for the committed fixture
     on Python 3.11.2 (`1.0000000000000004`) versus Python 3.14.10 (`1.0`).

Because `math.fsum` is not equivalent to CPython 3.12+ built-in `sum()`,
`tests/test_m5e_measurement.py` now documents all three algorithms
accurately, patches `builtins.sum` with all three semantics (`plain`,
`neumaier`, `fsum`) in `test_committed_fixture_rebuild_does_not_depend_on_builtin_sum`,
and marks its divergence checks as explicit test-sensitivity
preconditions rather than assertions about the fix.

## 2. Classification of Production Float-Summation Sites

Every floating-point summation (`sum()`, `statistics.fmean()`, `math.fsum()`)
in production code under `mapleleaf/`, `adaptiveflow/`, and
`visualization/` is classified below. Integer-only counts and sums (exact
arbitrary-precision integers in Python, unaffected by CPython 3.12+'s
float summation change) are omitted from the float table and listed
briefly afterwards.

### `mapleleaf/` (owned remediation scope)

| File:function (line) | Expression / quantity | What it feeds | Classification | Action taken |
|---|---|---|---|---|
| `mapleleaf/measurement_collection.py:_phase_probe_summary` (L861) | `rtt_mean_ms` (`rtt / len(rtts)`) | Serialized into `capture["probe_rtt_by_phase"][phase]["rtt_mean_ms"]` (`capture.json`, readiness report) | **Exact serialization required** (diverged on committed fixture between 3.11 and 3.14) | Switched to `mapleleaf.numeric.sequential_float_sum(rtt / len(rtts) for rtt in rtts)`. Output unchanged on 3.11; now byte-identical on 3.14 (`capture.json` SHA-256 `d3b017e85e42f1c85a21b4536fa79f24b6a48d34aa3df7a29387a390cd3c088b`). Updated docstring to state that both collector and validator use the shared helper across interpreters. |
| `mapleleaf/measurement_evidence.py:_validate_probe_summary` (L532) | `mean` (`rtt / len(rtts)`) | Internal recomputation compared against `probe_rtt_by_phase[phase]["rtt_mean_ms"]` via `math.isclose(..., rel_tol=1e-9, abs_tol=1e-9)` | **Tolerance comparison legitimate** (`1e-9` tolerance masks 1-ULP drift), shared helper keeps exact cross-interpreter alignment with collector | Switched to `mapleleaf.numeric.sequential_float_sum(rtt / len(rtts) for rtt in rtts)` so collector and validator compute the exact same float on every Python version while preserving `math.isclose` for external documents. Output unchanged on 3.11. |
| `mapleleaf/metrics.py:_rtt_stats` (L252) | `average` (`rtts / count`) | `parse_ping_output()` `rtt_avg_ms` and per-phase `rtt_avg_ms`, serialized into `summary.json` and hashed in `manifest.json` | **Exact serialization required** | Switched to `sequential_float_sum(rtts) / count`. Output unchanged on 3.11; invariant across 3.11/3.14. |
| `mapleleaf/runner.py:run_experiment` (L764–765) | `goodput_bps`, `loss_pct` | Serialized into `summary.json` (`phases[phase]["aggregate"]`) and hashed in `manifest.json` | **Exact serialization required** | Switched to `sequential_float_sum(goodputs)` and `sequential_float_sum(losses) / len(losses)`. Output unchanged on 3.11; invariant across 3.11/3.14. |
| `mapleleaf/runner.py:_mock_ping_text` (L240) | `rtt min/avg/max/mdev` trailer | Formatted to `%.3f` in synthetic mock `raw/ping.log` (which also embeds wall `time.time()`) | **Tolerance / formatting** (3-decimal display, non-hashed trailer) | Switched to `sequential_float_sum(rtts) / len(rtts)` for consistency across `runner.py`. Output unchanged on 3.11. |
| `mapleleaf/measurement_audit.py:_iperf` (L156) | `aggregate` (`goodput_bps` or `loss_pct` mean) | Internal audit check compared against `summary.json` via `math.isclose(..., rel_tol=1e-9, abs_tol=1e-9)`; not serialized | **Tolerance comparison legitimate** | No edit (out of edit scope; `1e-9` tolerance is ~7 orders of magnitude above binary64 ULP). |
| `mapleleaf/decision_log.py:summarize_decision_log` (L175) | `mean_decision_latency_s` | `DecisionSummary.mean_decision_latency_s` for `compare_policies()` diagnostic summary (not written to `summary.json`/`execution.json`/`manifest.json`; tested with `assertAlmostEqual`) | **Tolerance comparison legitimate** | No edit (out of edit scope; diagnostic comparison only). |

*Integer-only `sum()` sites in `mapleleaf/` (exact integer arithmetic, unaffected by 3.12+ float changes):*
`mapleleaf/measurement_audit.py` (L183, L207), `mapleleaf/mininet_adapter.py` (L1139),
`mapleleaf/controller.py` (L590), `mapleleaf/workload.py` (L380),
`mapleleaf/measurement_collection.py` (L1371), `mapleleaf/measurement_provenance.py` (L194).

### `adaptiveflow/` and `visualization/` (classified only; frozen / out of edit scope)

| File:function (line) | Expression / quantity | What it feeds | Classification | Action / status |
|---|---|---|---|---|
| `adaptiveflow/m4c.py:_registered_sum` (L169, used L245, L259) | Explicit left-to-right accumulation (`total = 0; total += value`) | `pre_registered_predictions()` -> `protocol/m4c/predictions.json` and `protocol/m4c/predictions-reserve-3021-3040.json` (SHA-256 and exact JSON verified) | **Exact serialization required** | **Frozen (already order-defined).** Verified byte-identical on Python 3.11.2 and 3.14.10 (Section 3). |
| `adaptiveflow/simulator.py:summarize` (rate and backlog totals via `sum_rates`) | `offered`, `delivered`, `loss_pct`, `stranded` | Frozen predictions inject `sum_rates=_registered_sum`. `adaptiveflow/mock_experiment.py` calls `summarize` with the default and writes the result to `summary.json`, whose SHA-256 goes into the manifest | **Exact serialization required** | **Corrected after the independent review.** The default was the built-in `sum`, so 32 of 480 mock `summary.json` files (seeds 3001–3040, all arms, both topologies, both execution paths) differed between Python 3.11 and 3.14. The default is now `simulator.plain_sum`, a type-preserving left-to-right sum identical to the Python 3.11 built-in. |
| `adaptiveflow/simulator.py:simulate` (`queue_bits`), `summarize` (`mean_dwell_s`, demand weight total, `mean_queue_delay_ms`) | Per-step backlog over four core links; summary means | Same mock `summary.json` | **Exact serialization required** | **Corrected after the independent review:** these use `plain_sum`. Integer count sums in `summarize` are exact and unchanged. |
| `adaptiveflow/queueing.py:managed_backlog_bits` (L116), `step` (L201) | Sum over core links on active route | Runtime step state (`stranded_bits`, `route_delay_s`), which reaches `summary.json` through `reorder_exposed_pct` and `mean_queue_delay_ms` | **Exact only on two-link routes** (2 core links per route on diamond topologies -> single binary64 addition `a + b`, identical under plain, Neumaier, and `fsum`) | Out of edit scope; verified exact on both frozen diamond topologies on 3.11.2 and 3.14.10. |
| `adaptiveflow/evaluate.py:_spread` (L89) | `mean` of seeded metrics | Offline M4A evaluation summary | **Tolerance / reporting** | Out of edit scope. |
| `adaptiveflow/study.py:_oracles` (L122, L136–137), `_mean` (L214) | Oracle bounds, variant summary means, bootstrap CIs | Offline M4B/M4C synthetic study statistics | **Tolerance / statistical summary** | Out of edit scope. |
| `adaptiveflow/recorded.py:load_recorded_trace` (L123), `_mean` (L150) | `ingress_coverage_s`, replay diagnostic means | Recorded-trace diagnostic checks | **Tolerance / diagnostic** | Out of edit scope. |
| `adaptiveflow/recorded_validation.py:validate_recorded_trial` (L98) | `statistics.fmean(delays)` | Validation report `predicted_congested_rtt_avg_ms` | **Tolerance / diagnostic** (`statistics.fmean` is consistent across 3.11 and 3.14) | Out of edit scope. |
| `adaptiveflow/discrepancy.py:_dwell` (L47), `_demand_check` (L79), `_telemetry` (L135) | `statistics.fmean(...)` | Discrepancy diagnostics | **Tolerance / diagnostic** (`statistics.fmean` is consistent across 3.11 and 3.14) | Out of edit scope. |
| `adaptiveflow/amendment_analysis.py:score_s5_matched_seeds` (L1509, L1512, L1516, L1521) | Per-cell seed means | S5 matched-seed scoring against pre-registered tolerances (note L346/L348 use exact `fractions.Fraction`, not floats) | **Tolerance comparison legitimate** | Out of edit scope. |
| `visualization/comparative.py` (L797, L1116), `visualization/m3_figures.py` (L289), `visualization/figures.py` (L60) | Plotted group means | Figure rendering and `comparison_data.json` display values | **Tolerance / visual display** | Out of edit scope. |

*Note on frozen policy/predictor modules:* `adaptiveflow/policies.py` and
`adaptiveflow/predictor.py` contain no calls to `sum()`, `math.fsum()`, or
`statistics.mean()` (`HoltPredictor._damping_sum` uses the closed-form
geometric series formula).

## 3. Frozen M4C Prediction Reproducibility (Python 3.11 vs 3.14)

Both frozen prediction files were verified unchanged and byte-for-byte
reproducible on Python 3.11.2 and Python 3.14.10:

| Artifact | Pinned SHA-256 | Python 3.11.2 (`/usr/bin/python3`) | Python 3.14.10 |
|---|---|---|---|
| `protocol/m4c/predictions.json` | `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8` | `test_frozen_predictions_are_reproducible`: **OK** (`PredictionAgreement.EXACT`) | `test_frozen_predictions_are_reproducible`: **OK** (`PredictionAgreement.EXACT`) |
| `protocol/m4c/predictions-reserve-3021-3040.json` | `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2` | `verify_reserve_companion(...)['status']`: **`verified`** | `verify_reserve_companion(...)['status']`: **`verified`** |

Why they reproduce exactly across Python 3.11 and 3.14:
`adaptiveflow/m4c.py` defines `_registered_sum` (explicit left-to-right
accumulation) and injects it as `sum_rates=_registered_sum` into
`adaptiveflow.simulator.summarize`, and also uses `_registered_sum` for
the per-cell means. The only remaining `sum()` calls executed inside the
queue simulator during prediction generation (`queueing.py` L116, L201)
sum over the two core links on each diamond route, where binary64 `a + b`
is identical under plain, Neumaier, and `math.fsum`.

## 4. Cross-Version Plotting and Full Suite Execution

Full test suite command from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg <python> -m unittest discover -s tests
```

Counts at the final M5F integration commit:

| Environment | Python | Matplotlib | Tests run | Skips | Result | Notes |
|---|---|---|---|---|---|---|
| Stdlib 3.11 (`/usr/bin/python3`) | 3.11.2 | *(not installed)* | 1,115 | 38 | **OK** | Optional Matplotlib rendering tests skip cleanly |
| Viz 3.11 (virtual environment with Matplotlib) | 3.11.2 | 3.9.2 | 1,115 | 0 | **OK** | All 38 Matplotlib rendering tests execute and pass (Matplotlib 3.9.2 emits upstream `PyparsingDeprecationWarning`s from `matplotlib._mathtext`) |
| Stdlib 3.14 (`cpython-3.14.10`) | 3.14.10 | *(not installed)* | 1,115 | 38 | **OK** | Optional Matplotlib rendering tests skip cleanly |
| Viz 3.14 (virtual environment with Matplotlib) | 3.14.10 | 3.11.2 | 1,115 | 0 | **OK** | All 38 Matplotlib rendering tests execute and pass with zero warnings |

### Cross-version figure byte-identity implications

An audit of all test modules (`test_comparative_figures.py`,
`test_adaptiveflow_m4c.py`, `test_adaptiveflow_m4b.py`,
`test_m3_figures.py`, `test_visualization.py`) confirms that **no test
compares rendered PNG, SVG, or PDF figure outputs byte-for-byte**. Existing
binary/digest checks in figure test files inspect only:

- deterministic input fixture files (`test_comparative_figures.py:366`),
- PNG `pHYs` DPI metadata headers (`test_comparative_figures.py:1346`), and
- read-only SHA-256 preservation of input run directories (`test_comparative_figures.py:1405`, `test_adaptiveflow_m4b.py:334`).

This design is appropriate: rendered PNG/SVG/PDF bytes legitimately differ
across Matplotlib versions (e.g., 3.9.2 on Python 3.11 vs 3.11.2 on Python
3.14), FreeType/Agg rasterizer builds, font metrics, and embedded
generator/timestamp metadata. Figure regression tests should continue to
assert structural/semantic invariants (file creation, DPI, axis/text
content, data-layer values) rather than raw image byte digests across
environments.
