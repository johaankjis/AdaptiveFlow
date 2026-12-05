"""Offline evaluation harness (design section 6).

Produces two strictly separated kinds of evidence:

* ``synthetic``  - formula-generated demand scenarios (always available);
* ``recorded``   - demand traces extracted from recorded trial artifacts,
  replayed through the fluid model (only when run directories are given).

Neither is a live measurement of AdaptiveFlow.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Mapping, Sequence

from mapleleaf.topology import Topology

from .network import FluidNetwork
from .policies import (
    AdaptiveFlowParams,
    AdaptiveFlowPolicy,
    ConventionalPolicy,
    ReactiveBaselinePolicy,
)
from .predictor import HoltPredictor, LastValuePredictor
from .recorded import RecordedTrace, validate_fluid_model
from .scenarios import Scenario, build_scenarios, threshold_noise
from .simulator import simulate, summarize

__all__ = [
    "POLICY_LABELS",
    "evaluate_recorded",
    "evaluate_synthetic",
    "policy_factories",
    "render_report",
]

POLICY_LABELS = {
    "conventional": "Conventional",
    "reactive": "Reactive",
    "adaptiveflow": "AdaptiveFlow",
    "adaptiveflow-no-forecast": "AdaptiveFlow, no forecast (ablation)",
}

REPORT_METRICS = (
    ("loss_pct", "Loss (%)", "{:.2f}"),
    ("overload_time_s", "Overload time (s)", "{:.1f}"),
    ("route_changes", "Route changes", "{:d}"),
    ("flaps", "Flaps", "{:d}"),
    ("flow_mods", "Flow-mods", "{:d}"),
    ("time_off_default_s", "Time off default (s)", "{:.1f}"),
)


def policy_factories(
    network: FluidNetwork, topology: Topology, params: AdaptiveFlowParams | None = None
) -> dict[str, Callable[[], Any]]:
    return {
        "conventional": lambda: ConventionalPolicy(network),
        "reactive": lambda: ReactiveBaselinePolicy(network, topology),
        "adaptiveflow": lambda: AdaptiveFlowPolicy(network, params, HoltPredictor()),
        "adaptiveflow-no-forecast": lambda: AdaptiveFlowPolicy(
            network, params, LastValuePredictor()
        ),
    }


def _run(scenario: Scenario, *, params: AdaptiveFlowParams | None = None,
         switch_outage_s: float = 0.1, measurement_noise: float = 0.0,
         seed: int = 0) -> dict[str, dict[str, Any]]:
    network = FluidNetwork(scenario.topology)
    rows = {}
    for key, factory in policy_factories(network, scenario.topology, params).items():
        result = simulate(
            network, factory(), scenario.demand_bps, dt_s=scenario.dt_s,
            background_bps=scenario.background_bps, switch_outage_s=switch_outage_s,
            measurement_noise=measurement_noise, seed=seed,
        )
        row = summarize(result, network, phases=scenario.phases)
        row["change_times_s"] = [c["time_s"] for c in result.changes]
        rows[key] = row
    return rows


def _spread(values: Sequence[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "mean": sum(ordered) / len(ordered),
        "min": ordered[0],
        "median": ordered[len(ordered) // 2],
        "max": ordered[-1],
    }


def _seeded(seeds: Sequence[int], *, measurement_noise: float,
            params: AdaptiveFlowParams | None = None) -> dict[str, dict[str, Any]]:
    per_policy: dict[str, dict[str, list[float]]] = {}
    for seed in seeds:
        rows = _run(threshold_noise(seed=seed), params=params,
                    measurement_noise=measurement_noise, seed=seed)
        for key, row in rows.items():
            bucket = per_policy.setdefault(key, {"loss_pct": [], "route_changes": [], "flaps": []})
            for metric in bucket:
                bucket[metric].append(float(row[metric]))
    return {
        key: {metric: _spread(values) for metric, values in bucket.items()}
        for key, bucket in per_policy.items()
    }


SENSITIVITY = (
    ("return_hold_s", (0.0, 3.0, 15.0, 30.0)),
    ("leave_hold_s", (0.0, 0.5, 2.0)),
    ("gain_margin", (0.0, 0.1, 0.3)),
    ("min_dwell_s", (0.0, 2.0, 5.0)),
    ("horizon", (1, 4, 8)),
    ("loss_tolerance", (0.02, 0.10, 0.25)),
)


def evaluate_synthetic(seeds: Sequence[int] = tuple(range(20))) -> dict[str, Any]:
    """All synthetic evidence: scenarios, seeded robustness, sensitivity."""
    scenarios = build_scenarios()
    deterministic = [s for s in scenarios if not s.stochastic]
    out: dict[str, Any] = {
        "kind": "synthetic",
        "scenarios": [
            {"name": s.name, "description": s.description, "policies": _run(s)}
            for s in deterministic
        ],
        "seeded": {
            "scenario": threshold_noise().description,
            "seeds": list(seeds),
            "exact_telemetry": _seeded(seeds, measurement_noise=0.0),
            "noisy_telemetry_5pct": _seeded(seeds, measurement_noise=0.05),
        },
    }
    by_name = {s.name: s for s in deterministic}
    probes = [by_name[n] for n in ("sustained-overload", "short-bursts", "constrained-alternate")]
    sensitivity = []
    for field, values in SENSITIVITY:
        for value in values:
            params = dataclasses.replace(AdaptiveFlowParams(), **{field: value})
            entry: dict[str, Any] = {"parameter": field, "value": value, "scenarios": {}}
            for scenario in probes:
                row = _run(scenario, params=params)["adaptiveflow"]
                entry["scenarios"][scenario.name] = {
                    k: row[k] for k in ("loss_pct", "route_changes", "flaps")
                }
            noisy = _seeded(seeds, measurement_noise=0.05, params=params)["adaptiveflow"]
            entry["scenarios"]["threshold-noise (5% telemetry noise, mean over seeds)"] = {
                "loss_pct": noisy["loss_pct"]["mean"],
                "route_changes": noisy["route_changes"]["mean"],
                "flaps": noisy["flaps"]["mean"],
            }
            sensitivity.append(entry)
    out["sensitivity"] = sensitivity
    outage = []
    for value in (0.0, 0.1, 0.5):
        rows = _run(by_name["experiment-workload"], switch_outage_s=value)
        outage.append({
            "switch_outage_s": value,
            "loss_pct": {key: row["loss_pct"] for key, row in rows.items()},
        })
    out["switch_outage_sensitivity"] = outage
    return out


def evaluate_recorded(traces: Sequence[RecordedTrace], network: FluidNetwork,
                      topology: Topology) -> dict[str, Any]:
    """Model validation and trace-driven counterfactuals for recorded trials."""
    entries = []
    for trace in traces:
        rows = {}
        for key, factory in policy_factories(network, topology).items():
            result = simulate(network, factory(), trace.demand_bps, dt_s=trace.dt_s)
            row = summarize(result, network, phases=trace.phases)
            row["change_times_s"] = [c["time_s"] for c in result.changes]
            rows[key] = row
        entries.append({
            "run_id": trace.run_id,
            "recorded_policy_id": trace.policy_id,
            "execution_mode": trace.execution_mode,
            "source_interval_s": trace.source_interval_s,
            "peak_demand_mbit": max(trace.demand_bps, default=0.0) / 1e6,
            "model_validation": validate_fluid_model(trace, network, topology),
            "policies": rows,
        })
    return {"kind": "recorded", "trials": entries}


# -- report -------------------------------------------------------------------


def _cell(value: Any, fmt: str) -> str:
    if value is None:
        return "n/a"
    return fmt.format(int(value)) if "d" in fmt else fmt.format(float(value))


def _policy_table(rows: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = ["| Policy | " + " | ".join(label for _k, label, _f in REPORT_METRICS) + " |",
             "|---|" + "---:|" * len(REPORT_METRICS)]
    for key, label in POLICY_LABELS.items():
        if key in rows:
            lines.append(
                f"| {label} | "
                + " | ".join(_cell(rows[key][k], fmt) for k, _l, fmt in REPORT_METRICS)
                + " |"
            )
    return lines


def render_report(synthetic: Mapping[str, Any], recorded: Mapping[str, Any] | None) -> str:
    lines = [
        "# AdaptiveFlow offline evaluation",
        "",
        "Every number below comes from the offline fluid model. None of it is a "
        "live measurement of AdaptiveFlow.",
        "",
        "## Part A - SYNTHETIC scenarios",
        "",
        "Demand is generated from formulas (and a seed where stated).",
        "",
    ]
    for scenario in synthetic["scenarios"]:
        lines += [f"### {scenario['name']}", "", scenario["description"], ""]
        lines += _policy_table(scenario["policies"]) + [""]
    seeded = synthetic["seeded"]
    lines += [f"### threshold-noise, {len(seeded['seeds'])} seeds", "", seeded["scenario"], ""]
    for label, block in (("Exact telemetry", seeded["exact_telemetry"]),
                         ("5% telemetry noise", seeded["noisy_telemetry_5pct"])):
        lines += [f"**{label}** (mean [min-max] over seeds)", "",
                  "| Policy | Loss (%) | Route changes | Flaps |", "|---|---:|---:|---:|"]
        for key, name in POLICY_LABELS.items():
            cells = [
                "{:.2f} [{:.2f}-{:.2f}]".format(block[key][m]["mean"], block[key][m]["min"],
                                                block[key][m]["max"])
                for m in ("loss_pct", "route_changes", "flaps")
            ]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        lines.append("")
    lines += ["### AdaptiveFlow parameter sensitivity (one parameter at a time)", "",
              "Cells: loss % / route changes / flaps.", ""]
    names = list(synthetic["sensitivity"][0]["scenarios"])
    lines += ["| Parameter | Value | " + " | ".join(names) + " |",
              "|---|---:|" + "---:|" * len(names)]
    for entry in synthetic["sensitivity"]:
        cells = [
            "{:.2f} / {:.1f} / {:.1f}".format(v["loss_pct"], v["route_changes"], v["flaps"])
            for v in entry["scenarios"].values()
        ]
        lines.append(f"| `{entry['parameter']}` | {entry['value']} | " + " | ".join(cells) + " |")
    lines += ["", "### Assumed route-swap outage (experiment-workload, loss %)", "",
              "| Outage (s) | " + " | ".join(POLICY_LABELS.values()) + " |",
              "|---:|" + "---:|" * len(POLICY_LABELS)]
    for entry in synthetic["switch_outage_sensitivity"]:
        lines.append(
            f"| {entry['switch_outage_s']} | "
            + " | ".join("{:.2f}".format(entry["loss_pct"][k]) for k in POLICY_LABELS) + " |"
        )
    lines += ["", "## Part B - RECORDED trials (trace-driven counterfactual)", ""]
    if not recorded or not recorded["trials"]:
        lines += ["No recorded run directories were supplied; this part is empty.", ""]
        return "\n".join(lines)
    lines += [
        "Demand is the offered load measured on the source access link of each "
        "recorded trial. The policy rows are what the fluid model predicts each "
        "policy would have done with that demand; only the 'recorded' columns of "
        "the validation table are measurements.",
        "",
        "### Fluid-model validation against the record",
        "",
        "| Run | Recorded policy | Mode | Route changes recorded | simulated | "
        "Mean change-time offset (s) | Bottleneck utilization MAE |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for trial in recorded["trials"]:
        v = trial["model_validation"]
        lines.append(
            f"| {trial['run_id']} | {trial['recorded_policy_id']} | {trial['execution_mode']} | "
            f"{v['recorded_route_changes']} | {v['simulated_route_changes']} | "
            f"{_cell(v['mean_change_time_offset_s'], '{:.2f}')} | "
            f"{_cell(v['bottleneck_utilization_mae'], '{:.3f}')} |"
        )
    lines.append("")
    for trial in recorded["trials"]:
        lines += [f"### Demand of {trial['run_id']} "
                  f"(peak {trial['peak_demand_mbit']:.2f} Mbit/s, "
                  f"sampled every {trial['source_interval_s']:.2f} s)", ""]
        lines += _policy_table(trial["policies"]) + [""]
    return "\n".join(lines)
