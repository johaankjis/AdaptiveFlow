"""M4C confirmation study: original AdaptiveFlow versus the r1 revision.

Everything here is SIMULATED on SYNTHETIC demand.

Seeds 2000-2029 were never run before this study (M4B used 0-9 for
development and 1000-1029 for evaluation).  The decision rule below was
written into this module before the study was run and is applied
mechanically by :func:`apply_r1_rule`.
"""

from __future__ import annotations

import json
import math
from enum import StrEnum
from typing import Any, Iterable, Mapping, Sequence

from .study import paired_differences, run_variants, summarize_variant
from .suite import TOPOLOGIES

__all__ = [
    "CONFIRMATION_SEEDS",
    "M4C_VARIANTS",
    "PRIMARY_OUTAGE_S",
    "R1_RULE",
    "SENSITIVITY_OUTAGE_S",
    "apply_r1_rule",
    "run_confirmation",
]

CONFIRMATION_SEEDS = tuple(range(2000, 2030))
M4C_VARIANTS = ("conventional", "reactive", "adaptiveflow", "adaptiveflow-no-forecast",
                "adaptiveflow-r1", "adaptiveflow-r1-no-forecast")
#: The recorded reactive trials bound the swap outage to well under 10 ms
#: (validation.outage_bound), so the primary analysis assumes none; the M4B
#: value 0.1 s is kept as a sensitivity case.
PRIMARY_OUTAGE_S = 0.0
SENSITIVITY_OUTAGE_S = 0.1

#: Pre-declared rule for replacing the frozen AdaptiveFlow with r1.
R1_RULE = {
    "statement": (
        "Adopt r1 only if, at the primary outage and in BOTH the fluid and the queue "
        "model, (a) the upper 95% bound of the paired loss difference r1 - original is "
        "at most +0.10 percentage points, (b) the upper 95% bound of the paired "
        "route-change difference is at most 0, and (c) no topology has a paired loss "
        "difference whose lower 95% bound exceeds +0.25 percentage points."
    ),
    "max_loss_increase_pp": 0.10,
    "max_route_change_increase": 0.0,
    "max_topology_loss_increase_pp": 0.25,
}


def run_confirmation(*, seeds: Sequence[int] = CONFIRMATION_SEEDS, jobs: int = 1) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "simulated-synthetic",
        "label": "SIMULATED on SYNTHETIC demand (offline fluid and queue models); not measurements",
        "seeds": list(seeds),
        "primary_outage_s": PRIMARY_OUTAGE_S,
        "sensitivity_outage_s": SENSITIVITY_OUTAGE_S,
        "r1_rule": R1_RULE,
        "runs": {},
    }
    for model in ("fluid", "queue"):
        for outage in (PRIMARY_OUTAGE_S, SENSITIVITY_OUTAGE_S):
            rows = run_variants(M4C_VARIANTS, seeds, switch_outage_s=outage, jobs=jobs,
                                model=model)
            block: dict[str, Any] = {
                "overall": {k: summarize_variant(rows, k) for k in M4C_VARIANTS},
                "by_topology": {
                    t: {k: summarize_variant(rows, k, lambda r, t=t: r["topology"] == t)
                        for k in M4C_VARIANTS}
                    for t in TOPOLOGIES
                },
                "versus_reactive_queue_metrics": {
                    v: {metric: paired_differences(rows, v, "reactive", metric)
                        for metric in ("mean_queue_delay_ms", "p95_queue_delay_ms",
                                       "reorder_exposed_pct")}
                    for v in ("conventional", "adaptiveflow", "adaptiveflow-r1")
                } if model == "queue" else {},
                "r1_minus_original": {
                    metric: paired_differences(rows, "adaptiveflow-r1", "adaptiveflow", metric)
                    for metric in ("loss_pct", "route_changes", "flaps")
                },
                "r1_minus_original_by_topology": {
                    t: {metric: paired_differences(rows, "adaptiveflow-r1", "adaptiveflow",
                                                   metric, lambda r, t=t: r["topology"] == t)
                        for metric in ("loss_pct", "route_changes")}
                    for t in TOPOLOGIES
                },
                "forecast_effect": {
                    variant: {metric: paired_differences(rows, variant, f"{variant}-no-forecast"
                                                         if variant != "adaptiveflow"
                                                         else "adaptiveflow-no-forecast", metric)
                              for metric in ("loss_pct", "route_changes")}
                    for variant in ("adaptiveflow", "adaptiveflow-r1")
                },
                "versus_baselines": {
                    f"{v} - {b}": {metric: paired_differences(rows, v, b, metric)
                                   for metric in ("loss_pct", "route_changes")}
                    for v in ("adaptiveflow", "adaptiveflow-r1")
                    for b in ("conventional", "reactive")
                },
            }
            out["runs"][f"{model}@{outage}"] = block
    out["r1_decision"] = apply_r1_rule(out)
    return out


def apply_r1_rule(study: Mapping[str, Any]) -> dict[str, Any]:
    checks = []
    for model in ("fluid", "queue"):
        block = study["runs"][f"{model}@{PRIMARY_OUTAGE_S}"]
        loss = block["r1_minus_original"]["loss_pct"]["ci95"][1]
        changes = block["r1_minus_original"]["route_changes"]["ci95"][1]
        worst_topology = max(
            (v["loss_pct"]["ci95"][0], t)
            for t, v in block["r1_minus_original_by_topology"].items()
        )
        checks.append({
            "model": model,
            "a_loss_upper_pp": loss,
            "a_pass": loss <= R1_RULE["max_loss_increase_pp"],
            "b_route_change_upper": changes,
            "b_pass": changes <= R1_RULE["max_route_change_increase"],
            "c_worst_topology": worst_topology[1],
            "c_worst_topology_loss_lower_pp": worst_topology[0],
            "c_pass": worst_topology[0] <= R1_RULE["max_topology_loss_increase_pp"],
        })
    adopt = all(c["a_pass"] and c["b_pass"] and c["c_pass"] for c in checks)
    return {"adopt_r1": adopt, "checks": checks}


# ---------------------------------------------------------------------------
# Frozen live protocol and its pre-registered model predictions
# ---------------------------------------------------------------------------

from pathlib import Path as _Path  # noqa: E402

_REPO = _Path(__file__).resolve().parents[1]

#: Machine-readable core of docs/m4c-experimental-protocol.md.
PROTOCOL: dict[str, Any] = {
    "protocol_id": "mapleleaf-m4c-protocol-v1",
    "topologies": {
        "diamond-v1": "scenarios/diamond-v1.json",
        "diamond-balanced-v1": "protocol/m4c/diamond-balanced-v1.json",
    },
    "arms": ["conventional", "reactive", "adaptiveflow-r1", "adaptiveflow-r1-no-forecast"],
    "workload": "mapleleaf.workload.generate_workload(seed, bottleneck_bps=10_000_000)",
    "block_seeds": list(range(3001, 3021)),
    "minimum_blocks": 10,
    "maximum_blocks": 20,
    "pilot_blocks": 3,
    "control_interval_s": 0.5,
}


def arm_order(block_seed: int) -> list[str]:
    """Randomised arm order for one block (deterministic from the block seed)."""
    import random as _random

    arms = list(PROTOCOL["arms"])
    _random.Random(f"m4c-block-order:{block_seed}").shuffle(arms)
    return arms


def _registered_sum(values: Iterable[float]) -> float:
    """Accumulate left to right as in the Python 3.11 registration run."""
    total = 0
    for value in values:
        total += value
    return total


class PredictionAgreement(StrEnum):
    EXACT = "exact"
    ROUNDOFF_EQUIVALENT = "roundoff-equivalent"
    SUBSTANTIVE_MISMATCH = "substantive-mismatch"


def _within_roundoff(frozen: Any, generated: Any) -> bool:
    if type(frozen) is not type(generated):
        return False
    if isinstance(frozen, dict):
        return frozen.keys() == generated.keys() and all(
            _within_roundoff(value, generated[key]) for key, value in frozen.items()
        )
    if isinstance(frozen, list):
        return len(frozen) == len(generated) and all(
            _within_roundoff(a, b) for a, b in zip(frozen, generated)
        )
    if isinstance(frozen, float):
        return math.isclose(frozen, generated, rel_tol=1e-12, abs_tol=1e-12)
    return frozen == generated


def compare_predictions(frozen: Any, generated: Any) -> PredictionAgreement:
    """Check the exact JSON gate, then classify failures for diagnosis."""
    if json.dumps(frozen, sort_keys=True) == json.dumps(generated, sort_keys=True):
        return PredictionAgreement.EXACT
    if _within_roundoff(frozen, generated):
        return PredictionAgreement.ROUNDOFF_EQUIVALENT
    return PredictionAgreement.SUBSTANTIVE_MISMATCH


def pre_registered_predictions(*, blocks: Sequence[int] | None = None) -> dict[str, Any]:
    """Queue-model predictions (no swap outage) for every protocol cell.

    These are written to ``protocol/m4c/predictions.json`` before any live
    trial and are compared with the live results afterwards; they are never
    revised after live data exist.
    """
    from mapleleaf.topology import load_topology
    from mapleleaf.workload import generate_workload

    from .network import FluidNetwork
    from .queueing import FRAME_FACTOR, QueueingNetwork
    from .simulator import simulate, summarize
    from .study import POLICIES, ABLATIONS

    factories = {**POLICIES, **ABLATIONS}
    blocks = list(blocks if blocks is not None else PROTOCOL["block_seeds"])
    dt = PROTOCOL["control_interval_s"]
    cells: dict[str, Any] = {}
    for topology_name, relative in PROTOCOL["topologies"].items():
        topology = load_topology(_REPO / relative)
        for model in ("queue", "fluid"):
            network = QueueingNetwork(topology) if model == "queue" else FluidNetwork(topology)
            for arm in PROTOCOL["arms"]:
                per_block = []
                for seed in blocks:
                    workload = generate_workload(seed, bottleneck_bps=10_000_000)
                    steps = int(round(workload["trial_duration_s"] / dt))
                    demand = [0.0] * steps
                    phases = []
                    for phase in workload["phases"]:
                        for k in range(int(round(phase["start_s"] / dt)),
                                       int(round(phase["end_s"] / dt))):
                            demand[k] = phase["total_offered_rate_bps"] * FRAME_FACTOR
                        phases.append((phase["phase_id"], phase["start_s"], phase["end_s"]))
                    result = simulate(network, factories[arm](network, topology), demand,
                                      dt_s=dt, switch_outage_s=0.0)
                    summary = summarize(result, network, phases=phases, sum_rates=_registered_sum)
                    entry = {
                        "block_seed": seed,
                        "congested_loss_pct": summary["loss_pct_congested"],
                        "uncongested_loss_pct": summary["loss_pct_uncongested"],
                        "route_changes": summary["route_changes"],
                    }
                    if model == "queue":
                        entry.update({k: summary[k] for k in ("p95_queue_delay_ms",
                                                              "reorder_exposed_pct")})
                    per_block.append(entry)
                keys = [k for k in per_block[0] if k != "block_seed"]
                cells[f"{topology_name}|{arm}|{model}"] = {
                    "topology": topology_name, "arm": arm, "model": model,
                    "mean": {k: _registered_sum(b[k] for b in per_block) / len(per_block)
                             for k in keys},
                    "per_block": per_block,
                }
    return {
        "kind": "pre-registered-model-predictions",
        "protocol_id": PROTOCOL["protocol_id"],
        "assumptions": "queue model (1000-packet buffers, 1066-byte frames), no swap "
                       "outage, planned demand x frame factor; fluid model for reference",
        "cells": cells,
    }
