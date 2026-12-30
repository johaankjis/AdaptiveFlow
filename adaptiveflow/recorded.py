"""Demand traces from RECORDED experiment artifacts (design section 6.3).

Reads a run directory produced by ``mapleleaf.runner`` strictly read-only
and turns it into inputs for the offline simulator:

* the offered demand over time, from the source access link's counters;
* what the recorded trial actually did (route changes, bottleneck
  utilization), for validating the fluid model against the measurement.

Nothing here re-runs or alters an experiment.  A policy simulated on a
recorded demand trace is a model-based counterfactual, not a measurement.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from mapleleaf import metrics as ml_metrics
from mapleleaf.topology import Topology

from .network import FluidNetwork
from .policies import ConventionalPolicy, ReactiveBaselinePolicy
from .simulator import simulate

__all__ = ["RecordedTrace", "load_recorded_trace", "validate_fluid_model"]


@dataclass(frozen=True)
class RecordedTrace:
    run_dir: Path
    run_id: str
    policy_id: str
    execution_mode: str
    dt_s: float
    demand_bps: tuple[float, ...]
    source_interval_s: float                    # median spacing of the recorded samples
    phases: tuple[tuple[str, float, float], ...]
    recorded_change_times_s: tuple[float, ...]  # route changes the live trial made
    recorded_bottleneck_utilization: tuple[tuple[float, float], ...]  # (elapsed_s, ratio)
    bottleneck_link_id: str
    ingress_coverage_s: tuple[tuple[str, float], ...]
    execution_verified: bool
    mid_trial_telemetry_errors: int
    git_commit: str | None


def _interval_rates(samples: Sequence[Any], link: str, *,
                    ingress_rx: bool = False) -> list[tuple[float, float, float]]:
    """``[(start_s, end_s, bit/s)]`` for ``link`` from cumulative counters.

    The access link is polled on its switch-side interface, where traffic
    from the host is counted as received bytes. Offline fixtures may
    synthesize only one direction, so they use the larger delta.
    """
    by_interface: dict[str, list[Any]] = {}
    for sample in samples:
        if sample.link_id == link:
            by_interface.setdefault(sample.interface_name, []).append(sample)
    best: dict[tuple[float, float], float] = {}
    for series in by_interface.values():
        series.sort(key=lambda s: s.elapsed_s)
        for previous, current in zip(series, series[1:]):
            span = current.elapsed_s - previous.elapsed_s
            if not math.isfinite(span) or span <= 0.0 or previous.elapsed_s < 0.0:
                raise ValueError(f"{link}: invalid or duplicate ingress counter timestamps")
            rx = current.rx_bytes - previous.rx_bytes
            tx = current.tx_bytes - previous.tx_bytes
            if min(rx, tx) < 0:
                raise ValueError(f"{link}: ingress byte counters decreased")
            delta = rx if ingress_rx else max(rx, tx)
            key = (previous.elapsed_s, current.elapsed_s)
            best[key] = max(best.get(key, 0.0), delta * 8.0 / span)
    intervals = sorted((start, end, rate) for (start, end), rate in best.items())
    if any(previous[1] > current[0] for previous, current in zip(intervals, intervals[1:])):
        raise ValueError(f"{link}: ingress counter intervals overlap")
    return intervals


def _resample(intervals: Sequence[tuple[float, float, float]], duration_s: float,
              dt_s: float) -> tuple[float, ...]:
    """Integrate interval rates over each grid cell, preserving observed bits."""
    if not math.isfinite(dt_s) or dt_s <= 0.0:
        raise ValueError("dt_s must be finite and positive")
    steps = math.ceil(duration_s / dt_s)
    trace = []
    cursor = 0
    for k in range(steps):
        start = k * dt_s
        end = min((k + 1) * dt_s, duration_s)
        while cursor < len(intervals) and intervals[cursor][1] <= start:
            cursor += 1
        bits = 0.0
        for index in range(cursor, len(intervals)):
            left, right, rate = intervals[index]
            if left >= end:
                break
            bits += max(0.0, min(right, end) - max(left, start)) * rate
        trace.append(bits / dt_s)
    return tuple(trace)


def load_recorded_trace(
    run_dir: "str | os.PathLike[str]", network: FluidNetwork, *, dt_s: float = 0.5
) -> RecordedTrace:
    """Extract the demand trace and the recorded behaviour of one trial."""
    from visualization.comparative import LIVE_MODE, load_trial_artifacts  # read-only loader

    artifacts = load_trial_artifacts(run_dir)
    counters = ml_metrics.parse_link_counters_jsonl(Path(run_dir) / "raw" / "link_counters.jsonl")
    intervals = _interval_rates(counters, network.ingress_link,
                                ingress_rx=artifacts.execution_mode == LIVE_MODE)
    if not intervals:
        raise ValueError(
            f"{os.fspath(run_dir)!r}: no counter samples for the ingress link "
            f"{network.ingress_link!r}; cannot extract the offered demand"
        )
    spans = sorted(end - start for start, end, _rate in intervals)
    coverage = tuple(
        (phase.phase_id, sum(max(0.0, min(end, phase.end_s) - max(start, phase.start_s))
                             for start, end, _rate in intervals))
        for phase in artifacts.phase_windows
    )
    return RecordedTrace(
        run_dir=Path(run_dir),
        run_id=artifacts.run_id,
        policy_id=artifacts.policy_id,
        execution_mode=artifacts.execution_mode,
        dt_s=dt_s,
        demand_bps=_resample(intervals, artifacts.trial_duration_s, dt_s),
        source_interval_s=spans[len(spans) // 2],
        phases=tuple((w.phase_id, w.start_s, w.end_s) for w in artifacts.phase_windows),
        recorded_change_times_s=tuple(c.elapsed_s for c in artifacts.route_changes),
        recorded_bottleneck_utilization=tuple(
            (s.elapsed_s, s.utilization_ratio) for s in artifacts.bottleneck_utilization
        ),
        bottleneck_link_id=artifacts.bottleneck_link_id,
        ingress_coverage_s=coverage,
        execution_verified=artifacts.execution_verified,
        mid_trial_telemetry_errors=sum(error.classification == "mid-trial"
                                       for error in artifacts.telemetry_errors),
        git_commit=artifacts.git_commit,
    )


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def validate_fluid_model(
    trace: RecordedTrace, network: FluidNetwork, topology: Topology, *,
    switch_outage_s: float = 0.1,
) -> dict[str, Any]:
    """Replay the trial's *own* policy on its demand and compare with the record.

    For a reactive trial: simulated versus recorded route-change count and
    the mean distance from each recorded change to the nearest simulated
    one.  For every trial: mean absolute error between simulated and
    recorded bottleneck-link utilization.  Large errors mean the fluid model
    does not describe this trial and counterfactuals on it deserve little
    weight.
    """
    reactive = trace.policy_id == "reactive-congestion-v1"
    policy = ReactiveBaselinePolicy(network, topology) if reactive else ConventionalPolicy(network)
    result = simulate(network, policy, trace.demand_bps, dt_s=trace.dt_s,
                      switch_outage_s=switch_outage_s)
    simulated_changes = [c["time_s"] for c in result.changes]
    capacity = network.capacity_bps[trace.bottleneck_link_id]
    errors = []
    for elapsed, recorded in trace.recorded_bottleneck_utilization:
        index = int(elapsed / trace.dt_s) - 1
        if 0 <= index < len(result.steps):
            step = result.steps[index]
            on_route = trace.bottleneck_link_id in network.route_links(step.route)
            simulated = min(step.demand_bps, capacity) / capacity if on_route else 0.0
            errors.append(abs(simulated - recorded))
    offsets = [
        min(abs(recorded - simulated) for simulated in simulated_changes)
        for recorded in trace.recorded_change_times_s
        if simulated_changes
    ]
    return {
        "run_id": trace.run_id,
        "policy_id": trace.policy_id,
        "recorded_route_changes": len(trace.recorded_change_times_s),
        "simulated_route_changes": len(simulated_changes),
        "mean_change_time_offset_s": _mean(offsets),
        "bottleneck_utilization_mae": _mean(errors),
        "utilization_samples_compared": len(errors),
    }
