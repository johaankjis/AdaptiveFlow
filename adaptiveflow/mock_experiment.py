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
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from mapleleaf.emulation_contracts import ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE
from mapleleaf.manifest import sha256_bytes, sha256_file, sha256_json
from mapleleaf.routing import shortest_path
from mapleleaf.topology import Topology, load_topology
from mapleleaf.workload import ENDPOINT_DST, ENDPOINT_SRC, generate_workload

from .network import FluidNetwork
from .queueing import FRAME_FACTOR, QueueingNetwork
from .simulator import simulate, summarize
from .study import ABLATIONS, POLICIES

__all__ = [
    "ARMS",
    "DOCUMENTS",
    "EVIDENCE_KIND",
    "EXECUTION_MODE",
    "MANIFEST_SCHEMA",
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

    Returns:
        ``{"configuration", "decision_log", "execution", "summary", "manifest",
        "output_dir"}``; ``summary`` is ``None`` only for a failed run.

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
    directory = Path(output_dir) if output_dir is not None else None
    if directory is not None and (directory.exists() or directory.is_symlink()):
        raise FileExistsError(f"mock output directory already exists: {directory}")
    topology_path = Path(topology_path)
    topology = load_topology(topology_path)
    workload = generate_workload(seed, bottleneck_bps=_bottleneck_bps(topology))
    demand, phases = _demand(workload, float(dt_s))
    run_id = run_id if run_id is not None else f"{policy_id}-seed{seed}"
    identity = {"policy_id": policy_id, "registered_arm": entry["registered_arm"]}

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

    recorder: _Recorder | None = None
    summary: dict[str, Any] | None = None
    try:
        network = QueueingNetwork(topology) if model == "queue" else FluidNetwork(topology)
        policy = entry["_factory"](network, topology)
        recorder = _Recorder(policy, policy_id, entry["registered_arm"])
        initial_route = list(recorder.current_route)
        result = simulate(network, recorder, demand, dt_s=float(dt_s),
                          switch_outage_s=float(switch_outage_s), measurement_noise=0.0, seed=0)
        switches = [r for r in recorder.records if r["action"] == "switch-route"]
        if ([r["time_s"] for r in switches] != [float(c["time_s"]) for c in result.changes]
                or len(result.steps) != len(demand) or len(recorder.records) != len(demand)):
            raise RuntimeError("recorded decisions disagree with the simulated execution")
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

    decision_log = recorder.records if recorder else []
    documents = {
        "configuration.json": _json_bytes(_json_native(configuration, "configuration")),
        "decision_log.jsonl": _jsonl_bytes(_json_native(decision_log, "decision_log")),
        "execution.json": _json_bytes(_json_native(execution, "execution")),
    }
    if summary is not None:
        documents["summary.json"] = _json_bytes(summary)
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "schema_version": 1,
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
    if failure is not None:
        raise MockExperimentError(f"simulated execution of {policy_id!r} failed: "
                                  f"{execution['error']}", out) from failure
    return out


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
        if manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("schema_version") != 1:
            return done("invalid", f"unsupported manifest schema {manifest.get('schema')!r}")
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
            if name not in DOCUMENTS:
                return done("invalid", f"unexpected manifest artifact {name!r}")
            try:
                data = (root / name).read_bytes()
            except FileNotFoundError:
                return done("missing", f"{name} is absent")
            if len(data) != artifact["size_bytes"] or sha256_bytes(data) != artifact["sha256"]:
                return done("invalid", f"fingerprint mismatch: {name}")
        for name in DOCUMENTS[:3]:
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
