# Architecture

This document describes the components of the repository and how data moves
between them. It was written against the code at `368e2d2`. Module names
link to the source, and each module's docstring is the detailed reference.

The repository has three Python packages and a set of entry-point scripts:

| Package | Role | Dependencies |
|---|---|---|
| [`mapleleaf/`](../mapleleaf/) | Live experiment framework: topology, workload, conventional and reactive routing, OpenFlow 1.3 controller, Mininet backend, runner, metrics, capture and measurement validation | Standard library. `os_ken` and `mininet` are imported lazily, only in live paths |
| [`adaptiveflow/`](../adaptiveflow/) | AdaptiveFlow policy and offline models: predictor, policies, fluid and queue simulators, studies, frozen M4C protocol, AdaptiveFlow engine binding, block and session runners | Standard library. `matplotlib` is imported lazily, only for figures |
| [`visualization/`](../visualization/) | Figures from recorded `summary.json` files and run directories (M2C, M3, M3.3) | Standard library to import. `matplotlib` is needed to render |
| [`scripts/`](../scripts/) | Command-line entry points | See [reproducibility](reproducibility.md) |

## 1. The isolation rule

`mapleleaf` never imports `adaptiveflow`. The live controller reaches an
external policy engine only through a module path in an environment
variable:

```
MAPLELEAF_ROUTING_POLICY=adaptiveflow-r1
MAPLELEAF_POLICY_ENGINE=adaptiveflow.live_binding:build_engine
```

`mapleleaf.emulation_contracts.ENV_POLICY_ENGINE` names the variable, and
`mapleleaf.policy_loop.load_policy_engine` imports the
`package.module:factory` spec. The controller and runner check the
configuration and the engine before they announce readiness. Four tests
enforce the rule for the modules on the live and capture paths:
`test_runner_never_names_adaptiveflow` (`tests/test_m5e_framework.py`),
`test_live_mapleleaf_modules_still_never_name_adaptiveflow`
(`tests/test_m5f_framework.py`),
`test_controller_path_modules_never_name_adaptiveflow`
(`tests/test_m6a1_framework.py`) and
`test_the_capture_modules_the_runner_loads_never_name_adaptiveflow`
(`tests/test_m6a1_end_to_end.py`). The read-only historical audit
`mapleleaf/measurement_audit.py` maps the two AdaptiveFlow policy-ID strings
to arm names. It does not import the package.

The dependency therefore runs one way: `adaptiveflow` imports from
`mapleleaf`, for example `live_binding` uses `mapleleaf.controller.topology_from_plan`
and the block runner calls `mapleleaf.runner`.

## 2. The four registered arms

| Arm (protocol name) | Run policy ID | Live implementation | Offline model |
|---|---|---|---|
| `conventional` | `conventional-shortest-path` | Static rules from `mapleleaf.routing.shortest_path`, installed once per switch connection | `adaptiveflow.policies.ConventionalPolicy` |
| `reactive` | `reactive-congestion-v1` | `mapleleaf.reactive.ReactiveRoutingPolicy` through `mapleleaf.reactive_execution.ReactiveExecutionEngine` (thresholds 0.8 and 0.5, 2 s minimum dwell) | `adaptiveflow.policies.ReactiveBaselinePolicy`, which wraps the same class |
| `adaptiveflow-r1` | `adaptiveflow-r1` | `adaptiveflow.live_engine.AdaptiveFlowExecutionEngine`, loaded through `adaptiveflow.live_binding:build_engine` | `adaptiveflow.study.ABLATIONS["adaptiveflow-r1"]`: `AdaptiveFlowPolicy` with the damped-trend `HoltPredictor` and fresh loss evidence |
| `adaptiveflow-r1-no-forecast` | `adaptiveflow-r1-no-forecast` | Same engine and binding | Same policy with `LastValuePredictor` (ablation arm) |

`AdaptiveFlowPolicy` (`adaptiveflow/policies.py`) updates a demand
forecast from the ingress rate each interval, estimates per-link background
traffic, predicts the utilisation of every candidate route under the
forecast, and changes route only when the predicted gain is sustained and
large enough and the stability constraints allow it (minimum dwell, switch
budget, return hold, gain margin).

## 3. `mapleleaf/`: the live experiment framework

### Inputs

| Module | Responsibility |
|---|---|
| [`topology.py`](../mapleleaf/topology.py) | Load and validate port-free undirected topology JSON (`schema_version = 1`). `scenarios/diamond-v1.json` and `protocol/m4c/diamond-balanced-v1.json` are the two topologies used |
| [`workload.py`](../mapleleaf/workload.py) | Seeded, SHA-256-derived open-loop UDP schedules (`mapleleaf.workload-v1`): four `h1 -> h2` flows, an uncongested phase (10–30 s) and a congested phase (40–60 s) |
| [`routing.py`](../mapleleaf/routing.py) | Minimum-hop shortest path with a full-path lexical tie-break |
| [`reactive.py`](../mapleleaf/reactive.py), [`reactive_execution.py`](../mapleleaf/reactive_execution.py) | Reactive policy with hysteresis and minimum dwell, and its execution engine against a `ForwardingInterface` |
| [`emulation_contracts.py`](../mapleleaf/emulation_contracts.py) | Shared dataclasses (`RoutePlan`, `SwitchFlowRule`, ...), environment-variable names, policy IDs and the `EmulationBackend` protocol |

### Execution

| Module | Responsibility |
|---|---|
| [`mininet_adapter.py`](../mapleleaf/mininet_adapter.py) | `build_route_plan` turns a topology into a deterministic `RoutePlan` (addresses, DPIDs, OpenFlow ports, exact-match rules, candidate routes). `MininetBackend` is the live backend: `OVSKernelSwitch` with OpenFlow 1.3, `TCLink` with HTB and netem, loopback controller, private `10.10.0.0/24` hosts, no physical NIC on any bridge, hygiene-checked teardown. Mininet is imported only inside `MininetBackend.start` |
| [`controller.py`](../mapleleaf/controller.py) | Pure `BaselineRuleEngine` plus the OS-Ken app `BaselineOpenFlow13Controller` (defined only when `os_ken` imports). Installs a table-miss drop and the plan's rules on each switch connection. For dynamic arms it runs the reactive engine or the engine named by `MAPLELEAF_POLICY_ENGINE` every 0.5 s through `policy_loop`. Started by `scripts/osken_launcher.py`, because os-ken 4 and later have no `osken-manager` |
| [`policy_loop.py`](../mapleleaf/policy_loop.py) | One poll step shared by the live controller and the offline mock: read counters, ask the engine, validate and append the `mapleleaf.decision-log-v1` record, write the `mapleleaf.controller-poll-v1` line. Unreadable counters raise and are never read as idle. Also holds `load_policy_engine` and `verify_dynamic_execution` |
| [`runner.py`](../mapleleaf/runner.py) | `run_experiment` runs one trial against any backend: `MininetBackend` live, `OfflineMockBackend` on a virtual clock offline. It schedules phases on a monotonic clock, guarantees teardown (the controller stops before Mininet), probes Git and tool provenance, and writes `summary.json`, `manifest.json`, `workload.json`, `route_plan.json`, `policy_verification.json` (when the run has a verification record) and the `raw/` and `capture/` trees |
| [`capture_writer.py`](../mapleleaf/capture_writer.py) | Pure, injectable producers of the M6A.1 live capture: clock anchor, capture plan, `tc -s -j` qdisc and class samples, environment snapshots, controller CPU. It runs no command itself; the runner injects the backend |
| [`numeric.py`](../mapleleaf/numeric.py) | `sequential_float_sum`, an order-defined left-to-right sum that keeps serialised output identical on Python 3.11 and 3.12+ |

### Outputs and validation

| Module | Responsibility |
|---|---|
| [`metrics.py`](../mapleleaf/metrics.py) | Parse `iperf3 -J`, `ping -D`, sysfs counters and controller events into a validated `mapleleaf.summary-v1` report |
| [`manifest.py`](../mapleleaf/manifest.py) | `mapleleaf.experiment-manifest-v1`: Git commit and dirty flag, tool versions, configuration and artifact SHA-256 fingerprints |
| [`decision_log.py`](../mapleleaf/decision_log.py) | Decision-log validation and summaries (route changes, decision latency) |
| [`measurement_collection.py`](../mapleleaf/measurement_collection.py) | `collect_capture` reads a run directory read-only and assembles a `mapleleaf.instrumentation-capture-v2` or `-v3` document and a readiness report. The capture kind comes from the fixture marker: a run with `capture/FIXTURE` is always `synthetic`, and `measured` is reserved for unmarked `live-mininet` runs |
| [`measurement_evidence.py`](../mapleleaf/measurement_evidence.py) | Validate capture documents against their plan (M5C) |
| [`measurement_audit.py`](../mapleleaf/measurement_audit.py), [`measurement_provenance.py`](../mapleleaf/measurement_provenance.py) | Read-only audit of historical run directories and their manifests (M5B, M5C) |

### Live data flow for one trial

```
scripts/run_m6a_trial.py --mode live
  -> mapleleaf.runner.run_experiment(backend=MininetBackend)
       topology + workload -> mininet_adapter.build_route_plan -> route_plan.json
       start OS-Ken (scripts/osken_launcher.py mapleleaf.controller)
         env: MAPLELEAF_ROUTING_POLICY, MAPLELEAF_POLICY_ENGINE, MAPLELEAF_DECISION_LOG,
              MAPLELEAF_CONTROLLER_POLLS, MAPLELEAF_CONTROLLER_EVENTS, ...
         every switch connects -> static rules -> policy_loop every 0.5 s
           -> raw/decision_log.jsonl, raw/controller_polls.jsonl, raw/controller_events.jsonl
       Mininet + OVS + TCLink (HTB + netem); iperf3 servers and clients; ping -D
         -> raw/iperf3_*.json, raw/iperf3_server_*.json, raw/ping.log, raw/link_counters.jsonl
       capture_writer (injected tc/ip runner, clocks)
         -> capture/clock_anchor.json, capture_plan.json, qdisc_*.json, environment_*.json,
            controller_cpu.json
       teardown: controller first, then Mininet; hygiene check
       -> summary.json (metrics), manifest.json (provenance, fingerprints)
scripts/collect_m5e_capture.py --source-execution-mode live-mininet
  -> measurement_collection.collect_capture -> capture.json + readiness.json
```

Offline, `--mode offline` builds the same `run_experiment` call with
`OfflineMockBackend` and a virtual clock. The mock runs the real engine of
each arm through `policy_loop`, generates synthetic telemetry from a
bounded traffic model, writes the same file layout with
`execution_mode: "offline-dry-run"` and adds `capture/FIXTURE`, so the
collector labels its capture `synthetic`.

## 4. `adaptiveflow/`: the policy and the offline models

### Policy and models

| Module | Responsibility |
|---|---|
| [`predictor.py`](../adaptiveflow/predictor.py) | O(1) demand predictors: `HoltPredictor` (damped trend) and `LastValuePredictor` |
| [`policies.py`](../adaptiveflow/policies.py) | `ConventionalPolicy`, `ReactiveBaselinePolicy`, `AdaptiveFlowPolicy` behind one `Observation -> route` interface |
| [`network.py`](../adaptiveflow/network.py) | Fluid model: per-interval rate shortfall is lost, no queue |
| [`queueing.py`](../adaptiveflow/queueing.py) | Queue model (M4C): a 1000-packet FIFO per core link served at the HTB rate, 1066-byte frames; parameters are taken from the emulator configuration, not fitted |
| [`simulator.py`](../adaptiveflow/simulator.py) | Time-stepped simulation with one interval of control delay, and the summary metrics (loss, route changes, queueing delay, reorder exposure) |
| [`scenarios.py`](../adaptiveflow/scenarios.py), [`suite.py`](../adaptiveflow/suite.py) | Synthetic demand scenarios and the M4B suite (4 topologies × 6 workload classes) |

### Studies (all output is simulated)

| Module | Responsibility |
|---|---|
| [`evaluate.py`](../adaptiveflow/evaluate.py) | M4A offline evaluation |
| [`study.py`](../adaptiveflow/study.py), [`study_report.py`](../adaptiveflow/study_report.py), [`figures.py`](../adaptiveflow/figures.py) | M4B suite comparison, ablation, sensitivity and robustness; `POLICIES` and `ABLATIONS` registries |
| [`recorded.py`](../adaptiveflow/recorded.py), [`discrepancy.py`](../adaptiveflow/discrepancy.py) | Demand traces from recorded run directories, and simulated-versus-recorded discrepancy checks (read-only) |
| [`validation.py`](../adaptiveflow/validation.py), [`recorded_validation.py`](../adaptiveflow/recorded_validation.py) | M4C model validation with a calibration/evaluation split. `RECORDED_M4B` holds the aggregate values the operator reported on 2026-11-30 |
| [`m4c.py`](../adaptiveflow/m4c.py), [`m4c_report.py`](../adaptiveflow/m4c_report.py), [`m4c_figures.py`](../adaptiveflow/m4c_figures.py) | The frozen protocol `PROTOCOL`, `arm_order(seed)`, the r1 adoption rule and `pre_registered_predictions()`, which regenerates `protocol/m4c/predictions.json` |
| [`reserve_companion.py`](../adaptiveflow/reserve_companion.py) | Generates and verifies the reserve-seed companion `protocol/m4c/predictions-reserve-3021-3040.json` |
| [`amendment_analysis.py`](../adaptiveflow/amendment_analysis.py) | The Amendment 1 statistics (exact signed-rank, Holm, Hodges–Lehmann, sample-size rule, replacement schedule, S5 scoring). Its outputs are labelled `synthetic-offline`; it does no file I/O |
| [`integration.py`](../adaptiveflow/integration.py) | M5A replay of both r1 arms on observations or historical demand. Output is `simulated` even when the input is a recording |

### Experiment execution

| Module | Responsibility |
|---|---|
| [`live_engine.py`](../adaptiveflow/live_engine.py) | `AdaptiveFlowExecutionEngine`: turns cumulative interface counters into rates, runs the registered r1 policy unchanged, and drives a `ForwardingInterface` |
| [`live_binding.py`](../adaptiveflow/live_binding.py) | `build_engine`, the `MAPLELEAF_POLICY_ENGINE` factory (`ENGINE_SPEC`). It refuses any policy ID other than the two r1 arms |
| [`mock_experiment.py`](../adaptiveflow/mock_experiment.py) | M5D/M5F deterministic mock experiment path for all four arms through the simulator; output is `simulated` |
| [`block_runner.py`](../adaptiveflow/block_runner.py) | One `(seed, topology)` block: four arms in the frozen `arm_order(seed)`, a 30 s cooldown after every trial, exclusion log, hard stop, and the purpose gate `check_purpose` (validation seeds only outside 3001–3040; pilot and formal live only, with a named approver) |
| [`session_runner.py`](../adaptiveflow/session_runner.py) | A list of seeds, both topologies per seed in the frozen alternation, and FIFO replacement from the reserve seeds for pilot and formal sessions |

## 5. Evidence labels in the code

| Label | Produced by | Meaning |
|---|---|---|
| `live-mininet` (execution mode) | `runner` with `MininetBackend` | A trial that ran on Mininet. Its unmarked capture collects as `measured` |
| `offline-dry-run` (execution mode) | `runner` with `OfflineMockBackend`, and test fixtures | Mock or fixture output. Never measured |
| `measured` (capture kind) | `measurement_collection` | Only for unmarked captures of a `live-mininet` run |
| `synthetic` (capture kind) | `measurement_collection` | Any run directory carrying `capture/FIXTURE` |
| `simulated` (`evidence_kind`) | `integration`, `mock_experiment`, studies | Fluid or queue model output |
| `synthetic-offline` | `amendment_analysis` | Statistics computed on synthetic inputs |
| `SIMULATED` / `RECORDED` | M4B and M4C reports | Table column labels separating model output from recorded values |

The project-wide rule (submission contract) is that *measured*,
*simulated* and *synthetic* are never mixed in one table or figure. See the
[evidence index](evidence-index.md).

## 6. Visualization

`visualization/render.py` renders the five M2C figures (topology, goodput,
loss, RTT, bottleneck utilisation) from `summary.json` files.
`visualization/m3_figures.py` adds the three M3 figures (policy comparison,
route-change timeline, decision flowchart). `visualization/comparative.py`
renders the seven M3.3 conventional-versus-reactive figures, `captions.md`
and `comparison_data.json` from whole run directories. Every figure
footer states whether the input is measured or synthetic, the trial count
and the seeds.

## 7. Schemas and frozen data

- `schemas/`: JSON Schemas (draft 2020-12) for workload, manifest, summary,
  decision log and instrumentation capture v1–v3. The standard-library
  validators mirror them. `jsonschema` is used only by one optional test.
- `protocol/m4c/`: the balanced diamond topology, the frozen predictions and
  the reserve-seed companion. These files are byte-frozen; their
  fingerprints are in [reproducibility](reproducibility.md#4-verify-the-frozen-predictions).
- `tests/fixtures/`: synthetic capture fixtures (`m5e_capture`,
  `m6a1_capture`, each carrying `capture/FIXTURE`) and a fake `os_ken`
  package for controller-startup tests.
