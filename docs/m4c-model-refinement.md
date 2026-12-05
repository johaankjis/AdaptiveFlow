# M4C — Model Refinement and Validation

Status: **for review**. Offline only. Base commit `7efb673`, branch
`m4c-experimental-protocol`. Companion document: the frozen protocol,
`docs/m4c-experimental-protocol.md`.

> **Data labels.** RECORDED = values from the recorded trials, here as
> reported by the operator from the M4B run (per-trial traces are not in the
> development container). SIMULATED = offline model output. INFERENCE =
> a conditional interpretation of the reported evidence. The reactive loss
> motivated the zero-outage case, so its agreement at zero outage is an
> informed sensitivity result rather than independent loss validation.

## 1. The discrepancy

Reported from the M4B recorded-data run (congested-phase loss; whether each
value is a single trial or a mean of two was not stated):

| Policy | Set | RECORDED loss | M4B SIMULATED loss (fluid, 0.1 s outage) | RECORDED changes | M4B SIMULATED changes |
|---|---|---:|---:|---:|---:|
| Conventional | calibration | 31.70 % | 34.33 % | 0 | 0 |
| Reactive | evaluation | 0 % | 16.51 % | 15 | 13 |

The fluid model over-predicts conventional loss by 2.6 points and predicts
16.5 % reactive loss where none was recorded.

## 2. Queue-aware model

### 2.1 What the emulator does

`link_spec_for_mininet` builds every link as `TCLink(bw, delay,
use_htb=True)` without `max_queue_size`. Mininet then installs an HTB class
at the link rate with a netem child for the delay; netem's default `limit`
is 1000 packets. Traffic above the link rate therefore **waits** in a
1000-packet FIFO and is dropped only when that buffer is full. The fluid
model dropped it immediately.

### 2.2 Model (`adaptiveflow/queueing.py`)

One FIFO per switch-to-switch link; per interval it serves its backlog first,
then fresh arrivals, at the link rate; what does not fit waits up to the
buffer limit; the rest is dropped. Traffic queued on a route that is no
longer active keeps draining. During a swap outage fresh traffic is
dropped at the first switch; queued traffic is unaffected.

### 2.3 Parameters — none fitted

| Parameter | Value | Source |
|---|---:|---|
| Buffer | 1000 packets | netem default `limit` (MapleLeaf sets none) |
| Frame size | 1066 bytes | 1024-byte UDP payload + 8 UDP + 20 IPv4 + 14 Ethernet |
| Service rate | link capacity | HTB rate, counted in frame bytes |
| Frame factor for planned payload rates | 1066/1024 = 1.041 | from the frame size |

The buffer value comes from Mininet's behaviour as documented and is to be
verified on the Ubuntu PC with `tc -s qdisc show dev s2-eth2` (protocol
pilot check).

### 2.4 Assumptions

Q1 FIFO with proportional mixing of backlog and fresh traffic; Q2 the buffer
in bits = packets × frame size (all experiment packets have one size; probes
ignored); Q3 access links never queue; Q4 every switch-to-switch link belongs
to one candidate route (checked at construction; true for every topology
used); Q5 propagation delay and HTB burst ignored.

### 2.5 New outputs

Queueing delay on the active route (demand-weighted mean and an unweighted
95th percentile of end-of-interval delay during offered traffic) and
*reorder exposure*: the share of traffic still queued on the
old route when a route change occurs.

## 3. Validation with a calibration / evaluation split

**Calibration set:** the conventional trials (`m2b-run-001`, `m2b-run-002`).
They contain no route change, so they speak only to the link model.
**Evaluation set:** the reactive trials (`m3.2-run-006`, `m3.2-run-007`).

Inputs here: the planned workload (seed 42) in frame bits, not the recorded
traces. The comparison is **not blind**: the recorded values were known
when the queue model was written. No parameter was fitted.

| Set | Policy | Model | Outage | SIMULATED loss | RECORDED loss | Error | SIMULATED / RECORDED changes |
|---|---|---|---:|---:|---:|---:|---:|
| CALIBRATION | conventional | fluid | any | 34.65 % | 31.70 % | +2.95 pp | 0 / 0 |
| CALIBRATION | conventional | **queue** | any | **31.87 %** | 31.70 % | **+0.17 pp** | 0 / 0 |
| EVALUATION | reactive | fluid | 0.1 s | 16.72 % | 0 % | +16.72 pp | 13 / 15 |
| EVALUATION | reactive | fluid | 0 s | 6.93 % | 0 % | +6.93 pp | 16 / 15 |
| EVALUATION | reactive | queue | 0.1 s | 7.50 % | 0 % | +7.50 pp | 16 / 15 |
| EVALUATION | reactive | **queue** | **0 s** | **0.00 %** | 0 % | **0.00 pp** | 16 / 15 |

Findings:

1. **A finite buffer accounts for most of the discrepancy in the planned-demand replay.** The buffer
   absorbs 1000 packets (8.2 Mbit of payload) over the 20 s congested phase
   and delivers them after the flows stop; that is 2.8 of the 2.95 points.
   (The fluid figure here, 34.65 %, differs from M4B's trace-driven 34.33 %
   because it uses the plan, not the measured trace.)
2. At M4B's 0.1 s outage assumption the queue replay predicts 7.50 % loss,
   versus the operator-reported 0 %. The zero-outage scenario agrees only
   when the replay allows old-route backlog to drain. Removing rules on
   the old route can prevent packets already buffered upstream from
   reaching the destination. Discarding that backlog raises predicted
   reactive loss to 6.93 % at zero outage and 10.93 % at 0.1 s on the
   planned trace. These are alternate model assumptions, not measurements
   of the switch data plane. See the [recorded validation handoff](m4c-recorded-validation.md).
3. **Route changes agree within the M4A tolerance** (16 against 15, inside
   ±30 %) in every model; route-change counts were never the problem.

### 3.1 Swap-outage bound (INFERENCE FROM EVALUATION DATA)

The operator-reported 0 % loss constrains the outage values in this
planned-demand sensitivity grid. The result is conditional on the queue
model, workload, and rounding assumptions. The replay does not measure
rule-installation latency or establish a bound on the live outage.
Queue model, planned workload:

| If "0 %" was rounded to | Largest consistent outage | Smallest inconsistent outage |
|---|---:|---:|
| two decimals (< 0.005 %) | 0 s (grid) — under 0.1 ms | 0.1 ms |
| an integer (< 0.5 %) | 3 ms | 10 ms |

The 0.1 s case disagrees with the reported loss in this replay. The
reported value motivated the zero-outage case used in the confirmation
study and registered predictions.

### 3.2 A separate RTT outcome check that remains to be run

The queue model predicts the congested-phase **probe RTT**, which no model
has used so far: conventional ≈ uncongested RTT + up to 853 ms of queueing
(full buffer); reactive far lower. `scripts/run_m4c.py --calibration …
--evaluation …` replays each recorded trace under both models and puts the
recorded `probe_rtt` from `summary.json` next to the model proxy. The same
trials informed the outage assumption through reported loss. A large RTT
discrepancy would challenge the model's buffer, probe treatment, or timing
assumptions.

## 4. What the refined model changes (SIMULATED)

M4B synthetic suite, confirmation seeds 2000–2029 (never used before),
paired across policies. Mean [95 % bootstrap interval over seeds].

### 4.1 Fluid model, 0.1 s outage (the M4B assumptions)

| Policy | Loss (%) | Route changes |
|---|---:|---:|
| Conventional | 11.61 [11.27, 11.96] | 0 |
| Reactive | 15.21 [14.99, 15.45] | 59.42 [58.14, 60.75] |
| AdaptiveFlow (original) | 7.74 [7.62, 7.87] | 1.71 [1.63, 1.79] |
| AdaptiveFlow r1 | 7.64 [7.51, 7.77] | 0.84 [0.76, 0.93] |

### 4.2 Queue model, zero-outage sensitivity case

| Policy | Loss (%) | Route changes | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---:|---:|---:|---:|
| Conventional | 9.00 [8.74, 9.27] | 0 | 561 [556, 566] | 0.00 |
| **Reactive** | **0.00 [0.00, 0.00]** | 96.93 [94.98, 98.98] | **159 [158, 160]** | 9.60 [9.47, 9.74] |
| AdaptiveFlow (original) | 6.21 [6.06, 6.37] | 1.67 [1.61, 1.72] | 362 [359, 365] | 0.57 [0.55, 0.60] |
| AdaptiveFlow r1 | 6.23 [6.08, 6.39] | 1.34 [1.29, 1.40] | 361 [358, 364] | 0.43 [0.41, 0.45] |

Per topology (queue model, no outage; loss % / p95 delay ms): reactive is at
0.00 % on every topology; AdaptiveFlow r1 is at 0.00 % / 0 ms on
`dominant-alternate` but 7.91 % / 449 ms on `balanced`, 9.11 % / 567 ms on
`weaker-alternate` and 7.90 % / 428 ms on `three-balanced`.

The loss ranking depends on the model. In M4B simulations, AdaptiveFlow
lost 7.35 points less than reactive routing. In the zero-outage queue case
with backlog delivery, reactive routing loses nothing and has lower
queueing delay on the non-dominant topologies. The mechanism (figure
`m4c-queue-mechanism`): reactive routing returns to the congested path for
one interval at a time, part-fills its buffer, and lets the buffer drain
while traffic is on the other path. That is time-division multipath, and the
1000-packet buffer makes it lossless. AdaptiveFlow, by design, does not
split traffic: where no single path suffices it stays put and drops.

What AdaptiveFlow still does better in the queue model: about 70 times fewer
route changes (1.3 against 97 per 120 s), about 20 times less traffic
exposed to reordering (0.43 % against 9.6 %), and lower delay on the
dominant-alternate topology. With a 0.1 s outage reactive routing loses
8.95 %, close to conventional. The live outage and the fate of packets
buffered during a swap both remain unmeasured.

## 5. Original AdaptiveFlow versus r1

The rule (`R1_RULE` in `adaptiveflow/m4c.py`) was written before the
confirmation study was run: adopt r1 only if, with no outage and in both
models, the upper 95 % bound of the loss difference is ≤ +0.10 pp, the
upper bound of the route-change difference is ≤ 0, and no topology has a
loss difference whose lower bound exceeds +0.25 pp.

| Model | r1 − original: loss (pp) | r1 − original: route changes | Worst topology (loss, lower bound) | Rule |
|---|---:|---:|---|---|
| Fluid | −0.07 [−0.08, −0.06] | −0.86 [−0.91, −0.80] | three-balanced, 0.00 | pass |
| Queue | +0.02 [+0.02, +0.03] | −0.32 [−0.35, −0.29] | weaker-alternate, +0.06 | pass |

**Outcome: adopt r1.** It is the AdaptiveFlow arm of the frozen protocol.
Two cautions: in the queue model r1 is slightly *worse* on loss
(+0.02 points overall, +0.09 on `weaker-alternate`), within the margin the
rule allows; and the rule's margins were chosen by the author of r1.

## 6. Forecasting: a new defect and no benefit (SIMULATED)

**Defect.** With demand in frame bits, the step from 0 to 5.41 Mbit/s at the
start of the uncongested phase makes the damped-trend forecast overshoot to
8.3 Mbit/s; the predicted utilization crosses 0.8 and AdaptiveFlow leaves a
54 %-utilized default route (figure `m4c-forecast-overshoot`). At 5.2 Mbit/s
the overshoot peaks just under the threshold, which is why the M4A test
passed. The no-forecast variant does not do this. On `diamond-v1` the
spurious move happens to be harmless, because it pre-empts the congested
phase; on a topology where the alternate is worse it would not be.

**Effect** (forecasting on minus off, no outage, confirmation seeds):

| Variant | Model | Δ loss (pp) | Δ route changes |
|---|---|---:|---:|
| Original | fluid | −0.03 [−0.05, −0.01] | −0.27 [−0.33, −0.21] |
| Original | queue | +0.09 [+0.06, +0.11] | −0.32 [−0.38, −0.25] |
| r1 | fluid | −0.01 [−0.03, −0.00] | −0.14 [−0.18, −0.10] |
| r1 | queue | +0.03 [+0.01, +0.04] | +0.27 [+0.20, +0.33] |

Under the queue model forecasting increases loss for both variants and
increases route changes for r1. It is kept in the protocol as specified and
tested by an ablation arm; it was not removed on the basis of these results.

## 7. Figures

`python3 scripts/run_m4c.py --output-dir artifacts/m4c-001 --jobs 4` writes
seven figures (PDF, SVG, 300 dpi PNG) and `figures/captions.md` with the
captions below.

| Figure | Content | Data |
|---|---|---|
| `m4c-model-validation` | Recorded versus fluid and queue models, calibration and evaluation panels | Recorded + simulated |
| `m4c-queue-mechanism` | Rate and buffer backlog over time, conventional and reactive | Simulated |
| `m4c-outage-bound` | Predicted reactive loss against outage, with the recorded value | Simulated + inference |
| `m4c-model-dependence` | Loss, delay and route changes per topology under both models | Simulated |
| `m4c-r1-vs-original` | Paired r1 − original per topology with the rule thresholds | Simulated |
| `m4c-forecast-overshoot` | Forecast overshoot at the uncongested-phase step | Simulated |
| `m4c-protocol-design` | Block design of the protocol | Schematic |

The captions are in `adaptiveflow/m4c_figures.py` (`CAPTIONS`) and are
written verbatim to `captions.md`.

## 8. Limitations and unresolved assumptions

1. **Recorded inputs are summary values reported by the operator**, with
   their aggregation and phase assumed. The trace-driven version of every
   comparison in section 3 is implemented but has not been run.
2. **The validation is not blind.** The model was written after the
   recorded values were known, and the reactive loss informed the
   zero-outage assumption. The RTT comparison (3.2) uses an outcome that
   did not inform that assumption.
3. **The netem buffer of 1000 packets is inferred from Mininet's defaults,
   not observed.** If it is different, every queue-model number changes.
4. **The queue model assumes FIFO proportional mixing and fluid service.**
   Real netem/HTB behaviour (bursts, per-packet scheduling, the 15 kB HTB
   burst) is not modelled.
5. **The outage bound rests on one reported number** ("0 %") of unknown
   precision; the two readings differ by a factor of at least 30.
6. **Reordering exposure sums backlog over route changes.** It can count
   surviving backlog again if a route is revisited before it drains. Its
   relation to iperf3's `out_of_order` is untested.
7. **Open-loop UDP throughout.** Reactive routing's time-division multipath
   would interact badly with TCP (reordering, delay variation); the model
   cannot show this.
8. **The r1 adoption margins were set by the author of r1.** The rule and
   results first appear together in Git, which cannot verify when the
   author chose the margins.
9. **The synthetic suite and its workload classes are author-chosen.**
10. **Single aggregate, two hosts, equal-hop paths, no splitting** (as
    before).
11. **The delivery-ratio signal can react to transient buffering.** Ingress
    can exceed egress while a queue fills even if no packet has dropped.

## 9. Consequences for the research paper

1. The simulations do not establish a live loss advantage for either
   policy. In the zero-outage model with old-route backlog delivery,
   reactive routing loses less on non-dominant topologies.
2. The supportable offline claims are about **route stability, reordering
   exposure and control-plane overhead**, at the cost of loss and delay
   where no single path suffices.
3. The M4B loss results should be reported as an artefact of the fluid
   model and an unmeasured outage assumption, with the queue-model results
   beside them.
4. Reactive routing's behaviour is better described as unintended
   time-division multipath than as harmful oscillation, at least for UDP
   and a 1000-packet buffer.
5. The frozen protocol tests stability and reordering as primary outcomes
   and treats loss against reactive routing as a two-sided secondary
   comparison.

## 10. Files

| Path | Purpose |
|---|---|
| `adaptiveflow/queueing.py` | Queue-aware link model |
| `adaptiveflow/simulator.py` | Queue-model support; drop-based loss, delay and reordering metrics (fluid results unchanged) |
| `adaptiveflow/validation.py` | Calibration / evaluation split, reported values, outage bound |
| `adaptiveflow/recorded_validation.py` | Trace-driven validation incl. RTT check |
| `adaptiveflow/m4c.py` | Confirmation study, r1 rule, frozen protocol, predictions |
| `adaptiveflow/m4c_report.py`, `adaptiveflow/m4c_figures.py` | Report and figures with captions |
| `adaptiveflow/study.py` | `model` option; r1 no-forecast variant |
| `scripts/run_m4c.py` | Command-line entry point |
| `protocol/m4c/diamond-balanced-v1.json`, `protocol/m4c/predictions.json` | Protocol materials |
| `docs/m4c-experimental-protocol.md` | Frozen protocol |
| `tests/test_adaptiveflow_m4c.py` | Regression tests |
