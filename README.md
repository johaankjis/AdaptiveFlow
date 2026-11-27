# MapleLeaf (future name AdaptiveFlow)

MapleLeaf is a research project for comparing conventional shortest-path routing, reactive congestion-aware routing, and lightweight predictive routing in software-defined networks. The comparison will use repeatable workloads and measure delivery, latency, link utilization, and routing overhead.

## Development and emulation

| Environment | Purpose | Proposed stack |
| --- | --- | --- |
| Current ZimaOS project container | Develop and test routing policies, workload generation, and result analysis | Python 3.11, `uv`, and `pytest` |
| Isolated Linux VM | Run traffic through an emulated network and collect switch and flow measurements | Debian 12 as the starting image, Mininet, Open vSwitch with OpenFlow 1.3, OS-Ken, `iproute2`, `ping`, and `iperf3` |

Keep routing decisions in plain Python. Define a shared input for topology, time-stamped link observations, and workload settings. Use an OS-Ken adapter to translate switch telemetry into policy inputs and decisions into OpenFlow rules. This lets unit tests replay observations without emulation privileges and lets each policy run through the same controller and measurement path in the VM.

Pin the VM image, kernel, and system package versions and commit a Python dependency lockfile. Run experiments from a versioned topology and workload definition. Record the Git commit, configuration, workload seed, and tool versions alongside raw measurements and derived metrics. Repeat emulation trials to account for timing and scheduling variation.

## Milestones

M1 covers the environment audit and baseline design. M2 is proposed and awaits approval. See the [milestone roadmap](ROADMAP.md) for the audit, prerequisites, and acceptance criteria.
