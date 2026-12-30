"""Offline integration entry points for the AdaptiveFlow r1 policies (M5A).

Three public functions expose the existing, registered AdaptiveFlow r1
policies to callers outside the study code:

* :func:`build_policy` - a fresh :class:`~adaptiveflow.policies.AdaptiveFlowPolicy`
  made by the registered ``study.ABLATIONS`` factory on a :class:`FluidNetwork`;
* :func:`replay_observations` - feed already observed telemetry to a fresh
  policy and report the route decisions it makes.  This is decision replay
  only: no delivery, loss or other outcome is claimed for the routes chosen;
* :func:`evaluate_artifact` - take the offered demand (ingress counters) of
  one historical run directory and re-simulate the queue model with a fresh
  policy, so the policy's feedback comes from the simulated outcome of the
  route it chose, never from the recorded egress of another policy.

Everything returned is SIMULATED / offline (``execution_mode`` is always
``"offline-replay"`` and ``evidence_kind`` is always ``"simulated"``),
whatever the execution mode of the input.  Run directories are read
strictly read-only through the existing loaders; nothing is written.  The
module re-implements no policy logic: decisions are the policy object's own.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from mapleleaf.topology import Topology

from .network import FluidNetwork
from .policies import AdaptiveFlowPolicy, Observation
from .study import ABLATIONS

__all__ = [
    "DT_S",
    "EXECUTION_MODE",
    "EVIDENCE_KIND",
    "POLICY_IDS",
    "SOURCE_EXECUTION_MODES",
    "SWITCH_OUTAGE_S",
    "build_policy",
    "evaluate_artifact",
    "replay_observations",
]

#: The only policies this integration exposes (post-hoc revision r1).
POLICY_IDS = ("adaptiveflow-r1", "adaptiveflow-r1-no-forecast")
EXECUTION_MODE = "offline-replay"
EVIDENCE_KIND = "simulated"
#: Source execution modes an artifact may carry (``mapleleaf.metrics.EXECUTION_MODES``).
SOURCE_EXECUTION_MODES = ("live-mininet", "offline-dry-run")
#: Re-simulation settings for :func:`evaluate_artifact`.
DT_S = 0.5
SWITCH_OUTAGE_S = 0.0
MODEL = "queue"


# -- validation helpers --------------------------------------------------------


def _check_policy_id(policy_id: Any) -> str:
    if not isinstance(policy_id, str) or policy_id not in POLICY_IDS:
        raise ValueError(f"unknown policy_id {policy_id!r}; expected one of {list(POLICY_IDS)}")
    return policy_id


def _check_topology(topology: Any) -> Topology:
    if not isinstance(topology, Topology):
        raise ValueError(f"topology must be a mapleleaf.topology.Topology, got "
                         f"{type(topology).__name__}")
    return topology


def _new_policy(policy_id: str, network: FluidNetwork, topology: Topology) -> AdaptiveFlowPolicy:
    """A fresh policy from the registered factory; never a reimplementation."""
    policy = ABLATIONS[policy_id](network, topology)
    if not isinstance(policy, AdaptiveFlowPolicy):  # pragma: no cover - registry invariant
        raise RuntimeError(f"registered factory for {policy_id!r} is not AdaptiveFlow")
    return policy


def _number(value: Any, where: str, *, positive: bool = False) -> float:
    """A finite, non-negative (or positive) real number as ``float``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where}: expected a number, got {type(value).__name__} {value!r}")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"{where}: {value!r} is not a finite number") from None
    if not math.isfinite(number):
        raise ValueError(f"{where}: {value!r} is not a finite number")
    if positive and number <= 0.0:
        raise ValueError(f"{where}: must be positive, got {value!r}")
    if number < 0.0:
        raise ValueError(f"{where}: must be non-negative, got {value!r}")
    return number


def _normalize(observation: Any, index: int, links: frozenset[str],
               previous_s: float | None) -> Observation:
    where = f"observation {index}"
    if not isinstance(observation, Observation):
        raise ValueError(f"{where}: expected adaptiveflow.policies.Observation, got "
                         f"{type(observation).__name__}")
    now_s = _number(observation.now_s, f"{where} now_s", positive=True)
    if previous_s is not None and now_s <= previous_s:
        raise ValueError(f"{where}: now_s {now_s!r} is not after the previous "
                         f"observation's {previous_s!r}")
    rates = observation.link_rates_bps
    if not isinstance(rates, Mapping):
        raise ValueError(f"{where} (now_s={now_s!r}): link_rates_bps must be a mapping")
    keys = list(rates.keys())
    if any(not isinstance(key, str) for key in keys):
        raise ValueError(f"{where} (now_s={now_s!r}): link ids must be strings")
    unknown = sorted(set(keys) - links)
    missing = sorted(links - set(keys))
    if unknown:
        raise ValueError(f"{where} (now_s={now_s!r}): unknown link ids {unknown}; "
                         f"topology links are {sorted(links)}")
    if missing:
        raise ValueError(f"{where} (now_s={now_s!r}): missing rates for links {missing}")
    normalized = {
        lid: _number(rates[lid], f"{where} (now_s={now_s!r}) link {lid!r} rate")
        for lid in sorted(links)
    }
    ingress = _number(observation.ingress_rate_bps,
                      f"{where} (now_s={now_s!r}) ingress_rate_bps")
    if observation.egress_rate_bps is None:
        raise ValueError(f"{where} (now_s={now_s!r}): egress_rate_bps is required, got None")
    egress = _number(observation.egress_rate_bps, f"{where} (now_s={now_s!r}) egress_rate_bps")
    return Observation(now_s=now_s, link_rates_bps=normalized,
                       ingress_rate_bps=ingress, egress_rate_bps=egress)


def _decisions(policy: AdaptiveFlowPolicy) -> list[dict[str, Any]]:
    """The policy's own route changes, JSON-native."""
    return [
        {
            "time_s": float(decision["time_s"]),
            "route": list(decision["route"]),
            "previous_route": list(decision["previous_route"]),
        }
        for decision in policy.decisions
    ]


def _json_native(value: Any, where: str) -> Any:
    """Recursively convert to JSON-native types; reject non-finite floats."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{where}: non-finite value {value!r} in the result")
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_native(item, f"{where}.{key}") for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_native(item, f"{where}[{i}]") for i, item in enumerate(value)]
    raise ValueError(f"{where}: {type(value).__name__} is not JSON-native")


# -- public API ----------------------------------------------------------------


def build_policy(policy_id: str, topology: Topology) -> AdaptiveFlowPolicy:
    """A fresh registered AdaptiveFlow r1 policy on a :class:`FluidNetwork`.

    The policy object's ``name`` is the generic ``"adaptiveflow"``; callers
    must carry ``policy_id`` themselves (every result of this module does).
    """
    policy_id = _check_policy_id(policy_id)
    topology = _check_topology(topology)
    return _new_policy(policy_id, FluidNetwork(topology), topology)


def replay_observations(policy_id: str, topology: Topology,
                        observations: Iterable[Observation]) -> dict[str, Any]:
    """Feed observed telemetry to a fresh policy and report its decisions.

    Every observation is validated and normalized before the policy sees it.
    This replays decisions on telemetry that was already observed; it claims
    nothing about what a chosen route would have delivered.
    """
    policy_id = _check_policy_id(policy_id)
    topology = _check_topology(topology)
    try:
        iterator = iter(observations)
    except TypeError:
        raise ValueError(f"observations must be iterable, got "
                         f"{type(observations).__name__}") from None
    network = FluidNetwork(topology)
    links = frozenset(network.capacity_bps)
    # Validate everything first, so an invalid input yields no partial result.
    normalized: list[Observation] = []
    previous_s: float | None = None
    for index, observation in enumerate(iterator):
        item = _normalize(observation, index, links, previous_s)
        previous_s = item.now_s
        normalized.append(item)
    if not normalized:
        raise ValueError("observations is empty; nothing to replay")
    policy = _new_policy(policy_id, network, topology)
    initial_route = list(policy.current_route)
    for observation in normalized:
        policy.decide(observation)
    decisions = _decisions(policy)
    return _json_native({
        "execution_mode": EXECUTION_MODE,
        "evidence_kind": EVIDENCE_KIND,
        "policy_id": policy_id,
        "replay_kind": "observations",
        "topology_id": topology.topology_id,
        "observation_count": len(normalized),
        "initial_route": initial_route,
        "final_route": list(policy.current_route),
        "route_changes": len(decisions),
        "decisions": decisions,
    }, "result")


def _expected_bottleneck(network: FluidNetwork) -> str:
    return min(network.route_links(network.default_route), key=network.capacity_bps.__getitem__)


def evaluate_artifact(policy_id: str, topology: Topology,
                      run_dir: "str | os.PathLike[str]") -> dict[str, Any]:
    """Re-simulate a historical run's offered demand under a fresh r1 policy.

    Only the run's ingress counters are used, as offered demand.  The queue
    model (``dt_s`` 0.5 s, no swap outage, no telemetry noise) produces the
    feedback for whichever route the policy chooses.  The run directory is
    read-only input; its own policy and execution mode are reported under
    ``source`` and never change this result's simulated status.
    """
    # Imported here: the loaders pull in the artifact parsers, which the
    # policy-only functions above do not need.
    from visualization.data import load_trial_summary

    from .queueing import QueueingNetwork
    from .recorded import load_recorded_trace
    from .simulator import simulate, summarize

    policy_id = _check_policy_id(policy_id)
    topology = _check_topology(topology)
    if isinstance(run_dir, bool) or not isinstance(run_dir, (str, os.PathLike)):
        raise ValueError(f"run_dir must be a path, got {type(run_dir).__name__}")
    run_path = Path(run_dir)
    if not run_path.is_dir():
        raise ValueError(f"run directory {os.fspath(run_path)!r} does not exist")

    summary = load_trial_summary(run_path / "summary.json")
    mode = summary["execution_mode"]
    if mode not in SOURCE_EXECUTION_MODES:
        raise ValueError(f"{run_path}: source execution_mode {mode!r} is not one of "
                         f"{list(SOURCE_EXECUTION_MODES)}")
    if summary["topology_id"] != topology.topology_id:
        raise ValueError(f"{run_path}: summary topology {summary['topology_id']!r} does not "
                         f"match {topology.topology_id!r}")
    fluid = FluidNetwork(topology)
    if tuple(summary["expected_route"]) != fluid.default_route:
        raise ValueError(f"{run_path}: recorded expected route {summary['expected_route']} "
                         f"differs from the topology default {list(fluid.default_route)}")
    bottleneck = _expected_bottleneck(fluid)
    if summary["bottleneck_link_id"] != bottleneck:
        raise ValueError(f"{run_path}: recorded bottleneck {summary['bottleneck_link_id']!r} "
                         f"differs from the topology bottleneck {bottleneck!r}")
    if float(summary["bottleneck_capacity_bps"]) != fluid.capacity_bps[bottleneck]:
        raise ValueError(f"{run_path}: recorded bottleneck capacity "
                         f"{summary['bottleneck_capacity_bps']!r} differs from the topology's "
                         f"{fluid.capacity_bps[bottleneck]!r}")

    try:
        trace = load_recorded_trace(run_path, fluid, dt_s=DT_S)
    except OSError as error:
        raise ValueError(f"{run_path}: cannot read recorded artifacts: {error}") from error
    if trace.execution_mode != mode or trace.run_id != summary["run_id"]:
        raise ValueError(f"{run_path}: summary and loaded artifacts disagree")
    if not trace.phases:
        raise ValueError(f"{run_path}: the workload defines no phases")
    expected = {name: end - start for name, start, end in trace.phases}
    coverage = {}
    for name, observed in trace.ingress_coverage_s:
        if not observed > 0.0:
            raise ValueError(f"{run_path}: no ingress counter coverage in workload phase "
                             f"{name!r}; cannot extract its offered demand")
        coverage[name] = {
            "observed_s": float(observed),
            "expected_s": float(expected[name]),
            # Uncovered time is zero-filled by the historical resampler.
            "zero_filled_s": max(0.0, float(expected[name]) - float(observed)),
        }
    demand = tuple(trace.demand_bps)
    if not demand:
        raise ValueError(f"{run_path}: the recorded demand trace is empty")
    for k, value in enumerate(demand):
        _number(value, f"{run_path}: offered demand at step {k}")

    try:
        network = QueueingNetwork(topology)
    except NotImplementedError as error:
        raise ValueError(f"topology {topology.topology_id!r} is outside the queue model: "
                         f"{error}") from error
    policy = _new_policy(policy_id, network, topology)
    initial_route = list(policy.current_route)
    result = simulate(network, policy, demand, dt_s=DT_S, switch_outage_s=SWITCH_OUTAGE_S,
                      measurement_noise=0.0, seed=0)
    decisions = _decisions(policy)
    if [d["time_s"] for d in decisions] != [float(c["time_s"]) for c in result.changes]:
        raise RuntimeError("policy decisions and simulated route changes disagree")
    metrics = dict(summarize(result, network, phases=trace.phases))
    metrics["policy"] = policy_id

    source: dict[str, Any] = {
        "run_id": trace.run_id,
        "policy_id": trace.policy_id,
        "execution_mode": mode,
        "topology_id": summary["topology_id"],
        "workload_id": summary.get("workload_id"),
        "seed": summary.get("seed"),
        "execution_verified": bool(trace.execution_verified),
        "mid_trial_telemetry_errors": int(trace.mid_trial_telemetry_errors),
        "recorded_route_changes": len(trace.recorded_change_times_s),
        "counter_interval_s": float(trace.source_interval_s),
        "git_commit": trace.git_commit,
    }
    return _json_native({
        "execution_mode": EXECUTION_MODE,
        "evidence_kind": EVIDENCE_KIND,
        "policy_id": policy_id,
        "replay_kind": "recorded-demand",
        "source": source,
        "model": MODEL,
        "dt_s": DT_S,
        "switch_outage_s": SWITCH_OUTAGE_S,
        "ingress_coverage": coverage,
        "initial_route": initial_route,
        "final_route": list(policy.current_route),
        "route_changes": len(decisions),
        "metrics": metrics,
        "decisions": decisions,
    }, "result")
