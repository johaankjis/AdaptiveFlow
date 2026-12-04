#!/usr/bin/env python3
"""Read-only environment verifier for MapleLeaf Ubuntu 24.04 / 26.04 LTS emulation.

This script uses ONLY the Python 3.11+ / 3.12+ standard library and is strictly
read-only: it never installs packages, never modifies networking or physical
interfaces, and never starts or stops services.

It can be executed on the Ubuntu 24.04.5 LTS experimental target (where it
exits 0 when all live-emulation requirements are satisfied) or on the ZimaOS T3
development container (where it exits 1 with a clear report explaining why live
emulation is unavailable while confirming offline standard-library tests can
still run).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import importlib.util
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

REQUIRED_KERNEL_MODULES: tuple[str, ...] = (
    "openvswitch",
    "sch_htb",
    "sch_netem",
    "veth",
)

REQUIRED_BINARIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("python3", ("--version",)),
    ("mn", ("--version",)),
    ("ovs-vsctl", ("--version",)),
    ("ovs-vswitchd", ("--version",)),
    ("iperf3", ("--version",)),
    ("ip", ("-V",)),
    ("ping", ("-V",)),
)

REQUIRED_PYTHON_MODULES: tuple[str, ...] = (
    "mininet",
    "os_ken",
)

MIN_TOTAL_GIB = 4.0
MIN_AVAILABLE_GIB = 2.0

LEFTOVER_BRIDGE_NAMES: frozenset[str] = frozenset({"s1", "s2", "s3", "s4"})
LEFTOVER_IFACE_PATTERN = re.compile(r"^s[1-4]-eth[0-9]+(?:@.*)?$")

PHYSICAL_ISOLATION_NOTE = (
    "Strictly read-only probe: zero physical network interfaces, /etc/netplan "
    "files, or host routing table entries were modified. Live emulation binds "
    "OpenFlow 1.3 only to 127.0.0.1:6653 and keeps all experiment traffic "
    "inside Mininet namespaces and OVS bridges s1-s4."
)

OFFLINE_TESTS_NOTE = (
    "Offline tests ('PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v') "
    "require only the Python standard library and can run even when live "
    "emulation checks fail."
)


@dataclass(frozen=True)
class CommandProbeResult:
    """Result of a read-only external command probe."""

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class CheckItem:
    """One structured verification check item."""

    name: str
    passed: bool
    detail: str
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class EnvironmentReport:
    """Complete read-only verification report for MapleLeaf M2B."""

    ready_for_live_emulation: bool
    offline_tests_supported: bool
    os_info: Mapping[str, Any]
    kernel_info: Mapping[str, Any]
    memory_info: Mapping[str, Any]
    binaries: Mapping[str, Mapping[str, Any]]
    python_imports: Mapping[str, Mapping[str, Any]]
    controller_launcher: Mapping[str, Any]
    ovs_service: Mapping[str, Any]
    teardown_hygiene: Mapping[str, Any]
    checks: tuple[CheckItem, ...]
    physical_isolation_note: str = PHYSICAL_ISOLATION_NOTE
    offline_tests_note: str = OFFLINE_TESTS_NOTE

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready_for_live_emulation": self.ready_for_live_emulation,
            "offline_tests_supported": self.offline_tests_supported,
            "os_info": dict(self.os_info),
            "kernel_info": dict(self.kernel_info),
            "memory_info": dict(self.memory_info),
            "binaries": {k: dict(v) for k, v in self.binaries.items()},
            "python_imports": {k: dict(v) for k, v in self.python_imports.items()},
            "controller_launcher": dict(self.controller_launcher),
            "ovs_service": dict(self.ovs_service),
            "teardown_hygiene": dict(self.teardown_hygiene),
            "checks": [c.to_dict() for c in self.checks],
            "physical_isolation_note": self.physical_isolation_note,
            "offline_tests_note": self.offline_tests_note,
        }


@dataclass(frozen=True)
class EnvProbes:
    """Injectable read-only probe functions for offline unit testing."""

    read_text: Callable[[Path], str | None]
    path_exists: Callable[[Path], bool]
    which: Callable[[str], str | None]
    run_command: Callable[[Sequence[str]], CommandProbeResult]
    uname_release: Callable[[], str]
    uname_machine: Callable[[], str]
    active_python: Callable[[], str]
    can_import_active: Callable[[str], bool]
    list_net_interfaces: Callable[[], Sequence[str]]


def _default_read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _default_path_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _default_run_command(cmd: Sequence[str]) -> CommandProbeResult:
    try:
        completed = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        return CommandProbeResult(
            returncode=completed.returncode,
            stdout=completed.stdout.strip(),
            stderr=completed.stderr.strip(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CommandProbeResult(returncode=127, stdout="", stderr=str(exc))


def _default_can_import_active(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _default_list_net_interfaces() -> Sequence[str]:
    sys_net = Path("/sys/class/net")
    try:
        if sys_net.is_dir():
            return sorted(entry.name for entry in sys_net.iterdir())
    except OSError:
        pass
    return ()


def build_default_probes() -> EnvProbes:
    """Return real read-only system probes."""
    return EnvProbes(
        read_text=_default_read_text,
        path_exists=_default_path_exists,
        which=shutil.which,
        run_command=_default_run_command,
        uname_release=platform.release,
        uname_machine=platform.machine,
        active_python=lambda: sys.executable or "python3",
        can_import_active=_default_can_import_active,
        list_net_interfaces=_default_list_net_interfaces,
    )


def parse_os_release(content: str | None) -> dict[str, str]:
    """Parse /etc/os-release key=value lines into a dictionary."""
    result: dict[str, str] = {}
    if not content:
        return result
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        result[key.strip()] = value
    return result


def parse_meminfo_gib(content: str | None) -> dict[str, float | None]:
    """Parse MemTotal and MemAvailable from /proc/meminfo into GiB."""
    if not content:
        return {"total_gib": None, "available_gib": None}
    values_kib: dict[str, int] = {}
    for raw_line in content.splitlines():
        if ":" not in raw_line:
            continue
        key, _, rest = raw_line.partition(":")
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            values_kib[key.strip()] = int(parts[0])
    total_kib = values_kib.get("MemTotal")
    avail_kib = values_kib.get("MemAvailable")
    kib_per_gib = 1024.0 * 1024.0
    return {
        "total_gib": round(total_kib / kib_per_gib, 2) if total_kib is not None else None,
        "available_gib": round(avail_kib / kib_per_gib, 2) if avail_kib is not None else None,
    }


def extract_first_line_version(stdout: str, stderr: str) -> str:
    """Extract a concise single-line version string from command output."""
    combined = stdout if stdout.strip() else stderr
    for line in combined.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return "unknown"


#: Ubuntu LTS releases supported for live emulation, matched exactly on
#: ``VERSION_ID`` major.minor. 24.04 is the original M2B reference host; 26.04
#: was added after the operator host was upgraded to Ubuntu 26.04.1 LTS
#: (2026-12-04). Every other release, including interim releases, fails.
SUPPORTED_UBUNTU_RELEASES: tuple[str, ...] = ("24.04", "26.04")


def _ubuntu_release(version_id: str) -> str | None:
    """``"26.04"`` for VERSION_ID ``26.04`` or ``26.04.1``; ``None`` otherwise."""
    match = re.fullmatch(r"(\d{2}\.\d{2})(?:\.\d+)?", version_id)
    return match.group(1) if match else None


def check_os_and_arch(probes: EnvProbes) -> tuple[CheckItem, dict[str, Any]]:
    raw = probes.read_text(Path("/etc/os-release"))
    parsed = parse_os_release(raw)
    os_id = parsed.get("ID", "unknown")
    version_id = parsed.get("VERSION_ID", "unknown")
    pretty_name = parsed.get("PRETTY_NAME", "unknown")
    arch = probes.uname_machine()

    release = _ubuntu_release(version_id)
    is_supported_ubuntu = os_id == "ubuntu" and release in SUPPORTED_UBUNTU_RELEASES
    is_amd64 = arch in {"x86_64", "amd64"}
    passed = is_supported_ubuntu and is_amd64

    info = {
        "id": os_id,
        "version_id": version_id,
        "pretty_name": pretty_name,
        "architecture": arch,
        "supported_ubuntu_releases": list(SUPPORTED_UBUNTU_RELEASES),
    }
    detail = f"{pretty_name} (ID={os_id}, VERSION_ID={version_id}, arch={arch})"
    if not passed:
        detail += (f"; supported: Ubuntu {' or '.join(SUPPORTED_UBUNTU_RELEASES)} LTS "
                   f"on amd64")
    return CheckItem("os_release", passed, detail, info), info


def check_kernel_and_modules(probes: EnvProbes) -> tuple[CheckItem, dict[str, Any]]:
    release = probes.uname_release()
    proc_modules = probes.read_text(Path("/proc/modules")) or ""
    loaded_set: set[str] = set()
    for line in proc_modules.splitlines():
        parts = line.split()
        if parts:
            loaded_set.add(parts[0].strip())

    module_status: dict[str, dict[str, Any]] = {}
    missing_modules: list[str] = []

    for mod in REQUIRED_KERNEL_MODULES:
        sys_mod_path = Path("/sys/module") / mod
        if probes.path_exists(sys_mod_path):
            module_status[mod] = {"available": True, "source": f"/sys/module/{mod}"}
            continue
        if mod in loaded_set:
            module_status[mod] = {"available": True, "source": "/proc/modules"}
            continue
        modinfo_res = probes.run_command(("modinfo", mod))
        if modinfo_res.returncode == 0:
            module_status[mod] = {"available": True, "source": "modinfo"}
        else:
            module_status[mod] = {
                "available": False,
                "source": "missing",
                "error": modinfo_res.stderr or modinfo_res.stdout or "not found",
            }
            missing_modules.append(mod)

    passed = len(missing_modules) == 0
    info = {
        "kernel_release": release,
        "modules": module_status,
        "missing_modules": missing_modules,
    }
    if passed:
        detail = f"Kernel {release}; all required modules available ({', '.join(REQUIRED_KERNEL_MODULES)})"
    else:
        detail = f"Kernel {release}; missing required kernel modules: {', '.join(missing_modules)}"
    return CheckItem("kernel_modules", passed, detail, info), info


def check_memory(probes: EnvProbes) -> tuple[CheckItem, dict[str, Any]]:
    mem_raw = probes.read_text(Path("/proc/meminfo"))
    mem = parse_meminfo_gib(mem_raw)
    total_gib = mem["total_gib"]
    avail_gib = mem["available_gib"]

    passed = (
        total_gib is not None
        and avail_gib is not None
        and total_gib >= MIN_TOTAL_GIB
        and avail_gib >= MIN_AVAILABLE_GIB
    )
    detail = f"Total={total_gib} GiB, Available={avail_gib} GiB"
    return CheckItem("memory", passed, detail, mem), mem


def resolve_binary(
    binary_name: str,
    venv_dir: Path,
    probes: EnvProbes,
) -> str | None:
    venv_candidate = venv_dir / "bin" / binary_name
    if probes.path_exists(venv_candidate):
        return str(venv_candidate)
    return probes.which(binary_name)


def check_binaries(
    probes: EnvProbes,
    venv_dir: Path,
) -> tuple[CheckItem, dict[str, dict[str, Any]]]:
    results: dict[str, dict[str, Any]] = {}
    missing: list[str] = []

    for binary_name, version_args in REQUIRED_BINARIES:
        resolved = resolve_binary(binary_name, venv_dir, probes)
        if not resolved:
            results[binary_name] = {
                "found": False,
                "path": None,
                "version": None,
            }
            missing.append(binary_name)
            continue

        cmd_res = probes.run_command((resolved, *version_args))
        version_str = extract_first_line_version(cmd_res.stdout, cmd_res.stderr)
        found_ok = cmd_res.returncode == 0 or bool(version_str and version_str != "unknown")
        results[binary_name] = {
            "found": found_ok,
            "path": resolved,
            "version": version_str,
            "returncode": cmd_res.returncode,
        }
        if not found_ok:
            missing.append(binary_name)

    passed = len(missing) == 0
    if passed:
        detail = f"All required binaries found ({', '.join(b for b, _ in REQUIRED_BINARIES)})"
    else:
        detail = f"Missing required binaries: {', '.join(missing)}"
    return CheckItem("binaries", passed, detail, {"missing": missing}), results


def check_python_imports(
    probes: EnvProbes,
    venv_dir: Path,
    venv_python_override: str | None = None,
) -> tuple[CheckItem, dict[str, dict[str, Any]]]:
    active_py = probes.active_python()
    candidate_venv_py: str | None = venv_python_override
    if candidate_venv_py is None:
        default_venv_py = venv_dir / "bin" / "python3"
        if probes.path_exists(default_venv_py):
            candidate_venv_py = str(default_venv_py)

    imports_report: dict[str, dict[str, Any]] = {}
    missing: list[str] = []

    for mod_name in REQUIRED_PYTHON_MODULES:
        active_ok = probes.can_import_active(mod_name)
        venv_ok = False
        venv_version: str | None = None

        if candidate_venv_py:
            res = probes.run_command(
                (
                    candidate_venv_py,
                    "-c",
                    f"import {mod_name}; print(getattr({mod_name}, '__version__', 'imported'))",
                )
            )
            if res.returncode == 0:
                venv_ok = True
                venv_version = extract_first_line_version(res.stdout, res.stderr)

        mod_ok = active_ok or venv_ok
        imports_report[mod_name] = {
            "importable": mod_ok,
            "active_interpreter": active_py,
            "active_importable": active_ok,
            "venv_python": candidate_venv_py,
            "venv_importable": venv_ok,
            "version": venv_version,
        }
        if not mod_ok:
            missing.append(mod_name)

    passed = len(missing) == 0
    if passed:
        detail = f"Required Python modules importable ({', '.join(REQUIRED_PYTHON_MODULES)})"
    else:
        detail = f"Missing Python modules: {', '.join(missing)}"
    return CheckItem("python_imports", passed, detail, {"missing": missing}), imports_report


def check_ovs_service(
    probes: EnvProbes,
    binaries_info: Mapping[str, Mapping[str, Any]],
) -> tuple[CheckItem, dict[str, Any]]:
    systemctl_path = probes.which("systemctl")
    service_active = False
    systemctl_status = "unavailable"
    if systemctl_path:
        res = probes.run_command((systemctl_path, "is-active", "openvswitch-switch"))
        systemctl_status = extract_first_line_version(res.stdout, res.stderr)
        if res.returncode == 0 and systemctl_status == "active":
            service_active = True

    db_sock_exists = probes.path_exists(Path("/var/run/openvswitch/db.sock")) or probes.path_exists(
        Path("/run/openvswitch/db.sock")
    )

    ovs_vsctl_info = binaries_info.get("ovs-vsctl", {})
    ovs_vsctl_path = ovs_vsctl_info.get("path")
    vsctl_reachable = False
    vsctl_detail = "ovs-vsctl not found"

    if ovs_vsctl_path:
        res = probes.run_command((str(ovs_vsctl_path), "--no-wait", "show"))
        if res.returncode == 0:
            vsctl_reachable = True
            vsctl_detail = "ovs-vsctl show succeeded"
        else:
            err_text = extract_first_line_version(res.stderr, res.stdout)
            vsctl_detail = err_text
            if "permission denied" in err_text.lower() and (service_active or db_sock_exists):
                vsctl_reachable = True

    passed = service_active or vsctl_reachable or db_sock_exists
    info = {
        "systemctl_active": service_active,
        "systemctl_status": systemctl_status,
        "db_sock_exists": db_sock_exists,
        "ovs_vsctl_reachable": vsctl_reachable,
        "ovs_vsctl_detail": vsctl_detail,
    }
    if passed:
        detail = (
            f"OVS daemon reachable (systemctl={systemctl_status}, "
            f"db_sock={db_sock_exists}, vsctl={vsctl_detail})"
        )
    else:
        detail = (
            f"OVS daemon not reachable (systemctl={systemctl_status}, "
            f"db_sock={db_sock_exists}, vsctl={vsctl_detail})"
        )
    return CheckItem("ovs_service", passed, detail, info), info


def check_teardown_hygiene(
    probes: EnvProbes,
    binaries_info: Mapping[str, Mapping[str, Any]],
) -> tuple[CheckItem, dict[str, Any]]:
    leftover_bridges: list[str] = []
    ovs_vsctl_path = binaries_info.get("ovs-vsctl", {}).get("path")
    if ovs_vsctl_path:
        res = probes.run_command((str(ovs_vsctl_path), "--no-wait", "list-br"))
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                br = line.strip()
                if br in LEFTOVER_BRIDGE_NAMES:
                    leftover_bridges.append(br)

    interfaces = list(probes.list_net_interfaces())
    if not interfaces:
        ip_path = binaries_info.get("ip", {}).get("path")
        if ip_path:
            res = probes.run_command((str(ip_path), "-o", "link", "show"))
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split(":", 2)
                    if len(parts) >= 2:
                        iface = parts[1].strip().split("@", 1)[0]
                        interfaces.append(iface)

    leftover_interfaces = sorted(
        iface
        for iface in set(interfaces)
        if iface in LEFTOVER_BRIDGE_NAMES or LEFTOVER_IFACE_PATTERN.match(iface)
    )

    clean = len(leftover_bridges) == 0 and len(leftover_interfaces) == 0
    info = {
        "clean": clean,
        "leftover_bridges": sorted(leftover_bridges),
        "leftover_interfaces": leftover_interfaces,
    }
    if clean:
        detail = "Zero leftover Mininet bridges (s1-s4) or veth interfaces (s1-eth* .. s4-eth*)"
    else:
        detail = (
            f"Leftover Mininet artifacts detected: bridges={sorted(leftover_bridges)}, "
            f"interfaces={leftover_interfaces}"
        )
    return CheckItem("teardown_hygiene", clean, detail, info), info


def check_controller_launcher(
    probes: EnvProbes,
    venv_python: str | None,
    repo_root: Path,
) -> tuple[CheckItem, dict[str, Any]]:
    """Verify the in-repo OS-Ken compatibility launcher works.

    os-ken >= 4.0 removed the ``osken-manager`` CLI, so MapleLeaf ships
    ``scripts/osken_launcher.py`` which drives the supported
    ``AppManager.run_apps`` API.  The probe runs the launcher's
    ``--check`` self-test with the virtualenv Python.
    """
    launcher = repo_root / "scripts" / "osken_launcher.py"
    info: dict[str, Any] = {
        "launcher_path": str(launcher),
        "python": venv_python,
        "probe": "--check",
    }
    if not probes.path_exists(launcher):
        detail = f"launcher script missing: {launcher}"
        passed = False
    elif not venv_python:
        detail = "virtualenv python not found; cannot probe the OS-Ken launcher"
        passed = False
    else:
        res = probes.run_command((venv_python, str(launcher), "--check"))
        passed = res.returncode == 0
        detail = extract_first_line_version(res.stdout, res.stderr) or (
            "launcher --check returned rc=%d" % res.returncode
        )
        info["returncode"] = res.returncode
        info["output"] = detail
    item = CheckItem("controller_launcher", passed, detail, info)
    return item, info


def evaluate_environment(
    probes: EnvProbes | None = None,
    *,
    repo_root: Path | None = None,
    venv_python: str | None = None,
) -> EnvironmentReport:
    """Run all read-only environment checks and return an EnvironmentReport."""
    active_probes = probes if probes is not None else build_default_probes()
    resolved_root = (
        repo_root
        if repo_root is not None
        else Path(__file__).resolve().parent.parent
    )
    venv_dir = resolved_root / ".venv"

    os_check, os_info = check_os_and_arch(active_probes)
    kernel_check, kernel_info = check_kernel_and_modules(active_probes)
    mem_check, mem_info = check_memory(active_probes)
    bin_check, bin_info = check_binaries(active_probes, venv_dir)
    py_check, py_info = check_python_imports(
        active_probes, venv_dir, venv_python_override=venv_python
    )
    ovs_check, ovs_info = check_ovs_service(active_probes, bin_info)
    hygiene_check, hygiene_info = check_teardown_hygiene(active_probes, bin_info)

    # Resolve the same venv python used by check_python_imports.
    launcher_python = venv_python
    if launcher_python is None:
        default_venv_py = venv_dir / "bin" / "python3"
        if active_probes.path_exists(default_venv_py):
            launcher_python = str(default_venv_py)
    launcher_check, launcher_info = check_controller_launcher(
        active_probes, launcher_python, resolved_root
    )

    checks = (
        os_check,
        kernel_check,
        mem_check,
        bin_check,
        py_check,
        launcher_check,
        ovs_check,
        hygiene_check,
    )
    ready = all(c.passed for c in checks)

    return EnvironmentReport(
        ready_for_live_emulation=ready,
        offline_tests_supported=True,
        os_info=os_info,
        kernel_info=kernel_info,
        memory_info=mem_info,
        binaries=bin_info,
        python_imports=py_info,
        controller_launcher=launcher_info,
        ovs_service=ovs_info,
        teardown_hygiene=hygiene_info,
        checks=checks,
    )


def format_human_report(report: EnvironmentReport) -> str:
    """Format an EnvironmentReport as a clear human-readable table and summary."""
    lines: list[str] = []
    lines.append("MapleLeaf M2B — Read-Only Ubuntu Emulation Environment Verification")
    lines.append("=" * 72)
    lines.append(f"{'CHECK':<20} {'STATUS':<8} DETAIL")
    lines.append("-" * 72)
    for item in report.checks:
        status = "PASS" if item.passed else "FAIL"
        lines.append(f"{item.name:<20} {status:<8} {item.detail}")
    lines.append("-" * 72)
    lines.append("Binary Versions:")
    for name, info in report.binaries.items():
        if info.get("found"):
            lines.append(f"  - {name:<14} {info.get('version')} ({info.get('path')})")
        else:
            lines.append(f"  - {name:<14} MISSING")
    lines.append("-" * 72)
    overall = "READY (all live-emulation checks passed)" if report.ready_for_live_emulation else (
        "NOT READY FOR LIVE EMULATION (one or more required checks failed)"
    )
    lines.append(f"Live Emulation Status : {overall}")
    lines.append(f"Offline Tests Note    : {report.offline_tests_note}")
    lines.append(f"Isolation Guarantee   : {report.physical_isolation_note}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only verifier for the MapleLeaf M2B Ubuntu 24.04.5 LTS "
            "Mininet + Open vSwitch (OpenFlow 1.3) + OS-Ken environment."
        )
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report to stdout.",
    )
    parser.add_argument(
        "--venv-python",
        default=None,
        help="Optional explicit path to virtualenv Python interpreter (defaults to .venv/bin/python3).",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Optional repository root path used to locate .venv/.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    probes: EnvProbes | None = None,
) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    repo_root = Path(args.repo_root).resolve() if args.repo_root else None

    report = evaluate_environment(
        probes=probes,
        repo_root=repo_root,
        venv_python=args.venv_python,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(format_human_report(report))

    return 0 if report.ready_for_live_emulation else 1


if __name__ == "__main__":
    raise SystemExit(main())
