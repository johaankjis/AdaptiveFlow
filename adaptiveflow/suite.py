"""Balanced synthetic topology and workload suite (M4B).

M4A evaluated on one topology whose alternate path has ten times the
capacity of the default path, so any rule that moves once and stays wins.
This suite crosses four parallel-path topologies with six workload classes
so that moving is sometimes right, sometimes useless and sometimes harmful.

Everything here is SYNTHETIC and seeded.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from mapleleaf.topology import Topology, parse_topology

__all__ = ["Case", "TOPOLOGIES", "WORKLOADS", "build_case", "case_ids", "parallel_paths"]

MBIT = 1e6
DT_S = 0.5
DURATION_S = 120.0
ACCESS_MBIT = 100
CORE_UP_MBIT = 100


def parallel_paths(bottlenecks_mbit: Sequence[float], topology_id: str) -> Topology:
    """Two hosts joined by ``len(bottlenecks_mbit)`` disjoint two-hop paths.

    Path ``i`` is ``h1 - sa - m<i> - sz - h2``; its second core link
    (``m<i>-sz``) is the bottleneck.  The default route is the path through
    ``m1`` (the shortest-path tie-break is lexical).
    """
    nodes = [{"id": "h1", "kind": "host"}, {"id": "h2", "kind": "host"},
             {"id": "sa", "kind": "switch"}, {"id": "sz", "kind": "switch"}]
    links = [
        {"endpoints": ["h1", "sa"], "capacity_bps": ACCESS_MBIT * 1_000_000, "delay_ms": 1},
        {"endpoints": ["sz", "h2"], "capacity_bps": ACCESS_MBIT * 1_000_000, "delay_ms": 1},
    ]
    for index, bottleneck in enumerate(bottlenecks_mbit, start=1):
        middle = f"m{index}"
        nodes.append({"id": middle, "kind": "switch"})
        links.append({"endpoints": ["sa", middle], "capacity_bps": CORE_UP_MBIT * 1_000_000,
                      "delay_ms": 5})
        links.append({"endpoints": [middle, "sz"], "capacity_bps": int(bottleneck * 1_000_000),
                      "delay_ms": 5})
    return parse_topology(
        {"schema_version": 1, "topology_id": topology_id, "nodes": nodes, "links": links}
    )


#: name -> (bottleneck capacity of each path in Mbit/s, description)
TOPOLOGIES: dict[str, tuple[tuple[float, ...], str]] = {
    "dominant-alternate": ((10, 100), "alternate has 10x the default capacity (as diamond-v1)"),
    "balanced": ((10, 10), "two equal paths"),
    "weaker-alternate": ((10, 6), "alternate has 0.6x the default capacity"),
    "three-balanced": ((10, 10, 10), "three equal paths"),
}


def bottleneck_link(path_index: int) -> str:
    """Canonical id of path ``path_index``'s bottleneck link (0-based)."""
    return "-".join(sorted((f"m{path_index + 1}", "sz")))


@dataclass(frozen=True)
class Case:
    case_id: str
    topology_name: str
    workload_name: str
    seed: int
    topology: Topology
    demand_bps: tuple[float, ...]
    background_bps: tuple[Mapping[str, float], ...] | None
    dt_s: float = DT_S


def _steps() -> int:
    return int(round(DURATION_S / DT_S))


def _noisy(rng: random.Random, mean_mbit: float, sd_mbit: float) -> float:
    return max(0.0, rng.gauss(mean_mbit, sd_mbit)) * MBIT


def _steady_overload(rng: random.Random, paths: int):
    """1.4x the default bottleneck from t = 10 s: moving helps only if a
    larger path exists."""
    demand = [_noisy(rng, 2.0 if k * DT_S < 10 else 14.0, 0.3) for k in range(_steps())]
    return demand, None


def _onoff_bursty(rng: random.Random, paths: int):
    """Alternates between 3 and 13 Mbit/s; sojourn times exponential, mean 8 s."""
    demand, high, remaining = [], False, rng.expovariate(1 / 8.0)
    for _ in range(_steps()):
        demand.append(_noisy(rng, 13.0 if high else 3.0, 0.3))
        remaining -= DT_S
        if remaining <= 0:
            high, remaining = not high, rng.expovariate(1 / 8.0)
    return demand, None


def _sinusoid(rng: random.Random, paths: int):
    """8 + 5 sin(2 pi t / 60) Mbit/s plus noise: slow crossings of the bottleneck."""
    phase = rng.uniform(0, 2 * math.pi)
    demand = [
        _noisy(rng, 8.0 + 5.0 * math.sin(2 * math.pi * k * DT_S / 60.0 + phase), 0.5)
        for k in range(_steps())
    ]
    return demand, None


def _moving_background(rng: random.Random, paths: int):
    """7 Mbit/s demand; 5 Mbit/s of background sits on one path at a time and
    hops to another path after an exponential time (mean 20 s).  The best
    path changes, so tracking is required."""
    demand = [_noisy(rng, 7.0, 0.3) for _ in range(_steps())]
    background, where, remaining = [], rng.randrange(paths), rng.expovariate(1 / 20.0)
    for _ in range(_steps()):
        background.append({bottleneck_link(where): 5.0 * MBIT})
        remaining -= DT_S
        if remaining <= 0:
            where = rng.choice([i for i in range(paths) if i != where])
            remaining = rng.expovariate(1 / 20.0)
    return demand, background


def _near_threshold(rng: random.Random, paths: int):
    """Mean 8.5 Mbit/s (0.85 of the default bottleneck), s.d. 0.7: above the
    leave threshold but almost never above capacity."""
    return [_noisy(rng, 8.5, 0.7) for _ in range(_steps())], None


def _light(rng: random.Random, paths: int):
    """Mean 4 Mbit/s: no policy should move."""
    return [_noisy(rng, 4.0, 0.5) for _ in range(_steps())], None


WORKLOADS: dict[str, Callable] = {
    "steady-overload": _steady_overload,
    "onoff-bursty": _onoff_bursty,
    "sinusoid": _sinusoid,
    "moving-background": _moving_background,
    "near-threshold": _near_threshold,
    "light": _light,
}


def case_ids() -> list[tuple[str, str]]:
    return [(t, w) for t in TOPOLOGIES for w in WORKLOADS]


def build_case(topology_name: str, workload_name: str, seed: int) -> Case:
    bottlenecks, _description = TOPOLOGIES[topology_name]
    # The workload stream depends on the workload and the seed only, so the
    # same demand is offered to every topology (paired comparison).
    rng = random.Random(f"{workload_name}:{seed}")
    demand, background = WORKLOADS[workload_name](rng, len(bottlenecks))
    return Case(
        case_id=f"{topology_name}/{workload_name}",
        topology_name=topology_name,
        workload_name=workload_name,
        seed=seed,
        topology=parallel_paths(bottlenecks, topology_name),
        demand_bps=tuple(demand),
        background_bps=tuple(background) if background is not None else None,
    )
