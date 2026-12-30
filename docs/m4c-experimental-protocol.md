# M4C — Frozen Experimental Protocol

Protocol id: **`mapleleaf-m4c-protocol-v1`**. Status: **frozen for review**.
Machine-readable core: `adaptiveflow/m4c.py` (`PROTOCOL`). Pre-registered
model predictions: `protocol/m4c/predictions.json`.

Once approved, nothing in this document may change after the first
protocol trial except by a numbered amendment that states its reason, is
committed before the affected trials, and is reported in the paper.

## 1. Purpose

Measure, in the Mininet/OVS emulator, how three routing policies trade
packet loss, delay, reordering and route stability, and score the offline
queue model's predictions against the measurements. The protocol does
**not** test whether AdaptiveFlow loses less traffic than reactive routing:
the queue model predicts that it does not on balanced paths (section 9), and
that question is reported as a secondary, two-sided comparison.

## 2. Topologies

| Id | File | Default path bottleneck | Alternate path bottleneck | Why |
|---|---|---:|---:|---|
| `diamond-v1` | `scenarios/diamond-v1.json` | 10 Mbit/s | 100 Mbit/s | The recorded experiments; dominant alternate |
| `diamond-balanced-v1` | `protocol/m4c/diamond-balanced-v1.json` | 10 Mbit/s | 10 Mbit/s | Non-dominant alternate; moving gains nothing on average |

All other links, delays and the host addressing are as in `diamond-v1`. Both
satisfy the queue model's assumption that every switch-to-switch link lies
on exactly one candidate route (tested).

## 3. Workload

`mapleleaf.workload.generate_workload(seed, bottleneck_bps=10_000_000)`,
unchanged: open-loop UDP (iperf3, 1024-byte datagrams), an uncongested phase
from 10 s to 30 s and a congested phase from 40 s to 60 s, 60 s trials. The
seed sets the per-flow rates; congested-phase load is 13.2–14.7 Mbit/s for
the protocol seeds. No background traffic.

A bursty workload and background traffic are **not** part of this protocol;
they require changes to the workload generator and are out of scope until a
numbered amendment adds them.

## 4. Arms

| Arm | Policy |
|---|---|
| `conventional` | Static shortest path (M2B baseline) |
| `reactive` | `mapleleaf.reactive.ReactiveRoutingPolicy`, unchanged (M3 baseline) |
| `adaptiveflow-r1` | AdaptiveFlow with the r1 revision (fresh loss evidence), M4A parameters, damped-trend forecaster |
| `adaptiveflow-r1-no-forecast` | Same with a last-value predictor (ablation arm) |

`adaptiveflow-r1` replaces the original AdaptiveFlow because it met the
adoption rule fixed before the M4C confirmation study
(`adaptiveflow/m4c.py`, `R1_RULE`; result in `docs/m4c-model-refinement.md`).
The forecaster is retained as specified and tested by the ablation arm; it
is not removed on the basis of offline results.

Implementing the two AdaptiveFlow arms live requires the controller to read
the source and destination access-port counters, which the live loop does
not poll today. That implementation is a separate milestone and must pass
the existing startup and teardown checks before the pilot.

## 5. Design

- **Randomised complete blocks.** One block = one workload seed on one
  topology, running all four arms. The arm order within a block is
  `adaptiveflow.m4c.arm_order(seed)` (a seeded permutation, fixed now).
- **Seeds.** Blocks use seeds 3001, 3002, … in order, each on both
  topologies (topology order alternates: odd seeds `diamond-v1` first, even
  seeds `diamond-balanced-v1` first). Seeds 3021–3040 are reserved for
  replacement blocks. These seeds have never been used by any analysis.
- **Session.** All trials of one block run consecutively in one session at
  one commit. The commit is recorded in every manifest.
- **Pilot.** Blocks 3001–3003 are an internal pilot. They are part of the
  final data set. They are used for exactly two things: the sample-size rule
  (section 7) and the configuration checks below. Nothing is fitted to them.
- **Configuration checks in the pilot** (any failure stops the protocol):
  `tc -s qdisc show dev s2-eth2` shows an HTB class at 10 Mbit and a netem
  child with `limit 1000`; iperf3 server JSON contains a per-stream
  `out_of_order` count; the startup check passes for every arm.

## 6. Measurements

| Metric | Definition | Source |
|---|---|---|
| Congested-phase loss (%) | `phases.congested.aggregate.loss_pct` | `summary.json` (iperf3 datagram loss) |
| Uncongested-phase loss (%) | Same, uncongested phase | `summary.json` |
| Route changes | Number of `switch-route` records | `raw/decision_log.jsonl` (0 for conventional) |
| Reordering (%) | Σ `out_of_order` / Σ received datagrams, congested-phase flows | iperf3 server JSON |
| Congested-phase p95 RTT (ms) | `phases.congested.probe_rtt.rtt_p95_ms` | `summary.json` |
| Flow-mods | Route-carrying `flow_mod_install` and `flow_mod_remove` events | `raw/controller_events.jsonl` |

### 6.1 Exclusion rules (applied before any outcome is examined)

A trial is excluded if any of the following holds; its whole block is then
re-run with the next reserved seed, and every exclusion is reported:

1. `policy_execution.execution_verified` is false;
2. a `reactive_loop_error` (or AdaptiveFlow equivalent) occurs before the
   workload ends (the teardown exception after the workload ends is
   expected and does not exclude);
3. the controller startup check fails or teardown is not clean;
4. the trial did not run to completion.

## 7. Sample size

Minimum 10 blocks per topology, maximum 20. After the pilot, for each
primary hypothesis k, let σ̂ₖ be the standard deviation of the paired
differences over the pilot blocks and Δₖ the smallest effect of interest:

N = min(20, max(10, max over k of ⌈((z₀.₉₉ + z₀.₈₀) · σ̂ₖ / Δₖ)²⌉))

(z₀.₉₉ = 2.326 corresponds to the strictest Holm level 0.05/5, one-sided;
z₀.₈₀ = 0.842 to 80 % power.) N is computed once, recorded, and not revised.

| Hypothesis | Δₖ |
|---|---:|
| H1 (route changes) | 5 changes per trial |
| H2 (loss) | 5 percentage points |
| H3 (reordering) | 1 percentage point |

## 8. Hypotheses and analysis

### 8.1 Primary (confirmatory)

| # | Hypothesis (one-sided) | Topologies |
|---|---|---|
| H1a, H1b | `adaptiveflow-r1` makes fewer route changes than `reactive` | each topology |
| H2 | `adaptiveflow-r1` has lower congested-phase loss than `conventional` | `diamond-v1` |
| H3a, H3b | `adaptiveflow-r1` has less reordering than `reactive` | each topology |

Test: exact Wilcoxon signed-rank on the paired (per-block) differences.
Family-wise error 0.05 over the five tests by Holm's procedure. Effect size:
Hodges–Lehmann estimate with its exact confidence interval. If the pilot
shows that iperf3 does not report `out_of_order`, H3a and H3b are dropped
and Holm runs over three tests; this fallback is fixed now.

### 8.2 Secondary (estimation only, no claims of significance)

- S1: loss, `adaptiveflow-r1` versus `reactive`, two-sided, each topology;
- S2: forecasting ablation, `adaptiveflow-r1` versus
  `adaptiveflow-r1-no-forecast`, all metrics;
- S3: congested-phase p95 RTT, all pairs;
- S4: `reactive` versus `conventional`, all metrics;
- S5: model scoring (section 9).

Every result is reported per topology with all individual blocks shown;
there is no pooled headline across topologies.

## 9. Pre-registered model predictions

Queue model, no swap outage, planned demand in frame bits, mean over blocks
3001–3020 (`protocol/m4c/predictions.json` also holds the fluid model and
every block):

| Topology | Arm | Congested loss (%) | Route changes | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---|---:|---:|---:|---:|
| diamond-v1 | `conventional` | 28.13 | 0.0 | 853 | 0.00 |
| diamond-v1 | `reactive` | 0.00 | 16.0 | 227 | 4.38 |
| diamond-v1 | `adaptiveflow-r1` | 0.00 | 1.0 | 0 | 0.00 |
| diamond-v1 | `adaptiveflow-r1-no-forecast` | 0.00 | 1.0 | 0 | 1.09 |
| diamond-balanced-v1 | `conventional` | 28.13 | 0.0 | 853 | 0.00 |
| diamond-balanced-v1 | `reactive` | 0.00 | 40.0 | 227 | 21.90 |
| diamond-balanced-v1 | `adaptiveflow-r1` | 28.13 | 0.0 | 853 | 0.00 |
| diamond-balanced-v1 | `adaptiveflow-r1-no-forecast` | 28.13 | 0.0 | 853 | 0.00 |

Notes on these predictions:

- On `diamond-v1` the forecasting arm leaves the default route during the
  *uncongested* phase because of the forecast-overshoot defect
  (`docs/m4c-model-refinement.md`, section 6); the no-forecast arm leaves
  in the congested phase. The prediction is registered as is.
- "Reorder-exposed" is the share of traffic still queued on the old route at
  a route change; the measured `out_of_order` share is expected to be of the
  same order, not equal.
- Predicted RTT = measured uncongested RTT + queueing delay.

Scoring (S5), fixed now: a cell's loss prediction is "correct" if within
±3 percentage points of the measured mean; route changes if within ±30 %
(±1 when the prediction is 0 or 1); p95 RTT if within ±25 %. The proportion
of correct cells is reported for the queue and the fluid model. Predictions
are never revised after live data exist.

## 10. Reporting

- All blocks, exclusions and replacement blocks, with seeds and commits.
- Simulated and measured results in separate tables and figures.
- Negative and null results reported with the same prominence as positive
  ones.
- Deviations from this protocol listed with reasons.

## 11. Known threats (accepted, reported)

- One emulator, one host, one buffer size: results are specific to a 1000-
  packet queue at 10 Mbit/s.
- Open-loop UDP: behaviour of congestion-controlled traffic is not tested;
  reordering in particular would hurt TCP more than it hurts UDP.
- The AdaptiveFlow parameters were chosen while looking at offline results;
  they are frozen here, not tuned to the emulator.
- The conventional and reactive baseline trials from M2B/M3.2 are not
  reused; the protocol re-runs every arm.
