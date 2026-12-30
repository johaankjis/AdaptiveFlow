# MapleLeaf M2B — Ubuntu 24.04.5 LTS Installation Guide

This guide explains how to transfer the MapleLeaf repository from the ZimaOS T3
development container to the target Ubuntu 24.04.5 LTS experimental PC without
pushing to GitHub, provision the Mininet + Open vSwitch (OpenFlow 1.3) + OS-Ken
emulation stack, and verify environment readiness.

See [docs/m2b-interface-contracts.md](m2b-interface-contracts.md) for the shared
M2B architecture and [docs/ubuntu-m2b-runbook.md](ubuntu-m2b-runbook.md) for the
step-by-step live experiment runbook.

## 1. Verified Target Ubuntu Experimental Environment

| Component | Verified Value / Version | Notes |
| --- | --- | --- |
| Operating System | Ubuntu 24.04.5 LTS (`amd64`) | `/etc/os-release` (`ID=ubuntu`, `VERSION_ID="24.04"`) |
| Linux Kernel | `7.0.0-44-generic` | Required modules: `openvswitch`, `sch_htb`, `sch_netem`, `veth` |
| System Memory | 15 GiB total (12 GiB available) | Measured from `/proc/meminfo` |
| `mininet` (APT) | `2.3.0-1.1` | Installed via `apt-get install -y mininet` |
| `openvswitch-switch` / `openvswitch-common` (APT) | `3.3.9-0ubuntu0.24.04.1` | OpenFlow 1.3 kernel switch datapath and CLI tools |
| `iperf3` (APT) | `3.16-1build2` | Per-flow UDP traffic generation and receiver JSON output |
| `iproute2` / `iputils-ping` / `python3-venv` / `git` | Ubuntu 24.04 standard APT packages | Namespace management, ICMP RTT probes, virtualenv, and Git provenance |
| Python Virtualenv (`.venv`) | `python3 -m venv --system-site-packages .venv` | Preserves APT `mininet` visibility while isolating `os-ken==5.0.0` from PEP 668 system Python |

## 2. Physical Network Interface Isolation & Safety Guarantees

MapleLeaf M2B enforces strict isolation between emulated topologies and the
operator's host networking:

1. **Zero physical NIC modifications:** Neither [scripts/setup_ubuntu.sh](../scripts/setup_ubuntu.sh)
   nor the MapleLeaf emulation runner touches physical network interfaces (such
   as `eth0`, `enp*`, `wlan*`), `/etc/netplan`, NetworkManager profiles, or the
   host kernel routing table.
2. **Namespace-confined datapath:** All experimental hosts (`h1`, `h2`) execute
   inside isolated Mininet network namespaces with private Mininet-only IPv4
   addresses (`10.10.0.1/24`, `10.10.0.2/24`) and virtual Ethernet (`veth`)
   pairs attached exclusively to temporary Open vSwitch bridges (`s1`–`s4`).
3. **Loopback-only OpenFlow controller:** The MapleLeaf compatibility launcher
   (`scripts/osken_launcher.py`, replacing the removed `osken-manager` CLI)
   binds strictly to `127.0.0.1:6653`.
4. **Read-only verifier:** [scripts/verify_ubuntu_env.py](../scripts/verify_ubuntu_env.py)
   never installs packages, never modifies network state, and never starts or
   stops system services.

## 3. Offline Tests vs. Live Emulation Tests

| Test Category | Where It Runs | Privileges & Dependencies | Canonical Command |
| --- | --- | --- | --- |
| **Offline unit & integration tests** | ZimaOS T3 container **or** Ubuntu 24.04.5 LTS PC | **No root required.** Uses only the Python 3.11+ / 3.12+ standard library and zero packages from [requirements-emulation.txt](../requirements-emulation.txt). | `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` |
| **Live Mininet + OVS + OS-Ken emulation** | Ubuntu 24.04.5 LTS PC only | **Requires `sudo` (root)** for network namespaces, OVS bridges, and `tc` HTB/netem links, plus `.venv` created by [scripts/setup_ubuntu.sh](../scripts/setup_ubuntu.sh). | `sudo -E .venv/bin/python3 -m mapleleaf.runner --mode live ...` |

## 4. Transferring the Repository from ZimaOS to Ubuntu (Without GitHub)

To keep the repository self-contained and preserve exact Git commit provenance
required by `mapleleaf.manifest` without pushing to GitHub, transfer a Git
bundle (recommended) or a full Git archive from ZimaOS to the Ubuntu PC.

### Option A: `git bundle` (Recommended — preserves full Git history and `HEAD`)

1. **On ZimaOS**, from the repository root, record the exact commit SHA and create
   a bundle file:

   ```sh
   git rev-parse HEAD
   git bundle create /tmp/mapleleaf-m2b.bundle --all
   sha256sum /tmp/mapleleaf-m2b.bundle
   ```

2. **Copy `/tmp/mapleleaf-m2b.bundle` to the Ubuntu 24.04.5 LTS PC** (for example
   via `scp`, SFTP, or local USB/LAN share):

   ```sh
   scp /tmp/mapleleaf-m2b.bundle <ubuntu-user>@<ubuntu-host>:/tmp/mapleleaf-m2b.bundle
   ```

3. **On the Ubuntu 24.04.5 LTS PC**, clone from the bundle and check out the
   target branch or commit:

   ```sh
   git bundle verify /tmp/mapleleaf-m2b.bundle
   git clone /tmp/mapleleaf-m2b.bundle ~/mapleleaf
   cd ~/mapleleaf
   git checkout <branch-or-commit-sha>
   git rev-parse HEAD
   git status
   ```

   Confirm that `git rev-parse HEAD` matches the exact 40-character SHA recorded
   on ZimaOS and that `git status` reports a clean working tree (`git_dirty: false`).

### Option B: `tar` Archive of the Repository (Including `.git`)

If you prefer a single tarball containing both the working tree and `.git`
metadata:

1. **On the development machine** (from the parent directory of the checkout):

   ```sh
   git rev-parse HEAD
   tar -czf /tmp/mapleleaf-m2b.tar.gz mapleleaf
   ```

2. **On the Ubuntu 24.04.5 LTS PC**:

   ```sh
   mkdir -p ~/projects
   tar -xzf /tmp/mapleleaf-m2b.tar.gz -C ~/projects
   cd ~/projects/mapleleaf
   git rev-parse HEAD
   git status
   ```

   Verify that `git rev-parse HEAD` matches the expected commit SHA and the
   working tree is clean.

## 5. Provisioning the Ubuntu 24.04.5 LTS Host

Once the repository is checked out on the Ubuntu 24.04.5 LTS PC:

1. **Preview the setup actions (dry-run, no changes made):**

   ```sh
   bash scripts/setup_ubuntu.sh --dry-run
   ```

2. **Run the automated setup script:**

   ```sh
   bash scripts/setup_ubuntu.sh
   ```

   This script performs the following verified steps:
   - Confirms Ubuntu 24.04 (`ID=ubuntu`, `VERSION_ID="24.04"`).
   - Verifies kernel modules `openvswitch`, `sch_htb`, `sch_netem`, and `veth`
     via `/sys/module`, `/proc/modules`, or `modinfo`.
   - Runs `sudo apt-get update` and `sudo apt-get install -y mininet openvswitch-switch openvswitch-common iperf3 iproute2 iputils-ping python3-venv git`.
   - Enables and verifies the `openvswitch-switch` systemd service.
   - Creates `.venv` using `python3 -m venv --system-site-packages .venv`.
   - Installs pinned Python dependencies from [requirements-emulation.txt](../requirements-emulation.txt)
     into `.venv` and freezes exact installed package versions to
     `.venv/emulation-versions.txt`.

## 6. Verifying the Environment (Read-Only)

After `scripts/setup_ubuntu.sh` finishes, run the read-only verifier:

```sh
python3 scripts/verify_ubuntu_env.py
python3 scripts/verify_ubuntu_env.py --json
```

Expected outcome on the provisioned Ubuntu 24.04.5 LTS PC:
- All 7 checks (`os_release`, `kernel_modules`, `memory`, `binaries`,
  `python_imports`, `ovs_service`, `teardown_hygiene`) report `PASS`.
- The command exits with status code `0` (`"ready_for_live_emulation": true` in
  `--json` mode).

Next, follow [docs/ubuntu-m2b-runbook.md](ubuntu-m2b-runbook.md) to execute the
M2B smoke test and baseline emulation trials.
