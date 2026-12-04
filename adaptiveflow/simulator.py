"""Time-stepped offline simulation and evaluation metrics (design section 6).

Control loop timing mirrors the live controller: the route in force during
interval ``k`` was decided from the telemetry of interval ``k - 1``, so every
policy reacts with one interval of delay.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Sequence

from .network import FluidNetwork
from .policies import Observation

__all__ = ["SimulationResult", "StepRecord", "simulate", "summarize"]

#: OpenFlow rules per switch for one route (one per direction), as compiled
#: by ``mapleleaf.mininet_adapter.compile_route_rules`` for the live system.
RULES_PER_SWITCH = 2


@dataclass(frozen=True)
class StepRecord:
    time_s: float               # start of the interval
    demand_bps: float
    route: tuple[str, ...]
    delivered_bps: float
    offered_utilization: float  # worst (background + arriving) / capacity on the route
    overloaded: bool            # demand exceeded the route's residual capacity
    switched: bool              # route changed at the start of this interval
    dropped_bps: float = 0.0    # managed traffic lost in this interval
    queue_bits: float = 0.0     # total backlog at the end (queue model only)
    queue_delay_s: float = 0.0  # queueing delay on the active route at the end (queue model)


@dataclass
class SimulationResult:
    policy: str
    dt_s: float
    model: str = "fluid"        # "fluid" (M4A) or "queue" (M4C)
    steps: list[StepRecord] = field(default_factory=list)
    changes: list[dict[str, Any]] = field(default_factory=list)


def simulate(
    network: FluidNetwork,
    policy: Any,
    demand_bps: Sequence[float],
    *,
    dt_s: float = 0.5,
    background_bps: Sequence[Mapping[str, float]] | None = None,
    switch_outage_s: float = 0.1,
    drop_stranded: bool = False,
    measurement_noise: float = 0.0,
    seed: int = 0,
) -> SimulationResult:
    """Run ``policy`` over a demand trace.

    ``switch_outage_s`` models the live route swap (old rules are removed
    before new ones are installed): for that long after a change the managed
    aggregate is not forwarded.  ``measurement_noise`` is the relative
    standard deviation of multiplicative Gaussian noise on every observed
    rate (the true rates are unaffected). In the queue model, ``drop_stranded``
    discards the managed backlog on the old route at each applied switch.
    """
    if not math.isfinite(dt_s) or dt_s <= 0.0:
        raise ValueError("dt_s must be finite and positive")
    if not math.isfinite(switch_outage_s) or switch_outage_s < 0.0:
        raise ValueError("switch_outage_s must be finite and non-negative")
    rng = random.Random(seed)
    queueing = getattr(network, "model", "fluid") == "queue"
    if drop_stranded and not queueing:
        raise ValueError("drop_stranded requires a queue model")
    if queueing:
        network.reset()
    result = SimulationResult(policy=policy.name, dt_s=dt_s,
                              model="queue" if queueing else "fluid")
    route = tuple(policy.current_route)
    switched = False
    outage_remaining_s = 0.0
    for k, demand in enumerate(demand_bps):
        demand = max(0.0, float(demand))
        background = background_bps[k] if background_bps is not None else {}
        if switched:
            outage_remaining_s = switch_outage_s
        up = 1.0 - min(1.0, outage_remaining_s / dt_s)
        outage_remaining_s = max(0.0, outage_remaining_s - dt_s)
        if queueing:
            outcome = network.step(route, demand, background, dt_s, forwarding_up=up)
            result.steps.append(
                StepRecord(
                    time_s=k * dt_s,
                    demand_bps=demand,
                    route=route,
                    delivered_bps=outcome.delivered_bps,
                    offered_utilization=outcome.offered_utilization,
                    overloaded=outcome.dropped_bps > 1e-9,
                    switched=switched,
                    dropped_bps=outcome.dropped_bps,
                    queue_bits=plain_sum(outcome.queue_bits.values()),
                    queue_delay_s=outcome.route_delay_s,
                )
            )
            rates = dict(outcome.link_tx_bps)
            if measurement_noise > 0.0:
                rates = {lid: max(0.0, r * (1.0 + rng.gauss(0.0, measurement_noise)))
                         for lid, r in rates.items()}
            observation = Observation(
                now_s=(k + 1) * dt_s,
                link_rates_bps=rates,
                ingress_rate_bps=rates[network.ingress_link],
                egress_rate_bps=rates[network.egress_link],
            )
            new_route = tuple(policy.decide(observation))
            switched = new_route != route
            if switched:
                stranded = network.managed_backlog_bits(route)
                result.changes.append(
                    {"time_s": (k + 1) * dt_s, "previous_route": route, "route": new_route,
                     "stranded_bits": stranded}
                )
                if drop_stranded and stranded > 0.0 and k + 1 < len(demand_bps):
                    network.discard_managed_backlog(route)
                    step = result.steps[-1]
                    result.steps[-1] = replace(
                        step, dropped_bps=step.dropped_bps + stranded / dt_s,
                        queue_bits=max(0.0, step.queue_bits - stranded), overloaded=True,
                    )
            route = new_route
            continue
        loads, delivered = network.propagate(route, demand, background)
        on_route = network.route_links(route)
        offered_util = max(
            (loads[lid].background_bps + loads[lid].arriving_bps) / network.capacity_bps[lid]
            for lid in on_route
        )
        result.steps.append(
            StepRecord(
                time_s=k * dt_s,
                demand_bps=demand,
                route=route,
                delivered_bps=delivered * up,
                offered_utilization=offered_util,
                overloaded=delivered < demand - 1e-9,
                switched=switched,
                dropped_bps=demand - delivered * up,
            )
        )

        def observed(value: float) -> float:
            if measurement_noise <= 0.0:
                return value
            return max(0.0, value * (1.0 + rng.gauss(0.0, measurement_noise)))

        rates: dict[str, float] = {}
        for lid, load in loads.items():
            # During the outage the aggregate still reaches the first switch
            # (and is dropped there), so only the ingress link stays loaded.
            share = 1.0 if lid == network.ingress_link else up
            rates[lid] = observed(load.carried_bps * share + load.background_bps)
        observation = Observation(
            now_s=(k + 1) * dt_s,
            link_rates_bps=rates,
            ingress_rate_bps=rates[network.ingress_link],
            egress_rate_bps=rates[network.egress_link],
        )
        new_route = tuple(policy.decide(observation))
        switched = new_route != route
        if switched:
            result.changes.append(
                {"time_s": (k + 1) * dt_s, "previous_route": route, "route": new_route}
            )
        route = new_route
    return result


def plain_sum(values: Iterable[Any]) -> Any:
    """Left-to-right sum, identical to the built-in ``sum`` of Python <= 3.11.

    From Python 3.12 the built-in ``sum`` adds floats with compensated
    (Neumaier) summation, which can change the last bit of a result.  The
    simulator's summaries are serialised (mock ``summary.json`` files are
    hashed into manifests), so float totals here use this fixed order.  The
    accumulator starts at the integer ``0`` like the built-in, so integer
    and empty sums keep their type.
    """
    total = 0
    for value in values:
        total += value
    return total


def _episodes(flags: Sequence[bool]) -> list[tuple[int, int]]:
    episodes, start = [], None
    for index, flag in enumerate(flags):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            episodes.append((start, index))
            start = None
    if start is not None:
        episodes.append((start, len(flags)))
    return episodes


def summarize(
    result: SimulationResult,
    network: FluidNetwork,
    *,
    high: float = 0.8,
    flap_window_s: float = 10.0,
    phases: Sequence[tuple[str, float, float]] = (),
    sum_rates: Callable[[Iterable[float]], float] = plain_sum,
) -> dict[str, Any]:
    """Evaluation metrics for one run (design table 5.1).

    Registered predictions supply their original floating-point accumulation
    rule for rate and backlog totals.  Every float total uses a fixed
    left-to-right order (:func:`plain_sum` by default), so a summary is
    byte-identical on every Python version.
    """
    dt, steps = result.dt_s, result.steps
    duration = len(steps) * dt
    offered = sum_rates(s.demand_bps for s in steps) * dt
    delivered = sum_rates(s.delivered_bps for s in steps) * dt

    queueing = result.model == "queue"

    def loss_pct(subset: Sequence[StepRecord]) -> float | None:
        sent = sum_rates(s.demand_bps for s in subset)
        if sent <= 0.0:
            return None
        if queueing:
            # Delivery lags arrival by the queueing delay; count what was lost.
            return 100.0 * sum_rates(s.dropped_bps for s in subset) / sent
        return 100.0 * (1.0 - sum_rates(s.delivered_bps for s in subset) / sent)

    changes = result.changes
    flaps = 0
    left_at: dict[tuple[str, ...], float] = {}
    for change in changes:
        returned_from = left_at.get(change["route"])
        if returned_from is not None and change["time_s"] - returned_from <= flap_window_s:
            flaps += 1
        left_at[change["previous_route"]] = change["time_s"]
    times = [c["time_s"] for c in changes]
    dwells = [b - a for a, b in zip(times, times[1:])]
    flow_mods = sum(
        RULES_PER_SWITCH
        * (network.switches_on(c["previous_route"]) + network.switches_on(c["route"]))
        for c in changes
    )
    episodes = _episodes([s.overloaded for s in steps])
    summary: dict[str, Any] = {
        "policy": result.policy,
        "duration_s": duration,
        "offered_mbit": offered / 1e6,
        "delivered_mbit": delivered / 1e6,
        "loss_pct": loss_pct(steps) if queueing else (
            100.0 * (1.0 - delivered / offered) if offered > 0 else None),
        "overload_time_s": sum(1 for s in steps if s.overloaded) * dt,
        "time_above_high_s": sum(1 for s in steps if s.offered_utilization >= high) * dt,
        "overload_episodes": len(episodes),
        "mean_time_to_mitigate_s": (
            sum(end - start for start, end in episodes) * dt / len(episodes)
            if episodes else None
        ),
        "route_changes": len(changes),
        "flaps": flaps,
        "changes_per_minute": 60.0 * len(changes) / duration if duration > 0 else 0.0,
        "min_dwell_s": min(dwells) if dwells else None,
        "mean_dwell_s": plain_sum(dwells) / len(dwells) if dwells else None,
        "flow_mods": flow_mods,
        "time_off_default_s": sum(1 for s in steps if s.route != network.default_route) * dt,
    }
    if queueing:
        # Queueing delay seen by the managed traffic, weighted by demand.
        weighted = [(s.queue_delay_s, s.demand_bps) for s in steps if s.demand_bps > 0]
        total = plain_sum(w for _d, w in weighted)
        delays = sorted(d for d, _w in weighted)
        stranded = sum_rates(c.get("stranded_bits", 0.0) for c in changes)
        summary.update({
            "mean_queue_delay_ms": (1e3 * plain_sum(d * w for d, w in weighted) / total
                                    if total > 0 else 0.0),
            "p95_queue_delay_ms": (1e3 * delays[int(round(0.95 * (len(delays) - 1)))]
                                   if delays else 0.0),
            "reorder_exposed_pct": 100.0 * stranded / offered if offered > 0 else 0.0,
        })
    for name, start, end in phases:
        subset = [s for s in steps if start <= s.time_s < end]
        summary[f"loss_pct_{name}"] = loss_pct(subset)
    return summary
