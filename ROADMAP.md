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

## M2B — Emulated routing baseline (proposed)

1. From a fresh approved VM, a second operator can follow the checked-in setup and run instructions to recreate the stack. A smoke test confirms the controller can program an OpenFlow 1.3 switch and send traffic through the installed rules.
2. The emulation uses the M2A topology and policy to verify that installed rules and observed traffic follow the expected path.
3. The M2A workload delivers traffic end to end in the uncongested phase. In the congested phase, measured traffic confirms the configured bottleneck. The baseline retains its static route throughout.
4. Two clean runs from the same commit and scenario produce the same expected route and traffic schedule. Each run writes a manifest, raw measurements, and a machine-readable summary of per-flow goodput and loss, probe RTT, link utilization, and controller rule changes. Document the measurement intervals and the observed variability between runs.
5. The runner tears down the topology after success and failure. The second run starts without leftover Mininet interfaces or Open vSwitch bridges from the first.

### Prerequisites for M2B

- Approve emulation and identify an isolated VM runtime. Confirm the availability of a hypervisor and access to administer the guest.
- Select a reproducible guest image and kernel with network namespaces, veth, the Open vSwitch datapath, HTB, and netem. Install the guest tools and verify the specified OpenFlow 1.3 session with OS-Ken.
- Establish and lock the Python dependencies. Record the exact guest image, kernel, and package versions once the stack is verified together.

## Later milestones

| Milestone | Scope |
| --- | --- |
| M3 — Reactive routing | Add a policy that reroutes in response to measured congestion. Define thresholds, hysteresis, and reaction delay. Run the M2 scenarios and retain the baseline measurements for comparison. |
| M4 — Predictive routing | Add a lightweight short-horizon forecast, starting with an exponentially weighted moving average. Evaluate whether anticipation improves congestion outcomes and quantify the cost of additional route changes. |
| M5 — Comparative evaluation | Run all three policies with matched workload seeds and configurations across multiple loads and trials. Publish scenarios, raw measurements, and analysis that reports variability and routing overhead. |
