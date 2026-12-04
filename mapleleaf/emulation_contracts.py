"""Shared M2B interface contracts between Mininet adapter, controller, runner, and metrics.

This module is pure Python (standard library only, Python 3.11+ and 3.12+
compatible) with zero Mininet, Open vSwitch, or OS-Ken imports. It defines the
canonical data structures, JSON serialization formats, environment variable
names, and backend protocol shared across M2B components.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

__all__ = [
    "CONTROLLER_POLL_LOG_FILENAME",
    "ControllerEvent",
    "DEFAULT_CONTROLLER_HOST",
    "DEFAULT_CONTROLLER_POLL_INTERVAL_S",
    "DEFAULT_CONTROLLER_PORT",
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_PROBE_INTERVAL_S",
    "DEFAULT_SUBNET_PREFIX",
    "ENV_CONTROLLER_EVENTS",
    "ENV_CONTROLLER_PLAN",
    "ENV_CONTROLLER_POLLS",
    "ENV_CONTROLLER_READY",
    "ENV_DECISION_LOG",
    "ENV_POLICY_ENGINE",
    "ENV_ROUTING_POLICY",
    "ROOT_COMMAND_ALLOWLIST",
    "ROUTING_POLICY_CONVENTIONAL",
    "ROUTING_POLICY_REACTIVE",
    "EmulationBackend",
    "HostAddressing",
    "HostCommandResult",
    "LinkCounterSample",
    "ManagedProcess",
    "POLICY_ID_BASELINE",
    "POLICY_VERSION_BASELINE",
    "RootCommandRunner",
    "RoutePlan",
    "SUMMARY_SCHEMA_NAME",
    "SmokeTestResult",
    "SwitchFlowRule",
    "SwitchPortBinding",
    "TeardownReport",
    "UBUNTU_REFERENCE_ENV",
]

POLICY_ID_BASELINE = "conventional-shortest-path"
POLICY_VERSION_BASELINE = 1
SUMMARY_SCHEMA_NAME = "mapleleaf.summary-v1"

DEFAULT_CONTROLLER_HOST = "127.0.0.1"
DEFAULT_CONTROLLER_PORT = 6653
DEFAULT_SUBNET_PREFIX = "10.10.0"
DEFAULT_POLL_INTERVAL_S = 1.0
DEFAULT_PROBE_INTERVAL_S = 0.5

ENV_CONTROLLER_PLAN = "MAPLELEAF_CONTROLLER_PLAN"
ENV_CONTROLLER_EVENTS = "MAPLELEAF_CONTROLLER_EVENTS"
ENV_CONTROLLER_READY = "MAPLELEAF_CONTROLLER_READY"
#: M3: routing policy selector ("conventional" | "reactive") exported to the
#: controller process, and the decision-log JSONL path it appends to.
ENV_ROUTING_POLICY = "MAPLELEAF_ROUTING_POLICY"
ENV_DECISION_LOG = "MAPLELEAF_DECISION_LOG"
ROUTING_POLICY_CONVENTIONAL = "conventional-shortest-path"
ROUTING_POLICY_REACTIVE = "reactive-congestion-v1"
#: M6A.1: an external policy engine, ``"package.module:factory"``.  A routing
#: policy other than conventional or reactive needs it (and a decision log).
ENV_POLICY_ENGINE = "MAPLELEAF_POLICY_ENGINE"
#: M6A.1: path of the controller poll log (``mapleleaf.controller-poll-v1``
#: JSONL, one line per policy-loop poll) written for every dynamic policy.
ENV_CONTROLLER_POLLS = "MAPLELEAF_CONTROLLER_POLLS"
#: File name of the poll log inside a trial's ``raw/`` directory.
CONTROLLER_POLL_LOG_FILENAME = "controller_polls.jsonl"
#: Nominal policy-loop poll interval of the controller (seconds).
DEFAULT_CONTROLLER_POLL_INTERVAL_S = 0.5
#: The only programs ``run_root_command`` may run in the root namespace.
ROOT_COMMAND_ALLOWLIST = ("tc", "ip")

UBUNTU_REFERENCE_ENV: Mapping[str, str] = {
    "os": "Ubuntu 24.04.5 LTS (amd64)",
    "kernel": "7.0.0-44-generic",
    "mininet_apt": "2.3.0-1.1",
    "openvswitch_apt": "3.3.9-0ubuntu0.24.04.1",
    "iperf3_apt": "3.16-1build2",
}


@dataclass(frozen=True)
class HostAddressing:
    """Deterministic Mininet-only host IP/MAC assignment (isolated from host NICs)."""

    node_id: str
    ip: str
    prefixlen: int
    mac: str

    @property
    def cidr(self) -> str:
        return f"{self.ip}/{self.prefixlen}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "ip": self.ip,
            "prefixlen": self.prefixlen,
            "mac": self.mac,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HostAddressing:
        return cls(
            node_id=str(data["node_id"]),
            ip=str(data["ip"]),
            prefixlen=int(data["prefixlen"]),
            mac=str(data["mac"]),
        )


@dataclass(frozen=True)
class SwitchPortBinding:
    """Deterministic mapping between a topology link endpoint and an OVS OpenFlow port."""

    switch_id: str
    dpid: int
    port_no: int
    interface_name: str
    peer_id: str
    peer_kind: str
    link_endpoints: tuple[str, str]
    capacity_bps: int
    delay_ms: int

    @property
    def link_id(self) -> str:
        return f"{self.link_endpoints[0]}-{self.link_endpoints[1]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "switch_id": self.switch_id,
            "dpid": self.dpid,
            "port_no": self.port_no,
            "interface_name": self.interface_name,
            "peer_id": self.peer_id,
            "peer_kind": self.peer_kind,
            "link_endpoints": list(self.link_endpoints),
            "capacity_bps": self.capacity_bps,
            "delay_ms": self.delay_ms,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SwitchPortBinding:
        ends = data["link_endpoints"]
        return cls(
            switch_id=str(data["switch_id"]),
            dpid=int(data["dpid"]),
            port_no=int(data["port_no"]),
            interface_name=str(data["interface_name"]),
            peer_id=str(data["peer_id"]),
            peer_kind=str(data["peer_kind"]),
            link_endpoints=(str(ends[0]), str(ends[1])),
            capacity_bps=int(data["capacity_bps"]),
            delay_ms=int(data["delay_ms"]),
        )


@dataclass(frozen=True)
class SwitchFlowRule:
    """Static OpenFlow 1.3 forwarding rule derived from a shortest-path route."""

    switch_id: str
    dpid: int
    priority: int
    in_port: int
    eth_dst: str
    ipv4_dst: str | None
    out_port: int
    path_src: str
    path_dst: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "switch_id": self.switch_id,
            "dpid": self.dpid,
            "priority": self.priority,
            "in_port": self.in_port,
            "eth_dst": self.eth_dst,
            "ipv4_dst": self.ipv4_dst,
            "out_port": self.out_port,
            "path_src": self.path_src,
            "path_dst": self.path_dst,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SwitchFlowRule:
        ipv4_dst = data.get("ipv4_dst")
        return cls(
            switch_id=str(data["switch_id"]),
            dpid=int(data["dpid"]),
            priority=int(data["priority"]),
            in_port=int(data["in_port"]),
            eth_dst=str(data["eth_dst"]),
            ipv4_dst=None if ipv4_dst is None else str(ipv4_dst),
            out_port=int(data["out_port"]),
            path_src=str(data["path_src"]),
            path_dst=str(data["path_dst"]),
        )


@dataclass(frozen=True)
class RoutePlan:
    """Complete deterministic topology, addressing, port-map, and OpenFlow 1.3 rule plan."""

    topology_id: str
    topology_version: int
    policy_id: str
    policy_version: int
    hosts: Mapping[str, HostAddressing]
    switch_dpids: Mapping[str, int]
    port_bindings: tuple[SwitchPortBinding, ...]
    routes: Mapping[str, tuple[str, ...]]
    flow_rules: tuple[SwitchFlowRule, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "topology_id": self.topology_id,
            "topology_version": self.topology_version,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "hosts": {k: v.to_dict() for k, v in sorted(self.hosts.items())},
            "switch_dpids": dict(sorted(self.switch_dpids.items())),
            "port_bindings": [b.to_dict() for b in self.port_bindings],
            "routes": {k: list(v) for k, v in sorted(self.routes.items())},
            "flow_rules": [r.to_dict() for r in self.flow_rules],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RoutePlan:
        return cls(
            topology_id=str(data["topology_id"]),
            topology_version=int(data["topology_version"]),
            policy_id=str(data["policy_id"]),
            policy_version=int(data["policy_version"]),
            hosts={
                str(k): HostAddressing.from_dict(v)
                for k, v in data["hosts"].items()
            },
            switch_dpids={str(k): int(v) for k, v in data["switch_dpids"].items()},
            port_bindings=tuple(
                SwitchPortBinding.from_dict(b) for b in data["port_bindings"]
            ),
            routes={
                str(k): tuple(str(n) for n in v)
                for k, v in data["routes"].items()
            },
            flow_rules=tuple(
                SwitchFlowRule.from_dict(r) for r in data["flow_rules"]
            ),
        )


@dataclass(frozen=True)
class ControllerEvent:
    """One timestamped OpenFlow 1.3 controller event written as JSONL."""

    timestamp_s: float
    monotonic_s: float
    event_type: str
    dpid: int
    switch_id: str | None
    detail: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp_s": self.timestamp_s,
            "monotonic_s": self.monotonic_s,
            "event_type": self.event_type,
            "dpid": self.dpid,
            "switch_id": self.switch_id,
            "detail": dict(self.detail),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ControllerEvent:
        switch_id = data.get("switch_id")
        return cls(
            timestamp_s=float(data["timestamp_s"]),
            monotonic_s=float(data["monotonic_s"]),
            event_type=str(data["event_type"]),
            dpid=int(data["dpid"]),
            switch_id=None if switch_id is None else str(switch_id),
            detail=dict(data.get("detail", {})),
        )


@dataclass(frozen=True)
class LinkCounterSample:
    """Cumulative byte/packet counter snapshot for one emulated link interface."""

    elapsed_s: float
    link_id: str
    endpoints: tuple[str, str]
    interface_name: str
    capacity_bps: int
    tx_bytes: int
    rx_bytes: int
    tx_packets: int
    rx_packets: int
    tx_dropped: int
    rx_dropped: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "elapsed_s": self.elapsed_s,
            "link_id": self.link_id,
            "endpoints": list(self.endpoints),
            "interface_name": self.interface_name,
            "capacity_bps": self.capacity_bps,
            "tx_bytes": self.tx_bytes,
            "rx_bytes": self.rx_bytes,
            "tx_packets": self.tx_packets,
            "rx_packets": self.rx_packets,
            "tx_dropped": self.tx_dropped,
            "rx_dropped": self.rx_dropped,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LinkCounterSample:
        ends = data["endpoints"]
        return cls(
            elapsed_s=float(data["elapsed_s"]),
            link_id=str(data["link_id"]),
            endpoints=(str(ends[0]), str(ends[1])),
            interface_name=str(data["interface_name"]),
            capacity_bps=int(data["capacity_bps"]),
            tx_bytes=int(data["tx_bytes"]),
            rx_bytes=int(data["rx_bytes"]),
            tx_packets=int(data["tx_packets"]),
            rx_packets=int(data["rx_packets"]),
            tx_dropped=int(data["tx_dropped"]),
            rx_dropped=int(data["rx_dropped"]),
        )


@dataclass(frozen=True)
class HostCommandResult:
    """Result of executing a command inside a Mininet host namespace."""

    host_id: str
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    started_s: float
    ended_s: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "host_id": self.host_id,
            "command": list(self.command),
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "started_s": self.started_s,
            "ended_s": self.ended_s,
        }


@dataclass(frozen=True)
class TeardownReport:
    """Post-teardown hygiene verification (zero leftover OVS bridges / Mininet links)."""

    clean: bool
    leftover_bridges: tuple[str, ...]
    leftover_interfaces: tuple[str, ...]
    errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean": self.clean,
            "leftover_bridges": list(self.leftover_bridges),
            "leftover_interfaces": list(self.leftover_interfaces),
            "errors": list(self.errors),
        }


@dataclass(frozen=True)
class SmokeTestResult:
    """Result of the M2B OpenFlow 1.3 controller + Mininet switch smoke test."""

    passed: bool
    controller_connected_switches: tuple[int, ...]
    rules_installed: int
    ping_transmitted: int
    ping_received: int
    ping_loss_pct: float
    rtt_avg_ms: float | None
    teardown_clean: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "controller_connected_switches": list(self.controller_connected_switches),
            "rules_installed": self.rules_installed,
            "ping_transmitted": self.ping_transmitted,
            "ping_received": self.ping_received,
            "ping_loss_pct": self.ping_loss_pct,
            "rtt_avg_ms": self.rtt_avg_ms,
            "teardown_clean": self.teardown_clean,
            "detail": self.detail,
        }


@runtime_checkable
class ManagedProcess(Protocol):
    """Background process started inside a Mininet host namespace."""

    def wait(self, timeout_s: float | None = None) -> HostCommandResult: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


@runtime_checkable
class RootCommandRunner(Protocol):
    """M6A.1: run an allow-listed (``tc``/``ip``) command in the root namespace.

    Kept separate from :class:`EmulationBackend` so existing backends that do
    not offer it still satisfy that protocol.
    """

    def run_root_command(
        self, argv: Sequence[str], *, timeout_s: float
    ) -> HostCommandResult: ...


@runtime_checkable
class EmulationBackend(Protocol):
    """Interface between mapleleaf.runner and the Mininet/OS-Ken backend."""

    def start(
        self,
        plan: RoutePlan,
        *,
        controller_events_path: Path,
        controller_ready_path: Path,
        controller_host: str = DEFAULT_CONTROLLER_HOST,
        controller_port: int = DEFAULT_CONTROLLER_PORT,
        routing_policy: str = ROUTING_POLICY_CONVENTIONAL,
        decision_log_path: "str | None" = None,
    ) -> None: ...

    def wait_for_switches(self, timeout_s: float = 15.0) -> tuple[int, ...]: ...

    def run_host_command(
        self,
        host_id: str,
        command: Sequence[str],
        *,
        timeout_s: float | None = None,
    ) -> HostCommandResult: ...

    def start_host_process(
        self,
        host_id: str,
        command: Sequence[str],
    ) -> ManagedProcess: ...

    def read_link_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]: ...

    def stop(self) -> TeardownReport: ...

    def smoke_test(
        self,
        *,
        controller_events_path: Path,
        controller_ready_path: Path,
    ) -> SmokeTestResult: ...
