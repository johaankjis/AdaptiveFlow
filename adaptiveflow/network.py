"""Fluid (rate-based) link model for one managed traffic aggregate.

Model (design section 2).  Time is divided into control intervals.  In one
interval the managed aggregate offers ``d`` bit/s at the source.  It follows
the active route link by link; on link ``l`` with capacity ``C_l`` and
background rate ``b_l`` it is carried at ``min(arriving, max(0, C_l - b_l))``
and the remainder is dropped.  There is no queue: a bit is either carried
within the interval or lost.  Background traffic is exogenous and has
priority over the managed aggregate on its link.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from mapleleaf.reactive import candidate_routes
from mapleleaf.routing import shortest_path
from mapleleaf.topology import Topology

__all__ = ["FluidNetwork", "LinkLoad", "link_id"]


def link_id(u: str, v: str) -> str:
    """Canonical link id, identical to the live system's (``"s1-s2"``)."""
    return "-".join(sorted((u, v)))


@dataclass(frozen=True)
class LinkLoad:
    """Rates on one link during one interval (bit/s)."""

    arriving_bps: float   # managed traffic offered to the link
    carried_bps: float    # managed traffic the link carried
    background_bps: float

    @property
    def measured_bps(self) -> float:
        """What a transmit counter on the link would report."""
        return self.carried_bps + self.background_bps


class FluidNetwork:
    """Capacities, candidate routes and rate propagation for one topology."""

    def __init__(self, topology: Topology) -> None:
        hosts = sorted(n.id for n in topology.nodes if n.kind == "host")
        if len(hosts) < 2:
            raise ValueError("topology must contain at least two hosts")
        self.source, self.destination = hosts[0], hosts[1]
        self.capacity_bps: dict[str, float] = {
            link_id(link.a, link.b): float(link.capacity_bps) for link in topology.links
        }
        self.default_route: tuple[str, ...] = tuple(
            shortest_path(topology, self.source, self.destination)
        )
        routes = set(candidate_routes(topology, self.source, self.destination))
        routes.add(self.default_route)
        self.routes: tuple[tuple[str, ...], ...] = tuple(sorted(routes))
        kinds = {n.id: n.kind for n in topology.nodes}
        #: Links between two switches: the only ones the live controller polls.
        self.core_links: frozenset[str] = frozenset(
            link_id(link.a, link.b)
            for link in topology.links
            if kinds[link.a] == "switch" and kinds[link.b] == "switch"
        )
        #: The source host's access link: every route starts with it, so its
        #: rate is the offered demand whatever route is active.
        self.ingress_link: str = link_id(self.default_route[0], self.default_route[1])
        #: The destination host's access link: every route ends with it, so
        #: its rate is what the active route actually delivered.
        self.egress_link: str = link_id(self.default_route[-2], self.default_route[-1])

    def route_links(self, route: Sequence[str]) -> tuple[str, ...]:
        return tuple(link_id(u, v) for u, v in zip(route, route[1:]))

    def switches_on(self, route: Sequence[str]) -> int:
        return max(0, len(route) - 2)

    def propagate(
        self,
        route: Sequence[str],
        demand_bps: float,
        background_bps: Mapping[str, float] | None = None,
    ) -> tuple[dict[str, LinkLoad], float]:
        """Carry ``demand_bps`` along ``route``.

        Returns ``(per-link loads for every link, delivered bit/s)``.  Links
        off the route carry only their background traffic.
        """
        background = background_bps or {}
        demand = max(0.0, float(demand_bps))
        loads: dict[str, LinkLoad] = {}
        on_route = set(self.route_links(route))
        arriving = demand
        for lid in self.route_links(route):
            capacity = self.capacity_bps[lid]
            bg = min(capacity, max(0.0, float(background.get(lid, 0.0))))
            carried = min(arriving, capacity - bg)
            loads[lid] = LinkLoad(arriving, carried, bg)
            arriving = carried
        for lid, capacity in self.capacity_bps.items():
            if lid not in on_route:
                bg = min(capacity, max(0.0, float(background.get(lid, 0.0))))
                loads[lid] = LinkLoad(0.0, 0.0, bg)
        return loads, arriving
