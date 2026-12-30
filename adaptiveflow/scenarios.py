"""Synthetic demand scenarios (design section 6.2).

Everything produced here is SYNTHETIC: it is generated from formulas and a
seed, not measured.  Scenarios probe specific behaviours of the decision
rules; they are not a model of real network traffic.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from mapleleaf.topology import Topology, parse_topology
from mapleleaf.workload import generate_workload

__all__ = ["Scenario", "SCENARIO_BUILDERS", "build_scenarios", "diamond_topology"]

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DIAMOND = _REPO_ROOT / "scenarios" / "diamond-v1.json"
MBIT = 1e6


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    topology: Topology
    demand_bps: tuple[float, ...]
    dt_s: float
    phases: tuple[tuple[str, float, float], ...] = ()
    background_bps: tuple[Mapping[str, float], ...] | None = None
    stochastic: bool = False


def diamond_topology(capacity_overrides: Mapping[str, int] | None = None) -> Topology:
    """The experiment topology, optionally with altered link capacities."""
    document = json.loads(_DIAMOND.read_text(encoding="utf-8"))
    for link in document["links"]:
        key = "-".join(sorted(link["endpoints"]))
        if capacity_overrides and key in capacity_overrides:
            link["capacity_bps"] = int(capacity_overrides[key])
    if capacity_overrides:
        document["topology_id"] = document["topology_id"] + "-variant"
    return parse_topology(document)


def _steps(duration_s: float, dt_s: float) -> int:
    return int(round(duration_s / dt_s))


def _piecewise(segments: Sequence[tuple[float, float]], dt_s: float) -> list[float]:
    """``segments`` is ``[(duration_s, rate_bps), ...]``."""
    trace: list[float] = []
    for duration, rate in segments:
        trace.extend([float(rate)] * _steps(duration, dt_s))
    return trace


def experiment_workload(dt_s: float = 0.5, seed: int = 42) -> Scenario:
    """The recorded experiments' workload plan, as constant-rate phases."""
    topology = diamond_topology()
    workload = generate_workload(seed, bottleneck_bps=10_000_000)
    demand = [0.0] * _steps(workload["trial_duration_s"], dt_s)
    phases = []
    for phase in workload["phases"]:
        for k in range(_steps(phase["start_s"], dt_s), _steps(phase["end_s"], dt_s)):
            demand[k] = float(phase["total_offered_rate_bps"])
        phases.append((phase["phase_id"], float(phase["start_s"]), float(phase["end_s"])))
    return Scenario(
        "experiment-workload",
        "Planned offered load of the recorded trials (seed 42): 5.2 Mbit/s "
        "uncongested phase, 14.7 Mbit/s congested phase, 10 Mbit/s bottleneck.",
        topology, tuple(demand), dt_s, tuple(phases),
    )


def sustained_overload(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    return Scenario(
        "sustained-overload",
        "2 Mbit/s for 10 s, then 14 Mbit/s for 60 s: the oscillation test.",
        diamond_topology(),
        tuple(_piecewise([(10, 2 * MBIT), (60, 14 * MBIT)], dt_s)), dt_s,
        (("low", 0.0, 10.0), ("overload", 10.0, 70.0)),
    )


def ramp(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    rise = _steps(40, dt_s)
    demand = [2 * MBIT] * _steps(10, dt_s)
    demand += [(2 + 14 * (k + 1) / rise) * MBIT for k in range(rise)]
    demand += [16 * MBIT] * _steps(20, dt_s)
    return Scenario(
        "ramp",
        "2 Mbit/s, then a 40 s linear ramp to 16 Mbit/s, then hold: the "
        "proactive-switch test (demand crosses the bottleneck at t = 32.9 s).",
        diamond_topology(), tuple(demand), dt_s,
        (("ramp", 10.0, 50.0), ("hold", 50.0, 70.0)),
    )


def threshold_noise(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    rng = random.Random(seed)
    demand = [max(0.0, rng.gauss(8.0, 0.8)) * MBIT for _ in range(_steps(120, dt_s))]
    return Scenario(
        "threshold-noise",
        "Gaussian demand, mean 8 Mbit/s (0.8 of the bottleneck), s.d. "
        "0.8 Mbit/s, 120 s: the chatter test.",
        diamond_topology(), tuple(demand), dt_s, (), None, True,
    )


def short_bursts(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    demand: list[float] = []
    for _ in range(8):
        demand += _piecewise([(9, 4 * MBIT), (1, 14 * MBIT)], dt_s)
    return Scenario(
        "short-bursts",
        "4 Mbit/s with a 1 s burst to 14 Mbit/s every 10 s: bursts shorter "
        "than the control delay, where any reaction arrives too late.",
        diamond_topology(), tuple(demand), dt_s,
    )


def fast_ramp(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    rise = _steps(6, dt_s)
    demand = [2 * MBIT] * _steps(10, dt_s)
    demand += [(2 + 14 * (k + 1) / rise) * MBIT for k in range(rise)]
    demand += [16 * MBIT] * _steps(24, dt_s)
    return Scenario(
        "fast-ramp",
        "2 Mbit/s, then a 6 s linear ramp to 16 Mbit/s, then hold: the case "
        "where forecasting has the most room to act before the overload.",
        diamond_topology(), tuple(demand), dt_s,
        (("ramp", 10.0, 16.0), ("hold", 16.0, 40.0)),
    )


def band_after_overload(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    return Scenario(
        "band-after-overload",
        "14 Mbit/s for 20 s, then 7 Mbit/s for 40 s (inside the 0.5-0.8 "
        "hysteresis band of the default route), then 3 Mbit/s for 20 s.",
        diamond_topology(),
        tuple(_piecewise([(20, 14 * MBIT), (40, 7 * MBIT), (20, 3 * MBIT)], dt_s)), dt_s,
        (("overload", 0.0, 20.0), ("band", 20.0, 60.0), ("low", 60.0, 80.0)),
    )


def constrained_alternate(dt_s: float = 0.5, seed: int = 0) -> Scenario:
    """Alternate path is also limited and carries background traffic."""
    topology = diamond_topology({"s1-s3": 12_000_000, "s3-s4": 12_000_000})
    steps = _steps(60, dt_s)
    demand = _piecewise([(10, 4 * MBIT), (50, 9 * MBIT)], dt_s)
    background = tuple(
        {"s1-s3": 6 * MBIT if 20.0 <= k * dt_s < 45.0 else 0.0} for k in range(steps)
    )
    return Scenario(
        "constrained-alternate",
        "Alternate path limited to 12 Mbit/s with 6 Mbit/s background from "
        "t = 20 s to 45 s; demand 9 Mbit/s (0.9 of the default bottleneck). "
        "Moving is only useful while the alternate is free.",
        topology, tuple(demand), dt_s,
        (("alt-free", 10.0, 20.0), ("alt-busy", 20.0, 45.0), ("alt-free-again", 45.0, 60.0)),
        background,
    )


SCENARIO_BUILDERS = (
    experiment_workload,
    sustained_overload,
    ramp,
    fast_ramp,
    band_after_overload,
    short_bursts,
    constrained_alternate,
    threshold_noise,
)


def build_scenarios(dt_s: float = 0.5, seed: int = 0) -> list[Scenario]:
    scenarios = []
    for builder in SCENARIO_BUILDERS:
        if builder is experiment_workload:
            scenarios.append(builder(dt_s))
        else:
            scenarios.append(builder(dt_s, seed))
    return scenarios
