# MapleLeaf (future name AdaptiveFlow)

MapleLeaf is a research project for comparing conventional shortest-path routing, reactive congestion-aware routing, and lightweight predictive routing in software-defined networks. The comparison will use repeatable workloads and measure delivery, latency, link utilization, and routing overhead.

## Development and emulation

| Environment | Purpose | Proposed stack |
| --- | --- | --- |
| Current ZimaOS project container | Develop and test routing policies, workload generation, and result analysis | Python 3.11 and the standard library for M2A |
| Isolated Linux VM | Run traffic through an emulated network and collect switch and flow measurements | Debian 12 as the starting image, Mininet, Open vSwitch with OpenFlow 1.3, OS-Ken, `iproute2`, `ping`, and `iperf3` |

Keep routing decisions in plain Python. Define a shared input for topology, time-stamped link observations, and workload settings. Use an OS-Ken adapter to translate switch telemetry into policy inputs and decisions into OpenFlow rules. This lets unit tests replay observations without emulation privileges and lets each policy run through the same controller and measurement path in the VM.

Pin the VM image, kernel, and system package versions and commit a Python dependency lockfile. Run experiments from a versioned topology and workload definition. Record the Git commit, configuration, workload seed, and tool versions alongside raw measurements and derived metrics. Repeat emulation trials to account for timing and scheduling variation.

## M2A offline baseline

The M2A offline baseline runs with the Python 3.11 standard library and requires no privileged networking or emulation dependencies.

| Component | Path | Purpose |
| --- | --- | --- |
| Topology model | [mapleleaf/topology.py](mapleleaf/topology.py) | Validates and loads port-free undirected JSON topologies (`load_topology`, `parse_topology`, `schema_version = 1`). |
| Diamond scenario | [scenarios/diamond-v1.json](scenarios/diamond-v1.json) | Versioned baseline topology (`topology_id = "diamond-v1"`). |
| Shortest-path policy | [mapleleaf/routing.py](mapleleaf/routing.py) | Deterministic minimum-hop routing with full-path lexical tie-break (`shortest_path`), ignoring capacity and delay. |
| Workload generator | [mapleleaf/workload.py](mapleleaf/workload.py) | Seeded, SHA-256-derived UDP schedules (`generate_workload`, `mapleleaf.workload-v1`) with uncongested (`10–30 s`) and congested (`40–60 s`) phases. |
| Experiment manifest | [mapleleaf/manifest.py](mapleleaf/manifest.py) | Offline run manifest builder, validator, and SHA-256 fingerprinting helpers (`build_manifest`, `mapleleaf.experiment-manifest-v1`). |
| JSON Schemas | [schemas/workload-v1.schema.json](schemas/workload-v1.schema.json), [schemas/experiment-manifest-v1.schema.json](schemas/experiment-manifest-v1.schema.json) | Draft 2020-12 schemas mirrored by the standard-library validators. |

### `diamond-v1` topology parameters

`scenarios/diamond-v1.json` defines two hosts (`h1`, `h2`) and four switches (`s1`–`s4`). Because the JSON schema rejects extra fields and comments, link rates and fixed whole-millisecond delays are documented here:

| Link | Capacity (bit/s) | Delay (ms) | Notes |
| --- | --- | --- | --- |
| `h1`–`s1`, `s4`–`h2` | `100,000,000` | `1` | Host access links |
| `s1`–`s2`, `s1`–`s3`, `s3`–`s4` | `100,000,000` | `5` | Uncongested switch links |
| `s2`–`s4` | `10,000,000` | `5` | Bottleneck link on the baseline route |

Under `shortest_path(topology, "h1", "h2")`, both four-hop switch branches (`s2` and `s3`) tie on hop count; full-path lexical ordering deterministically selects `("h1", "s1", "s2", "s4", "h2")`, traversing the `10,000,000` bit/s `s2`–`s4` bottleneck. The default `diamond-baseline-udp-v1` workload runs four `h1 -> h2` UDP flows (`f1`–`f4`, destination ports `5001`–`5004`, `1024`-byte payloads) totaling `4–8` Mbit/s in the uncongested phase and `12–16` Mbit/s in the congested phase for every supported seed (`0` to `2^63 - 1`).

## Run the offline tests

From the repository root, run the standard-library suite with Python 3.11.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

## Mininet integration

The future M2B runner and OS-Ken controller adapter will consume the offline M2A models through these interfaces:

| Interface | M2A entry point | Adapter responsibility |
| --- | --- | --- |
| Topology | `mapleleaf.topology.load_topology(path)` | Create Mininet hosts (`kind == "host"`) and OpenFlow 1.3 switches (`kind == "switch"`) using each node's `id`. Map each undirected `Link(a, b, capacity_bps, delay_ms)` to two interfaces, convert `capacity_bps` to decimal Mbit/s (`capacity_bps / 1_000_000`) and `delay_ms` to `<delay_ms>ms` for `TCLink`, and maintain an interface-to-OpenFlow-port map per switch (ports are intentionally absent from the topology model). |
| Routing | `mapleleaf.routing.shortest_path(topology, src, dst)` | Translate consecutive node IDs in each returned path tuple into switch ingress/egress OpenFlow port rules. Compute reverse paths (`dst -> src`) independently for bidirectional traffic. Treat `None` (unreachable) or `UnknownNodeError` as a route installation failure. |
| Workload | `mapleleaf.workload.generate_workload(seed)` / `read_workload(path)` | Resolve each flow's `src` and `dst` to Mininet hosts and schedule per-phase `iperf3` UDP clients (`iperf3 -u -c <dst_ip> -p <dst_port> -b <offered_rate_bps> -l <packet_size_bytes> -t <duration_s>`) against per-flow servers on `dst` using a monotonic clock from `time_origin = "run-start"`. Record observed start/stop times and keep offered load separate from measured delivery. |
| Manifest | `mapleleaf.manifest.build_manifest(...)` / `write_manifest(path, doc)` | Supply the full checked-out `git_commit`, `git_dirty`, `topology_path`, `workload_path`, runtime `tools` versions (such as `mininet`, `ovs`, `os_ken`, `iperf3`, merged over the auto-recorded `python` version), `config_paths`, and output `artifact_paths`. Preserve the realized workload file alongside raw measurements and derived summaries. |

## Milestones

M1 covers the environment audit and baseline design. M2A defines the offline routing baseline. M2B proposes verifying that baseline in an emulated network. See the [milestone roadmap](ROADMAP.md) for the audit, prerequisites, and acceptance criteria.
