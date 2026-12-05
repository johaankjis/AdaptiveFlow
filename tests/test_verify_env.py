"""Standard-library offline unit tests for Worker 3 Ubuntu M2B setup & verification.

Runs cleanly on ZimaOS T3 without Mininet, Open vSwitch, OS-Ken, or root
privileges. Covers:
- scripts/verify_ubuntu_env.py with mocked probes (all-pass Ubuntu 24.04.5 LTS
  scenario, missing-tools/ZimaOS scenario, leftover bridge/veth teardown hygiene
  detection, and --json / human CLI output).
- scripts/setup_ubuntu.sh syntax (`bash -n`), `--help`, and `--dry-run`.
- requirements-emulation.txt pinned os-ken and offline-tests documentation.
- docs/ubuntu-install.md and docs/ubuntu-m2b-runbook.md trailing-whitespace,
  canonical command presence, and local relative Markdown link resolution.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
from typing import Sequence
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFY_SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_ubuntu_env.py"
SETUP_SCRIPT_PATH = REPO_ROOT / "scripts" / "setup_ubuntu.sh"
REQUIREMENTS_PATH = REPO_ROOT / "requirements-emulation.txt"
INSTALL_DOC_PATH = REPO_ROOT / "docs" / "ubuntu-install.md"
RUNBOOK_DOC_PATH = REPO_ROOT / "docs" / "ubuntu-m2b-runbook.md"


def _load_verify_module():
    spec = importlib.util.spec_from_file_location("verify_ubuntu_env", VERIFY_SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {VERIFY_SCRIPT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


verify_mod = _load_verify_module()

UBUNTU_2404_OS_RELEASE = """\
PRETTY_NAME="Ubuntu 24.04.5 LTS"
NAME="Ubuntu"
VERSION_ID="24.04"
VERSION="24.04.5 LTS (Noble Numbat)"
ID=ubuntu
ID_LIKE=debian
"""

ZIMAOS_DEBIAN_OS_RELEASE = """\
PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"
NAME="Debian GNU/Linux"
VERSION_ID="12"
ID=debian
"""

UBUNTU_MEMINFO_15GIB = """\
MemTotal:       15728640 kB
MemFree:         8388608 kB
MemAvailable:   12582912 kB
"""


def make_ubuntu_2404_probes(
    *,
    leftover_bridges: Sequence[str] = (),
    net_interfaces: Sequence[str] = ("lo", "enp3s0"),
    missing_binaries: frozenset[str] = frozenset(),
    missing_modules: frozenset[str] = frozenset(),
    ovs_active: bool = True,
):
    """Build deterministic mocked EnvProbes representing the target Ubuntu 24.04.5 LTS PC."""
    venv_dir = REPO_ROOT / ".venv"

    binary_paths = {
        "python3": "/usr/bin/python3",
        "mn": "/usr/bin/mn",
        "ovs-vsctl": "/usr/bin/ovs-vsctl",
        "ovs-vswitchd": "/usr/sbin/ovs-vswitchd",
        "iperf3": "/usr/bin/iperf3",
        "ip": "/usr/sbin/ip",
        "ping": "/usr/bin/ping",
        "systemctl": "/usr/bin/systemctl",
    }

    version_outputs = {
        "/usr/bin/python3": "Python 3.12.3",
        str(venv_dir / "bin" / "python3"): "Python 3.12.3",
        "/usr/bin/mn": "2.3.0",
        "/usr/bin/ovs-vsctl": "ovs-vsctl (Open vSwitch) 3.3.9",
        "/usr/sbin/ovs-vswitchd": "ovs-vswitchd (Open vSwitch) 3.3.9",
        "/usr/bin/iperf3": "iperf 3.16 (cJSON 1.7.15)",
        "/usr/sbin/ip": "ip utility, iproute2-6.8.0",
        "/usr/bin/ping": "ping from iputils 20240117",
    }

    def read_text(path: Path) -> str | None:
        if path == Path("/etc/os-release"):
            return UBUNTU_2404_OS_RELEASE
        if path == Path("/proc/meminfo"):
            return UBUNTU_MEMINFO_15GIB
        if path == Path("/proc/modules"):
            loaded = [
                f"{m} 16384 0 - Live 0x0000000000000000"
                for m in ("openvswitch", "sch_htb", "sch_netem", "veth")
                if m not in missing_modules
            ]
            return "\n".join(loaded)
        return None

    def path_exists(path: Path) -> bool:
        if path == venv_dir / "bin" / "python3":
            return True
        if path == REPO_ROOT / "scripts" / "osken_launcher.py":
            return True
        if path in {Path("/var/run/openvswitch/db.sock"), Path("/run/openvswitch/db.sock")}:
            return ovs_active
        if path.parent == Path("/sys/module"):
            mod_name = path.name
            return mod_name in {"openvswitch", "sch_htb", "sch_netem", "veth"} and mod_name not in missing_modules
        return False

    def which(name: str) -> str | None:
        if name in missing_binaries:
            return None
        return binary_paths.get(name)

    def run_command(cmd: Sequence[str]):
        if not cmd:
            return verify_mod.CommandProbeResult(1, "", "empty command")
        exe = cmd[0]
        args = tuple(cmd[1:])

        if exe == "modinfo" and len(args) == 1:
            mod = args[0]
            if mod in missing_modules:
                return verify_mod.CommandProbeResult(1, "", f"modinfo: ERROR: Module {mod} not found.")
            return verify_mod.CommandProbeResult(0, f"filename: /lib/modules/7.0.0-44-generic/{mod}.ko", "")

        if exe == "/usr/bin/systemctl" and args == ("is-active", "openvswitch-switch"):
            if ovs_active:
                return verify_mod.CommandProbeResult(0, "active", "")
            return verify_mod.CommandProbeResult(3, "inactive", "")

        if exe == "/usr/bin/ovs-vsctl" and args == ("--no-wait", "show"):
            if ovs_active:
                return verify_mod.CommandProbeResult(0, "a1b2c3d4-0000-0000-0000-000000000000\n    ovs_version: \"3.3.9\"", "")
            return verify_mod.CommandProbeResult(1, "", "ovs-vsctl: unix:/var/run/openvswitch/db.sock: database connection failed")

        if exe == "/usr/bin/ovs-vsctl" and args == ("--no-wait", "list-br"):
            return verify_mod.CommandProbeResult(0, "\n".join(leftover_bridges), "")

        if exe == str(venv_dir / "bin" / "python3") and len(args) == 2 and args[0] == "-c":
            if "mininet" in args[1]:
                return verify_mod.CommandProbeResult(0, "2.3.0", "")
            if "os_ken" in args[1]:
                return verify_mod.CommandProbeResult(0, "5.0.0", "")

        if (
            exe == str(venv_dir / "bin" / "python3")
            and args == (str(REPO_ROOT / "scripts" / "osken_launcher.py"), "--check")
        ):
            return verify_mod.CommandProbeResult(
                0, "os-ken 5.0.0 (AppManager.run_apps available)", ""
            )

        if exe in version_outputs:
            return verify_mod.CommandProbeResult(0, version_outputs[exe], "")

        return verify_mod.CommandProbeResult(127, "", f"unhandled command: {cmd}")

    return verify_mod.EnvProbes(
        read_text=read_text,
        path_exists=path_exists,
        which=which,
        run_command=run_command,
        uname_release=lambda: "7.0.0-44-generic",
        uname_machine=lambda: "x86_64",
        active_python=lambda: "/usr/bin/python3",
        can_import_active=lambda mod_name: mod_name == "mininet",
        list_net_interfaces=lambda: list(net_interfaces),
    )


def make_zimaos_probes():
    """Build deterministic mocked EnvProbes representing the ZimaOS T3 container."""

    def read_text(path: Path) -> str | None:
        if path == Path("/etc/os-release"):
            return ZIMAOS_DEBIAN_OS_RELEASE
        if path == Path("/proc/meminfo"):
            return UBUNTU_MEMINFO_15GIB
        if path == Path("/proc/modules"):
            return ""
        return None

    def path_exists(_path: Path) -> bool:
        return False

    def which(name: str) -> str | None:
        if name == "python3":
            return "/usr/bin/python3"
        return None

    def run_command(cmd: Sequence[str]):
        if cmd and cmd[0] == "/usr/bin/python3":
            return verify_mod.CommandProbeResult(0, "Python 3.11.2", "")
        return verify_mod.CommandProbeResult(127, "", "not found")

    return verify_mod.EnvProbes(
        read_text=read_text,
        path_exists=path_exists,
        which=which,
        run_command=run_command,
        uname_release=lambda: "6.18.9",
        uname_machine=lambda: "x86_64",
        active_python=lambda: "/usr/bin/python3",
        can_import_active=lambda _mod: False,
        list_net_interfaces=lambda: ["lo", "eth0"],
    )


class TestVerifyUbuntuEnv(unittest.TestCase):
    """Unit tests for scripts/verify_ubuntu_env.py using mocked read-only probes."""

    def test_all_pass_ubuntu_2404_scenario(self) -> None:
        probes = make_ubuntu_2404_probes()
        report = verify_mod.evaluate_environment(probes=probes, repo_root=REPO_ROOT)

        self.assertTrue(report.ready_for_live_emulation)
        self.assertTrue(report.offline_tests_supported)
        self.assertEqual(report.os_info["id"], "ubuntu")
        self.assertEqual(report.os_info["version_id"], "24.04")
        self.assertEqual(report.kernel_info["kernel_release"], "7.0.0-44-generic")
        self.assertEqual(report.kernel_info["missing_modules"], [])
        self.assertEqual(report.memory_info["total_gib"], 15.0)
        self.assertEqual(report.memory_info["available_gib"], 12.0)

        for check in report.checks:
            self.assertTrue(check.passed, f"Expected check {check.name} to pass: {check.detail}")

        for binary_name, _ in verify_mod.REQUIRED_BINARIES:
            self.assertTrue(report.binaries[binary_name]["found"], f"{binary_name} should be found")

        self.assertTrue(report.python_imports["mininet"]["importable"])
        self.assertTrue(report.python_imports["os_ken"]["importable"])
        self.assertTrue(report.teardown_hygiene["clean"])

    def test_all_pass_cli_json_and_exit_zero(self) -> None:
        probes = make_ubuntu_2404_probes()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_mod.main(["--json", "--repo-root", str(REPO_ROOT)], probes=probes)

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ready_for_live_emulation"])
        self.assertTrue(payload["offline_tests_supported"])
        self.assertEqual(payload["os_info"]["pretty_name"], "Ubuntu 24.04.5 LTS")
        self.assertEqual(payload["kernel_info"]["kernel_release"], "7.0.0-44-generic")
        self.assertIn("Strictly read-only probe", payload["physical_isolation_note"])

    def test_zimaos_missing_tools_scenario_exits_one(self) -> None:
        probes = make_zimaos_probes()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_mod.main(["--json", "--repo-root", str(REPO_ROOT)], probes=probes)

        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ready_for_live_emulation"])
        self.assertTrue(payload["offline_tests_supported"])

        checks_by_name = {c["name"]: c for c in payload["checks"]}
        self.assertFalse(checks_by_name["os_release"]["passed"])
        self.assertFalse(checks_by_name["kernel_modules"]["passed"])
        self.assertTrue(checks_by_name["memory"]["passed"])
        self.assertFalse(checks_by_name["binaries"]["passed"])
        self.assertFalse(checks_by_name["python_imports"]["passed"])
        self.assertFalse(checks_by_name["ovs_service"]["passed"])
        self.assertTrue(checks_by_name["teardown_hygiene"]["passed"])

    def test_human_table_output_contains_status_and_notes(self) -> None:
        probes = make_zimaos_probes()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_mod.main(["--repo-root", str(REPO_ROOT)], probes=probes)

        self.assertEqual(rc, 1)
        output = buf.getvalue()
        self.assertIn("MapleLeaf M2B — Read-Only Ubuntu Emulation Environment Verification", output)
        self.assertIn("NOT READY FOR LIVE EMULATION", output)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v", output)
        self.assertIn("zero physical network interfaces", output)

    def test_leftover_bridge_and_veth_hygiene_detection(self) -> None:
        probes = make_ubuntu_2404_probes(
            leftover_bridges=("s1", "s3"),
            net_interfaces=("lo", "enp3s0", "s1", "s1-eth1", "s2-eth2"),
        )
        report = verify_mod.evaluate_environment(probes=probes, repo_root=REPO_ROOT)

        self.assertFalse(report.ready_for_live_emulation)
        self.assertFalse(report.teardown_hygiene["clean"])
        self.assertEqual(report.teardown_hygiene["leftover_bridges"], ["s1", "s3"])
        self.assertEqual(
            report.teardown_hygiene["leftover_interfaces"],
            ["s1", "s1-eth1", "s2-eth2"],
        )


class TestSetupScriptAndDocs(unittest.TestCase):
    """Tests for scripts/setup_ubuntu.sh, requirements-emulation.txt, and M2B Ubuntu docs."""

    def test_setup_ubuntu_sh_syntax_and_dry_run(self) -> None:
        self.assertTrue(SETUP_SCRIPT_PATH.is_file(), "scripts/setup_ubuntu.sh must exist")

        syntax_res = subprocess.run(
            ["bash", "-n", str(SETUP_SCRIPT_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            syntax_res.returncode,
            0,
            f"bash -n scripts/setup_ubuntu.sh failed: {syntax_res.stderr}",
        )

        help_res = subprocess.run(
            ["bash", str(SETUP_SCRIPT_PATH), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("--dry-run", help_res.stdout)

        dry_res = subprocess.run(
            ["bash", str(SETUP_SCRIPT_PATH), "--dry-run"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry_res.returncode, 0, f"--dry-run failed: {dry_res.stderr}")
        self.assertIn("--system-site-packages", dry_res.stdout)
        self.assertIn("apt-get install -y mininet openvswitch-switch", dry_res.stdout)

    def test_requirements_emulation_txt_pinned_and_documented(self) -> None:
        self.assertTrue(REQUIREMENTS_PATH.is_file())
        content = REQUIREMENTS_PATH.read_text(encoding="utf-8")
        self.assertIn("os-ken==5.0.0", content)
        self.assertIn("standard library", content)
        self.assertIn("ZERO packages", content)

    def test_markdown_docs_no_trailing_whitespace_and_valid_local_links(self) -> None:
        link_pattern = re.compile(r"\[[^\]]+\]\(([^)]+)\)")

        for doc_path in (INSTALL_DOC_PATH, RUNBOOK_DOC_PATH):
            self.assertTrue(doc_path.is_file(), f"Missing documentation file: {doc_path}")
            content = doc_path.read_text(encoding="utf-8")
            for idx, line in enumerate(content.splitlines(), start=1):
                self.assertEqual(
                    line,
                    line.rstrip(" \t"),
                    f"Trailing whitespace on {doc_path.name}:{idx}",
                )

            for match in link_pattern.finditer(content):
                raw_target = match.group(1).strip()
                if raw_target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                rel_path = raw_target.split("#", 1)[0]
                if not rel_path:
                    continue
                resolved = (doc_path.parent / rel_path).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative link '{raw_target}' in {doc_path.name} -> {resolved}",
                )

    def test_runbook_contains_canonical_cli_commands_and_pending_notice(self) -> None:
        content = RUNBOOK_DOC_PATH.read_text(encoding="utf-8")
        self.assertIn("PENDING", content)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v", content)
        self.assertIn("python3 scripts/verify_ubuntu_env.py", content)
        self.assertIn("python3 scripts/verify_ubuntu_env.py --json", content)
        self.assertIn(
            "sudo -E .venv/bin/python3 -m mapleleaf.runner --mode live --smoke-test --output-dir artifacts/smoke",
            content,
        )
        self.assertIn("--run-id m2b-run-001", content)
        self.assertIn("--run-id m2b-run-002", content)
        self.assertIn(
            "--compare artifacts/m2b-run-001/summary.json artifacts/m2b-run-002/summary.json",
            content,
        )




UBUNTU_2604_OS_RELEASE = """\
PRETTY_NAME="Ubuntu 26.04.1 LTS"
NAME="Ubuntu"
VERSION_ID="26.04"
VERSION="26.04.1 LTS"
ID=ubuntu
ID_LIKE=debian
"""


def _with_os_release(probes, text, machine=None):
    """The Ubuntu probes with a different /etc/os-release (and architecture)."""
    import dataclasses

    original = probes.read_text

    def read_text(path):
        if path == Path("/etc/os-release"):
            return text
        return original(path)

    changes = {"read_text": read_text}
    if machine is not None:
        changes["uname_machine"] = lambda: machine
    return dataclasses.replace(probes, **changes)


def _os_release_text(version_id, pretty, os_id="ubuntu"):
    return (f'PRETTY_NAME="{pretty}"\nNAME="Ubuntu"\nVERSION_ID="{version_id}"\n'
            f"ID={os_id}\n")


class SupportedUbuntuReleaseTest(unittest.TestCase):
    """os_release accepts exactly the supported LTS releases (M6A.2 host upgrade)."""

    def _check(self, probes):
        item, info = verify_mod.check_os_and_arch(probes)
        return item, info

    def test_ubuntu_2604_1_lts_passes(self):
        item, info = self._check(_with_os_release(make_ubuntu_2404_probes(),
                                                  UBUNTU_2604_OS_RELEASE))
        self.assertTrue(item.passed, item.detail)
        self.assertEqual(info["version_id"], "26.04")
        self.assertEqual(info["pretty_name"], "Ubuntu 26.04.1 LTS")

    def test_ubuntu_2404_still_passes(self):
        item, _ = self._check(make_ubuntu_2404_probes())
        self.assertTrue(item.passed, item.detail)

    def test_point_release_version_ids_are_accepted(self):
        for version_id in ("24.04.5", "26.04.1"):
            with self.subTest(version_id=version_id):
                item, _ = self._check(_with_os_release(
                    make_ubuntu_2404_probes(), _os_release_text(version_id, "Ubuntu")))
                self.assertTrue(item.passed, item.detail)

    def test_other_releases_and_systems_fail(self):
        cases = [("22.04", "ubuntu"), ("25.10", "ubuntu"), ("26.10", "ubuntu"),
                 ("24.041", "ubuntu"), ("2604", "ubuntu"), ("", "ubuntu"),
                 ("26.04", "debian"), ("12", "debian")]
        for version_id, os_id in cases:
            with self.subTest(version_id=version_id, os_id=os_id):
                item, _ = self._check(_with_os_release(
                    make_ubuntu_2404_probes(),
                    _os_release_text(version_id, "x", os_id=os_id)))
                self.assertFalse(item.passed, item.detail)
                self.assertIn("supported: Ubuntu 24.04 or 26.04 LTS", item.detail)

    def test_ubuntu_2604_on_arm64_fails(self):
        item, _ = self._check(_with_os_release(make_ubuntu_2404_probes(),
                                               UBUNTU_2604_OS_RELEASE, machine="aarch64"))
        self.assertFalse(item.passed)

    def test_full_verifier_is_ready_on_ubuntu_2604(self):
        probes = _with_os_release(make_ubuntu_2404_probes(), UBUNTU_2604_OS_RELEASE)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_mod.main(["--json", "--repo-root", str(REPO_ROOT)], probes=probes)
        payload = json.loads(buf.getvalue())
        checks = {c["name"]: c for c in payload["checks"]}
        self.assertTrue(checks["os_release"]["passed"], checks["os_release"])
        self.assertEqual(rc, 0, [c for c in payload["checks"] if not c["passed"]])
        self.assertTrue(payload["ready_for_live_emulation"])


if __name__ == "__main__":
    unittest.main()
