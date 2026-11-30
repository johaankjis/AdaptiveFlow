"""Recorded-trace validation of the fluid and queue models (M4C).

Run on the Ubuntu PC against the recorded run directories (read-only).  Each
run directory is labelled CALIBRATION or EVALUATION by the caller; the
models have no fitted parameter, so calibration trials are only checked,
never fitted.

Besides loss and route changes, the queue model makes a prediction that no
earlier analysis has used: the probe round-trip time in the congested phase.
A packet waits behind the backlog of the bottleneck queue, so
``predicted congested RTT = recorded uncongested RTT + queueing delay``.
The fluid model has no queue and predicts no increase.  The recorded RTTs
in ``summary.json`` were never used to build either model, so this is an
out-of-sample check.
"""

from __future__ import annotations

import json
import os
import statistics
from pathlib import Path
from typing import Any, Sequence

from mapleleaf.topology import Topology

from .network import FluidNetwork
from .policies import ConventionalPolicy, ReactiveBaselinePolicy
from .queueing import QueueingNetwork
from .recorded import load_recorded_trace
from .simulator import simulate, summarize

__all__ = ["render_recorded_validation", "validate_recorded_trial"]

REACTIVE_ID = "reactive-congestion-v1"


def _phase_rtt(summary: dict[str, Any], phase: str) -> dict[str, Any]:
    probe = (summary.get("phases", {}).get(phase) or {}).get("probe_rtt") or {}
    return {"avg_ms": probe.get("rtt_avg_ms"), "p95_ms": probe.get("rtt_p95_ms")}


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[int(round(q * (len(ordered) - 1)))]


def validate_recorded_trial(
    run_dir: "str | os.PathLike[str]",
    set_label: str,
    topology: Topology,
    *,
    outages: Sequence[float] = (0.0, 0.1),
    dt_s: float = 0.5,
) -> dict[str, Any]:
    if set_label not in ("calibration", "evaluation"):
        raise ValueError("set_label must be 'calibration' or 'evaluation'")
    run_path = Path(run_dir)
    summary = json.loads((run_path / "summary.json").read_text(encoding="utf-8"))
    rows = []
    trace = None
    for model in ("fluid", "queue"):
        network = QueueingNetwork(topology) if model == "queue" else FluidNetwork(topology)
        trace = load_recorded_trace(run_path, network, dt_s=dt_s)
        congested = trace.phases[-1]
        base = _phase_rtt(summary, trace.phases[0][0])
        for outage in outages:
            policy = (ReactiveBaselinePolicy(network, topology)
                      if trace.policy_id == REACTIVE_ID else ConventionalPolicy(network))
            result = simulate(network, policy, trace.demand_bps, dt_s=dt_s,
                              switch_outage_s=outage)
            sim = summarize(result, network, phases=trace.phases)
            delays = [s.queue_delay_s * 1e3 for s in result.steps
                      if congested[1] <= s.time_s < congested[2]]
            p95_delay = _percentile(delays, 0.95) or 0.0
            mean_delay = statistics.fmean(delays) if delays else 0.0
            rows.append({
                "model": model,
                "switch_outage_s": outage,
                "simulated_congested_loss_pct": sim.get(f"loss_pct_{congested[0]}"),
                "simulated_route_changes": sim["route_changes"],
                "predicted_congested_rtt_avg_ms": (base["avg_ms"] + mean_delay
                                                   if base["avg_ms"] is not None else None),
                "predicted_congested_rtt_p95_ms": (base["avg_ms"] + p95_delay
                                                   if base["avg_ms"] is not None else None),
            })
    congested_name = trace.phases[-1][0]
    aggregate = (summary.get("phases", {}).get(congested_name) or {}).get("aggregate") or {}
    return {
        "run_id": trace.run_id,
        "set": set_label,
        "policy_id": trace.policy_id,
        "execution_mode": trace.execution_mode,
        "recorded": {
            "congested_loss_pct": aggregate.get("loss_pct"),
            "route_changes": len(trace.recorded_change_times_s),
            "uncongested_rtt": _phase_rtt(summary, trace.phases[0][0]),
            "congested_rtt": _phase_rtt(summary, congested_name),
        },
        "simulated": rows,
    }


def _fmt(value: Any, spec: str = "{:.2f}") -> str:
    return "n/a" if value is None else spec.format(value)


def render_recorded_validation(trials: Sequence[dict[str, Any]]) -> str:
    lines = [
        "## RECORDED trials against the fluid and queue models", "",
        "RECORDED values come from the trial artifacts. Model values replay the trial's "
        "own policy on its measured demand. No model parameter was fitted to any trial.", "",
        "| Set | Run | Model | Outage (s) | Congested loss (%) rec. / sim. | Route changes "
        "rec. / sim. | Congested p95 RTT (ms) rec. / pred. |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for trial in trials:
        rec = trial["recorded"]
        for row in trial["simulated"]:
            lines.append(
                f"| {trial['set'].upper()} | {trial['run_id']} | {row['model']} | "
                f"{row['switch_outage_s']} | {_fmt(rec['congested_loss_pct'])} / "
                f"{_fmt(row['simulated_congested_loss_pct'])} | {rec['route_changes']} / "
                f"{row['simulated_route_changes']} | {_fmt(rec['congested_rtt']['p95_ms'], '{:.0f}')}"
                f" / {_fmt(row['predicted_congested_rtt_p95_ms'], '{:.0f}')} |")
    return "\n".join(lines) + "\n"
