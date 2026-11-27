# MapleLeaf M2B — Ubuntu 24.04.5 LTS Operator Runbook

> **Live Validation Status:** Live emulation validation is **PENDING operator
> execution on the Ubuntu 24.04.5 LTS experimental PC**. Do not claim live
> verification until all steps in this runbook have been executed on the target
> Ubuntu host and the required artifacts have been returned and inspected.

This runbook defines the step-by-step procedure for executing Milestone M2B
(emulated conventional shortest-path routing baseline) on the provisioned Ubuntu
24.04.5 LTS PC using the canonical CLI commands from
[docs/m2b-interface-contracts.md](m2b-interface-contracts.md).

Before starting, ensure you have completed the transfer and provisioning steps
in [docs/ubuntu-install.md](ubuntu-install.md) and that `git status` reports a
clean checkout (`git_dirty: false`).

## Safety & Physical Interface Isolation Rules

- All experimental traffic stays strictly inside Mininet host namespaces (`h1`,
  `h2` on `10.10.0.0/24`) and temporary Open vSwitch bridges (`s1`–`s4`).
- The OpenFlow 1.3 controller (launched via `scripts/osken_launcher.py`, the
  in-repo replacement for the removed `osken-manager` CLI) binds only to
  loopback (`127.0.0.1:6653`).
- Physical network interfaces (`eth0`, `enp*`, `wlan*`), `/etc/netplan`, and
  the host kernel routing table are **never** modified.

---

## Step 1: Run the Offline Test Suite First

Run the standard-library unit and integration test suite without root privileges
to confirm the repository checkout is intact:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

**Expected result:** All offline tests pass (`OK`) with zero errors or failures.

---

## Step 2: Run Read-Only Environment Verification

Run [scripts/verify_ubuntu_env.py](../scripts/verify_ubuntu_env.py) in both
human-readable table mode and machine-readable JSON mode:

```sh
python3 scripts/verify_ubuntu_env.py
python3 scripts/verify_ubuntu_env.py --json
```

Optionally save the JSON verification report alongside your artifacts:

```sh
mkdir -p artifacts
python3 scripts/verify_ubuntu_env.py --json > artifacts/env_verification.json
```

**Expected result:**
- Exit code `0`.
- `"ready_for_live_emulation": true`.
- Ubuntu 24.04.5 LTS (`amd64`), kernel `7.0.0-44-generic` (or target 24.04
  kernel with `openvswitch`, `sch_htb`, `sch_netem`, `veth`), all required
  binaries (`python3`, `mn`, `ovs-vsctl`, `ovs-vswitchd`, `iperf3`, `ip`,
  `ping`), Python modules (`mininet`, `os_ken`), the OS-Ken controller
  launcher self-check (`controller_launcher`), active
  `openvswitch-switch` service, and clean teardown hygiene (`s1`–`s4` absent).

---

## Step 3: Run the OpenFlow 1.3 Smoke Test

Verify that `MininetBackend` can launch the OS-Ken controller (via the
in-repo `scripts/osken_launcher.py` compatibility launcher) on `127.0.0.1:6653`,
connect an OpenFlow 1.3 OVS switch, install static forwarding rules, pass
end-to-end ICMP ping traffic, and cleanly tear down:

```sh
sudo -E .venv/bin/python3 -m mapleleaf.runner --mode live --smoke-test --output-dir artifacts/smoke
```

**Expected result:**
- Exit code `0`.
- `artifacts/smoke/smoke_result.json` (and/or smoke summary output) records
  `"passed": true`, `"ping_loss_pct": 0.0`, `"rules_installed" > 0`, and
  `"teardown_clean": true`.

---

## Step 4: Run Trial 1 and Trial 2 of the M2B Conventional Baseline

Run two independent back-to-back live emulation trials on
[scenarios/diamond-v1.json](../scenarios/diamond-v1.json) with deterministic
workload `seed=42`.

### Trial 1 (`m2b-run-001`)

```sh
sudo -E .venv/bin/python3 -m mapleleaf.runner \
  --mode live \
  --topology scenarios/diamond-v1.json \
  --seed 42 \
  --experiment-id m2b-conventional-baseline \
  --run-id m2b-run-001 \
  --trial-index 1 \
  --output-dir artifacts/m2b-run-001
```

### Trial 2 (`m2b-run-002`)

```sh
sudo -E .venv/bin/python3 -m mapleleaf.runner \
  --mode live \
  --topology scenarios/diamond-v1.json \
  --seed 42 \
  --experiment-id m2b-conventional-baseline \
  --run-id m2b-run-002 \
  --trial-index 2 \
  --output-dir artifacts/m2b-run-002
```

**Expected behavior across both trials:**
1. Both runs select the deterministic shortest-hop path
   `("h1", "s1", "s2", "s4", "h2")` and generate identical `workload.json` and
   `route_plan.json` files.
2. In the **uncongested phase (`10–30 s`)**, total offered UDP load (`4–8`
   Mbit/s across `f1`–`f4`) is below the `10` Mbit/s `s2`–`s4` bottleneck link,
   yielding near-zero packet loss and low delivery disparity.
3. In the **congested phase (`40–60 s`)**, total offered UDP load (`12–16`
   Mbit/s) exceeds the `10` Mbit/s `s2`–`s4` bottleneck, saturating `s2`–`s4`
   near `10` Mbit/s while leaving the alternate `s1`–`s3`–`s4` branch unused
   (`0` data traffic), and the static baseline policy performs zero reactive
   route changes.

---

## Step 5: Run Reproducibility & Variability Comparison

Compare the two completed trial summaries using the canonical comparison command:

```sh
.venv/bin/python3 -m mapleleaf.runner \
  --compare artifacts/m2b-run-001/summary.json artifacts/m2b-run-002/summary.json
```

To save the comparison output to a file for sign-off:

```sh
.venv/bin/python3 -m mapleleaf.runner \
  --compare artifacts/m2b-run-001/summary.json artifacts/m2b-run-002/summary.json \
  > artifacts/m2b-variability-report.json
```

**Expected result:**
- Confirms identical topology, policy (`conventional-shortest-path`), route
  plan, and workload seed (`42`) across Trial 1 and Trial 2.
- Reports bounded trial-to-trial variability for per-flow goodput, packet loss,
  probe RTT, and `s2`–`s4` bottleneck link utilization.

---

## Step 6: Verify Post-Run Teardown Hygiene

After Trial 2 completes, verify that `MininetBackend.stop()` removed all
emulated switches and virtual interfaces and left physical host networking
untouched:

```sh
sudo ovs-vsctl show
ip -br link
python3 scripts/verify_ubuntu_env.py
```

**Expected result:**
- `sudo ovs-vsctl show` lists **zero** leftover `s1`, `s2`, `s3`, or `s4`
  bridges.
- `ip -br link` shows **zero** leftover `s1-eth*`, `s2-eth*`, `s3-eth*`, or
  `s4-eth*` virtual interfaces, and all physical NICs remain in their original
  state.
- `python3 scripts/verify_ubuntu_env.py` reports `teardown_hygiene: PASS`.

---

## Step 7: Artifact Checklist for Live Validation Sign-Off

Return the following files from the Ubuntu 24.04.5 LTS PC to complete M2B live
validation sign-off:

- [ ] `artifacts/env_verification.json` (output of `python3 scripts/verify_ubuntu_env.py --json`)
- [ ] `artifacts/smoke/smoke_result.json` (or smoke test directory output from Step 3)
- [ ] `artifacts/m2b-run-001/manifest.json` (conforms to [schemas/experiment-manifest-v1.schema.json](../schemas/experiment-manifest-v1.schema.json))
- [ ] `artifacts/m2b-run-001/summary.json` (conforms to `schemas/summary-v1.schema.json`)
- [ ] `artifacts/m2b-run-001/workload.json` & `artifacts/m2b-run-001/route_plan.json`
- [ ] `artifacts/m2b-run-001/raw/` (`iperf3` per-flow JSON files, `ping.log`, `link_counters.jsonl`, `controller_events.jsonl`)
- [ ] `artifacts/m2b-run-002/manifest.json`
- [ ] `artifacts/m2b-run-002/summary.json`
- [ ] `artifacts/m2b-run-002/workload.json` & `artifacts/m2b-run-002/route_plan.json`
- [ ] `artifacts/m2b-run-002/raw/` (`iperf3` per-flow JSON files, `ping.log`, `link_counters.jsonl`, `controller_events.jsonl`)
- [ ] `artifacts/m2b-variability-report.json` (output of `--compare` from Step 5)
- [ ] `.venv/emulation-versions.txt` (frozen package lock produced by [scripts/setup_ubuntu.sh](../scripts/setup_ubuntu.sh))
