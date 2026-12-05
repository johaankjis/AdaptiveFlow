"""Markdown report and helper traces for M4C."""

from __future__ import annotations

from typing import Any, Mapping

from .m4c import PredictionAgreement
from .policies import AdaptiveFlowPolicy
from .queueing import QueueingNetwork
from .simulator import simulate
from .study import VARIANT_LABELS
from .validation import planned_demand_frame_bps

__all__ = ["overshoot_trace", "render_m4c_report"]


def overshoot_trace() -> tuple[list[dict[str, Any]], float]:
    """Original AdaptiveFlow on the planned workload in frame bits (queue model)."""
    scenario, demand = planned_demand_frame_bps()
    network = QueueingNetwork(scenario.topology)
    policy = AdaptiveFlowPolicy(network)
    simulate(network, policy, demand, dt_s=scenario.dt_s, switch_outage_s=0.0)
    change = policy.decisions[0]["time_s"] if policy.decisions else float("nan")
    return policy.trace, change


def _ci(stat: Mapping[str, Any], spec: str = "{:.2f}") -> str:
    low, high = stat["ci95"]
    return f"{spec.format(stat['mean'])} [{spec.format(low)}, {spec.format(high)}]"


def render_m4c_report(validation: Mapping[str, Any], bounds: Mapping[float, Any],
                      confirmation: Mapping[str, Any],
                      prediction_agreement: PredictionAgreement) -> str:
    lines = ["# M4C report", "",
             "## 1. Models against the reported recorded values", "",
             f"Inputs: {validation['inputs']}. Fitted parameters: none.", "",
             "| Set | Policy | Model | Outage (s) | Congested loss (%) sim. / rec. | Error (pp) | "
             "Route changes sim. / rec. |", "|---|---|---|---:|---:|---:|---:|"]
    for row in validation["rows"]:
        lines.append(
            f"| {row['set'].upper()} | {row['policy']} | {row['model']} | "
            f"{row['switch_outage_s']} | {row['simulated_congested_loss_pct']:.2f} / "
            f"{row['recorded_congested_loss_pct']:.2f} | {row['loss_error_pp']:+.2f} | "
            f"{row['simulated_route_changes']} / {row['recorded_route_changes']} |")
    lines += ["", "## 2. Swap-outage and stranded-backlog sensitivity", "",
              "The reported reactive loss motivated the zero-outage case. Agreement "
              "at that setting is not independent validation. Grid results are "
              "conditional on the model and do not measure the live swap outage.", ""]
    for resolution, bound in bounds.items():
        lines.append(
            f"- Recorded 0 % read with resolution {resolution} %: largest consistent grid "
            f"outage {bound['largest_consistent_grid_outage_s']} s, smallest inconsistent "
            f"{bound['smallest_inconsistent_grid_outage_s']} s ({bound['model']} model).")
    for row in validation["stranded_backlog_sensitivity"]:
        lines.append(
            f"- Dropping old-route managed backlog: {row['simulated_congested_loss_pct']:.2f} % "
            f"simulated reactive loss at {row['switch_outage_s']} s outage.")
    lines += ["", "## 3. Confirmation study (SIMULATED, seeds "
              f"{confirmation['seeds'][0]}-{confirmation['seeds'][-1]})", ""]
    for key, block in confirmation["runs"].items():
        lines += [f"### {key}", "", "| Variant | Loss (%) | Route changes | Flaps | "
                  "p95 queueing delay (ms) | Reorder-exposed (%) |", "|---|---:|---:|---:|---:|---:|"]
        for variant, row in block["overall"].items():
            delay = _ci(row["p95_queue_delay_ms"], "{:.0f}") if "p95_queue_delay_ms" in row else "n/a"
            reorder = _ci(row["reorder_exposed_pct"]) if "reorder_exposed_pct" in row else "n/a"
            lines.append(f"| {VARIANT_LABELS[variant]} | {_ci(row['loss_pct'])} | "
                         f"{_ci(row['route_changes'])} | {_ci(row['flaps'])} | {delay} | {reorder} |")
        lines += ["", "r1 - original: " + "; ".join(
            f"{m} {_ci(s)}" for m, s in block["r1_minus_original"].items()), ""]
    decision = confirmation["r1_decision"]
    lines += ["## 4. Pre-declared r1 rule", "", confirmation["r1_rule"]["statement"], "",
              "The rule and results share their first repository commit. "
              "The repository does not independently timestamp the rule before analysis.", "",
              f"**Outcome: {'adopt r1' if decision['adopt_r1'] else 'keep the original'}.**", ""]
    for check in decision["checks"]:
        lines.append(f"- {check['model']}: (a) {check['a_loss_upper_pp']:+.3f} pp "
                     f"{'pass' if check['a_pass'] else 'FAIL'}; (b) "
                     f"{check['b_route_change_upper']:+.3f} "
                     f"{'pass' if check['b_pass'] else 'FAIL'}; (c) worst topology "
                     f"{check['c_worst_topology']} {check['c_worst_topology_loss_lower_pp']:+.3f} pp "
                     f"{'pass' if check['c_pass'] else 'FAIL'}")
    lines += ["", "## 5. Pre-registered predictions", "",
              f"Agreement with the frozen file `protocol/m4c/predictions.json` is "
              f"`{prediction_agreement.value}`. Only exact agreement passes verification.", ""]
    return "\n".join(lines)
