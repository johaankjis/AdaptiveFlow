"""Markdown report for the M4B study (tables only; figures are separate)."""

from __future__ import annotations

from typing import Any, Mapping

from .study import VARIANT_LABELS

__all__ = ["render_study_report"]


def _ci(stat: Mapping[str, Any], spec: str = "{:.2f}") -> str:
    low, high = stat["ci95"]
    return f"{spec.format(stat['mean'])} [{spec.format(low)}, {spec.format(high)}]"


def render_study_report(study: Mapping[str, Any]) -> str:
    config = study["config"]
    seeds = config["evaluation_seeds"]
    lines = [
        "# M4B study report", "",
        f"**{study['label']}.**", "",
        f"Evaluation seeds {seeds[0]}-{seeds[-1]} ({len(seeds)} per case), "
        f"{len(config['topology_order'])} topologies x {len(config['workload_order'])} "
        f"workloads, assumed route-swap outage {config['switch_outage_s']} s. "
        "Brackets are 95% bootstrap intervals over seeds: they describe variation between "
        "simulation seeds, not agreement with a real network.", "",
        "## Overall (mean over all cases)", "",
        "| Policy | Loss (%) | Route changes | Flaps | Flow-mods |", "|---|---:|---:|---:|---:|",
    ]
    for key, row in study["overall"].items():
        lines.append(f"| {VARIANT_LABELS[key]} | {_ci(row['loss_pct'])} | "
                     f"{_ci(row['route_changes'])} | {_ci(row['flaps'])} | "
                     f"{_ci(row['flow_mods'], '{:.0f}')} |")
    lines += ["", "## By topology (mean loss % / mean route changes)", "",
              "| Topology | " + " | ".join(VARIANT_LABELS[k] for k in study["overall"]) + " |",
              "|---|" + "---:|" * len(study["overall"])]
    for topology in config["topology_order"]:
        row = study["by_topology"][topology]
        lines.append(f"| {topology} | " + " | ".join(
            f"{row[k]['loss_pct']['mean']:.2f} / {row[k]['route_changes']['mean']:.1f}"
            for k in study["overall"]) + " |")
    lines += ["", "## Paired differences over the whole suite", "",
              "| Comparison | Mean difference [95% interval] |", "|---|---:|"]
    for name, stat in study["paired_overall"].items():
        lines.append(f"| {name} | {_ci(stat)} |")

    lines += ["", "## Cases where AdaptiveFlow loses more than a baseline", "",
              "Interval entirely above zero.", "",
              "| Case | Baseline | Extra loss (percentage points) |", "|---|---|---:|"]
    negative = 0
    for case in study["paired_by_case"]:
        for reference in ("conventional", "reactive"):
            stat = case[f"adaptiveflow - {reference} [loss_pct]"]
            if stat["ci95"][0] > 0:
                negative += 1
                lines.append(f"| {case['topology']} / {case['workload']} | "
                             f"{VARIANT_LABELS[reference]} | {_ci(stat)} |")
    if not negative:
        lines.append("| none | | |")

    ablation = study["ablation"]
    lines += ["", "## Ablation: 2x2 factorial (forecasting x stability rules)", "",
              "An effect is 'with minus without'; negative loss means the component helps.", "",
              "| Metric | F on, S on | F off, S on | F on, S off | F off, S off | "
              "Forecasting effect | Stability effect | Interaction |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for metric, block in ablation["factorial"].items():
        cells = block["cells"]
        lines.append(
            f"| {metric} | {cells['forecast=1,stability=1']:.2f} | "
            f"{cells['forecast=0,stability=1']:.2f} | {cells['forecast=1,stability=0']:.2f} | "
            f"{cells['forecast=0,stability=0']:.2f} | {_ci(block['forecasting_effect'])} | "
            f"{_ci(block['stability_effect'])} | {_ci(block['interaction'])} |")
    lines += ["", "## Ablation: one component removed, difference from full AdaptiveFlow", "",
              "| Variant | Δ loss (pp) | Δ route changes | Δ flaps |", "|---|---:|---:|---:|"]
    for key, block in ablation["versus_full"].items():
        lines.append(f"| {VARIANT_LABELS[key]} | {_ci(block['loss_pct'])} | "
                     f"{_ci(block['route_changes'])} | {_ci(block['flaps'])} |")

    lines += ["", "## Parameter sensitivity (mean over all cases)", "",
              "| Parameter | Value | Loss (%) | Route changes | Flaps |", "|---|---:|---:|---:|---:|"]
    for parameter, points in study["sensitivity"].items():
        for point in points:
            lines.append(f"| `{parameter}` | {point['value']} | {point['loss_pct']['mean']:.2f} | "
                         f"{point['route_changes']['mean']:.2f} | {point['flaps']['mean']:.2f} |")
    for key, title in (("switch_outage_s", "Assumed route-swap outage (s)"),
                       ("measurement_noise", "Telemetry noise (relative s.d.)")):
        policies = list(study["robustness"][key][0]["variants"])
        lines += ["", f"## Robustness: {title}", "", "Cells: loss % / route changes.", "",
                  "| Value | " + " | ".join(VARIANT_LABELS[p] for p in policies) + " |",
                  "|---:|" + "---:|" * len(policies)]
        for point in study["robustness"][key]:
            lines.append(f"| {point['value']} | " + " | ".join(
                f"{point['variants'][p]['loss_pct']['mean']:.2f} / "
                f"{point['variants'][p]['route_changes']['mean']:.1f}" for p in policies) + " |")
    return "\n".join(lines) + "\n"
