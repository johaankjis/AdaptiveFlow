# MapleLeaf (future name AdaptiveFlow)

MapleLeaf is a research project for comparing conventional shortest-path routing, reactive congestion-aware routing, and lightweight predictive routing in software-defined networks. The comparison will use repeatable workloads and measure delivery, latency, link utilization, and routing overhead.

## Development and emulation

| Environment | Purpose | Stack |
| --- | --- | --- |
| ZimaOS T3 project container | Develop and run offline unit/integration tests for routing policies, workloads, metrics, and manifests | Python 3.11+ standard library (zero privileged or external dependencies) |
| Operator Ubuntu 24.04.5 LTS PC (native) | Run isolated Mininet emulation trials and collect switch, link, and flow measurements | Ubuntu 24.04.5 LTS (`amd64`), kernel `7.0.0-44-generic` (`openvswitch`, `sch_htb`, `sch_netem`, `veth`), Mininet `2.3.0-1.1`, Open vSwitch `3.3.9-0ubuntu0.24.04.1` (OpenFlow 1.3), `iperf3` `3.16-1build2`, `iproute2`, `ping`, and `os-ken==5.0.0` in `.venv` |

Keep routing decisions in plain Python. Define a shared input for topology, time-stamped link observations, and workload settings. Use an OS-Ken adapter to translate switch telemetry into policy inputs and decisions into OpenFlow 1.3 rules. This lets offline unit tests replay observations without emulation privileges and lets each policy run through the same controller and measurement path on Ubuntu.

Run experiments from a versioned topology and workload definition. Record the Git commit, configuration fingerprints, workload seed, and exact runtime tool versions alongside raw measurements and derived metrics. Repeat emulation trials to quantify timing and scheduling variability. All experimental traffic stays strictly inside Mininet host namespaces and temporary OVS bridges (`s1`–`s4`); physical host network interfaces are never modified.

## M2A offline baseline

The M2A offline baseline runs with the Python 3.11+ standard library and requires no privileged networking or emulation dependencies.

| Component | Path | Purpose |
| --- | --- | --- |
| Topology model | [mapleleaf/topology.py](mapleleaf/topology.py) | Validates and loads port-free undirected JSON topologies (`load_topology`, `parse_topology`, `schema_version = 1`). |
| Diamond scenario | [scenarios/diamond-v1.json](scenarios/diamond-v1.json) | Versioned baseline topology (`topology_id = "diamond-v1"`). |
| Shortest-path policy | [mapleleaf/routing.py](mapleleaf/routing.py) | Deterministic minimum-hop routing with full-path lexical tie-break (`shortest_path`), ignoring capacity and delay. |
| Workload generator | [mapleleaf/workload.py](mapleleaf/workload.py) | Seeded, SHA-256-derived UDP schedules (`generate_workload`, `mapleleaf.workload-v1`) with uncongested (`10–30 s`) and congested (`40–60 s`) phases. |
| Experiment manifest | [mapleleaf/manifest.py](mapleleaf/manifest.py) | Offline run manifest builder, validator, and SHA-256 fingerprinting helpers (`build_manifest`, `mapleleaf.experiment-manifest-v1`). |
| JSON Schemas | [schemas/workload-v1.schema.json](schemas/workload-v1.schema.json), [schemas/experiment-manifest-v1.schema.json](schemas/experiment-manifest-v1.schema.json), [schemas/summary-v1.schema.json](schemas/summary-v1.schema.json) | Draft 2020-12 schemas mirrored by the standard-library validators. |

### `diamond-v1` topology parameters

`scenarios/diamond-v1.json` defines two hosts (`h1`, `h2`) and four switches (`s1`–`s4`). Because the JSON schema rejects extra fields and comments, link rates and fixed whole-millisecond delays are documented here:

| Link | Capacity (bit/s) | Delay (ms) | Notes |
| --- | --- | --- | --- |
| `h1`–`s1`, `s4`–`h2` | `100,000,000` | `1` | Host access links |
| `s1`–`s2`, `s1`–`s3`, `s3`–`s4` | `100,000,000` | `5` | Uncongested switch links |
| `s2`–`s4` | `10,000,000` | `5` | Bottleneck link on the baseline route |

Under `shortest_path(topology, "h1", "h2")`, both four-hop switch branches (`s2` and `s3`) tie on hop count; full-path lexical ordering deterministically selects `("h1", "s1", "s2", "s4", "h2")`, traversing the `10,000,000` bit/s `s2`–`s4` bottleneck. The default `diamond-baseline-udp-v1` workload runs four `h1 -> h2` UDP flows (`f1`–`f4`, destination ports `5001`–`5004`, `1024`-byte payloads) totaling `4–8` Mbit/s in the uncongested phase and `12–16` Mbit/s in the congested phase for every supported seed (`0` to `2^63 - 1`).

## M2B emulation baseline (Ubuntu 24.04.5 LTS)

> **Live validation status:** M2B code, offline tests, setup scripts, and runbooks are integrated on `m2b-emulation-baseline`. Live emulation verification is **pending operator execution on the Ubuntu 24.04.5 LTS PC**.

| Component | Path | Purpose |
| --- | --- | --- |
| Shared contracts | [mapleleaf/emulation_contracts.py](mapleleaf/emulation_contracts.py), [docs/m2b-interface-contracts.md](docs/m2b-interface-contracts.md) | Pure-Python dataclasses, JSON formats, and `EmulationBackend` protocol shared across M2B modules. |
| Mininet adapter | [mapleleaf/mininet_adapter.py](mapleleaf/mininet_adapter.py) | Deterministic `build_route_plan`, isolated `MininetBackend` (`OVSKernelSwitch` OpenFlow 1.3 secure mode, `TCLink` HTB+netem, `autoStaticArp`), hygiene-checked teardown, and 1-switch smoke test. |
| OpenFlow 1.3 controller | [mapleleaf/controller.py](mapleleaf/controller.py) | Pure-Python `BaselineRuleEngine` + guarded `BaselineOpenFlow13Controller` (`OSKenApp`) with non-flooding priority-0 drop and JSONL event logging. |
| Metrics & summaries | [mapleleaf/metrics.py](mapleleaf/metrics.py), [schemas/summary-v1.schema.json](schemas/summary-v1.schema.json) | Parses `iperf3 -J`, `ping -D`, sysfs link counters, and controller events into validated `mapleleaf.summary-v1` reports and multi-run variability comparisons. |
| Experiment runner | [mapleleaf/runner.py](mapleleaf/runner.py) | Schedules phases against a monotonic clock, guarantees teardown via `try ... finally`, probes tool/Git provenance, writes `summary.json` and `manifest.json`, and provides the canonical CLI. |
| Ubuntu setup & docs | [scripts/setup_ubuntu.sh](scripts/setup_ubuntu.sh), [scripts/verify_ubuntu_env.py](scripts/verify_ubuntu_env.py), [requirements-emulation.txt](requirements-emulation.txt), [docs/ubuntu-install.md](docs/ubuntu-install.md), [docs/ubuntu-m2b-runbook.md](docs/ubuntu-m2b-runbook.md) | Reproducible Ubuntu 24.04.5 provisioning, strictly read-only environment verification, transfer instructions, and live execution runbook. |

## M2C baseline visualization

Publication-quality figures from recorded trial summaries (never from the live network runtime): annotated diamond topology diagram, per-phase goodput, loss, mean/P95 RTT, and bottleneck utilization comparisons, exported as PDF, SVG, and high-resolution PNG.

| Component | Path | Purpose |
| --- | --- | --- |
| Visualization package | [visualization/](visualization/) | Loads and validates `mapleleaf.summary-v1` inputs, builds pure-Python view models, and renders the five M2C figures with a consistent style (matplotlib/networkx are imported lazily). |
| Figure generator CLI | [scripts/generate_figures.py](scripts/generate_figures.py) | `--summary` (repeatable) inputs, `--topology`, `--output-dir`, `--formats pdf,svg,png`. |
| Figure generation guide | [docs/figure-generation.md](docs/figure-generation.md) | Ubuntu commands, input validation rules, reproducibility and limitations. |
| Visualization dependencies | [requirements-visualization.txt](requirements-visualization.txt) | matplotlib + networkx, installed on the Ubuntu host only. |
| Visualization tests | [tests/test_visualization.py](tests/test_visualization.py) | Input-validation and rendering tests; rendering tests skip where matplotlib is unavailable. |

## M3 reactive routing

| Component | Path | Purpose |
| --- | --- | --- |
| Reactive policy | [mapleleaf/reactive.py](mapleleaf/reactive.py) | Deterministic congestion-aware path selection with hysteresis and minimum dwell (`ReactiveRoutingPolicy`, `candidate_routes`); standard library only. |
| Decision log | [mapleleaf/decision_log.py](mapleleaf/decision_log.py), [schemas/decision-log-v1.schema.json](schemas/decision-log-v1.schema.json) | `mapleleaf.decision-log-v1` validation, summarization (route-change counts, decision latency), and conventional-vs-reactive comparison rows. |
| Runner integration | [mapleleaf/runner.py](mapleleaf/runner.py) `--policy conventional\|reactive` | Selects the routing policy; reactive trials record `raw/decision_log.jsonl` and label summaries with the reactive policy id. |
| M3 figures | [visualization/m3_figures.py](visualization/m3_figures.py) | Policy comparison, route-change timeline, and decision-flowchart figures (pdf/svg/png). |

## Offline tests vs. live emulation tests

- **Offline tests (ZimaOS T3 or Ubuntu, no root or Mininet required):**
  Runs all pure-Python unit and integration tests using stdlib `unittest` and mocked backends (`execution_mode = "offline-dry-run"`). Never modifies networking and never claims live emulation verification.

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
  ```

- **Live emulation execution (Ubuntu 24.04.5 LTS PC only, requires `sudo` and `.venv`):**
  Follow [docs/ubuntu-install.md](docs/ubuntu-install.md) to transfer the branch and run [scripts/setup_ubuntu.sh](scripts/setup_ubuntu.sh), verify with `python3 scripts/verify_ubuntu_env.py`, and follow [docs/ubuntu-m2b-runbook.md](docs/ubuntu-m2b-runbook.md) to run the OpenFlow 1.3 smoke test and repeated `diamond-v1` baseline trials (`execution_mode = "live-mininet"`).

## Mininet integration

The M2B runner and OS-Ken controller adapter consume the offline M2A models through these interfaces:

| Interface | M2A entry point | Adapter responsibility |
| --- | --- | --- |
| Topology | `mapleleaf.topology.load_topology(path)` | Create Mininet hosts (`kind == "host"`) and OpenFlow 1.3 switches (`kind == "switch"`) using each node's `id`. Map each undirected `Link(a, b, capacity_bps, delay_ms)` to two interfaces, convert `capacity_bps` to decimal Mbit/s (`capacity_bps / 1_000_000`) and `delay_ms` to `<delay_ms>ms` for `TCLink`, and maintain an interface-to-OpenFlow-port map per switch (ports are intentionally absent from the topology model). |
| Routing | `mapleleaf.routing.shortest_path(topology, src, dst)` | Translate consecutive node IDs in each returned path tuple into switch ingress/egress OpenFlow port rules. Compute reverse paths (`dst -> src`) independently for bidirectional traffic. Treat `None` (unreachable) or `UnknownNodeError` as a route installation failure. |
| Workload | `mapleleaf.workload.generate_workload(seed)` / `read_workload(path)` | Resolve each flow's `src` and `dst` to Mininet hosts and schedule per-phase `iperf3` UDP clients (`iperf3 -u -c <dst_ip> -p <dst_port> -b <offered_rate_bps> -l <packet_size_bytes> -t <duration_s> -J`) against per-flow servers on `dst` using a monotonic clock from `time_origin = "run-start"`. Record observed start/stop times and keep offered load separate from measured delivery. |
| Manifest | `mapleleaf.manifest.build_manifest(...)` / `write_manifest(path, doc)` | Supply the full checked-out `git_commit`, `git_dirty`, `topology_path`, `workload_path`, runtime `tools` versions (such as `mininet`, `openvswitch`, `os_ken`, `iperf3`, `iproute2`, `kernel`, `os`, merged over the auto-recorded `python` version), `config_paths`, and output `artifact_paths`. Preserve the realized workload file alongside raw measurements and derived summaries. |

## Milestones

M4 develops the offline AdaptiveFlow policy and evaluates its loss, delay
and routing-stability tradeoffs. The [M4C model report](docs/m4c-model-refinement.md)
describes the assumptions and negative findings. The [Ubuntu validation
handoff](docs/m4c-recorded-validation.md) runs `scripts/run_m4c.py` against
existing Mininet recordings.

M5A adds an [offline replay command and policy adapter](docs/m5a-adaptiveflow-integration.md)
for AdaptiveFlow r1 and its no-forecast variant. Replay outputs remain
simulated when the input comes from a live recording.

M5B adds a [read-only measurement audit and operator prerequisites](docs/m5b-measurement-readiness.md)
for existing Mininet recordings and prospective pilot preparation.

M5C adds [historical provenance validation and a synthetic capture contract](docs/m5c-instrumentation-readiness.md)
for checking instrumentation before operator-led validation.

M5D adds [offline framework verification and the operator checklist](docs/m5d-final-readiness.md)
for final experimental preparation.

M5E records the approved protocol amendment, freezes the reserve-seed
prediction companion and adds the AdaptiveFlow execution engine and
measurement collector; see [M5E status and operator checks](docs/m5e-operator-validation.md).

M5F verifies the four-arm framework and capture contract offline. The
[M5F operator checklist](docs/m5f-operator-validation.md) gives Ubuntu
acceptance commands and the remaining live integration and measurement gates.

M6A.1 connects both AdaptiveFlow arms to the emulation controller and runner. It adds the live instrumentation the approved amendment requires (clock anchor, exact `tc` JSON queue samples, per-port telemetry, receiver reports, environment and controller CPU records), and block and session runners with the 30 s cooldown and purpose gating. Everything is verified offline; nothing has been measured yet. See the [M6A.1 status and Ubuntu runbook](docs/m6a1-operator-runbook.md).

M1 covers the environment audit and baseline design. M2A defines the approved offline routing baseline. M2B implements the isolated Ubuntu 24.04.5 LTS Mininet + OpenFlow 1.3 baseline and awaits live validation on the operator's Ubuntu PC. M2C generates publication-quality figures from the recorded M2B trial summaries. M3 adds a reactive congestion-aware routing policy with decision logging and comparison figures. See the [milestone roadmap](ROADMAP.md) for the audit, prerequisites, and acceptance criteria.
