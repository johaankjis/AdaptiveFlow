"""Reactive congestion-aware routing policy (M3).

The policy keeps traffic on the conventional shortest path (the
deterministic route produced by :func:`mapleleaf.routing.shortest_path`)
while its links stay lightly loaded.  When the maximum utilization
among the active route's links rises above ``high_threshold`` it
switches to the least-loaded alternate candidate route.  It switches
back to the conventional route only when the active route's
utilization falls below ``low_threshold`` and at least ``min_dwell_s``
has passed since the last route change (hysteresis with dwell, so the
active route cannot flap).

Decisions are pure functions of the topology, the observed samples and
internal policy state: no I/O, no randomness, no clock reads.  Time
enters only through the ``monotonic_s`` parameters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from mapleleaf.routing import UnknownNodeError, shortest_path
from mapleleaf.topology import Topology

__all__ = [
    "LinkUtilizationSample",
    "RoutingDecision",
    "ReactiveRoutingPolicy",
    "candidate_routes",
]


@dataclass(frozen=True)
class LinkUtilizationSample:
    """One observed link utilization at a point in monotonic time."""

    link_id: str  # canonical "a-b" with a < b (lexicographic)
    utilization_ratio: float
    monotonic_s: float


@dataclass(frozen=True)
class RoutingDecision:
    """The outcome of one :meth:`ReactiveRoutingPolicy.decide` call."""

    action: str  # "keep-route" | "switch-route"
    route: Tuple[str, ...]  # active route after the decision
    previous_route: Tuple[str, ...]
    trigger_link_id: Optional[str]
    trigger_utilization: Optional[float]
    reason: str


def candidate_routes(
    topology: Topology, source: str, destination: str
) -> Tuple[Tuple[str, ...], ...]:
    """Return all simple equal-cost-hop routes from ``source`` to ``destination``.

    "Equal-cost" means minimum hop count: every returned route has the
    fewest hops possible between the two nodes.  The result is a tuple
    of node-ID tuples, sorted lexically (the first entry is the
    conventional shortest path).  ``source == destination`` returns
    ``((source,),)``; an unreachable destination returns ``()``.  The
    routes are enumerated by depth-first search over the topology, so
    the result depends only on the set of nodes and links, never on
    their order in the topology file.  Raises
    :class:`~mapleleaf.routing.UnknownNodeError` for unknown nodes (the
    source is checked first).
    """
    for node_id in (source, destination):
        if not topology.has_node(node_id):
            raise UnknownNodeError(node_id)
    if source == destination:
        return ((source,),)

    # Breadth-first hop distances from the source.
    distance: Dict[str, int] = {source: 0}
    frontier = [source]
    while frontier:
        successors = []
        for u in frontier:
            for v in topology.neighbors(u):
                if v not in distance:
                    distance[v] = distance[u] + 1
                    successors.append(v)
        frontier = successors
    if destination not in distance:
        return ()

    # Every minimum-hop path visits nodes whose BFS distance equals
    # their position along the path, so the depth-first search below
    # enumerates exactly the shortest simple paths.
    best = distance[destination]
    routes: List[Tuple[str, ...]] = []

    def extend(node: str, path: Tuple[str, ...]) -> None:
        if len(path) == best + 1:
            routes.append(path)
            return
        for nxt in topology.neighbors(node):
            if distance.get(nxt) == len(path) and nxt not in path:
                extend(nxt, path + (nxt,))

    extend(source, (source,))
    return tuple(sorted(routes))


class ReactiveRoutingPolicy:
    """Hysteretic congestion-aware policy between the topology's hosts.

    The endpoints are the first two host node IDs in lexical order.
    Hysteresis: switch away when the active route's maximum link
    utilization rises above ``high_threshold`` (and a strictly less
    congested alternate candidate exists); switch back to the
    conventional route only when the active route's utilization is
    below ``low_threshold`` and at least ``min_dwell_s`` has passed
    since the last route change.  The policy is never predictive: the
    newest observation per link is used as-is, with no smoothing or
    forecasting (that is reserved for M4).  Links without a sample are
    treated as idle (utilization 0.0).
    """

    POLICY_ID = "reactive-congestion-v1"

    def __init__(
        self,
        topology: Topology,
        *,
        high_threshold: float = 0.8,
        low_threshold: float = 0.5,
        min_dwell_s: float = 2.0,
    ) -> None:
        if not isinstance(topology, Topology):
            raise ValueError(
                f"topology must be a mapleleaf.topology.Topology, "
                f"got {type(topology).__name__}"
            )
        high = _as_finite_float(high_threshold, "high_threshold")
        if not 0.0 < high <= 1.0:
            raise ValueError(f"high_threshold must be in (0, 1], got {high_threshold!r}")
        low = _as_finite_float(low_threshold, "low_threshold")
        if not 0.0 <= low <= high:
            raise ValueError(
                f"low_threshold must be in [0, high_threshold={high!r}], "
                f"got {low_threshold!r}"
            )
        dwell = _as_finite_float(min_dwell_s, "min_dwell_s")
        if dwell < 0.0:
            raise ValueError(f"min_dwell_s must be non-negative, got {min_dwell_s!r}")

        hosts = sorted(n.id for n in topology.nodes if n.kind == "host")
        if len(hosts) < 2:
            raise ValueError("topology must contain at least two hosts")
        source, destination = hosts[0], hosts[1]
        self._candidates = candidate_routes(topology, source, destination)
        if not self._candidates:
            raise ValueError(f"no route between {source!r} and {destination!r}")
        self._default = shortest_path(topology, source, destination)
        if self._default not in self._candidates:
            self._candidates = tuple(sorted(self._candidates + (self._default,)))

        self._high = high
        self._low = low
        self._dwell = dwell
        self._route = self._default
        self._last_change_s: Optional[float] = None
        self._change_count = 0
        #: Every decision returned by :meth:`decide`, oldest first.
        self.decisions: List[RoutingDecision] = []

    # -- public API ------------------------------------------------------

    def decide(
        self, samples: Sequence[LinkUtilizationSample], monotonic_s: float
    ) -> RoutingDecision:
        """Re-evaluate the active route against the latest observations.

        ``samples`` may carry multiple observations per link; the most
        recent sample per link (largest ``monotonic_s``, last one wins
        ties) is used.  The returned :class:`RoutingDecision` is also
        appended to :attr:`decisions`.
        """
        now = _as_finite_float(monotonic_s, "monotonic_s")
        latest = self._latest_by_link(samples)
        trigger_link, active_util = self._max_route_utilization(self._route, latest)
        decision = self._next_decision(latest, trigger_link, active_util, now)
        self.decisions.append(decision)
        return decision

    @property
    def route_change_count(self) -> int:
        """Number of route changes decided so far."""
        return self._change_count

    @property
    def current_route(self) -> Tuple[str, ...]:
        """The active route after the most recent decision."""
        return self._route

    @property
    def high_threshold(self) -> float:
        return self._high

    @property
    def low_threshold(self) -> float:
        return self._low

    @property
    def min_dwell_s(self) -> float:
        return self._dwell

    # -- internals -------------------------------------------------------

    def _next_decision(
        self,
        latest: Dict[str, Tuple[float, float]],
        trigger_link: Optional[str],
        active_util: float,
        now: float,
    ) -> RoutingDecision:
        if active_util > self._high:
            alt_route, alt_util = self._best_alternate(latest)
            if alt_route is None:
                return self._keep("no alternate route available")
            if alt_util < active_util:
                return self._switch(
                    alt_route,
                    trigger_link,
                    active_util,
                    "active-route utilization above high threshold",
                    now,
                )
            return self._keep("alternate route not less congested")
        if (
            self._route != self._default
            and active_util < self._low
            and self._last_change_s is not None
            and now - self._last_change_s >= self._dwell
        ):
            return self._switch(
                self._default,
                trigger_link,
                active_util,
                "active-route utilization below low threshold",
                now,
            )
        if self._route != self._default and active_util < self._low:
            return self._keep("minimum dwell time not yet elapsed")
        return self._keep("utilization within thresholds")

    def _keep(self, reason: str) -> RoutingDecision:
        return RoutingDecision(
            action="keep-route",
            route=self._route,
            previous_route=self._route,
            trigger_link_id=None,
            trigger_utilization=None,
            reason=reason,
        )

    def _switch(
        self,
        route: Tuple[str, ...],
        trigger_link: Optional[str],
        trigger_utilization: float,
        reason: str,
        now: float,
    ) -> RoutingDecision:
        decision = RoutingDecision(
            action="switch-route",
            route=route,
            previous_route=self._route,
            trigger_link_id=trigger_link,
            trigger_utilization=trigger_utilization,
            reason=reason,
        )
        self._route = route
        self._change_count += 1
        self._last_change_s = now
        return decision

    def _latest_by_link(
        self, samples: Sequence[LinkUtilizationSample]
    ) -> Dict[str, Tuple[float, float]]:
        latest: Dict[str, Tuple[float, float]] = {}
        for sample in samples:
            if not isinstance(sample, LinkUtilizationSample):
                raise TypeError(
                    f"samples entries must be LinkUtilizationSample, got {sample!r}"
                )
            previous = latest.get(sample.link_id)
            if previous is None or sample.monotonic_s >= previous[0]:
                latest[sample.link_id] = (
                    sample.monotonic_s,
                    sample.utilization_ratio,
                )
        return latest

    def _max_route_utilization(
        self, route: Tuple[str, ...], latest: Dict[str, Tuple[float, float]]
    ) -> Tuple[Optional[str], float]:
        """Return the max-utilization link ID and utilization of ``route``."""
        trigger_link: Optional[str] = None
        max_util = 0.0
        for u, v in zip(route, route[1:]):
            link_id = "-".join(sorted((u, v)))
            entry = latest.get(link_id)
            util = entry[1] if entry is not None else 0.0
            if util > max_util:
                max_util = util
                trigger_link = link_id
        return trigger_link, max_util

    def _best_alternate(
        self, latest: Dict[str, Tuple[float, float]]
    ) -> Tuple[Optional[Tuple[str, ...]], Optional[float]]:
        """Least-utilized candidate other than the active route (ties: lexical)."""
        best_route: Optional[Tuple[str, ...]] = None
        best_util: Optional[float] = None
        for route in self._candidates:
            if route == self._route:
                continue
            util = self._max_route_utilization(route, latest)[1]
            if best_util is None or (util, route) < (best_util, best_route):
                best_route, best_util = route, util
        return best_route, best_util


def _as_finite_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return result
