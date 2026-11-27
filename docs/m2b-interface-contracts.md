# MapleLeaf M2B Shared Interface Contracts

This document defines the shared architecture, module ownership, data contracts,
and CLI entry points for Milestone M2B (Emulated routing baseline on Ubuntu
24.04.5 LTS).

## Verified Target Environment (Operator Ubuntu PC)

- OS: Ubuntu 24.04.5 LTS (`amd64`)
- Kernel: `7.0.0-44-generic` (with `openvswitch`, `sch_htb`, `sch_netem`, `veth`)
- Memory: 15 GiB RAM (12 GiB available)
- APT candidates:
  - `mininet` `2.3.0-1.1`
  - `openvswitch-switch` / `openvswitch-common` `3.3.9-0ubuntu0.24.04.1`
  - `iperf3` `3.16-1build2`
- Virtualenv: `.venv` created with `python3 -m venv --system-site-packages .venv`
  so system `mininet` and venv-installed `os-ken` are both importable without
  mutating system Python packages.

## Isolation and Safety Guarantees

- All experimental traffic stays strictly inside Mininet host namespaces and
  Open vSwitch bridges (`s1`–`s4`).
- The operator's physical network interfaces and host routing table are never
  modified or attached to OVS bridges.
- The OpenFlow 1.3 controller binds only to loopback (`127.0.0.1:6653`).
- Offline tests (`PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v`)
  require only the Python standard library and run on ZimaOS T3 without root,
  Mininet, OVS, or OS-Ken. Live emulation tests require Ubuntu + root and are
  explicitly separated from offline tests.

## Disjoint File Ownership

| Owner | Files |
| --- | --- |
| Manager (contracts + integration) | `mapleleaf/emulation_contracts.py`, `docs/m2b-interface-contracts.md`, `mapleleaf/__init__.py`, `tests/test_m2b_integration.py`, `README.md`, `ROADMAP.md` |
| Worker 1 — Claude Code Opus | `mapleleaf/mininet_adapter.py`, `mapleleaf/controller.py`, `tests/test_mininet_adapter.py`, `tests/test_controller.py` |
| Worker 2 — OpenCode GLM 5.3 | `mapleleaf/metrics.py`, `mapleleaf/runner.py`, `schemas/summary-v1.schema.json`, `tests/test_metrics.py`, `tests/test_runner.py` |
| Worker 3 — Antigravity Argon | `scripts/setup_ubuntu.sh`, `scripts/verify_ubuntu_env.py`, `requirements-emulation.txt`, `docs/ubuntu-install.md`, `docs/ubuntu-m2b-runbook.md`, `tests/test_verify_env.py` |

## Shared Python Contracts (`mapleleaf/emulation_contracts.py`)

1. **`build_route_plan(topology, *, policy_id=POLICY_ID_BASELINE, policy_version=POLICY_VERSION_BASELINE) -> RoutePlan`**
   (implemented in `mapleleaf/mininet_adapter.py`):
   - Assigns deterministic Mininet-only host IPs (`10.10.0.1/24`, `10.10.0.2/24`, ...)
     and MACs (`00:00:00:00:00:01`, `00:00:00:00:00:02`, ...) sorted by host ID.
   - Assigns deterministic integer DPIDs (`1, 2, 3, ...`) sorted by switch ID.
   - Assigns deterministic OpenFlow port numbers (`1, 2, ...`) per switch in
     lexical order of adjacent node IDs, with interface names `<switch>-eth<port>`.
   - Computes forward and reverse routes for every ordered pair of distinct hosts
     using `mapleleaf.routing.shortest_path`. Raises `ValueError` if any host pair
     is unreachable.
   - Compiles exact-match `SwitchFlowRule` entries (no flooding on the diamond loop)
     for every hop along every host-pair route.
2. **Controller IPC (`mapleleaf/controller.py`):**
   - Pure-Python rule planner/validator testable without `os-ken`.
   - Thin `BaselineOpenFlow13Controller` (`OSKenApp`) subclass loaded by
     `python3 scripts/osken_launcher.py --ofp-listen-host 127.0.0.1 --ofp-tcp-listen-port 6653 mapleleaf.controller`
     (the in-repo launcher drives the supported `AppManager.run_apps` API;
     a legacy `osken-manager` binary is preferred when present).
   - Reads `RoutePlan` JSON from `MAPLELEAF_CONTROLLER_PLAN`.
   - Appends `ControllerEvent` JSONL lines (`switch_connected`, `flow_mod_install`,
     etc.) to `MAPLELEAF_CONTROLLER_EVENTS`.
   - Writes a readiness JSON marker to `MAPLELEAF_CONTROLLER_READY` once listening.
3. **Backend (`MininetBackend` in `mapleleaf/mininet_adapter.py`):**
   - Implements `EmulationBackend` protocol from `mapleleaf/emulation_contracts.py`.
   - Uses `OVSKernelSwitch(protocols="OpenFlow13", failMode="secure")`,
     `TCLink(bw=capacity_bps/1_000_000, delay=f"{delay_ms}ms", use_htb=True)`,
     and `autoStaticArp=True`.
   - Launches and stops the controller subprocess cleanly via the
     in-repo OS-Ken compatibility launcher (`scripts/osken_launcher.py`),
     preferring a legacy `osken-manager` binary when one exists.
   - `stop()` is idempotent, runs cleanly after success or failure, removes all
     created OVS bridges and Mininet links, and returns a `TeardownReport`.
   - `smoke_test(...)` builds a minimal 1-switch / 2-host OpenFlow 1.3 topology,
     verifies controller rule installation and end-to-end ping, tears down, and
     returns `SmokeTestResult`.
4. **Runner & Metrics (`mapleleaf/runner.py`, `mapleleaf/metrics.py`):**
   - `mapleleaf/runner.py` imports `MininetBackend` lazily only in `--mode live`
     so offline dry-run and mock-backend tests run on ZimaOS without Mininet.
   - Produces deterministic per-run output directory:
     - `workload.json`
     - `route_plan.json`
     - `raw/` (`iperf3` JSON per flow/phase, `ping.log`, `link_counters.jsonl`,
       `controller_events.jsonl`)
     - `summary.json` (conforms to `schemas/summary-v1.schema.json`, schema
       `mapleleaf.summary-v1`)
     - `manifest.json` (conforms to `schemas/experiment-manifest-v1.schema.json`)

## Canonical CLI Entry Points

```sh
# Offline test suite (ZimaOS T3 or Ubuntu, no root or Mininet required)
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

# Ubuntu environment verification (read-only)
python3 scripts/verify_ubuntu_env.py
python3 scripts/verify_ubuntu_env.py --json

# Ubuntu OpenFlow 1.3 smoke test (live emulation, requires root)
sudo -E .venv/bin/python3 -m mapleleaf.runner --mode live --smoke-test --output-dir artifacts/smoke

# Ubuntu M2B baseline trial (live emulation, requires root)
sudo -E .venv/bin/python3 -m mapleleaf.runner \
  --mode live \
  --topology scenarios/diamond-v1.json \
  --seed 42 \
  --experiment-id m2b-conventional-baseline \
  --run-id m2b-run-001 \
  --trial-index 1 \
  --output-dir artifacts/m2b-run-001

# Compare two completed trials for reproducibility & variability
.venv/bin/python3 -m mapleleaf.runner \
  --compare artifacts/m2b-run-001/summary.json artifacts/m2b-run-002/summary.json
```
