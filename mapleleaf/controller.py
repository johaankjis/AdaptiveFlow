"""MapleLeaf M2B baseline OpenFlow 1.3 controller.

Two layers live in this module:

* A pure-Python core (standard library only) that is importable and unit
  testable on any machine, including hosts without OS-Ken:

  - :class:`BaselineRuleEngine` loads a :class:`~mapleleaf.emulation_contracts.RoutePlan`,
    validates it, groups its static :class:`SwitchFlowRule` entries by DPID
    and formats OpenFlow 1.3 match/action specifications.
  - :func:`append_controller_event`, :func:`write_ready_marker`,
    :func:`read_controller_events` and :func:`summarize_controller_events`
    implement the controller IPC files named by ``ENV_CONTROLLER_EVENTS`` and
    ``ENV_CONTROLLER_READY``.

* A thin OS-Ken application, :class:`BaselineOpenFlow13Controller`, that is
  only defined when ``os_ken`` is importable.  os-ken >= 4.0 removed the
  ``osken-manager`` CLI, so the application is loaded with the in-repo
  compatibility launcher::

      python3 scripts/osken_launcher.py --ofp-listen-host 127.0.0.1 \\
          --ofp-tcp-listen-port 6653 mapleleaf.controller

  which drives the supported ``os_ken.base.app_manager.AppManager.run_apps``
  API (falling back to a legacy ``osken-manager`` binary when one exists).

  On every ``EventOFPSwitchFeatures`` it installs a priority-0 table-miss
  *drop* rule plus the exact-match ARP and IPv4 unicast rules of the plan for
  that DPID, then sends a barrier.  Rules are installed once per switch
  connection and never modified mid-trial.  Unknown or looping traffic hits
  the table-miss drop rule, so nothing is ever flooded and no packet-in is
  ever generated.

  Dynamic policies (M6A.1) change routes mid-trial through precompiled
  candidate-route rules.  ``MAPLELEAF_ROUTING_POLICY`` names the policy:
  reactive runs the built-in engine; any other non-conventional policy runs
  the engine loaded from ``MAPLELEAF_POLICY_ENGINE`` (``package.module:factory``),
  the only way this controller reaches an external engine.  Both run through
  the shared :mod:`mapleleaf.policy_loop` every 0.5 s, which writes the
  decision log and the poll log (``MAPLELEAF_CONTROLLER_POLLS``).  The
  configuration and the engine are checked before readiness is announced.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from mapleleaf.emulation_contracts import (
    DEFAULT_CONTROLLER_HOST,
    DEFAULT_CONTROLLER_POLL_INTERVAL_S,
    DEFAULT_CONTROLLER_PORT,
    ENV_CONTROLLER_EVENTS,
    ENV_CONTROLLER_PLAN,
    ENV_CONTROLLER_POLLS,
    ENV_CONTROLLER_READY,
    ENV_DECISION_LOG,
    ENV_POLICY_ENGINE,
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    ControllerEvent,
    RoutePlan,
    SwitchFlowRule,
)

ETH_TYPE_IPV4 = 0x0800
ETH_TYPE_ARP = 0x0806
TABLE_MISS_PRIORITY = 0
READY_MARKER_SCHEMA = "mapleleaf.controller-ready-v1"

EVENT_CONTROLLER_READY = "controller_ready"
EVENT_SWITCH_CONNECTED = "switch_connected"
EVENT_SWITCH_UNKNOWN = "switch_unknown"
EVENT_FLOW_MOD_INSTALL = "flow_mod_install"
EVENT_FLOW_MOD_REMOVE = "flow_mod_remove"
EVENT_BARRIER_REPLY = "barrier_reply"
EVENT_SWITCH_DISCONNECTED = "switch_disconnected"
EVENT_REACTIVE_LOOP_ERROR = "reactive_loop_error"
#: M6A.1: a failed poll of an external policy engine's loop.
EVENT_POLICY_LOOP_ERROR = "policy_loop_error"
#: M6A.1: a dynamic policy configuration refused before readiness.
EVENT_POLICY_CONFIG_ERROR = "policy_config_error"

#: Every missing/unreadable-telemetry error message starts with this prefix.
#: ``scripts/verify_controller_startup.py`` relies on it to recognise the one
#: reactive-loop error that is expected when no switch interfaces exist.
MISSING_TELEMETRY_PREFIX = "missing telemetry"

_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


class ControllerPlanError(ValueError):
    """Raised when a RoutePlan is internally inconsistent for the controller."""


# ---------------------------------------------------------------------------
# Pure-Python rule engine
# ---------------------------------------------------------------------------


def load_route_plan(path: "str | os.PathLike[str]") -> RoutePlan:
    """Load the RoutePlan from a controller plan document at ``path``.

    Accepts both document shapes the runner writes: a bare RoutePlan
    (conventional) and the ``{"plan": ..., "candidate_routes": ...}``
    envelope (reactive).  There is deliberately a single reader
    (:func:`load_controller_configuration`): attempt 005 failed because
    this function only understood the bare shape while the OS-Ken app's
    ``__init__`` used it on the reactive envelope.
    """
    plan, _ = load_controller_configuration(path)
    return plan


# ---------------------------------------------------------------------------
# Reactive configuration consumption (M3.1)
# ---------------------------------------------------------------------------


def topology_from_plan(plan: RoutePlan):
    """Reconstruct a Topology from a plan for the reactive policy engine.

    ``plan.port_bindings`` holds one entry per switch *interface*, so each
    switch-to-switch link appears twice (once per direction).  Links are
    deduplicated by canonical (lexically ordered) endpoint pair before
    parsing; duplicate links would be rejected by ``parse_topology``.
    """
    from mapleleaf.topology import parse_topology

    links: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for b in plan.port_bindings:
        pair = (min(b.link_endpoints), max(b.link_endpoints))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        links.append(
            {
                "endpoints": list(b.link_endpoints),
                "capacity_bps": b.capacity_bps,
                "delay_ms": b.delay_ms,
            }
        )
    return parse_topology(
        {
            "schema_version": 1,
            "topology_id": plan.topology_id,
            "nodes": [{"id": hid, "kind": "host"} for hid in plan.hosts]
            + [{"id": sid, "kind": "switch"} for sid in plan.switch_dpids],
            "links": links,
        }
    )


def read_routing_config(environ: Mapping[str, str]) -> tuple[str, "str | None"]:
    """Read the reactive-routing configuration from the environment.

    Returns ``(routing_policy, decision_log_path)``.  A reactive controller
    MUST have a decision-log path: refusing to start otherwise is the M3.1
    fix for silently-unexecuted reactive trials.
    """
    policy = environ.get(ENV_ROUTING_POLICY, ROUTING_POLICY_CONVENTIONAL)
    decision_log = environ.get(ENV_DECISION_LOG) or None
    if policy == ROUTING_POLICY_REACTIVE and decision_log is None:
        raise ControllerPlanError(
            f"{ENV_DECISION_LOG} is not set; a reactive controller must "
            "have a decision log target (M3.1 guard)"
        )
    return policy, decision_log


def build_candidate_rule_table(
    plan: RoutePlan, candidate_rules: Mapping[str, Sequence[SwitchFlowRule]]
) -> dict[str, tuple[dict[str, Any], ...]]:
    """Index precompiled per-candidate-route flow specs by route key.

    ``candidate_rules`` maps a route key (e.g. ``"h1->h2|s1,s3,s4"``) to the
    alternate-route rule set written into the extended plan by the runner.
    """
    table: dict[str, tuple[dict[str, Any], ...]] = {}
    for key, rules in candidate_rules.items():
        specs: list[dict[str, Any]] = []
        for rule in rules:
            specs.extend(flow_specs_for_rule(rule))
        table[str(key)] = tuple(specs)
    return table


def _append_decision_record(path: "str | None", record: Mapping[str, Any]) -> None:
    """Append one validated decision record to the decision-log JSONL file."""
    if path is None:
        return
    from mapleleaf.decision_log import validate_decision_record

    validate_decision_record(dict(record))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(record), sort_keys=True, separators=(",", ":")) + "\n")
        fh.flush()


def build_link_deltas(
    bindings: Sequence[SwitchFlowRule] | Sequence[Any],
    previous: Mapping[str, int],
    current: Mapping[str, int],
) -> dict[str, int]:
    """Translate per-interface tx-byte deltas to canonical link-id deltas.

    M3.1 telemetry fix: the policy consumes link ids like ``"s1-s2"`` while
    counters are keyed by interface name.  A link's delta is the maximum of
    its two endpoint deltas (the busier direction defines link load).
    Missing or unreadable telemetry is an error, never "idle".
    """
    deltas: dict[str, list[int]] = {}
    for b in bindings:
        if b.peer_kind != "switch":
            continue  # host-facing segments are not policy-relevant
        link_id = f"{min(*b.link_endpoints)}-{max(*b.link_endpoints)}"
        if b.interface_name not in current:
            raise ControllerPlanError(
                f"{MISSING_TELEMETRY_PREFIX}: no counter sample for interface "
                f"{b.interface_name!r}; refusing to treat it as idle"
            )
        delta = max(
            deltas.get(link_id, [0, 0])[0],
            current[b.interface_name] - previous.get(b.interface_name, 0),
        )
        deltas[link_id] = [delta, 0]
    return {link: d[0] for link, d in deltas.items()}


# ---------------------------------------------------------------------------
# M6A.1: dynamic policies through the shared policy loop
# ---------------------------------------------------------------------------


def read_policy_configuration(environ: Mapping[str, str]):
    """Read and validate the full routing-policy configuration (M6A.1).

    ``MAPLELEAF_ROUTING_POLICY`` carries the policy ID itself.  Reactive keeps
    the M3.1 guard of :func:`read_routing_config` (a decision log is
    required).  Any other non-conventional policy needs
    ``MAPLELEAF_POLICY_ENGINE`` and ``MAPLELEAF_DECISION_LOG``.  Every refusal
    raises :class:`ControllerPlanError` before the controller announces
    readiness.  Returns a :class:`mapleleaf.policy_loop.PolicyConfiguration`.
    """
    from mapleleaf.policy_loop import PolicyEngineError, resolve_policy_configuration

    policy, decision_log = read_routing_config(environ)
    try:
        return resolve_policy_configuration(
            policy,
            decision_log=decision_log,
            engine_spec=environ.get(ENV_POLICY_ENGINE) or None,
            poll_log=environ.get(ENV_CONTROLLER_POLLS) or None,
        )
    except PolicyEngineError as exc:
        raise ControllerPlanError(str(exc)) from exc


class CandidateRuleForwarding:
    """ForwardingInterface whose route changes go to an ``apply`` callback.

    ``apply(route, install=...)`` installs or removes one candidate route's
    precompiled rules; ``calls`` records every operation in order.
    """

    def __init__(self, apply: Callable[..., None]) -> None:
        self._apply = apply
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def install_route(self, route: Sequence[str]) -> None:
        self.calls.append(("install", tuple(route)))
        self._apply(tuple(route), install=True)

    def remove_route(self, route: Sequence[str]) -> None:
        self.calls.append(("remove", tuple(route)))
        self._apply(tuple(route), install=False)


def build_policy_engine(
    plan: RoutePlan,
    config,
    forwarding,
    *,
    nominal_interval_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
    link_deltas: Callable[..., Mapping[str, int]] | None = None,
):
    """The engine of a dynamic policy, ready for the shared policy loop.

    Reactive: the unchanged ``ReactiveExecutionEngine`` behind a
    :class:`mapleleaf.policy_loop.ReactiveLoopAdapter`.  Any other policy:
    the engine built by the configured ``"package.module:factory"`` spec,
    whose ``policy_id`` must equal the configured one.  Raises
    :class:`ControllerPlanError` on refusal.
    """
    from mapleleaf.policy_loop import (
        PolicyEngineError,
        ReactiveLoopAdapter,
        load_policy_engine,
    )

    if not config.dynamic:
        raise ControllerPlanError(f"{config.policy_id!r} has no policy engine")
    if not config.external:
        from mapleleaf.reactive_execution import ReactiveExecutionEngine

        engine = ReactiveExecutionEngine(topology_from_plan(plan), forwarding)
        return ReactiveLoopAdapter(
            engine, plan, nominal_interval_s=nominal_interval_s,
            link_deltas=link_deltas or build_link_deltas,
        )
    try:
        engine = load_policy_engine(
            config.engine_spec, plan, config.policy_id, forwarding, dt_s=nominal_interval_s
        )
    except PolicyEngineError as exc:
        raise ControllerPlanError(str(exc)) from exc
    # The static plan installs one route at switch connection; an engine that
    # starts from another route would disagree with the forwarding plane.
    hosts = sorted(plan.hosts)
    installed = plan.routes.get(f"{hosts[0]}->{hosts[1]}") if len(hosts) >= 2 else None
    if installed is not None and tuple(engine.current_route) != tuple(installed):
        raise ControllerPlanError(
            f"policy engine starts on route {list(engine.current_route)}, but the "
            f"static plan installs {list(installed)}"
        )
    return engine


def make_sysfs_snapshot_reader(
    plan: RoutePlan, sysfs_net_root: str = "/sys/class/net"
) -> Callable[[], dict[str, dict[str, int]]]:
    """Reader of ``tx_bytes``/``rx_bytes`` for every port binding of ``plan``.

    Unreadable counters raise :class:`ControllerPlanError` with the
    :data:`MISSING_TELEMETRY_PREFIX`; they are never read as idle.
    """
    from mapleleaf.policy_loop import read_sysfs_snapshot, snapshot_interfaces

    interfaces = snapshot_interfaces(plan)

    def read() -> dict[str, dict[str, int]]:
        return read_sysfs_snapshot(
            interfaces, sysfs_net_root=sysfs_net_root, error_type=ControllerPlanError
        )

    return read


def build_policy_loop(
    plan: RoutePlan,
    config,
    engine,
    *,
    read_snapshot: Callable[[], Mapping[str, Mapping[str, int]]],
    monotonic_clock: Callable[[], float],
    wall_clock: Callable[[], float],
    nominal_interval_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
):
    """The shared :class:`mapleleaf.policy_loop.PolicyLoop` for the controller."""
    from mapleleaf.policy_loop import PolicyLoop, snapshot_interfaces

    return PolicyLoop(
        engine,
        policy_id=config.policy_id,
        read_snapshot=read_snapshot,
        interfaces=snapshot_interfaces(plan),
        monotonic_clock=monotonic_clock,
        wall_clock=wall_clock,
        decision_log_path=config.decision_log,
        poll_log_path=config.poll_log,
        nominal_interval_s=nominal_interval_s,
        telemetry_error=ControllerPlanError,
    )


def loop_error_event_type(config) -> str:
    """Reactive keeps ``reactive_loop_error``; external engines use ``policy_loop_error``."""
    return EVENT_POLICY_LOOP_ERROR if config.external else EVENT_REACTIVE_LOOP_ERROR


def run_policy_poll(loop, event_log: "ControllerEventLog", *, error_event: str):
    """One guarded poll: any failure becomes a controller event, then re-raises.

    Never dies silently (audit H2): a :class:`ControllerPlanError` is
    reported with its message, any other exception with its type name.
    """
    try:
        return loop.step()
    except ControllerPlanError as exc:
        event_log.emit(error_event, 0, None, {"error": str(exc)})
        raise
    except Exception as exc:  # noqa: BLE001 - every loop failure is observable
        event_log.emit(error_event, 0, None, {"error": f"{type(exc).__name__}: {exc}"})
        raise


def load_controller_configuration(
    plan_path: "str | os.PathLike[str]",
) -> tuple[RoutePlan, "dict[tuple[str, ...], tuple] | None"]:
    """Load the plan JSON and (optionally) precompiled candidate routes.

    The runner may write ``{"plan": {...}, "candidate_routes":
    {"<route-key>": [rule, ...]}}``.  A bare RoutePlan document is also
    accepted (conventional mode).  Returns the plan and a route-tuple ->
    flow-spec-tuple mapping (None when absent).
    """
    with open(plan_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if "plan" in data:
        plan = RoutePlan.from_dict(data["plan"])
        candidate_rules: "dict[tuple[str, ...], tuple] | None" = None
        rules_by_key = data.get("candidate_routes")
        if rules_by_key is not None:
            candidate_rules = {}
            for key, rules in rules_by_key.items():
                route = _route_from_key(key)
                dpid = [SwitchFlowRule.from_dict(r) for r in rules]
                specs: list[tuple[int, dict[str, Any]]] = []
                for rule in dpid:
                    for spec in flow_specs_for_rule(rule):
                        specs.append((rule.dpid, spec))
                candidate_rules[route] = tuple(specs)
        return plan, candidate_rules
    return RoutePlan.from_dict(data), None


def _route_from_key(key: str) -> tuple[str, ...]:
    """'h1->h2|s1,s2,s4' -> ('h1','s1','s2','s4','h2')."""
    head, _, mid = key.partition("|")
    src, dst = head.split("->")
    return (src, *(n for n in mid.split(",") if n), dst)


def validate_candidate_rules(
    topology, candidate_rules: "Mapping[tuple[str, ...], tuple] | None"
) -> None:
    """Startup preflight: every candidate route must have precompiled rules.

    M3.2: prevents the attempt-003 failure mode (decision to switch with no
    rules to install) from reaching runtime.
    """
    if candidate_rules is None:
        raise ControllerPlanError(
            "reactive controller started without candidate route rules; "
            "the runner must write candidate_routes into the plan document"
        )
    from mapleleaf.reactive import candidate_routes

    host_ids = sorted(n.id for n in topology.nodes if n.kind == "host")
    # Review finding 2: the policy endpoints are hosts[0] -> hosts[1]; the
    # precompiled set must cover exactly that pair for any host count.
    src, dst = host_ids[0], host_ids[1]
    missing = []
    for route in candidate_routes(topology, src, dst):
        if route not in candidate_rules or not candidate_rules[route]:
            missing.append(route)
    if missing:
        raise ControllerPlanError(
            "candidate route rules incomplete; missing: "
            + "; ".join("->".join(r) for r in missing)
        )


def build_strict_delete_mod(datapath: Any, spec: Mapping[str, Any]) -> Any:
    """Strict flow removal whose priority and match mirror the install.

    OFPFC_DELETE_STRICT requires the deletion request to match the
    installed flow exactly, including its priority.
    """
    ofp = datapath.ofproto
    parser = datapath.ofproto_parser
    match = parser.OFPMatch(**spec["match"])
    return parser.OFPFlowMod(
        datapath=datapath,
        table_id=spec["table_id"],
        command=ofp.OFPFC_DELETE_STRICT,
        priority=spec["priority"],
        out_port=ofp.OFPP_ANY,
        match=match,
    )


class BaselineRuleEngine:
    """Validated, DPID-indexed view of a RoutePlan's static OpenFlow 1.3 rules."""

    def __init__(self, plan: RoutePlan) -> None:
        self.plan = plan
        validate_route_plan(plan)
        self._switch_by_dpid = {dpid: sw for sw, dpid in plan.switch_dpids.items()}
        grouped: dict[int, list[SwitchFlowRule]] = {
            dpid: [] for dpid in plan.switch_dpids.values()
        }
        for rule in plan.flow_rules:
            grouped[rule.dpid].append(rule)
        self._rules_by_dpid = {
            dpid: tuple(sorted(rules, key=_rule_sort_key))
            for dpid, rules in grouped.items()
        }

    # -- construction -------------------------------------------------------

    @classmethod
    def from_path(cls, path: "str | os.PathLike[str]") -> BaselineRuleEngine:
        return cls(load_route_plan(path))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> BaselineRuleEngine:
        env = os.environ if environ is None else environ
        path = env.get(ENV_CONTROLLER_PLAN)
        if not path:
            raise ControllerPlanError(
                f"{ENV_CONTROLLER_PLAN} is not set; cannot load the route plan"
            )
        return cls.from_path(path)

    # -- lookups ------------------------------------------------------------

    def dpids(self) -> tuple[int, ...]:
        return tuple(sorted(self._switch_by_dpid))

    def has_dpid(self, dpid: int) -> bool:
        return dpid in self._switch_by_dpid

    def switch_id_for_dpid(self, dpid: int) -> str | None:
        return self._switch_by_dpid.get(dpid)

    def rules_for_dpid(self, dpid: int) -> tuple[SwitchFlowRule, ...]:
        return self._rules_by_dpid.get(dpid, ())

    @property
    def rule_count(self) -> int:
        return len(self.plan.flow_rules)

    # -- OpenFlow 1.3 spec formatting --------------------------------------

    def flow_specs_for_dpid(self, dpid: int) -> list[dict[str, Any]]:
        """OpenFlow 1.3 flow specs for ``dpid``: table-miss drop first.

        Unknown DPIDs receive only the table-miss drop rule so they can never
        flood traffic.
        """
        specs = [table_miss_drop_spec()]
        for rule in self.rules_for_dpid(dpid):
            specs.extend(flow_specs_for_rule(rule))
        return specs

    def expected_flow_mod_count(self, dpid: int) -> int:
        return len(self.flow_specs_for_dpid(dpid))


def table_miss_drop_spec() -> dict[str, Any]:
    """Priority-0 match-all rule with no instructions (OpenFlow 1.3 drop)."""
    return {
        "kind": "table_miss_drop",
        "table_id": 0,
        "priority": TABLE_MISS_PRIORITY,
        "match": {},
        "actions": [],
    }


def flow_specs_for_rule(rule: SwitchFlowRule) -> list[dict[str, Any]]:
    """Exact-match specs for one SwitchFlowRule (IPv4 + ARP, or plain L2)."""
    actions = [{"type": "output", "port": rule.out_port}]
    common = {
        "table_id": 0,
        "priority": rule.priority,
        "actions": actions,
        "path_src": rule.path_src,
        "path_dst": rule.path_dst,
    }
    if rule.ipv4_dst is None:
        return [
            dict(
                common,
                kind="l2_unicast",
                match={"in_port": rule.in_port, "eth_dst": rule.eth_dst},
            )
        ]
    return [
        dict(
            common,
            kind="ipv4_unicast",
            match={
                "in_port": rule.in_port,
                "eth_type": ETH_TYPE_IPV4,
                "eth_dst": rule.eth_dst,
                "ipv4_dst": rule.ipv4_dst,
            },
            actions=[dict(a) for a in actions],
        ),
        dict(
            common,
            kind="arp_unicast",
            match={
                "in_port": rule.in_port,
                "eth_type": ETH_TYPE_ARP,
                "eth_dst": rule.eth_dst,
            },
            actions=[dict(a) for a in actions],
        ),
    ]


def _rule_sort_key(rule: SwitchFlowRule) -> tuple:
    return (rule.dpid, rule.in_port, rule.eth_dst, rule.ipv4_dst or "", rule.out_port)


def validate_route_plan(plan: RoutePlan) -> None:
    """Check DPID / port / MAC / IP consistency.  Raises ControllerPlanError."""
    dpids = list(plan.switch_dpids.values())
    if len(set(dpids)) != len(dpids):
        raise ControllerPlanError("duplicate DPIDs in switch_dpids")
    for sw, dpid in plan.switch_dpids.items():
        if dpid <= 0 or dpid >= 1 << 64:
            raise ControllerPlanError(f"switch {sw}: DPID {dpid} out of range")

    ports: dict[str, set[int]] = {sw: set() for sw in plan.switch_dpids}
    for b in plan.port_bindings:
        if b.switch_id not in plan.switch_dpids:
            raise ControllerPlanError(f"port binding for unknown switch {b.switch_id!r}")
        if b.dpid != plan.switch_dpids[b.switch_id]:
            raise ControllerPlanError(
                f"port binding {b.interface_name}: dpid {b.dpid} != "
                f"{plan.switch_dpids[b.switch_id]}"
            )
        if b.port_no <= 0 or b.port_no in ports[b.switch_id]:
            raise ControllerPlanError(
                f"switch {b.switch_id}: invalid or duplicate port {b.port_no}"
            )
        ports[b.switch_id].add(b.port_no)

    host_by_mac: dict[str, Any] = {}
    for hid, h in plan.hosts.items():
        if h.node_id != hid:
            raise ControllerPlanError(f"host key {hid!r} != node_id {h.node_id!r}")
        if not _MAC_RE.match(h.mac):
            raise ControllerPlanError(f"host {hid}: malformed MAC {h.mac!r}")
        if h.mac in host_by_mac:
            raise ControllerPlanError(f"duplicate host MAC {h.mac}")
        try:
            ipaddress.IPv4Address(h.ip)
        except ValueError as exc:
            raise ControllerPlanError(f"host {hid}: malformed IPv4 {h.ip!r}") from exc
        host_by_mac[h.mac] = h

    seen: dict[tuple, int] = {}
    for r in plan.flow_rules:
        if r.switch_id not in plan.switch_dpids:
            raise ControllerPlanError(f"flow rule for unknown switch {r.switch_id!r}")
        if r.dpid != plan.switch_dpids[r.switch_id]:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: dpid {r.dpid} != "
                f"{plan.switch_dpids[r.switch_id]}"
            )
        if r.priority <= TABLE_MISS_PRIORITY:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: priority must exceed table-miss"
            )
        for label, port in (("in_port", r.in_port), ("out_port", r.out_port)):
            if port not in ports[r.switch_id]:
                raise ControllerPlanError(
                    f"flow rule on {r.switch_id}: {label} {port} is not a bound port"
                )
        if r.in_port == r.out_port:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: in_port == out_port ({r.in_port})"
            )
        host = host_by_mac.get(r.eth_dst)
        if host is None:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: eth_dst {r.eth_dst} is not a plan host"
            )
        if host.node_id != r.path_dst:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: eth_dst {r.eth_dst} belongs to "
                f"{host.node_id}, not path_dst {r.path_dst}"
            )
        if r.ipv4_dst is not None and r.ipv4_dst != host.ip:
            raise ControllerPlanError(
                f"flow rule on {r.switch_id}: ipv4_dst {r.ipv4_dst} != {host.ip}"
            )
        match_key = (r.dpid, r.priority, r.in_port, r.eth_dst, r.ipv4_dst)
        prior = seen.get(match_key)
        if prior is not None and prior != r.out_port:
            raise ControllerPlanError(
                f"conflicting flow rules on {r.switch_id} for match {match_key}"
            )
        seen[match_key] = r.out_port


# ---------------------------------------------------------------------------
# IPC files: events JSONL and readiness marker
# ---------------------------------------------------------------------------


def make_controller_event(
    event_type: str,
    dpid: int,
    switch_id: str | None,
    detail: Mapping[str, Any] | None = None,
    *,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
) -> ControllerEvent:
    return ControllerEvent(
        timestamp_s=clock(),
        monotonic_s=monotonic(),
        event_type=event_type,
        dpid=int(dpid),
        switch_id=switch_id,
        detail=dict(detail or {}),
    )


def append_controller_event(path: "str | os.PathLike[str]", event: ControllerEvent) -> None:
    """Append one JSONL line with a single O_APPEND write, flushed to disk."""
    line = json.dumps(event.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
    data = line.encode("utf-8")
    fd = os.open(os.fspath(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        written = 0
        while written < len(data):
            written += os.write(fd, data[written:])
        os.fsync(fd)
    finally:
        os.close(fd)


def read_controller_events(
    path: "str | os.PathLike[str]", offset: int = 0
) -> tuple[list[ControllerEvent], int]:
    """Read complete JSONL events from byte ``offset``.

    Returns ``(events, next_offset)``.  A trailing partial line (no newline
    yet) is left unread so a concurrent writer is never observed mid-line.
    """
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    events = []
    for raw in data[: end + 1].splitlines():
        if raw.strip():
            events.append(ControllerEvent.from_dict(json.loads(raw.decode("utf-8"))))
    return events, offset + end + 1


@dataclass(frozen=True)
class ControllerEventSummary:
    connected_dpids: tuple[int, ...]
    confirmed_dpids: tuple[int, ...]
    unknown_dpids: tuple[int, ...]
    flow_mods_by_dpid: Mapping[int, int] = field(default_factory=dict)
    ready: bool = False

    @property
    def total_flow_mods(self) -> int:
        return sum(self.flow_mods_by_dpid.values())


def summarize_controller_events(events: Iterable[ControllerEvent]) -> ControllerEventSummary:
    connected: set[int] = set()
    confirmed: set[int] = set()
    unknown: set[int] = set()
    flow_mods: dict[int, int] = {}
    ready = False
    for ev in events:
        if ev.event_type == EVENT_CONTROLLER_READY:
            ready = True
        elif ev.event_type == EVENT_SWITCH_CONNECTED:
            connected.add(ev.dpid)
        elif ev.event_type == EVENT_SWITCH_UNKNOWN:
            unknown.add(ev.dpid)
        elif ev.event_type == EVENT_FLOW_MOD_INSTALL:
            flow_mods[ev.dpid] = flow_mods.get(ev.dpid, 0) + 1
        elif ev.event_type == EVENT_BARRIER_REPLY:
            confirmed.add(ev.dpid)
        elif ev.event_type == EVENT_SWITCH_DISCONNECTED:
            connected.discard(ev.dpid)
            confirmed.discard(ev.dpid)
    return ControllerEventSummary(
        connected_dpids=tuple(sorted(connected)),
        confirmed_dpids=tuple(sorted(confirmed)),
        unknown_dpids=tuple(sorted(unknown)),
        flow_mods_by_dpid=dict(sorted(flow_mods.items())),
        ready=ready,
    )


def build_ready_payload(
    engine: BaselineRuleEngine,
    *,
    controller_host: str,
    controller_port: int,
    listen_verified: bool,
    pid: int | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    plan = engine.plan
    return {
        "schema": READY_MARKER_SCHEMA,
        "ready": True,
        "pid": os.getpid() if pid is None else pid,
        "controller_host": controller_host,
        "controller_port": controller_port,
        "listen_verified": listen_verified,
        "topology_id": plan.topology_id,
        "policy_id": plan.policy_id,
        "policy_version": plan.policy_version,
        "dpids": list(engine.dpids()),
        "rule_count": engine.rule_count,
        "timestamp_s": clock(),
    }


def write_ready_marker(path: "str | os.PathLike[str]", payload: Mapping[str, Any]) -> None:
    """Atomically write the readiness JSON (temp file + os.replace)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ready-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(payload), fh, sort_keys=True, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_ready_marker(path: "str | os.PathLike[str]") -> dict[str, Any] | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and data.get("ready") is True else None


# ---------------------------------------------------------------------------
# Linux listener detection (/proc/net/tcp), used to confirm the OF socket
# ---------------------------------------------------------------------------

_TCP_LISTEN_STATE = "0A"


def parse_proc_net_tcp_listeners(text: str) -> set[tuple[str, int]]:
    """Return ``{(ipv4, port)}`` sockets in LISTEN state from /proc/net/tcp text."""
    listeners: set[tuple[str, int]] = set()
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4 or parts[3].upper() != _TCP_LISTEN_STATE:
            continue
        try:
            hex_ip, hex_port = parts[1].split(":")
            ip = str(ipaddress.IPv4Address(bytes.fromhex(hex_ip)[::-1]))
            listeners.add((ip, int(hex_port, 16)))
        except (ValueError, IndexError):
            continue
    return listeners


def is_listening(
    host: str, port: int, proc_tcp_path: "str | os.PathLike[str]" = "/proc/net/tcp"
) -> bool:
    try:
        text = Path(proc_tcp_path).read_text(encoding="ascii", errors="replace")
    except OSError:
        return False
    listeners = parse_proc_net_tcp_listeners(text)
    return (host, port) in listeners or ("0.0.0.0", port) in listeners


class ControllerEventLog:
    """Writes ControllerEvents to the JSONL path from ENV_CONTROLLER_EVENTS."""

    def __init__(
        self,
        path: "str | os.PathLike[str] | None",
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = None if path is None else Path(path)
        self._clock = clock
        self._monotonic = monotonic

    def emit(
        self,
        event_type: str,
        dpid: int,
        switch_id: str | None,
        detail: Mapping[str, Any] | None = None,
    ) -> ControllerEvent:
        event = make_controller_event(
            event_type, dpid, switch_id, detail,
            clock=self._clock, monotonic=self._monotonic,
        )
        if self.path is not None:
            append_controller_event(self.path, event)
        return event


# ---------------------------------------------------------------------------
# Guarded OS-Ken application (only when os_ken is importable)
# ---------------------------------------------------------------------------

try:  # pragma: no cover - exercised only where os_ken (or a stub) exists
    from os_ken.base import app_manager as _app_manager
    from os_ken.controller import ofp_event as _ofp_event
    from os_ken.controller.handler import (
        CONFIG_DISPATCHER as _CONFIG_DISPATCHER,
        DEAD_DISPATCHER as _DEAD_DISPATCHER,
        MAIN_DISPATCHER as _MAIN_DISPATCHER,
        set_ev_cls as _set_ev_cls,
    )
    from os_ken.lib import hub as _hub
    from os_ken.ofproto import ofproto_v1_3 as _ofproto_v1_3
except ImportError as _exc:
    OSKEN_AVAILABLE = False
    OSKEN_IMPORT_ERROR: str | None = f"{type(_exc).__name__}: {_exc}"
else:
    OSKEN_AVAILABLE = True
    OSKEN_IMPORT_ERROR = None

    def _listen_address() -> tuple[str, int]:
        host, port = DEFAULT_CONTROLLER_HOST, DEFAULT_CONTROLLER_PORT
        try:
            from os_ken import cfg as _cfg

            host = getattr(_cfg.CONF, "ofp_listen_host", None) or host
            port = int(getattr(_cfg.CONF, "ofp_tcp_listen_port", None) or port)
        except Exception:  # noqa: BLE001 - fall back to contract defaults
            pass
        return host, port

    class BaselineOpenFlow13Controller(_app_manager.OSKenApp):
        """Static shortest-path OpenFlow 1.3 controller (M2B baseline)."""

        OFP_VERSIONS = [_ofproto_v1_3.OFP_VERSION]
        READY_POLL_S = 0.1
        READY_TIMEOUT_S = 10.0

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.engine = BaselineRuleEngine.from_env()
            self.event_log = ControllerEventLog(os.environ.get(ENV_CONTROLLER_EVENTS))
            self.ready_path = os.environ.get(ENV_CONTROLLER_READY)
            self._installed: set[int] = set()
            self._datapaths: dict[int, Any] = {}
            self._candidate_rules: dict[tuple, tuple] = {}
            self._engine_loop = None
            self._policy_engine = None
            self._policy_config = None
            self._forwarding = None

        def start(self):  # type: ignore[override]
            try:
                config = read_policy_configuration(os.environ)
                if config.dynamic:
                    # Preflight and engine construction run BEFORE readiness
                    # is announced (review finding 3, M6A.1): a bad
                    # configuration or a refused engine never looks "ready".
                    self._run_policy_preflight(config)
            except Exception as exc:
                self.event_log.emit(
                    EVENT_POLICY_CONFIG_ERROR, 0, None,
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
                raise
            self._policy_config = config
            result = super().start()
            _hub.spawn(self._announce_ready)
            if config.dynamic:
                self._start_policy_loop(config)
            return result

        def _run_policy_preflight(self, config) -> None:
            """M3.2 candidate-rule completeness, then the policy engine."""
            plan_path = os.environ.get(ENV_CONTROLLER_PLAN)
            _, candidate_rules = load_controller_configuration(plan_path)
            validate_candidate_rules(self._topology_for_policy(), candidate_rules)
            self._candidate_rules = {
                route: list(specs) for route, specs in candidate_rules.items()
            }
            self._forwarding = CandidateRuleForwarding(self._apply_candidate_rules)
            self._policy_engine = build_policy_engine(
                self.engine.plan, config, self._forwarding,
                nominal_interval_s=self.REACTIVE_POLL_S,
                link_deltas=build_link_deltas,
            )

        #: Poll interval of the policy loop (seconds); contract 3.1: 0.5 s.
        REACTIVE_POLL_S = DEFAULT_CONTROLLER_POLL_INTERVAL_S

        @staticmethod
        def _counter_deltas(
            prev: Mapping[str, int], cur: Mapping[str, int]
        ) -> dict[str, int]:
            """Pure helper: per-interface tx-byte deltas between snapshots."""
            return {name: cur.get(name, 0) - prev.get(name, 0) for name in cur}

        def _start_policy_loop(self, config) -> None:
            """M6A.1: every dynamic policy runs through the shared policy loop.

            The reader takes ``tx_bytes`` and ``rx_bytes`` of every port
            binding (access and core) from sysfs; the clocks are read at
            call time.  Each failed poll is reported as a controller event
            (``reactive_loop_error`` or ``policy_loop_error``) and stops the
            loop; it never dies silently.
            """
            self._engine_loop = build_policy_loop(
                self.engine.plan, config, self._policy_engine,
                read_snapshot=make_sysfs_snapshot_reader(self.engine.plan),
                monotonic_clock=lambda: time.monotonic(),
                wall_clock=lambda: time.time(),
                nominal_interval_s=self.REACTIVE_POLL_S,
            )
            loop = self._engine_loop
            error_event = loop_error_event_type(config)

            def _poll() -> None:  # the live poll greenlet
                self._run_policy_polls(loop, error_event)

            _hub.spawn(_poll)

        def _run_policy_polls(self, loop, error_event: str, *, max_polls=None) -> None:
            """The live poll greenlet (M6A.1 review finding 3).

            Never polls before every planned switch has connected (the
            startup race; refuses after a bounded wait).  Then the warm-up
            poll runs IMMEDIATELY and later polls follow on the fixed
            ``REACTIVE_POLL_S`` grid of
            :func:`mapleleaf.policy_loop.run_poll_schedule`, so the first
            decision lands one interval after loop entry (see that
            function for the exact relation to the runner's ``t0``).  A
            failed poll is reported as an event and ends the greenlet.
            ``max_polls`` bounds the polls (tests only).
            """
            from mapleleaf.policy_loop import run_poll_schedule

            if not self._await_planned_switches(error_event):
                return
            run_poll_schedule(
                lambda: run_policy_poll(loop, self.event_log, error_event=error_event),
                sleep=_hub.sleep, monotonic=time.monotonic,
                interval_s=self.REACTIVE_POLL_S, max_polls=max_polls,
            )

        def _await_planned_switches(self, error_event: str) -> bool:
            """Wait (bounded) for switch features from every planned DPID.

            On timeout the loop refuses to start and one loop-error event
            (``policy_loop_error``, or ``reactive_loop_error`` for the
            reactive arm) names the missing DPIDs; no poll is made, so no
            poll log exists and the runner cannot verify the trial.  A
            missing interface after the switches connected is still a hard
            telemetry error of the first poll.
            """
            from mapleleaf.policy_loop import (
                SWITCH_WAIT_POLL_S,
                SWITCH_WAIT_TIMEOUT_S,
                wait_for_planned_switches,
            )

            missing = wait_for_planned_switches(
                self.engine.dpids(), lambda: tuple(self._installed),
                sleep=_hub.sleep, monotonic=time.monotonic,
                timeout_s=SWITCH_WAIT_TIMEOUT_S, poll_s=SWITCH_WAIT_POLL_S,
            )
            if not missing:
                return True
            self.event_log.emit(
                error_event, 0, None,
                {"error": f"policy loop refused to start: planned switch DPID(s) "
                          f"{list(missing)} did not connect within "
                          f"{SWITCH_WAIT_TIMEOUT_S}s"},
            )
            return False

        def _topology_for_policy(self):
            """Reconstruct a Topology from the plan for the policy engine."""
            return topology_from_plan(self.engine.plan)

        def _apply_candidate_rules(self, route, *, install: bool) -> None:  # pragma: no cover
            """Install or remove one candidate route's precompiled rules.

            Rules are grouped by their intended DPID (review finding 1):
            each spec is sent only to the switch it was compiled for.
            """
            specs = self._candidate_rules.get(tuple(route))
            if specs is None:
                raise ControllerPlanError(
                    f"no precompiled rules for candidate route {route}"
                )
            expected = set(self.engine.dpids())
            missing = expected - set(self._datapaths)
            if missing:
                raise ControllerPlanError(
                    "cannot apply route rules: switches not connected: "
                    + ", ".join(sorted(self.engine.switch_id_for_dpid(d) or str(d) for d in missing))
                )
            for dpid, spec in specs:
                if dpid not in self._datapaths:
                    # Malformed plan JSON could carry a foreign DPID.
                    raise ControllerPlanError(
                        f"candidate rule references unknown DPID {dpid}"
                    )
                datapath = self._datapaths[dpid]
                mod = self._flow_mod(datapath, spec)
                if not install:
                    mod = build_strict_delete_mod(datapath, spec)
                datapath.send_msg(mod)
                # Audit H1: rule swaps must be observable as flow_mod events
                # or the runner can never verify a reactive trial.
                self.event_log.emit(
                    EVENT_FLOW_MOD_INSTALL if install else EVENT_FLOW_MOD_REMOVE,
                    dpid,
                    self.engine.switch_id_for_dpid(dpid),
                    {"route": list(route), "kind": spec["kind"]},
                )

        def _announce_ready(self) -> None:
            host, port = _listen_address()
            deadline = time.monotonic() + self.READY_TIMEOUT_S
            verified = False
            while time.monotonic() < deadline:
                if is_listening(host, port):
                    verified = True
                    break
                _hub.sleep(self.READY_POLL_S)
            payload = build_ready_payload(
                self.engine,
                controller_host=host,
                controller_port=port,
                listen_verified=verified,
            )
            self.event_log.emit(EVENT_CONTROLLER_READY, 0, None, payload)
            if self.ready_path:
                write_ready_marker(self.ready_path, payload)

        @_set_ev_cls(_ofp_event.EventOFPSwitchFeatures, _CONFIG_DISPATCHER)
        def switch_features_handler(self, ev: Any) -> None:
            datapath = ev.msg.datapath
            dpid = int(datapath.id)
            self._datapaths[dpid] = datapath
            switch_id = self.engine.switch_id_for_dpid(dpid)
            known = switch_id is not None
            specs = self.engine.flow_specs_for_dpid(dpid)
            self.event_log.emit(
                EVENT_SWITCH_CONNECTED if known else EVENT_SWITCH_UNKNOWN,
                dpid,
                switch_id,
                {"known": known, "flow_mods_planned": len(specs)},
            )
            for spec in specs:
                datapath.send_msg(self._flow_mod(datapath, spec))
                self.event_log.emit(
                    EVENT_FLOW_MOD_INSTALL,
                    dpid,
                    switch_id,
                    {
                        "kind": spec["kind"],
                        "table_id": spec["table_id"],
                        "priority": spec["priority"],
                        "match": spec["match"],
                        "actions": spec["actions"],
                    },
                )
            parser = datapath.ofproto_parser
            datapath.send_msg(parser.OFPBarrierRequest(datapath))
            self._installed.add(dpid)

        @_set_ev_cls(
            _ofp_event.EventOFPBarrierReply, [_CONFIG_DISPATCHER, _MAIN_DISPATCHER]
        )
        def barrier_reply_handler(self, ev: Any) -> None:
            dpid = int(ev.msg.datapath.id)
            self.event_log.emit(
                EVENT_BARRIER_REPLY,
                dpid,
                self.engine.switch_id_for_dpid(dpid),
                {"installed": dpid in self._installed},
            )

        @_set_ev_cls(_ofp_event.EventOFPStateChange, [_MAIN_DISPATCHER, _DEAD_DISPATCHER])
        def state_change_handler(self, ev: Any) -> None:
            if ev.state != _DEAD_DISPATCHER:
                return
            dpid = getattr(ev.datapath, "id", None)
            if dpid is None:
                return
            self._installed.discard(int(dpid))
            self.event_log.emit(
                EVENT_SWITCH_DISCONNECTED,
                int(dpid),
                self.engine.switch_id_for_dpid(int(dpid)),
                {},
            )

        @staticmethod
        def _flow_mod_removal(datapath: Any, spec: Mapping[str, Any]) -> Any:
            """Strict flow removal; priority and match must match exactly."""
            return build_strict_delete_mod(datapath, spec)

        @staticmethod
        def _flow_mod(datapath: Any, spec: Mapping[str, Any]) -> Any:
            ofp = datapath.ofproto
            parser = datapath.ofproto_parser
            match = parser.OFPMatch(**spec["match"])
            actions = [
                parser.OFPActionOutput(a["port"])
                for a in spec["actions"]
                if a["type"] == "output"
            ]
            instructions = (
                [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
                if actions
                else []  # empty instruction set == drop in OpenFlow 1.3
            )
            return parser.OFPFlowMod(
                datapath=datapath,
                table_id=spec["table_id"],
                command=ofp.OFPFC_ADD,
                idle_timeout=0,
                hard_timeout=0,
                priority=spec["priority"],
                match=match,
                instructions=instructions,
            )


__all__ = [
    "BaselineRuleEngine",
    "CandidateRuleForwarding",
    "ControllerEventLog",
    "ControllerEventSummary",
    "ControllerPlanError",
    "ETH_TYPE_ARP",
    "ETH_TYPE_IPV4",
    "EVENT_BARRIER_REPLY",
    "EVENT_CONTROLLER_READY",
    "EVENT_FLOW_MOD_INSTALL",
    "EVENT_POLICY_CONFIG_ERROR",
    "EVENT_POLICY_LOOP_ERROR",
    "EVENT_REACTIVE_LOOP_ERROR",
    "EVENT_SWITCH_CONNECTED",
    "EVENT_SWITCH_DISCONNECTED",
    "EVENT_SWITCH_UNKNOWN",
    "MISSING_TELEMETRY_PREFIX",
    "OSKEN_AVAILABLE",
    "OSKEN_IMPORT_ERROR",
    "READY_MARKER_SCHEMA",
    "TABLE_MISS_PRIORITY",
    "append_controller_event",
    "build_candidate_rule_table",
    "build_link_deltas",
    "build_policy_engine",
    "build_policy_loop",
    "build_strict_delete_mod",
    "load_controller_configuration",
    "validate_candidate_rules",
    "build_ready_payload",
    "flow_specs_for_rule",
    "is_listening",
    "load_route_plan",
    "loop_error_event_type",
    "make_sysfs_snapshot_reader",
    "make_controller_event",
    "parse_proc_net_tcp_listeners",
    "read_controller_events",
    "read_policy_configuration",
    "read_ready_marker",
    "read_routing_config",
    "run_policy_poll",
    "summarize_controller_events",
    "table_miss_drop_spec",
    "topology_from_plan",
    "validate_route_plan",
    "write_ready_marker",
] + (["BaselineOpenFlow13Controller"] if OSKEN_AVAILABLE else [])
