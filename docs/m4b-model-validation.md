# M4B — Offline Model Validation and Ablation Study

Status: **for review**. Offline only. Base commit `3e2edc4`, branch
`m4b-model-validation`.

> **Read this first.** Every number in sections 4–7 is **SIMULATED** by the
> offline fluid model on **SYNTHETIC**, seeded demand. None is a measurement.
> The comparison of simulated with **RECORDED** baseline results (section 8)
> has **not been run**: no recorded artifact and no output of the M4A replay
> has reached the development container. Section 8 delivers the analysis
> tool, the command, the acceptance thresholds and the discrepancies that
> can be predicted from the code; it contains no recorded number.

## 1. Questions

1. Does AdaptiveFlow still help when the alternate path does not dominate?
2. How much do forecasting and the stability rules each contribute?
3. Where and why does the offline model disagree with the recorded baselines?
4. What procedure makes these results reproducible and honest?

## 2. Method

### 2.1 Compared policies

| Key | Policy | Parameters |
|---|---|---|
| `conventional` | Static shortest path | none |
| `reactive` | Unmodified `mapleleaf.reactive.ReactiveRoutingPolicy` | as in the live trials |
| `adaptiveflow` | M4A design | frozen in M4A, unchanged |
| `adaptiveflow-no-forecast` | M4A design with a last-value predictor | same |

Two reference bounds that no deployable policy has are reported alongside:
the **best static route chosen in hindsight**, and the **per-interval best
route** chosen with perfect foresight and no swap cost.

### 2.2 Suite

Four parallel-path topologies (bottleneck capacity of each path, Mbit/s) ×
six workload classes = 24 cases, each 120 s at 0.5 s intervals
(`adaptiveflow/suite.py`). The default route is always the first path.

| Topology | Paths | Why it is in the suite |
|---|---|---|
| `dominant-alternate` | 10, 100 | The recorded experiments' situation |
| `balanced` | 10, 10 | Moving gains capacity only when background differs |
| `weaker-alternate` | 10, 6 | Moving is usually harmful |
| `three-balanced` | 10, 10, 10 | More than two candidates |

| Workload | Demand | Background |
|---|---|---|
| `steady-overload` | 14 Mbit/s from t = 10 s | none |
| `onoff-bursty` | 3 ↔ 13 Mbit/s, exponential sojourns (mean 8 s) | none |
| `sinusoid` | 8 + 5 sin(2πt/60) Mbit/s plus noise | none |
| `moving-background` | 7 Mbit/s | 5 Mbit/s on one path, hopping (mean 20 s) |
| `near-threshold` | mean 8.5 Mbit/s, s.d. 0.7 | none |
| `light` | mean 4 Mbit/s | none |

The same demand trace is offered to every topology for a given workload and
seed, so comparisons across policies and topologies are paired.

### 2.3 Reproducibility rules

1. **Determinism.** A run is a pure function of (topology, workload, seed,
   variant, swap outage, telemetry noise). Serial and parallel execution give
   identical results (tested). The same command at the same commit writes a
   byte-identical `study.json`.
2. **Held-out seeds.** Seeds 0–9 are *development* seeds: they were looked at
   while the method was designed and revised. Seeds 1000–1029 are
   *evaluation* seeds, first run after the code was complete, and are the
   only seeds behind reported numbers.
3. **Frozen parameters.** The four compared policies use M4A's parameters
   unchanged. Anything changed after seeing suite results is a separately
   named post-hoc variant (`adaptiveflow-r1`) and never replaces a compared
   policy.
4. **Paired statistics.** Differences are computed per seed and averaged;
   intervals are 95 % percentile bootstraps over seeds with a fixed
   bootstrap seed. They describe variation between simulation seeds. They
   are **not** confidence in agreement with a real network.
5. **Unmeasured assumptions are swept, not fixed.** The swap outage and the
   telemetry noise are varied for all policies (section 6.2).
6. **Labelling.** Every figure and report states SIMULATED or RECORDED.
7. **Inputs are read-only.** The tools refuse to write into a run directory
   or into a non-empty output directory.

### 2.4 Command

```sh
python3 scripts/run_m4b_study.py --output-dir artifacts/m4b-study-001 --jobs 4
```

About 80 s on eight cores (about 10 minutes on one). Outputs: `study.json`,
`report.md`, `figures/` (seven figures × PDF, SVG, 300 dpi PNG; needs
`requirements-visualization.txt`).

## 3. Figures

| File stem | Content | Data |
|---|---|---|
| `m4b-performance` | Loss per workload and topology, four policies, hindsight bound | Simulated |
| `m4b-stability` | Route changes per workload and topology | Simulated |
| `m4b-tradeoff` | Loss against route changes, per case and overall | Simulated |
| `m4b-ablation` | 2×2 factorial; single-component removals | Simulated |
| `m4b-sensitivity` | Six AdaptiveFlow parameters, one at a time | Simulated |
| `m4b-robustness` | Swap outage and telemetry noise, four policies | Simulated |
| `m4b-negative-results` | Per-case paired loss difference against each baseline | Simulated |
| `m4b-recorded-vs-simulated` | Route changes and congested-phase loss, recorded against simulated | Recorded + simulated; only produced with `--recorded` |

## 4. Results: performance and stability (SIMULATED)

30 held-out seeds per case, assumed swap outage 0.1 s. Mean [95 % bootstrap
interval over seeds].

| Policy | Loss (%) | Route changes | Flaps | Flow-mods |
|---|---:|---:|---:|---:|
| Conventional | 11.48 [11.17, 11.83] | 0 | 0 | 0 |
| Reactive | 15.10 [14.94, 15.26] | 58.48 [57.62, 59.41] | 56.82 [55.92, 57.80] | 702 |
| AdaptiveFlow | 7.75 [7.67, 7.83] | 1.87 [1.77, 1.98] | 0.43 [0.39, 0.49] | 22 |
| AdaptiveFlow, no forecast | 7.80 [7.72, 7.88] | 2.13 [2.02, 2.24] | 0.53 [0.48, 0.59] | 26 |
| *Best static route (hindsight)* | 8.11 [8.00, 8.24] | 0 | 0 | 0 |
| *Per-interval best route (clairvoyant)* | 7.25 [7.17, 7.32] | — | — | — |

By topology (mean loss % / mean route changes):

| Topology | Conventional | Reactive | AdaptiveFlow | No forecast | Hindsight static | Clairvoyant |
|---|---:|---:|---:|---:|---:|---:|
| dominant-alternate | 11.60 / 0 | 7.74 / 47.5 | 0.32 / 1.1 | 0.36 / 1.5 | 0.00 | 0.00 |
| balanced | 11.60 / 0 | 14.19 / 57.8 | 9.78 / 2.2 | 9.81 / 2.4 | 10.96 | 9.28 |
| weaker-alternate | 11.60 / 0 | 24.39 / 71.2 | 11.35 / 2.4 | 11.45 / 2.6 | 11.57 | 10.44 |
| three-balanced | 11.10 / 0 | 14.07 / 57.3 | 9.55 / 1.7 | 9.56 / 1.9 | 9.93 | 9.28 |

Paired over the whole suite: AdaptiveFlow − conventional = −3.73 pp loss
[−4.04, −3.47]; AdaptiveFlow − reactive = −7.35 pp [−7.45, −7.25] and −56.6
route changes; AdaptiveFlow − hindsight static = −0.37 pp [−0.44, −0.29].

What this shows:

1. **The headline average is carried by one topology.** On
   `dominant-alternate` AdaptiveFlow removes almost all loss (11.60 → 0.32).
   On the three topologies where the alternate does not dominate the gain
   over the conventional policy is 1.8 pp (`balanced`), 1.6 pp
   (`three-balanced`) and 0.25 pp (`weaker-alternate`).
2. **There is little room for any adaptive policy in this suite.** The
   clairvoyant bound is only 0.86 pp below the best static route. AdaptiveFlow
   sits 0.50 pp above the clairvoyant bound and 0.37 pp below the best static
   route. A policy that picked the right route once would do nearly as well.
3. **In the model the reactive policy is worse than doing nothing** on every
   topology except `dominant-alternate` (15.10 % against 11.48 % overall),
   because each of its ~58 changes costs a swap outage. This ranking depends
   on the assumed outage (section 6.2) and is not established.
4. **Stability is where the difference is large and consistent:** about 2
   route changes per 120 s against about 58, on every topology.

## 5. Results: ablation (SIMULATED)

### 5.1 2×2 factorial: forecasting × stability rules

"Stability rules off" sets the leave hold, return hold, minimum dwell and
gain margin to zero and removes the switch budget. An effect is "with minus
without"; a negative loss effect means the component helps.

| Metric | F on, S on | F off, S on | F on, S off | F off, S off | Forecasting effect | Stability effect | Interaction |
|---|---:|---:|---:|---:|---:|---:|---:|
| Loss (%) | 7.75 | 7.80 | 12.50 | 12.40 | +0.03 [0.01, 0.04] | −4.68 [−4.76, −4.60] | −0.15 [−0.17, −0.12] |
| Route changes | 1.87 | 2.13 | 59.89 | 58.76 | +0.44 [0.33, 0.55] | −57.33 [−58.19, −56.49] | −1.39 [−1.61, −1.17] |
| Flaps | 0.43 | 0.53 | 58.22 | 57.06 | +0.53 [0.42, 0.65] | −57.16 [−58.01, −56.31] | −1.26 [−1.48, −1.04] |

- **Stability rules: −4.7 pp loss and −57 route changes.** This is the whole
  effect. Without them AdaptiveFlow behaves like the reactive baseline.
- **Forecasting: no benefit as a main effect** (+0.03 pp loss, +0.44
  changes). With the stability rules on it helps slightly (7.75 against
  7.80 % loss, 1.87 against 2.13 changes); with them off it hurts slightly.
  Either way the magnitude is about one hundredth of the stability effect.

### 5.2 One component removed (difference from full AdaptiveFlow)

| Removed component | Δ loss (pp) | Δ route changes | Δ flaps |
|---|---:|---:|---:|
| Forecast | +0.05 [0.03, 0.07] | +0.26 [0.22, 0.30] | +0.10 |
| Counterfactual return test | +0.51 [0.49, 0.52] | +1.99 [1.95, 2.03] | +0.86 |
| Gain margin | +0.49 [0.45, 0.53] | +4.21 [4.15, 4.27] | +3.01 |
| Return hold | +0.10 [0.07, 0.13] | +0.71 [0.64, 0.78] | +0.56 |
| Minimum dwell and switch budget | −0.03 [−0.05, −0.01] | +0.05 [0.03, 0.07] | +0.05 |
| Loss evidence | +0.07 [0.02, 0.12] | −1.23 [−1.30, −1.16] | −0.34 |
| *Post-hoc r1 (fresh loss evidence)* | −0.12 [−0.13, −0.11] | −0.95 [−1.00, −0.90] | −0.24 |

- The two components that matter individually are the **gain margin** and
  the **counterfactual return test** (about +0.5 pp loss each when removed).
- **The stability rules are redundant with each other.** Removed one at a
  time they cost at most 4 route changes; removed together they cost 58. A
  single-component ablation therefore understates the bundle, and the
  minimum dwell and switch budget, which M4A presented as the guarantees,
  have no measurable effect here on their own because the hold times and
  gain margin already prevent rapid changes.
- **The loss-evidence term is a net cost in changes.** It adds 1.2 route
  changes for 0.07 pp less loss.

### 5.3 A defect found by the suite, and a post-hoc revision

On the development seeds AdaptiveFlow moved onto the *weaker* path after a
burst had already ended. Cause: the smoothed delivery ratio is still low for
a few intervals after an overload ends, and the loss override (M4A equation
4.4) treats that stale value as present overload. The revision `r1`
additionally requires the newest raw ratio to show loss.

On the held-out seeds `r1` gives −0.12 pp loss and −0.95 route changes
overall; by topology the loss change is 0.00 (`dominant-alternate`), −0.04
(`balanced`, `three-balanced`) and −0.38 pp (`weaker-alternate`).

`r1` was designed on seeds 0–9 and evaluated on seeds 1000–1029, so the
numbers are not fitted to the seeds they are reported on. They are still on
the same topologies and workload classes the defect was found on. `r1` is
not one of the four compared policies and is not adopted without a decision.

## 6. Results: sensitivity and robustness (SIMULATED)

### 6.1 AdaptiveFlow parameters (10 seeds per case, mean over all cases)

| Parameter | Range tested | Loss range (%) | Route-change range | Reading |
|---|---|---:|---:|---|
| Leave threshold | 0.6 – 1.0 | 7.75 – 7.81 | 1.9 – 1.9 | Insensitive |
| Gain margin | 0 – 0.4 | 7.79 – 8.24 | 1.6 – 6.2 | Zero is bad; 0.05–0.2 flat |
| Leave hold | 0 – 4 s | 7.72 – 8.39 | 1.6 – 1.9 | Loss rises steadily with the hold |
| Return hold | 0 – 60 s | 7.79 – 7.89 | 1.8 – 2.6 | Flat from 15 s |
| Minimum dwell | 0 – 10 s | 7.78 – 8.19 | 1.7 – 1.9 | Flat to 2 s; costs loss beyond |
| Loss tolerance | 0.02 – 0.4 | 7.73 – 7.94 | 0.7 – 3.6 | 0.02 is bad; 0.2 better than the frozen 0.1 |

Within the tested ranges no parameter moves mean loss by more than 0.7 pp.
The frozen values are not at a cliff, with two caveats: a gain margin of
zero and a loss tolerance of 0.02 both roughly double or triple the route
changes, and the frozen loss tolerance (0.1) is not the best tested value.

### 6.2 Unmeasured model assumptions (loss % / route changes)

| Assumed swap outage (s) | Conventional | Reactive | AdaptiveFlow | No forecast |
|---:|---:|---:|---:|---:|
| 0.0 | 11.42 / 0 | 10.19 / 100.7 | 7.67 / 1.9 | 7.71 / 2.2 |
| 0.05 | 11.42 / 0 | 13.68 / 92.8 | 7.73 / 1.9 | 7.78 / 2.2 |
| 0.1 | 11.42 / 0 | 15.09 / 58.5 | 7.80 / 1.9 | 7.86 / 2.2 |
| 0.25 | 11.42 / 0 | 21.92 / 57.4 | 7.99 / 1.9 | 8.08 / 2.2 |
| 0.5 | 11.42 / 0 | 33.24 / 57.4 | 8.80 / 3.4 | 9.09 / 4.1 |

| Telemetry noise (relative s.d.) | Conventional | Reactive | AdaptiveFlow | No forecast |
|---:|---:|---:|---:|---:|
| 0.00 | 11.42 / 0 | 15.09 / 58.5 | 7.80 / 1.9 | 7.86 / 2.2 |
| 0.02 | 11.42 / 0 | 15.74 / 69.8 | 7.81 / 2.0 | 7.84 / 2.3 |
| 0.05 | 11.42 / 0 | 15.78 / 70.2 | 7.81 / 2.3 | 7.91 / 3.3 |
| 0.10 | 11.42 / 0 | 16.16 / 72.7 | 8.32 / 6.6 | 8.38 / 7.2 |
| 0.20 | 11.42 / 0 | 16.73 / 75.1 | 9.21 / 12.6 | 9.82 / 13.7 |

- **The reactive-versus-conventional ranking flips with the swap outage.**
  With no outage the reactive policy beats the conventional one (10.19 %
  against 11.42 %); at 0.05 s and above it is worse. The outage has not been
  measured, so the model cannot say which is true.
- **AdaptiveFlow's ranking does not depend on the outage** in the tested
  range, because it changes route so rarely.
- **AdaptiveFlow degrades with telemetry noise from about 10 %:** 6.6 route
  changes at 10 % and 12.6 at 20 %, against 1.9 with exact telemetry. It
  stays below the conventional policy's loss throughout.

## 7. Negative results (SIMULATED)

Cases where AdaptiveFlow loses **more** than a baseline, interval entirely
above zero (held-out seeds):

| Case | Worse than | Extra loss (pp) | Why |
|---|---|---:|---|
| weaker-alternate / onoff-bursty | Conventional | 2.30 [2.02, 2.61] | Stale loss evidence moves traffic onto the 6 Mbit/s path (5.3) |
| balanced / onoff-bursty | Conventional | 0.26 [0.24, 0.28] | Same defect; the move gains nothing and pays the outage |
| three-balanced / onoff-bursty | Conventional | 0.26 [0.23, 0.29] | Same |
| dominant-alternate / near-threshold | Conventional | 0.03 [0.01, 0.04] | One unnecessary move at 0.85 utilization |
| balanced / moving-background | Reactive | 1.33 [1.07, 1.63] | AdaptiveFlow is slower to leave (hold plus smoothing); here the background keeps the abandoned path visibly loaded, so the reactive policy does not bounce |
| three-balanced / moving-background | Reactive | 0.64 [0.50, 0.80] | Same |

Further negative findings:

- **Forecasting does not earn its place** (5.1, 5.2).
- **Minimum dwell and switch budget have no measurable individual effect**
  (5.2).
- **The loss-evidence term costs more route changes than it saves loss**
  (5.2), and caused the worst case in the table above.
- **In 16 of the 24 cases AdaptiveFlow's loss is within 0.3 pp of the
  conventional policy's.** Its gains come from seven cases: the four loaded
  workloads on `dominant-alternate` and `moving-background` on the other
  three topologies. Elsewhere it mostly, and correctly, does not move; that
  is a sound decision, not an improvement.
- **The reactive baseline, as implemented, oscillates in every loaded case**
  of every topology. That is a property of its return test, already visible
  in the recorded trials, and is why "better than reactive" is a low bar.

## 8. Simulated versus RECORDED baselines

### 8.1 Status

**Not run.** The four recorded trials are on the Ubuntu PC. Nothing in this
section is a recorded number.

### 8.2 Tool and command

`adaptiveflow/discrepancy.py`, invoked through the study script, reads each
run directory read-only and writes `discrepancy.json`, `discrepancy.md` and
the figure `m4b-recorded-vs-simulated`:

```sh
cd ~/mapleleaf && git fetch origin && git checkout <approved M4B SHA>
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
.venv/bin/python3 scripts/run_m4b_study.py \
  --recorded artifacts/m2b-run-001 --recorded artifacts/m2b-run-002 \
  --recorded artifacts/m3.2-run-006 --recorded artifacts/m3.2-run-007 \
  --output-dir artifacts/m4b-study-001 --jobs 4
```

Per trial it reports:

| Check | Recorded source | Simulated counterpart |
|---|---|---|
| Route-change count and mean dwell | `raw/decision_log.jsonl` | The trial's own policy replayed on its measured demand |
| Loss per workload phase | `summary.json` | Rate shortfall in the fluid model |
| Demand extraction | Planned offered rate in `summary.json` | Mean ingress rate per phase from `raw/link_counters.jsonl` |
| Swap outage | Gaps in probe replies around each recorded change (`raw/ping.log`) | The assumed 0.1 s |
| Telemetry noise | Spread of delivered/offered ratio in the uncongested phase | AdaptiveFlow's loss tolerance |
| Best-fitting outage | — | The outage in {0, 0.05, 0.1, 0.25, 0.5} s that best reproduces the trial (a fit, not a validation) |

Acceptance thresholds, unchanged from M4A and fixed before seeing data:
simulated route-change count within ±30 % of recorded; mean change-time
offset ≤ 1.5 s; bottleneck-utilization mean absolute error ≤ 0.15.

The tool has been exercised only on synthetic run directories in the real
file format.

### 8.3 Discrepancies predicted from the code

These are differences between the model and the live system that can be
read off the source. Each is a hypothesis with the check that tests it.

| # | Difference | Predicted effect on the comparison | Check |
|---|---|---|---|
| D1 | Counters count frame bytes; the workload rate is payload. 1024-byte datagrams carry 42 bytes of UDP, IP and Ethernet headers | Measured demand about 4 % above the planned rate; utilization 4 % higher than the fluid model computes from the planned rate | Demand-extraction ratio ≈ 1.04 |
| D2 | The live loop sleeps 0.5 s and then reads counters, decides and sends flow-mods; the model's period is exactly 0.5 s | Live period slightly longer; fewer recorded changes than simulated | Recorded mean dwell > simulated |
| D3 | The live bottleneck is an HTB-shaped link with a queue; the model drops instantly | Recorded loss lower than simulated just after an overload starts; measured utilization can sit a little under or over 1.0 | Congested-phase loss gap; utilization error |
| D4 | The live swap removes old rules before installing new ones; the model assumes 0.1 s of no forwarding | Unknown size; drives the reactive loss figure (6.2) | Probe-gap estimate; best-fitting outage |
| D5 | Recorded loss is iperf3 datagram loss per flow; model loss is a rate shortfall of the aggregate | Small systematic difference even when routes agree | Loss gap in the conventional trials, where no route changes |
| D6 | Counters were recorded every 1.0 s; decisions are every 0.5 s | The replayed demand is constant over two decisions; sub-second variation is lost | Reported by the tool for every trial |
| D7 | Trial start is estimated from the first probe reply | Change times offset by up to one probe interval | Mean change-time offset |
| D8 | The conventional trials were recorded at an earlier commit and in a different session from the reactive trials | Session effects are confounded with the policy | Cannot be checked offline |

D1 is the one concrete numerical prediction: if the demand ratio comes back
near 1.04 the extraction is working as intended; near 1.00 would mean the
counters are not what the model assumes.

## 9. Model limitations

- Fluid, queue-less links: no delay, jitter or RTT; loss is deterministic.
- One managed aggregate between two hosts; whole-aggregate moves; equal-hop
  candidate routes only.
- Background traffic is exogenous and has priority; it does not react.
- Open-loop demand: the workload does not respond to loss (true for the UDP
  experiments, false for TCP).
- Telemetry noise is Gaussian and independent per link.
- The swap outage and the telemetry noise are assumptions, not measurements.
- Workload classes were chosen by the author of the method; the suite is
  more balanced than M4A's but is not a sample of real traffic.
- The hindsight and clairvoyant bounds ignore swap cost and control delay.
- Bootstrap intervals cover seed variation only.

## 10. Recommendations for the research paper

1. **Claim stability, not prediction.** The supportable contribution is a
   stability-aware route-selection rule with a counterfactual return test.
   Forecasting has no measurable benefit in the model. Either remove it and
   rename the method accordingly, or report it as a negative result.
2. **Report per topology, never only the suite mean.** The mean is dominated
   by the dominant-alternate topology, which is also the only topology that
   has been run live.
3. **State the headroom.** Give the hindsight-static and clairvoyant bounds
   beside every policy. In this suite the room between them is under 1 pp of
   loss, so the honest loss claim is "close to the bound", and the larger
   claim is the 30-fold reduction in route changes.
4. **Do not claim the reactive policy is worse than conventional routing**
   until the swap outage is measured. Present the sweep (6.2) instead.
5. **Include the negative-results table** (section 7) and the stale-evidence
   defect with its post-hoc fix, labelled as post-hoc.
6. **Keep simulated and recorded evidence in separate sections and figures**,
   as here. Never place a simulated AdaptiveFlow bar beside a measured
   baseline bar.
7. **Describe the intervals correctly**: variation over simulation seeds.
8. **Before any live AdaptiveFlow claim**, run section 8 on the recorded
   trials; measure the swap outage and the telemetry noise; add a live
   topology in which the alternate does not dominate; fix the number of
   trials per policy in advance and interleave the policies in one session.
9. **Publish the reproduction recipe**: commit, command, seed sets and the
   development / evaluation split.

## 11. Decisions requested

1. Remove the forecaster, or keep it as a reported negative result.
2. Adopt `r1` (fresh loss evidence), drop the loss-evidence term entirely,
   or leave the M4A design as frozen.
3. Whether to simplify the stability rules, given that the dwell and budget
   have no individual effect.
4. Approval to run section 8 on the recorded trials.

## 12. Files added or changed

| Path | Purpose |
|---|---|
| `adaptiveflow/suite.py` | Balanced topologies and workloads |
| `adaptiveflow/study.py` | Study runner, bounds, statistics, sweeps |
| `adaptiveflow/study_report.py` | Markdown report |
| `adaptiveflow/figures.py` | Research figures |
| `adaptiveflow/discrepancy.py` | Simulated-versus-recorded analysis |
| `adaptiveflow/policies.py` | Three ablation switches; defaults reproduce M4A |
| `scripts/run_m4b_study.py` | Command-line entry point |
| `tests/test_adaptiveflow_m4b.py` | 26 tests |
