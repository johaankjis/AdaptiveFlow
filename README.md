# AdaptiveFlow

*Stability-aware congestion management in software-defined networks*

"When a network path becomes congested, should the controller move traffic immediately or wait until another path offers a sustained improvement?"

AdaptiveFlow is the routing policy and offline simulation package (`adaptiveflow/`). MapleLeaf is the experimental framework (`mapleleaf/`), providing OS-Ken OpenFlow controller integration, Mininet emulation execution, workloads, metrics, and measurement capture. Plotting modules live under `visualization/`. Package names and Python imports remain unchanged.

## 1. Project overview and validation status

The evidence in this repository falls into four categories, and every table and figure states which one it shows:

- **Measured (historical, operator-reported):** Mininet trials of the two baseline policies only — conventional shortest-path routing and reactive threshold routing — two trials per policy, both with workload seed 42, on the diamond topology. These are operator-reported summary values; the raw recordings remain on the operator's Ubuntu host and are not in this repository. See [provenance and limitations](docs/evidence-index.md).
- **Simulated:** Every AdaptiveFlow result (fluid model and queue model).
- **Tested with mocks:** AdaptiveFlow's controller integration, verified against an offline mock backend and a fake `os_ken` package (no live run).
- **Pending:** Live AdaptiveFlow validation in Mininet and the pre-registered prospective pilot. No AdaptiveFlow trial has been measured and no statistical significance is claimed.

## 2. Network topology and how routing decisions work

<a href="docs/figures/Diamond.png"><img src="docs/figures/Diamond.png" width="500" alt="Diamond topology connecting host h1 through switch s1 to host h2 through switch s4, with a 10 Mbit/s bottleneck on link s2-s4 and a 100 Mbit/s alternate path through s3"></a>

*Diamond topology (`scenarios/diamond-v1.json`): host `h1` connects to `s1` and `h2` to `s4` (100 Mbit/s, 1 ms access links); core links have 5 ms delay, with a 10 Mbit/s bottleneck on `s2-s4` and a 100 Mbit/s alternate path via `s3`.*

Host `h1` sends traffic to `h2` over `scenarios/diamond-v1.json`. The default shortest path `h1-s1-s2-s4-h2` crosses a 10 Mbit/s bottleneck on `s2-s4`, while the alternate path `h1-s1-s3-s4-h2` runs at 100 Mbit/s (all other links are 100 Mbit/s; core links have 5 ms delay).

Three routing policies are compared under a 0.5 s control loop:

- **Conventional shortest-path routing:** Always forwards traffic on the static default path and never reroutes.
- **Reactive threshold routing (`mapleleaf/reactive.py`):** Checks the maximum measured utilization across the active route's links each interval. When active-route utilization exceeds the high threshold (0.8) and an alternate route has lower measured utilization, it switches immediately to the least-utilized alternate. When on a non-default route, it returns to the default route once the *active* route's utilization drops below the low threshold (0.5) and a minimum dwell time (2.0 s) has elapsed. The return test looks at the route currently carrying the traffic, not at what the default path would carry. The 100 Mbit/s alternate therefore soon looks lightly loaded, traffic returns to the default path, the bottleneck overloads again, and the cycle repeats.
- **AdaptiveFlow (`adaptiveflow/policies.py`):** Tracks per-link background traffic and evaluates the *counterfactual* utilization every candidate route would experience if it carried the managed aggregate, combined with direct loss evidence from the smoothed delivered-to-offered ratio. It leaves the active route only after predicted utilization stays at or above 0.8 for a 0.5 s hold period and the best alternate improves predicted utilization by at least a 0.10 gain margin. It returns to the default route only after the *default* route's predicted utilization (using an upper demand bound) stays at or below 0.5 for 15.0 s. All switches are also gated by a 2.0 s minimum dwell time and a budget of at most 4 route changes per 30 s. **AdaptiveFlow r1** is the refined parameter set of AdaptiveFlow adopted post hoc under a pre-declared rule; it adds a fresh-loss-evidence check so stale smoothed loss cannot trigger a switch after overload has ended. AdaptiveFlow and AdaptiveFlow r1 use a damped-trend (Holt) demand forecaster by default. It has a known step-overshoot defect at traffic onset and gave no benefit in simulation; a no-forecast variant (last-value predictor) is evaluated alongside it.

## 3. Quick start (offline demo)

Requirements: Python 3.11 or later, standard library only (no `sudo`, no live networking).

```sh
git clone https://github.com/johaankjis/AdaptiveFlow.git
cd AdaptiveFlow
python3 -B scripts/run_m6a_trial.py --arm adaptiveflow-r1 --seed 9001 \
  --mode offline --purpose non-pilot-validation --output-dir out/demo-trial
```

This finishes in under a second with exit status 0 and prints a JSON summary containing `"execution_verified": true`, `"evidence_kind": "synthetic"`, `"measured": false`, `"execution_mode": "offline-dry-run"`, and `policy_execution` with `decision_record_count` 120 and `route_change_count` 1.

Artifacts are written to `out/demo-trial/`: `summary.json`, `manifest.json`, `workload.json`, `route_plan.json`, `policy_verification.json`, `raw/` (synthetic `iperf3`, `ping`, and controller logs), and `capture/` (including a `FIXTURE` marker file). The command exercises the real runner and controller-side AdaptiveFlow engine against an offline mock backend on a virtual clock, so all values are synthetic rather than live measurements. The runner refuses to write into an existing `--output-dir` (pass a new path to re-run), and seeds 3001–3040 are reserved for the pre-registered study and refused in offline mode.

Run the offline test suite:

```sh
python3 -B -m unittest discover -s tests
```

Expected: `Ran 1412 tests` and `OK (skipped=39)` with the standard library only, in about 2.5 minutes. The 39 skipped tests need Matplotlib (38) or `jsonschema` (1); with both installed none are skipped. Run the suite from a `git clone`: the runner's provenance tests read the commit hash from Git and fail in a ZIP download.

## 4. Evaluation and key findings

<a href="docs/figures/m4c-model-dependence.png"><img src="docs/figures/m4c-model-dependence.png" width="900" alt="Simulated comparison of conventional, reactive, and AdaptiveFlow policies across four topologies under the fluid model with 0.1 s assumed switching interruption (top row) and the queue model with no switching interruption (bottom row)"></a>

*Simulated comparison on synthetic demand across four parallel-path topologies (dominant alternate, balanced, weaker alternate, three equal) over 30 confirmation seeds (2000–2029). Top row: fluid model with an assumed 0.1 s interruption per route change. Bottom row: queue model with no switching interruption. Columns: packet loss, p95 queueing delay (queue model only), and route changes (symlog scale). AdaptiveFlow r1 changed routes far less often than reactive routing in both models, while the packet-loss ranking between reactive routing and AdaptiveFlow reversed across the two models.*

All rows below are **simulated** unless explicitly marked measured:

| Setting | Policy | Loss | Route changes | Source |
|---|---|---|---|---|
| Historical Mininet, operator-reported (**measured**; diamond, seed 42, 2 trials/policy) | Conventional | 31.70 % (congested phase) | 0 | [historical-recorded-summary.md](analysis/historical-recorded-summary.md) |
| Historical Mininet, operator-reported (**measured**; diamond, seed 42, 2 trials/policy) | Reactive | 0.00 % (congested phase) | 15 / trial (30 total; 180 mid-trial rule modifications / trial, 360 total) | [historical-recorded-summary.md](analysis/historical-recorded-summary.md) (loss, 15 route changes); the per-trial basis, the totals and the rule-modification counts are operator-reported and not in any file of this repository |
| Fluid model, 0.1 s assumed interruption (**simulated**; 4 topologies × 6 workloads × 30 seeds) | Reactive | 15.10 % | 58.48 | [m4b-model-validation.md](docs/m4b-model-validation.md) |
| Fluid model, 0.1 s assumed interruption (**simulated**; 4 topologies × 6 workloads × 30 seeds) | AdaptiveFlow (original) | 7.75 % | 1.87 (96.8 % fewer than reactive; applies to this fluid experiment only) | [m4b-model-validation.md](docs/m4b-model-validation.md) |
| Queue model, no switching interruption (**simulated**; seeds 2000–2029, per 120-s trial) | Conventional | 9.00 % | 0.00 | [analysis/simulated/report.md](analysis/simulated/report.md) (§3, `queue@0.0`) |
| Queue model, no switching interruption (**simulated**; seeds 2000–2029, per 120-s trial) | Reactive | 0.00 % | 96.93 | [analysis/simulated/report.md](analysis/simulated/report.md) (§3, `queue@0.0`) |
| Queue model, no switching interruption (**simulated**; seeds 2000–2029, per 120-s trial) | AdaptiveFlow r1 | 6.23 % | 1.34 | [analysis/simulated/report.md](analysis/simulated/report.md) (§3, `queue@0.0`) |

Against the measured conventional baseline (31.70 % congested-phase loss), the queue model calibrates to 31.87 % with no fitted parameters ([analysis/simulated/report.md](analysis/simulated/report.md), §1); the fluid model gives 34.65 %.

Key findings:

- **Stability holds across both models:** AdaptiveFlow and AdaptiveFlow r1 perform far fewer route changes and flaps than reactive routing under both the fluid and queue models.
- **Packet-loss ranking is model-dependent:** The fluid model with an assumed 0.1 s interruption per switch penalises frequent switching and favours AdaptiveFlow, whereas the queue model with no switching interruption makes reactive routing lossless. The earlier loss advantage was therefore a property of the link model rather than an established live result.
- **Modeled reordering exposure:** Under the queue model without interruption, reactive routing exposes 9.60 % of traffic to possible reordering versus 0.43 % for AdaptiveFlow r1. This is modeled exposure, not receiver-observed packet reordering.
- **Forecasting and model assumptions:** The damped-trend demand forecaster gave no benefit in simulation and exhibits a step-overshoot defect at traffic onset. Queue capacity (1000 packets) and switching interruption are model assumptions, not measured quantities.

<details>
<summary><strong>Why the loss ranking changes</strong></summary>

<a href="docs/figures/m4c-queue-mechanism.png"><img src="docs/figures/m4c-queue-mechanism.png" width="800" alt="Queue-model time series on diamond-v1 showing offered rate, delivered rate, and bottleneck buffer backlog for conventional and reactive routing"></a>

*Simulated queue model on `diamond-v1`, planned workload seed 42, with no switching interruption.*

Conventional routing keeps the roughly 15 Mbit/s offered load on the 10 Mbit/s bottleneck path, so the queue fills to its 1000-packet limit and excess packets are dropped. Reactive routing switches onto the 100 Mbit/s alternate path; packets already queued on the old path continue draining and arriving while new packets travel over the alternate path, so delivered rate can briefly exceed offered rate and nothing is dropped when switching itself carries zero cost. Those two concurrent in-flight streams are what create reordering exposure. If switching interrupts forwarding (the fluid model's 0.1 s assumption), every switch drops packets, penalising frequent switching. The real switching cost in Mininet has not yet been measured.

</details>

## 5. Repository layout

| Path | Contents |
|---|---|
| `adaptiveflow/` | AdaptiveFlow policy, predictors, fluid and queue models, offline studies, live controller binding, block and session runners |
| `mapleleaf/` | Experimental framework: OS-Ken controller integration, Mininet adapter, trial runner, workloads, metrics, measurement capture |
| `visualization/` | Plotting modules for baseline and comparative figures |
| `scripts/` | CLI entry points for offline trials, simulated studies, figure generation, capture collection, and environment checks |
| `tests/` | Unit and integration tests; `tests/fixtures/` holds clearly marked synthetic fixtures and a fake `os_ken` package (never measurements) |
| `protocol/m4c/` | Frozen pre-registered predictions, reserve-seed companion, and `diamond-balanced-v1.json` topology |
| `scenarios/` | Baseline diamond topology (`diamond-v1.json`) |
| `schemas/` | JSON Schemas for workloads, manifests, summaries, decision logs, and instrumentation captures |
| `analysis/` | Operator-reported historical summary (`historical-recorded-summary.{json,md}`) and committed simulated outputs (`analysis/simulated/`) |
| `docs/` | Architecture, design, provenance, reproducibility, frozen protocol, amendment, and Ubuntu operator runbooks |
| `docs/figures/` | Topology and simulation figures embedded in this README |

## 6. Reproducing the results

Full environment notes and commands are in [docs/reproducibility.md](docs/reproducibility.md). All commands below run offline without `sudo` and never touch the reserved study seeds (3001–3040):

- **Test suite:**
  ```sh
  python3 -B -m unittest discover -s tests
  ```
- **Simulated studies** (outputs are simulated; about 2–3 min for the fluid-model suite and about 1.5 min for the queue-model confirmation study; install `pip install -r requirements-visualization.txt` and drop `--no-figures` to regenerate figures):
  ```sh
  python3 -B scripts/run_m4b_study.py --output-dir out/m4b --jobs 4 --no-figures
  python3 -B scripts/run_m4c.py --output-dir out/m4c --jobs 4 --no-figures
  ```
- **Verify frozen pre-registered predictions:**
  ```sh
  sha256sum protocol/m4c/predictions.json protocol/m4c/predictions-reserve-3021-3040.json
  # Expected:
  # 34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8  protocol/m4c/predictions.json
  # e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2  protocol/m4c/predictions-reserve-3021-3040.json

  # Prints: exact
  python3 -B -c "import json; from adaptiveflow.m4c import pre_registered_predictions as p, compare_predictions as c; print(c(json.load(open('protocol/m4c/predictions.json')), p()).value)"

  # Prints: verified
  python3 -B -c "from adaptiveflow.reserve_companion import verify_reserve_companion as v; print(v('protocol/m4c/predictions-reserve-3021-3040.json')['status'])"
  ```

Steps that depend on the historical Mininet recordings (`--recorded`, `--calibration`/`--evaluation`, and measured baseline/comparative figure regeneration) cannot be reproduced from this repository because the raw recordings are not included.

Live Mininet emulation requires Ubuntu, root privileges, and OS-Ken; see [docs/ubuntu-install.md](docs/ubuntu-install.md) and [docs/m6a1-operator-runbook.md](docs/m6a1-operator-runbook.md) (separate from the offline quick start above).

## 7. Limitations and planned live validation

- **Small historical baseline sample:** Only two historical trials per baseline policy, workload seed 42, on one topology (`diamond-v1`).
- **Summary-only historical records:** Historical baseline numbers are operator-reported summaries; the raw recordings live on the operator's Ubuntu host and are not in this repository.
- **No measured AdaptiveFlow trials:** Controller integration has been tested only with mocks and a fake `os_ken` package.
- **Model assumptions and non-blind comparison:** Simulated outcomes depend on fluid and queue models with assumed switching interruption and queue capacity (1000 packets), and comparing those models against the recorded aggregates was not blind.
- **Modeled reordering:** Reported reordering percentages are modeled exposure rather than receiver-observed out-of-order packets.
- **Post-hoc parameter selection:** The `r1` parameter set was adopted post hoc under a pre-declared decision rule.
- **Planned validation:** Live AdaptiveFlow validation on Ubuntu/Mininet (non-pilot seeds), followed by the pre-registered prospective study (pilot seeds 3001–3003, formal seeds through 3020, reserve pool 3021–3040) governed by the frozen protocol [docs/m4c-experimental-protocol.md](docs/m4c-experimental-protocol.md) and approved amendment [docs/m4c-protocol-amendment-1.md](docs/m4c-protocol-amendment-1.md).
