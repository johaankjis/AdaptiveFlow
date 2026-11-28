"""Reactive routing decision-log parsing, validation, and summarization (M3).

A *decision log* is a JSONL file with one ``mapleleaf.decision-log-v1``
record per reactive routing decision, mirrored by
``schemas/decision-log-v1.schema.json``.  This module validates records,
reads logs, and computes the M3 experiment metrics: route-change counts,
decision latency, and conventional-vs-reactive comparison rows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from mapleleaf.metrics import PHASE_IDS

SCHEMA_NAME = "mapleleaf.decision-log-v1"
ACTIONS = ("keep-route", "switch-route")

__all__ = [
    "DecisionLogError",
    "DecisionSummary",
    "SCHEMA_NAME",
    "compare_policies",
    "read_decision_log",
    "record_from_decision",
    "summarize_decisions",
    "validate_decision_record",
]


def record_from_decision(
    decision: Any,
    *,
    monotonic_s: float,
    timestamp_s: float,
    decision_latency_s: float,
    high_threshold: float,
    low_threshold: float,
) -> dict[str, Any]:
    """Convert one :class:`mapleleaf.reactive.RoutingDecision` into a
    ``mapleleaf.decision-log-v1`` record (the bridge between the pure
    policy module and the decision-log/metrics/figure pipeline)."""
    record = {
        "schema": SCHEMA_NAME,
        "policy_id": "reactive-congestion-v1",
        "timestamp_s": timestamp_s,
        "monotonic_s": monotonic_s,
        "action": decision.action,
        "route": list(decision.route),
        "previous_route": list(decision.previous_route),
        "trigger_link_id": decision.trigger_link_id,
        "trigger_utilization": decision.trigger_utilization,
        "high_threshold": high_threshold,
        "low_threshold": low_threshold,
        "decision_latency_s": decision_latency_s,
        "reason": decision.reason,
    }
    validate_decision_record(record)
    return record


class DecisionLogError(ValueError):
    """A decision-log record or file is malformed."""


def validate_decision_record(record: Any) -> None:
    """Validate one ``mapleleaf.decision-log-v1`` record (mirrors the JSON Schema)."""
    if not isinstance(record, Mapping):
        raise DecisionLogError("decision record must be a JSON object")
    required = (
        "schema", "policy_id", "timestamp_s", "monotonic_s", "action",
        "route", "previous_route", "trigger_link_id", "trigger_utilization",
        "high_threshold", "low_threshold", "decision_latency_s", "reason",
    )
    missing = [key for key in required if key not in record]
    if missing:
        raise DecisionLogError(f"decision record missing key(s): {', '.join(missing)}")
    unknown = sorted(set(record) - set(required))
    if unknown:
        raise DecisionLogError(f"decision record has unexpected key(s): {', '.join(unknown)}")
    if record["schema"] != SCHEMA_NAME:
        raise DecisionLogError(f"decision record schema must be {SCHEMA_NAME!r}")
    if not isinstance(record["policy_id"], str) or not record["policy_id"]:
        raise DecisionLogError("policy_id must be a non-empty string")
    if record["action"] not in ACTIONS:
        raise DecisionLogError(f"action must be one of {ACTIONS}")
    for key in ("route", "previous_route"):
        value = record[key]
        if not isinstance(value, list) or len(value) < 2 or not all(
            isinstance(node, str) and node for node in value
        ):
            raise DecisionLogError(f"{key} must be a list of at least two node ids")
    if not isinstance(record["monotonic_s"], (int, float)) or record["monotonic_s"] < 0:
        raise DecisionLogError("monotonic_s must be a non-negative number")
    for key in ("timestamp_s", "decision_latency_s"):
        if not isinstance(record[key], (int, float)):
            raise DecisionLogError(f"{key} must be a number")
    if record["decision_latency_s"] < 0:
        raise DecisionLogError("decision_latency_s must be >= 0")
    high, low = record["high_threshold"], record["low_threshold"]
    if not isinstance(high, (int, float)) or not (0 < high <= 1):
        raise DecisionLogError("high_threshold must be in (0, 1]")
    if not isinstance(low, (int, float)) or not (0 <= low <= 1) or low > high:
        raise DecisionLogError("low_threshold must be in [0, high_threshold]")
    if record["action"] == "switch-route":
        if not isinstance(record["trigger_link_id"], str) or not record["trigger_link_id"]:
            raise DecisionLogError("switch-route requires a trigger_link_id")
        if not isinstance(record["trigger_utilization"], (int, float)):
            raise DecisionLogError("switch-route requires a numeric trigger_utilization")
    if record["route"] == record["previous_route"] and record["action"] == "switch-route":
        raise DecisionLogError("switch-route must change the route")


@dataclass(frozen=True)
class DecisionSummary:
    """Aggregate metrics over one trial's decision records."""

    decision_count: int
    route_change_count: int
    switch_count: int
    keep_count: int
    route_changes: tuple[Mapping[str, Any], ...]
    first_change_s: float | None
    last_change_s: float | None
    mean_decision_latency_s: float | None


def read_decision_log(path: "str | Path") -> list[dict[str, Any]]:
    """Read and validate a JSONL decision log; one record per line."""
    records: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line_number, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DecisionLogError(f"line {line_number}: invalid JSON: {exc}") from exc
            try:
                validate_decision_record(record)
            except DecisionLogError as exc:
                raise DecisionLogError(f"line {line_number}: {exc}") from exc
            records.append(dict(record))
    return records


def summarize_decisions(records: Sequence[Mapping[str, Any]]) -> DecisionSummary:
    """Compute M3 experiment metrics from validated decision records."""
    if not records:
        return DecisionSummary(0, 0, 0, 0, (), None, None, None)
    switches = [r for r in records if r["action"] == "switch-route"]
    changes = [
        {
            "monotonic_s": r["monotonic_s"],
            "from": r["previous_route"],
            "to": r["route"],
            "trigger_link_id": r["trigger_link_id"],
            "trigger_utilization": r["trigger_utilization"],
            "decision_latency_s": r["decision_latency_s"],
        }
        for r in switches
    ]
    latencies = [r["decision_latency_s"] for r in records]
    return DecisionSummary(
        decision_count=len(records),
        route_change_count=len(switches),
        switch_count=len(switches),
        keep_count=len(records) - len(switches),
        route_changes=tuple(changes),
        first_change_s=switches[0]["monotonic_s"] if switches else None,
        last_change_s=switches[-1]["monotonic_s"] if switches else None,
        mean_decision_latency_s=sum(latencies) / len(latencies),
    )


def compare_policies(
    baseline_summary: Mapping[str, Any],
    reactive_summary: Mapping[str, Any],
    decision_summary: "DecisionSummary | None" = None,
) -> dict[str, Any]:
    """Conventional-vs-reactive comparison rows for one experiment.

    Both summaries must be ``mapleleaf.summary-v1`` documents; phase rows
    carry per-phase goodput/loss/RTT deltas.  Route-change metrics come
    from the decision summary (kept separate so baseline summaries need
    no schema changes).
    """
    rows: dict[str, Any] = {
        "phases": {},
        "route_change_count": None,
        "mean_decision_latency_s": None,
    }
    for phase_id in PHASE_IDS:
        base = baseline_summary["phases"][phase_id]
        react = reactive_summary["phases"][phase_id]
        rows["phases"][phase_id] = {
            "goodput_bps": {
                "conventional": base["aggregate"]["goodput_bps"],
                "reactive": react["aggregate"]["goodput_bps"],
            },
            "loss_pct": {
                "conventional": base["aggregate"]["loss_pct"],
                "reactive": react["aggregate"]["loss_pct"],
            },
            "rtt_avg_ms": {
                "conventional": base["probe_rtt"]["rtt_avg_ms"] if base["probe_rtt"] else None,
                "reactive": react["probe_rtt"]["rtt_avg_ms"] if react["probe_rtt"] else None,
            },
        }
    if decision_summary is not None:
        rows["route_change_count"] = decision_summary.route_change_count
        rows["mean_decision_latency_s"] = decision_summary.mean_decision_latency_s
    return rows
