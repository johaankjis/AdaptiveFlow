"""M4B study: balanced-suite comparison, ablation, sensitivity, robustness.

Reproducibility rules (docs/m4b-model-validation.md, section 2):

* every run is a pure function of (topology, workload, seed, variant,
  swap outage, telemetry noise); there is no wall-clock or global state;
* ``DEVELOPMENT_SEEDS`` were looked at while the method was being designed
  and revised; ``EVALUATION_SEEDS`` are held out and are the only seeds
  behind reported numbers;
* the four compared policies use the parameters frozen in M4A.  Anything
  changed after seeing suite results is a separately named post-hoc variant.

All output of this module is SIMULATED on SYNTHETIC demand.
"""

from __future__ import annotations

import dataclasses
import random
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Callable, Mapping, Sequence

from .network import FluidNetwork
from .policies import (
    AdaptiveFlowParams,
    AdaptiveFlowPolicy,
    ConventionalPolicy,
    ReactiveBaselinePolicy,
)
from .predictor import HoltPredictor, LastValuePredictor
from .simulator import simulate, summarize
from .suite import TOPOLOGIES, WORKLOADS, Case, build_case, case_ids

__all__ = [
    "ABLATIONS",
    "DEVELOPMENT_SEEDS",
    "EVALUATION_SEEDS",
    "METRICS",
    "POLICIES",
    "VARIANT_LABELS",
    "bootstrap_ci",
    "factorial_effects",
    "paired_differences",
    "run_study",
    "run_variants",
]

DEVELOPMENT_SEEDS = tuple(range(0, 10))
EVALUATION_SEEDS = tuple(range(1000, 1030))
SWAP_OUTAGE_S = 0.1
METRICS = ("loss_pct", "route_changes", "flaps", "flow_mods", "overload_time_s",
           "time_off_default_s")
#: Extra metrics the queue model provides (M4C).
QUEUE_METRICS = ("mean_queue_delay_ms", "p95_queue_delay_ms", "reorder_exposed_pct")

_NO_STABILITY = dict(leave_hold_s=0.0, return_hold_s=0.0, min_dwell_s=0.0, gain_margin=0.0,
                     switch_budget=10 ** 9)


def _adaptive(predictor: Callable[[], Any], **overrides: Any):
    def factory(network: FluidNetwork, topology: Any) -> AdaptiveFlowPolicy:
        return AdaptiveFlowPolicy(network, AdaptiveFlowParams(**overrides), predictor())
    return factory


#: The four policies of the comparison, with M4A's frozen parameters.
POLICIES: dict[str, Callable] = {
    "conventional": lambda network, topology: ConventionalPolicy(network),
    "reactive": lambda network, topology: ReactiveBaselinePolicy(network, topology),
    "adaptiveflow": _adaptive(HoltPredictor),
    "adaptiveflow-no-forecast": _adaptive(LastValuePredictor),
}

#: Ablations of AdaptiveFlow.  The first four form the 2x2 factorial
#: {forecasting} x {stability rules}.
ABLATIONS: dict[str, Callable] = {
    "adaptiveflow": POLICIES["adaptiveflow"],
    "adaptiveflow-no-forecast": POLICIES["adaptiveflow-no-forecast"],
    "no-stability": _adaptive(HoltPredictor, **_NO_STABILITY),
    "no-forecast-no-stability": _adaptive(LastValuePredictor, **_NO_STABILITY),
    "no-return-hold": _adaptive(HoltPredictor, return_hold_s=0.0),
    "no-dwell-no-budget": _adaptive(HoltPredictor, min_dwell_s=0.0, switch_budget=10 ** 9),
    "no-gain-margin": _adaptive(HoltPredictor, gain_margin=0.0),
    "no-counterfactual-return": _adaptive(HoltPredictor, counterfactual_return=False),
    "no-loss-evidence": _adaptive(HoltPredictor, use_loss_evidence=False),
    # Post-hoc revision, NOT part of the frozen comparison.
    "adaptiveflow-r1": _adaptive(HoltPredictor, fresh_loss_evidence=True),
    "adaptiveflow-r1-no-forecast": _adaptive(LastValuePredictor, fresh_loss_evidence=True),
}

VARIANT_LABELS = {
    "conventional": "Conventional",
    "reactive": "Reactive",
    "adaptiveflow": "AdaptiveFlow",
    "adaptiveflow-no-forecast": "AdaptiveFlow, no forecast",
    "no-stability": "No stability rules",
    "no-forecast-no-stability": "No forecast, no stability rules",
    "no-return-hold": "No return hold",
    "no-dwell-no-budget": "No dwell, no budget",
    "no-gain-margin": "No gain margin",
    "no-counterfactual-return": "No counterfactual return",
    "no-loss-evidence": "No loss evidence",
    "adaptiveflow-r1": "AdaptiveFlow r1 (post-hoc)",
    "adaptiveflow-r1-no-forecast": "AdaptiveFlow r1, no forecast",
    "oracle-static": "Best static route (hindsight)",
    "oracle-dynamic": "Per-interval best route (clairvoyant)",
}


class _FixedRoute:
    name = "fixed"

    def __init__(self, route: tuple[str, ...]) -> None:
        self.current_route = route

    def decide(self, observation: Any) -> tuple[str, ...]:
        return self.current_route


def _oracles(case: Case, network: FluidNetwork) -> dict[str, dict[str, float]]:
    """Reference bounds no deployable policy has: hindsight and clairvoyance."""
    offered = sum(case.demand_bps)
    per_route = []
    for route in network.routes:
        delivered = [
            network.propagate(route, demand,
                              case.background_bps[k] if case.background_bps else None)[1]
            for k, demand in enumerate(case.demand_bps)
        ]
        per_route.append(delivered)

    def loss(delivered: float) -> float:
        return 100.0 * (1.0 - delivered / offered) if offered > 0 else 0.0

    empty = {metric: 0.0 for metric in METRICS}
    static = dict(empty, loss_pct=loss(max(sum(d) for d in per_route)))
    dynamic = dict(empty, loss_pct=loss(sum(max(step) for step in zip(*per_route))))
    return {"oracle-static": static, "oracle-dynamic": dynamic}


def _run_case(job: tuple) -> list[dict[str, Any]]:
    """All requested variants on one (topology, workload, seed)."""
    topology_name, workload_name, seed, variant_keys, overrides, outage, noise, oracles = job[:8]
    model = job[8] if len(job) > 8 else "fluid"
    case = build_case(topology_name, workload_name, seed)
    if model == "queue":
        from .queueing import QueueingNetwork
        network = QueueingNetwork(case.topology)
    else:
        network = FluidNetwork(case.topology)
    rows = []
    results: dict[str, Mapping[str, Any]] = {}
    for key in variant_keys:
        if overrides is not None and key == "adaptiveflow":
            policy = AdaptiveFlowPolicy(network, AdaptiveFlowParams(**overrides), HoltPredictor())
        else:
            policy = {**POLICIES, **ABLATIONS}[key](network, case.topology)
        result = simulate(network, policy, case.demand_bps, dt_s=case.dt_s,
                          background_bps=case.background_bps, switch_outage_s=outage,
                          measurement_noise=noise, seed=seed)
        results[key] = summarize(result, network)
    if oracles:
        results.update(_oracles(case, network))
    for key, summary in results.items():
        row = {"topology": topology_name, "workload": workload_name, "seed": seed, "variant": key}
        if model != "fluid":
            row["model"] = model
        row.update({metric: float(summary[metric] or 0.0) for metric in METRICS})
        for metric in QUEUE_METRICS:
            if metric in summary:
                row[metric] = float(summary[metric])
        rows.append(row)
    return rows


def run_variants(
    variant_keys: Sequence[str],
    seeds: Sequence[int],
    *,
    overrides: Mapping[str, Any] | None = None,
    switch_outage_s: float = SWAP_OUTAGE_S,
    measurement_noise: float = 0.0,
    oracles: bool = False,
    jobs: int = 1,
    model: str = "fluid",
) -> list[dict[str, Any]]:
    """Run variants over the whole suite; rows are in a deterministic order.

    ``model`` is ``"fluid"`` (M4A/M4B) or ``"queue"`` (M4C).  The hindsight
    and clairvoyant bounds are computed with the fluid model only.
    """
    if model not in ("fluid", "queue"):
        raise ValueError(f"unknown model {model!r}")
    if oracles and model != "fluid":
        raise ValueError("the oracle bounds are defined for the fluid model only")
    work = [
        (t, w, seed, tuple(variant_keys), dict(overrides) if overrides else None,
         switch_outage_s, measurement_noise, oracles)
        + ((model,) if model != "fluid" else ())
        for (t, w) in case_ids() for seed in seeds
    ]
    if jobs > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            chunks = list(pool.map(_run_case, work, chunksize=8))
    else:
        chunks = [_run_case(job) for job in work]
    return [row for chunk in chunks for row in chunk]


# -- statistics ---------------------------------------------------------------


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else float("nan")


def bootstrap_ci(values: Sequence[float], *, resamples: int = 2000, seed: int = 20261130,
                 level: float = 0.95) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean of ``values``.

    The interval describes variation across simulation seeds.  It says
    nothing about how well the model matches a real network.
    """
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    n = len(values)
    means = sorted(_mean([values[rng.randrange(n)] for _ in range(n)]) for _ in range(resamples))
    low = int((1.0 - level) / 2.0 * resamples)
    return (means[low], means[resamples - 1 - low])


def _per_seed_mean(rows: Sequence[Mapping[str, Any]], variant: str, metric: str,
                   where: Callable[[Mapping[str, Any]], bool] | None = None) -> dict[int, float]:
    """Mean of ``metric`` over suite cases, one value per seed."""
    buckets: dict[int, list[float]] = {}
    for row in rows:
        if row["variant"] == variant and (where is None or where(row)):
            buckets.setdefault(row["seed"], []).append(row[metric])
    return {seed: _mean(values) for seed, values in sorted(buckets.items())}


def summarize_variant(rows: Sequence[Mapping[str, Any]], variant: str,
                      where: Callable[[Mapping[str, Any]], bool] | None = None) -> dict[str, Any]:
    out = {}
    present = [m for m in QUEUE_METRICS if any(m in r for r in rows)]
    for metric in (*METRICS, *present):
        per_seed = list(_per_seed_mean(rows, variant, metric, where).values())
        low, high = bootstrap_ci(per_seed)
        out[metric] = {"mean": _mean(per_seed), "ci95": [low, high]}
    return out


def paired_differences(rows: Sequence[Mapping[str, Any]], variant: str, reference: str,
                       metric: str,
                       where: Callable[[Mapping[str, Any]], bool] | None = None) -> dict[str, Any]:
    """Mean of (variant - reference) per seed, with a bootstrap interval."""
    a = _per_seed_mean(rows, variant, metric, where)
    b = _per_seed_mean(rows, reference, metric, where)
    diffs = [a[seed] - b[seed] for seed in a if seed in b]
    low, high = bootstrap_ci(diffs)
    return {"mean": _mean(diffs), "ci95": [low, high], "seeds": len(diffs)}


def factorial_effects(rows: Sequence[Mapping[str, Any]], metric: str) -> dict[str, Any]:
    """2x2 factorial: main effects of forecasting and of the stability rules.

    Cells: F = forecasting on/off, S = stability rules on/off.  An effect is
    "with minus without", so a negative loss effect means the component
    reduces loss.
    """
    cell = {
        (1, 1): _per_seed_mean(rows, "adaptiveflow", metric),
        (0, 1): _per_seed_mean(rows, "adaptiveflow-no-forecast", metric),
        (1, 0): _per_seed_mean(rows, "no-stability", metric),
        (0, 0): _per_seed_mean(rows, "no-forecast-no-stability", metric),
    }
    seeds = sorted(set.intersection(*(set(values) for values in cell.values())))
    forecasting = [
        ((cell[1, 1][s] - cell[0, 1][s]) + (cell[1, 0][s] - cell[0, 0][s])) / 2.0 for s in seeds
    ]
    stability = [
        ((cell[1, 1][s] - cell[1, 0][s]) + (cell[0, 1][s] - cell[0, 0][s])) / 2.0 for s in seeds
    ]
    interaction = [
        (cell[1, 1][s] - cell[0, 1][s]) - (cell[1, 0][s] - cell[0, 0][s]) for s in seeds
    ]

    def stat(values: Sequence[float]) -> dict[str, Any]:
        low, high = bootstrap_ci(values)
        return {"mean": _mean(values), "ci95": [low, high]}

    return {
        "cells": {f"forecast={f},stability={s}": _mean(list(cell[f, s].values()))
                  for (f, s) in cell},
        "forecasting_effect": stat(forecasting),
        "stability_effect": stat(stability),
        "interaction": stat(interaction),
        "seeds": len(seeds),
    }


# -- the whole study ----------------------------------------------------------

SENSITIVITY_GRID: dict[str, tuple] = {
    "high": (0.6, 0.7, 0.8, 0.9, 1.0),
    "gain_margin": (0.0, 0.05, 0.1, 0.2, 0.4),
    "leave_hold_s": (0.0, 0.5, 1.0, 2.0, 4.0),
    "return_hold_s": (0.0, 5.0, 15.0, 30.0, 60.0),
    "min_dwell_s": (0.0, 1.0, 2.0, 5.0, 10.0),
    "loss_tolerance": (0.02, 0.05, 0.1, 0.2, 0.4),
}
OUTAGE_GRID = (0.0, 0.05, 0.1, 0.25, 0.5)
NOISE_GRID = (0.0, 0.02, 0.05, 0.1, 0.2)


def _case_table(rows: Sequence[Mapping[str, Any]], variants: Sequence[str]) -> list[dict[str, Any]]:
    table = []
    for topology, workload in case_ids():
        def here(row: Mapping[str, Any], t: str = topology, w: str = workload) -> bool:
            return row["topology"] == t and row["workload"] == w
        entry: dict[str, Any] = {"topology": topology, "workload": workload, "variants": {}}
        for variant in variants:
            values = {
                metric: [r[metric] for r in rows if r["variant"] == variant and here(r)]
                for metric in ("loss_pct", "route_changes", "flaps")
            }
            entry["variants"][variant] = {
                metric: {
                    "mean": _mean(v),
                    "p05": sorted(v)[int(0.05 * (len(v) - 1))] if v else None,
                    "p95": sorted(v)[int(round(0.95 * (len(v) - 1)))] if v else None,
                }
                for metric, v in values.items()
            }
        table.append(entry)
    return table


def run_study(
    *,
    seeds: Sequence[int] = EVALUATION_SEEDS,
    sweep_seeds: Sequence[int] | None = None,
    jobs: int = 1,
) -> dict[str, Any]:
    """Run every part of the M4B study and return a JSON-serialisable result."""
    sweep_seeds = tuple(sweep_seeds) if sweep_seeds is not None else tuple(seeds)[:10]
    policy_keys = list(POLICIES)
    primary = run_variants(policy_keys, seeds, oracles=True, jobs=jobs)
    ablation_keys = [k for k in ABLATIONS if k not in POLICIES]
    ablation = primary + run_variants(ablation_keys, seeds, jobs=jobs)
    compared = policy_keys + ["oracle-static", "oracle-dynamic"]

    study: dict[str, Any] = {
        "kind": "simulated-synthetic",
        "label": "SIMULATED on SYNTHETIC demand (offline fluid model); not measurements",
        "config": {
            "evaluation_seeds": list(seeds),
            "sweep_seeds": list(sweep_seeds),
            "development_seeds_not_reported": list(DEVELOPMENT_SEEDS),
            "switch_outage_s": SWAP_OUTAGE_S,
            # JSON objects are unordered once sorted; keep the display order.
            "topology_order": list(TOPOLOGIES),
            "workload_order": list(WORKLOADS),
            "topologies": {name: {"bottlenecks_mbit": list(caps), "description": text}
                           for name, (caps, text) in TOPOLOGIES.items()},
            "workloads": {name: (fn.__doc__ or "").strip() for name, fn in WORKLOADS.items()},
            "adaptiveflow_params_frozen_in_m4a": dataclasses.asdict(AdaptiveFlowParams()),
        },
        "overall": {key: summarize_variant(primary, key) for key in compared},
        "by_topology": {
            topology: {
                key: summarize_variant(primary, key, lambda r, t=topology: r["topology"] == t)
                for key in compared
            }
            for topology in TOPOLOGIES
        },
        "cases": _case_table(primary, compared),
    }

    comparisons = {}
    for reference in ("conventional", "reactive", "oracle-static"):
        for variant in ("adaptiveflow", "adaptiveflow-no-forecast"):
            for metric in ("loss_pct", "route_changes"):
                comparisons[f"{variant} - {reference} [{metric}]"] = paired_differences(
                    primary, variant, reference, metric)
    study["paired_overall"] = comparisons
    study["paired_by_case"] = [
        {
            "topology": t, "workload": w,
            **{
                f"adaptiveflow - {reference} [loss_pct]": paired_differences(
                    primary, "adaptiveflow", reference, "loss_pct",
                    lambda r, t=t, w=w: r["topology"] == t and r["workload"] == w)
                for reference in ("conventional", "reactive")
            },
        }
        for (t, w) in case_ids()
    ]

    study["ablation"] = {
        "factorial": {metric: factorial_effects(ablation, metric)
                      for metric in ("loss_pct", "route_changes", "flaps")},
        "variants": {key: summarize_variant(ablation, key) for key in ABLATIONS},
        "versus_full": {
            key: {metric: paired_differences(ablation, key, "adaptiveflow", metric)
                  for metric in ("loss_pct", "route_changes", "flaps")}
            for key in ABLATIONS if key != "adaptiveflow"
        },
        "r1_by_topology": {
            topology: {
                metric: paired_differences(
                    ablation, "adaptiveflow-r1", "adaptiveflow", metric,
                    lambda r, t=topology: r["topology"] == t)
                for metric in ("loss_pct", "route_changes")
            }
            for topology in TOPOLOGIES
        },
    }

    sensitivity = {}
    for field, values in SENSITIVITY_GRID.items():
        points = []
        for value in values:
            rows = run_variants(["adaptiveflow"], sweep_seeds, overrides={field: value}, jobs=jobs)
            summary = summarize_variant(rows, "adaptiveflow")
            points.append({"value": value, **{m: summary[m] for m in
                                              ("loss_pct", "route_changes", "flaps")}})
        sensitivity[field] = points
    study["sensitivity"] = sensitivity

    robustness: dict[str, list] = {"switch_outage_s": [], "measurement_noise": []}
    for value in OUTAGE_GRID:
        rows = run_variants(policy_keys, sweep_seeds, switch_outage_s=value, jobs=jobs)
        robustness["switch_outage_s"].append(
            {"value": value, "variants": {k: summarize_variant(rows, k) for k in policy_keys}})
    for value in NOISE_GRID:
        rows = run_variants(policy_keys, sweep_seeds, measurement_noise=value, jobs=jobs)
        robustness["measurement_noise"].append(
            {"value": value, "variants": {k: summarize_variant(rows, k) for k in policy_keys}})
    study["robustness"] = robustness
    return study
