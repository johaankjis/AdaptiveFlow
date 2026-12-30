"""Recorded-trace validation of the fluid and queue models (M4C).

Run on the Ubuntu PC against the recorded run directories (read-only).  Each
run directory is labelled CALIBRATION or EVALUATION by the caller; the
models have no fitted parameter, so calibration trials are only checked,
never fitted.

Besides loss and route changes, the queue model makes a prediction that no
earlier analysis has used: the probe round-trip time in the congested phase.
A packet waits behind the backlog of the bottleneck queue, so
``predicted congested RTT = recorded uncongested RTT + queueing delay``.
The fluid model has no queue and predicts no increase. Congested probe RTT
is a separate outcome from the reported loss that informed the zero-outage
scenario. The comparison still uses the same trials and a measured baseline.
"""

from __future__ import annotations

import os
import statistics
from pathlib import Path
from typing import Any, Sequence

from mapleleaf.manifest import sha256_file
from mapleleaf.topology import Topology
from visualization.comparative import LIVE_MODE, POLICY_CONVENTIONAL, POLICY_REACTIVE
from visualization.data import load_trial_summary

from .network import FluidNetwork
from .policies import ConventionalPolicy, ReactiveBaselinePolicy
from .queueing import QueueingNetwork
from .recorded import load_recorded_trace
from .simulator import simulate, summarize

__all__ = ["render_recorded_validation", "validate_recorded_trial"]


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
    allow_offline_fixtures: bool = False,
) -> dict[str, Any]:
    if set_label not in ("calibration", "evaluation"):
        raise ValueError("set_label must be 'calibration' or 'evaluation'")
    run_path = Path(run_dir)
    summary = load_trial_summary(run_path / "summary.json")
    mode = summary["execution_mode"]
    if mode != LIVE_MODE and not (allow_offline_fixtures and mode == "offline-dry-run"):
        raise ValueError(f"{run_path}: expected {LIVE_MODE} evidence, found {mode!r}")
    expected_policy = POLICY_CONVENTIONAL if set_label == "calibration" else POLICY_REACTIVE
    if summary["policy_id"] != expected_policy:
        raise ValueError(f"{run_path}: {set_label} requires policy {expected_policy!r}")
    if summary["topology_id"] != topology.topology_id:
        raise ValueError(f"{run_path}: summary topology does not match {topology.topology_id!r}")
    fluid = FluidNetwork(topology)
    bottleneck = min(fluid.route_links(fluid.default_route), key=fluid.capacity_bps.__getitem__)
    if (tuple(summary["expected_route"]) != fluid.default_route
            or summary["bottleneck_link_id"] != bottleneck):
        raise ValueError(f"{run_path}: recorded default route or bottleneck differs from topology")
    trace = load_recorded_trace(run_path, fluid, dt_s=dt_s)
    phases = {phase[0]: phase for phase in trace.phases}
    try:
        congested = phases["congested"]
        uncongested = phases["uncongested"]
    except KeyError as error:
        raise ValueError(f"{run_path}: missing workload phase {error}") from error
    if any(duration <= 0.0 for _name, duration in trace.ingress_coverage_s):
        raise ValueError(f"{run_path}: ingress counters do not cover both workload phases")
    base = _phase_rtt(summary, uncongested[0])
    rows = []
    for model in ("fluid", "queue", "queue-drop-stranded"):
        network = fluid if model == "fluid" else QueueingNetwork(topology)
        for outage in outages:
            policy = (ReactiveBaselinePolicy(network, topology)
                      if trace.policy_id == POLICY_REACTIVE else ConventionalPolicy(network))
            result = simulate(network, policy, trace.demand_bps, dt_s=dt_s,
                              switch_outage_s=outage, drop_stranded=model == "queue-drop-stranded")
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
    congested_name = congested[0]
    aggregate = (summary.get("phases", {}).get(congested_name) or {}).get("aggregate") or {}
    input_hashes = {
        name: sha256_file(run_path / name)
        for name in ("manifest.json", "summary.json", "workload.json", "raw/link_counters.jsonl",
                     "raw/controller_events.jsonl", "raw/decision_log.jsonl", "raw/ping.log")
        if (run_path / name).is_file()
    }
    return {
        "run_id": trace.run_id,
        "set": set_label,
        "policy_id": trace.policy_id,
        "execution_mode": trace.execution_mode,
        "evidence_kind": "live-measurement" if mode == LIVE_MODE else "offline-fixture",
        "recording_git_commit": trace.git_commit,
        "input_sha256": input_hashes,
        "data_quality": {
            "execution_verified": trace.execution_verified,
            "mid_trial_telemetry_errors": trace.mid_trial_telemetry_errors,
            "ingress_coverage": {
                name: {"observed_s": seconds, "expected_s": phases[name][2] - phases[name][1]}
                for name, seconds in trace.ingress_coverage_s
            },
            "counter_interval_s": trace.source_interval_s,
            "replay_interval_s": dt_s,
        },
        "recorded": {
            "congested_loss_pct": aggregate.get("loss_pct"),
            "route_changes": len(trace.recorded_change_times_s),
            "uncongested_rtt": base,
            "congested_rtt": _phase_rtt(summary, congested_name),
        },
        "simulated": rows,
    }


def _fmt(value: Any, spec: str = "{:.2f}") -> str:
    return "n/a" if value is None else spec.format(value)


def render_recorded_validation(trials: Sequence[dict[str, Any]]) -> str:
    lines = [
        "## Trial artifacts against the fluid and queue models", "",
        "The evidence column distinguishes live measurements from offline fixtures. Replay "
        "uses access-counter demand and the trial's policy. No model parameter was fitted. "
        "The RTT proxy adds the baseline mean RTT to the modeled queue delay percentile. "
        "The artifact route-change count comes from logged switch decisions. "
        "The queue-drop-stranded rows test loss of the managed backlog on the old route "
        "at a switch.", "",
        "| Set | Evidence | Run | Model | Outage (s) | Congested loss (%) artifact / sim. | "
        "Route changes artifact / sim. | Congested p95 RTT (ms) artifact / proxy |",
        "|---|---|---|---|---:|---:|---:|---:|",
    ]
    for trial in trials:
        rec = trial["recorded"]
        for row in trial["simulated"]:
            lines.append(
                f"| {trial['set'].upper()} | {trial['evidence_kind']} | "
                f"{trial['run_id']} | {row['model']} | "
                f"{row['switch_outage_s']} | {_fmt(rec['congested_loss_pct'])} / "
                f"{_fmt(row['simulated_congested_loss_pct'])} | {rec['route_changes']} / "
                f"{row['simulated_route_changes']} | {_fmt(rec['congested_rtt']['p95_ms'], '{:.0f}')}"
                f" / {_fmt(row['predicted_congested_rtt_p95_ms'], '{:.0f}')} |")
    lines.extend(["", "### Input quality", ""])
    for trial in trials:
        quality = trial["data_quality"]
        coverage = ", ".join(
            f"{name} {value['observed_s']:.3f}/{value['expected_s']:.3f} s"
            for name, value in quality["ingress_coverage"].items()
        )
        lines.append(f"- {trial['run_id']} — {coverage} covered by ingress counters. "
                     f"Execution verified in artifact: {quality['execution_verified']}. "
                     f"Mid-trial telemetry errors: {quality['mid_trial_telemetry_errors']}.")
    return "\n".join(lines) + "\n"
