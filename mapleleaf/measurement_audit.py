"""Read-only readiness checks for historical Mininet measurement artifacts."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import metrics
from .decision_log import read_decision_log
from .emulation_contracts import ROUTING_POLICY_CONVENTIONAL
from .manifest import read_manifest, sha256_file
from .topology import Topology
from .workload import read_workload

_NEEDS_CAPTURE = {
    "queue_occupancy": "No timestamped qdisc backlog samples are captured.",
    "queue_limits": "No recorded HTB class and netem configuration snapshot.",
    "packet_reordering": "No verified per-flow receiver reordering counts and denominators.",
    "route_transition_interruption": "No dense packet sequence trace aligned to rule application.",
}
_CHECKS = (
    "manifest", "trial", "link_counters", "goodput", "packet_loss", "rtt",
    "route_changes", "flow_mods", *_NEEDS_CAPTURE,
)
_COUNTERS = ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets", "rx_dropped", "tx_dropped")


class _Unverified(ValueError):
    """Evidence exists but cannot support the required conclusion."""


def _status(status: str, detail: str) -> dict[str, str]:
    return {"status": status, "detail": detail}


def _check(action: Callable[[], str]) -> dict[str, str]:
    try:
        return _status("verified", action())
    except FileNotFoundError as error:
        return _status("missing", str(error))
    except _Unverified as error:
        return _status("unverified", str(error))
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as error:
        return _status("invalid", str(error))


def _number(value: Any, minimum: float = 0, maximum: float = math.inf) -> bool:
    return (type(value) in (int, float) and math.isfinite(value)
            and minimum <= value <= maximum)


def _manifest(root: Path, summary: dict[str, Any]) -> str:
    document = read_manifest(root / "manifest.json")
    fields = ("experiment_id", "run_id", "trial_index")
    if (any(document[key] != summary[key] for key in fields)
            or document["topology"]["topology_id"] != summary["topology_id"]
            or document["policy"]["policy_id"] != summary["policy_id"]
            or document["workload"]["seed"] != summary["seed"]):
        raise ValueError("manifest identity does not match summary")
    if document.get("git_dirty"):
        raise _Unverified("manifest identifies a dirty source checkout")
    seen = set()
    for artifact in document["artifacts"]:
        parts = Path(artifact["path"]).parts
        if not parts or ".." in parts or not Path(artifact["path"]).name:
            raise ValueError(f"invalid manifest artifact path: {artifact['path']!r}")
        # Recorded paths may refer to a different checkout on Ubuntu.
        relative = Path(*parts[-2:]) if len(parts) > 1 and parts[-2] == "raw" else Path(parts[-1])
        path = root / relative
        if relative in seen or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"duplicate or external manifest artifact: {relative}")
        if path.stat().st_size != artifact["size_bytes"] or sha256_file(path) != artifact["sha256"]:
            raise ValueError(f"artifact fingerprint mismatch: {relative}")
        seen.add(relative)
    required = {Path(name) for name in ("summary.json", "workload.json", "route_plan.json")}
    required.update(path.relative_to(root) for path in (root / "raw").glob("*") if path.is_file())
    if required - seen:
        raise ValueError(f"manifest does not cover {sorted(map(str, required - seen))}")
    return f"Verified run identity and fingerprints for {len(seen)} files."


def _link_counters(path: Path, topology: Topology, phases: list[dict[str, Any]],
                   interval: float) -> str:
    links = {"-".join(sorted((link.a, link.b))): link for link in topology.links}
    previous: dict[tuple[str, str], dict[str, Any]] = {}
    windows: dict[tuple[str, str], tuple[float, float]] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        sample = json.loads(line)
        link_id = sample["link_id"]
        interface = sample["interface_name"]
        timestamp = sample["elapsed_s"]
        if (link_id not in links or not isinstance(interface, str) or not interface
                or not _number(timestamp)):
            raise ValueError(f"invalid link/interface/counter timestamp at line {line_number}")
        link = links[link_id]
        if (sample["capacity_bps"] != link.capacity_bps
                or sorted(sample["endpoints"]) != sorted((link.a, link.b))):
            raise ValueError(f"counter topology mismatch for {link_id} at line {line_number}")
        if any(type(sample[key]) is not int or sample[key] < 0 for key in _COUNTERS):
            raise ValueError(f"invalid cumulative counter for {link_id} at line {line_number}")
        key = (link_id, interface)
        if key in previous:
            old = previous[key]
            gap = timestamp - old["elapsed_s"]
            if gap <= 0.0 or gap > 2 * interval + 1e-9:
                raise ValueError(f"{link_id}/{interface}: invalid timestamp order or counter gap")
            if any(sample[name] < old[name] for name in _COUNTERS):
                raise ValueError(f"{link_id}/{interface}: cumulative counter reset")
            windows[key] = (windows[key][0], timestamp)
        else:
            windows[key] = (timestamp, timestamp)
        previous[key] = sample

    by_link = defaultdict(list)
    for (link_id, _), window in windows.items():
        by_link[link_id].append(window)
    for link_id in links:
        for phase in phases:
            if not any(start <= phase["start_s"] + 1e-9 and end >= phase["end_s"] - 1e-9
                       for start, end in by_link[link_id]):
                raise ValueError(f"{link_id}: incomplete counter coverage of {phase['phase_id']}")
    return f"All {len(links)} topology links cover each workload phase."


def _receiver(path: Path, metric: str) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("error"):
        raise ValueError(f"{path.name}: iperf3 did not produce a successful report")
    end = document.get("end")
    if isinstance(end, dict):
        receiver = end.get("sum_received")
        if isinstance(receiver, dict):
            return receiver
        receiver = end.get("sum")
        if isinstance(receiver, dict) and ("lost_percent" in receiver or "jitter_ms" in receiver):
            # iperf3's legacy UDP sum can mix receiver loss with sender
            # bytes. It does not establish receiver goodput.
            if metric == "goodput":
                raise _Unverified(f"{path.name}: legacy iperf3 sum does not establish receiver goodput")
            return receiver
    raise ValueError(f"{path.name}: no receiver-side iperf3 metrics")


def _check_flows(raw: Path, phases: list[dict[str, Any]], summary: dict[str, Any],
                 metric: str) -> str:
    count = 0
    for phase in phases:
        phase_id = phase["phase_id"]
        reported = summary["phases"][phase_id]
        expected = {flow["flow_id"]: flow["offered_rate_bps"] for flow in phase["flows"]}
        rows = {flow["flow_id"]: flow for flow in reported["flows"]}
        if (rows.keys() != expected.keys() or len(rows) != len(reported["flows"])
                or any(rows[key]["offered_rate_bps"] != rate for key, rate in expected.items())):
            raise ValueError(f"{phase_id}: summary flows do not match workload")
        values = []
        for flow_id, flow in rows.items():
            path = raw / f"iperf3_{phase_id}_{flow_id}.json"
            receiver = _receiver(path, metric)
            if metric == "goodput":
                value = receiver.get("bits_per_second")
                if value is None and _number(receiver.get("bytes")) and (
                        _number(receiver.get("seconds")) and receiver["seconds"] > 0):
                    value = receiver["bytes"] * 8 / receiver["seconds"]
                recorded, limit = flow["measured_goodput_bps"], math.inf
            else:
                value, recorded, limit = receiver.get("lost_percent"), flow["loss_pct"], 100.0
            if not _number(value, maximum=limit) or not _number(recorded, maximum=limit):
                raise ValueError(f"{path.name}: missing or invalid receiver {metric}")
            if not math.isclose(value, recorded, rel_tol=1e-9, abs_tol=1e-9):
                raise ValueError(f"{path.name}: receiver {metric} disagrees with summary")
            values.append(value)
            count += 1
        key = "goodput_bps" if metric == "goodput" else "loss_pct"
        aggregate = sum(values) if metric == "goodput" else sum(values) / len(values)
        if not _number(reported["aggregate"][key]) or not math.isclose(
                aggregate, reported["aggregate"][key], rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError(f"{phase_id}: incomplete or inconsistent {metric} aggregate")
    return f"Receiver {metric} agrees with the summary for all {count} phase/flow reports."


def _rtt(raw: Path, summary: dict[str, Any]) -> str:
    samples = metrics.parse_ping_output((raw / "ping.log").read_text(encoding="utf-8"))["samples"]
    if not samples or any(not _number(sample["rtt_ms"]) for sample in samples):
        raise ValueError("ping log lacks valid RTT replies")
    for phase, data in summary["phases"].items():
        probe = data["probe_rtt"]
        if not probe or not all(_number(probe[key]) for key in ("rtt_avg_ms", "rtt_p95_ms")):
            raise ValueError(f"{phase}: summary lacks mean or p95 RTT")
    if any(not _number(sample["timestamp_s"]) for sample in samples):
        raise _Unverified("Ping replies lack a complete set of valid timestamps.")
    raise _Unverified("Historical ping has reply times, but no persisted shared run-start anchor.")


def _flow_mods(path: Path, summary: dict[str, Any]) -> str:
    events = metrics.parse_controller_events_jsonl(path)
    if not events or any(not _number(event.monotonic_s) or not _number(event.timestamp_s)
                         for event in events):
        raise ValueError("controller log is empty or has invalid timestamps")
    if any(current.monotonic_s < past.monotonic_s for past, current in zip(events, events[1:])):
        raise ValueError("controller log monotonic timestamps run backward")
    count = sum(event.event_type in ("flow_mod_install", "flow_mod_remove") for event in events)
    if not count or count != summary["controller"]["total_rule_changes"]:
        raise ValueError("forwarding-rule event count is missing or disagrees with summary")
    return f"Verified {count} logged rule modifications. Dataplane application is unaudited."


def _route_changes(raw: Path, summary: dict[str, Any], flow_mods: dict[str, str]) -> str:
    if flow_mods["status"] != "verified":
        raise _Unverified("Route changes require valid controller events.")
    if summary["policy_id"] == ROUTING_POLICY_CONVENTIONAL:
        if not summary["controller"]["static_route_retained"] or (
                summary["controller"]["mid_trial_rule_changes"]):
            raise ValueError("conventional policy did not retain its static route")
        return "Controller and summary support a static route with no changes."
    records = read_decision_log(raw / "decision_log.jsonl")
    if not records:
        raise ValueError("decision log is empty")
    previous = -1.0
    for record in records:
        now = record["monotonic_s"]
        if not _number(now) or now <= previous or record["policy_id"] != summary["policy_id"]:
            raise ValueError("decision timestamps or policy identity are invalid")
        previous = now
    execution = summary.get("policy_execution")
    count = sum(record["action"] == "switch-route" for record in records)
    if (not execution or execution["route_change_count"] != count
            or execution["decision_record_count"] != len(records)):
        raise ValueError("decision log counts do not match summary policy execution")
    return f"Verified {count} logged route changes across {len(records)} decisions."


def audit_trial(run_dir: str | Path, topology: Topology) -> dict[str, Any]:
    """Check evidence completeness without changing inputs or asserting live readiness."""
    root = Path(run_dir)
    checks = {key: _status("unverified", "Trial identity and workload are required.") for key in _CHECKS}
    checks.update({key: _status("unavailable", detail) for key, detail in _NEEDS_CAPTURE.items()})
    result: dict[str, Any] = {
        "run_id": None, "source_execution_mode": None, "checks": checks, "ready": False,
    }
    try:
        summary = metrics.read_summary(root / "summary.json")
        result.update(run_id=summary["run_id"], source_execution_mode=summary["execution_mode"])
        workload = read_workload(root / "workload.json")
        if (summary["topology_id"] != topology.topology_id
                or summary["workload_id"] != workload["workload_id"]
                or summary["seed"] != workload["seed"]):
            raise ValueError("summary topology or workload identity mismatch")
    except FileNotFoundError as error:
        checks["trial"] = _status("missing", str(error))
        return result
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
        checks["trial"] = _status("invalid", str(error))
        return result
    execution = summary.get("policy_execution")
    teardown = summary["teardown"]
    if not teardown["clean"] or teardown["leftover_bridges"] or teardown["leftover_interfaces"]:
        checks["trial"] = _status("invalid", "Trial teardown was not clean.")
    elif execution and execution["configured_policy"] != summary["policy_id"]:
        checks["trial"] = _status("invalid", "Configured and reported policies differ.")
    elif not execution or not execution["execution_verified"]:
        checks["trial"] = _status("unverified", "Trial lacks verified policy execution.")
    else:
        checks["trial"] = _status("verified", "Summary and workload identity agree; teardown was clean.")

    raw = root / "raw"
    phases = workload["phases"]
    checks["manifest"] = _check(lambda: _manifest(root, summary))
    checks["link_counters"] = _check(lambda: _link_counters(
        raw / "link_counters.jsonl", topology, phases,
        summary["measurement_intervals"]["link_poll_interval_s"]))
    for metric in ("goodput", "packet_loss"):
        checks[metric] = _check(lambda: _check_flows(raw, phases, summary, metric))
    checks["rtt"] = _check(lambda: _rtt(raw, summary))
    checks["flow_mods"] = _check(lambda: _flow_mods(raw / "controller_events.jsonl", summary))
    checks["route_changes"] = _check(lambda: _route_changes(raw, summary, checks["flow_mods"]))
    result["ready"] = result["source_execution_mode"] == "live-mininet" and all(
        check["status"] == "verified" for check in checks.values())
    return result
