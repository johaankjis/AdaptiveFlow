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
_VERSION_COMMANDS: dict[str, tuple[str, ...]] = {
    # key order is irrelevant: output is serialised with sort_keys=True.
    "openvswitch": ("ovs-vsctl", "--version"),
    "iperf3": ("iperf3", "--version"),
    "iproute2": ("tc", "-V"),
    "mininet": ("mn", "--version"),
    "os-ken": ("osken-manager", "--version"),
}


class CaptureError(Exception):
    """A capture step failed; nothing was written for the failed sample."""


def _dump(document: Mapping[str, Any]) -> str:
    return json.dumps(dict(document), indent=2, sort_keys=True) + "\n"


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
) -> Path:
    """Write ``capture/environment_<stage>.json`` (stage before/after).

    Records the kernel, OS release, Python and tool versions (mininet,
    Open vSwitch, OS-Ken, iperf3, iproute2/``tc``) through the injected
    root-command runner; the per-CPU scaling governors, ``/proc/loadavg``
    and ``/proc/meminfo`` through the injected ``read_text``.  A field
    that cannot be read is recorded as ``null`` with a reason under
    ``unreadable_fields`` -- never dropped.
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
    document["cpu_count"] = _cpu_count(run_root_command, unreadable)
    document["scaling_governors"] = _scaling_governors(
        run_root_command, read_text, document["cpu_count"], unreadable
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


def _cpu_count(run_root_command: Callable[..., Any], unreadable: dict[str, str]) -> int | None:
    try:
        result = run_root_command(["nproc"], timeout_s=_VERSION_COMMAND_TIMEOUT_S)
        if result.returncode != 0:
            unreadable["cpu_count"] = f"exit code {result.returncode}"
            return None
        count = int(str(result.stdout).strip())
        if count < 1:
            unreadable["cpu_count"] = f"nproc reported {count!r}"
            return None
        return count
    except Exception as error:
        _record_unreadable(unreadable, "cpu_count", error)
        return None


def _scaling_governors(
    run_root_command: Callable[..., Any],
    read_text: Callable[[str], str],
    cpu_count: int | None,
    unreadable: dict[str, str],
) -> dict[str, str | None] | None:
    if cpu_count is None or cpu_count <= 0:
        unreadable.setdefault(
            "scaling_governors", "CPU count unknown, per-CPU governor unreadable"
        )
        return None
    governors: dict[str, str | None] = {}
    for cpu in range(cpu_count):
        governors[str(cpu)] = _read_or_none(
            read_text,
            f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor",
            f"scaling_governors.cpu{cpu}",
            unreadable,
        )
    return governors
