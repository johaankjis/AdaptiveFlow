"""MapleLeaf M2B experiment runner: provenance, execution, and CLI.

This module orchestrates one MapleLeaf emulation trial against any
``EmulationBackend`` (the Mininet/OS-Ken backend in live mode, a deterministic
mock in offline dry-run mode).  It is standard library only and must stay
importable on ZimaOS (Python 3.11, no Mininet/OVS/OS-Ken/iperf3): the real
backend is imported lazily inside live-mode execution paths only.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import inspect
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from mapleleaf import metrics
from mapleleaf.emulation_contracts import (
    CONTROLLER_POLL_LOG_FILENAME,
    DEFAULT_CONTROLLER_HOST,
    DEFAULT_CONTROLLER_POLL_INTERVAL_S,
    DEFAULT_CONTROLLER_PORT,
    DEFAULT_POLL_INTERVAL_S,
    ENV_ROUTING_POLICY,
    DEFAULT_PROBE_INTERVAL_S,
    POLICY_ID_BASELINE,
    POLICY_VERSION_BASELINE,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    ControllerEvent,
    HostAddressing,
    HostCommandResult,
    LinkCounterSample,
    RoutePlan,
    SmokeTestResult,
    SwitchFlowRule,
    SwitchPortBinding,
    TeardownReport,
)
from mapleleaf.manifest import build_manifest, validate_manifest
from mapleleaf.numeric import sequential_float_sum
from mapleleaf.routing import shortest_path
from mapleleaf.topology import Topology, load_topology
from mapleleaf.workload import (
    CONGESTED_END_S,
    CONGESTED_START_S,
    ENDPOINT_DST,
    ENDPOINT_SRC,
    TRIAL_DURATION_S,
    UNCONGESTED_END_S,
    UNCONGESTED_START_S,
    generate_workload,
    write_workload,
)

__all__ = [
    "OfflineMockBackend",
    "probe_git_state",
    "probe_tool_versions",
    "run_smoke_test",
    "run_experiment",
    "build_arg_parser",
    "main",
]

# ---------------------------------------------------------------------------
# Provenance and environment probing
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[1]
_NOT_AVAILABLE = "not-available"
_TOOL_COMMANDS = (
    ("mininet", ("mn", "--version")),
    ("openvswitch", ("ovs-vsctl", "--version")),
    # os-ken >= 4.0 removed the osken-manager CLI; probe the in-repo
    # compatibility launcher via the running Python interpreter.
    ("os_ken", (sys.executable, str(_REPO_ROOT / "scripts" / "osken_launcher.py"), "--check")),
    ("iperf3", ("iperf3", "--version")),
    ("iproute2", ("ip", "-V")),
)
_GIT_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")


def probe_git_state(
    repo_root: str | os.PathLike[str] | None = None,
    *,
    commit: str | None = None,
    dirty: bool | None = None,
) -> tuple[str, bool]:
    """Return ``(git_commit, git_dirty)`` for ``repo_root``.

    Never crashes when git is missing: falls back to ``("unknown", False)``.
    Explicit ``commit`` / ``dirty`` arguments override any probed value, which
    keeps offline tests and reproducible dry-runs deterministic.
    """
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    probed_commit = "unknown"
    probed_dirty = False
    if shutil.which("git"):
        try:
            head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=10,
            )
            if head.returncode == 0:
                probed_commit = head.stdout.strip() or "unknown"
            status = subprocess.run(
                ["git", "-C", str(root), "status", "--porcelain"],
                capture_output=True, text=True, timeout=10,
            )
            if status.returncode == 0 and status.stdout.strip():
                probed_dirty = True
        except (OSError, subprocess.SubprocessError):
            pass
    return (commit if commit is not None else probed_commit,
            dirty if dirty is not None else probed_dirty)


def _probe_tool(command: tuple[str, ...]) -> str:
    if not shutil.which(command[0]):
        return _NOT_AVAILABLE
    try:
        result = subprocess.run(list(command), capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return _NOT_AVAILABLE
    text = (result.stdout or result.stderr).strip()
    first_line = text.splitlines()[0].strip() if text else ""
    return first_line or _NOT_AVAILABLE


def probe_tool_versions(extra_tools: Mapping[str, str] | None = None) -> dict[str, str]:
    """Record tool versions, always returning non-empty strings.

    ``python``, ``os``, and ``kernel`` are always present; emulation tools are
    probed from PATH and fall back to ``"not-available"`` when absent, so the
    result is always valid for ``mapleleaf.manifest.build_manifest``.
    """
    tools: dict[str, str] = {
        "python": platform.python_version() or _NOT_AVAILABLE,
        "os": platform.system() or _NOT_AVAILABLE,
        "kernel": platform.release() or _NOT_AVAILABLE,
    }
    for name, command in _TOOL_COMMANDS:
        tools[name] = _probe_tool(command)
    if extra_tools:
        tools.update({str(k): str(v) for k, v in extra_tools.items()})
    return tools


# ---------------------------------------------------------------------------
# Deterministic offline mock backend
# ---------------------------------------------------------------------------


class _MockManagedProcess:
    """ManagedProcess whose wait() returns deterministic synthetic output."""

    def __init__(self, host_id: str, command: tuple[str, ...],
                 output: "str | Callable[[], str]") -> None:
        self.host_id = host_id
        self.command = command
        self._output = output
        self.terminated = False

    @property
    def output(self) -> str:
        """The process output; a callable output is produced at wait time
        (the mock iperf3 server reports on the client that reached it)."""
        return self._output() if callable(self._output) else self._output

    def wait(self, timeout_s: float | None = None) -> HostCommandResult:
        started = time.time()
        return HostCommandResult(
            host_id=self.host_id,
            command=self.command,
            returncode=0,
            stdout=self.output,
            stderr="",
            started_s=started,
            ended_s=started,
        )

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True


def _mock_iperf_sums(rate_bps: int, duration_s: int, packet_size: int):
    """Deterministic synthetic sender and receiver sums of one UDP flow."""
    packets_sent = max(1, int(rate_bps * duration_s / (8 * packet_size)))
    loss_pct = 0.0 if rate_bps <= 2_500_000 else min(
        45.0, (rate_bps - 2_500_000) / rate_bps * 100.0
    )
    packets_received = int(packets_sent * (100.0 - loss_pct) / 100.0)
    bytes_received = packets_received * packet_size
    seconds = float(duration_s)
    sent = {
        "bits_per_second": float(rate_bps),
        "bytes": int(rate_bps * seconds / 8),
        "packets": packets_sent,
        "seconds": seconds,
    }
    received = {
        "bits_per_second": bytes_received * 8.0 / seconds,
        "bytes": bytes_received,
        "packets": packets_received,
        "seconds": seconds,
        "jitter_ms": 0.125,
        "lost_percent": loss_pct,
    }
    return sent, received


def _mock_iperf_receiver_json(rate_bps: int, duration_s: int, packet_size: int,
                              port: int) -> str:
    """Deterministic iperf3 UDP SERVER (receiver) JSON for a synthetic flow.

    The layout the M6A.1 collector parses (``end.sum_received`` with integer
    ``packets`` and ``out_of_order``, as in
    ``tests/fixtures/m6a1_capture/live-run-002/raw/iperf3_server_*.json``);
    the numbers are the receiver side of :func:`_mock_iperf_client_json` for
    the same flow, so the client cross-check agrees.  Synthetic, never
    measured.
    """
    _, received = _mock_iperf_sums(rate_bps, duration_s, packet_size)
    received = dict(received, out_of_order=0)
    stream = {k: received[k] for k in ("bytes", "jitter_ms", "lost_percent",
                                         "out_of_order", "packets", "seconds")}
    return json.dumps({
        "start": {
            "connected": [{"local_port": port}],
            "test_start": {"protocol": "UDP", "duration": duration_s,
                           "target_bitrate": rate_bps, "blksize": packet_size},
        },
        "end": {"streams": [{"udp": stream}], "sum_received": received,
                "sum": dict(received)},
    }, sort_keys=True)


def _mock_iperf_client_json(rate_bps: int, duration_s: int, packet_size: int) -> str:
    """Deterministic iperf3 UDP client JSON for a synthetic flow."""
    sent, received = _mock_iperf_sums(rate_bps, duration_s, packet_size)
    return json.dumps({
        "start": {"test_start": {
            "protocol": "UDP", "duration": duration_s,
            "target_bitrate": rate_bps, "blksize": packet_size,
        }},
        "end": {"sum_sent": sent, "sum_received": received, "sum": dict(received)},
    })


def _mock_ping_text(args: Sequence[str], wall_clock: Callable[[], float] = time.time) -> str:
    try:
        interval = float(args[args.index("-i") + 1])
    except (ValueError, IndexError):
        interval = 0.5
    dst_ip = args[-1]
    duration_s = TRIAL_DURATION_S
    start_epoch = wall_clock() - interval
    count = max(1, int(duration_s / interval))
    lines = [f"PING {dst_ip} ({dst_ip}) 56(84) bytes of data."]
    rtts = []
    for i in range(1, count + 1):
        rtt = 1.0 + (i % 5) * 0.05
        rtts.append(rtt)
        stamp = start_epoch + i * interval
        lines.append(
            f"[{stamp:.6f}] 64 bytes from {dst_ip}: icmp_seq={i} ttl=64 time={rtt:.3f} ms"
        )
    lines.append(
        f"{count} packets transmitted, {count} received, 0% packet loss, "
        f"time {(count * interval * 1000):.0f}ms"
    )
    lines.append(
        "rtt min/avg/max/mdev = %.3f/%.3f/%.3f/0.000 ms"
        % (min(rtts), sequential_float_sum(rtts) / len(rtts), max(rtts))
    )
    return "\n".join(lines) + "\n"


def _static_route(plan: RoutePlan) -> tuple[str, ...] | None:
    """The managed h1->h2 route the static plan installs (or None)."""
    for key in sorted(plan.routes):
        route = plan.routes[key]
        if route and route[0] == ENDPOINT_SRC and route[-1] == ENDPOINT_DST:
            return tuple(route)
    return None


#: Offline-mock stand-ins for ``tc -V`` / ``ip -V`` and the queue layout.
_MOCK_TC_VERSION = "tc utility, iproute2-6.1.0 (offline mock)"
_MOCK_IP_VERSION = "ip utility, iproute2-6.1.0 (offline mock)"
_MOCK_NETEM_LIMIT_PACKETS = 1000
_MOCK_PACKET_BYTES = 1500
#: Spacing of the synthetic flow-mod events of one route change (seconds).
_MOCK_FLOW_MOD_STEP_S = 0.0001
#: Spacing of the synthetic start events (switch connections, initial rules)
#: on an injected clock; they end just before the trial origin (seconds).
_MOCK_START_EVENT_STEP_S = 0.01
#: Offline-mock answers of the read-only version probes (M6A.1).  Every
#: value names the offline mock: these are never measured tool versions.
_MOCK_VERSION_OUTPUTS: dict[tuple[str, ...], str] = {
    ("ovs-vsctl", "--version"): "ovs-vsctl (Open vSwitch) offline-mock",
    ("iperf3", "--version"): "iperf 3 (offline mock)",
    ("tc", "-V"): _MOCK_TC_VERSION,
    ("mn", "--version"): "mininet offline-mock",
}
#: Offline-mock environment files (M6A.1 environment snapshot).
#: Number of synthetic CPUs (``/sys/devices/system/cpu/online`` = "0-1").
_MOCK_CPU_COUNT = 2
_MOCK_ENVIRONMENT_TEXT: dict[str, str] = {
    "/proc/version": "Linux version offline-mock (synthetic environment)\n",
    "/etc/os-release": 'NAME="offline-mock"\nID=offline-mock\n',
    "/proc/loadavg": "0.00 0.00 0.00 1/1 1\n",
    "/proc/meminfo": "MemTotal: 0 kB\nMemFree: 0 kB\n",
    "/sys/devices/system/cpu/online": "0-1\n",
}


def _mock_offered_rate_bps(t_s: float, uncongested_bps: float, congested_bps: float) -> float:
    """Offered rate of the managed h1->h2 aggregate at trial time ``t_s``."""
    if UNCONGESTED_START_S <= t_s < UNCONGESTED_END_S:
        return float(uncongested_bps)
    if CONGESTED_START_S <= t_s < CONGESTED_END_S:
        return float(congested_bps)
    return 0.0


def _mock_route_rates(plan: RoutePlan, route: Sequence[str] | None, offered_bps: float):
    """Fluid rates of ``offered_bps`` along ``route`` per interface direction.

    Returns ``(rates, pressure)``: ``rates[(interface, counter)]`` in bit/s,
    where the upstream switch port of a hop transmits (``tx_bytes``) and the
    downstream switch port receives (``rx_bytes``) the same rate, and each
    hop carries at most its capacity (the excess is dropped at that egress);
    ``pressure[interface]`` is the offered/capacity ratio at each egress.
    """
    rates: dict[tuple[str, str], float] = {}
    pressure: dict[str, float] = {}
    if route is None or offered_bps <= 0:
        return rates, pressure
    port_of = {(b.switch_id, b.peer_id): b for b in plan.port_bindings}
    rate = float(offered_bps)
    for u, v in zip(route, route[1:]):
        upstream, downstream = port_of.get((u, v)), port_of.get((v, u))
        binding = upstream or downstream
        if binding is None:
            raise ValueError(f"route hop {u}->{v} has no port binding")
        incoming = rate
        rate = min(rate, float(binding.capacity_bps))
        if upstream is not None:
            key = (upstream.interface_name, "tx_bytes")
            rates[key] = rates.get(key, 0.0) + rate
            pressure[upstream.interface_name] = incoming / binding.capacity_bps
        if downstream is not None:
            key = (downstream.interface_name, "rx_bytes")
            rates[key] = rates.get(key, 0.0) + rate
    return rates, pressure


class _MockTrafficModel:
    """The offline mock's one fluid traffic model (M6A.1 phase 2b, task 3).

    Cumulative ``tx_bytes``/``rx_bytes`` (and egress drops) of every port
    binding, integrated from the managed h1->h2 aggregate carried on the
    route that is CURRENTLY INSTALLED.  The policy loop's counters (what the
    engine sees) and ``raw/link_counters.jsonl`` both read this model, so an
    offline capture is internally consistent: a route change moves the
    traffic in both.  Integration steps are expected on the runner's poll
    grid (multiples of the poll interval); the offered rate is piecewise
    constant on that grid, so the midpoint rate of each step is exact.
    """

    def __init__(self, plan: RoutePlan, uncongested_bps: float, congested_bps: float,
                 route: Sequence[str] | None) -> None:
        self._plan = plan
        self._uncongested_bps = uncongested_bps
        self._congested_bps = congested_bps
        self.active_route: tuple[str, ...] | None = None if route is None else tuple(route)
        self.time_s = 0.0
        self.counters = {(name, counter): 0.0
                         for name in dict.fromkeys(b.interface_name for b in plan.port_bindings)
                         for counter in ("tx_bytes", "rx_bytes", "tx_dropped")}
        self.pressure: dict[str, float] = {}

    def integrate(self, start_s: float, end_s: float) -> None:
        """Integrate one step ``[start_s, end_s]`` on the active route."""
        offered = _mock_offered_rate_bps(
            (start_s + end_s) / 2.0, self._uncongested_bps, self._congested_bps)
        rates, self.pressure = _mock_route_rates(self._plan, self.active_route, offered)
        for key, rate in rates.items():
            self.counters[key] += rate * (end_s - start_s) / 8.0
        for interface, ratio in sorted(self.pressure.items()):
            if ratio > 1.0:
                # The excess over the egress capacity is dropped there.
                capacity = next(b.capacity_bps for b in self._plan.port_bindings
                                if b.interface_name == interface)
                excess_bps = ratio * capacity - capacity
                self.counters[(interface, "tx_dropped")] += excess_bps * (end_s - start_s) / 8.0
        self.time_s = end_s

    def advance_to(self, t_s: float) -> None:
        """Integrate from the model time up to trial time ``t_s`` (one step)."""
        if t_s > self.time_s + 1e-12:
            self.integrate(self.time_s, t_s)

    def value(self, interface: str, counter: str) -> int:
        return int(self.counters.get((interface, counter), 0.0))


class _MockPolicyController:
    """The offline mock's stand-in for the controller's policy loop (M6A.1).

    It runs the REAL engine (the reactive engine, or the external engine
    loaded from its spec) through the shared :mod:`mapleleaf.policy_loop`
    with the same plan document, candidate rules and engine construction as
    the live controller.  Polls run every nominal interval from the trial
    origin; each reads deterministic synthetic counters (``tx_bytes`` and
    ``rx_bytes`` of every port binding, integrated from a fluid model of
    the managed aggregate on the route currently installed).  Route changes
    are written as ``flow_mod_remove``/``flow_mod_install`` controller events
    carrying the route, timed just after the deciding poll.
    """

    def __init__(self, backend: "OfflineMockBackend", plan: RoutePlan, config,
                 events_path: Path) -> None:
        from mapleleaf.controller import (
            ControllerEventLog,
            ControllerPlanError,
            CandidateRuleForwarding,
            build_policy_engine,
            build_policy_loop,
            load_controller_configuration,
            loop_error_event_type,
            topology_from_plan,
            validate_candidate_rules,
        )
        from mapleleaf.mininet_adapter import (
            CONTROLLER_PLAN_FILENAME,
            write_controller_plan_document,
        )
        from mapleleaf.policy_loop import snapshot_interfaces

        self._backend = backend
        self._plan = plan
        self._config = config
        self._events_path = events_path
        self._plan_error = ControllerPlanError
        self.interval_s = float(backend.controller_poll_interval_s)
        self.plan_path = events_path.parent / CONTROLLER_PLAN_FILENAME
        write_controller_plan_document(self.plan_path, plan, config.policy_id)
        _, candidates = load_controller_configuration(self.plan_path)
        validate_candidate_rules(topology_from_plan(plan), candidates)
        self._candidates = candidates
        self._switch_of = {dpid: sw for sw, dpid in plan.switch_dpids.items()}
        self.forwarding = CandidateRuleForwarding(self._apply)
        self.engine = build_policy_engine(
            plan, config, self.forwarding, nominal_interval_s=self.interval_s)
        # The engine starts on the static plan route, which the backend's
        # traffic model already carries (checked by build_policy_engine).
        self.traffic = backend._traffic
        self.traffic.active_route = tuple(self.engine.current_route)
        self._interfaces = snapshot_interfaces(plan)
        self._now_mono = 0.0
        self._now_wall = 0.0
        self._seq = 0
        self.loop = build_policy_loop(
            plan, config, self.engine,
            read_snapshot=self._snapshot,
            monotonic_clock=lambda: self._now_mono,
            wall_clock=lambda: self._now_wall,
            nominal_interval_s=self.interval_s,
        )
        self._error_event = loop_error_event_type(config)
        self._event_log = ControllerEventLog(
            events_path, clock=lambda: self._now_wall, monotonic=lambda: self._now_mono)
        self.origin: float | None = None
        self._wall_origin = 0.0
        self.next_poll = 0
        self.failed: str | None = None

    # -- forwarding plane ----------------------------------------------------

    def _apply(self, route: tuple[str, ...], *, install: bool) -> None:
        specs = self._candidates.get(tuple(route))
        if specs is None:
            raise self._plan_error(f"no precompiled rules for candidate route {route}")
        self._backend._on_route_change(route, install)
        lines = []
        for dpid, spec in specs:
            self._seq += 1
            event = ControllerEvent(
                timestamp_s=self._now_wall + _MOCK_FLOW_MOD_STEP_S * self._seq,
                monotonic_s=self._now_mono + _MOCK_FLOW_MOD_STEP_S * self._seq,
                event_type="flow_mod_install" if install else "flow_mod_remove",
                dpid=dpid, switch_id=self._switch_of.get(dpid),
                detail={"route": list(route), "kind": spec["kind"]},
            )
            lines.append(json.dumps(event.to_dict()) + "\n")
        with open(self._events_path, "a", encoding="utf-8") as fh:
            fh.writelines(lines)
        self.traffic.active_route = tuple(route) if install else None

    # -- telemetry -----------------------------------------------------------

    def _snapshot(self) -> dict[str, dict[str, int]]:
        snapshot = {
            name: {counter: self.traffic.value(name, counter)
                   for counter in ("tx_bytes", "rx_bytes")}
            for name in self._interfaces
        }
        fault = self._backend.controller_snapshot_filter
        return snapshot if fault is None else fault(snapshot, self.loop.poll_count)

    @property
    def active_route(self) -> tuple[str, ...] | None:
        return self.traffic.active_route

    @property
    def pressure(self) -> dict[str, float]:
        return self.traffic.pressure

    def interface_bytes(self, name: str) -> int:
        return self.traffic.value(name, "tx_bytes")

    # -- the poll schedule ---------------------------------------------------

    def advance(self, origin: float, elapsed_s: float) -> None:
        """Run every poll due at or before trial time ``elapsed_s``."""
        from mapleleaf.controller import run_policy_poll

        if self.origin is None:
            self.origin = float(origin)
            # The wall reading paired with the origin (as the clock anchor).
            self._wall_origin = float(self._backend._wall()) - (
                float(self._backend._clock()) - self.origin)
        while self.failed is None and self.next_poll * self.interval_s <= elapsed_s + 1e-9:
            k = self.next_poll
            t = k * self.interval_s
            if k > 0:
                self.traffic.advance_to(t)
            self._now_mono = self.origin + t
            self._now_wall = self._wall_origin + t
            self._seq = 0
            self.next_poll += 1
            try:
                run_policy_poll(self.loop, self._event_log, error_event=self._error_event)
            except Exception as exc:  # noqa: BLE001 - reported as an event above
                # The live controller's poll greenlet dies here; so does this one.
                self.failed = f"{type(exc).__name__}: {exc}"


class OfflineMockBackend:
    """Deterministic EmulationBackend for offline dry-runs and tests.

    Produces stable synthetic artifacts for every backend entry point so the
    full runner pipeline (scheduling, parsing, summary, manifest) can be
    exercised without Mininet, root privileges, or external tools.  Trials run
    against this backend are always tagged ``execution_mode="offline-dry-run"``.

    M6A.1: a dynamic routing policy (reactive, or an external engine named by
    ``policy_engine``) runs its real engine through the shared policy loop
    (:class:`_MockPolicyController`), writing the decision log, the poll log
    and route-carrying flow-mod events.  ``monotonic_clock`` must be the
    runner's clock (both default to ``time.monotonic``) so poll and event
    times share the trial's timebase.  ``controller_snapshot_filter``
    (``(snapshot, poll_index) -> snapshot``) is a test hook for telemetry
    faults.  Conventional runs are unchanged.

    **Offline numbers are plumbing values, not data.**  The link counters
    (``tx_bytes`` on the upstream and ``rx_bytes`` on the downstream port of
    every hop of the installed route, so rx follows tx), the qdisc backlog
    and the iperf3 sender/receiver reports are produced by a fluid model of
    a FIXED offered rate (``uncongested_rate_bps``/``congested_rate_bps``,
    independent of the seed's workload); the iperf3 loss is a fixed function
    of each flow's own offered rate and does NOT depend on the route the
    policy chose.  Offline loss, goodput, utilisation and RTT therefore
    exercise the parsing, summary and capture pipeline only; they are never
    policy-comparative results and never measurements.
    """

    def __init__(
        self,
        *,
        uncongested_rate_bps: int = 6_000_000,
        congested_rate_bps: int = 12_000_000,
        monotonic_clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], float] | None = None,
        controller_poll_interval_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
        controller_snapshot_filter: Callable[[dict, int], Any] | None = None,
    ) -> None:
        self.uncongested_rate_bps = uncongested_rate_bps
        self.congested_rate_bps = congested_rate_bps
        self.plan: RoutePlan | None = None
        self.stop_calls = 0
        self._monotonic = 0.0
        #: With an injected monotonic clock (the runner's) the start events
        #: are stamped on it, so they share the trial's timebase and the
        #: clock anchor's wall/monotonic offset (M6A.1 capture).  Without
        #: one the historical synthetic stamps are kept unchanged.
        self._clock_injected = monotonic_clock is not None
        self._clock = monotonic_clock or (lambda: time.monotonic())
        self._wall = wall_clock or (lambda: time.time())
        self._traffic: _MockTrafficModel | None = None
        self._clients_by_port: dict[int, tuple[int, int, int]] = {}
        self.controller_poll_interval_s = controller_poll_interval_s
        self.controller_snapshot_filter = controller_snapshot_filter
        self.routing_policy = ROUTING_POLICY_CONVENTIONAL
        self.controller_env: dict[str, str] | None = None
        self._policy_controller: _MockPolicyController | None = None
        self._last_elapsed_s = 0.0

    def start(
        self,
        plan: RoutePlan,
        *,
        controller_events_path: Path,
        controller_ready_path: Path,
        controller_host: str = DEFAULT_CONTROLLER_HOST,
        controller_port: int = DEFAULT_CONTROLLER_PORT,
        routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
        decision_log_path: "str | os.PathLike[str] | None" = None,
        policy_engine: str | None = None,
        poll_log_path: "str | os.PathLike[str] | None" = None,
    ) -> None:
        config = None
        if routing_policy != ROUTING_POLICY_CONVENTIONAL:
            from mapleleaf.policy_loop import resolve_policy_configuration

            # Refused before anything is written, as by the live adapter.
            config = resolve_policy_configuration(
                routing_policy, decision_log=decision_log_path,
                engine_spec=policy_engine, poll_log=poll_log_path)
        self.plan = plan
        self.routing_policy = routing_policy
        self._policy_controller = None
        self._clients_by_port = {}
        self._traffic = _MockTrafficModel(
            plan, self.uncongested_rate_bps, self.congested_rate_bps, _static_route(plan))
        self._monotonic = 1.0
        stamps = self._start_event_stamps(len(plan.switch_dpids) + len(plan.flow_rules))
        events: list[ControllerEvent] = []
        for dpid in sorted(plan.switch_dpids.values()):
            wall, mono = next(stamps)
            events.append(ControllerEvent(
                timestamp_s=wall, monotonic_s=mono,
                event_type="switch_connected", dpid=dpid, switch_id=None,
                detail={"dpid": dpid},
            ))
        for rule in plan.flow_rules:
            wall, mono = next(stamps)
            events.append(ControllerEvent(
                timestamp_s=wall, monotonic_s=mono,
                event_type="flow_mod_install", dpid=rule.dpid,
                switch_id=rule.switch_id, detail={"priority": rule.priority},
            ))
        controller_events_path.parent.mkdir(parents=True, exist_ok=True)
        with open(controller_events_path, "w", encoding="utf-8") as fh:
            for event in events:
                fh.write(json.dumps(event.to_dict()) + "\n")
        from mapleleaf.mininet_adapter import CONTROLLER_PLAN_FILENAME, build_controller_env

        env = build_controller_env(
            {}, plan_path=controller_events_path.parent / CONTROLLER_PLAN_FILENAME,
            events_path=controller_events_path, ready_path=controller_ready_path,
            routing_policy=routing_policy,
            decision_log_path=None if config is None else config.decision_log,
            policy_engine=None if config is None else config.engine_spec,
            poll_log_path=None if config is None else config.poll_log,
        )
        self.controller_env = {k: v for k, v in env.items() if k.startswith("MAPLELEAF_")}
        if config is not None:
            try:
                self._policy_controller = _MockPolicyController(
                    self, plan, config, controller_events_path)
            except Exception as exc:
                # Refusal before readiness: an error event, no ready marker.
                with open(controller_events_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ControllerEvent(
                        timestamp_s=time.time(), monotonic_s=self._next_monotonic(),
                        event_type="policy_config_error", dpid=0, switch_id=None,
                        detail={"error": f"{type(exc).__name__}: {exc}"},
                    ).to_dict()) + "\n")
                raise
        controller_ready_path.parent.mkdir(parents=True, exist_ok=True)
        controller_ready_path.write_text(
            json.dumps({"ready": True, "host": controller_host, "port": controller_port}) + "\n",
            encoding="utf-8",
        )

    def _start_event_stamps(self, count: int):
        """``(wall, monotonic)`` stamps of the start events, in order.

        With the runner's clock injected, the events end just BEFORE the
        current reading (the initial installation precedes the trial origin
        and shares the anchor's wall/monotonic offset).  Otherwise the
        historical stamps (real wall time, synthetic monotonic) are kept.
        """
        if not self._clock_injected:
            for _ in range(count):
                yield time.time(), self._next_monotonic()
            return
        mono, wall = float(self._clock()), float(self._wall())
        for index in range(count):
            back = _MOCK_START_EVENT_STEP_S * (count - index)
            yield wall - back, mono - back

    def wait_for_switches(self, timeout_s: float = 15.0) -> tuple[int, ...]:
        assert self.plan is not None
        return tuple(sorted(self.plan.switch_dpids.values()))

    def run_version_probe(self, argv: Sequence[str], *, timeout_s: float) -> HostCommandResult:
        """Deterministic synthetic tool versions (M6A.1 environment snapshot).

        The same allow-list as the live backend's read-only version-probe
        runner (:data:`mapleleaf.mininet_adapter.VERSION_PROBE_COMMANDS`);
        every string says it is an offline mock, never a measured version.
        """
        from mapleleaf.mininet_adapter import check_version_probe

        command = check_version_probe(argv)
        stamp = self._clock()
        return HostCommandResult(
            host_id="root", command=command, returncode=0,
            stdout=_MOCK_VERSION_OUTPUTS[command] + "\n", stderr="",
            started_s=stamp, ended_s=stamp,
        )

    def read_environment_text(self, path: str) -> str:
        """Synthetic ``/proc``/``/sys``/``/etc/os-release`` text (offline mock).

        The same path allow-list as the live backend; an allowed path with no
        synthetic value raises :class:`FileNotFoundError` (recorded as an
        unreadable field, never dropped).
        """
        from mapleleaf.mininet_adapter import check_environment_path

        checked = check_environment_path(path)
        if checked.endswith("/cpufreq/scaling_governor"):
            cpu = int(checked.split("/")[5][len("cpu"):])
            if cpu < _MOCK_CPU_COUNT:  # matches the synthetic cpu/online "0-1"
                return "offline-mock\n"
            raise FileNotFoundError(checked)
        try:
            return _MOCK_ENVIRONMENT_TEXT[checked]
        except KeyError:
            raise FileNotFoundError(checked) from None

    def run_host_command(self, host_id, command, *, timeout_s=None):
        started = time.time()
        return HostCommandResult(
            host_id=host_id, command=tuple(command), returncode=0,
            stdout="", stderr="", started_s=started, ended_s=started,
        )

    def run_root_command(self, argv: Sequence[str], *, timeout_s: float) -> HostCommandResult:
        """Deterministic synthetic ``tc``/``ip`` output (contract 3.2).

        The same allow-list as the live backend.  ``tc -s -j qdisc show dev
        <if>`` returns the iproute2 JSON layout fixed in M5F (root HTB qdisc,
        netem leaf with ``options.limit`` 1000 and flat ``backlog`` bytes /
        ``qlen`` packets); ``tc -j -s class show dev <if>`` returns the HTB
        class with its top-level ``rate`` (and ``ceil``) in BYTES per second.
        The backlog is the full netem limit while the aggregate offered to
        that egress exceeds its capacity, otherwise zero.
        """
        from mapleleaf.mininet_adapter import check_root_command

        command = check_root_command(argv)
        stamp = self._clock()
        returncode, stdout, stderr = self._root_command_output(command)
        return HostCommandResult(
            host_id="root", command=command, returncode=returncode,
            stdout=stdout, stderr=stderr, started_s=stamp, ended_s=stamp,
        )

    def _root_command_output(self, command: tuple[str, ...]) -> tuple[int, str, str]:
        if command in (("tc", "-V"), ("tc", "-Version")):
            return 0, _MOCK_TC_VERSION + "\n", ""
        if command in (("ip", "-V"), ("ip", "-Version")):
            return 0, _MOCK_IP_VERSION + "\n", ""
        args = list(command[1:])
        flags = []
        while args and args[0].startswith("-"):
            flags.append(args.pop(0))
        if (command[0] != "tc" or sorted(flags) != ["-j", "-s"] or len(args) != 4
                or args[0] not in ("qdisc", "class") or args[1:3] != ["show", "dev"]):
            return 1, "", f"offline mock does not emulate {' '.join(command)!r}\n"
        interface = args[3]
        binding = None
        if self.plan is not None:
            binding = next((b for b in self.plan.port_bindings
                            if b.interface_name == interface), None)
        if binding is None:
            return 1, "", f'Cannot find device "{interface}"\n'
        sent_bytes, backlog_packets = self._queue_state(interface)
        backlog_bytes = backlog_packets * _MOCK_PACKET_BYTES
        sent_packets = sent_bytes // _MOCK_PACKET_BYTES
        if args[0] == "qdisc":
            document = [
                {"kind": "htb", "handle": "5:", "root": True, "refcnt": 2,
                 "options": {"r2q": 10, "default": "0x1", "direct_packets_stat": 0,
                             "direct_qlen": 1000},
                 "bytes": sent_bytes, "packets": sent_packets, "drops": 0,
                 "overlimits": 0, "requeues": 0, "backlog": 0, "qlen": 0},
                {"kind": "netem", "handle": "10:", "parent": "5:1",
                 "options": {"limit": _MOCK_NETEM_LIMIT_PACKETS,
                             "delay": {"delay": binding.delay_ms / 1000.0,
                                       "jitter": 0.0, "correlation": 0.0}},
                 "bytes": sent_bytes, "packets": sent_packets, "drops": 0,
                 "overlimits": 0, "requeues": 0,
                 "backlog": backlog_bytes, "qlen": backlog_packets},
            ]
        else:
            rate_bytes = binding.capacity_bps // 8
            document = [
                {"class": "htb", "handle": "5:1", "root": True, "leaf": "10:",
                 "prio": 0, "rate": rate_bytes, "ceil": rate_bytes,
                 "burst": 1600, "cburst": 1600,
                 "stats": {"bytes": sent_bytes, "packets": sent_packets, "drops": 0,
                           "overlimits": 0, "requeues": 0, "backlog": 0, "qlen": 0}},
            ]
        return 0, json.dumps(document, separators=(",", ":")) + "\n", ""

    def _queue_state(self, interface: str) -> tuple[int, int]:
        """``(sent_bytes, backlog_packets)`` of one egress queue now."""
        controller = self._policy_controller
        if controller is not None:
            pressure = controller.pressure.get(interface, 0.0)
        else:
            assert self.plan is not None
            offered = _mock_offered_rate_bps(
                self._last_elapsed_s, self.uncongested_rate_bps, self.congested_rate_bps)
            _, pressures = _mock_route_rates(self.plan, _static_route(self.plan), offered)
            pressure = pressures.get(interface, 0.0)
        sent = 0 if self._traffic is None else self._traffic.value(interface, "tx_bytes")
        backlog = _MOCK_NETEM_LIMIT_PACKETS if pressure > 1.0 else 0
        return sent, backlog

    def _on_route_change(self, route: tuple[str, ...], install: bool) -> None:
        """Hook called before each route's flow-mods are written (tests override)."""

    def start_host_process(self, host_id: str, command: Sequence[str]):
        args = list(command)
        output: "str | Callable[[], str]"
        if args[:1] == ["ping"]:
            output = _mock_ping_text(args, self._wall)
        elif "-u" in args and "-c" in args:
            rate, duration, size = (int(float(args[args.index("-b") + 1])),
                                    int(args[args.index("-t") + 1]),
                                    int(args[args.index("-l") + 1]))
            if "-p" in args:
                self._clients_by_port[int(args[args.index("-p") + 1])] = (rate, duration, size)
            output = _mock_iperf_client_json(rate, duration, size)
        elif args[:2] == ["iperf3", "-s"] and "-p" in args:
            port = int(args[args.index("-p") + 1])
            output = lambda: self._mock_server_output(port)  # noqa: E731 - lazy
        else:
            output = ""
        return _MockManagedProcess(host_id, tuple(args), output)

    def _mock_server_output(self, port: int) -> str:
        """The receiver report of the client that reached ``port`` (or none)."""
        client = self._clients_by_port.get(port)
        if client is None:
            return ""   # no client reached this server: no receiver report
        return _mock_iperf_receiver_json(*client, port=port)

    def package_version(self, name: str) -> str:
        """Synthetic installed-package version (environment snapshot).

        Deterministic and labelled: never the version of a package installed
        on the machine running the offline mock.
        """
        return f"{name} offline-mock"

    def read_controller_cpu(self) -> None:
        """No controller process exists offline: no CPU record is written
        (``capture/controller_cpu.json`` is optional for offline runs)."""
        return None

    def read_port_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        """Every port binding's counters (the runner's M6A.1 reader)."""
        return self.read_link_counters(elapsed_s)

    def read_link_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        """Every port binding's counters from the one traffic model (M6A.1).

        ``tx_bytes`` on the upstream port and ``rx_bytes`` on the downstream
        port of each hop of the route INSTALLED at the time (the policy
        loop's route for a dynamic arm), the excess over an egress capacity
        as ``tx_dropped``: the same counters the policy loop reads.
        """
        assert self.plan is not None and self._traffic is not None
        self._last_elapsed_s = float(elapsed_s)
        if self._policy_controller is not None:
            self._policy_controller.advance(self._clock() - elapsed_s, elapsed_s)
        self._traffic.advance_to(float(elapsed_s))
        traffic = self._traffic
        samples = []
        for binding in self.plan.port_bindings:
            name = binding.interface_name
            tx_bytes, rx_bytes = traffic.value(name, "tx_bytes"), traffic.value(name, "rx_bytes")
            samples.append(LinkCounterSample(
                elapsed_s=elapsed_s,
                link_id=binding.link_id,
                endpoints=binding.link_endpoints,
                interface_name=name,
                capacity_bps=binding.capacity_bps,
                tx_bytes=tx_bytes, rx_bytes=rx_bytes,
                tx_packets=tx_bytes // _MOCK_PACKET_BYTES,
                rx_packets=rx_bytes // _MOCK_PACKET_BYTES,
                tx_dropped=traffic.value(name, "tx_dropped"), rx_dropped=0,
            ))
        return tuple(samples)

    def stop(self) -> TeardownReport:
        self.stop_calls += 1
        return TeardownReport(clean=True, leftover_bridges=(), leftover_interfaces=())

    def smoke_test(self, *, controller_events_path, controller_ready_path) -> SmokeTestResult:
        plan = RoutePlan(
            topology_id="smoke", topology_version=1,
            policy_id=POLICY_ID_BASELINE, policy_version=POLICY_VERSION_BASELINE,
            hosts={}, switch_dpids={"s1": 1},
            port_bindings=(), routes={}, flow_rules=(),
        )
        self.start(plan, controller_events_path=controller_events_path,
                   controller_ready_path=controller_ready_path)
        return SmokeTestResult(
            passed=True, controller_connected_switches=(1,), rules_installed=0,
            ping_transmitted=4, ping_received=4, ping_loss_pct=0.0,
            rtt_avg_ms=1.5, teardown_clean=True, detail="offline mock smoke test",
        )

    def _next_monotonic(self) -> float:
        self._monotonic += 0.05
        return self._monotonic


# ---------------------------------------------------------------------------
# Route plan resolution (lazy live imports; deterministic offline fallback)
# ---------------------------------------------------------------------------


def _resolve_route_plan(topology: Topology, route_plan: RoutePlan | None) -> RoutePlan:
    if route_plan is not None:
        return route_plan
    try:
        from mapleleaf.mininet_adapter import build_route_plan  # lazy: Worker 1 module
        return build_route_plan(topology)
    except Exception:
        return _fallback_route_plan(topology)


def _fallback_route_plan(topology: Topology) -> RoutePlan:
    """Deterministic minimal RoutePlan mirroring the documented contract.

    Used only when ``mapleleaf.mininet_adapter`` is unavailable (offline
    dry-runs on ZimaOS) so the runner never needs Mininet to plan a trial.
    """
    hosts = sorted(n.id for n in topology.nodes if n.kind == "host")
    addressing = {
        host_id: HostAddressing(
            node_id=host_id, ip=f"10.10.0.{index}", prefixlen=24,
            mac=f"00:00:00:00:00:{index:02x}",
        )
        for index, host_id in enumerate(hosts, start=1)
    }
    switches = sorted(n.id for n in topology.nodes if n.kind == "switch")
    dpids = {switch_id: index + 1 for index, switch_id in enumerate(switches)}

    bindings: list[SwitchPortBinding] = []
    for switch_id in switches:
        port_no = 1
        for peer in sorted(topology.neighbors(switch_id)):
            link = topology.link(switch_id, peer)
            if link is None:
                continue
            bindings.append(SwitchPortBinding(
                switch_id=switch_id, dpid=dpids[switch_id], port_no=port_no,
                interface_name=f"{switch_id}-eth{port_no}", peer_id=peer,
                peer_kind=topology.node(peer).kind,
                link_endpoints=tuple(sorted((switch_id, peer))),
                capacity_bps=link.capacity_bps, delay_ms=link.delay_ms,
            ))
            port_no += 1

    routes: dict[str, tuple[str, ...]] = {}
    for src in hosts:
        for dst in hosts:
            if src == dst:
                continue
            path = shortest_path(topology, src, dst)
            if path is None:
                raise ValueError(f"host pair {src!r}->{dst!r} is unreachable")
            routes[f"{src}->{dst}"] = path

    rules: list[SwitchFlowRule] = []
    for key, route in sorted(routes.items()):
        src, dst = key.split("->")
        for prev_node, switch_id, next_node in zip(route, route[1:-1], route[2:]):
            in_port = next((b.port_no for b in bindings
                            if b.switch_id == switch_id and b.peer_id == prev_node), None)
            out_port = next((b.port_no for b in bindings
                             if b.switch_id == switch_id and b.peer_id == next_node), None)
            if in_port is None or out_port is None:
                continue
            rules.append(SwitchFlowRule(
                switch_id=switch_id, dpid=dpids[switch_id], priority=100,
                in_port=in_port, eth_dst=addressing[dst].mac,
                ipv4_dst=addressing[dst].ip, out_port=out_port,
                path_src=src, path_dst=dst,
            ))

    return RoutePlan(
        topology_id=topology.topology_id,
        topology_version=topology.schema_version,
        policy_id=POLICY_ID_BASELINE, policy_version=POLICY_VERSION_BASELINE,
        hosts=addressing, switch_dpids=dpids,
        port_bindings=tuple(bindings), routes=routes, flow_rules=tuple(rules),
    )


# ---------------------------------------------------------------------------
# Experiment execution
# ---------------------------------------------------------------------------


def run_smoke_test(
    *,
    backend,
    output_dir: str | os.PathLike[str],
) -> SmokeTestResult:
    """Run the backend smoke test, guaranteeing teardown and writing
    ``smoke_result.json`` into ``output_dir``."""
    output_dir = Path(output_dir)
    raw_dir = output_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    try:
        result = backend.smoke_test(
            controller_events_path=raw_dir / "controller_events.jsonl",
            controller_ready_path=raw_dir / "controller_ready.json",
        )
    except BaseException:
        teardown = backend.stop()
        record = {
            "passed": False,
            "detail": "smoke test raised an exception; teardown was enforced",
            "teardown": teardown.to_dict(),
        }
        (output_dir / "smoke_result.json").write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        raise
    teardown = backend.stop()
    record = result.to_dict()
    record["teardown"] = teardown.to_dict()
    (output_dir / "smoke_result.json").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


#: ``capture/FIXTURE`` description of every run that is not live-mininet.
OFFLINE_FIXTURE_DESCRIPTION = (
    "Offline mock-backend run (offline-dry-run); every metric is simulated or "
    "synthetic, never measured."
)
#: Per-trial capture failures (``capture/capture_errors.jsonl``, one per line).
CAPTURE_ERROR_SCHEMA = "mapleleaf.capture-error-v1"
CAPTURE_ERRORS_REL = "capture/capture_errors.jsonl"
#: Controller CPU overhead (amendment 6.4): ``capture/controller_cpu.json``.
CONTROLLER_CPU_SCHEMA = "mapleleaf.controller-cpu-v1"
CONTROLLER_CPU_REL = "capture/controller_cpu.json"


def installed_package_version(name: str) -> str | None:
    """The installed distribution's version, or ``None`` when not installed."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def write_environment_snapshot_for(run_dir, stage: str, backend) -> Path:
    """Write ``capture/environment_<stage>.json`` through ``backend``'s readers.

    The version probes go through ``backend.run_version_probe`` and the
    files through ``backend.read_environment_text`` (each refused with a
    recorded reason when the backend lacks it).  Package versions come from
    ``backend.package_version`` when the backend has one (the offline mock:
    deterministic, labelled synthetic), else from
    :func:`installed_package_version`.  The ``package_version`` keyword is
    passed only when :func:`mapleleaf.capture_writer.write_environment_snapshot`
    accepts it, so this works before and after that function gained it.
    """
    from mapleleaf import capture_writer

    writer = capture_writer.write_environment_snapshot
    kwargs: dict[str, Any] = {}
    try:
        accepts = "package_version" in inspect.signature(writer).parameters
    except (TypeError, ValueError):  # pragma: no cover - uninspectable callable
        accepts = False
    if accepts:
        kwargs["package_version"] = (getattr(backend, "package_version", None)
                                     or installed_package_version)
    return writer(
        run_dir, stage,
        run_root_command=getattr(backend, "run_version_probe", None) or _no_version_probe,
        read_text=getattr(backend, "read_environment_text", None) or _no_environment_reader,
        **kwargs)


def _no_root_command(argv: Sequence[str], *, timeout_s: float):
    raise RuntimeError("the backend offers no root-namespace command runner (run_root_command)")


def _no_version_probe(argv: Sequence[str], *, timeout_s: float):
    raise RuntimeError("the backend offers no read-only version-probe runner")


def _no_environment_reader(path: str) -> str:
    raise RuntimeError("the backend offers no environment file reader")


class _TrialCapture:
    """The M6A.1 capture of one trial (contract 3.4), through capture_writer.

    Every producer is :mod:`mapleleaf.capture_writer` (worker B's module) fed
    with the backend's injected runners: ``run_root_command`` for the qdisc
    samples (``tc``/``ip`` only), ``run_version_probe`` and
    ``read_environment_text`` for the environment snapshots.  A backend that
    lacks one of them yields recorded errors / unreadable fields, never a
    fabricated value.
    """

    def __init__(self, run_dir: Path, plan: RoutePlan, backend, *, execution_mode: str,
                 poll_interval_s: float, clock: Callable[[], float]) -> None:
        # Lazy: keeps the runner module's own import closure unchanged.
        from mapleleaf import capture_writer
        from mapleleaf.policy_loop import snapshot_interfaces

        self._writer = capture_writer
        self.run_dir = Path(run_dir)
        self.execution_mode = execution_mode
        self.poll_interval_s = float(poll_interval_s)
        self.queue_interfaces = capture_writer.planned_queue_interfaces(plan)
        self.queue_expectations = capture_writer.planned_queue_expectations(plan)
        #: Exactly the interfaces the policy loop reads: every port binding.
        self.planned_interfaces = list(snapshot_interfaces(plan))
        self.nominal_controller_poll_interval_s = float(getattr(
            backend, "controller_poll_interval_s", DEFAULT_CONTROLLER_POLL_INTERVAL_S))
        self._sampler = capture_writer.QdiscSampler(
            self.run_dir, self.queue_interfaces,
            run_root_command=getattr(backend, "run_root_command", None) or _no_root_command,
            monotonic_clock=clock)
        self._backend = backend
        self.errors: list[dict[str, Any]] = []
        self._anchored = False
        self._cpu_start: "tuple[Mapping[str, int], float] | None" = None

    def before_start(self) -> None:
        """Fixture marker (non-live), capture plan and ``before`` snapshot."""
        if self.execution_mode != "live-mininet":
            self._writer.write_fixture_marker(self.run_dir, OFFLINE_FIXTURE_DESCRIPTION)
        self._writer.write_capture_plan(
            self.run_dir,
            queue_ids=list(self.queue_interfaces),
            qdisc_sample_interval_s=self.poll_interval_s,
            layout_version="m6a1",
            planned_interfaces=self.planned_interfaces,
            nominal_controller_poll_interval_s=self.nominal_controller_poll_interval_s,
            queue_expectations=self.queue_expectations,
        )
        write_environment_snapshot_for(self.run_dir, "before", self._backend)

    def anchor(self, *, wall_time_s: float, monotonic_s: float) -> None:
        """Write the clock anchor; exactly once per trial."""
        if self._anchored:
            raise RuntimeError("the clock anchor is written exactly once per trial")
        self._writer.write_clock_anchor(
            self.run_dir, wall_time_s=wall_time_s, monotonic_s=monotonic_s)
        self._anchored = True

    def sample_queues(self, elapsed_s: float) -> None:
        """One qdisc sample of every planned queue; a failure is recorded.

        ``QdiscSampler`` is all-or-nothing, so a failed sample writes no
        partial data; the trial keeps running (its controller, workload and
        probes are unaffected) and the failure makes the capture incomplete.
        """
        try:
            self._sampler.sample()
        except Exception as error:  # noqa: BLE001 - CaptureError or a runner failure
            self._record("qdisc-sample", elapsed_s, error)

    def after_teardown(self) -> None:
        """The ``after`` snapshot; never masks the trial's own outcome."""
        try:
            write_environment_snapshot_for(self.run_dir, "after", self._backend)
        except Exception as error:  # noqa: BLE001 - recorded, never raised from finally
            self._record("environment-after", None, error)

    def controller_cpu(self, stage: str, *, monotonic_s: float, elapsed_s: float) -> None:
        """Sample the controller's CPU time at ``t0`` (``start``) and just
        before teardown (``end``); write ``capture/controller_cpu.json``.

        Amendment 6.4 (controller overhead).  The backend's
        ``read_controller_cpu()`` returns ``{"pid", "clock_ticks_per_s",
        "utime_ticks", "stime_ticks"}`` (the live backend reads
        ``/proc/<pid>/stat``) or ``None`` when there is no controller
        process (the offline mock: no record, which is optional offline).
        A failed read, or an end sample of another process or tick rate,
        is a recorded capture error (never raised: the trial's own outcome
        wins) and no record is written.
        """
        reader = getattr(self._backend, "read_controller_cpu", None)
        if reader is None or (stage == "end" and self._cpu_start is None):
            return
        try:
            sample = reader()
            if sample is None:
                return
            if stage == "start":
                self._cpu_start = (dict(sample), float(monotonic_s))
                return
            start, monotonic_start = self._cpu_start
            for key in ("pid", "clock_ticks_per_s"):
                if sample[key] != start[key]:
                    raise RuntimeError(
                        f"controller {key} changed during the trial: "
                        f"{start[key]!r} -> {sample[key]!r}")
            document = {
                "schema": CONTROLLER_CPU_SCHEMA,
                "pid": int(start["pid"]),
                "clock_ticks_per_s": int(start["clock_ticks_per_s"]),
                "utime_ticks_start": int(start["utime_ticks"]),
                "stime_ticks_start": int(start["stime_ticks"]),
                "utime_ticks_end": int(sample["utime_ticks"]),
                "stime_ticks_end": int(sample["stime_ticks"]),
                "monotonic_start_s": monotonic_start,
                "monotonic_end_s": float(monotonic_s),
            }
            path = self.run_dir / CONTROLLER_CPU_REL
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n",
                            encoding="utf-8")
        except Exception as error:  # noqa: BLE001 - recorded, never raised
            self._record(f"controller-cpu-{stage}", elapsed_s, error)

    def _record(self, stage: str, elapsed_s: float | None, error: Exception) -> None:
        entry = {
            "schema": CAPTURE_ERROR_SCHEMA,
            "stage": stage,
            "elapsed_s": elapsed_s,
            "error": f"{type(error).__name__}: {error}",
        }
        self.errors.append(entry)
        path = self.run_dir / CAPTURE_ERRORS_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")



def _canonical_link_samples(samples: Sequence[LinkCounterSample],
                            plan: RoutePlan | None = None) -> list[LinkCounterSample]:
    """One interface per link for the link-utilisation statistics.

    ``raw/link_counters.jsonl`` may carry every port binding (both ends of a
    core link, as the policy loop reads them); the per-link statistics use
    the interface on the lexically smallest switch endpoint, the live
    backend's canonical choice (``tx`` leaves that switch, ``rx`` arrives
    at it).  Links whose canonical interface is absent keep all samples.
    """
    if plan is None:
        return list(samples)
    canonical: dict[str, tuple[str, str]] = {}
    for binding in plan.port_bindings:
        current = canonical.get(binding.link_id)
        if current is None or binding.switch_id < current[0]:
            canonical[binding.link_id] = (binding.switch_id, binding.interface_name)
    present = {(s.link_id, s.interface_name) for s in samples}
    return [
        s for s in samples
        if s.link_id not in canonical
        or (s.link_id, canonical[s.link_id][1]) not in present
        or s.interface_name == canonical[s.link_id][1]
    ]


def _flow_report(raw_dir: Path, phase_id: str, flow: Mapping[str, Any]):
    """``(source, parsed)`` of one planned flow's iperf3 report (amendment 5.1(1)).

    The RECEIVER report ``raw/iperf3_server_<phase>_<flow>.json`` is the
    source when present; the client report ``raw/iperf3_<phase>_<flow>.json``
    only when it is absent (legacy and historical runs keep no receiver
    report).  ``source`` is the file name used, or ``None`` when neither
    exists or the report does not parse: then every value is ``None``, and
    the phase aggregate becomes null.
    """
    flow_id = flow["flow_id"]
    empty = {"achieved_goodput_bps": None, "loss_percent": None, "jitter_ms": None}
    for name in (f"iperf3_server_{phase_id}_{flow_id}.json", f"iperf3_{phase_id}_{flow_id}.json"):
        path = raw_dir / name
        if not path.is_file():
            continue
        try:
            return name, metrics.parse_iperf3_udp_json(
                path, offered_rate_bps=flow["offered_rate_bps"])
        except metrics.MetricsParseError:
            return None, empty
    return None, empty


def _event_plan(workload: Mapping[str, Any], poll_interval_s: float):
    events: list[tuple[float, int, str, Any]] = []
    trial_duration = float(workload["trial_duration_s"])
    poll_count = int(math.ceil(trial_duration / poll_interval_s))
    for k in range(poll_count + 1):
        events.append((round(k * poll_interval_s, 6), 0, "poll", None))
    for phase in workload["phases"]:
        start_s = float(phase["start_s"])
        prepare_s = max(0.0, start_s - 1.0)
        events.append((prepare_s, 1, "server_prepare", phase))
        events.append((start_s, 2, "phase_start", phase))
        events.append((float(phase["end_s"]), 3, "phase_end", phase))
    events.append((trial_duration, 4, "trial_end", None))
    events.sort(key=lambda item: (item[0], item[1]))
    return events


def run_experiment(
    *,
    topology_path: str,
    seed: int,
    experiment_id: str,
    run_id: str,
    trial_index: int,
    output_dir: str,
    backend,
    route_plan: RoutePlan | None = None,
    execution_mode: str = "live-mininet",
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    probe_interval_s: float = DEFAULT_PROBE_INTERVAL_S,
    routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
    git_commit: str | None = None,
    git_dirty: bool | None = None,
    tools: Mapping[str, str] | None = None,
    clock: Callable[[], float] | None = None,
    sleeper: Callable[[float], None] | None = None,
    policy_engine: str | None = None,
    wall_clock: Callable[[], float] | None = None,
    manifest_notes: str | None = None,
) -> dict[str, Any]:
    """Execute one full trial and write artifacts, summary.json, manifest.json.

    Teardown (``backend.stop()``) is guaranteed via ``try ... finally`` on
    success, exception, or KeyboardInterrupt.  ``clock``/``sleeper`` are
    injectable for deterministic zero-sleep tests.  ``routing_policy``
    selects the conventional (control group) or reactive policy; reactive
    trials additionally record a decision log at ``raw/decision_log.jsonl``.

    M6A.1: with a ``policy_engine`` spec (``"package.module:factory"``)
    ``routing_policy`` may be any other policy ID; the backend's controller
    loads that engine.  Every dynamic trial (reactive or external engine) is
    verified by :func:`mapleleaf.policy_loop.verify_dynamic_execution`
    (decision log, poll log ``raw/controller_polls.jsonl``, coverage and
    flow-mod corroboration), recorded in ``policy_verification.json``.  A
    trial whose teardown is not clean is never verified.

    M6A.1 capture wiring (contract 3.4): before the backend starts, the
    capture plan (``layout_version`` ``m6a1``) and the ``before``
    environment snapshot are written; at the trial origin ``t0`` the wall
    and monotonic clocks are read together and the clock anchor is written
    once (``t0`` is also the origin of the poll elapsed times, of the probe
    phase assignment, and lies in the policy loop's monotonic clock domain);
    at every poll the planned egress queues are sampled through the
    backend's ``run_root_command``; the iperf3 server (receiver) JSON is
    kept as ``raw/iperf3_server_<phase>_<flow>.json``; after teardown the
    ``after`` environment snapshot is written.  A run that is not
    ``live-mininet`` gets the synthetic fixture marker.  A failed qdisc
    sample (``CaptureError``) does not stop the trial: it is recorded in
    ``capture/capture_errors.jsonl`` and in the result's ``capture_errors``,
    and such a capture is incomplete.  ``wall_clock`` defaults to the
    clock's paired ``.wall`` reading when it has one, else ``time.time``.

    M6A.1 review fixes:

    * ``raw/link_counters.jsonl`` carries every port binding when the
      backend offers ``read_port_counters`` (tx and rx of both ends of each
      core link: the capture plan's ``planned_interfaces``); the per-link
      summary statistics still use exactly one canonical interface per link
      (:func:`_canonical_link_samples`);
    * per-flow goodput, loss and jitter come from the RECEIVER report
      ``raw/iperf3_server_<phase>_<flow>.json``, the client report only when
      there is none; a planned flow without a usable report makes its
      phase aggregate null, so the baseline checks fail (amendment 5.1(1));
      ``flow_report_sources`` in the result names each flow's source;
    * ``route_change_count`` counts only ``switch-route`` records strictly
      inside ``(t0, t0 + trial_duration_s)``; ``static_route_retained`` and
      the conventional arm's verification count only route-carrying
      flow-mods inside that window (amendment 5.1(3));
    * the backend's ``read_controller_cpu()`` is sampled at ``t0`` and just
      before teardown into ``capture/controller_cpu.json`` (amendment 6.4);
    * ``manifest_notes`` is appended to the manifest's provenance notes
      (the trial script stamps the declared purpose there).
    """
    external_engine = _check_routing_policy(routing_policy, policy_engine)
    if execution_mode not in metrics.EXECUTION_MODES:
        raise ValueError(f"execution_mode must be one of {metrics.EXECUTION_MODES}")
    topology = load_topology(topology_path)
    plan = _resolve_route_plan(topology, route_plan)
    configured_policy_id = _configured_policy_id(routing_policy, plan)
    expected_route = shortest_path(topology, ENDPOINT_SRC, ENDPOINT_DST)
    if expected_route is None:
        raise ValueError(
            f"no route between {ENDPOINT_SRC!r} and {ENDPOINT_DST!r} in {topology_path!r}"
        )
    bottleneck_capacity = None
    bottleneck_link_id = None
    for u, v in zip(expected_route, expected_route[1:]):
        link = topology.link(u, v)
        if link is None:
            raise ValueError(f"missing link {u!r}-{v!r} along expected route")
        if bottleneck_capacity is None or link.capacity_bps < bottleneck_capacity:
            bottleneck_capacity = link.capacity_bps
            bottleneck_link_id = f"{min(u, v)}-{max(u, v)}"

    workload = generate_workload(seed, bottleneck_bps=bottleneck_capacity)
    output_dir = Path(output_dir)
    raw_dir = output_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    workload_path = output_dir / "workload.json"
    route_plan_path = output_dir / "route_plan.json"
    write_workload(workload_path, workload)
    route_plan_path.write_text(
        json.dumps(plan.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if wall_clock is None:
        wall_clock = getattr(clock, "wall", None) or time.time
    clock = clock if clock is not None else time.monotonic
    sleeper = sleeper if sleeper is not None else time.sleep
    capture = _TrialCapture(output_dir, plan, backend, execution_mode=execution_mode,
                            poll_interval_s=poll_interval_s, clock=clock)
    capture.before_start()
    events_file = raw_dir / "controller_events.jsonl"
    ready_file = raw_dir / "controller_ready.json"
    ping_log_path = raw_dir / "ping.log"
    counters_path = raw_dir / "link_counters.jsonl"
    decision_log_file = raw_dir / "decision_log.jsonl"
    poll_log_file = raw_dir / CONTROLLER_POLL_LOG_FILENAME
    dynamic = routing_policy != ROUTING_POLICY_CONVENTIONAL

    teardown_report: TeardownReport | None = None
    observed: list[dict[str, Any]] = []
    # M6A.1 finding 1: every port binding (both ends of each core link) is
    # recorded when the backend can read it; the per-link statistics below
    # keep exactly one canonical interface per link.
    read_counters = (getattr(backend, "read_port_counters", None)
                     or backend.read_link_counters)
    started = False
    t0 = clock()
    try:
        start_kwargs = {}
        if routing_policy == ROUTING_POLICY_REACTIVE:
            # Unchanged call: backends derive the poll log beside the
            # decision log (raw/controller_polls.jsonl).
            start_kwargs = {
                "routing_policy": ROUTING_POLICY_REACTIVE,
                "decision_log_path": decision_log_file,
            }
        elif external_engine:
            start_kwargs = {
                "routing_policy": routing_policy,
                "decision_log_path": decision_log_file,
                "policy_engine": policy_engine,
                "poll_log_path": poll_log_file,
            }
        backend.start(
            plan,
            controller_events_path=events_file,
            controller_ready_path=ready_file,
            **start_kwargs,
        )
        backend.wait_for_switches()
        # The shared trial origin: both clocks read together, anchored once.
        t0 = clock()
        t0_epoch = wall_clock()
        capture.anchor(wall_time_s=t0_epoch, monotonic_s=t0)
        started = True
        capture.controller_cpu("start", monotonic_s=t0, elapsed_s=0.0)

        dst_ip = plan.hosts[ENDPOINT_DST].ip
        ping_proc = backend.start_host_process(
            ENDPOINT_SRC, ["ping", "-n", "-i", str(probe_interval_s), "-D", dst_ip])

        client_procs: dict[tuple[str, str], Any] = {}
        server_procs: dict[tuple[str, str], Any] = {}
        #: The flow each iperf3 server (receiver) serves, by (phase, port).
        server_flows: dict[tuple[str, str], str] = {}

        with open(counters_path, "w", encoding="utf-8") as counters_fh:
            def wait_until(target_s: float) -> None:
                while True:
                    now = clock() - t0
                    if now >= target_s - 1e-9:
                        return
                    sleeper(target_s - now)

            for event_time, _, kind, payload in _event_plan(workload, poll_interval_s):
                wait_until(event_time)
                if kind == "poll":
                    elapsed_s = clock() - t0
                    for sample in read_counters(elapsed_s):
                        counters_fh.write(json.dumps(sample.to_dict()) + "\n")
                    counters_fh.flush()
                    capture.sample_queues(elapsed_s)
                elif kind == "server_prepare":
                    phase_id = payload["phase_id"]
                    for flow in payload["flows"]:
                        skey = (phase_id, str(flow["dst_port"]))
                        server_flows.setdefault(skey, flow["flow_id"])
                        if skey not in server_procs:
                            server_procs[skey] = backend.start_host_process(
                                ENDPOINT_DST,
                                ["iperf3", "-s", "-p", str(flow["dst_port"]), "-1", "-J"],
                            )
                elif kind == "phase_start":
                    phase_id = payload["phase_id"]
                    for flow in payload["flows"]:
                        skey = (phase_id, str(flow["dst_port"]))
                        server_flows.setdefault(skey, flow["flow_id"])
                        if skey not in server_procs:
                            server_procs[skey] = backend.start_host_process(
                                ENDPOINT_DST,
                                ["iperf3", "-s", "-p", str(flow["dst_port"]), "-1", "-J"],
                            )
                        client_command = [
                            "iperf3", "-u", "-c", dst_ip,
                            "-p", str(flow["dst_port"]),
                            "-b", str(flow["offered_rate_bps"]),
                            "-l", str(flow["packet_size_bytes"]),
                            "-t", str(payload["duration_s"]), "-J",
                        ]
                        key = (phase_id, flow["flow_id"])
                        client_procs[key] = backend.start_host_process(ENDPOINT_SRC, client_command)
                        observed.append({
                            "kind": "client_start", "phase_id": phase_id,
                            "flow_id": flow["flow_id"],
                            "planned_s": event_time, "observed_s": clock() - t0,
                        })
                elif kind == "phase_end":
                    phase_id = payload["phase_id"]
                    for key, proc in list(client_procs.items()):
                        if key[0] != phase_id:
                            continue
                        try:
                            result = proc.wait(timeout_s=15.0)
                        except subprocess.TimeoutExpired:
                            proc.terminate()
                            result = proc.wait(timeout_s=5.0)
                        (raw_dir / f"iperf3_{key[0]}_{key[1]}.json").write_text(
                            result.stdout, encoding="utf-8")
                        client_procs.pop(key)
                        observed.append({
                            "kind": "client_end", "phase_id": phase_id,
                            "flow_id": key[1],
                            "planned_s": event_time, "observed_s": clock() - t0,
                        })
                    for skey in [k for k in list(server_procs) if k[0] == phase_id]:
                        sproc = server_procs.pop(skey)
                        server_result = None
                        try:
                            server_result = sproc.wait(timeout_s=5.0)
                        except subprocess.TimeoutExpired:
                            sproc.terminate()
                            try:
                                server_result = sproc.wait(timeout_s=2.0)
                            except subprocess.TimeoutExpired:
                                sproc.kill()
                        # M6A.1 decision 5: keep the receiver's own report.
                        # An empty report is not written: the collector then
                        # names the missing receiver report explicitly.
                        if server_result is not None and server_result.stdout:
                            (raw_dir / f"iperf3_server_{phase_id}_"
                             f"{server_flows[skey]}.json").write_text(
                                server_result.stdout, encoding="utf-8")
                elif kind == "trial_end":
                    ping_proc.terminate()
                    try:
                        ping_result = ping_proc.wait(timeout_s=5.0)
                    except subprocess.TimeoutExpired:
                        ping_proc.kill()
                        ping_result = ping_proc.wait(timeout_s=2.0)
                    ping_log_path.write_text(ping_result.stdout, encoding="utf-8")
    finally:
        if started:
            # Just before teardown: the controller is still running.
            now = clock()
            capture.controller_cpu("end", monotonic_s=now, elapsed_s=now - t0)
        teardown_report = backend.stop()
        capture.after_teardown()

    # -- Post-processing: parse artifacts into the summary -------------------
    phase_windows = [
        {"phase_id": p["phase_id"], "start_s": p["start_s"], "end_s": p["end_s"]}
        for p in workload["phases"]
    ]
    ping_result = metrics.parse_ping_output(
        ping_log_path.read_text(encoding="utf-8"),
        phase_windows=phase_windows,
        probe_interval_s=probe_interval_s,
        run_start_epoch_s=t0_epoch,
    )
    link_utilization = metrics.compute_link_utilization(
        _canonical_link_samples(metrics.parse_link_counters_jsonl(counters_path), plan),
        phase_windows)

    phases_block: dict[str, dict[str, Any]] = {}
    flow_report_sources: dict[str, dict[str, str | None]] = {}
    for phase in workload["phases"]:
        phase_id = phase["phase_id"]
        flows = []
        for flow in phase["flows"]:
            source, parsed = _flow_report(raw_dir, phase_id, flow)
            flow_report_sources.setdefault(phase_id, {})[flow["flow_id"]] = source
            flows.append({
                "flow_id": flow["flow_id"],
                "offered_rate_bps": flow["offered_rate_bps"],
                "measured_goodput_bps": parsed["achieved_goodput_bps"],
                "loss_pct": parsed["loss_percent"],
                "jitter_ms": parsed["jitter_ms"],
            })
        # Amendment 5.1(1): the phase aggregate needs a report for EVERY
        # planned flow; one missing value makes it null (never a silent
        # mean over the flows that happen to have one).
        goodputs = [f["measured_goodput_bps"] for f in flows]
        losses = [f["loss_pct"] for f in flows]
        complete_goodput = all(value is not None for value in goodputs)
        complete_loss = all(value is not None for value in losses)
        phases_block[phase_id] = {
            "flows": flows,
            "aggregate": {
                "offered_rate_bps": phase["total_offered_rate_bps"],
                "goodput_bps": (sequential_float_sum(goodputs)
                                if goodputs and complete_goodput else None),
                "loss_pct": (sequential_float_sum(losses) / len(losses)
                             if losses and complete_loss else None),
            },
            "probe_rtt": ping_result["phases"].get(phase_id),
            "links": link_utilization.get(phase_id, {}),
        }

    controller_events = (metrics.parse_controller_events_jsonl(events_file)
                         if events_file.exists() else [])
    controller_summary = metrics.summarize_controller_events(controller_events, t0)
    # M6A.1 finding 5(c): the static route is retained when no route-carrying
    # flow-mod lies strictly inside (t0, t0 + trial_duration_s) (amendment
    # 5.1(3)); initial setup and teardown rules never count against it.
    # ``mid_trial_rule_changes`` stays the metrics count (any rule event
    # after t0, teardown included) as a diagnostic.
    from mapleleaf.policy_loop import in_trial_route_flow_mods, snapshot_interfaces

    in_trial_route_mods = len(in_trial_route_flow_mods(
        controller_events, trial_start_monotonic_s=t0,
        trial_duration_s=float(workload["trial_duration_s"])))
    controller_summary["static_route_retained"] = (
        in_trial_route_mods == 0
        and controller_summary["total_rule_changes"] > 0
    )

    teardown_dict = teardown_report.to_dict()

    uncongested = phases_block["uncongested"]["aggregate"]
    congested = phases_block["congested"]["aggregate"]
    bottleneck_stats = phases_block["congested"]["links"].get(bottleneck_link_id, {})
    baseline_checks = {
        "uncongested_delivered": bool(
            uncongested["goodput_bps"] is not None
            and (uncongested["loss_pct"] or 0) <= 5.0
            and uncongested["goodput_bps"] >= 0.9 * uncongested["offered_rate_bps"]
        ),
        "congested_bottleneck_confirmed": bool(
            congested["offered_rate_bps"] > bottleneck_capacity
            and congested["goodput_bps"] is not None
            and congested["goodput_bps"] <= 1.05 * bottleneck_capacity
            and (bottleneck_stats.get("utilization_ratio") or 0) >= 0.5
        ),
        "static_route_retained": controller_summary["static_route_retained"],
        "teardown_clean": bool(teardown_dict["clean"]),
    }

    # M3.1: distinguish configured policy from observed execution.
    # M5D: the configured routing policy is the single identity written to the
    # summary, the execution record and the manifest.  ``route_plan.json`` is
    # the static initial-forwarding plan (always built by the shortest-path
    # planner); it stays fingerprinted provenance, never the policy identity.
    decision_summary = None
    verification = None
    controller_policy = _controller_policy_id(backend)
    if dynamic:
        # M6A.1 decision 2: one rule for every dynamic arm.
        from mapleleaf.policy_loop import verify_dynamic_execution

        verification = verify_dynamic_execution(
            policy_id=configured_policy_id,
            decision_log_path=decision_log_file,
            poll_log_path=poll_log_file,
            controller_events=controller_events,
            trial_start_monotonic_s=t0,
            trial_duration_s=float(workload["trial_duration_s"]),
            controller_policy_id=controller_policy,
            planned_interfaces=snapshot_interfaces(plan),
            switch_ids=plan.switch_dpids,
        )
        verification["teardown_clean"] = bool(teardown_dict["clean"])
        if not teardown_dict["clean"]:
            verification["reasons"].append("teardown was not clean")
            verification["verified"] = False
        decision_summary = _summarize_decision_log(decision_log_file, strict=False)
        execution_verified = verification["verified"]
    else:
        execution_verified = _policy_execution_verified(
            routing_policy, decision_summary,
            {"mid_trial_rule_changes": in_trial_route_mods,
             "total_rule_changes": controller_summary["total_rule_changes"]},
        ) and bool(teardown_dict["clean"]) and controller_policy in (
            None, configured_policy_id)
    policy_execution = {
        "configured_policy": configured_policy_id,
        "execution_verified": execution_verified,
        # M6A.1 finding 5(a): only switch-route records strictly inside the
        # trial are route changes; the verifier counts them.
        "route_change_count": (
            verification["route_change_count"] if verification is not None else 0
        ),
        "decision_record_count": (
            decision_summary.decision_count if decision_summary else 0
        ),
    }

    summary = metrics.build_summary(
        execution_mode=execution_mode,
        experiment_id=experiment_id,
        run_id=run_id,
        trial_index=trial_index,
        topology_id=topology.topology_id,
        workload_id=workload["workload_id"],
        seed=seed,
        policy_id=configured_policy_id,
        policy_version=plan.policy_version,
        expected_route=expected_route,
        bottleneck_link_id=bottleneck_link_id,
        bottleneck_capacity_bps=bottleneck_capacity,
        link_poll_interval_s=poll_interval_s,
        probe_interval_s=probe_interval_s,
        phases=phases_block,
        controller=controller_summary,
        teardown={k: teardown_dict[k] for k in ("clean", "leftover_bridges", "leftover_interfaces")},
        baseline_checks=baseline_checks,
    )
    summary["policy_execution"] = policy_execution
    metrics.validate_summary(summary)
    metrics.write_summary(output_dir / "summary.json", summary)

    commit, dirty = probe_git_state(_REPO_ROOT, commit=git_commit, dirty=git_dirty)
    if not _GIT_COMMIT_RE.fullmatch(commit):
        raise RuntimeError(
            f"unable to determine a valid git commit (got {commit!r}); "
            "pass git_commit explicitly"
        )

    artifact_paths = [workload_path, output_dir / "route_plan.json", output_dir / "summary.json"]
    if verification is not None:
        verification_path = output_dir / "policy_verification.json"
        verification_path.write_text(
            json.dumps(verification, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        artifact_paths.append(verification_path)
    artifact_paths += [raw_dir / name for name in sorted(p.name for p in raw_dir.iterdir())]
    # The M6A.1 capture/ files are NOT manifest artifacts: the M5B provenance
    # audit resolves only top-level and raw/ paths, and the capture is
    # collected and validated separately (mapleleaf.measurement_collection).
    manifest = build_manifest(
        experiment_id=experiment_id,
        run_id=run_id,
        trial_index=trial_index,
        git_commit=commit,
        git_dirty=dirty,
        topology_id=topology.topology_id,
        topology_version=topology.schema_version,
        topology_path=topology_path,
        workload=workload,
        workload_path=workload_path,
        policy_id=configured_policy_id,
        policy_version=plan.policy_version,
        observed_route_changes=policy_execution["route_change_count"],
        execution_verified=policy_execution["execution_verified"],
        runner=f"mapleleaf-runner:{execution_mode}",
        tools=probe_tool_versions(tools),
        config_paths=(route_plan_path,),
        artifact_paths=artifact_paths,
        notes=(_route_plan_note(plan) if manifest_notes is None
               else f"{_route_plan_note(plan)}; {manifest_notes}"),
    )
    validate_manifest(manifest)
    _check_policy_identity(summary, policy_execution, manifest,
                           routing_policy=routing_policy)
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    return {
        "output_dir": str(output_dir),
        "summary_path": str(output_dir / "summary.json"),
        "manifest_path": str(output_dir / "manifest.json"),
        "summary": summary,
        "manifest": manifest,
        "teardown": teardown_dict,
        "observed_schedule": observed,
        "policy_execution": policy_execution,
        "policy_verification": verification,
        "capture_errors": list(capture.errors),
        "flow_report_sources": flow_report_sources,
    }


# ---------------------------------------------------------------------------
# Canonical CLI
# ---------------------------------------------------------------------------

def _summarize_decision_log(decision_log_file: Path, *, strict: bool = True):
    """Read and summarize the trial's decision log; None when absent/empty.

    With ``strict=False`` an invalid log also gives None (the dynamic-arm
    verification already reports it and the trial is unverified).
    """
    if not decision_log_file.exists():
        return None
    from mapleleaf import decision_log

    try:
        records = decision_log.read_decision_log(decision_log_file)
    except decision_log.DecisionLogError:
        if strict:
            raise
        return None
    return decision_log.summarize_decisions(records) if records else None


_POLICY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*$")


def _check_routing_policy(routing_policy: str, policy_engine: str | None) -> bool:
    """Validate the configured policy; True when an external engine runs it.

    Conventional and reactive are built in and take no engine spec.  Any
    other policy ID needs ``policy_engine`` (``"package.module:factory"``);
    without one it is an unknown routing policy.  Raises ``ValueError``
    before any output or backend exists.
    """
    if routing_policy in (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE):
        if policy_engine is not None:
            raise ValueError(
                f"routing policy {routing_policy!r} is built in; it takes no policy_engine")
        return False
    if policy_engine is None:
        raise ValueError(
            f"unknown routing policy: {routing_policy!r} (a policy other than "
            f"{ROUTING_POLICY_CONVENTIONAL!r} or {ROUTING_POLICY_REACTIVE!r} needs a "
            "policy_engine spec)")
    if not isinstance(routing_policy, str) or not _POLICY_ID_RE.fullmatch(routing_policy):
        raise ValueError(f"invalid routing policy id {routing_policy!r}")
    from mapleleaf.policy_loop import parse_engine_spec

    parse_engine_spec(policy_engine)
    return True


def _controller_policy_id(backend) -> str | None:
    """The policy the backend configured its controller with, when it says."""
    env = getattr(backend, "controller_env", None)
    if isinstance(env, Mapping):
        value = env.get(ENV_ROUTING_POLICY)
        return None if value is None else str(value)
    return None


def _configured_policy_id(routing_policy: str, plan: RoutePlan) -> str:
    """The configured routing policy is the run's policy identity.

    The static route plan is always built by the shortest-path planner, so its
    ``policy_id`` names the initial forwarding plan.  Every routing policy
    starts from that same static plan (M5E finding 4): a supplied plan built
    by any other planner is rejected whatever the configured policy, before
    the caller creates an output directory or starts a backend.  The run is
    then identified by its configured policy.
    """
    if plan.policy_id != POLICY_ID_BASELINE:
        raise ValueError(
            f"route plan policy {plan.policy_id!r} does not match the configured "
            f"static shortest-path planner {POLICY_ID_BASELINE!r} required for "
            f"routing policy {routing_policy!r}"
        )
    return routing_policy


def _route_plan_note(plan: RoutePlan) -> str:
    return (
        "route_plan.json is static initial-forwarding provenance built by "
        f"{plan.policy_id!r} version {plan.policy_version}; policy.policy_id is "
        "the configured routing policy"
    )


def _check_policy_identity(
    summary: Mapping[str, Any], policy_execution: Mapping[str, Any],
    manifest: Mapping[str, Any], *, routing_policy: str | None = None,
) -> None:
    """Runner configuration, summary, execution record and manifest name one
    policy.  The controller environment, decision records and poll log are
    external evidence: their identity is part of the execution verification
    (a mismatch leaves the trial unverified)."""
    identities = {
        "summary.policy_id": summary["policy_id"],
        "policy_execution.configured_policy": policy_execution["configured_policy"],
        "manifest.policy.policy_id": manifest["policy"]["policy_id"],
    }
    if routing_policy is not None:
        identities["runner.routing_policy"] = routing_policy
    if len(set(identities.values())) != 1:
        raise RuntimeError(f"policy identity disagrees across run records: {identities}")
    if manifest["policy"]["policy_version"] != summary["policy_version"]:
        raise RuntimeError("policy_version disagrees between summary and manifest")


def _policy_execution_verified(
    routing_policy: str, decision_summary, controller_summary: Mapping[str, Any]
) -> bool:
    """A reactive trial is *executed* only when decision records exist and
    corroborating mid-trial rule changes were observed; the conventional
    control group is verified by its static behaviour."""
    if routing_policy != ROUTING_POLICY_REACTIVE:
        return bool(
            controller_summary["mid_trial_rule_changes"] == 0
            and controller_summary["total_rule_changes"] > 0
        )
    if decision_summary is None or decision_summary.decision_count == 0:
        return False
    return controller_summary["mid_trial_rule_changes"] > 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m mapleleaf.runner",
        description="Run MapleLeaf M2B emulation trials or compare trial summaries.",
    )
    parser.add_argument("--mode", choices=("offline", "live"), default="offline",
                        help="offline dry-run (mock backend) or live Mininet emulation")
    parser.add_argument("--smoke-test", action="store_true",
                        help="run the backend smoke test instead of a full trial")
    parser.add_argument("--topology", help="path to the topology JSON file")
    parser.add_argument("--policy", choices=("conventional", "reactive"), default="conventional",
                        help="routing policy: conventional (control group) or reactive (M3)")
    parser.add_argument("--policy-id", default=None,
                        help="external routing policy ID (M6A.1); requires --policy-engine")
    parser.add_argument("--policy-engine", default=None, metavar="MODULE:FACTORY",
                        help="engine spec 'package.module:factory' for --policy-id")
    parser.add_argument("--seed", type=int, help="workload seed")
    parser.add_argument("--experiment-id", default="m2b-baseline")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--trial-index", type=int, default=1)
    parser.add_argument("--output-dir", default="artifacts/run")
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL_S)
    parser.add_argument("--probe-interval", type=float, default=DEFAULT_PROBE_INTERVAL_S)
    parser.add_argument("--git-commit", default=None,
                        help="override the probed git commit")
    parser.add_argument("--compare", nargs=2, metavar=("SUMMARY_A", "SUMMARY_B"),
                        help="compare two trial summaries and report variability")
    return parser


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"error: {message}")


def _load_live_backend():
    """Lazily import the Mininet backend (Worker 1 module), with a clear error."""
    try:
        from mapleleaf.mininet_adapter import MininetBackend
    except Exception as error:  # ImportError or Mininet/OVS import failure
        raise SystemExit(
            "live mode requires the Mininet backend (mapleleaf/mininet_adapter.py) "
            f"with Mininet and Open vSwitch installed; import failed: {error}"
        ) from error
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0:
        raise SystemExit("live mode requires root privileges to create Mininet namespaces")
    return MininetBackend()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if args.compare:
        from mapleleaf import metrics as metrics_module
        summary_a = metrics_module.read_summary(args.compare[0])
        summary_b = metrics_module.read_summary(args.compare[1])
        comparison = metrics_module.compare_summaries(summary_a, summary_b)
        print(json.dumps(comparison, indent=2, sort_keys=True))
        return 0 if comparison["matches"] else 1

    if args.mode == "live":
        backend = _load_live_backend()
        execution_mode = "live-mininet"
    else:
        backend = OfflineMockBackend()
        execution_mode = "offline-dry-run"

    if args.smoke_test:
        result = run_smoke_test(backend=backend, output_dir=args.output_dir)
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
        return 0 if result.passed else 1

    _require(args.topology is not None, "--topology is required for a trial")
    _require(args.seed is not None, "--seed is required for a trial")
    run_id = args.run_id or f"m2b-run-{args.trial_index:03d}"
    _require((args.policy_id is None) == (args.policy_engine is None),
             "--policy-id and --policy-engine must be given together")
    if args.policy_id is not None:
        _require(args.policy == "conventional",
                 "--policy-id selects the policy; do not combine it with --policy")
        routing_policy = args.policy_id
    else:
        routing_policy = (
            ROUTING_POLICY_REACTIVE if args.policy == "reactive"
            else ROUTING_POLICY_CONVENTIONAL
        )
    try:
        result = run_experiment(
            topology_path=args.topology,
            seed=args.seed,
            experiment_id=args.experiment_id,
            run_id=run_id,
            trial_index=args.trial_index,
            output_dir=args.output_dir,
            backend=backend,
            execution_mode=execution_mode,
            poll_interval_s=args.poll_interval,
            probe_interval_s=args.probe_interval,
            routing_policy=routing_policy,
            git_commit=args.git_commit,
            policy_engine=args.policy_engine,
        )
    except Exception as error:  # noqa: BLE001 - a failed trial never verifies
        print(f"ERROR: {routing_policy} trial FAILED: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 1
    pe = result["policy_execution"]
    if not pe["execution_verified"]:
        target = {ROUTING_POLICY_REACTIVE: "reactive",
                  ROUTING_POLICY_CONVENTIONAL: "conventional"}.get(routing_policy,
                                                                    routing_policy)
        print(
            f"ERROR: {target} trial UNVERIFIED: observed execution does not "
            f"corroborate the configured policy (route changes: "
            f"{pe['route_change_count']}, decision records: "
            f"{pe['decision_record_count']}). The trial is marked "
            "execution_verified=false and must not be reported as a "
            "successful result.",
            file=sys.stderr,
        )
        exit_code = 1
    else:
        exit_code = 0
    print(json.dumps({
        "output_dir": result["output_dir"],
        "summary_path": result["summary_path"],
        "manifest_path": result["manifest_path"],
    }, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
