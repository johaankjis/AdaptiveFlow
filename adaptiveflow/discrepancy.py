"""Simulated-versus-RECORDED discrepancy analysis for baseline trials (M4B).

For one recorded trial this module puts three things side by side:

* what was RECORDED (summary.json, decision log, ping log, link counters);
* what the offline fluid model SIMULATES when the trial's own policy is
  replayed on the trial's measured demand;
* checks of the model's unmeasured assumptions against the record (the
  route-swap outage, telemetry consistency, the demand extraction).

It reads run directories strictly read-only.  It makes no claim about
AdaptiveFlow: it only asks whether the model reproduces the baselines.
"""

from __future__ import annotations

import json
import os
import re
import statistics
from pathlib import Path
from typing import Any, Sequence

from mapleleaf import metrics as ml_metrics
from mapleleaf.topology import Topology

from .network import FluidNetwork
from .policies import AdaptiveFlowParams, ConventionalPolicy, ReactiveBaselinePolicy
from .recorded import RecordedTrace, _interval_rates, load_recorded_trace
from .simulator import simulate, summarize

__all__ = ["analyze_recorded_trial", "render_discrepancy_report"]

REACTIVE_ID = "reactive-congestion-v1"
OUTAGE_GRID = (0.0, 0.05, 0.1, 0.25, 0.5)
_PING_RE = re.compile(r"^\s*\[(\d+(?:\.\d+)?)\].*?icmp_seq=(\d+)")


def _own_policy(trace: RecordedTrace, network: FluidNetwork, topology: Topology):
    if trace.policy_id == REACTIVE_ID:
        return ReactiveBaselinePolicy(network, topology)
    return ConventionalPolicy(network)


def _dwell(times: Sequence[float]) -> float | None:
    gaps = [b - a for a, b in zip(times, times[1:])]
    return statistics.fmean(gaps) if gaps else None


def _simulate_own(trace: RecordedTrace, network: FluidNetwork, topology: Topology,
                  outage_s: float) -> dict[str, Any]:
    result = simulate(network, _own_policy(trace, network, topology), trace.demand_bps,
                      dt_s=trace.dt_s, switch_outage_s=outage_s)
    summary = summarize(result, network, phases=trace.phases)
    times = [c["time_s"] for c in result.changes]
    out = {"route_changes": len(times), "mean_dwell_s": _dwell(times), "change_times_s": times}
    for name, _start, _end in trace.phases:
        out[f"{name}_loss_pct"] = summary.get(f"loss_pct_{name}")
    return out


def _recorded_block(run_dir: Path, trace: RecordedTrace) -> dict[str, Any]:
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    times = list(trace.recorded_change_times_s)
    out: dict[str, Any] = {"route_changes": len(times), "mean_dwell_s": _dwell(times),
                           "change_times_s": times}
    for name, _start, _end in trace.phases:
        phase = summary.get("phases", {}).get(name, {})
        out[f"{name}_loss_pct"] = (phase.get("aggregate") or {}).get("loss_pct")
        out[f"{name}_planned_mbit"] = ((phase.get("aggregate") or {}).get("offered_rate_bps")
                                       or 0) / 1e6
    return out


def _demand_check(trace: RecordedTrace, recorded: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for name, start, end in trace.phases:
        steps = [d for k, d in enumerate(trace.demand_bps) if start <= k * trace.dt_s < end]
        measured = statistics.fmean(steps) / 1e6 if steps else None
        planned = recorded.get(f"{name}_planned_mbit") or None
        out[name] = {
            "planned_mbit": planned, "measured_mbit": measured,
            "ratio": (measured / planned) if measured is not None and planned else None,
        }
    return out


def _probe_outage(run_dir: Path, change_times: Sequence[float]) -> dict[str, Any]:
    """Estimate the forwarding interruption at each recorded route change
    from gaps in the probe replies.  Resolution is one probe interval."""
    path = run_dir / "raw" / "ping.log"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"available": False}
    replies = [(float(m.group(1)), int(m.group(2))) for m in map(_PING_RE.match, lines) if m]
    if len(replies) < 3:
        return {"available": False}
    start = replies[0][0]
    stamps = [t - start for t, _seq in replies]
    interval = statistics.median(b - a for a, b in zip(stamps, stamps[1:]))
    estimates = []
    for change in change_times:
        window = [(a, b) for a, b in zip(stamps, stamps[1:]) if a <= change + 1.0 and b >= change]
        if window:
            estimates.append(max(0.0, max(b - a for a, b in window) - interval))
    lost = sum(b - a - 1 for (_t1, a), (_t2, b) in zip(replies, replies[1:]) if b - a > 1)
    return {
        "available": True,
        "probe_interval_s": interval,
        "resolution_s": interval,
        "per_change_outage_s": estimates,
        "median_outage_s": statistics.median(estimates) if estimates else None,
        "max_outage_s": max(estimates) if estimates else None,
        "probes_lost_total": lost,
    }


def _telemetry(run_dir: Path, network: FluidNetwork, trace: RecordedTrace) -> dict[str, Any]:
    """Delivered/offered ratio in the first (uncongested) phase: its spread
    is the telemetry noise the loss tolerance has to exceed."""
    samples = ml_metrics.parse_link_counters_jsonl(run_dir / "raw" / "link_counters.jsonl")
    ingress = {(a, b): r for a, b, r in _interval_rates(samples, network.ingress_link)}
    egress = {(a, b): r for a, b, r in _interval_rates(samples, network.egress_link)}
    if not trace.phases:
        return {"available": False}
    _name, start, end = trace.phases[0]
    ratios = [
        egress[key] / rate for key, rate in ingress.items()
        if key in egress and rate > 0 and start + 1.0 <= key[0] and key[1] <= end
    ]
    if len(ratios) < 3:
        return {"available": False}
    return {"available": True, "phase": _name, "samples": len(ratios),
            "delivery_ratio_mean": statistics.fmean(ratios),
            "delivery_ratio_sd": statistics.pstdev(ratios),
            "delivery_ratio_min": min(ratios)}


def _gap(recorded: Any, simulated: Any) -> float | None:
    if recorded is None or simulated is None:
        return None
    return float(simulated) - float(recorded)


def analyze_recorded_trial(run_dir: "str | os.PathLike[str]", network: FluidNetwork,
                           topology: Topology, *, assumed_outage_s: float = 0.1,
                           dt_s: float = 0.5) -> dict[str, Any]:
    run_path = Path(run_dir)
    trace = load_recorded_trace(run_path, network, dt_s=dt_s)
    recorded = _recorded_block(run_path, trace)
    simulated = _simulate_own(trace, network, topology, assumed_outage_s)
    demand = _demand_check(trace, recorded)
    probe = _probe_outage(run_path, trace.recorded_change_times_s)
    telemetry = _telemetry(run_path, network, trace)
    congested = trace.phases[-1][0] if trace.phases else None

    calibration = []
    for outage in OUTAGE_GRID:
        sim = _simulate_own(trace, network, topology, outage)
        calibration.append({
            "outage_s": outage, "route_changes": sim["route_changes"],
            "congested_loss_pct": sim.get(f"{congested}_loss_pct") if congested else None,
        })

    def error(entry: dict[str, Any]) -> float:
        changes = abs(entry["route_changes"] - recorded["route_changes"]) / max(
            recorded["route_changes"], 1)
        rec_loss = recorded.get(f"{congested}_loss_pct") if congested else None
        loss = (abs(entry["congested_loss_pct"] - rec_loss) / max(rec_loss, 1.0)
                if rec_loss is not None and entry["congested_loss_pct"] is not None else 0.0)
        return changes + loss

    best = min(calibration, key=error)
    gaps = {
        "route_changes": _gap(recorded["route_changes"], simulated["route_changes"]),
        "mean_dwell_s": _gap(recorded["mean_dwell_s"], simulated["mean_dwell_s"]),
    }
    for name, _s, _e in trace.phases:
        gaps[f"{name}_loss_pct"] = _gap(recorded.get(f"{name}_loss_pct"),
                                        simulated.get(f"{name}_loss_pct"))

    findings = []
    for name, check in demand.items():
        if check["ratio"] is not None and not 0.9 <= check["ratio"] <= 1.1:
            findings.append(
                f"Demand extraction: measured ingress rate in the {name} phase is "
                f"{check['ratio']:.2f}x the planned offered rate; the demand trace (and every "
                "simulation on it) is suspect.")
    if trace.source_interval_s > dt_s + 1e-9:
        findings.append(
            f"Sampling: counters were recorded every {trace.source_interval_s:.2f} s but the "
            f"controller decides every {dt_s:.2f} s; sub-interval demand variation is lost.")
    if recorded["route_changes"] or simulated["route_changes"]:
        rel = abs(gaps["route_changes"]) / max(recorded["route_changes"], 1)
        if rel > 0.3:
            direction = "more" if gaps["route_changes"] > 0 else "fewer"
            findings.append(
                f"Route changes: the model makes {direction} changes than were recorded "
                f"({simulated['route_changes']} vs {recorded['route_changes']}). Candidate "
                "causes: live loop period or decision latency differs from the model's 0.5 s; "
                "the assumed swap outage is wrong; HTB shaping keeps measured utilization "
                "below the 0.8 threshold more often than the fluid model does.")
    if probe.get("available") and probe.get("median_outage_s") is not None:
        if abs(probe["median_outage_s"] - assumed_outage_s) > probe["resolution_s"]:
            findings.append(
                f"Swap outage: probe gaps suggest about {probe['median_outage_s']:.2f} s per "
                f"change, against the assumed {assumed_outage_s:.2f} s (resolution "
                f"{probe['resolution_s']:.2f} s).")
    if telemetry.get("available"):
        tolerance = AdaptiveFlowParams().loss_tolerance
        if telemetry["delivery_ratio_sd"] > tolerance / 2.0:
            findings.append(
                f"Telemetry noise: delivered/offered ratio has s.d. "
                f"{telemetry['delivery_ratio_sd']:.3f} with no congestion; AdaptiveFlow's loss "
                f"tolerance ({tolerance}) is too tight for this telemetry.")
    if congested and gaps.get(f"{congested}_loss_pct") is not None:
        if abs(gaps[f"{congested}_loss_pct"]) > 5.0:
            findings.append(
                f"Loss: simulated loss in the {congested} phase differs from the record by "
                f"{gaps[f'{congested}_loss_pct']:+.1f} percentage points. The fluid model has "
                "no queue, and iperf3 reports datagram loss, not a rate shortfall.")
    if not findings:
        findings.append("No discrepancy above the reporting thresholds.")

    return {
        "run_id": trace.run_id, "policy_id": trace.policy_id,
        "execution_mode": trace.execution_mode,
        "source_interval_s": trace.source_interval_s,
        "assumed_outage_s": assumed_outage_s,
        "recorded": recorded, "simulated": simulated, "gaps_simulated_minus_recorded": gaps,
        "demand_check": demand, "probe_outage": probe, "telemetry": telemetry,
        "outage_calibration": calibration, "best_fitting_outage_s": best["outage_s"],
        "findings": findings,
    }


def _fmt(value: Any, spec: str = "{:.2f}") -> str:
    return "n/a" if value is None else spec.format(value)


def render_discrepancy_report(analyses: Sequence[dict[str, Any]]) -> str:
    lines = [
        "## Simulated versus RECORDED baseline trials", "",
        "RECORDED columns are measurements from the trial artifacts. SIMULATED columns "
        "replay the trial's own policy on its measured demand in the offline fluid model. "
        "The best-fitting outage is fitted to these same trials and is not a validation.", "",
    ]
    if not analyses:
        return "\n".join(lines + ["No recorded run directories were supplied.", ""])
    lines += [
        "| Run | Policy | Mode | Route changes rec. / sim. | Mean dwell (s) rec. / sim. | "
        "Congested-phase loss (%) rec. / sim. | Probe outage (s) | Best-fitting outage (s) |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for a in analyses:
        rec, sim = a["recorded"], a["simulated"]
        key = next((k for k in rec if k.endswith("_loss_pct") and "congested" in k
                    and not k.startswith("uncongested")), None)
        lines.append(
            f"| {a['run_id']} | {a['policy_id']} | {a['execution_mode']} | "
            f"{rec['route_changes']} / {sim['route_changes']} | "
            f"{_fmt(rec['mean_dwell_s'])} / {_fmt(sim['mean_dwell_s'])} | "
            f"{_fmt(rec.get(key))} / {_fmt(sim.get(key))} | "
            f"{_fmt(a['probe_outage'].get('median_outage_s'))} | "
            f"{_fmt(a['best_fitting_outage_s'])} |")
    lines.append("")
    for a in analyses:
        lines += [f"### {a['run_id']}", ""]
        lines += [f"- {finding}" for finding in a["findings"]]
        lines.append("")
    return "\n".join(lines)
