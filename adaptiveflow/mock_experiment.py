"""Shared deterministic mock experiment path for the four registered arms (M5D).

:func:`run_mock_experiment` runs ONE registered experiment arm through the
existing offline pieces, with no emulation backend at all:

* the workload is :func:`mapleleaf.workload.generate_workload` (the frozen
  protocol's workload generator) for the given seed and topology bottleneck;
* the policy is a fresh object from the registered factory
  (``study.POLICIES`` for the two baselines, ``study.ABLATIONS`` for the two
  r1 arms); no policy logic is re-implemented here;
* the outcome comes from :func:`adaptiveflow.simulator.simulate` on the queue
  model (or the fluid model on request) and :func:`~adaptiveflow.simulator.summarize`.

Everything produced is SIMULATED: ``evidence_kind`` is ``"simulated"``,
``measured`` is ``False`` and ``backend`` is ``"none"``.  Nothing here starts
Mininet, a controller or a host process, and nothing here makes an
AdaptiveFlow arm runnable by :func:`mapleleaf.runner.run_experiment`.

The run is described by five JSON documents that all carry the same arm
identity (``policy_id`` and ``registered_arm``):

``configuration``
    The explicit inputs: arm, seed, topology, model and the factory used.
``decision_log``
    One record per control interval, ``"hold"`` or ``"switch-route"``.
``execution``
    The simulated execution record.  ``status`` is ``"verified"`` or
    ``"failed"``; a verified record has ``outcome`` ``"no-switch"`` or
    ``"route-switch"``.  A healthy run that never switches is therefore a
    *verified no-switch*, which :func:`verify_mock_run` reports distinctly
    from a missing or failed execution.
``summary``
    Simulated metrics for the run.
``manifest``
    ``adaptiveflow.mock-experiment-manifest-v1``: identity plus the sha256 of
    the exact bytes of every other document.

All five are deterministic functions of the inputs (no clocks, no host
probing), so two runs with the same inputs are byte-identical.

Execution paths (M5F)
---------------------
``execution_path="policy"`` (the default) is the M5D/M5E path above: the
simulator calls the registered policy object directly.  Its documents are
byte-identical to the approved M5E base for every arm.

``execution_path="forwarding-engine"`` is accepted for the two AdaptiveFlow
arms only.  The simulator still steps the network model, but each control
decision goes through :class:`adaptiveflow.live_engine.AdaptiveFlowExecutionEngine`
exactly as the controller would call it:

* deterministic telemetry: the simulated per-link rates are integrated into
  cumulative ``{interface: {"tx_bytes", "rx_bytes"}}`` counters for the switch
  interfaces of the route plan (see :class:`_CounterTelemetry`), and the
  engine is given each snapshot with the simulated monotonic time;
* the route plan is built by ``mapleleaf.mininet_adapter.build_route_plan``,
  the planner a live run uses (a pure function; nothing is started);
* the forwarding plane is :class:`_OfflineForwarding`, a recording fake of
  :class:`mapleleaf.reactive_execution.ForwardingInterface` that enforces
  remove-then-install consistency and logs every call.

A forwarding-engine run writes seven documents under the
``adaptiveflow.mock-experiment-manifest-v2`` manifest: the four above plus
``route_plan.json`` (plan provenance), ``engine_decision_log.jsonl``
(``mapleleaf.decision-log-v1`` records the engine produced) and
``forwarding_log.jsonl`` (every forwarding call).  It is still SIMULATED:
the evidence kind, labels and backend are those of the policy path.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from mapleleaf.decision_log import validate_decision_record
from mapleleaf.emulation_contracts import (
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    RoutePlan,
)
from mapleleaf.manifest import sha256_bytes, sha256_file, sha256_json
from mapleleaf.routing import shortest_path
from mapleleaf.topology import Topology, load_topology
from mapleleaf.workload import ENDPOINT_DST, ENDPOINT_SRC, generate_workload

from .live_engine import ARMS as ENGINE_ARMS
from .live_engine import AdaptiveFlowExecutionEngine, TelemetryError
from .network import FluidNetwork, link_id
from .queueing import FRAME_FACTOR, QueueingNetwork
from .simulator import simulate, summarize
from .study import ABLATIONS, POLICIES

__all__ = [
    "ARMS",
    "DOCUMENTS",
    "EVIDENCE_KIND",
    "EXECUTION_MODE",
    "EXECUTION_PATHS",
    "EXECUTION_PATH_FORWARDING",
    "EXECUTION_PATH_POLICY",
    "FORWARDING_DOCUMENTS",
    "MANIFEST_SCHEMA",
    "MANIFEST_SCHEMA_FORWARDING",
    "MockExperimentError",
    "run_mock_experiment",
    "verify_mock_run",
]

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TOPOLOGY = _REPO_ROOT / "scenarios" / "diamond-v1.json"

EVIDENCE_KIND = "simulated"
EXECUTION_MODE = "offline-mock"
MANIFEST_SCHEMA = "adaptiveflow.mock-experiment-manifest-v1"
CONFIGURATION_SCHEMA = "adaptiveflow.mock-experiment-configuration-v1"
DECISION_SCHEMA = "adaptiveflow.mock-decision-v1"
EXECUTION_SCHEMA = "adaptiveflow.mock-execution-v1"
SUMMARY_SCHEMA = "adaptiveflow.mock-experiment-summary-v1"
#: Documents a run writes, in manifest order (the manifest itself is last).
DOCUMENTS = ("configuration.json", "decision_log.jsonl", "execution.json", "summary.json")
MANIFEST = "manifest.json"
MODELS = ("queue", "fluid")

#: M5F execution paths: the registered policy called directly by the
#: simulator, or the AdaptiveFlow execution engine behind a fake forwarding
#: plane fed with deterministic counter telemetry.
EXECUTION_PATH_POLICY = "policy"
EXECUTION_PATH_FORWARDING = "forwarding-engine"
EXECUTION_PATHS = (EXECUTION_PATH_POLICY, EXECUTION_PATH_FORWARDING)
MANIFEST_SCHEMA_FORWARDING = "adaptiveflow.mock-experiment-manifest-v2"
FORWARDING_SCHEMA = "adaptiveflow.mock-forwarding-v1"
#: Documents of a forwarding-engine run, in manifest order.
FORWARDING_DOCUMENTS = ("configuration.json", "route_plan.json", "decision_log.jsonl",
                        "engine_decision_log.jsonl", "forwarding_log.jsonl", "execution.json",
                        "summary.json")
PLANNER = "mapleleaf.mininet_adapter.build_route_plan"
ENGINE = "adaptiveflow.live_engine.AdaptiveFlowExecutionEngine"
FORWARDING = "offline recording fake of mapleleaf.reactive_execution.ForwardingInterface"
TELEMETRY = "deterministic cumulative interface counters integrated from simulated link rates"
_FORWARDING_OPERATIONS = ("remove-route", "install-route")
_ENGINE_ACTIONS = {"keep-route": "hold", "switch-route": "switch-route"}


def _registered(table: Mapping[str, Callable], key: str, label: str) -> dict[str, Any]:
    return {"registered_arm": key, "factory": label, "_factory": table[key]}


#: Run policy ID -> registered arm and its factory.  The baseline IDs are the
#: ones real baseline artifacts carry; the r1 IDs are the registered arm names.
ARMS: dict[str, dict[str, Any]] = {
    ROUTING_POLICY_CONVENTIONAL: _registered(
        POLICIES, "conventional", "adaptiveflow.study.POLICIES['conventional']"),
    ROUTING_POLICY_REACTIVE: _registered(
        POLICIES, "reactive", "adaptiveflow.study.POLICIES['reactive']"),
    "adaptiveflow-r1": _registered(
        ABLATIONS, "adaptiveflow-r1", "adaptiveflow.study.ABLATIONS['adaptiveflow-r1']"),
    "adaptiveflow-r1-no-forecast": _registered(
        ABLATIONS, "adaptiveflow-r1-no-forecast",
        "adaptiveflow.study.ABLATIONS['adaptiveflow-r1-no-forecast']"),
}
#: Policies the real runner (and so a live backend) accepts.  The r1 arms are
#: deliberately absent: this module never makes them live-capable.
_RUNNER_POLICIES = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)


class MockExperimentError(RuntimeError):
    """The simulated execution failed.  ``result`` holds the failed-run documents."""

    def __init__(self, message: str, result: dict[str, Any]) -> None:
        super().__init__(message)
        self.result = result


# -- helpers -------------------------------------------------------------------


def _json_native(value: Any, where: str) -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{where}: non-finite value {value!r}")
        return value
    if isinstance(value, Mapping):
        return {str(k): _json_native(v, f"{where}.{k}") for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_native(v, f"{where}[{i}]") for i, v in enumerate(value)]
    raise ValueError(f"{where}: {type(value).__name__} is not JSON-native")


def _json_bytes(document: Any) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _jsonl_bytes(records: list[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True, allow_nan=False) + "\n"
                   for r in records).encode()


def _check_arm(arm: Any) -> str:
    if not isinstance(arm, str) or arm not in ARMS:
        raise ValueError(f"unknown experiment arm {arm!r}; expected one of {list(ARMS)}")
    return arm


def _bottleneck_bps(topology: Topology) -> int:
    route = shortest_path(topology, ENDPOINT_SRC, ENDPOINT_DST)
    if route is None:
        raise ValueError(f"no route between {ENDPOINT_SRC!r} and {ENDPOINT_DST!r}")
    return min(topology.link(u, v).capacity_bps for u, v in zip(route, route[1:]))


def _demand(workload: Mapping[str, Any], dt_s: float):
    """Map planned UDP payload rates to the M4C frame-bit rate grid."""
    def steps(seconds: float) -> int:
        step = round(seconds / dt_s)
        if not math.isclose(step * dt_s, seconds, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("dt_s must align to the workload phase boundaries")
        return step

    demand = [0.0] * steps(workload["trial_duration_s"])
    phases = []
    for phase in workload["phases"]:
        for k in range(steps(phase["start_s"]), steps(phase["end_s"])):
            demand[k] = phase["total_offered_rate_bps"] * FRAME_FACTOR
        phases.append((phase["phase_id"], float(phase["start_s"]), float(phase["end_s"])))
    return tuple(demand), tuple(phases)


class _Recorder:
    """Records every decision of the wrapped registered policy, unchanged."""

    def __init__(self, policy: Any, policy_id: str, registered_arm: str) -> None:
        self._policy = policy
        self._policy_id = policy_id
        self._registered_arm = registered_arm
        self.name = policy.name
        self.records: list[dict[str, Any]] = []

    @property
    def current_route(self):
        return self._policy.current_route

    def decide(self, observation):
        before = tuple(self._policy.current_route)
        route = tuple(self._policy.decide(observation))
        self.records.append({
            "schema": DECISION_SCHEMA,
            "policy_id": self._policy_id,
            "registered_arm": self._registered_arm,
            "sequence": len(self.records) + 1,
            "time_s": float(observation.now_s),
            "action": "switch-route" if route != before else "hold",
            "previous_route": list(before),
            "route": list(route),
            "ingress_rate_bps": float(observation.ingress_rate_bps),
            "egress_rate_bps": float(observation.egress_rate_bps),
        })
        return route


# -- forwarding-engine path (M5F) -------------------------------------------------


class _OfflineForwarding:
    """Recording fake forwarding plane (``ForwardingInterface``); never touches a switch.

    It holds the one installed managed route and refuses an inconsistent
    call (removing a route that is not installed, installing over one), so a
    wrong call order fails the run instead of being logged as success.
    Every call, successful or not, is appended to :attr:`records`.
    """

    def __init__(self, identity: Mapping[str, str], installed_route) -> None:
        self._identity = dict(identity)
        self.installed: tuple[str, ...] | None = tuple(installed_route)
        self.now_s = 0.0
        self.records: list[dict[str, Any]] = []

    def _record(self, operation: str, route: tuple[str, ...], error: str | None) -> None:
        self.records.append({
            "schema": FORWARDING_SCHEMA, **self._identity,
            "sequence": len(self.records) + 1,
            "time_s": float(self.now_s),
            "operation": operation,
            "route": list(route),
            "status": "ok" if error is None else "failed",
            "error": error,
        })

    def _fail(self, operation: str, route: tuple[str, ...], message: str) -> None:
        self._record(operation, route, message)
        raise RuntimeError(message)

    def remove_route(self, route) -> None:
        route = tuple(route)
        if route != self.installed:
            self._fail("remove-route", route, f"remove of {list(route)} but the installed "
                       f"route is {None if self.installed is None else list(self.installed)}")
        self._record("remove-route", route, None)
        self.installed = None

    def install_route(self, route) -> None:
        route = tuple(route)
        if self.installed is not None:
            self._fail("install-route", route, f"install of {list(route)} while "
                       f"{list(self.installed)} is still installed")
        self._record("install-route", route, None)
        self.installed = route


class _CounterTelemetry:
    """Deterministic cumulative interface counters for the route plan's switch ports.

    Each link's simulated rate (bit/s) over the elapsed time is credited, in
    bytes, to the counters the engine reads for that link, mirroring
    :class:`~adaptiveflow.live_engine.AdaptiveFlowExecutionEngine`:

    * the source host's access link: ``rx_bytes`` of the switch port facing it;
    * any other host access link: ``tx_bytes`` of the switch port facing it;
    * a switch-to-switch link: ``tx_bytes`` of the interface on the switch
      nearer the source (hop count, then switch ID) and ``rx_bytes`` of the
      far interface; the reverse direction stays idle.

    Exact bytes accumulate sequentially in floats and counters are the
    rounded running totals, so they never regress and each interval's
    reconstructed rate is within ``8 / elapsed_s`` bit/s of the simulated
    rate.  The arithmetic is one ``+=`` per interval, defined by order.
    """

    def __init__(self, topology: Topology, plan: RoutePlan, source: str) -> None:
        distance = {source: 0}
        frontier = [source]
        while frontier:
            following = []
            for node in frontier:
                for peer in sorted(topology.neighbors(node)):
                    if peer not in distance:
                        distance[peer] = distance[node] + 1
                        following.append(peer)
            frontier = following
        by_link: dict[str, list[Any]] = {}
        for binding in plan.port_bindings:
            by_link.setdefault(link_id(*binding.link_endpoints), []).append(binding)
        credits: dict[str, tuple[tuple[str, str], ...]] = {}
        for lid, bindings in sorted(by_link.items()):
            if len(bindings) == 1 and bindings[0].peer_kind == "host":
                binding = bindings[0]
                counter = "rx_bytes" if binding.peer_id == source else "tx_bytes"
                credits[lid] = ((binding.interface_name, counter),)
            elif len(bindings) == 2 and all(b.peer_kind == "switch" for b in bindings):
                near, far = sorted(bindings, key=lambda b: (
                    distance.get(b.switch_id, math.inf), b.switch_id))
                credits[lid] = ((near.interface_name, "tx_bytes"),
                                (far.interface_name, "rx_bytes"))
            else:
                raise ValueError(f"route plan binds link {lid!r} in an unsupported way")
        self._credits = credits
        self._exact = {(b.interface_name, counter): 0.0 for b in plan.port_bindings
                       for counter in ("tx_bytes", "rx_bytes")}

    def snapshot(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (name, counter), value in sorted(self._exact.items()):
            out.setdefault(name, {})[counter] = int(round(value))
        return out

    def advance(self, rates_bps: Mapping[str, float],
                elapsed_s: float) -> dict[str, dict[str, int]]:
        if not (math.isfinite(elapsed_s) and elapsed_s > 0):
            raise TelemetryError(f"simulated time must increase, elapsed {elapsed_s!r}")
        for lid, pairs in self._credits.items():
            rate = float(rates_bps.get(lid, 0.0))
            if not math.isfinite(rate):
                raise TelemetryError(f"non-finite simulated rate on link {lid!r}")
            added = max(0.0, rate) * elapsed_s / 8.0
            for pair in pairs:
                self._exact[pair] += added
        return self.snapshot()


class _EngineDriver:
    """Policy-shaped adapter: the simulator's observations become engine snapshots.

    Construction gives the engine its warm-up snapshot at simulated time 0.
    Each :meth:`decide` integrates the observation's link rates into the
    counters, sets the fake forwarding plane's clock and calls
    :meth:`AdaptiveFlowExecutionEngine.observe`; the route returned is the
    engine's route, i.e. what the forwarding plane now carries.
    """

    def __init__(self, engine: AdaptiveFlowExecutionEngine, telemetry: _CounterTelemetry,
                 forwarding: _OfflineForwarding) -> None:
        self.name = engine.policy_name
        self._engine, self._telemetry, self._forwarding = engine, telemetry, forwarding
        self._last_s = 0.0
        if engine.observe(telemetry.snapshot(), 0.0) is not None:  # pragma: no cover
            raise RuntimeError("engine did not treat the first snapshot as warm-up")

    @property
    def current_route(self):
        return self._engine.current_route

    def decide(self, observation):
        now = float(observation.now_s)
        snapshot = self._telemetry.advance(observation.link_rates_bps, now - self._last_s)
        self._forwarding.now_s = now
        self._engine.observe(snapshot, now)
        self._last_s = now
        return self._engine.current_route


def _managed_key(network: FluidNetwork) -> str:
    return f"{network.source}->{network.destination}"


# -- public API ----------------------------------------------------------------


def run_mock_experiment(
    arm: str,
    *,
    seed: int,
    topology_path: "str | os.PathLike[str]" = DEFAULT_TOPOLOGY,
    experiment_id: str = "m5d-mock",
    run_id: str | None = None,
    model: str = "queue",
    dt_s: float = 0.5,
    switch_outage_s: float = 0.0,
    output_dir: "str | os.PathLike[str] | None" = None,
    execution_path: str = EXECUTION_PATH_POLICY,
) -> dict[str, Any]:
    """Simulate one registered experiment arm and describe it in five documents.

    Args:
        arm: Run policy ID of a registered arm, one of :data:`ARMS`:
            ``conventional-shortest-path``, ``reactive-congestion-v1``,
            ``adaptiveflow-r1`` or ``adaptiveflow-r1-no-forecast``.
        seed: Workload seed for ``mapleleaf.workload.generate_workload``.
        topology_path: Topology JSON; defaults to ``scenarios/diamond-v1.json``.
        experiment_id, run_id: Identity strings; ``run_id`` defaults to
            ``f"{arm}-seed{seed}"``.
        model: ``"queue"`` (default) or ``"fluid"``.
        dt_s: Control interval in seconds.
        switch_outage_s: Modelled forwarding outage after a route switch.
        output_dir: When given, create a new directory for the documents.
            Existing paths are refused. Otherwise nothing is written.
        execution_path: ``"policy"`` (default; documents unchanged from M5E)
            or ``"forwarding-engine"`` (AdaptiveFlow arms only; see the
            module docstring).

    Returns:
        ``{"configuration", "decision_log", "execution", "summary", "manifest",
        "output_dir"}``; ``summary`` is ``None`` only for a failed run.  A
        forwarding-engine run also returns ``"route_plan"``,
        ``"engine_decision_log"`` and ``"forwarding_log"``.

    Raises:
        ValueError: An invalid input (unknown arm, bad seed or settings).
        MockExperimentError: The simulation itself failed; ``error.result``
            holds the documents of the failed run (also written when
            ``output_dir`` is given), with ``execution.status == "failed"``.
    """
    policy_id = _check_arm(arm)
    entry = ARMS[policy_id]
    if model not in MODELS:
        raise ValueError(f"model must be one of {list(MODELS)}, got {model!r}")
    if isinstance(dt_s, bool) or not isinstance(dt_s, (int, float)) or not (
            math.isfinite(dt_s) and dt_s > 0):
        raise ValueError(f"dt_s must be finite and positive, got {dt_s!r}")
    if isinstance(switch_outage_s, bool) or not isinstance(switch_outage_s, (int, float)) or not (
            math.isfinite(switch_outage_s) and switch_outage_s >= 0):
        raise ValueError(f"switch_outage_s must be finite and non-negative, got {switch_outage_s!r}")
    if execution_path not in EXECUTION_PATHS:
        raise ValueError(f"execution_path must be one of {list(EXECUTION_PATHS)}, "
                         f"got {execution_path!r}")
    forwarding_path = execution_path == EXECUTION_PATH_FORWARDING
    if forwarding_path and policy_id not in ENGINE_ARMS:
        raise ValueError(f"execution_path {EXECUTION_PATH_FORWARDING!r} runs only the "
                         f"AdaptiveFlow arms {list(ENGINE_ARMS)}, not {policy_id!r}")
    directory = Path(output_dir) if output_dir is not None else None
    if directory is not None and (directory.exists() or directory.is_symlink()):
        raise FileExistsError(f"mock output directory already exists: {directory}")
    topology_path = Path(topology_path)
    topology = load_topology(topology_path)
    workload = generate_workload(seed, bottleneck_bps=_bottleneck_bps(topology))
    demand, phases = _demand(workload, float(dt_s))
    run_id = run_id if run_id is not None else f"{policy_id}-seed{seed}"
    identity = {"policy_id": policy_id, "registered_arm": entry["registered_arm"]}
    plan = plan_bytes = None
    if forwarding_path:
        from mapleleaf.mininet_adapter import build_route_plan  # pure planner; starts nothing

        plan = build_route_plan(topology)
        plan_bytes = _json_bytes(_json_native(plan.to_dict(), "route_plan"))
        managed_key = _managed_key(FluidNetwork(topology))
        if managed_key not in plan.routes:
            raise ValueError(f"route plan has no route {managed_key!r}")

    configuration = {
        "schema": CONFIGURATION_SCHEMA,
        **identity,
        "experiment_id": experiment_id,
        "run_id": run_id,
        "seed": seed,
        "factory": entry["factory"],
        "model": model,
        "dt_s": float(dt_s),
        "switch_outage_s": float(switch_outage_s),
        "measurement_noise": 0.0,
        "rate_basis": "ethernet-frame-bits",
        "topology_id": topology.topology_id,
        "topology_sha256": sha256_file(topology_path),
        "workload_id": workload["workload_id"],
        "workload_sha256": sha256_json(workload),
        "evidence_kind": EVIDENCE_KIND,
        "execution_mode": EXECUTION_MODE,
        "backend": "none",
        "runner_policy_supported": policy_id in _RUNNER_POLICIES,
    }
    if forwarding_path:
        configuration.update({
            "execution_path": EXECUTION_PATH_FORWARDING,
            "engine": ENGINE,
            "forwarding": FORWARDING,
            "telemetry": TELEMETRY,
            "plan_provenance": {
                "planner": PLANNER,
                "route_plan_policy_id": plan.policy_id,
                "route_plan_policy_version": plan.policy_version,
                "route_plan_sha256": sha256_bytes(plan_bytes),
                "managed_route_key": managed_key,
                "executing_policy_id": policy_id,
            },
        })

    recorder: _Recorder | None = None
    summary: dict[str, Any] | None = None
    engine: AdaptiveFlowExecutionEngine | None = None
    forwarding: _OfflineForwarding | None = None
    try:
        network = QueueingNetwork(topology) if model == "queue" else FluidNetwork(topology)
        if forwarding_path:
            initial = plan.routes[managed_key]
            forwarding = _OfflineForwarding(identity, initial)
            engine = AdaptiveFlowExecutionEngine(topology, plan, policy_id, forwarding,
                                                 dt_s=float(dt_s))
            if engine.current_route != tuple(initial):
                raise RuntimeError(f"route plan installs {list(initial)} but the engine starts "
                                   f"on {list(engine.current_route)}")
            policy = _EngineDriver(engine, _CounterTelemetry(topology, plan, network.source),
                                   forwarding)
        else:
            policy = entry["_factory"](network, topology)
        recorder = _Recorder(policy, policy_id, entry["registered_arm"])
        initial_route = list(recorder.current_route)
        result = simulate(network, recorder, demand, dt_s=float(dt_s),
                          switch_outage_s=float(switch_outage_s), measurement_noise=0.0, seed=0)
        switches = [r for r in recorder.records if r["action"] == "switch-route"]
        if ([r["time_s"] for r in switches] != [float(c["time_s"]) for c in result.changes]
                or len(result.steps) != len(demand) or len(recorder.records) != len(demand)):
            raise RuntimeError("recorded decisions disagree with the simulated execution")
        if forwarding_path and (len(engine.decision_records) != len(recorder.records)
                                or forwarding.installed != tuple(recorder.current_route)):
            raise RuntimeError("engine records or installed route disagree with the "
                               "simulated execution")
        metrics = summarize(result, network, phases=phases)
        metrics["policy"] = policy_id
        execution = {
            "schema": EXECUTION_SCHEMA, **identity,
            "status": "verified",
            "outcome": "route-switch" if switches else "no-switch",
            "steps_planned": len(demand),
            "steps_executed": len(result.steps),
            "decision_record_count": len(recorder.records),
            "route_change_count": len(switches),
            "initial_route": initial_route,
            "final_route": list(recorder.current_route),
            "error": None,
        }
        if forwarding_path:
            execution.update(_forwarding_counts(engine, forwarding))
            execution["installed_route"] = list(forwarding.installed)
        summary = _json_native({
            "schema": SUMMARY_SCHEMA, **identity,
            "experiment_id": experiment_id,
            "run_id": run_id,
            "seed": seed,
            "topology_id": topology.topology_id,
            "workload_id": workload["workload_id"],
            "evidence_kind": EVIDENCE_KIND,
            "measured": False,
            "label": "SIMULATED offline mock; not a measurement",
            "model": model,
            "outcome": execution["outcome"],
            "route_change_count": len(switches),
            "first_switch_s": switches[0]["time_s"] if switches else None,
            "route_change_times_s": [r["time_s"] for r in switches],
            "metrics": metrics,
        }, "summary")
        if forwarding_path:
            summary.update(execution_path=EXECUTION_PATH_FORWARDING,
                           forwarding_call_count=len(forwarding.records))
        failure = None
    except Exception as error:  # the simulated execution failed
        failure = error
        execution = {
            "schema": EXECUTION_SCHEMA, **identity,
            "status": "failed", "outcome": None,
            "steps_planned": len(demand), "steps_executed": None,
            "decision_record_count": len(recorder.records) if recorder else 0,
            "route_change_count": None,
            "initial_route": None, "final_route": None,
            "error": f"{type(error).__name__}: {error}",
        }
        if forwarding_path:
            execution.update(_forwarding_counts(engine, forwarding))
            execution["installed_route"] = (
                None if forwarding is None or forwarding.installed is None
                else list(forwarding.installed))

    decision_log = recorder.records if recorder else []
    if forwarding_path:
        documents = {
            "configuration.json": _json_bytes(_json_native(configuration, "configuration")),
            "route_plan.json": plan_bytes,
            "decision_log.jsonl": _jsonl_bytes(_json_native(decision_log, "decision_log")),
            "engine_decision_log.jsonl": _jsonl_bytes(_json_native(
                list(engine.decision_records) if engine else [], "engine_decision_log")),
            "forwarding_log.jsonl": _jsonl_bytes(_json_native(
                forwarding.records if forwarding else [], "forwarding_log")),
            "execution.json": _json_bytes(_json_native(execution, "execution")),
        }
    else:
        documents = {
            "configuration.json": _json_bytes(_json_native(configuration, "configuration")),
            "decision_log.jsonl": _jsonl_bytes(_json_native(decision_log, "decision_log")),
            "execution.json": _json_bytes(_json_native(execution, "execution")),
        }
    if summary is not None:
        documents["summary.json"] = _json_bytes(summary)
    manifest = {
        "schema": MANIFEST_SCHEMA_FORWARDING if forwarding_path else MANIFEST_SCHEMA,
        "schema_version": 2 if forwarding_path else 1,
        **identity,
        "experiment_id": experiment_id,
        "run_id": run_id,
        "seed": seed,
        "topology_id": topology.topology_id,
        "workload_id": workload["workload_id"],
        "evidence_kind": EVIDENCE_KIND,
        "execution_mode": EXECUTION_MODE,
        "measured": False,
        "backend": "none",
        "execution_status": execution["status"],
        **({"execution_path": EXECUTION_PATH_FORWARDING} if forwarding_path else {}),
        "artifacts": [
            {"path": name, "size_bytes": len(data), "sha256": sha256_bytes(data)}
            for name, data in documents.items()
        ],
    }
    documents[MANIFEST] = _json_bytes(manifest)

    if directory is not None:
        directory.mkdir(parents=True)
        for name, data in documents.items():
            (directory / name).write_bytes(data)

    out = {
        "configuration": json.loads(documents["configuration.json"]),
        "decision_log": [json.loads(line) for line in
                         documents["decision_log.jsonl"].decode().splitlines()],
        "execution": json.loads(documents["execution.json"]),
        "summary": summary,
        "manifest": manifest,
        "output_dir": None if output_dir is None else os.fspath(output_dir),
    }
    if forwarding_path:
        out["route_plan"] = json.loads(documents["route_plan.json"])
        for name in ("engine_decision_log", "forwarding_log"):
            out[name] = [json.loads(line) for line in
                         documents[f"{name}.jsonl"].decode().splitlines()]
    if failure is not None:
        raise MockExperimentError(f"simulated execution of {policy_id!r} failed: "
                                  f"{execution['error']}", out) from failure
    return out


def _forwarding_counts(engine, forwarding) -> dict[str, int]:
    return {"engine_decision_record_count": len(engine.decision_records) if engine else 0,
            "forwarding_call_count": len(forwarding.records) if forwarding else 0}


def _jsonl(root: Path, name: str) -> list[Any]:
    return [json.loads(line) for line in (root / name).read_text(encoding="utf-8").splitlines()]


def _verify_forwarding(root: Path, manifest: Mapping[str, Any], configuration: Mapping[str, Any],
                       execution: Mapping[str, Any], summary: Mapping[str, Any] | None,
                       records: list[Mapping[str, Any]]) -> str | None:
    """Checks specific to a forwarding-engine run; ``None`` when they all pass."""
    policy_id = manifest["policy_id"]
    if policy_id not in ENGINE_ARMS:
        return f"forwarding-engine run of a non-AdaptiveFlow arm {policy_id!r}"
    if any(document.get("execution_path") != EXECUTION_PATH_FORWARDING
           for document in (manifest, configuration, *(() if summary is None else (summary,)))):
        return "execution path disagrees across documents"
    if (configuration.get("engine"), configuration.get("forwarding"),
            configuration.get("telemetry")) != (ENGINE, FORWARDING, TELEMETRY):
        return "configuration does not name the engine, fake forwarding and telemetry"
    plan_data = (root / "route_plan.json").read_bytes()
    plan = RoutePlan.from_dict(json.loads(plan_data))
    provenance = configuration["plan_provenance"]
    if (provenance.get("planner") != PLANNER
            or provenance.get("executing_policy_id") != policy_id
            or provenance.get("route_plan_sha256") != sha256_bytes(plan_data)
            or provenance.get("route_plan_policy_id") != plan.policy_id
            or provenance.get("route_plan_policy_version") != plan.policy_version
            or plan.topology_id != manifest["topology_id"]
            or provenance.get("managed_route_key") not in plan.routes):
        return "route plan provenance disagrees with the configuration or manifest"
    engine_records = _jsonl(root, "engine_decision_log.jsonl")
    calls = _jsonl(root, "forwarding_log.jsonl")
    for field, documents in (("engine_decision_record_count", engine_records),
                             ("forwarding_call_count", calls)):
        count = execution.get(field)
        if isinstance(count, bool) or not isinstance(count, int) or len(documents) != count:
            return f"{field} is {count!r} but the log holds {len(documents)} records"
    if any(record.get("policy_id") != policy_id for record in engine_records):
        return "engine decision records name another policy"
    if [call.get("sequence") for call in calls] != list(range(1, len(calls) + 1)):
        return "forwarding log sequence is not consecutive"
    if any(call.get("schema") != FORWARDING_SCHEMA
           or call.get("operation") not in _FORWARDING_OPERATIONS
           or call.get("status") not in ("ok", "failed") for call in calls):
        return "malformed forwarding log record"
    if execution["status"] != "verified":
        return None
    for record in engine_records:
        validate_decision_record(record)
    if len(engine_records) != len(records) or any(
            (_ENGINE_ACTIONS.get(engine["action"]), engine["route"], engine["previous_route"],
             engine["monotonic_s"]) != (mock["action"], mock["route"], mock["previous_route"],
                                        mock["time_s"])
            for engine, mock in zip(engine_records, records)):
        return "engine decision records disagree with the decision log"
    expected = []
    for mock in records:
        if mock["action"] == "switch-route":
            expected += [("remove-route", mock["previous_route"], mock["time_s"]),
                         ("install-route", mock["route"], mock["time_s"])]
    if ([(c["operation"], c["route"], c["time_s"]) for c in calls] != expected
            or any(c["status"] != "ok" or c["error"] is not None for c in calls)):
        return "forwarding log does not match the route changes"
    managed = list(plan.routes[provenance["managed_route_key"]])
    if (execution.get("initial_route") != managed
            or execution.get("installed_route") != execution.get("final_route")
            or summary.get("forwarding_call_count") != len(calls)):
        return "plan, installed route and execution record disagree"
    return None


def verify_mock_run(run_dir: "str | os.PathLike[str]") -> dict[str, Any]:
    """Read-only check of a written mock run.

    Returns ``{"status", "outcome", "policy_id", "registered_arm", "detail"}``:

    ``verified``
        Manifest, fingerprints and identity agree and the execution record is
        verified; ``outcome`` is ``"no-switch"`` or ``"route-switch"``.
    ``failed``
        The run is intact but its execution record says the simulation failed.
    ``missing``
        The manifest or a document it lists is absent.
    ``invalid``
        Anything malformed, tampered or contradictory, including (M5E
        finding 3) a decision log whose record count differs from the
        execution record's ``decision_record_count`` (verified and failed
        runs alike) and any file in the run directory the manifest does not
        list, such as a stray ``summary.json`` beside a failed execution.

    A forwarding-engine run (manifest v2, M5F) is also checked for route plan
    provenance, engine decision records that match the decision log one for
    one and a forwarding log that is exactly remove-then-install per route
    change; a failed one for log counts that match its execution record.
    """
    root = Path(run_dir)
    report: dict[str, Any] = {"status": "invalid", "outcome": None, "policy_id": None,
                              "registered_arm": None, "detail": ""}

    def done(status: str, detail: str) -> dict[str, Any]:
        report.update(status=status, detail=detail)
        return report

    try:
        try:
            manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return done("missing", f"{MANIFEST} is absent")
        schema = (manifest.get("schema"), manifest.get("schema_version"))
        if schema not in ((MANIFEST_SCHEMA, 1), (MANIFEST_SCHEMA_FORWARDING, 2)):
            return done("invalid", f"unsupported manifest schema {manifest.get('schema')!r}")
        forwarding_path = schema[0] == MANIFEST_SCHEMA_FORWARDING
        allowed = FORWARDING_DOCUMENTS if forwarding_path else DOCUMENTS
        if (manifest.get("evidence_kind") != EVIDENCE_KIND or manifest.get("measured") is not False
                or manifest.get("execution_mode") != EXECUTION_MODE or manifest.get("backend") != "none"):
            return done("invalid", "manifest does not mark the run as simulated, unmeasured")
        policy_id = manifest.get("policy_id")
        if policy_id not in ARMS or manifest.get("registered_arm") != ARMS[policy_id][
                "registered_arm"]:
            return done("invalid", f"unregistered arm identity {policy_id!r}")
        report.update(policy_id=policy_id, registered_arm=manifest["registered_arm"])
        listed = {a["path"]: a for a in manifest["artifacts"]}
        if len(listed) != len(manifest["artifacts"]):
            return done("invalid", "duplicate manifest artifact")
        for name, artifact in listed.items():
            if name not in allowed:
                return done("invalid", f"unexpected manifest artifact {name!r}")
            try:
                data = (root / name).read_bytes()
            except FileNotFoundError:
                return done("missing", f"{name} is absent")
            if len(data) != artifact["size_bytes"] or sha256_bytes(data) != artifact["sha256"]:
                return done("invalid", f"fingerprint mismatch: {name}")
        for name in allowed[:-1]:   # everything but summary.json is required
            if name not in listed:
                return done("missing", f"manifest does not list {name}")
        unlisted = sorted(entry.name for entry in root.iterdir()
                          if entry.name != MANIFEST and entry.name not in listed)
        if unlisted:
            return done("invalid", f"run directory holds files the manifest does not "
                                   f"list: {unlisted}")
        configuration = json.loads((root / "configuration.json").read_text(encoding="utf-8"))
        execution = json.loads((root / "execution.json").read_text(encoding="utf-8"))
        records = [json.loads(line) for line in
                   (root / "decision_log.jsonl").read_text(encoding="utf-8").splitlines()]
        documents = [configuration, execution, *records]
        if forwarding_path:
            documents += _jsonl(root, "forwarding_log.jsonl")
        elif "execution_path" in configuration or "execution_path" in manifest:
            return done("invalid", "a v1 manifest describes a forwarding-engine run")
        summary = None
        if "summary.json" in listed:
            summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
            documents.append(summary)
        if any((d.get("policy_id"), d.get("registered_arm"))
               != (policy_id, manifest["registered_arm"]) for d in documents):
            return done("invalid", "policy identity disagrees across documents")
        run_fields = ("experiment_id", "run_id", "topology_id", "workload_id", "seed",
                      "evidence_kind")
        run_documents = (configuration,) if summary is None else (configuration, summary)
        if any(any(document[field] != manifest[field] for field in run_fields)
               for document in run_documents):
            return done("invalid", "run identity or evidence label disagrees across documents")
        if (configuration.get("execution_mode") != EXECUTION_MODE or configuration.get("backend") != "none"
                or (summary is not None and summary.get("measured") is not False)):
            return done("invalid", "configuration or summary does not mark the run as simulated")
        if execution.get("status") != manifest.get("execution_status"):
            return done("invalid", "manifest and execution status disagree")
        count = execution.get("decision_record_count")
        if isinstance(count, bool) or not isinstance(count, int) or len(records) != count:
            return done("invalid", f"decision log holds {len(records)} records but the "
                                   f"execution record counts {count!r}")
        if forwarding_path:
            problem = _verify_forwarding(root, manifest, configuration, execution, summary,
                                         records)
            if problem is not None:
                return done("invalid", problem)
        if execution["status"] == "failed":
            if "summary.json" in listed:
                return done("invalid", "a failed execution has a summary")
            return done("failed", f"simulated execution failed: {execution.get('error')}")
        if execution["status"] != "verified" or summary is None:
            return done("invalid", f"execution status {execution.get('status')!r} "
                                   "without a summary")
        switches = sum(r["action"] == "switch-route" for r in records)
        expected_outcome = "route-switch" if switches else "no-switch"
        if (not records or any(record.get("action") not in ("hold", "switch-route")
                               for record in records)
                or len(records) != execution["decision_record_count"]
                or len(records) != execution["steps_executed"]
                or execution["steps_executed"] != execution["steps_planned"]
                or switches != execution["route_change_count"]
                or execution["outcome"] != expected_outcome
                or summary.get("outcome") != expected_outcome
                or summary.get("route_change_count") != switches
                or summary["metrics"]["policy"] != policy_id
                or summary["metrics"]["route_changes"] != switches):
            return done("invalid", "decision log, execution record and summary disagree")
        report["outcome"] = expected_outcome
        return done("verified", f"{len(records)} simulated decisions, {switches} route "
                                f"changes ({expected_outcome}); simulated, not measured")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return done("invalid", f"run is malformed: {error}")
