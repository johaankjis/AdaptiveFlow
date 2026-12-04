"""AdaptiveFlow execution engine for live interface counters (M5E).

:class:`AdaptiveFlowExecutionEngine` binds one registered AdaptiveFlow arm
(``adaptiveflow-r1`` or ``adaptiveflow-r1-no-forecast``, built by its
``adaptiveflow.study.ABLATIONS`` factory) to a
:class:`mapleleaf.reactive_execution.ForwardingInterface`, in the same shape
as :class:`mapleleaf.reactive_execution.ReactiveExecutionEngine`.  It is
ready for the controller to call in M6A; the controller is not wired to it.
Offline, :func:`adaptiveflow.mock_experiment.run_mock_experiment` with
``execution_path="forwarding-engine"`` (M5F) drives it through the simulator
with deterministic counter telemetry and a recording fake forwarding plane.

Telemetry adapter
-----------------
Each call to :meth:`AdaptiveFlowExecutionEngine.observe` takes one snapshot of
cumulative interface counters, ``{interface_name: {"tx_bytes": int,
"rx_bytes": int}}``, for the switch interfaces of ``plan.port_bindings``.
Rates are ``(current - previous) * 8 / elapsed_s`` against the previous
snapshot, where ``elapsed_s`` is the difference of the explicit monotonic
times of the two snapshots.  Per link (canonical ``"a-b"`` ids, as in
:func:`adaptiveflow.network.link_id`):

* the source host's access link (the *ingress*): ``rx_bytes`` of the switch
  port facing the source host, i.e. what the source sent into the network;
* every other host access link, including the destination's (the
  *egress*): ``tx_bytes`` of the switch port facing that host, i.e. what the
  network delivered to it;
* a switch-to-switch (core) link: the larger of the ``tx_bytes`` deltas of
  its two switch interfaces, the convention of the live reactive loop
  (:func:`mapleleaf.controller.build_link_deltas`: the busier direction
  defines link load).

These rates become an :class:`adaptiveflow.policies.Observation` exactly as
the simulator builds one (``ingress_rate_bps``/``egress_rate_bps`` are the
rates of the ingress and egress access links) and the registered policy
decides.  Nothing about the decision rule is re-implemented here.

Explicit failure handling
-------------------------
* The first snapshot has no predecessor, so no rate exists: it is a
  *warm-up* observation.  The snapshot is validated and stored, the policy is
  not consulted, nothing is forwarded and :meth:`observe` returns ``None``.
* A required interface missing from a snapshot, a missing or non-integer
  counter, a counter that goes backwards, or a monotonic time that does not
  increase raises :class:`TelemetryError` and changes no state.  Missing
  data is never read as idle.
* An arm that is not a registered AdaptiveFlow arm raises :class:`ValueError`.
* On a route change the previous route is removed, then the new one is
  installed (the ordering of the reactive engine).  If the forwarding plane
  raises, the engine is marked failed and every later call raises
  :class:`EngineFailedError`: the policy's route and the forwarding plane
  can no longer be assumed to agree.

The engine is pure: it reads no clock and performs no I/O.  ``monotonic_s``
and ``timestamp_s`` are explicit arguments, as is the nominal
``decision_latency_s`` written into each record.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from mapleleaf.decision_log import SCHEMA_NAME, validate_decision_record
from mapleleaf.emulation_contracts import RoutePlan, SwitchPortBinding
from mapleleaf.reactive_execution import ForwardingInterface
from mapleleaf.topology import Topology

from .network import FluidNetwork, link_id
from .policies import AdaptiveFlowPolicy, Observation
from .study import ABLATIONS

__all__ = [
    "ARMS",
    "AdaptiveFlowExecutionEngine",
    "EngineFailedError",
    "TelemetryError",
]

#: The registered arms this engine can execute (post-hoc revision r1).
ARMS = ("adaptiveflow-r1", "adaptiveflow-r1-no-forecast")
_COUNTERS = ("tx_bytes", "rx_bytes")


class TelemetryError(ValueError):
    """A counter snapshot is missing data, regresses, or is out of time order."""


class EngineFailedError(RuntimeError):
    """The forwarding plane failed during a route change; the engine is unusable."""


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TelemetryError(f"{name} must be a real number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise TelemetryError(f"{name} must be finite, got {value!r}")
    return number


class AdaptiveFlowExecutionEngine:
    """Pure execution loop binding a registered AdaptiveFlow arm to a forwarding plane.

    Args:
        topology: The emulated topology (the policy's network model).
        plan: The route plan whose ``port_bindings`` name the switch
            interfaces read for telemetry; it must describe ``topology``.
        arm: ``"adaptiveflow-r1"`` or ``"adaptiveflow-r1-no-forecast"``;
            written as ``policy_id`` into every decision record.
        forwarding: Provides ``remove_route``/``install_route``.
        dt_s: Nominal control interval in seconds.  Rates always use the
            measured elapsed time between snapshots; ``dt_s`` is recorded
            for the caller's polling schedule and must be positive.
        decision_latency_s: Nominal decision latency written into records
            (the engine reads no clock, so it cannot measure one).
    """

    def __init__(
        self,
        topology: Topology,
        plan: RoutePlan,
        arm: str,
        forwarding: ForwardingInterface,
        *,
        dt_s: float = 0.5,
        decision_latency_s: float = 0.0,
    ) -> None:
        if not isinstance(arm, str) or arm not in ARMS:
            raise ValueError(f"unregistered AdaptiveFlow arm {arm!r}; expected one of "
                             f"{list(ARMS)}")
        if arm not in ABLATIONS:  # pragma: no cover - registry invariant
            raise ValueError(f"arm {arm!r} has no registered factory")
        if not isinstance(topology, Topology):
            raise ValueError(f"topology must be a mapleleaf.topology.Topology, got "
                             f"{type(topology).__name__}")
        if not isinstance(plan, RoutePlan):
            raise ValueError(f"plan must be a RoutePlan, got {type(plan).__name__}")
        if plan.topology_id != topology.topology_id:
            raise ValueError(f"plan topology {plan.topology_id!r} does not match "
                             f"topology {topology.topology_id!r}")
        if not isinstance(forwarding, ForwardingInterface):
            raise ValueError(f"forwarding must provide install_route/remove_route, got "
                             f"{type(forwarding).__name__}")
        self.dt_s = _positive(dt_s, "dt_s")
        latency = _positive(decision_latency_s, "decision_latency_s", allow_zero=True)

        network = FluidNetwork(topology)
        policy = ABLATIONS[arm](network, topology)
        if not isinstance(policy, AdaptiveFlowPolicy):  # pragma: no cover - registry invariant
            raise RuntimeError(f"registered factory for {arm!r} is not AdaptiveFlow")
        self._arm = arm
        self._network = network
        self._policy = policy
        self._forwarding = forwarding
        self._decision_latency_s = latency
        self._sources = self._link_sources(network, plan.port_bindings)
        self._interfaces = tuple(sorted({name for sources in self._sources.values()
                                         for _, name in sources}))
        self._previous: dict[str, dict[str, int]] | None = None
        self._previous_s: float | None = None
        self._records: list[dict[str, Any]] = []
        self._observations: list[Observation] = []
        self._failure: str | None = None

    # -- construction helpers ----------------------------------------------

    @staticmethod
    def _link_sources(
        network: FluidNetwork, bindings: Sequence[SwitchPortBinding],
    ) -> dict[str, tuple[tuple[str, str], ...]]:
        """Per policy link: the ``(counter, interface)`` pairs that measure it."""
        sources: dict[str, list[tuple[str, str]]] = {lid: [] for lid in network.capacity_bps}
        for binding in bindings:
            lid = link_id(*binding.link_endpoints)
            if lid not in sources:
                raise ValueError(f"port binding {binding.interface_name!r} names link "
                                 f"{lid!r}, which is not in the topology")
            if binding.peer_kind == "switch":
                counter = "tx_bytes"
            elif binding.peer_id == network.source:
                counter = "rx_bytes"   # what the source host sent into the network
            else:
                counter = "tx_bytes"   # what the network delivered to the host
            sources[lid].append((counter, binding.interface_name))
        for lid, pairs in sources.items():
            if not pairs:
                raise ValueError(f"route plan has no switch interface for link {lid!r}; "
                                 "its rate cannot be measured")
        return {lid: tuple(sorted(pairs)) for lid, pairs in sources.items()}

    # -- public API --------------------------------------------------------

    @property
    def policy_id(self) -> str:
        return self._arm

    @property
    def policy_name(self) -> str:
        """``name`` of the registered policy object the arm's factory built."""
        return self._policy.name

    @property
    def required_interfaces(self) -> tuple[str, ...]:
        """Interface names every snapshot must contain."""
        return self._interfaces

    @property
    def current_route(self) -> tuple[str, ...]:
        return tuple(self._policy.current_route)

    @property
    def decision_records(self) -> tuple[dict[str, Any], ...]:
        """Every decision record produced so far, oldest first."""
        return tuple(self._records)

    @property
    def observations(self) -> tuple[Observation, ...]:
        """Every observation given to the policy, oldest first."""
        return tuple(self._observations)

    @property
    def switch_count(self) -> int:
        return sum(r["action"] == "switch-route" for r in self._records)

    def observe(
        self,
        snapshot: Mapping[str, Mapping[str, int]],
        monotonic_s: float,
        timestamp_s: float | None = None,
    ) -> dict[str, Any] | None:
        """Process one counter snapshot.

        Returns ``None`` for the warm-up (first) snapshot, otherwise one
        validated ``mapleleaf.decision-log-v1`` record (``action``
        ``"keep-route"`` or ``"switch-route"``) whose ``policy_id`` is the
        arm.  ``timestamp_s`` defaults to ``monotonic_s``.

        Raises:
            TelemetryError: Missing interface or counter, counter regression,
                or a time that does not increase.  No state changes.
            EngineFailedError: A previous route change failed in the
                forwarding plane.
        """
        if self._failure is not None:
            raise EngineFailedError(f"engine stopped after a forwarding failure: "
                                    f"{self._failure}")
        now = _finite(monotonic_s, "monotonic_s")
        if now < 0:
            raise TelemetryError(f"monotonic_s must be non-negative, got {monotonic_s!r}")
        stamp = now if timestamp_s is None else _finite(timestamp_s, "timestamp_s")
        counters = self._read_snapshot(snapshot)
        if self._previous is None:
            self._previous, self._previous_s = counters, now
            return None
        elapsed = now - self._previous_s
        if elapsed <= 0:
            raise TelemetryError(f"monotonic time must increase: {now!r} is not after the "
                                 f"previous snapshot's {self._previous_s!r}")
        deltas: dict[str, dict[str, int]] = {}
        for name in self._interfaces:
            deltas[name] = {}
            for counter in _COUNTERS:
                delta = counters[name][counter] - self._previous[name][counter]
                if delta < 0:
                    raise TelemetryError(
                        f"counter regression on interface {name!r}: {counter} went from "
                        f"{self._previous[name][counter]} to {counters[name][counter]}; "
                        "refusing to guess the interval's traffic")
                deltas[name][counter] = delta
        rates = {
            lid: max(deltas[name][counter] for counter, name in pairs) * 8.0 / elapsed
            for lid, pairs in sorted(self._sources.items())
        }
        observation = Observation(
            now_s=now,
            link_rates_bps=rates,
            ingress_rate_bps=rates[self._network.ingress_link],
            egress_rate_bps=rates[self._network.egress_link],
        )

        previous_route = tuple(self._policy.current_route)
        route = tuple(self._policy.decide(observation))
        switched = route != previous_route
        if switched:
            try:
                self._forwarding.remove_route(previous_route)
                self._forwarding.install_route(route)
            except Exception as error:
                self._failure = f"{type(error).__name__}: {error}"
                raise
        trigger, utilization = self._trigger(previous_route, rates)
        record = {
            "schema": SCHEMA_NAME,
            "policy_id": self._arm,
            "timestamp_s": stamp,
            "monotonic_s": now,
            "action": "switch-route" if switched else "keep-route",
            "route": list(route),
            "previous_route": list(previous_route),
            "trigger_link_id": trigger,
            "trigger_utilization": utilization,
            "high_threshold": self._policy.params.high,
            "low_threshold": self._policy.params.low,
            "decision_latency_s": self._decision_latency_s,
            "reason": self._policy.trace[-1]["reason"],
        }
        validate_decision_record(record)
        self._observations.append(observation)
        self._records.append(record)
        self._previous, self._previous_s = counters, now
        return record

    # -- internals ---------------------------------------------------------

    def _read_snapshot(self, snapshot: Any) -> dict[str, dict[str, int]]:
        if not isinstance(snapshot, Mapping):
            raise TelemetryError(f"snapshot must be a mapping, got {type(snapshot).__name__}")
        counters: dict[str, dict[str, int]] = {}
        for name in self._interfaces:
            entry = snapshot.get(name)
            if not isinstance(entry, Mapping):
                raise TelemetryError(f"no counter sample for interface {name!r}; refusing to "
                                     "treat it as idle")
            counters[name] = {}
            for counter in _COUNTERS:
                value = entry.get(counter)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise TelemetryError(f"interface {name!r}: {counter} must be a "
                                         f"non-negative integer, got {value!r}")
                counters[name][counter] = value
        return counters

    def _trigger(self, route: tuple[str, ...], rates: Mapping[str, float]) -> tuple[str, float]:
        """Most utilized measured link of ``route`` (lexically first on ties)."""
        capacity = self._network.capacity_bps
        best: tuple[str, float] | None = None
        for lid in self._network.route_links(route):
            utilization = rates[lid] / capacity[lid]
            if best is None or utilization > best[1] or (
                    utilization == best[1] and lid < best[0]):
                best = (lid, utilization)
        assert best is not None  # every route has at least one link
        return best


def _positive(value: Any, name: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{name} must be {'non-negative' if allow_zero else 'positive'}, "
                         f"got {value!r}")
    return float(value)
