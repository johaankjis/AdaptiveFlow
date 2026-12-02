"""M4C model validation with an explicit calibration / evaluation split.

Data sets
---------
* CALIBRATION: the conventional trials (``m2b-run-001``, ``m2b-run-002``).
  They contain no route change, so they constrain only the link model.
* EVALUATION: the reactive trials (``m3.2-run-006``, ``m3.2-run-007``).
  The operator-reported loss motivated the zero-outage case, so their
  loss comparison at zero outage is an informed sensitivity check.

The queue model has no fitted parameter: buffer size, frame size and
service rate come from the emulator configuration (``queueing.py``).  The
calibration trials are therefore used to *check* the link model, not to fit
it.  The route-swap outage cannot be identified from the calibration trials
(they have no route change); an upper bound on it is *inferred* from the
evaluation trials and reported as such.

Inputs
------
The recorded per-trial traces are not available in the development
container.  This module reconstructs the offered demand from the workload
plan (seed 42) in frame bits, and compares the simulation with the recorded
summary values the operator reported from the M4B run
(:data:`RECORDED_M4B`).  The definitive version of this comparison replays
each recorded trace (``scripts/run_m4c.py`` on the Ubuntu PC).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .network import FluidNetwork
from .policies import ConventionalPolicy, ReactiveBaselinePolicy
from .queueing import FRAME_FACTOR, QueueingNetwork
from .scenarios import experiment_workload
from .simulator import simulate, summarize

__all__ = [
    "CALIBRATION_RUNS",
    "EVALUATION_RUNS",
    "OUTAGE_GRID_S",
    "RECORDED_M4B",
    "outage_bound",
    "planned_demand_frame_bps",
    "queue_timeseries",
    "validate_against_reported",
]

CALIBRATION_RUNS = ("m2b-run-001", "m2b-run-002")
EVALUATION_RUNS = ("m3.2-run-006", "m3.2-run-007")

#: Values reported by the operator on 2026-11-30 from the M4B recorded-data
#: run (``artifacts/m4b-study-001``).  Interpretation, stated because the
#: report did not say: loss is the congested-phase loss (the quantity the
#: M4B discrepancy table reports); each value describes the policy's trials
#: as a whole (a single trial or the mean of two is not stated).  The
#: "simulated" values are M4B fluid-model replays of the recorded traces.
RECORDED_M4B: dict[str, dict[str, Any]] = {
    "conventional": {
        "set": "calibration",
        "runs": CALIBRATION_RUNS,
        "recorded_congested_loss_pct": 31.70,
        "m4b_fluid_congested_loss_pct": 34.33,
        "recorded_route_changes": 0,
    },
    "reactive": {
        "set": "evaluation",
        "runs": EVALUATION_RUNS,
        "recorded_congested_loss_pct": 0.0,
        "m4b_fluid_congested_loss_pct": 16.51,
        "recorded_route_changes": 15,
        "m4b_fluid_route_changes": 13,
    },
}

OUTAGE_GRID_S = (0.0, 1e-4, 3e-4, 1e-3, 3e-3, 0.01, 0.03, 0.1, 0.3)


def planned_demand_frame_bps(seed: int = 42, dt_s: float = 0.5):
    """Planned offered load of the recorded trials, converted to frame bits."""
    scenario = experiment_workload(dt_s, seed)
    return scenario, tuple(d * FRAME_FACTOR for d in scenario.demand_bps)


def _run(policy_key: str, model: str, outage_s: float, seed: int = 42,
         *, drop_stranded: bool = False) -> dict[str, Any]:
    scenario, demand = planned_demand_frame_bps(seed)
    network = QueueingNetwork(scenario.topology) if model == "queue" else FluidNetwork(
        scenario.topology)
    policy = (ConventionalPolicy(network) if policy_key == "conventional"
              else ReactiveBaselinePolicy(network, scenario.topology))
    result = simulate(network, policy, demand, dt_s=scenario.dt_s, switch_outage_s=outage_s,
                      drop_stranded=drop_stranded)
    summary = summarize(result, network, phases=scenario.phases)
    return {
        "congested_loss_pct": summary["loss_pct_congested"],
        "uncongested_loss_pct": summary["loss_pct_uncongested"],
        "route_changes": summary["route_changes"],
        "result": result,
    }


def validate_against_reported(outages: Sequence[float] = (0.0, 0.1)) -> dict[str, Any]:
    """Fluid and queue model against the reported recorded values."""
    rows = []
    for policy_key, reported in RECORDED_M4B.items():
        for model in ("fluid", "queue"):
            for outage in outages:
                run = _run(policy_key, model, outage)
                rows.append({
                    "policy": policy_key,
                    "set": reported["set"],
                    "model": model,
                    "switch_outage_s": outage,
                    "simulated_congested_loss_pct": run["congested_loss_pct"],
                    "recorded_congested_loss_pct": reported["recorded_congested_loss_pct"],
                    "loss_error_pp": (run["congested_loss_pct"]
                                      - reported["recorded_congested_loss_pct"]),
                    "simulated_route_changes": run["route_changes"],
                    "recorded_route_changes": reported["recorded_route_changes"],
                })
    return {
        "kind": "simulated-versus-recorded-summary",
        "inputs": "demand reconstructed from the workload plan (seed 42) x frame factor "
                  f"{FRAME_FACTOR:.4f}; recorded values as reported by the operator",
        "fitted_parameters": [],
        "outage_selection": "zero outage motivated by operator-reported reactive loss",
        "stranded_backlog_sensitivity": [
            {
                "switch_outage_s": outage,
                "simulated_congested_loss_pct": _run(
                    "reactive", "queue", outage, drop_stranded=True)["congested_loss_pct"],
            }
            for outage in outages
        ],
        "rows": rows,
    }


def outage_bound(*, recorded_loss_pct: float, resolution_pct: float,
                 model: str = "queue") -> dict[str, Any]:
    """Largest tested swap outage consistent with the reported loss under the model.

    INFERENCE FROM EVALUATION DATA.  The simulated reactive congested-phase
    loss is computed over :data:`OUTAGE_GRID_S`; the bound is the largest
    grid value whose prediction does not exceed ``recorded_loss_pct +
    resolution_pct``.  ``resolution_pct`` encodes how precisely "0 %" was
    reported (0.005 for two decimals, 0.5 for an integer).
    """
    curve = [{"outage_s": o, "congested_loss_pct": _run("reactive", model, o)["congested_loss_pct"]}
             for o in OUTAGE_GRID_S]
    limit = recorded_loss_pct + resolution_pct
    consistent = [p["outage_s"] for p in curve if p["congested_loss_pct"] <= limit]
    return {
        "kind": "inference-from-evaluation-data",
        "model": model,
        "recorded_loss_pct": recorded_loss_pct,
        "resolution_pct": resolution_pct,
        "curve": curve,
        "largest_consistent_grid_outage_s": max(consistent) if consistent else None,
        "smallest_inconsistent_grid_outage_s": min(
            (p["outage_s"] for p in curve if p["congested_loss_pct"] > limit), default=None),
    }


def queue_timeseries(policy_key: str, outage_s: float = 0.0) -> Mapping[str, list[float]]:
    """Backlog and drops over time in the queue model (for the mechanism figure)."""
    run = _run(policy_key, "queue", outage_s)
    steps = run["result"].steps
    return {
        "time_s": [s.time_s for s in steps],
        "demand_mbit": [s.demand_bps / 1e6 for s in steps],
        "delivered_mbit": [s.delivered_bps / 1e6 for s in steps],
        "dropped_mbit": [s.dropped_bps / 1e6 for s in steps],
        "backlog_packets": [s.queue_bits / (8.0 * 1066) for s in steps],
        "on_default": [s.route == steps[0].route for s in steps],
    }
