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

---

# M3.2 Addendum — Reactive Trial Gate Sequence

> **Status:** live validation of the reactive policy is **PENDING**. Attempts
> 001–005 did not produce a verified reactive trial. Keep every earlier
> `artifacts/m3.2-run-00N/` directory exactly as it is; each new attempt uses
> a new run id and a new output directory.

The reactive trial has three gates. Each gate proves something different, and
a later gate is never implied by an earlier one:

| Gate | Command | Root | Proves | Does **not** prove |
|---|---|---|---|---|
| R1 offline suite | `unittest discover` | no | Repository logic, against stub/fake `os_ken` | Anything about the installed OS-Ken |
| R2 **startup verification** | `scripts/verify_controller_startup.py` | no | The installed OS-Ken application starts from the exact input document for both policies and announces readiness | Reactive execution: no switch connects, no telemetry, no decision, no rule swap |
| R3 **reactive execution verification** | `mapleleaf.runner --mode live --policy reactive` | yes | Telemetry-driven route change with rule swaps on real OVS (`execution_verified: true`) | — |

## Step R0: Check Out the Approved Commit

```sh
cd ~/mapleleaf
git fetch origin
git checkout <approved-sha>
git status --porcelain        # must print nothing
git rev-parse HEAD            # must equal <approved-sha>
```

## Step R1: Offline Test Suite

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```

**Expected result:** `OK` (some tests are skipped where optional
visualization packages are absent).

## Step R2: Controller Startup Verification (no sudo, about 10 seconds)

[scripts/verify_controller_startup.py](../scripts/verify_controller_startup.py)
launches the real `mapleleaf.controller` OS-Ken application the same way the
live backend does (same launcher, command line, environment contract and
input-document writer), on `127.0.0.1` and a free TCP port, once per policy.
It does not use Mininet, Open vSwitch, root, or traffic. Run it with the
virtualenv Python, **without** `sudo`:

```sh
.venv/bin/python3 scripts/verify_controller_startup.py \
  --output-dir artifacts/m3.2-startup-check-001
echo "exit=$?"
```

The output directory must not already contain files (the script exits `2`
rather than overwrite anything); use `-002`, `-003`, … for repeat runs.

**Expected result:**
- `exit=0`.
- `artifacts/m3.2-startup-check-001/startup_check.json` contains
  `"scope": "startup-only"` and `"startup_verified": true`.
- For `conventional`: `reactive_loop.status` is `not-applicable`.
- For `reactive`: `reactive_loop.status` is `halted-missing-telemetry`.

> **M6A.1 note.** From M6A.1 the controller's policy loop starts only after
> every planned switch connects, and teardown stops the controller before
> Mininet. On an M6A.1 checkout, the reactive result here is therefore
> `no-error-observed`: no switch connects, so the loop never polls. That is
> expected, not a leftover emulation. Likewise, the teardown check below
> finds zero teardown errors instead of exactly one.

**How to read the reactive result.** With no emulated switches on the machine
the reactive poll loop stops at its first counter read and logs one
`reactive_loop_error` event beginning with `missing telemetry`. That is the
expected outcome of this step. It shows that startup reached the poll loop;
it is **not** a successful reactive execution. The report says so in every
run: `"reactive_execution_verified": false` at the top level and for each
policy. Only Step R3 can verify reactive execution.

**Stop and do not run Step R3 if:**
- `exit=1` — read `failures` and `controller_log_tail` in the JSON output;
- `reactive_loop.status` is `failed` (any `reactive_loop_error` other than
  missing telemetry);
- `reactive_loop.status` is `no-error-observed` — the plan's switch interfaces
  already exist, which means an earlier emulation was not torn down. Run
  Step 6 (teardown hygiene) first.

Each `artifacts/m3.2-startup-check-001/<policy>/` directory keeps
`controller_route_plan.json` (the exact document the controller read),
`controller_events.jsonl`, `controller_ready.json` and `controller.log`.

## Step R3: Reactive Trial (reactive execution verification)

```sh
sudo -E .venv/bin/python3 -m mapleleaf.runner --mode live --policy reactive \
  --topology scenarios/diamond-v1.json --seed 42 \
  --experiment-id m3.2-reactive --run-id m3.2-run-006 --trial-index 1 \
  --output-dir artifacts/m3.2-run-006
echo "exit=$?"
```

**Expected result:**
- `exit=0`.
- `artifacts/m3.2-run-006/summary.json`:
  `policy_execution.execution_verified` is `true` and
  `policy_execution.route_change_count` is at least `1`.
- `artifacts/m3.2-run-006/raw/decision_log.jsonl` contains at least one
  `"action": "switch-route"` record.
- `artifacts/m3.2-run-006/raw/controller_events.jsonl` contains
  `flow_mod_remove` and `flow_mod_install` events carrying a `route`; **no
  `reactive_loop_error` before the end of the workload**; and exactly **one**
  `reactive_loop_error` beginning with `missing telemetry` **after the
  workload has finished** — the expected teardown telemetry exception
  ([docs/m3.3-comparative-figures.md](m3.3-comparative-figures.md#the-teardown-telemetry-exception)).

Quick checks:

```sh
python3 -c "import json; s=json.load(open('artifacts/m3.2-run-006/summary.json')); print(s['policy_execution'])"
grep -c '"switch-route"' artifacts/m3.2-run-006/raw/decision_log.jsonl
python3 - <<'EOF'
import json
t0 = None
with open('artifacts/m3.2-run-006/raw/ping.log') as fh:
    for line in fh:
        if line.startswith('['):
            t0 = float(line.split(']', 1)[0][1:])
            break
duration = json.load(open('artifacts/m3.2-run-006/workload.json'))['trial_duration_s']
with open('artifacts/m3.2-run-006/raw/controller_events.jsonl') as fh:
    errors = [json.loads(l) for l in fh if l.strip()]
errors = [e for e in errors if e['event_type'] == 'reactive_loop_error']
before = [e for e in errors if e['timestamp_s'] - t0 < duration]
after = [e for e in errors if e['timestamp_s'] - t0 >= duration]
assert not before, before                    # none before the workload ends
assert len(after) == 1, after                # exactly one teardown error
assert after[0]['detail']['error'].startswith('missing telemetry'), after
print('teardown telemetry exception OK:', after[0]['detail']['error'])
EOF
```

If the trial fails, keep the whole output directory and use `m3.2-run-007`
for the next attempt.

## Step R4: Teardown Hygiene

Repeat Step 6 (`sudo ovs-vsctl show`, `ip -br link`,
`python3 scripts/verify_ubuntu_env.py`).

## Step R5: Artifacts to Return

- [ ] `artifacts/m3.2-startup-check-001/` (whole directory)
- [ ] `artifacts/m3.2-run-006/manifest.json`, `summary.json`, `workload.json`, `route_plan.json`
- [ ] `artifacts/m3.2-run-006/raw/controller_route_plan.json` — the **exact
      controller input document**. `route_plan.json` one level up is the bare
      plan; in reactive mode the controller reads the wrapped document in
      `raw/`, which also carries the precompiled candidate-route rules. It is
      written before the controller is launched, so it is present even when
      startup fails, and it is listed in `manifest.json`.
- [ ] `artifacts/m3.2-run-006/raw/` remaining files (`controller_events.jsonl`,
      `controller_ready.json`, `controller.log`, `decision_log.jsonl`,
      `link_counters.jsonl`, `ping.log`, `iperf3` JSON files)
- [ ] All earlier `artifacts/m3.2-run-00N/` directories, unmodified

## Step R6: Generate the M3.3 Comparative Figures

After Step R3 succeeds (and with the two M2B conventional trials present),
render the conventional-vs-reactive comparative figures with the
visualization virtualenv (environment setup:
[docs/figure-generation.md](figure-generation.md); full procedure,
pre-checks and a reading guide for the seven figures:
[docs/m3.3-comparative-figures.md](m3.3-comparative-figures.md)):

```sh
.venv/bin/pip install -r requirements-visualization.txt

.venv/bin/python3 scripts/generate_comparative_figures.py \
  --conventional artifacts/m2b-run-001 --conventional artifacts/m2b-run-002 \
  --reactive artifacts/m3.2-run-006 --reactive artifacts/m3.2-run-007 \
  --output-dir artifacts/figures-m3.3 \
  --formats pdf,svg,png
echo "exit=$?"
```

**Expected result:**
- `exit=0`; the command prints a JSON object with `output_dir`, `files`,
  `synthetic`, `issues`, `notes`.
- `artifacts/figures-m3.3/` receives the seven figures (`cmp-goodput`,
  `cmp-packet-loss`, `cmp-rtt`, `cmp-bottleneck-utilization`,
  `cmp-route-timeline`, `cmp-rule-overhead`,
  `cmp-combined-four-panel`) each as `.pdf`, `.svg` and `.png` (>= 300 dpi),
  plus `captions.md` and `comparison_data.json`.
- `issues` is empty. The one `missing telemetry` teardown error after the
  workload end (Step R3) is *expected* and appears in `notes`, not `issues`.
- The input run directories are never modified.

Return `artifacts/figures-m3.3/` (the whole directory) together with the
other artifacts.
