# M6A.2 analysis outputs (Track B)

Generated outputs of the M6A.2 measured analysis entry point
(`adaptiveflow/measured_analysis.py`, CLI `scripts/run_m6a2_analysis.py`).
Tests: `tests/test_m6a2_analysis.py`. Everything here was produced offline:
no Mininet, OVS, controller, `tc`, `iperf3` or `ping` process was started,
and nothing was measured by this agent.

Evidence labels are never mixed (submission contract):

* **measured** is recorded Mininet data;
* **simulated** is fluid/queue model output;
* **synthetic** is a fixture.

## historical-recorded-summary.json / .md

Label **`measured-operator-reported-summary`** (schema
`mapleleaf.m6a2-historical-recorded-summary-v1`). The deadline fallback: a
descriptive summary containing **only** the operator-reported recorded M4B
values frozen in `adaptiveflow/validation.py` `RECORDED_M4B` (conventional
congested-phase loss 31.70% for `m2b-run-001`/`m2b-run-002`, calibration
set; reactive 0.0% with 15 route changes for `m3.2-run-006`/
`m3.2-run-007`, evaluation set), quoted verbatim with the source module's
sha256 and its interpretation caveats. The raw recordings live on the
operator's Ubuntu host and are **not** in this repository; these summary
values are **not eligible for confirmatory analysis** (no p-values, no
significance claims).

The run directories of the same names under `/tmp/mdemo-study-artifacts`
are **synthetic fixtures** (`execution_mode: offline-dry-run`,
`experiment_id: m3.3-synthetic-fixture`), are **never** labelled measured,
and never enter any output in this directory.

Regenerate (reads only `adaptiveflow/validation.py`; no inputs):

```sh
python3 scripts/run_m6a2_analysis.py --recorded-summary --output-dir <new-dir>
```

## simulated/

Label **simulated** (fluid and queue model output, M4C). Generated offline
by `scripts/run_m4c.py` (no recorded trials; `r1_adopted: true`,
`predictions_match_frozen: true`): `validation.json`, `confirmation.json`,
`report.md` and `figures/` (7 figure keys x {pdf, svg, png} plus
`captions.md`). These are model outputs, not measurements, and never enter
the measured analyses above.

Regenerate:

```sh
MPLBACKEND=Agg python3 scripts/run_m4c.py --output-dir <new-or-empty-dir>
```

## Measured (prospective) analysis entry point

The prospective study (pilot or formal) has **not** been run; no measured
M4C trial exists yet. When live M6A.1 run directories exist, the same CLI
analyzes them (trial dirs, block dirs with `block_log.json`, or session
dirs with `session_log.json`):

```sh
python3 scripts/run_m6a2_analysis.py <input> [<input> ...] --output-dir <new-dir>
```

Every trial is gated (collect ready, `capture_kind: measured`, summary
`execution_mode: live-mininet`, `execution_verified`, policy identity,
manifest purpose `pilot`/`formal`, protocol seed 3001-3040); each exclusion
is recorded with a reason and nothing is imputed; a whole four-arm
`(seed, topology)` block is excluded when any arm is ineligible (the other
topology on the same seed is retained). The output document is labelled
**`measured-confirmatory`** only when *all* active hypotheses' required
blocks are eligible *and* the eligible-block count per topology meets the
amendment's common N (`[10, 20]`, frozen internal-pilot rule); otherwise it
is **`measured-descriptive`** (preliminary: counts, medians and per-block
values only, no p-values). All-synthetic inputs give **`synthetic-offline`**;
mixing measured and synthetic/offline inputs in one analysis is refused
(CLI exit 2). Confirmatory statistics (exact signed-rank, Holm,
Hodges-Lehmann + exact test-inversion CI, pilot sample size, S5 matched-seed
scoring) come exclusively from the frozen
`adaptiveflow/amendment_analysis.py` primitives.

Exit status: 0 written; 2 refused (mixing, missing inputs, existing output
directory) with nothing written.