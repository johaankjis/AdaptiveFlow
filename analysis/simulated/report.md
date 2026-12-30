# M4C report

## 1. Models against the reported recorded values

Inputs: demand reconstructed from the workload plan (seed 42) x frame factor 1.0410; recorded values as reported by the operator. Fitted parameters: none.

| Set | Policy | Model | Outage (s) | Congested loss (%) sim. / rec. | Error (pp) | Route changes sim. / rec. |
|---|---|---|---:|---:|---:|---:|
| CALIBRATION | conventional | fluid | 0.0 | 34.65 / 31.70 | +2.95 | 0 / 0 |
| CALIBRATION | conventional | fluid | 0.1 | 34.65 / 31.70 | +2.95 | 0 / 0 |
| CALIBRATION | conventional | queue | 0.0 | 31.87 / 31.70 | +0.17 | 0 / 0 |
| CALIBRATION | conventional | queue | 0.1 | 31.87 / 31.70 | +0.17 | 0 / 0 |
| EVALUATION | reactive | fluid | 0.0 | 6.93 / 0.00 | +6.93 | 16 / 15 |
| EVALUATION | reactive | fluid | 0.1 | 16.72 / 0.00 | +16.72 | 13 / 15 |
| EVALUATION | reactive | queue | 0.0 | 0.00 / 0.00 | +0.00 | 16 / 15 |
| EVALUATION | reactive | queue | 0.1 | 7.50 / 0.00 | +7.50 | 16 / 15 |

## 2. Swap-outage and stranded-backlog sensitivity

The reported reactive loss motivated the zero-outage case. Agreement at that setting is not independent validation. Grid results are conditional on the model and do not measure the live swap outage.

- Recorded 0 % read with resolution 0.005 %: largest consistent grid outage 0.0 s, smallest inconsistent 0.0001 s (queue model).
- Recorded 0 % read with resolution 0.5 %: largest consistent grid outage 0.003 s, smallest inconsistent 0.01 s (queue model).
- Dropping old-route managed backlog: 6.93 % simulated reactive loss at 0.0 s outage.
- Dropping old-route managed backlog: 10.93 % simulated reactive loss at 0.1 s outage.

## 3. Confirmation study (SIMULATED, seeds 2000-2029)

### fluid@0.0

| Variant | Loss (%) | Route changes | Flaps | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---:|---:|---:|---:|---:|
| Conventional | 11.61 [11.27, 11.96] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | n/a | n/a |
| Reactive | 10.26 [10.11, 10.43] | 102.23 [100.14, 104.42] | 100.65 [98.56, 102.87] | n/a | n/a |
| AdaptiveFlow | 7.63 [7.51, 7.76] | 1.70 [1.62, 1.78] | 0.40 [0.35, 0.46] | n/a | n/a |
| AdaptiveFlow, no forecast | 7.66 [7.54, 7.79] | 1.97 [1.87, 2.07] | 0.48 [0.42, 0.53] | n/a | n/a |
| AdaptiveFlow r1 (post-hoc) | 7.57 [7.44, 7.69] | 0.84 [0.76, 0.93] | 0.17 [0.13, 0.21] | n/a | n/a |
| AdaptiveFlow r1, no forecast | 7.58 [7.45, 7.71] | 0.98 [0.88, 1.08] | 0.21 [0.16, 0.26] | n/a | n/a |

r1 - original: loss_pct -0.07 [-0.08, -0.06]; route_changes -0.86 [-0.91, -0.80]; flaps -0.24 [-0.27, -0.20]

### fluid@0.1

| Variant | Loss (%) | Route changes | Flaps | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---:|---:|---:|---:|---:|
| Conventional | 11.61 [11.27, 11.96] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | n/a | n/a |
| Reactive | 15.21 [14.99, 15.45] | 59.42 [58.14, 60.75] | 57.81 [56.51, 59.19] | n/a | n/a |
| AdaptiveFlow | 7.74 [7.62, 7.87] | 1.71 [1.63, 1.79] | 0.41 [0.36, 0.46] | n/a | n/a |
| AdaptiveFlow, no forecast | 7.79 [7.67, 7.92] | 1.98 [1.88, 2.08] | 0.49 [0.43, 0.54] | n/a | n/a |
| AdaptiveFlow r1 (post-hoc) | 7.64 [7.51, 7.77] | 0.84 [0.76, 0.93] | 0.17 [0.13, 0.21] | n/a | n/a |
| AdaptiveFlow r1, no forecast | 7.66 [7.53, 7.79] | 0.98 [0.88, 1.08] | 0.21 [0.16, 0.26] | n/a | n/a |

r1 - original: loss_pct -0.11 [-0.12, -0.09]; route_changes -0.87 [-0.93, -0.81]; flaps -0.24 [-0.28, -0.20]

### queue@0.0

| Variant | Loss (%) | Route changes | Flaps | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---:|---:|---:|---:|---:|
| Conventional | 9.00 [8.74, 9.27] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | 561 [556, 566] | 0.00 [0.00, 0.00] |
| Reactive | 0.00 [0.00, 0.00] | 96.93 [94.98, 98.98] | 94.98 [93.03, 97.09] | 159 [158, 160] | 9.60 [9.47, 9.74] |
| AdaptiveFlow | 6.21 [6.06, 6.37] | 1.67 [1.61, 1.72] | 0.33 [0.29, 0.37] | 362 [359, 365] | 0.57 [0.55, 0.60] |
| AdaptiveFlow, no forecast | 6.12 [5.98, 6.27] | 1.98 [1.90, 2.07] | 0.41 [0.37, 0.46] | 375 [369, 380] | 0.74 [0.70, 0.78] |
| AdaptiveFlow r1 (post-hoc) | 6.23 [6.08, 6.39] | 1.34 [1.29, 1.40] | 0.19 [0.16, 0.22] | 361 [358, 364] | 0.43 [0.41, 0.45] |
| AdaptiveFlow r1, no forecast | 6.20 [6.06, 6.36] | 1.07 [1.01, 1.15] | 0.14 [0.11, 0.17] | 361 [358, 364] | 0.26 [0.23, 0.28] |

r1 - original: loss_pct 0.02 [0.02, 0.03]; route_changes -0.32 [-0.35, -0.29]; flaps -0.14 [-0.17, -0.12]

### queue@0.1

| Variant | Loss (%) | Route changes | Flaps | p95 queueing delay (ms) | Reorder-exposed (%) |
|---|---:|---:|---:|---:|---:|
| Conventional | 9.00 [8.74, 9.27] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | 561 [556, 566] | 0.00 [0.00, 0.00] |
| Reactive | 8.95 [8.81, 9.09] | 90.72 [88.62, 92.94] | 88.88 [86.77, 91.14] | 73 [73, 74] | 3.44 [3.41, 3.48] |
| AdaptiveFlow | 6.31 [6.16, 6.46] | 1.67 [1.61, 1.72] | 0.33 [0.29, 0.37] | 361 [359, 364] | 0.57 [0.55, 0.60] |
| AdaptiveFlow, no forecast | 6.24 [6.10, 6.39] | 1.98 [1.90, 2.07] | 0.42 [0.36, 0.46] | 374 [369, 379] | 0.74 [0.69, 0.78] |
| AdaptiveFlow r1 (post-hoc) | 6.32 [6.17, 6.47] | 1.34 [1.29, 1.40] | 0.19 [0.16, 0.22] | 361 [358, 364] | 0.43 [0.41, 0.45] |
| AdaptiveFlow r1, no forecast | 6.29 [6.14, 6.44] | 1.07 [1.01, 1.15] | 0.14 [0.11, 0.17] | 361 [358, 364] | 0.25 [0.23, 0.28] |

r1 - original: loss_pct 0.01 [0.00, 0.02]; route_changes -0.32 [-0.35, -0.29]; flaps -0.14 [-0.17, -0.12]

## 4. Pre-declared r1 rule

Adopt r1 only if, at the primary outage and in BOTH the fluid and the queue model, (a) the upper 95% bound of the paired loss difference r1 - original is at most +0.10 percentage points, (b) the upper 95% bound of the paired route-change difference is at most 0, and (c) no topology has a paired loss difference whose lower 95% bound exceeds +0.25 percentage points.

The rule and results share their first repository commit. The repository does not independently timestamp the rule before analysis.

**Outcome: adopt r1.**

- fluid: (a) -0.059 pp pass; (b) -0.803 pass; (c) worst topology three-balanced +0.000 pp pass
- queue: (a) +0.030 pp pass; (b) -0.294 pass; (c) worst topology weaker-alternate +0.061 pp pass

## 5. Pre-registered predictions

Agreement with the frozen file `protocol/m4c/predictions.json` is `exact`. Only exact agreement passes verification.
