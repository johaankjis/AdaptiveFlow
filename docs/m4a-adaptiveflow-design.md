# M4A — AdaptiveFlow Algorithm Design

Status: **design, for review**. Offline research model only.
Base commit: `06d88069f67b8574ebde00755a1b63203c245afa`. Branch: `m4a-adaptiveflow-design`.

> **What exists and what does not.** AdaptiveFlow exists as a mathematical
> specification (this document) and an offline model (`adaptiveflow/`). It
> has never run on a switch. Every AdaptiveFlow number in this document
> comes from a fluid simulation on **synthetic** demand. The replay of the
> **recorded** trials (section 9.2) has not been run yet: the recorded
> artifacts are on the Ubuntu experimental PC and are not available in the
> development container. The live controller is unchanged.

## 1. Problem

The project compares three ways of routing one traffic aggregate between two
hosts over a network with more than one path:

| Policy | Rule | Status |
|---|---|---|
| Conventional | Static shortest path | Validated live (M2B, 2 trials) |
| Reactive | Leave a route whose measured utilization exceeds 0.8; return to the default route when the *active* route's utilization is below 0.5 and 2 s have passed | Validated live (M3.2, 2 trials) |
| **AdaptiveFlow** | Proposed here | Design only |

The recorded reactive trials oscillate between the two routes (M3.3
route-change timeline). The cause is visible in the rule itself
(`mapleleaf/reactive.py`): the return test looks at the route the traffic is
on *now*. Once the traffic has moved to the 100 Mbit/s alternate path, that
path looks almost idle, so the policy returns to the default path, which
then congests again. The reactive rule never asks the question that matters:
*what would the default route's utilization be if the traffic went back?*

AdaptiveFlow is built around that question, and around an explicit limit on
how often the route may change.

## 2. Model and notation

Time is divided into control intervals of length Δ (0.5 s, the live
controller's poll interval), indexed by k.

| Symbol | Meaning |
|---|---|
| R | Candidate routes between the two hosts; r₀ is the default (shortest) route |
| C_ℓ | Capacity of link ℓ (bit/s) |
| a(k) | Route in force during interval k |
| d(k) | Offered demand of the managed aggregate: the rate entering on the source access link |
| g(k) | Delivered rate: the rate leaving on the destination access link |
| x_ℓ(k) | Measured rate on link ℓ (transmit counter delta / Δ) |
| b_ℓ(k) | Background (unmanaged) rate on link ℓ |

Fluid link model used offline (`adaptiveflow/network.py`): along the active
route, link ℓ carries `min(arriving, max(0, C_ℓ − b_ℓ))` and drops the rest;
there is no queue. The route in force during interval k is the one decided
from the telemetry of interval k − 1, so every policy acts one interval late.
A route change interrupts forwarding for τ_sw seconds (the live swap removes
the old rules before installing the new ones).

## 3. Prediction methodology

### 3.1 What is predicted

Two things, and they are different kinds of prediction:

1. **Counterfactual utilization** — the utilization each candidate route
   *would* have if the aggregate were placed on it. This needs no
   forecasting, only the demand and the background of each link.
2. **Demand forecast** — the demand a few intervals ahead, so a slow rise
   can be acted on before the bottleneck saturates.

### 3.2 Demand forecast

Damped-trend double exponential smoothing (`adaptiveflow/predictor.py`),
chosen because it is O(1) per sample, needs no training data and has four
interpretable constants. For measurement x = d(k), level l, trend t and mean
absolute error s:

```
e  = x − (l + φ·t)                                   (3.1)
l' = α·x + (1 − α)·(l + φ·t)                         (3.2)
t' = β·(l' − l) + (1 − β)·φ·t                        (3.3)
s' = γ·|e| + (1 − γ)·s                               (3.4)
d̂(k+h) = max(0, l + (φ + φ² + … + φʰ)·t)            point forecast
d⁺(k+h) = d̂(k+h) + z·s                               upper bound
```

Defaults: α = 0.5, β = 0.3, φ = 0.9, γ = 0.2, z = 1, horizon H = 4 intervals
(2 s). The policy uses the maxima over the horizon:
`d̂_H = max_{h≤H} d̂(k+h)` and `d⁺_H = max_{h≤H} d⁺(k+h)`.

### 3.3 Background and delivery estimates

```
q(k) = α_b·min(1, g(k)/d(k)) + (1 − α_b)·q(k−1)      smoothed delivery ratio   (4.1)
m_ℓ  = min(share, x_ℓ) if ℓ ∈ a(k), else 0           managed share of link ℓ
       share = d·q if q < 1 − ε (route is lossy), else d
b̂_ℓ = α_b·max(0, x_ℓ − m_ℓ) + (1 − α_b)·b̂_ℓ         background estimate       (4.2)
```

### 3.4 Assumptions

| # | Assumption | Consequence if false |
|---|---|---|
| A1 | Demand is exogenous: it does not depend on the route (true for the open-loop UDP workload of the recorded trials) | With TCP the demand reacts to loss and delay, and a recorded demand trace is no longer valid input for a different policy |
| A2 | The source access link carries only the managed aggregate and is never the bottleneck, so its rate is the demand | Demand is under- or over-estimated |
| A3 | The destination access link carries only the managed aggregate, so its rate is the delivered rate | The loss evidence (4.4) is wrong |
| A4 | Capacities C_ℓ are known and constant | Predicted utilizations are scaled wrongly; shaped links (HTB) enforce capacity only approximately |
| A5 | Background on a link changes slowly compared with Δ | The background estimate lags |
| A6 | One aggregate, one source–destination pair, all candidates of equal hop count | Splitting across routes and multi-commodity interaction are out of scope |
| A7 | Telemetry for an interval is available before the next decision | Extra delay lengthens every reaction |

## 4. Algorithm

### 4.1 Predicted utilization

```
ρ_r(D) = max_{ℓ ∈ r} (b̂_ℓ + D) / C_ℓ                                          (4.3)
```

The decision uses the **point** forecast for leaving and the **upper** bound
for returning, so forecast uncertainty can only make a change less likely:

```
ρ_r   = ρ_r(d̂_H)   for every r ∈ R
ρ_a   = max(ρ_a, d / (d·q))   if the active route is lossy (q < 1 − ε)        (4.4)
ρ⁺_r₀ = ρ_r₀(d⁺_H)
```

Equation 4.4 lets measured loss override the model: if the route is losing
traffic it is overloaded, whatever the background estimate says.

### 4.2 Decision rule (Algorithm 1)

```
Algorithm 1  AdaptiveFlow, one control interval
Input:  observation (now, {x_ℓ}, d, g);  state (a, predictor, b̂, q,
        over_since, safe_since, last_change, recent_changes)
Output: route for the next interval

 1  update predictor with d                       (3.1–3.4)
 2  update q and b̂                                (4.1, 4.2)
 3  compute ρ_r for all r, ρ_a correction, ρ⁺_r₀  (4.3, 4.4)

 4  if ρ_a ≥ θ_high:  over_since ← over_since or now   else over_since ← ∅
 5  if a ≠ r₀ and ρ⁺_r₀ ≤ θ_low:
        safe_since ← safe_since or now            else safe_since ← ∅

 6  target ← ∅
 7  if over_since ≠ ∅ and now − over_since ≥ T_leave:          # LEAVE
 8      r* ← argmin_{r ≠ a} (ρ_r, r ≠ r₀, r)                    # ties prefer r₀
 9      if r* exists and ρ_a − ρ_r* ≥ δ:  target ← r*
10  else if safe_since ≠ ∅ and now − safe_since ≥ T_ret:       # RETURN
11      target ← r₀

12  if target = ∅:  return a
13  if now − last_change < τ_d:  return a                       # minimum dwell
14  drop entries of recent_changes older than W
15  if |recent_changes| ≥ N_max:  return a                      # switch budget

16  a ← target;  last_change ← now;  append now to recent_changes
17  over_since ← ∅;  safe_since ← ∅;  q ← 1
18  return a
```

Cost per interval: O(|R|·L) arithmetic operations for L links per route, and
O(|E|) state. No optimisation solver, no training.

### 4.3 Parameters

| Symbol | Name in code | Default | Role |
|---|---|---:|---|
| θ_high | `high` | 0.8 | Predicted utilization at which the active route is left (same value as the reactive baseline) |
| θ_low | `low` | 0.5 | Predicted utilization below which the default route is considered safe (same as the baseline) |
| δ | `gain_margin` | 0.10 | Minimum predicted improvement required to move |
| T_leave | `leave_hold_s` | 0.5 s | How long overload must be predicted before leaving |
| T_ret | `return_hold_s` | 15 s | How long the default route must be predicted safe before returning |
| τ_d | `min_dwell_s` | 2 s | Minimum time between two changes (same as the baseline) |
| N_max, W | `switch_budget`, `budget_window_s` | 4 per 30 s | Hard cap on the change rate |
| H | `horizon` | 4 intervals | Forecast look-ahead |
| ε | `loss_tolerance` | 0.10 | Delivery shortfall treated as loss |
| α_b | `background_alpha` | 0.3 | Smoothing of q and b̂ |

The asymmetry T_leave ≪ T_ret is deliberate: leaving protects traffic and
should be fast; returning only restores a preference and can wait.

### 4.4 How it differs from the reactive baseline

| Aspect | Reactive | AdaptiveFlow |
|---|---|---|
| Quantity compared with the thresholds | Measured utilization of the active route | Predicted utilization of each route with the demand on it |
| Return test | Active (alternate) route below θ_low | Default route would be below θ_low |
| Demand signal | None (bottleneck transmit rate, which saturates at capacity) | Ingress rate, which does not saturate |
| Timing | Newest sample | Forecast H intervals ahead |
| Change-rate control | Dwell before returning only | Dwell on every change, hold times, gain margin, budget |
| Loss | Not used | Overrides the model (4.4) |

## 5. Stability objective and evaluation criteria

### 5.1 Objective

Keep the active route's utilization below θ_high whenever some candidate
route allows it, using as few route changes as possible:

```
minimise    N_sw(T)                       number of route changes in [0, T]
subject to  the fraction of time with loss or with ρ_a ≥ θ_high is as small
            as the candidate routes permit, and
            N_sw(any window of length W) ≤ N_max,  consecutive changes ≥ τ_d apart
```

This is a constrained objective, not a weighted sum: no exchange rate
between a route change and a lost megabit is assumed. Results are therefore
reported as separate metrics and never collapsed into one score.

### 5.2 Guarantees (hold by construction; covered by unit tests)

- **G1, bounded change rate.** Any two changes are at least τ_d apart, and
  any window of length W contains at most N_max changes. Hence
  `N_sw(T) ≤ min(⌊T/τ_d⌋ + 1, N_max·⌈T/W⌉)`.
- **G2, no return under stationary overload.** With constant demand D, no
  background and exact telemetry, if `D / min_{ℓ∈r₀} C_ℓ > θ_low` the policy
  never returns to r₀. Reason: the forecast of a constant series is the
  series, the upper bound is at least the forecast, so ρ⁺_r₀ ≥ D/C > θ_low
  and line 5 never starts the return timer. Under the same conditions the
  reactive rule returns every time the alternate looks idle.
- **G3, uncertainty is conservative.** Increasing z enlarges d⁺ and so can
  only delay or remove returns; it does not affect leaving.

None of these says the policy is *optimal*; they bound its switching.

### 5.3 Evaluation criteria

| Criterion | Metric (from `simulator.summarize` unless marked) | Better |
|---|---|---|
| Delivery | Loss % overall and per workload phase | lower |
| Congestion exposure | Overload time (demand above the route's residual capacity); time with offered utilization ≥ θ_high | lower |
| Reaction | Mean time to mitigate an overload episode | lower |
| Stability | Route changes; changes per minute; minimum and mean dwell | fewer / longer |
| Oscillation | Flaps: returns to a route left less than 10 s earlier | zero |
| Control overhead | Flow-mods: 2 rules per switch on the old route removed and on the new route installed | lower |
| Path preference | Time off the default route | lower, all else equal |
| Forecast quality (planned, with the recorded replay; not implemented) | Mean absolute one-step error of the demand forecast against persistence | lower than persistence |

A design is acceptable only if it reduces flaps and route changes relative to
the reactive baseline **without** more loss than the reactive baseline, and
it must be reported honestly against the conventional baseline too, which
has zero changes by definition.

## 6. Comparison methodology

### 6.1 Offline (this milestone)

All three policies run in the same simulator, on the same demand trace, with
the same telemetry delay and the same assumed swap outage. The reactive
baseline is not re-implemented: `ReactiveBaselinePolicy` wraps the unmodified
`mapleleaf.reactive.ReactiveRoutingPolicy` and feeds it the utilization of
the switch-to-switch links, as the live controller does. A unit test checks
that the wrapper and the class give identical decisions. An ablation,
"AdaptiveFlow, no forecast", replaces the forecaster with persistence, so the
contribution of forecasting can be separated from the contribution of the
counterfactual and stability rules.

Two kinds of demand are used and kept apart everywhere (code, report files,
this document):

- **Synthetic** — generated from formulas and a seed (`scenarios.py`).
- **Recorded** — the offered load measured on the source access link of a
  recorded trial (`recorded.py`), replayed through the fluid model. This is
  a **trace-driven counterfactual**: the demand is measured, the outcome is
  modelled.

Before any counterfactual on a recorded trial is read, the model is checked
against that trial: the trial's own policy is replayed on its own demand and
compared with what was recorded (route-change count, timing of changes,
bottleneck utilization). If the model cannot reproduce the trial it was
taken from, its counterfactuals for that trial carry little weight.

### 6.2 Live (a later milestone; not started)

For reference only, so the offline criteria match what will be measured:
same topology file, workload generator and seeds as M2B/M3.2; the three
policies interleaved in randomised order within one session; the same
metrics as the M3.3 figures plus the stability metrics of 5.3; individual
trials always shown. Two trials per policy, as today, support no statistical
claim; a live comparison intended to support one needs the number of trials
to be fixed in advance from the observed trial-to-trial variation.

## 7. Offline simulation and unit-test plan

### 7.1 Simulation

`scripts/evaluate_adaptiveflow_offline.py` writes `results.json` and
`report.md` into a new directory. It never writes into a run directory.

| Part | Content |
|---|---|
| A, synthetic scenarios | Seven deterministic scenarios × four policies |
| A, seeded | `threshold-noise` over 20 seeds, with exact and with 5 % noisy telemetry |
| A, sensitivity | Each AdaptiveFlow parameter varied alone; assumed swap outage varied for all policies |
| B, recorded | Model validation per trial, then the four policies on each trial's demand |

Scenarios and what each one is for:

| Scenario | Probes |
|---|---|
| `experiment-workload` | The recorded trials' planned load (5.2 then 14.7 Mbit/s against a 10 Mbit/s bottleneck) |
| `sustained-overload` | Oscillation under constant overload |
| `ramp`, `fast-ramp` | Whether forecasting acts before saturation |
| `band-after-overload` | Behaviour inside the 0.5–0.8 hysteresis band |
| `short-bursts` | Bursts shorter than the control delay |
| `constrained-alternate` | An alternate path that is itself limited and carries background traffic |
| `threshold-noise` | Chatter when demand sits on the threshold |

### 7.2 Unit tests (implemented: `tests/test_adaptiveflow.py`, 51 tests)

| Area | What is tested |
|---|---|
| Predictor | Update equations against hand-computed values; constant and ramp series; non-negativity; upper ≥ point; parameter validation |
| Fluid network | Structure equals the live system's (routes, link ids); conservation; bottleneck capping; background priority; randomised bounds |
| Baselines | Conventional never changes; reactive wrapper equals the M3 class decision for decision; reactive oscillation reproduced |
| AdaptiveFlow | G1 (dwell and budget on random demand), G2, G3; no spurious change on a step; hysteresis band; return hold and its restart; leaving a busy alternate via measured loss; missing egress telemetry; noisy telemetry; determinism; decision evidence recorded |
| Simulator | One-interval control delay; swap outage; every metric on a hand-checkable case |
| Recorded loader | Demand recovered from counters in the real file format; model validation passes on a consistent trial and fails on an inconsistent one; inputs never modified |
| Harness and script | Report separates synthetic from recorded; refuses to overwrite or write into a run directory; exit codes |
| Isolation | Live modules do not import the model; the model needs no OS-Ken, Mininet or matplotlib |

### 7.3 Planned, not yet done

- Property-based runs over random topologies with more than two candidate
  routes (the diamond has exactly two).
- Replay of the four recorded trials (9.2) and calibration of τ_sw and of
  the telemetry noise from them.
- A queueing extension of the link model if RTT is to be compared offline.

## 8. Architecture

```mermaid
flowchart TB
    subgraph inputs["Demand sources (kept separate)"]
        SYN["Synthetic scenarios<br/>scenarios.py<br/>formula + seed"]
        REC["Recorded trial artifacts (read-only)<br/>recorded.py<br/>ingress counters → demand trace"]
    end

    subgraph sim["Offline simulator — simulator.py"]
        NET["Fluid network model<br/>network.py<br/>capacities, routes, loss"]
        OBS["Observation for interval k<br/>link rates, ingress d, egress g"]
        NET --> OBS
    end

    subgraph policies["Decision rules behind one interface — policies.py"]
        CONV["Conventional<br/>static shortest path"]
        REACT["Reactive baseline<br/>unmodified mapleleaf.reactive"]
        subgraph af["AdaptiveFlow"]
            PRED["Demand predictor<br/>predictor.py (3.1–3.4)"]
            EST["Delivery and background<br/>estimates (4.1, 4.2)"]
            CF["Counterfactual utilization<br/>of every route (4.3, 4.4)"]
            RULE["Leave / return rule<br/>hold times, gain margin"]
            STAB["Stability gate<br/>minimum dwell, switch budget"]
            PRED --> CF
            EST --> CF
            CF --> RULE --> STAB
        end
    end

    SYN --> NET
    REC --> NET
    OBS --> CONV
    OBS --> REACT
    OBS --> PRED
    OBS --> EST
    CONV -->|"route for interval k+1"| NET
    REACT -->|"route for interval k+1"| NET
    STAB -->|"route for interval k+1"| NET

    sim --> MET["Metrics — summarize()<br/>loss, overload time, changes,<br/>flaps, flow-mods"]
    REC -.->|"recorded route changes,<br/>bottleneck utilization"| VAL["Model validation<br/>validate_fluid_model()"]
    sim -.-> VAL
    MET --> REP["evaluate.py → results.json, report.md<br/>Part A synthetic · Part B recorded"]
    VAL --> REP

    LIVE["Live controller, Mininet adapter, runner<br/>UNCHANGED — not connected to the model"]
    style LIVE stroke-dasharray: 5 5
```

## 9. Offline evaluation

### 9.1 Synthetic results

Everything in this subsection is **synthetic**: formula-generated demand in
a fluid model with an assumed 0.1 s swap outage. It shows how the decision
rules behave under stated conditions. It is not evidence about the real
network.

| Scenario | Policy | Loss (%) | Overload time (s) | Route changes | Flaps | Flow-mods |
|---|---|---:|---:|---:|---:|---:|
| experiment-workload | Conventional | 23.62 | 20.0 | 0 | 0 | 0 |
|  | Reactive | 11.77 | 6.5 | 13 | 12 | 156 |
|  | AdaptiveFlow | 1.55 | 1.0 | 1 | 0 | 12 |
|  | AdaptiveFlow, no forecast | 1.55 | 1.0 | 1 | 0 | 12 |
| sustained-overload | Conventional | 27.91 | 60.0 | 0 | 0 | 0 |
|  | Reactive | 14.88 | 20.0 | 40 | 39 | 480 |
|  | AdaptiveFlow | 0.63 | 1.0 | 1 | 0 | 12 |
|  | AdaptiveFlow, no forecast | 0.63 | 1.0 | 1 | 0 | 12 |
| ramp | Conventional | 24.58 | 37.5 | 0 | 0 | 0 |
|  | Reactive | 13.26 | 13.0 | 29 | 28 | 348 |
|  | AdaptiveFlow | 0.12 | 0.0 | 1 | 0 | 12 |
|  | AdaptiveFlow, no forecast | 0.12 | 0.0 | 1 | 0 | 12 |
| fast-ramp | Conventional | 33.21 | 27.0 | 0 | 0 | 0 |
|  | Reactive | 16.52 | 9.0 | 19 | 18 | 228 |
|  | AdaptiveFlow | 0.20 | 0.0 | 1 | 0 | 12 |
|  | AdaptiveFlow, no forecast | 0.26 | 0.5 | 1 | 0 | 12 |
| band-after-overload | Conventional | 12.90 | 20.0 | 0 | 0 | 0 |
|  | Reactive | 6.85 | 6.5 | 14 | 13 | 168 |
|  | AdaptiveFlow | 0.92 | 1.0 | 2 | 0 | 24 |
|  | AdaptiveFlow, no forecast | 0.92 | 1.0 | 2 | 0 | 24 |
| short-bursts | Conventional | 8.00 | 8.0 | 0 | 0 | 0 |
|  | Reactive | 7.50 | 4.0 | 15 | 14 | 180 |
|  | AdaptiveFlow | 1.10 | 1.0 | 1 | 0 | 12 |
|  | AdaptiveFlow, no forecast | 1.10 | 1.0 | 1 | 0 | 12 |
| constrained-alternate | Conventional | 0.00 | 0.0 | 0 | 0 | 0 |
|  | Reactive | 10.65 | 8.5 | 35 | 34 | 420 |
|  | AdaptiveFlow | 1.16 | 1.0 | 3 | 1 | 36 |
|  | AdaptiveFlow, no forecast | 1.16 | 1.0 | 3 | 1 | 36 |

`threshold-noise`, 20 seeds, mean [min–max]:

| Policy | Loss (%) | Route changes | Flaps |
|---|---:|---:|---:|
| Conventional | 0.03 [0.00–0.08] | 0 | 0 |
| Reactive | 5.79 [5.37–6.04] | 69.5 [65–74] | 68.5 [64–73] |
| AdaptiveFlow | 0.08 [0.07–0.10] | 1 [1–1] | 0 |

With 5 % multiplicative noise on every observed rate the AdaptiveFlow row is
unchanged (1 change, 0 flaps in all 20 seeds) and the reactive row is 68.9
changes [62–72].

Loss on `experiment-workload` under different assumed swap outages:

| Outage τ_sw (s) | Conventional | Reactive | AdaptiveFlow |
|---:|---:|---:|---:|
| 0.0 | 23.62 | 4.72 | 1.18 |
| 0.1 | 23.62 | 11.77 | 1.55 |
| 0.5 | 23.62 | 28.14 | 3.03 |

What the synthetic results do and do not show:

1. **In the model, AdaptiveFlow makes 1–3 route changes where the reactive
   rule makes 13–40**, with lower loss, in all seven scenarios.
2. **Forecasting contributes very little.** The no-forecast ablation has the
   same route-change, flap and flow-mod counts as the full method in all
   seven scenarios. On the two ramps the forecast moves 1 s earlier (27.0 s
   against 28.0 s; 12.5 s against 13.5 s), which changes loss only in
   `fast-ramp` (0.20 % against 0.26 %). In these scenarios nearly all of the
   benefit comes from the counterfactual return test and the stability
   rules, not from prediction.
3. **AdaptiveFlow is not always better than doing nothing.** In
   `constrained-alternate` the demand (9 Mbit/s) never exceeds the default
   bottleneck (10 Mbit/s). The conventional policy loses nothing;
   AdaptiveFlow leaves at 0.9 predicted utilization, pays three swap outages
   and loses 1.16 %. With `gain_margin` 0.3 it does not move at all.
4. **The reactive loss figure depends strongly on the assumed outage**
   (4.7 % to 28 %), because it changes route so often. That parameter is
   unmeasured; see 11.

### 9.2 Recorded trials — not yet run

No recorded artifact is available in the development container, so this
part contains no numbers. To produce it on the Ubuntu PC (read-only on the
run directories, no root, no network activity, about 15 s):

```sh
cd ~/mapleleaf && git fetch origin && git checkout <approved M4A SHA>
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
.venv/bin/python3 scripts/evaluate_adaptiveflow_offline.py \
  --recorded artifacts/m2b-run-001 --recorded artifacts/m2b-run-002 \
  --recorded artifacts/m3.2-run-006 --recorded artifacts/m3.2-run-007 \
  --output-dir artifacts/m4a-offline-eval-001
```

`artifacts/m4a-offline-eval-001/report.md` Part B then holds, per trial, the
model-validation row and the four policies on that trial's demand. Reading
order: validation first. Acceptance thresholds for trusting a trial's
counterfactual, fixed now, before seeing the data:

| Check | Threshold |
|---|---|
| Reactive trials: simulated route-change count | within ±30 % of the recorded count |
| Reactive trials: mean offset of recorded changes to the nearest simulated change | ≤ 1.5 s |
| All trials: bottleneck-utilization mean absolute error | ≤ 0.15 |

If a trial fails these, the conclusion is that the fluid model does not
describe that trial, and its counterfactual rows are not to be quoted.

### 9.3 Findings that changed the design

Three weaknesses appeared in simulation and were fixed in the specification
above; each has a regression test.

| Finding | First version | Change |
|---|---|---|
| A step in demand made the trend forecast overshoot; with the upper bound driving the leave test the policy left the default route at 5.2 Mbit/s on a 10 Mbit/s link | Upper bound used for both tests | Point forecast for leaving, upper bound for returning (4.1) |
| On an alternate saturated by background traffic the background was under-estimated and the policy stayed, losing 15 % | Managed share assumed equal to demand | Delivery ratio from the egress link (4.1, 4.2) and the loss override (4.4) |
| 1 s bursts every 10 s caused 11 changes and more loss than the conventional policy | Return after 3 s | Return hold 15 s, restarted by any burst |

A fourth is a fragility that remains: with `loss_tolerance` 0.02 the policy
flaps (12 changes in `short-bursts`, 16 on noisy `threshold-noise`), because
the swap outage and telemetry noise both look like loss. The default 0.10
with smoothing avoids it in every scenario tried, but the right value
depends on real telemetry noise, which has not been measured.

## 10. Limitations and confounding variables

### 10.1 Limitations of the method

- **The benefit is mostly not predictive.** See 9.1 point 2. Calling the
  method "predictive" is accurate for the counterfactual estimate and weak
  for the forecast. If later evidence agrees, the forecaster should be
  dropped or justified on a scenario where it matters.
- **Reaction is bounded by the control delay.** A burst shorter than
  Δ + T_leave is over before any change takes effect; the first burst is
  always lost.
- **Slow return costs path preference.** In `band-after-overload` the
  traffic stays off the default route for 75 s of 80 s.
- **Single aggregate, two hosts, whole-aggregate moves.** No splitting, no
  interaction between several managed aggregates.
- **Needs telemetry the live controller does not read today.** The live
  loop polls transmit counters of switch-to-switch interfaces only;
  AdaptiveFlow also needs the ingress and egress access-port rates.

### 10.2 Limitations of the offline model

- Fluid, queue-less links: no delay, jitter or RTT; loss is deterministic.
- The swap outage τ_sw is assumed (0.1 s), not measured.
- Telemetry noise is assumed Gaussian and independent per link.
- Capacity is exact; the live links are shaped by HTB, which is approximate.
- The recorded counters are sampled every 1.0 s while the controller decides
  every 0.5 s; a recorded demand trace is held constant across two
  decisions, which hides sub-second variation.

### 10.3 Confounding variables for any comparison

| Confounder | Why it matters | Mitigation |
|---|---|---|
| The alternate path dominates | In `diamond-v1` the alternate is 100 Mbit/s end to end and has the same hop count and delay as the default. A rule that moves once and never returns wins here for trivial reasons; this topology cannot distinguish a good policy from a "sticky" one | Evaluate on a topology with a constrained alternate and background traffic (as in `constrained-alternate`) before claiming generality |
| Equal thresholds, different meaning | θ_high and θ_low are numerically the same for both adaptive policies but are applied to different quantities | State it; do not describe the comparison as "same parameters" |
| Tuning on the test scenarios | AdaptiveFlow's defaults were chosen while looking at these seven scenarios; the reactive baseline was not re-tuned | Freeze the parameters before the recorded replay and any live run; report the sensitivity tables |
| Open-loop workload | UDP at a fixed rate hides how a route change interacts with congestion control | Add a closed-loop workload before generalising |
| Swap outage | Penalises whichever policy changes route more; its true size is unknown | Measure it from recorded probe gaps around route changes; report results across τ_sw |
| Different sessions | The conventional and reactive trials were recorded in different sessions and at different commits | Interleave policies within one session in any future live comparison |
| N = 2 | Two trials per policy show the direction of an effect at most | No statistical claims; individual trials always shown |
| Offline versus live | A model result for AdaptiveFlow is compared with measured results for the baselines | Compare like with like: all three in the model (this document), or all three live |

## 11. Open decisions for the next milestone

Not started; listed for the reviewer.

1. Keep or drop the demand forecaster, given 9.1 point 2.
2. Which topology and background workload to add so the alternate path does
   not dominate.
3. Whether the access-port counters may be added to the live telemetry loop.
4. The number of live trials per policy, fixed in advance.

## 12. Files

| Path | Purpose |
|---|---|
| `adaptiveflow/predictor.py` | Demand forecasters |
| `adaptiveflow/network.py` | Fluid link model |
| `adaptiveflow/policies.py` | Conventional, reactive wrapper, AdaptiveFlow |
| `adaptiveflow/simulator.py` | Simulation loop and metrics |
| `adaptiveflow/scenarios.py` | Synthetic demand scenarios |
| `adaptiveflow/recorded.py` | Recorded-trace loader and model validation |
| `adaptiveflow/evaluate.py` | Evaluation harness and report |
| `scripts/evaluate_adaptiveflow_offline.py` | Command-line entry point |
| `tests/test_adaptiveflow.py` | 51 unit tests |
