# Milestone roadmap

## M1 — Environment and baseline readiness

The initial checkout at `/home/node/projects/mapleleaf` was clean on `main`, with zero commits ahead of or behind the locally cached `origin/main` ref. Both pointed to `b1153291fad5b7435017e82603e113f53f4c3edf` (`Initial commit`). The baseline tracked only `README.md`. The M1 deliverables are local documentation changes.

### Environment audit

| Area | Observed in the project container |
| --- | --- |
| OS and identity | Debian 12 userspace, Linux `6.18.9` on x86-64, Docker (`docker-init` and `/.dockerenv`), user `node` (UID 1000). These observations describe the container and its running kernel. Hypervisor availability on the ZimaOS host remains unverified. |
| Python | `python3` 3.11.2, the `venv` module, and `uv` 0.13.7 are present. `pip`, `ensurepip`, and `pytest` are absent. Python source development is ready. Dependency setup and project tests remain to be established. |
| Emulation | Mininet, Open vSwitch tools, `ip`, `tc`, `ping`, and `iperf3` are absent. No OVS daemon or runtime directory was visible. |
| Controller | OS-Ken, Ryu, and Faucet were absent from the active Python environment and executable path. |
| Privileges and kernel | `CAP_NET_ADMIN` and `CAP_SYS_ADMIN` are outside the capability bounding set. `NoNewPrivs` is enabled and a seccomp filter is active. `/proc/config.gz` confirms built-in network namespaces and veth support, with the OVS kernel datapath, HTB, and netem disabled. |

The proposed Mininet and Open vSwitch experiments require a separate runtime. Use an isolated Linux VM, on an approved machine with a hypervisor. A VM can provide its own kernel with the required datapath and traffic-control support. The current container is suitable for unprivileged policy development and analysis.

## M2A — Offline routing baseline

Define a versioned diamond topology and a static shortest-hop policy with a deterministic tie-break. Verify equal-hop paths and unreachable destinations with Python tests. Generate seeded traffic schedules with offered load below and above the selected route's bottleneck and define a versioned experiment manifest. Document the handoff from those offline models to a future Mininet runner.

## M2B — Emulated routing baseline (pending live validation on Ubuntu 24.04.5 LTS)

Development and offline verification stay on the ZimaOS T3 container; live Mininet emulation runs natively on the operator's Ubuntu 24.04.5 LTS PC (`amd64`, kernel `7.0.0-44-generic`, 15 GiB RAM / 12 GiB available, with `openvswitch`, `sch_htb`, `sch_netem`, and `veth` modules verified available). No VM is provisioned, and physical host network interfaces are never modified.

1. From the target Ubuntu 24.04.5 LTS PC, an operator can follow [docs/ubuntu-install.md](docs/ubuntu-install.md) and [scripts/setup_ubuntu.sh](scripts/setup_ubuntu.sh) to recreate the stack, verify readiness with [scripts/verify_ubuntu_env.py](scripts/verify_ubuntu_env.py), and run a smoke test confirming OS-Ken programs an OpenFlow 1.3 switch and passes traffic through the installed rules.
2. The emulation uses the M2A topology and policy to verify that installed rules and observed traffic follow the expected path.
3. The M2A workload delivers traffic end to end in the uncongested phase. In the congested phase, measured traffic confirms the configured bottleneck. The baseline retains its static route throughout.
4. Two clean runs from the same commit and scenario produce the same expected route and traffic schedule. Each run writes a manifest, raw measurements, and a machine-readable summary of per-flow goodput and loss, probe RTT, link utilization, and controller rule changes. Document the measurement intervals and the observed variability between runs.
5. The runner tears down the topology after success and failure. The second run starts without leftover Mininet interfaces or Open vSwitch bridges from the first.

### Operator live validation checklist for M2B

- Transfer `m2b-emulation-baseline` to the Ubuntu 24.04.5 LTS PC and run [scripts/setup_ubuntu.sh](scripts/setup_ubuntu.sh) (installing `mininet` `2.3.0-1.1`, `openvswitch-switch` `3.3.9-0ubuntu0.24.04.1`, `iperf3` `3.16-1build2`, and `.venv` with `os-ken==5.0.0`).
- Verify readiness with `python3 scripts/verify_ubuntu_env.py --json`.
- Execute the OpenFlow 1.3 smoke test, two repeated `diamond-v1` baseline trials (`seed=42`), variability comparison, and teardown hygiene check per [docs/ubuntu-m2b-runbook.md](docs/ubuntu-m2b-runbook.md).

## M2C — Baseline visualization

Publication-quality figures from the recorded M2B trial summaries (`m2b-run-001`, `m2b-run-002`, `seed=42`): annotated diamond topology diagram, goodput comparison, packet-loss comparison, mean/P95 RTT comparison, and bottleneck utilization comparison, exported as PDF, SVG, and high-resolution PNG. Generation runs on the Ubuntu host from summary JSON only (see [docs/figure-generation.md](docs/figure-generation.md)); measured data is never fabricated, synthetic fixtures are labeled as such, and no statistical significance is claimed from two trials.

## M3 — Reactive congestion-aware routing

Implement a reactive routing policy that reroutes in response to *observed* link utilization (no forecasting — predictive work is reserved for M4). Thresholds: switch away from the active route when its max link utilization exceeds `high_threshold` (default 0.8); switch back only when utilization falls below `low_threshold` (default 0.5) and at least `min_dwell_s` (default 2 s) has passed since the last change. The conventional shortest-path policy remains the control group.

## Later milestones

| Milestone | Scope |
| --- | --- |
| M3 — Reactive routing | Add a policy that reroutes in response to measured congestion. Define thresholds, hysteresis, and reaction delay. Run the M2 scenarios and retain the baseline measurements for comparison. |
| M4 — AdaptiveFlow | Implement and evaluate the offline policy and r1 revision. Complete [M4C recorded model validation](docs/m4c-recorded-validation.md) before the prospective experiment. |
| M5A — Offline integration | Replay both registered AdaptiveFlow arms against supplied observations and historical demand. Document [measurement readiness and live prerequisites](docs/m5a-adaptiveflow-integration.md). |
| M5B — Live emulation readiness and measurement validation | Test mocked policy compatibility and audit the evidence collected by existing Mininet runs. Document the capture and protocol gaps before live validation. |
| M5C — Instrumentation readiness | Flag historical manifest discrepancies, validate synthetic captures, and document the [remaining live-validation requirements](docs/m5c-instrumentation-readiness.md). |
| M5D — Final implementation and experimental readiness | Verify future manifest identity, mocked arm execution, and synthetic analysis. Review the [operator checklist](docs/m5d-final-readiness.md) before moving to separately authorized validation. |
| M5E — Live integration and protocol finalisation | Amendment 1, cooldown and reserve-seed companion approved and frozen; AdaptiveFlow execution engine, four-arm trial entry point and measurement collector delivered offline. See the [status and operator checks](docs/m5e-operator-validation.md). |
| M5F — Final implementation and experimental acceptance | Verify four-arm execution, capture readiness and numerical reproducibility offline. See the [Ubuntu validation commands and remaining operator gates](docs/m5f-operator-validation.md). |
| M6A.1 — Emulation integration and instrumentation | AdaptiveFlow arms in the controller and runner, live capture wiring, block and session runners. Verified offline only. See the [status and Ubuntu runbook](docs/m6a1-operator-runbook.md). |
| M6A.2 — Operator validation (proposed) | Non-pilot live validation against the [acceptance criteria](docs/m6a1-operator-runbook.md#5-m6a2-operator-validation-acceptance-criteria), after separate authorisation. |
| M6A — Pilot readiness (proposed) | Approve and complete the live AdaptiveFlow connection, then execute the [operator acceptance checks](docs/m5f-operator-validation.md#operator-gates-for-m6a) before seeking separate authorization for the pilot. |
