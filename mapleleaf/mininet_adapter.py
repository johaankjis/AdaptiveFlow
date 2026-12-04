"""MapleLeaf M2B Mininet adapter: deterministic route planner + live backend.

Offline (standard library only, no root):

* :func:`build_route_plan` turns a validated :class:`~mapleleaf.topology.Topology`
  into a deterministic :class:`~mapleleaf.emulation_contracts.RoutePlan`
  (host IP/MAC, switch DPIDs, OpenFlow port bindings, shortest-path routes,
  exact-match flow rules).
* :func:`link_spec_for_mininet`, :func:`parse_sysfs_counters`,
  :func:`parse_ping_output`, :func:`parse_ovs_list_br`,
  :func:`check_teardown_hygiene` and friends are pure helpers.

Live (Ubuntu 24.04 + root + Mininet 2.3 + Open vSwitch + OS-Ken):

* :class:`MininetBackend` implements
  :class:`~mapleleaf.emulation_contracts.EmulationBackend`.  Mininet is
  imported lazily inside :meth:`MininetBackend.start` only, so importing this
  module never requires Mininet.

Isolation guarantees enforced by the backend: the controller must be a
loopback address, every host address must lie in the private
``10.10.0.0/24`` Mininet subnet, no NAT / root-namespace host is ever added,
no physical NIC is attached to any bridge, and the backend refuses to start
if any bridge or interface name it would create already exists (so teardown
only ever removes objects it created).
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from mapleleaf.controller import (
    BaselineRuleEngine,
    read_controller_events,
    read_ready_marker,
    summarize_controller_events,
)
from mapleleaf.emulation_contracts import (
    DEFAULT_CONTROLLER_HOST,
    DEFAULT_CONTROLLER_PORT,
    DEFAULT_SUBNET_PREFIX,
    ENV_CONTROLLER_EVENTS,
    ENV_CONTROLLER_PLAN,
    ENV_CONTROLLER_POLLS,
    ENV_CONTROLLER_READY,
    ENV_DECISION_LOG,
    ENV_POLICY_ENGINE,
    ENV_ROUTING_POLICY,
    POLICY_ID_BASELINE,
    ROOT_COMMAND_ALLOWLIST,
    POLICY_VERSION_BASELINE,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    HostAddressing,
    HostCommandResult,
    LinkCounterSample,
    RoutePlan,
    SmokeTestResult,
    SwitchFlowRule,
    SwitchPortBinding,
    TeardownReport,
)
from mapleleaf.routing import shortest_path
from mapleleaf.topology import Topology, parse_topology

__all__ = [
    "CONTROLLER_PLAN_FILENAME",
    "FLOW_PRIORITY",
    "HOST_PREFIXLEN",
    "IFNAMSIZ_MAX",
    "MininetBackend",
    "PingStats",
    "SYSFS_COUNTER_FIELDS",
    "build_controller_command",
    "build_controller_env",
    "build_controller_plan_document",
    "build_route_plan",
    "candidate_route_plans",
    "check_environment_path",
    "check_root_command",
    "check_version_probe",
    "canonical_link_interfaces",
    "check_teardown_hygiene",
    "find_name_conflicts",
    "format_dpid",
    "host_interface_names",
    "host_mac",
    "link_spec_for_mininet",
    "owned_bridge_names",
    "owned_interface_names",
    "parse_ovs_list_br",
    "parse_ping_output",
    "parse_proc_stat_cpu",
    "parse_sysfs_counters",
    "read_sysfs_counters",
    "resolve_controller_launcher",
    "resolve_osken_bin",
    "route_key",
    "smoke_test_topology",
    "validate_plan_isolation",
    "write_controller_plan_document",
]

FLOW_PRIORITY = 100
HOST_PREFIXLEN = 24
IFNAMSIZ_MAX = 15  # Linux interface names are at most 15 visible characters
SYSFS_COUNTER_FIELDS = (
    "tx_bytes",
    "rx_bytes",
    "tx_packets",
    "rx_packets",
    "tx_dropped",
    "rx_dropped",
)
_ISOLATED_SUBNET = ipaddress.IPv4Network(f"{DEFAULT_SUBNET_PREFIX}.0/{HOST_PREFIXLEN}")
_REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Deterministic route planning (pure Python)
# ---------------------------------------------------------------------------


def route_key(src: str, dst: str) -> str:
    """Key used in ``RoutePlan.routes`` for the ordered host pair."""
    return f"{src}->{dst}"


def host_mac(index: int) -> str:
    """1-based host index -> ``00:00:00:00:00:01`` style locally unique MAC."""
    if not 0 < index < 1 << 48:
        raise ValueError(f"host index {index} out of range")
    raw = f"{index:012x}"
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def format_dpid(dpid: int) -> str:
    """Mininet/OVS DPID string: 16 hex digits."""
    if not 0 < dpid < 1 << 64:
        raise ValueError(f"DPID {dpid} out of range")
    return f"{dpid:016x}"


def link_spec_for_mininet(link: Any) -> dict[str, Any]:
    """TCLink parameters for a link-like object (``capacity_bps``, ``delay_ms``)."""
    return {
        "bw": link.capacity_bps / 1_000_000,
        "delay": f"{link.delay_ms}ms",
        "use_htb": True,
    }


def build_route_plan(
    topology: Topology,
    *,
    policy_id: str = POLICY_ID_BASELINE,
    policy_version: int = POLICY_VERSION_BASELINE,
) -> RoutePlan:
    """Compile a deterministic RoutePlan for ``topology``.

    Raises ``ValueError`` when the topology cannot be emulated as a static
    exact-match baseline: a host without exactly one link, a host-to-host
    link, too many hosts for the isolated /24, an interface name longer than
    the Linux limit, or any unreachable ordered host pair.
    """
    host_ids = sorted(n.id for n in topology.nodes if n.kind == "host")
    switch_ids = sorted(n.id for n in topology.nodes if n.kind == "switch")

    if len(host_ids) > 254:
        raise ValueError(
            f"{len(host_ids)} hosts do not fit in {_ISOLATED_SUBNET} (max 254)"
        )
    for link in topology.links:
        kinds = {topology.node(link.a).kind, topology.node(link.b).kind}
        if kinds == {"host"}:
            raise ValueError(
                f"host-to-host link {link.a}-{link.b} is not supported; "
                "hosts must attach to a switch"
            )
    for hid in host_ids:
        degree = len(topology.neighbors(hid))
        if degree != 1:
            raise ValueError(
                f"host {hid} has {degree} links; each host needs exactly one"
            )

    hosts = {
        hid: HostAddressing(
            node_id=hid,
            ip=str(_ISOLATED_SUBNET.network_address + i),
            prefixlen=HOST_PREFIXLEN,
            mac=host_mac(i),
        )
        for i, hid in enumerate(host_ids, start=1)
    }
    switch_dpids = {sid: i for i, sid in enumerate(switch_ids, start=1)}

    bindings: list[SwitchPortBinding] = []
    port_of: dict[tuple[str, str], int] = {}
    for sid in switch_ids:
        for port_no, peer in enumerate(topology.neighbors(sid), start=1):
            link = topology.link(sid, peer)
            assert link is not None
            ifname = f"{sid}-eth{port_no}"
            if len(ifname) > IFNAMSIZ_MAX:
                raise ValueError(f"interface name {ifname!r} exceeds {IFNAMSIZ_MAX} chars")
            bindings.append(
                SwitchPortBinding(
                    switch_id=sid,
                    dpid=switch_dpids[sid],
                    port_no=port_no,
                    interface_name=ifname,
                    peer_id=peer,
                    peer_kind=topology.node(peer).kind,
                    link_endpoints=link.endpoints,
                    capacity_bps=link.capacity_bps,
                    delay_ms=link.delay_ms,
                )
            )
            port_of[(sid, peer)] = port_no
    for hid in host_ids:
        ifname = f"{hid}-eth0"
        if len(ifname) > IFNAMSIZ_MAX:
            raise ValueError(f"interface name {ifname!r} exceeds {IFNAMSIZ_MAX} chars")

    routes: dict[str, tuple[str, ...]] = {}
    rules: dict[tuple, SwitchFlowRule] = {}
    for src in host_ids:
        for dst in host_ids:
            if src == dst:
                continue
            path = shortest_path(topology, src, dst)
            if path is None:
                raise ValueError(f"host {dst} is unreachable from host {src}")
            routes[route_key(src, dst)] = path
            target = hosts[dst]
            for i in range(1, len(path) - 1):
                sid = path[i]
                if sid not in switch_dpids:
                    raise ValueError(f"route {src}->{dst} transits non-switch {sid}")
                rule = SwitchFlowRule(
                    switch_id=sid,
                    dpid=switch_dpids[sid],
                    priority=FLOW_PRIORITY,
                    in_port=port_of[(sid, path[i - 1])],
                    eth_dst=target.mac,
                    ipv4_dst=target.ip,
                    out_port=port_of[(sid, path[i + 1])],
                    path_src=src,
                    path_dst=dst,
                )
                key = (rule.dpid, rule.in_port, rule.eth_dst, rule.ipv4_dst)
                existing = rules.get(key)
                if existing is None:
                    rules[key] = rule
                elif existing.out_port != rule.out_port:
                    raise ValueError(
                        f"conflicting forwarding on {sid} for {key}: "
                        f"{existing.out_port} vs {rule.out_port}"
                    )

    flow_rules = tuple(rules[k] for k in sorted(rules))
    return RoutePlan(
        topology_id=topology.topology_id,
        topology_version=topology.schema_version,
        policy_id=policy_id,
        policy_version=policy_version,
        hosts=hosts,
        switch_dpids=switch_dpids,
        port_bindings=tuple(bindings),
        routes=dict(sorted(routes.items())),
        flow_rules=flow_rules,
    )


def smoke_test_topology() -> Topology:
    """Minimal 1-switch / 2-host topology used by the OpenFlow 1.3 smoke test."""
    return parse_topology(
        {
            "schema_version": 1,
            "topology_id": "m2b-smoke-v1",
            "nodes": [
                {"id": "h1", "kind": "host"},
                {"id": "h2", "kind": "host"},
                {"id": "s1", "kind": "switch"},
            ],
            "links": [
                {"endpoints": ["h1", "s1"], "capacity_bps": 100_000_000, "delay_ms": 1},
                {"endpoints": ["h2", "s1"], "capacity_bps": 100_000_000, "delay_ms": 1},
            ],
        }
    )


# ---------------------------------------------------------------------------
# Plan-derived naming helpers (pure Python)
# ---------------------------------------------------------------------------


def canonical_link_interfaces(plan: RoutePlan) -> tuple[SwitchPortBinding, ...]:
    """One switch-side binding per canonical link, sorted by link id.

    The chosen interface is on the lexically smallest switch endpoint, so
    ``tx_*`` counts traffic leaving that switch toward the peer and ``rx_*``
    counts traffic arriving from the peer.
    """
    chosen: dict[tuple[str, str], SwitchPortBinding] = {}
    for b in plan.port_bindings:
        current = chosen.get(b.link_endpoints)
        if current is None or b.switch_id < current.switch_id:
            chosen[b.link_endpoints] = b
    return tuple(chosen[k] for k in sorted(chosen))


def host_interface_names(plan: RoutePlan) -> dict[str, str]:
    return {hid: f"{hid}-eth0" for hid in sorted(plan.hosts)}


def owned_bridge_names(plan: RoutePlan) -> tuple[str, ...]:
    return tuple(sorted(plan.switch_dpids))


def owned_interface_names(plan: RoutePlan) -> tuple[str, ...]:
    names = {b.interface_name for b in plan.port_bindings}
    names.update(host_interface_names(plan).values())
    return tuple(sorted(names))


def find_name_conflicts(
    plan: RoutePlan,
    present_bridges: Iterable[str],
    present_interfaces: Iterable[str],
) -> tuple[str, ...]:
    """Names this plan would create that already exist on the machine."""
    wanted = set(owned_bridge_names(plan)) | set(owned_interface_names(plan))
    present = set(present_bridges) | set(present_interfaces)
    return tuple(sorted(wanted & present))


def validate_plan_isolation(plan: RoutePlan, controller_host: str) -> None:
    """Raise ValueError unless the controller is loopback and hosts are isolated."""
    try:
        ctl = ipaddress.ip_address(controller_host)
    except ValueError as exc:
        raise ValueError(f"controller host {controller_host!r} is not an IP") from exc
    if not ctl.is_loopback:
        raise ValueError(f"controller host {controller_host} is not loopback")
    for hid, h in plan.hosts.items():
        addr = ipaddress.ip_address(h.ip)
        if addr not in _ISOLATED_SUBNET or h.prefixlen != HOST_PREFIXLEN:
            raise ValueError(
                f"host {hid} address {h.cidr} is outside isolated {_ISOLATED_SUBNET}"
            )


# ---------------------------------------------------------------------------
# Parsers (pure Python)
# ---------------------------------------------------------------------------


def parse_sysfs_counters(values: Mapping[str, str]) -> dict[str, int]:
    """Parse raw sysfs statistics file contents into non-negative ints."""
    out: dict[str, int] = {}
    for name in SYSFS_COUNTER_FIELDS:
        if name not in values:
            raise ValueError(f"missing sysfs counter {name}")
        text = str(values[name]).strip()
        if not text.isdigit():
            raise ValueError(f"sysfs counter {name} is not a non-negative int: {text!r}")
        out[name] = int(text)
    return out


def read_sysfs_counters(
    interface_name: str, sysfs_net_root: "str | os.PathLike[str]" = "/sys/class/net"
) -> dict[str, int]:
    stats_dir = Path(sysfs_net_root) / interface_name / "statistics"
    raw = {}
    for name in SYSFS_COUNTER_FIELDS:
        raw[name] = (stats_dir / name).read_text(encoding="ascii")
    return parse_sysfs_counters(raw)


@dataclass(frozen=True)
class PingStats:
    transmitted: int
    received: int
    loss_pct: float
    rtt_min_ms: float | None
    rtt_avg_ms: float | None
    rtt_max_ms: float | None


_PING_SUMMARY_RE = re.compile(
    r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received"
    r"(?:,\s+\+\d+\s+\w+)*,\s+([\d.]+)%\s+packet loss"
)
_PING_RTT_RE = re.compile(
    r"(?:rtt|round-trip)\s+min/avg/max(?:/(?:mdev|stddev))?\s*=\s*"
    r"([\d.]+)/([\d.]+)/([\d.]+)"
)


def parse_ping_output(text: str) -> PingStats:
    """Parse iputils/busybox ``ping`` summary output.  Raises ValueError."""
    m = _PING_SUMMARY_RE.search(text)
    if m is None:
        raise ValueError("no ping summary line found")
    rtt = _PING_RTT_RE.search(text)
    return PingStats(
        transmitted=int(m.group(1)),
        received=int(m.group(2)),
        loss_pct=float(m.group(3)),
        rtt_min_ms=float(rtt.group(1)) if rtt else None,
        rtt_avg_ms=float(rtt.group(2)) if rtt else None,
        rtt_max_ms=float(rtt.group(3)) if rtt else None,
    )


def parse_ovs_list_br(text: str) -> tuple[str, ...]:
    return tuple(sorted(line.strip() for line in text.splitlines() if line.strip()))


def check_teardown_hygiene(
    expected_bridges: Iterable[str],
    expected_interfaces: Iterable[str],
    present_bridges: Iterable[str],
    present_interfaces: Iterable[str],
    errors: Iterable[str] = (),
) -> TeardownReport:
    """Compare this topology's names against what still exists after teardown."""
    leftover_bridges = tuple(sorted(set(expected_bridges) & set(present_bridges)))
    leftover_ifaces = tuple(
        sorted(
            (set(expected_interfaces) | set(expected_bridges)) & set(present_interfaces)
        )
    )
    errs = tuple(errors)
    return TeardownReport(
        clean=not leftover_bridges and not leftover_ifaces and not errs,
        leftover_bridges=leftover_bridges,
        leftover_interfaces=leftover_ifaces,
        errors=errs,
    )


# ---------------------------------------------------------------------------
# Controller process helpers (pure Python)
# ---------------------------------------------------------------------------


def resolve_osken_bin(osken_bin: "str | os.PathLike[str] | None" = None) -> str | None:
    """Return the ``osken-manager`` executable path, or ``None`` when absent.

    os-ken >= 4.0.0 removed the ``osken-manager`` CLI entirely, so a missing
    binary is expected and is not an error: the caller falls back to the
    in-repo ``scripts/osken_launcher.py`` compatibility launcher.
    """
    if osken_bin is not None:
        return os.fspath(osken_bin)
    sibling = Path(sys.executable).parent / "osken-manager"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    return shutil.which("osken-manager")


OSKEN_LAUNCHER_PATH = _REPO_ROOT / "scripts" / "osken_launcher.py"


def resolve_controller_launcher(
    osken_bin: "str | os.PathLike[str] | None" = None,
    *,
    python_bin: str | None = None,
    launcher_path: "str | os.PathLike[str]" = OSKEN_LAUNCHER_PATH,
) -> list[str]:
    """Return the argv prefix that launches the OS-Ken controller.

    Prefers a real ``osken-manager`` binary when one exists (os-ken < 4.0);
    otherwise uses ``<python> scripts/osken_launcher.py`` which drives the
    supported ``AppManager.run_apps`` API directly (os-ken >= 4.0).
    """
    binary = resolve_osken_bin(osken_bin)
    if binary is not None:
        return [binary]
    return [python_bin or sys.executable, os.fspath(launcher_path)]


def compile_route_rules(
    topology: Topology,
    route: Sequence[str],
    *,
    hosts: Mapping[str, HostAddressing],
    switch_dpids: Mapping[str, int],
    port_of: Mapping[tuple[str, str], int],
) -> tuple[SwitchFlowRule, ...]:
    """Compile exact-match flow rules for one arbitrary host-to-host route.

    M3.2: generalizes the M2B rule compilation so every candidate route can
    be precompiled, enabling the controller's reactive rule swaps.
    """
    src, dst = route[0], route[-1]
    target = hosts[dst]
    rules: list[SwitchFlowRule] = []
    for i in range(1, len(route) - 1):
        sid = route[i]
        if sid not in switch_dpids:
            raise ValueError(f"route {src}->{dst} transits non-switch {sid}")
        try:
            in_port = port_of[(sid, route[i - 1])]
            out_port = port_of[(sid, route[i + 1])]
        except KeyError as exc:
            raise ValueError(
                f"route {src}->{dst} has no port binding for {sid} "
                f"({route[i - 1]}->{sid}->{route[i + 1]})"
            ) from exc
        rules.append(
            SwitchFlowRule(
                switch_id=sid,
                dpid=switch_dpids[sid],
                priority=FLOW_PRIORITY,
                in_port=in_port,
                eth_dst=target.mac,
                ipv4_dst=target.ip,
                out_port=out_port,
                path_src=src,
                path_dst=dst,
            )
        )
    return tuple(rules)


def candidate_route_plans(topology: Topology, route_plan: RoutePlan) -> dict[str, list[SwitchFlowRule]]:
    """Precompile rules for every candidate route of the endpoint pair.

    Returns a mapping from a canonical route key (``h1->h2|s1,s3,s4``) to
    the ordered rule list for that route.  Raises when a route cannot be
    compiled.
    """
    from mapleleaf.reactive import candidate_routes

    host_ids = sorted(n.id for n in topology.nodes if n.kind == "host")
    src, dst = host_ids[0], host_ids[1]  # matches ReactiveRoutingPolicy endpoints
    switch_dpids = dict(route_plan.switch_dpids)
    port_of: dict[tuple[str, str], int] = {}
    for b in route_plan.port_bindings:
        port_of[(b.switch_id, b.peer_id)] = b.port_no
    rules_by_key: dict[str, list[SwitchFlowRule]] = {}
    for route in candidate_routes(topology, src, dst):
        key = f"{src}->{dst}|" + ",".join(route[1:-1])
        rules_by_key[key] = list(
            compile_route_rules(topology, route, hosts=route_plan.hosts,
                                switch_dpids=switch_dpids, port_of=port_of)
        )
    return rules_by_key


#: File name of the exact document the controller consumes; written into the
#: trial's raw-artifact directory and preserved as an experimental artifact.
CONTROLLER_PLAN_FILENAME = "controller_route_plan.json"


def build_controller_plan_document(
    plan: RoutePlan, routing_policy: str = ROUTING_POLICY_CONVENTIONAL
) -> dict[str, Any]:
    """Build the JSON document the controller consumes for ``routing_policy``.

    This is the single writer of the controller input contract:

    * conventional: the bare ``RoutePlan`` document;
    * reactive and every other (dynamic) policy (M6A.1): ``{"plan":
      <RoutePlan>, "candidate_routes": {...}}`` with the precompiled rules of
      every candidate route.

    Both shapes are read by ``controller.load_controller_configuration``.
    """
    if routing_policy == ROUTING_POLICY_CONVENTIONAL:
        return plan.to_dict()
    from mapleleaf.controller import topology_from_plan

    return {
        "plan": plan.to_dict(),
        "candidate_routes": {
            key: [r.to_dict() for r in rules]
            for key, rules in candidate_route_plans(
                topology_from_plan(plan), plan
            ).items()
        },
    }


def write_controller_plan_document(
    path: "str | os.PathLike[str]",
    plan: RoutePlan,
    routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
) -> dict[str, Any]:
    """Write the controller input document to ``path`` and return it."""
    document = build_controller_plan_document(plan, routing_policy)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return document


def build_controller_command(
    launcher: Sequence[str],
    controller_host: str = DEFAULT_CONTROLLER_HOST,
    controller_port: int = DEFAULT_CONTROLLER_PORT,
) -> list[str]:
    return [
        *launcher,
        "--ofp-listen-host",
        controller_host,
        "--ofp-tcp-listen-port",
        str(int(controller_port)),
        "mapleleaf.controller",
    ]


def build_controller_env(
    base_env: Mapping[str, str],
    *,
    plan_path: "str | os.PathLike[str]",
    events_path: "str | os.PathLike[str]",
    ready_path: "str | os.PathLike[str]",
    repo_root: "str | os.PathLike[str]" = _REPO_ROOT,
    routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
    decision_log_path: "str | os.PathLike[str] | None" = None,
    policy_engine: "str | None" = None,
    poll_log_path: "str | os.PathLike[str] | None" = None,
) -> dict[str, str]:
    """Controller process environment.

    ``routing_policy`` is the policy ID itself.  For every dynamic
    (non-conventional) policy the poll log path is exported as
    ``MAPLELEAF_CONTROLLER_POLLS`` (default: ``controller_polls.jsonl`` beside
    the decision log) and an external engine spec as
    ``MAPLELEAF_POLICY_ENGINE``.  The conventional environment is unchanged.
    """
    env = dict(base_env)
    env[ENV_CONTROLLER_PLAN] = os.fspath(plan_path)
    env[ENV_CONTROLLER_EVENTS] = os.fspath(events_path)
    env[ENV_CONTROLLER_READY] = os.fspath(ready_path)
    env[ENV_ROUTING_POLICY] = routing_policy
    if decision_log_path is not None:
        env[ENV_DECISION_LOG] = os.fspath(decision_log_path)
    if policy_engine is not None and routing_policy in (
        ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE
    ):
        raise ValueError(f"built-in policy {routing_policy!r} takes no policy engine spec")
    if routing_policy != ROUTING_POLICY_CONVENTIONAL:
        if policy_engine is not None:
            env[ENV_POLICY_ENGINE] = str(policy_engine)
        if poll_log_path is None and decision_log_path is not None:
            from mapleleaf.policy_loop import default_poll_log_path

            poll_log_path = default_poll_log_path(decision_log_path)
        if poll_log_path is not None:
            env[ENV_CONTROLLER_POLLS] = os.fspath(poll_log_path)
    existing = env.get("PYTHONPATH")
    root = os.fspath(repo_root)
    env["PYTHONPATH"] = root if not existing else f"{root}{os.pathsep}{existing}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


# ---------------------------------------------------------------------------
# Host processes
# ---------------------------------------------------------------------------


def _decode(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


class PopenManagedProcess:
    """ManagedProcess wrapper around a ``subprocess.Popen``-like object."""

    def __init__(
        self,
        host_id: str,
        command: Sequence[str],
        popen: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host_id = host_id
        self.command = tuple(command)
        self.popen = popen
        self._clock = clock
        self.started_s = clock()
        self._result: HostCommandResult | None = None

    @property
    def pid(self) -> int:
        return int(self.popen.pid)

    def poll(self) -> int | None:
        return self.popen.poll()

    def wait(self, timeout_s: float | None = None) -> HostCommandResult:
        """Wait for exit; raises ``subprocess.TimeoutExpired`` on timeout."""
        if self._result is not None:
            return self._result
        out, err = self.popen.communicate(timeout=timeout_s)
        self._result = HostCommandResult(
            host_id=self.host_id,
            command=self.command,
            returncode=int(self.popen.returncode),
            stdout=_decode(out),
            stderr=_decode(err),
            started_s=self.started_s,
            ended_s=self._clock(),
        )
        return self._result

    def terminate(self) -> None:
        if self.popen.poll() is None:
            self.popen.terminate()

    def kill(self) -> None:
        if self.popen.poll() is None:
            self.popen.kill()


def check_root_command(argv: Sequence[str]) -> tuple[str, ...]:
    """Allow-list for root-namespace commands: only ``tc`` and ``ip`` (M6A.1).

    The program must be named exactly (no path, no shell), and every
    argument must be a non-empty string without NUL.  Returns the command as
    a tuple; raises :class:`ValueError` otherwise.
    """
    if isinstance(argv, (str, bytes)) or not isinstance(argv, Sequence):
        raise ValueError("root command must be an argument sequence, not a string")
    command = tuple(argv)
    if not command:
        raise ValueError("root command is empty")
    for arg in command:
        if not isinstance(arg, str) or not arg or "\x00" in arg:
            raise ValueError(f"root command argument {arg!r} is not a plain string")
    if command[0] not in ROOT_COMMAND_ALLOWLIST:
        raise ValueError(
            f"root command {command[0]!r} is not allowed; only "
            f"{', '.join(ROOT_COMMAND_ALLOWLIST)} run in the root namespace"
        )
    return command


#: The read-only version probes of the M6A.1 environment snapshot
#: (``mapleleaf.capture_writer.write_environment_snapshot``): exactly these
#: argument vectors and nothing else.  The CPU set comes from
#: ``/sys/devices/system/cpu/online`` and the os-ken version from package
#: metadata (os-ken >= 4.0 has no ``osken-manager`` CLI), so neither
#: ``nproc`` nor ``osken-manager`` is run.
VERSION_PROBE_COMMANDS: tuple[tuple[str, ...], ...] = (
    ("iperf3", "--version"),
    ("mn", "--version"),
    ("ovs-vsctl", "--version"),
    ("tc", "-V"),
)
#: Exact files the environment snapshot reads (plus the per-CPU governors).
ENVIRONMENT_TEXT_PATHS: tuple[str, ...] = (
    "/etc/os-release",
    "/proc/loadavg",
    "/proc/meminfo",
    "/proc/version",
    # The online CPU list: the source of the CPU set once the snapshot no
    # longer runs ``nproc`` (worker B, M6A.1 review); read-only.
    "/sys/devices/system/cpu/online",
)
_GOVERNOR_PATH = re.compile(r"^/sys/devices/system/cpu/cpu(0|[1-9][0-9]{0,3})/cpufreq/scaling_governor$")


def check_version_probe(argv: Sequence[str]) -> tuple[str, ...]:
    """Allow-list of the read-only version-probe runner (M6A.1).

    Separate from :func:`check_root_command` (``tc``/``ip`` only): the only
    commands accepted are exactly :data:`VERSION_PROBE_COMMANDS`.  Returns
    the command as a tuple; raises :class:`ValueError` otherwise.
    """
    if isinstance(argv, (str, bytes)) or not isinstance(argv, Sequence):
        raise ValueError("version probe must be an argument sequence, not a string")
    command = tuple(argv)
    if command not in VERSION_PROBE_COMMANDS:
        raise ValueError(
            f"version probe {list(command)!r} is not allowed; only "
            f"{[list(c) for c in VERSION_PROBE_COMMANDS]} may run"
        )
    return command


def check_environment_path(path: str) -> str:
    """Allow-list of the environment snapshot's file reads (M6A.1)."""
    if not isinstance(path, str) or (
        path not in ENVIRONMENT_TEXT_PATHS and _GOVERNOR_PATH.fullmatch(path) is None
    ):
        raise ValueError(f"environment path {path!r} is not an allowed snapshot file")
    return path


def _default_text_reader(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


_PROC_STAT_PATH = re.compile(r"^/proc/[1-9][0-9]{0,9}/stat$")


def parse_proc_stat_cpu(text: str) -> tuple[int, int]:
    """``(utime, stime)`` in clock ticks from one ``/proc/<pid>/stat`` line.

    proc(5): field 2 ``comm`` is parenthesised and may itself contain spaces
    or parentheses, so the fields are split after the LAST ``)``; what
    follows starts at field 3 (``state``), which puts field 14 ``utime`` at
    index 11 and field 15 ``stime`` at index 12.  Raises :class:`ValueError`
    for anything else.
    """
    if not isinstance(text, str) or ")" not in text:
        raise ValueError("not a /proc/<pid>/stat line")
    fields = text[text.rindex(")") + 1:].split()
    if len(fields) < 13:
        raise ValueError(f"/proc/<pid>/stat has {len(fields) + 2} fields, expected >= 15")
    values = []
    for name, index in (("utime", 11), ("stime", 12)):
        token = fields[index]
        if not token.isdigit():
            raise ValueError(f"/proc/<pid>/stat {name} is not a non-negative int: {token!r}")
        values.append(int(token))
    return values[0], values[1]


def _default_clock_ticks() -> int:
    return int(os.sysconf("SC_CLK_TCK"))


def _default_command_runner(argv: Sequence[str], timeout_s: float) -> tuple[int, str, str]:
    proc = subprocess.run(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


# ---------------------------------------------------------------------------
# Live Mininet backend
# ---------------------------------------------------------------------------


class MininetBackend:
    """EmulationBackend over Mininet 2.3 + OVS (OpenFlow 1.3) + OS-Ken.

    All live operations need root on Ubuntu.  ``command_runner``,
    ``popen_factory`` and ``sysfs_net_root`` are injection points used by the
    offline unit tests; production code leaves them at their defaults.
    """

    def __init__(
        self,
        *,
        osken_bin: "str | os.PathLike[str] | None" = None,
        ready_timeout_s: float = 20.0,
        controller_stop_timeout_s: float = 5.0,
        host_stop_timeout_s: float = 3.0,
        sysfs_net_root: "str | os.PathLike[str]" = "/sys/class/net",
        command_runner: Callable[[Sequence[str], float], tuple[int, str, str]] | None = None,
        popen_factory: Callable[[str, Sequence[str]], Any] | None = None,
        text_reader: Callable[[str], str] | None = None,
        proc_stat_reader: Callable[[str], str] | None = None,
        clock_ticks: Callable[[], int] | None = None,
    ) -> None:
        self.osken_bin = osken_bin
        self.ready_timeout_s = ready_timeout_s
        self.controller_stop_timeout_s = controller_stop_timeout_s
        self.host_stop_timeout_s = host_stop_timeout_s
        self.sysfs_net_root = Path(sysfs_net_root)
        self._run = command_runner or _default_command_runner
        self._read_text = text_reader or _default_text_reader
        self._read_proc_stat = proc_stat_reader or _default_text_reader
        self._clock_ticks = clock_ticks or _default_clock_ticks
        self._popen_factory = popen_factory
        self._reset_state()
        self._last_report: TeardownReport | None = None

    def _reset_state(self) -> None:
        self.plan: RoutePlan | None = None
        self.net: Any = None
        self.controller_process: Any = None
        self._controller_log: Any = None
        self._events_path: Path | None = None
        self._events_offset = 0
        self._owned_bridges: tuple[str, ...] = ()
        self._owned_interfaces: tuple[str, ...] = ()
        self._host_processes: list[PopenManagedProcess] = []
        self._active = False
        self.controller_env: dict[str, str] | None = None

    # -- discovery helpers ---------------------------------------------------

    def _list_bridges(self) -> tuple[str, ...]:
        rc, out, err = self._run(["ovs-vsctl", "list-br"], 10.0)
        if rc != 0:
            raise RuntimeError(f"ovs-vsctl list-br failed: {err.strip()}")
        return parse_ovs_list_br(out)

    def _list_interfaces(self) -> tuple[str, ...]:
        try:
            return tuple(sorted(os.listdir(self.sysfs_net_root)))
        except FileNotFoundError:
            return ()

    # -- EmulationBackend ------------------------------------------------------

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
        policy_engine: "str | None" = None,
        poll_log_path: "str | os.PathLike[str] | None" = None,
    ) -> None:
        if self._active:
            raise RuntimeError("MininetBackend already started; call stop() first")
        # M6A.1: refuse a dynamic policy without its engine spec or decision
        # log before anything is created (the controller would refuse too).
        from mapleleaf.policy_loop import resolve_policy_configuration

        resolve_policy_configuration(
            routing_policy, decision_log=decision_log_path,
            engine_spec=policy_engine, poll_log=poll_log_path,
        )
        validate_plan_isolation(plan, controller_host)
        BaselineRuleEngine(plan)  # fail fast on an inconsistent plan
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            raise PermissionError("live Mininet emulation requires root (sudo -E)")

        conflicts = find_name_conflicts(plan, self._list_bridges(), self._list_interfaces())
        if conflicts:
            raise RuntimeError(
                "refusing to start: names already exist on this machine: "
                + ", ".join(conflicts)
            )

        self._reset_state()
        self._last_report = None
        self._active = True
        self.plan = plan
        try:
            self._start_controller(
                plan,
                Path(controller_events_path).resolve(),
                Path(controller_ready_path).resolve(),
                controller_host,
                controller_port,
                routing_policy=routing_policy,
                decision_log_path=decision_log_path,
                policy_engine=policy_engine,
                poll_log_path=poll_log_path,
            )
            self._start_mininet(plan, controller_host, controller_port)
        except BaseException:
            self.stop()
            raise

    def _start_controller(
        self,
        plan: RoutePlan,
        events_path: Path,
        ready_path: Path,
        host: str,
        port: int,
        *,
        routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
        decision_log_path: "str | os.PathLike[str] | None" = None,
        policy_engine: "str | None" = None,
        poll_log_path: "str | os.PathLike[str] | None" = None,
    ) -> None:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        ready_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            ready_path.unlink()
        except FileNotFoundError:
            pass
        self._events_path = events_path
        self._events_offset = events_path.stat().st_size if events_path.exists() else 0

        # The controller reads its input document straight from the trial's
        # raw-artifact directory (next to the events log), so the archived
        # file IS the consumed file, including when startup fails.
        plan_path = events_path.parent / CONTROLLER_PLAN_FILENAME
        write_controller_plan_document(plan_path, plan, routing_policy)
        launcher = resolve_controller_launcher(self.osken_bin)
        argv = build_controller_command(launcher, host, port)
        env = build_controller_env(
            os.environ,
            plan_path=plan_path,
            events_path=events_path,
            ready_path=ready_path,
            routing_policy=routing_policy,
            decision_log_path=decision_log_path,
            policy_engine=policy_engine,
            poll_log_path=poll_log_path,
        )
        #: The MAPLELEAF_* configuration handed to the controller (the runner
        #: checks its policy identity).
        self.controller_env = {
            key: value for key, value in env.items() if key.startswith("MAPLELEAF_")
        }
        log_path = events_path.parent / "controller.log"
        self._controller_log = open(log_path, "ab")
        self.controller_process = subprocess.Popen(
            argv,
            env=env,
            cwd=str(_REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=self._controller_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        deadline = time.monotonic() + self.ready_timeout_s
        while time.monotonic() < deadline:
            if self.controller_process.poll() is not None:
                raise RuntimeError(
                    f"controller launcher exited early (rc={self.controller_process.returncode}); "
                    f"see {log_path}"
                )
            marker = read_ready_marker(ready_path)
            if marker is not None:
                if not marker.get("listen_verified", False):
                    raise RuntimeError(
                        f"controller did not confirm listening on {host}:{port}"
                    )
                return
            time.sleep(0.1)
        raise TimeoutError(f"controller not ready within {self.ready_timeout_s}s")

    def _start_mininet(self, plan: RoutePlan, host: str, port: int) -> None:
        # Lazy imports: only live runs need Mininet.
        from mininet.link import TCLink
        from mininet.net import Mininet
        from mininet.node import OVSKernelSwitch, RemoteController

        # Record ownership before building, so a partial build is cleaned up.
        self._owned_bridges = owned_bridge_names(plan)
        self._owned_interfaces = owned_interface_names(plan)

        net = Mininet(
            topo=None,
            controller=None,
            switch=OVSKernelSwitch,
            link=TCLink,
            autoSetMacs=False,
            autoStaticArp=True,
            ipBase=str(_ISOLATED_SUBNET),
            build=False,
        )
        self.net = net
        net.addController(RemoteController("c0", ip=host, port=port))
        nodes: dict[str, Any] = {}
        for hid in sorted(plan.hosts):
            h = plan.hosts[hid]
            nodes[hid] = net.addHost(hid, ip=h.cidr, mac=h.mac, defaultRoute=None)
        for sid, dpid in sorted(plan.switch_dpids.items()):
            nodes[sid] = net.addSwitch(
                sid,
                cls=OVSKernelSwitch,
                dpid=format_dpid(dpid),
                protocols="OpenFlow13",
                failMode="secure",
            )

        port_of = {(b.switch_id, b.peer_id): b for b in plan.port_bindings}
        for b in canonical_link_interfaces(plan):
            a, z = b.link_endpoints

            def _port(node: str, peer: str) -> int:
                binding = port_of.get((node, peer))
                return 0 if binding is None else binding.port_no  # host side: eth0

            net.addLink(
                nodes[a],
                nodes[z],
                port1=_port(a, z),
                port2=_port(z, a),
                **link_spec_for_mininet(b),
            )

        net.build()
        net.start()

        for b in plan.port_bindings:
            intf = nodes[b.switch_id].intfs.get(b.port_no)
            name = getattr(intf, "name", None)
            if name != b.interface_name:
                raise RuntimeError(
                    f"{b.switch_id} port {b.port_no} is {name!r}, expected {b.interface_name!r}"
                )

    def _controller_events(self):
        if self._events_path is None:
            return []
        events, _ = read_controller_events(self._events_path, self._events_offset)
        return events

    def wait_for_switches(self, timeout_s: float = 15.0) -> tuple[int, ...]:
        """Block until every plan DPID connected and its rules were barrier-confirmed.

        Returns the sorted confirmed DPIDs; raises ``TimeoutError`` listing the
        missing ones, or ``RuntimeError`` if the controller exited.
        """
        if not self._active or self.plan is None:
            raise RuntimeError("backend is not started")
        expected = set(self.plan.switch_dpids.values())
        deadline = time.monotonic() + timeout_s
        while True:
            summary = summarize_controller_events(self._controller_events())
            confirmed = set(summary.confirmed_dpids) & set(summary.connected_dpids)
            if expected <= confirmed:
                return tuple(sorted(confirmed & expected))
            proc = self.controller_process
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(f"controller exited (rc={proc.returncode})")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"switches not ready after {timeout_s}s; missing DPIDs "
                    f"{sorted(expected - confirmed)}"
                )
            time.sleep(0.1)

    def _popen(self, host_id: str, command: Sequence[str]) -> Any:
        if self._popen_factory is not None:
            return self._popen_factory(host_id, command)
        if self.net is None:
            raise RuntimeError("backend is not started")
        if self.plan is None or host_id not in self.plan.hosts:
            raise KeyError(host_id)
        node = self.net.get(host_id)
        return node.popen(list(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_host_command(
        self,
        host_id: str,
        command: Sequence[str],
        *,
        timeout_s: float | None = None,
    ) -> HostCommandResult:
        proc = PopenManagedProcess(host_id, command, self._popen(host_id, command))
        try:
            return proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            result = proc.wait(None)
            return HostCommandResult(
                host_id=result.host_id,
                command=result.command,
                returncode=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr + f"\n[mapleleaf] timed out after {timeout_s}s\n",
                started_s=result.started_s,
                ended_s=result.ended_s,
            )

    def run_root_command(
        self, argv: Sequence[str], *, timeout_s: float
    ) -> HostCommandResult:
        """Run ``tc`` or ``ip`` in the root namespace, where the switch
        interfaces live (M6A.1, contract 3.2).

        Any other program is refused with :class:`ValueError` before
        anything runs.  The command goes through the injected
        ``command_runner``; a timeout is reported as return code 124.
        """
        command = check_root_command(argv)
        started = time.monotonic()
        try:
            rc, out, err = self._run(list(command), float(timeout_s))
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", f"[mapleleaf] timed out after {timeout_s}s\n"
        return HostCommandResult(
            host_id="root", command=command, returncode=int(rc),
            stdout=_decode(out), stderr=_decode(err),
            started_s=started, ended_s=time.monotonic(),
        )

    def run_version_probe(
        self, argv: Sequence[str], *, timeout_s: float
    ) -> HostCommandResult:
        """Run one read-only version probe (M6A.1 environment snapshot).

        Only the exact argument vectors of :data:`VERSION_PROBE_COMMANDS`
        run (``ValueError`` otherwise, before anything runs); they go
        through the injected ``command_runner``.  A timeout is return code
        124 and a program that is not installed is 127: the snapshot then
        records the field as unreadable with that reason.
        """
        command = check_version_probe(argv)
        started = time.monotonic()
        try:
            rc, out, err = self._run(list(command), float(timeout_s))
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", f"[mapleleaf] timed out after {timeout_s}s\n"
        except OSError as exc:
            rc, out, err = 127, "", f"[mapleleaf] {type(exc).__name__}: {exc}\n"
        return HostCommandResult(
            host_id="root", command=command, returncode=int(rc),
            stdout=_decode(out), stderr=_decode(err),
            started_s=started, ended_s=time.monotonic(),
        )

    def read_environment_text(self, path: str) -> str:
        """Read one allowed ``/proc``, ``/sys`` or ``/etc/os-release`` file."""
        return self._read_text(check_environment_path(path))

    def read_controller_cpu(self) -> dict[str, int] | None:
        """The controller process's CPU time so far (amendment 6.4, M6A.1).

        Reads ``/proc/<pid>/stat`` of the controller process (the launcher
        runs OS-Ken in-process) through the injected ``proc_stat_reader``
        and the clock-tick rate (``SC_CLK_TCK``) through ``clock_ticks``.
        Returns ``{"pid", "clock_ticks_per_s", "utime_ticks",
        "stime_ticks"}``, or ``None`` when no controller was started.  A
        controller that already exited raises (its CPU time is gone).
        """
        proc = self.controller_process
        if proc is None:
            return None
        if proc.poll() is not None:
            raise RuntimeError(f"controller exited (rc={proc.returncode}); no CPU sample")
        pid = int(proc.pid)
        path = f"/proc/{pid}/stat"
        if _PROC_STAT_PATH.fullmatch(path) is None:
            raise ValueError(f"controller pid {pid} is not a process id")
        utime, stime = parse_proc_stat_cpu(self._read_proc_stat(path))
        ticks = int(self._clock_ticks())
        if ticks <= 0:
            raise ValueError(f"SC_CLK_TCK must be positive, got {ticks}")
        return {"pid": pid, "clock_ticks_per_s": ticks,
                "utime_ticks": utime, "stime_ticks": stime}

    def start_host_process(
        self,
        host_id: str,
        command: Sequence[str],
    ) -> PopenManagedProcess:
        proc = PopenManagedProcess(host_id, command, self._popen(host_id, command))
        self._host_processes.append(proc)
        return proc

    def read_link_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        """One sample per canonical link (:func:`canonical_link_interfaces`).

        The historical per-link reader.  The M6A.1 runner records
        :meth:`read_port_counters` (every port binding) instead and derives
        the per-link statistics from the canonical interface itself.
        """
        if self.plan is None:
            raise RuntimeError("backend is not started")
        return self._read_counters(canonical_link_interfaces(self.plan), elapsed_s)

    def read_port_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        """One sample per port binding, access and core, in plan order (M6A.1).

        Exactly the interfaces the controller's policy loop reads and the
        capture plan lists as ``planned_interfaces``
        (:func:`mapleleaf.policy_loop.snapshot_interfaces`): both ends of
        every core link, so ``tx_bytes`` and ``rx_bytes`` of each direction
        are recorded.  An unreadable interface raises; it is never idle.
        """
        if self.plan is None:
            raise RuntimeError("backend is not started")
        seen: dict[str, SwitchPortBinding] = {}
        for b in self.plan.port_bindings:
            seen.setdefault(b.interface_name, b)
        return self._read_counters(tuple(seen.values()), elapsed_s)

    def _read_counters(self, bindings: Sequence[SwitchPortBinding],
                       elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        samples = []
        for b in bindings:
            c = read_sysfs_counters(b.interface_name, self.sysfs_net_root)
            samples.append(
                LinkCounterSample(
                    elapsed_s=float(elapsed_s),
                    link_id=b.link_id,
                    endpoints=b.link_endpoints,
                    interface_name=b.interface_name,
                    capacity_bps=b.capacity_bps,
                    **c,
                )
            )
        return tuple(samples)

    def stop(self) -> TeardownReport:
        """Idempotent teardown; safe after success, failure or partial start."""
        if not self._active:
            if self._last_report is None:
                self._last_report = TeardownReport(True, (), (), ())
            return self._last_report

        errors: list[str] = []

        for proc in self._host_processes:
            try:
                proc.terminate()
                try:
                    proc.popen.wait(timeout=self.host_stop_timeout_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.popen.wait(timeout=self.host_stop_timeout_s)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"host process {proc.host_id}: {exc}")
            for stream in (getattr(proc.popen, "stdout", None), getattr(proc.popen, "stderr", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass

        # M6A.1 review finding 2: the controller is terminated BEFORE Mininet
        # stops.  Stopping Mininet first deletes the switch interfaces while
        # the controller's policy loop still polls them, so its last polls
        # fail on missing interfaces during teardown.  With the controller
        # gone first, no poll runs once the dataplane is being dismantled.
        proc = self.controller_process
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=self.controller_stop_timeout_s)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=self.controller_stop_timeout_s)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"controller stop: {exc}")
        if self._controller_log is not None:
            try:
                self._controller_log.close()
            except Exception:  # noqa: BLE001
                pass

        if self.net is not None:
            try:
                self.net.stop()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"mininet stop: {exc}")

        for br in self._owned_bridges:
            try:
                rc, _, err = self._run(["ovs-vsctl", "--if-exists", "del-br", br], 10.0)
                if rc != 0:
                    errors.append(f"del-br {br}: {err.strip()}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"del-br {br}: {exc}")

        present_bridges: tuple[str, ...] = ()
        if self._owned_bridges:
            try:
                present_bridges = self._list_bridges()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"list-br: {exc}")

        owned_ifaces = set(self._owned_interfaces)
        for name in sorted(owned_ifaces & set(self._list_interfaces())):
            try:
                self._run(["ip", "link", "delete", name], 10.0)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"ip link delete {name}: {exc}")

        report = check_teardown_hygiene(
            self._owned_bridges,
            self._owned_interfaces,
            present_bridges,
            self._list_interfaces() if (self._owned_bridges or owned_ifaces) else (),
            errors,
        )

        self._reset_state()
        self._last_report = report
        return report

    def smoke_test(
        self,
        *,
        controller_events_path: Path,
        controller_ready_path: Path,
    ) -> SmokeTestResult:
        if self._active:
            raise RuntimeError("smoke_test needs an idle backend; call stop() first")
        plan = build_route_plan(smoke_test_topology())
        engine = BaselineRuleEngine(plan)
        expected_mods = sum(engine.expected_flow_mod_count(d) for d in engine.dpids())
        connected: tuple[int, ...] = ()
        rules_installed = 0
        ping = PingStats(0, 0, 100.0, None, None, None)
        notes: list[str] = []
        try:
            self.start(
                plan,
                controller_events_path=Path(controller_events_path),
                controller_ready_path=Path(controller_ready_path),
            )
            connected = self.wait_for_switches(15.0)
            summary = summarize_controller_events(self._controller_events())
            rules_installed = summary.total_flow_mods
            dst_ip = plan.hosts["h2"].ip
            res = self.run_host_command(
                "h1", ["ping", "-n", "-c", "3", "-W", "2", dst_ip], timeout_s=20.0
            )
            ping = parse_ping_output(res.stdout)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{type(exc).__name__}: {exc}")
        finally:
            report = self.stop()
        if not report.clean:
            notes.append(f"teardown not clean: {report.to_dict()}")

        passed = (
            not notes
            and connected == tuple(engine.dpids())
            and rules_installed == expected_mods
            and ping.transmitted > 0
            and ping.received == ping.transmitted
            and report.clean
        )
        if passed:
            detail = (
                f"OpenFlow 1.3 smoke test passed: dpids={list(connected)}, "
                f"{rules_installed} flow mods, ping {ping.received}/{ping.transmitted}"
            )
        else:
            notes.append(
                f"connected={list(connected)} rules={rules_installed}/{expected_mods} "
                f"ping={ping.received}/{ping.transmitted}"
            )
            detail = "; ".join(notes)
        return SmokeTestResult(
            passed=passed,
            controller_connected_switches=connected,
            rules_installed=rules_installed,
            ping_transmitted=ping.transmitted,
            ping_received=ping.received,
            ping_loss_pct=ping.loss_pct,
            rtt_avg_ms=ping.rtt_avg_ms,
            teardown_clean=report.clean,
            detail=detail,
        )
