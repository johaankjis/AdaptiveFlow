"""Queue-aware link model (M4C).

The M4A/M4B fluid model drops every bit that exceeds a link's residual
capacity in the same interval.  The emulated links do not: Mininet's
``TCLink(bw=..., delay=..., use_htb=True)`` shapes each interface with an
HTB class whose child is a netem qdisc, and netem holds up to its ``limit``
packets (1000 by default; MapleLeaf does not set ``max_queue_size``).  Excess
traffic therefore waits in a FIFO buffer and is dropped only once that buffer
is full; whatever is still queued when a flow stops is delivered afterwards.

This module models that buffer.  Every parameter is taken from the emulator
configuration, not fitted to recorded results:

* buffer: 1000 packets (netem default limit) of one frame each;
* frame: 1024-byte UDP payload (``iperf3 -l 1024``) + 8 UDP + 20 IPv4 + 14
  Ethernet = 1066 bytes, the length HTB and the interface counters account;
* service: the HTB rate, i.e. the link capacity, in frame bits per second.

Assumptions (design section M4C-2):

* Q1  one FIFO per modeled core link in the managed traffic direction; fresh arrivals are served after the
      backlog, and backlog and fresh traffic are mixed proportionally;
* Q2  the queue is in bits, so the packet limit becomes
      ``limit * frame_bytes * 8`` bits (all packets in the experiments have
      the same size; small probes are ignored);
* Q3  only switch-to-switch links queue.  Access links are far faster than
      any modelled demand and are treated as lossless pass-through;
* Q4  every switch-to-switch link belongs to exactly one candidate route
      (true for ``diamond-v1`` and the M4B parallel-path suite), so queued
      traffic always drains along the route it was sent on;
* Q5  propagation delay (5 ms per link) and HTB burst (15 kB) are ignored.
* Q6  the frozen model delivers managed backlog on the old route after a
      switch. The discard sensitivity case tests the opposite assumption.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from mapleleaf.topology import Topology

from .network import FluidNetwork

__all__ = [
    "DEFAULT_QUEUE_PACKETS",
    "FRAME_BYTES",
    "PAYLOAD_BYTES",
    "FRAME_FACTOR",
    "QueueStep",
    "QueueingNetwork",
]

PAYLOAD_BYTES = 1024
FRAME_BYTES = PAYLOAD_BYTES + 8 + 20 + 14
#: Frame bits per payload bit for the experiments' UDP datagrams.
FRAME_FACTOR = FRAME_BYTES / PAYLOAD_BYTES
DEFAULT_QUEUE_PACKETS = 1000


@dataclass(frozen=True)
class QueueStep:
    """Outcome of one interval."""

    delivered_bps: float                 # managed traffic leaving the network
    dropped_bps: float                   # managed traffic lost at full buffers
    link_tx_bps: Mapping[str, float]     # what each link's transmit counter shows
    queue_bits: Mapping[str, float]      # backlog per queued link at the end
    offered_utilization: float           # worst (arrivals + background) / capacity on the route
    route_delay_s: float = 0.0           # queueing delay a new bit on the route would see


class QueueingNetwork(FluidNetwork):
    """:class:`FluidNetwork` with a finite FIFO on every switch-to-switch link."""

    model = "queue"

    def __init__(
        self,
        topology: Topology,
        *,
        queue_packets: int = DEFAULT_QUEUE_PACKETS,
        frame_bytes: int = FRAME_BYTES,
    ) -> None:
        super().__init__(topology)
        if queue_packets < 0 or frame_bytes <= 0:
            raise ValueError("queue_packets must be >= 0 and frame_bytes > 0")
        self.queue_packets = int(queue_packets)
        self.frame_bytes = int(frame_bytes)
        self.buffer_bits = float(queue_packets) * frame_bytes * 8.0
        owners: dict[str, int] = {}
        for route in self.routes:
            for lid in self.route_links(route):
                if lid in self.core_links:
                    owners[lid] = owners.get(lid, 0) + 1
        shared = sorted(lid for lid, count in owners.items() if count != 1)
        if shared:
            raise NotImplementedError(
                "queue model assumption Q4 violated: switch-to-switch links on more "
                f"than one candidate route: {shared}"
            )
        self.reset()

    def reset(self) -> None:
        """Empty every buffer (start of a trial)."""
        # (managed bits, background bits) waiting on each queued link
        self._queues: dict[str, list[float]] = {lid: [0.0, 0.0] for lid in self.core_links}

    def managed_backlog_bits(self, route: Sequence[str]) -> float:
        """Managed traffic still queued on ``route``'s links.

        After a route change this traffic is delivered *after* traffic sent
        later on the new route whenever the new route's queues are shorter:
        it is the amount exposed to reordering.
        """
        return sum(self._queues[lid][0] for lid in self.route_links(route)
                   if lid in self.core_links)

    def discard_managed_backlog(self, route: Sequence[str]) -> float:
        """Remove managed bits on the old route, retaining background backlog."""
        discarded = 0.0
        for lid in self.route_links(route):
            if lid in self._queues:
                discarded += self._queues[lid][0]
                self._queues[lid][0] = 0.0
        return discarded

    def _serve(self, lid: str, managed_in: float, background_in: float,
               dt_s: float) -> tuple[float, float, float]:
        """One link, one interval.  Returns (managed out, total out, managed dropped) in bits."""
        queue = self._queues[lid]
        budget = self.capacity_bps[lid] * dt_s
        backlog = queue[0] + queue[1]
        from_queue = min(budget, backlog)
        share = from_queue / backlog if backlog > 0 else 0.0
        out_m, out_b = queue[0] * share, queue[1] * share
        queue[0] -= out_m
        queue[1] -= out_b
        budget -= from_queue
        fresh = managed_in + background_in
        from_fresh = min(budget, fresh)
        share = from_fresh / fresh if fresh > 0 else 0.0
        out_m += managed_in * share
        out_b += background_in * share
        left_m, left_b = managed_in * (1.0 - share), background_in * (1.0 - share)
        space = max(0.0, self.buffer_bits - queue[0] - queue[1])
        waiting = left_m + left_b
        admitted = min(space, waiting)
        share = admitted / waiting if waiting > 0 else 0.0
        queue[0] += left_m * share
        queue[1] += left_b * share
        return out_m, out_m + out_b, left_m * (1.0 - share)

    def step(
        self,
        route: Sequence[str],
        demand_bps: float,
        background_bps: Mapping[str, float] | None,
        dt_s: float,
        *,
        forwarding_up: float = 1.0,
    ) -> QueueStep:
        """Advance every buffer by one interval with ``route`` active.

        ``forwarding_up`` is the fraction of the interval in which the active
        route's rules are installed; fresh managed traffic arriving outside it
        is dropped at the first switch (the live swap removes old rules before
        installing new ones).  Traffic already queued keeps draining.
        """
        background = background_bps or {}
        demand = max(0.0, float(demand_bps))
        route = tuple(route)
        tx: dict[str, float] = {}
        delivered = 0.0
        dropped = demand * (1.0 - forwarding_up) * dt_s
        worst = 0.0
        for candidate in self.routes:
            active = candidate == route
            managed = demand * forwarding_up * dt_s if active else 0.0
            for lid in self.route_links(candidate):
                bg = max(0.0, float(background.get(lid, 0.0)))
                if lid not in self.core_links:
                    if active:
                        worst = max(worst, (bg + managed / dt_s) / self.capacity_bps[lid])
                    continue
                if active:
                    worst = max(worst, (bg + managed / dt_s) / self.capacity_bps[lid])
                out_m, out_total, lost = self._serve(lid, managed, bg * dt_s, dt_s)
                tx[lid] = out_total / dt_s
                dropped += lost
                managed = out_m
            delivered += managed
        for lid, capacity in self.capacity_bps.items():
            if lid not in tx:
                if lid == self.ingress_link:
                    tx[lid] = demand + float(background.get(lid, 0.0))
                elif lid == self.egress_link:
                    tx[lid] = delivered / dt_s + float(background.get(lid, 0.0))
                else:
                    tx[lid] = min(capacity, float(background.get(lid, 0.0)))
        delay = sum(
            (self._queues[lid][0] + self._queues[lid][1]) / self.capacity_bps[lid]
            for lid in self.route_links(route) if lid in self.core_links
        )
        return QueueStep(
            route_delay_s=delay,
            delivered_bps=delivered / dt_s,
            dropped_bps=dropped / dt_s,
            link_tx_bps=tx,
            queue_bits={lid: q[0] + q[1] for lid, q in self._queues.items()},
            offered_utilization=worst,
        )
