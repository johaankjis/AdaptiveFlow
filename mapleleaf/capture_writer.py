"""M6A.1 capture writer: pure, injectable live-capture producers (worker B).

This module implements the M6A.1 capture-writer half of the integration
contract (section 3.3).  Everything here is PURE and INJECTABLE: no clock
is read, no subprocess is spawned and no file outside ``run_dir`` is
touched -- every side effect goes through the injected callables:

* ``run_root_command(argv, *, timeout_s)`` executes one command in the
  host's root namespace and must return an object with
  ``.returncode/.stdout/.stderr`` shaped like
  :class:`mapleleaf.emulation_contracts.HostCommandResult`
  (the live backend allows only ``tc`` and ``ip``);
* ``monotonic_clock()`` returns the raw monotonic clock in seconds;
* ``read_text(path)`` returns a file's text (``/proc`` and ``/sys`` reads
  for the environment snapshot).

The module never runs ``tc``, ``ping``, ``iperf3`` or any network process
itself: unit tests inject fakes, and the live wiring (phase 2b) injects
the real backends.  All outputs are deterministic given the injected
callables, so tests can byte-compare.

Raw file layout a live trial must write (binding for the runner wiring):
``capture/clock_anchor.json``, ``capture/capture_plan.json``, per-queue
``capture/qdisc_<queue_id>.json`` snapshot blocks, ``capture/
environment_<stage>.json`` and the M5F ``capture/FIXTURE`` marker.
"""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .emulation_contracts import RoutePlan
from .measurement_collection import (
    CAPTURE_PLAN_SCHEMA,
    CLOCK_ANCHOR_SCHEMA,
    FIXTURE_MARKER_SCHEMA,
)
from .measurement_evidence import CAPTURE_KIND

__all__ = [
    "CaptureError",
    "ENVIRONMENT_SNAPSHOT_SCHEMA",
    "QdiscSampler",
    "planned_queue_interfaces",
    "write_capture_plan",
    "write_clock_anchor",
    "write_environment_snapshot",
    "write_fixture_marker",
]

#: Schema of the environment snapshot documents
#: (``capture/environment_<stage>.json``).
ENVIRONMENT_SNAPSHOT_SCHEMA = "mapleleaf.environment-snapshot-v1"

#: Schema of the environment snapshot stage names (before/after traffic).
ENVIRONMENT_STAGES = ("before", "after")

#: Timeout applied to every version probe executed through the injected
#: root-command runner (generous: these are short-lived ``--version``
#: calls, but the live backend may be slow to start).
_VERSION_COMMAND_TIMEOUT_S = 30.0

#: Timeout for the ``tc`` calls of :class:`QdiscSampler`.
_TC_COMMAND_TIMEOUT_S = 5.0

#: Version probes recorded in the environment snapshot: tool key -> argv.
#: The exact commands are part of the Ubuntu compatibility contract
#: (docs/m6a1-ubuntu-tool-compatibility.md); whether a given tool
#: supports the flag is confirmed on Ubuntu, never assumed here.
#: Review fix: ``osken-manager`` no longer exists in os-ken >= 4, so the
#: os-ken version is recorded from package metadata through the injected
#: ``package_version`` callable instead of a CLI probe.
_VERSION_COMMANDS: dict[str, tuple[str, ...]] = {
    # key order is irrelevant: output is serialised with sort_keys=True.
    "openvswitch": ("ovs-vsctl", "--version"),
    "iperf3": ("iperf3", "--version"),
    "iproute2": ("tc", "-V"),
    "mininet": ("mn", "--version"),
}

#: The distribution package whose version is recorded through the injected
#: ``package_version`` callable (``os-ken >= 4`` removed the
#: ``osken-manager`` CLI entirely).
OS_KEN_PACKAGE = "os-ken"

#: The kernel's online-CPU list (comma-separated ids and ``A-B`` ranges,
#: e.g. ``0-3,5``); each listed CPU's ``scaling_governor`` is read from
#: ``/sys/devices/system/cpu/cpu<N>/cpufreq/``.
_CPU_ONLINE_PATH = "/sys/devices/system/cpu/online"


class CaptureError(Exception):
    """A capture step failed; nothing was written for the failed sample."""


def _dump(document: Mapping[str, Any]) -> str:
    return json.dumps(dict(document), indent=2, sort_keys=True) + "\n"


#: The netem queue limit every planned egress queue must report (amendment
#: section 1.1(2): HTB class with a netem child of ``limit 1000``).
NETEM_LIMIT_PACKETS = 1000


def planned_queue_expectations(plan: RoutePlan) -> dict[str, dict[str, int]]:
    """Expected queue configuration per planned egress queue (amendment §1.1(2)).

    The HTB rate of each queue is the capacity of the link its egress
    interface belongs to, taken from ``plan.port_bindings``; the netem limit
    is :data:`NETEM_LIMIT_PACKETS`.  The collector compares every captured
    ``tc`` snapshot against this and blocks on any difference.
    """
    capacity = {b.interface_name: int(b.capacity_bps) for b in plan.port_bindings}
    return {
        queue_id: {"htb_rate_bps": capacity[interface],
                   "netem_limit_packets": NETEM_LIMIT_PACKETS}
        for queue_id, interface in planned_queue_interfaces(plan).items()
    }


def planned_queue_interfaces(plan: RoutePlan) -> dict[str, str]:
    """Map each planned egress queue id to its egress interface.

    Derived from ``plan.port_bindings``, never hard-coded: the destination
    switch of each planned route is the switch adjacent to the destination
    host, and the planned queues are the egress interfaces of the CORE
    links entering it (the interface on the UPSTREAM switch of each core
    link incident to the destination switch).  On both diamonds this
    yields ``{"s2-s4-egress": "s2-eth2", "s3-s4-egress": "s3-eth2"}``.
    """
    destination_switch: str | None = None
    for key in sorted(plan.routes):
        route = plan.routes[key]
        # The primary (first) route fixes the traffic direction; its last
        # interior node is the switch adjacent to the destination host.
        if len(route) >= 3:
            destination_switch = route[-2]
        break
    if destination_switch is None:
        return {}
    queue_interfaces: dict[str, str] = {}
    for binding in plan.port_bindings:
        if binding.peer_kind != "switch":
            continue
        if binding.peer_id != destination_switch:
            continue
        first, second = sorted(binding.link_endpoints)
        queue_interfaces[f"{first}-{second}-egress"] = binding.interface_name
    return dict(sorted(queue_interfaces.items()))


def write_clock_anchor(run_dir: str | Path, *, wall_time_s: float, monotonic_s: float) -> Path:
    """Write ``capture/clock_anchor.json`` (``mapleleaf.clock-anchor-v1``)."""
    capture = Path(run_dir) / "capture"
    capture.mkdir(parents=True, exist_ok=True)
    path = capture / "clock_anchor.json"
    path.write_text(
        _dump(
            {
                "schema": CLOCK_ANCHOR_SCHEMA,
                "wall_time_s": float(wall_time_s),
                "monotonic_s": float(monotonic_s),
            }
        ),
        encoding="utf-8",
    )
    return path


def write_capture_plan(
    run_dir: str | Path,
    *,
    queue_ids: Sequence[str],
    qdisc_sample_interval_s: float,
    layout_version: str | None = None,
    planned_interfaces: Sequence[str] | None = None,
    nominal_controller_poll_interval_s: float | None = None,
    queue_expectations: Mapping[str, Mapping[str, int]] | None = None,
) -> Path:
    """Write ``capture/capture_plan.json`` in the shape the collector parses.

    The core shape is exactly the M5E collector's capture plan (schema
    ``mapleleaf.capture-plan-v1`` with ``queue_ids`` and
    ``qdisc_sample_interval_s``).  When ``layout_version`` is given (the
    M6A.1 layout declares ``"m6a1"``), the additive keys
    ``planned_interfaces`` and ``nominal_controller_poll_interval_s``
    are written as well; the collector accepts both the legacy shape and
    the extended one, and the new evidence classes are required only for
    a plan that declares the M6A.1 layout.
    """
    capture = Path(run_dir) / "capture"
    capture.mkdir(parents=True, exist_ok=True)
    document: dict[str, Any] = {
        "schema": CAPTURE_PLAN_SCHEMA,
        "queue_ids": list(queue_ids),
        "qdisc_sample_interval_s": float(qdisc_sample_interval_s),
    }
    if layout_version is not None:
        document["layout_version"] = str(layout_version)
        if planned_interfaces is None or nominal_controller_poll_interval_s is None:
            raise ValueError(
                "the M6A.1 capture plan layout requires planned_interfaces "
                "and nominal_controller_poll_interval_s"
            )
        document["planned_interfaces"] = list(planned_interfaces)
        document["nominal_controller_poll_interval_s"] = float(
            nominal_controller_poll_interval_s
        )
        if queue_expectations is not None:
            document["queue_expectations"] = {
                str(queue_id): {"htb_rate_bps": int(expected["htb_rate_bps"]),
                                "netem_limit_packets": int(expected["netem_limit_packets"])}
                for queue_id, expected in queue_expectations.items()
            }
    path = capture / "capture_plan.json"
    path.write_text(_dump(document), encoding="utf-8")
    return path


def write_fixture_marker(run_dir: str | Path, description: str) -> Path:
    """Write the M5F synthetic fixture marker ``capture/FIXTURE``."""
    capture = Path(run_dir) / "capture"
    capture.mkdir(parents=True, exist_ok=True)
    path = capture / "FIXTURE"
    path.write_text(
        _dump(
            {
                "schema": FIXTURE_MARKER_SCHEMA,
                "capture_kind": CAPTURE_KIND,
                "description": str(description),
            }
        ),
        encoding="utf-8",
    )
    return path


class QdiscSampler:
    """Sample the planned egress queues through an injected root runner.

    ``.sample()`` runs ``tc -s -j qdisc show dev <if>`` and
    ``tc -j -s class show dev <if>`` for every planned queue interface
    through the injected ``run_root_command``; each output must decode as
    a JSON ARRAY.  One M5F-format block (``# mono <t>`` marker line
    followed by the merged qdisc+class JSON array on one line) is
    appended to ``capture/qdisc_<queue_id>.json``.  The sample is
    all-or-nothing: a non-zero exit or unparsable output for ANY queue
    raises :class:`CaptureError` and NOTHING is written for that sample.
    """

    def __init__(
        self,
        run_dir: str | Path,
        queue_interfaces: Mapping[str, str],
        *,
        run_root_command: Callable[..., Any],
        monotonic_clock: Callable[[], float],
    ) -> None:
        self._run_dir = Path(run_dir)
        self._queue_interfaces = dict(queue_interfaces)
        self._run_root_command = run_root_command
        self._monotonic_clock = monotonic_clock

    def sample(self) -> None:
        """Take one sample of every planned queue (all-or-nothing)."""
        monotonic_s = self._monotonic_clock()
        blocks: dict[str, str] = {}
        for queue_id, interface in sorted(self._queue_interfaces.items()):
            qdisc_entries = self._tc_json_array(
                ["tc", "-s", "-j", "qdisc", "show", "dev", interface], queue_id
            )
            class_entries = self._tc_json_array(
                ["tc", "-j", "-s", "class", "show", "dev", interface], queue_id
            )
            payload = json.dumps(qdisc_entries + class_entries, sort_keys=True)
            blocks[queue_id] = f"# mono {monotonic_s:.6f}\n{payload}"
        capture = self._run_dir / "capture"
        capture.mkdir(parents=True, exist_ok=True)
        for queue_id, block in blocks.items():
            with (capture / f"qdisc_{queue_id}.json").open("a", encoding="utf-8") as handle:
                handle.write(block + "\n")

    def _tc_json_array(self, argv: Sequence[str], queue_id: str) -> list[Any]:
        result = self._run_root_command(list(argv), timeout_s=_TC_COMMAND_TIMEOUT_S)
        if result.returncode != 0:
            raise CaptureError(
                f"tc command {list(argv)!r} for queue {queue_id!r} exited with "
                f"code {result.returncode}: {getattr(result, 'stderr', '')!r}"
            )
        try:
            entries = json.loads(result.stdout)
        except ValueError as error:
            raise CaptureError(
                f"tc command {list(argv)!r} for queue {queue_id!r} produced "
                f"unparsable JSON output: {error}"
            ) from error
        if not isinstance(entries, list):
            raise CaptureError(
                f"tc command {list(argv)!r} for queue {queue_id!r} did not "
                f"decode to a JSON array (got {type(entries).__name__})"
            )
        return entries


def write_environment_snapshot(
    run_dir: str | Path,
    stage: str,
    *,
    run_root_command: Callable[..., Any],
    read_text: Callable[[str], str],
    package_version: Callable[[str], str | None] | None = None,
) -> Path:
    """Write ``capture/environment_<stage>.json`` (stage before/after).

    Records the kernel, OS release, Python and tool versions (mininet,
    Open vSwitch, iperf3, iproute2/``tc``) through the injected
    root-command runner; the OS-Ken version through the injected
    ``package_version`` callable (os-ken >= 4 removed the
    ``osken-manager`` CLI, so the version comes from package metadata --
    the runner wires ``importlib.metadata.version``); the per-CPU scaling
    governors (the CPU list from ``/sys/devices/system/cpu/online``),
    ``/proc/loadavg`` and ``/proc/meminfo`` through the injected
    ``read_text``.  A field that cannot be read -- including the os-ken
    version when no ``package_version`` probe is injected or the probe
    raises -- is recorded as ``null`` with a reason under
    ``unreadable_fields``, never dropped.
    """
    if stage not in ENVIRONMENT_STAGES:
        raise ValueError(f"stage must be one of {ENVIRONMENT_STAGES}, got {stage!r}")
    unreadable: dict[str, str] = {}
    document: dict[str, Any] = {
        "schema": ENVIRONMENT_SNAPSHOT_SCHEMA,
        "stage": stage,
    }
    document["kernel"] = _read_or_none(read_text, "/proc/version", "kernel", unreadable)
    document["os_release"] = _read_or_none(read_text, "/etc/os-release", "os_release", unreadable)
    document["python_version"] = platform.python_version()
    document["tool_versions"] = {
        tool: _version_output(run_root_command, argv, f"tool_versions.{tool}", unreadable)
        for tool, argv in sorted(_VERSION_COMMANDS.items())
    }
    document["tool_versions"]["os-ken"] = _package_version(
        package_version, OS_KEN_PACKAGE, unreadable
    )
    document["cpu_count"], document["scaling_governors"] = _cpu_list_and_governors(
        read_text, unreadable
    )
    document["loadavg"] = _read_or_none(read_text, "/proc/loadavg", "loadavg", unreadable)
    document["meminfo"] = _read_or_none(read_text, "/proc/meminfo", "meminfo", unreadable)
    document["unreadable_fields"] = dict(sorted(unreadable.items()))
    capture = Path(run_dir) / "capture"
    capture.mkdir(parents=True, exist_ok=True)
    path = capture / f"environment_{stage}.json"
    path.write_text(_dump(document), encoding="utf-8")
    return path


def _record_unreadable(unreadable: dict[str, str], field: str, error: Exception) -> None:
    unreadable[field] = f"{type(error).__name__}: {error}"


def _read_or_none(
    read_text: Callable[[str], str], path: str, field: str, unreadable: dict[str, str]
) -> str | None:
    try:
        return read_text(path).strip()
    except Exception as error:  # unreadable field: null with a reason
        _record_unreadable(unreadable, field, error)
        return None


def _version_output(
    run_root_command: Callable[..., Any],
    argv: tuple[str, ...],
    field: str,
    unreadable: dict[str, str],
) -> str | None:
    try:
        result = run_root_command(list(argv), timeout_s=_VERSION_COMMAND_TIMEOUT_S)
    except Exception as error:
        _record_unreadable(unreadable, field, error)
        return None
    if result.returncode != 0:
        unreadable[field] = (
            f"exit code {result.returncode}: {(result.stderr or '').strip()!r}"
        )
        return None
    output = (result.stdout or "").strip()
    if not output:
        output = (result.stderr or "").strip()  # e.g. `tc -V` prints to stderr
    if not output:
        unreadable[field] = "empty output"
        return None
    return output


def _package_version(
    package_version: Callable[[str], str | None] | None,
    package: str,
    unreadable: dict[str, str],
) -> str | None:
    """The package's version through the injected probe (null + reason)."""
    field = f"tool_versions.{package}"
    if package_version is None:
        unreadable[field] = (
            "no package_version probe was provided (the runner wires "
            "importlib.metadata.version)"
        )
        return None
    try:
        version = package_version(package)
    except Exception as error:  # the probe raising is an unreadable field
        _record_unreadable(unreadable, field, error)
        return None
    if version is None:
        unreadable[field] = f"the package_version probe returned no {package!r} version"
        return None
    return str(version)


def _parse_cpu_online(text: str) -> list[int]:
    """Parse ``/sys/devices/system/cpu/online`` (``0-3,5``) into CPU ids."""
    cpus: list[int] = []
    for token in text.strip().split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            low_text, _, high_text = token.partition("-")
            low, high = int(low_text), int(high_text)
            if high < low:
                raise ValueError(f"inverted CPU range {token!r}")
            cpus.extend(range(low, high + 1))
        else:
            cpus.append(int(token))
    if not cpus:
        raise ValueError("the online CPU list is empty")
    return sorted(set(cpus))


def _cpu_list_and_governors(
    read_text: Callable[[str], str],
    unreadable: dict[str, str],
) -> tuple[int | None, dict[str, str | None] | None]:
    """The online CPU count and per-CPU scaling governors (review fix).

    The CPU list comes from ``/sys/devices/system/cpu/online`` (ranges like
    ``0-3,5``), never from ``nproc``; each listed CPU's
    ``scaling_governor`` is then read from sysfs.  An unreadable online
    list leaves both fields ``null`` with reasons.
    """
    try:
        online = _read_or_none(read_text, _CPU_ONLINE_PATH, "cpu_count", unreadable)
        if online is None:
            unreadable.setdefault(
                "scaling_governors",
                "the online CPU list is unreadable, per-CPU governor unreadable",
            )
            return None, None
        cpus = _parse_cpu_online(online)
    except ValueError as error:
        unreadable["cpu_count"] = f"unparsable online CPU list: {error}"
        unreadable.setdefault(
            "scaling_governors",
            "the online CPU list is unparsable, per-CPU governor unreadable",
        )
        return None, None
    governors: dict[str, str | None] = {}
    for cpu in cpus:
        governors[str(cpu)] = _read_or_none(
            read_text,
            f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor",
            f"scaling_governors.cpu{cpu}",
            unreadable,
        )
    return len(cpus), governors
