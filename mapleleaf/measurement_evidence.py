"""Offline validation of proposed synthetic instrumentation captures (M5C).

Overview
========

This module defines and validates ``mapleleaf.instrumentation-capture-v1``
and, additively (M5F), ``mapleleaf.instrumentation-capture-v2``, lean,
versioned, PROPOSED capture contracts covering the four evidence classes
the M5B readiness audit marked ``unavailable``: queue occupancy, queue
limits (HTB/netem configuration), receiver packet reordering, and
route-transition packet-delivery evidence.  A *capture document* is one
JSON object describing what a collector records during one trial.  This
module only VALIDATES such documents offline; it performs no collection
of its own.

Schema dispatch and provenance (M5F, additive)
==============================================

The validator dispatches on the document's ``schema`` key:

* ``mapleleaf.instrumentation-capture-v1`` — the frozen legacy contract.
  Its documents keep their original meaning and closed key set:
  ``capture_kind`` ``"synthetic"`` (an offline fixture, accepted with no
  source statement) or the M5E-era ``"measured"`` (accepted only with a
  caller-stated ``live-mininet`` source run).
* ``mapleleaf.instrumentation-capture-v2`` — the additive schema new
  collected captures use, mirroring
  ``schemas/instrumentation-capture-v2.schema.json``.  It adds exactly one
  key over v1, ``fixture_marker``, and agrees with the Python validation
  about kind and provenance:
  ``capture_kind`` ``"synthetic"`` names a MARKED synthetic live-format
  fixture: the ``fixture_marker`` (the run-relative marker file path,
  e.g. ``"capture/FIXTURE"``) is REQUIRED so the synthetic marker stays
  visible in every synthetic capture document, and the document takes NO
  ``source_execution_mode`` statement;
  ``capture_kind`` ``"measured"`` names an UNMARKED capture of a live run:
  the ``fixture_marker`` key is FORBIDDEN, the caller must state the
  source run's ``execution_mode`` is ``live-mininet``, and a model
  quantity can never be accepted as measured.  A marked fixture can never
  be measured, and an unmarked synthetic document is accepted only under
  the frozen legacy v1 schema.

Safety boundary
===============

* Standard library only; the module imports nothing outside the package
  and never touches the runner, controller, policy, Mininet, the network,
  physical interfaces, files, subprocesses or the historical audit
  (``mapleleaf.measurement_audit``).  ``validate_capture`` is pure: it
  reads its arguments and returns or raises, mutating nothing.
* The default ``capture_kind`` is ``"synthetic"``: the contract was scoped
  to offline SYNTHETIC FIXTURES at M5C and that behaviour is unchanged --
  every metric described by a synthetic capture document stays synthetic,
  the diagnostic summary labels them ``"synthetic"`` explicitly and never
  claims a measured, live or verified result.  M5E adds exactly one
  conditionally accepted kind, ``"measured"``: it is accepted ONLY when
  the caller explicitly states that the source run's ``execution_mode``
  is ``live-mininet`` (the ``source_execution_mode`` argument).  A model
  quantity (``reorder_exposed_pct``, queue-model delay, predictions, ...)
  can never be accepted as measured evidence: a measured document carrying
  any of the reserved model-quantity field names is rejected, and the
  synthetic and measured labels are kept strictly separated (a synthetic
  fixture document takes no source statement, a measured one requires it).
* Terminology: a transition's delivery evidence is a *packet delivery gap*
  -- the monotonic distance from the last successful delivery before rule
  application to the first delivery after it.  It is NOT a "true outage"
  and NOT an "install latency"; those words are deliberately absent from
  the contract.

Time model
==========

``start_anchor`` persists the shared wall/monotonic clock pair at run
start.  It is the ONLY time origin: probe observations carry raw wall
timestamps and queue/rule evidence carries raw monotonic timestamps, and
the validator converts each to seconds relative to run start by
subtracting the anchor.  NO ORIGIN IS EVER INFERRED from the recorded
data -- this is the gap the M5B audit found in historical ping evidence.
The wall and monotonic scales are never mixed: probe replies are placed in
workload phases via the wall anchor, while queue samples, transition
brackets and route rule events are aligned via the monotonic anchor.

Document reference (exact keys, types, units)
=============================================

Top level (closed key set; no defaults, no imputation -- every key is
required and unexpected keys are rejected):

``schema``
    ``"mapleleaf.instrumentation-capture-v1"`` (frozen legacy) or
    ``"mapleleaf.instrumentation-capture-v2"`` (the additive schema new
    collected captures use); see the schema dispatch above.
``capture_kind``
    ``"synthetic"`` (the fixture kind, accepted with no source statement)
    or ``"measured"`` (accepted ONLY when the caller passes
    ``source_execution_mode="live-mininet"``; a model quantity can never
    be accepted as measured).  Under v2, ``"synthetic"`` requires the
    ``fixture_marker`` and ``"measured"`` forbids it.
``fixture_marker``
    v2 only, additive: the run-relative marker file path (non-empty
    string, e.g. ``"capture/FIXTURE"``) that visibly marks the source run
    directory as a synthetic live-format fixture.  Required for
    ``capture_kind`` ``"synthetic"``, forbidden for ``"measured"``.
``workload_id``, ``seed``
    Workload identity echoed from the supplied validated workload; both
    must match it exactly.
``start_anchor``
    ``{"wall_time_s": finite number (unix epoch seconds),
       "monotonic_s": finite number >= 0 (raw monotonic clock)}``.
``probe_observations``
    Non-empty list of ``{"wall_time_s": finite number,
    "rtt_ms": finite number > 0}`` in strictly increasing wall order
    (a reply log).  Only successful replies are recorded; failed probes
    are omitted, never imputed.
``probe_rtt_by_phase``
    One entry per workload phase id: ``{"sample_count": integer >= 1,
    "rtt_mean_ms": finite number > 0, "rtt_p95_ms": finite number > 0}``.
    The validator recomputes all three from the observations assigned to
    the phase's half-open window ``[start_s, end_s)`` (start inclusive,
    end exclusive) relative to the wall anchor; the nearest-rank p95
    convention matches ``mapleleaf.metrics``.  Disagreement is rejected.
``queue_capture``
    ``{"sample_interval_s": finite number > 0,
       "queues": non-empty list of per-queue records}`` with one record
    per expected egress queue id, exactly:
    ``{"queue_id": non-empty string,
       "htb_rate_bps": integer >= 1 (HTB rate in bit/s),
       "netem_limit_packets": integer >= 1 (netem queue limit in packets),
       "occupancy_samples": non-empty list of
       {"monotonic_s": finite number >= 0,
        "backlog_bytes": integer >= 0,
        "backlog_packets": integer >= 0}}``.
    Samples must be strictly chronological, consecutive gaps must not
    exceed twice the declared ``sample_interval_s``, and the sample span
    must cover every workload phase window. Synthetic backlog packets
    must fit within the declared netem limit. Missing, duplicate or
    unexpected queue ids are rejected.
``reordering_by_phase``
    One entry per workload phase id:
    ``{"flows": {flow_id: {"received_packets": integer >= 0,
                           "out_of_order_packets": integer >= 0}},
      "out_of_order_pct": finite number in [0, 100]}``.
    The (phase, flow) key set must be exactly the planned workload set;
    counts are real integers with ``0 <= out_of_order <= received`` and
    must be written explicitly (a zero is an explicit ``0``, never an
    omitted key).  Each aggregated phase needs a positive received
    denominator, and ``out_of_order_pct`` must equal the aggregated ratio
    ``sum(out_of_order) / sum(received) * 100`` -- an unweighted mean of
    per-flow percentages is rejected.
``transitions``
    List with exactly the expected transition ids, each once:
    ``{"transition_id": non-empty string,
       "rule_applied_monotonic_s": finite number >= 0,
       "last_delivery_before_monotonic_s": finite number >= 0,
       "first_delivery_after_monotonic_s": finite number >= 0,
       "packet_delivery_gap_ms": finite number >= 0}``.
    The monotonic clock order must be strictly
    ``last_delivery_before < rule_applied < first_delivery_after``
    (all relative to the monotonic anchor), and ``packet_delivery_gap_ms``
    must equal ``(first_after - last_before) * 1000``.  Records are keyed
    by identity and may appear in any list order.
``route_rule_events``
    Non-empty chronological list (strictly increasing monotonic times) of
    ``{"monotonic_s": finite number >= 0,
       "event_type": one of "route-add" | "route-change" | "route-remove"
                     | "table-miss" | "other"}``.
    Events are separated into trial stages by monotonic time against the
    run clock: *initial* is at or before the start anchor, *mid-trial*
    is ``(0, trial_duration_s)`` in elapsed seconds, and *teardown*
    is at or after ``trial_duration_s``.  Route-carrying entries (the
    three route operations) are distinguished from ``table-miss`` and
    ``other`` entries by stage, and at least one initial route-add is
    required.

Validation rules
================

(1) Anchor and probes: shared wall/monotonic start anchor; wall-timestamped
    probe replies with positive finite RTT ms; at least one reply inside
    each half-open phase window; claimed mean / nearest-rank p95 / sample
    count must agree with recomputation; no origin inference.
(2) Queues: per expected egress queue, HTB rate in bit/s and netem limit
    in packets as strict integers; strictly chronological occupancy
    samples in bytes and packets; bounded gaps from the declared sample
    interval; phase-window coverage; no missing, duplicate or overshoot
    queues.
(3) Reordering: exact planned (phase, flow) set; real integer counts with
    ``0 <= out_of_order <= received``; explicit zeros; positive aggregated
    received denominator per phase; aggregate ratio
    ``sum(out_of_order)/sum(received)*100`` required, unweighted per-flow
    means rejected.
(4) Transitions: packet delivery gap measured on the monotonic scale from
    the last delivery before rule application to the first delivery after
    it, with strict finite clock order; each expected transition id
    present exactly once.
(5) Route rule events: strict chronology; closed event-type vocabulary;
    initial / mid-trial / teardown stage separation against the workload
    timeline; route-carrying entries distinguished from table-miss and
    other entries.

``validate_capture`` raises :class:`CaptureValidationError` (a
:class:`ValueError`) with a contextual message naming the offending
document path for malformed, incomplete or inconsistent input.  A document
that passes returns the JSON-native diagnostic summary described in the
``validate_capture`` docstring.  The JSON Schemas in
``schemas/instrumentation-capture-v1.schema.json`` (frozen) and
``schemas/instrumentation-capture-v2.schema.json`` (additive, the schema
new collected captures use) mirror the structural rules, including the
v2 kind/provenance agreement (synthetic requires ``fixture_marker``,
measured forbids it); the cross-field consistency rules (set equality
with the external plans, recomputed statistics, chronology) are enforced
by this module offline only.
"""

from __future__ import annotations

import math
from typing import Any, NoReturn

from .numeric import sequential_float_sum
from .workload import WorkloadValidationError, validate_workload

__all__ = [
    "CaptureValidationError",
    "CAPTURE_KIND",
    "CAPTURE_KINDS",
    "ENTRY_KINDS",
    "EVENT_STAGES",
    "FIXTURE_MARKER_KEY",
    "MEASURED_KIND",
    "MEASURED_METRICS_LABEL",
    "METRICS_LABEL",
    "MODEL_QUANTITY_FIELDS",
    "ROUTE_CARRYING_EVENT_TYPES",
    "ROUTE_EVENT_TYPES",
    "SCHEMA_NAME",
    "SCHEMA_NAME_V2",
    "SCHEMA_NAME_V3",
    "SOURCE_EXECUTION_MODE_LIVE",
    "SUPPORTED_SCHEMAS",
    "validate_capture",
]

#: The frozen legacy capture schema (M5C fixtures, M5E measured documents).
#: Its documents keep their original meaning and closed key set.
SCHEMA_NAME = "mapleleaf.instrumentation-capture-v1"
CAPTURE_KIND = "synthetic"
METRICS_LABEL = "synthetic"

#: M5F addition: the additive schema new collected captures use
#: (``mapleleaf.instrumentation-capture-v2``).  It documents both
#: provenance kinds and the additive ``fixture_marker`` key, mirroring
#: ``schemas/instrumentation-capture-v2.schema.json``:
#:
#: * ``capture_kind`` ``"synthetic"`` names a marked synthetic live-format
#:   fixture: the ``fixture_marker`` key (the run-relative marker file path,
#:   e.g. ``"capture/FIXTURE"``) is REQUIRED so the marker stays visible in
#:   every synthetic capture document, and the document is validated with
#:   NO ``source_execution_mode`` statement.
#: * ``capture_kind`` ``"measured"`` names an unmarked capture of a live
#:   run: the ``fixture_marker`` key is FORBIDDEN and the caller must state
#:   the source run's ``execution_mode`` is ``live-mininet``.  A marked
#:   fixture can never be measured.
SCHEMA_NAME_V2 = "mapleleaf.instrumentation-capture-v2"
#: M6A.1 addition: the additive v3 schema.  It carries everything v2
#: documents carry, plus exactly one additive key ``m6a1_diagnostics``
#: (first-switch phase, controller-poll summary with post-end teardown
#: notes, per-phase probe coverage and lost replies, duplicate-reply
#: accounting, receiver flow metrics, the trial-end-censored transition
#: ids, the per-phase reverse-path asymmetry of amendment 6.4 and the
#: optional controller-CPU summary), mirroring
#: ``schemas/instrumentation-capture-v3.schema.json``.
SCHEMA_NAME_V3 = "mapleleaf.instrumentation-capture-v3"
SUPPORTED_SCHEMAS = (SCHEMA_NAME, SCHEMA_NAME_V2, SCHEMA_NAME_V3)
FIXTURE_MARKER_KEY = "fixture_marker"

#: M5E addition: the single conditionally accepted non-synthetic kind.
#: "measured" is accepted only when the caller states the source run's
#: ``execution_mode`` is ``live-mininet`` (never for a model quantity).
MEASURED_KIND = "measured"
MEASURED_METRICS_LABEL = "measured"
CAPTURE_KINDS = (CAPTURE_KIND, MEASURED_KIND)
SOURCE_EXECUTION_MODE_LIVE = "live-mininet"

#: Reserved model-quantity field names.  A capture document that carries
#: any of these keys can never be accepted as measured evidence: they are
#: simulator/queueing-model outputs, not readings from a live run.
MODEL_QUANTITY_FIELDS = (
    "reorder_exposed_pct",
    "reorder_exposure",
    "queue_model_delay_ms",
    "queue_model_delay_s",
    "prediction",
    "predictions",
)

ROUTE_CARRYING_EVENT_TYPES = ("route-add", "route-change", "route-remove")
ROUTE_EVENT_TYPES = (*ROUTE_CARRYING_EVENT_TYPES, "table-miss", "other")
EVENT_STAGES = ("initial", "mid-trial", "teardown")
ENTRY_KINDS = ("route-carrying", "table-miss", "other")

_EPS = 1e-9
_ISCLOSE = {"rel_tol": 1e-9, "abs_tol": 1e-9}

_DOCUMENT_KEYS = (
    "schema",
    "capture_kind",
    "workload_id",
    "seed",
    "start_anchor",
    "probe_observations",
    "probe_rtt_by_phase",
    "queue_capture",
    "reordering_by_phase",
    "transitions",
    "route_rule_events",
)
#: v2 adds exactly one key over the frozen v1 set: the additive
#: ``fixture_marker`` provenance key (required for synthetic documents,
#: forbidden for measured ones; the presence rule is enforced with the
#: provenance dispatch below, not as a plain missing-key check).
_DOCUMENT_KEYS_V2 = (*_DOCUMENT_KEYS, FIXTURE_MARKER_KEY)
#: v3 (M6A.1) adds exactly one key over v2: the additive
#: ``m6a1_diagnostics`` block (required under v3).
_DOCUMENT_KEYS_V3 = (*_DOCUMENT_KEYS_V2, "m6a1_diagnostics")
_ANCHOR_KEYS = ("wall_time_s", "monotonic_s")
_PROBE_OBSERVATION_KEYS = ("wall_time_s", "rtt_ms")
_PROBE_PHASE_SUMMARY_KEYS = ("sample_count", "rtt_mean_ms", "rtt_p95_ms")
_QUEUE_CAPTURE_KEYS = ("sample_interval_s", "queues")
_QUEUE_KEYS = ("queue_id", "htb_rate_bps", "netem_limit_packets", "occupancy_samples")
_OCCUPANCY_SAMPLE_KEYS = ("monotonic_s", "backlog_bytes", "backlog_packets")
_REORDERING_PHASE_KEYS = ("flows", "out_of_order_pct")
_REORDERING_FLOW_KEYS = ("received_packets", "out_of_order_packets")
_TRANSITION_KEYS = (
    "transition_id",
    "rule_applied_monotonic_s",
    "last_delivery_before_monotonic_s",
    "first_delivery_after_monotonic_s",
    "packet_delivery_gap_ms",
)
_ROUTE_EVENT_KEYS = ("monotonic_s", "event_type")


class CaptureValidationError(ValueError):
    """A capture document failed ``mapleleaf.instrumentation-capture-v1`` validation."""


def _fail(message: str) -> NoReturn:
    raise CaptureValidationError(message)


def _type_name(value: Any) -> str:
    return type(value).__name__


def _require_mapping(value: Any, label: str) -> None:
    if not isinstance(value, dict):
        _fail(f"{label} must be a JSON object, got {_type_name(value)}")
    if not all(isinstance(key, str) for key in value):
        _fail(f"{label} keys must be strings")


def _require_keys(block: dict[str, Any], label: str, keys: tuple[str, ...]) -> None:
    missing = [key for key in keys if key not in block]
    if missing:
        _fail(f"{label} is missing required key(s): {', '.join(missing)}")
    unknown = sorted(set(block) - set(keys))
    if unknown:
        _fail(f"{label} contains unexpected key(s): {', '.join(unknown)}")


def _require_str(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value:
        _fail(f"{label} must be a non-empty string, got {value!r}")


def _require_int(
    value: Any,
    label: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(f"{label} must be an integer, got {_type_name(value)}")
    if minimum is not None and value < minimum:
        _fail(f"{label} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        _fail(f"{label} must be <= {maximum}, got {value}")


def _require_number(
    value: Any,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    exclusive_minimum: float | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(f"{label} must be a number, got {_type_name(value)}")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        _fail(f"{label} must be a finite number, got {value!r}")
    if minimum is not None and value < minimum:
        _fail(f"{label} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        _fail(f"{label} must be <= {maximum}, got {value}")
    if exclusive_minimum is not None and value <= exclusive_minimum:
        _fail(f"{label} must be > {exclusive_minimum}, got {value}")


def _require_id_collection(value: Any, name: str, *, allow_empty: bool) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        _fail(
            f"{name} must be a list, tuple or set of identifier strings, "
            f"got {_type_name(value)}"
        )
    ids = list(value)
    if not ids and not allow_empty:
        _fail(f"{name} must contain at least one identifier")
    seen: set[str] = set()
    for position, item in enumerate(ids):
        if not isinstance(item, str) or not item:
            _fail(f"{name}[{position}] must be a non-empty string, got {item!r}")
        if item in seen:
            _fail(f"{name} contains duplicate identifier {item!r}")
        seen.add(item)
    return ids


def _nearest_rank_p95(values: list[float]) -> float:
    """Nearest-rank 95th percentile (same convention as ``mapleleaf.metrics``)."""
    ordered = sorted(values)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[rank - 1]


def _reject_model_quantities(value: Any, label: str) -> None:
    """Reject reserved model-quantity fields anywhere in a measured document.

    Model outputs (reorder exposure, queue-model delay, predictions) are
    simulated quantities; they can never be accepted as measured evidence,
    so a measured capture document must not carry any of the reserved
    field names at any nesting depth.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if key in MODEL_QUANTITY_FIELDS:
                _fail(
                    f"{label} contains the model quantity {key!r}; model "
                    f"outputs such as reorder exposure, queue-model delay "
                    f"and predictions can never be accepted as measured "
                    f"evidence"
                )
            _reject_model_quantities(item, f"{label}[{key!r}]")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_model_quantities(item, f"{label}[{index}]")


def _validate_start_anchor(document: dict[str, Any]) -> dict[str, Any]:
    anchor = document["start_anchor"]
    label = "capture document start_anchor"
    _require_mapping(anchor, label)
    _require_keys(anchor, label, _ANCHOR_KEYS)
    _require_number(anchor["wall_time_s"], f"{label}.wall_time_s")
    _require_number(anchor["monotonic_s"], f"{label}.monotonic_s", minimum=0)
    return anchor


def _validate_probe_observations(
    anchor: dict[str, Any], phases: list[dict[str, Any]], observations: Any
) -> dict[str, list[float]]:
    label = "capture document probe_observations"
    if not isinstance(observations, list):
        _fail(f"{label} must be a list, got {_type_name(observations)}")
    per_phase: dict[str, list[float]] = {phase["phase_id"]: [] for phase in phases}
    previous_wall: float | None = None
    for index, observation in enumerate(observations):
        entry_label = f"{label}[{index}]"
        _require_mapping(observation, entry_label)
        _require_keys(observation, entry_label, _PROBE_OBSERVATION_KEYS)
        _require_number(observation["wall_time_s"], f"{entry_label}.wall_time_s")
        _require_number(observation["rtt_ms"], f"{entry_label}.rtt_ms", exclusive_minimum=0.0)
        wall = observation["wall_time_s"]
        if previous_wall is not None and wall <= previous_wall:
            _fail(
                f"{entry_label}.wall_time_s must strictly increase: a probe reply "
                f"log cannot run backward"
            )
        previous_wall = wall
        relative_s = wall - anchor["wall_time_s"]
        if relative_s < -_EPS:
            _fail(
                f"{entry_label}.wall_time_s precedes the start anchor; no time "
                f"origin is inferred from probe data"
            )
        for phase in phases:
            if phase["start_s"] <= relative_s < phase["end_s"]:
                per_phase[phase["phase_id"]].append(observation["rtt_ms"])
                break
    for phase in phases:
        if not per_phase[phase["phase_id"]]:
            _fail(
                f"{label}: no probe reply falls inside phase {phase['phase_id']!r} "
                f"half-open window [{phase['start_s']}, {phase['end_s']}) relative "
                f"to the start anchor"
            )
    return per_phase


def _validate_probe_summary(
    phases: list[dict[str, Any]],
    per_phase: dict[str, list[float]],
    summary: Any,
) -> None:
    label = "capture document probe_rtt_by_phase"
    _require_mapping(summary, label)
    expected_ids = [phase["phase_id"] for phase in phases]
    missing = [phase_id for phase_id in expected_ids if phase_id not in summary]
    unknown = sorted(set(summary) - set(expected_ids))
    if missing or unknown:
        _fail(
            f"{label} keys must be exactly the workload phase ids; "
            f"missing: {missing}, unexpected: {unknown}"
        )
    for phase in phases:
        phase_id = phase["phase_id"]
        entry = summary[phase_id]
        entry_label = f"{label}[{phase_id!r}]"
        _require_mapping(entry, entry_label)
        _require_keys(entry, entry_label, _PROBE_PHASE_SUMMARY_KEYS)
        rtts = per_phase[phase_id]
        _require_int(entry["sample_count"], f"{entry_label}.sample_count", minimum=1)
        if entry["sample_count"] != len(rtts):
            _fail(
                f"{entry_label}.sample_count ({entry['sample_count']}) disagrees "
                f"with the {len(rtts)} probe replies assigned to the half-open "
                f"phase window"
            )
        mean = sequential_float_sum(rtt / len(rtts) for rtt in rtts)
        _require_number(entry["rtt_mean_ms"], f"{entry_label}.rtt_mean_ms", exclusive_minimum=0.0)
        if not math.isclose(entry["rtt_mean_ms"], mean, **_ISCLOSE):
            _fail(
                f"{entry_label}.rtt_mean_ms ({entry['rtt_mean_ms']}) disagrees with "
                f"the mean of the phase's probe replies ({mean})"
            )
        p95 = _nearest_rank_p95(rtts)
        _require_number(entry["rtt_p95_ms"], f"{entry_label}.rtt_p95_ms", exclusive_minimum=0.0)
        if not math.isclose(entry["rtt_p95_ms"], p95, **_ISCLOSE):
            _fail(
                f"{entry_label}.rtt_p95_ms ({entry['rtt_p95_ms']}) disagrees with "
                f"the nearest-rank p95 of the phase's probe replies ({p95})"
            )


def _validate_queue_capture(
    anchor: dict[str, Any],
    phases: list[dict[str, Any]],
    required_queue_ids: list[str],
    capture: Any,
) -> tuple[list[str], Any, dict[str, int]]:
    label = "capture document queue_capture"
    _require_mapping(capture, label)
    _require_keys(capture, label, _QUEUE_CAPTURE_KEYS)
    _require_number(
        capture["sample_interval_s"], f"{label}.sample_interval_s", exclusive_minimum=0.0
    )
    interval = capture["sample_interval_s"]
    queues = capture["queues"]
    if not isinstance(queues, list):
        _fail(f"{label}.queues must be a list, got {_type_name(queues)}")
    queue_ids: list[str] = []
    for index, queue in enumerate(queues):
        entry_label = f"{label}.queues[{index}]"
        _require_mapping(queue, entry_label)
        _require_keys(queue, entry_label, _QUEUE_KEYS)
        _require_str(queue["queue_id"], f"{entry_label}.queue_id")
        queue_ids.append(queue["queue_id"])
    duplicates: list[str] = []
    seen: set[str] = set()
    for queue_id in queue_ids:
        if queue_id in seen and queue_id not in duplicates:
            duplicates.append(queue_id)
        seen.add(queue_id)
    missing = sorted(set(required_queue_ids) - set(queue_ids))
    unexpected = sorted(set(queue_ids) - set(required_queue_ids))
    if duplicates or missing or unexpected:
        problems = []
        if duplicates:
            problems.append(f"duplicate queue id(s): {sorted(duplicates)}")
        if missing:
            problems.append(f"missing queue id(s): {missing}")
        if unexpected:
            problems.append(f"unexpected overshoot queue id(s): {unexpected}")
        _fail(
            f"{label}.queues must match the required egress queue ids exactly; "
            f"{'; '.join(problems)}"
        )
    sample_counts: dict[str, int] = {}
    for index, queue in enumerate(queues):
        entry_label = f"{label}.queues[{index}]"
        _require_int(queue["htb_rate_bps"], f"{entry_label}.htb_rate_bps", minimum=1)
        _require_int(queue["netem_limit_packets"], f"{entry_label}.netem_limit_packets", minimum=1)
        samples = queue["occupancy_samples"]
        if not isinstance(samples, list) or not samples:
            _fail(
                f"{entry_label}.occupancy_samples must be a non-empty list, "
                f"got {_type_name(samples)}"
            )
        previous_relative: float | None = None
        for position, sample in enumerate(samples):
            sample_label = f"{entry_label}.occupancy_samples[{position}]"
            _require_mapping(sample, sample_label)
            _require_keys(sample, sample_label, _OCCUPANCY_SAMPLE_KEYS)
            _require_number(sample["monotonic_s"], f"{sample_label}.monotonic_s", minimum=0)
            _require_int(sample["backlog_bytes"], f"{sample_label}.backlog_bytes", minimum=0)
            _require_int(sample["backlog_packets"], f"{sample_label}.backlog_packets", minimum=0)
            if sample["backlog_packets"] > queue["netem_limit_packets"]:
                _fail(f"{sample_label}.backlog_packets exceeds the declared netem_limit_packets")
            relative_s = sample["monotonic_s"] - anchor["monotonic_s"]
            if relative_s < -_EPS:
                _fail(
                    f"{sample_label}.monotonic_s precedes the start anchor; no "
                    f"time origin is inferred from occupancy samples"
                )
            if previous_relative is not None:
                gap = relative_s - previous_relative
                if gap <= 0.0:
                    _fail(
                        f"{entry_label}: occupancy samples must be strictly "
                        f"chronological; sample {position} does not follow the "
                        f"previous sample"
                    )
                if gap > 2 * interval + _EPS:
                    _fail(
                        f"{entry_label}: occupancy sample gap {gap}s exceeds twice "
                        f"the declared sample_interval_s {interval}s"
                    )
            previous_relative = relative_s
        first = samples[0]["monotonic_s"] - anchor["monotonic_s"]
        last = samples[-1]["monotonic_s"] - anchor["monotonic_s"]
        for phase in phases:
            if not (first <= phase["start_s"] + _EPS and last >= phase["end_s"] - _EPS):
                _fail(
                    f"{entry_label}: occupancy sample span [{first}s, {last}s] does "
                    f"not cover phase {phase['phase_id']!r} window "
                    f"[{phase['start_s']}, {phase['end_s']})"
                )
        sample_counts[queue["queue_id"]] = len(samples)
    return sorted(set(queue_ids)), interval, sample_counts


def _validate_reordering(
    phases: list[dict[str, Any]], by_phase: Any
) -> tuple[dict[str, Any], dict[str, int]]:
    label = "capture document reordering_by_phase"
    _require_mapping(by_phase, label)
    expected_ids = [phase["phase_id"] for phase in phases]
    missing = [phase_id for phase_id in expected_ids if phase_id not in by_phase]
    unknown = sorted(set(by_phase) - set(expected_ids))
    if missing or unknown:
        _fail(
            f"{label} keys must be exactly the workload phase ids; "
            f"missing: {missing}, unexpected: {unknown}"
        )
    pct_by_phase: dict[str, Any] = {}
    received_by_phase: dict[str, int] = {}
    for phase in phases:
        phase_id = phase["phase_id"]
        entry = by_phase[phase_id]
        entry_label = f"{label}[{phase_id!r}]"
        _require_mapping(entry, entry_label)
        _require_keys(entry, entry_label, _REORDERING_PHASE_KEYS)
        flows = entry["flows"]
        _require_mapping(flows, f"{entry_label}.flows")
        planned = [flow["flow_id"] for flow in phase["flows"]]
        missing_flows = [flow_id for flow_id in planned if flow_id not in flows]
        unknown_flows = sorted(set(flows) - set(planned))
        if missing_flows or unknown_flows:
            _fail(
                f"{entry_label}.flows keys must be exactly the planned (phase, "
                f"flow) set; missing: {missing_flows}, unexpected: {unknown_flows}"
            )
        received_total = 0
        out_total = 0
        for flow_id in planned:
            counts = flows[flow_id]
            counts_label = f"{entry_label}.flows[{flow_id!r}]"
            _require_mapping(counts, counts_label)
            _require_keys(counts, counts_label, _REORDERING_FLOW_KEYS)
            received = counts["received_packets"]
            out_of_order = counts["out_of_order_packets"]
            _require_int(received, f"{counts_label}.received_packets", minimum=0)
            _require_int(out_of_order, f"{counts_label}.out_of_order_packets", minimum=0)
            if out_of_order > received:
                _fail(
                    f"{counts_label}: out_of_order_packets ({out_of_order}) exceeds "
                    f"received_packets ({received}); counts must satisfy "
                    f"0 <= out_of_order <= received"
                )
            received_total += received
            out_total += out_of_order
        if received_total <= 0:
            _fail(
                f"{entry_label}: aggregated received_packets over the planned "
                f"flows must be positive, got {received_total}"
            )
        weighted_pct = (out_total / received_total) * 100.0
        _require_number(
            entry["out_of_order_pct"],
            f"{entry_label}.out_of_order_pct",
            minimum=0.0,
            maximum=100.0,
        )
        if not math.isclose(entry["out_of_order_pct"], weighted_pct, **_ISCLOSE):
            _fail(
                f"{entry_label}.out_of_order_pct ({entry['out_of_order_pct']}) must "
                f"equal the aggregated ratio sum(out_of_order)/sum(received)*100 = "
                f"{weighted_pct}; an unweighted per-flow mean is not the aggregate "
                f"ratio"
            )
        pct_by_phase[phase_id] = entry["out_of_order_pct"]
        received_by_phase[phase_id] = received_total
    return pct_by_phase, received_by_phase


def _validate_transitions(
    anchor: dict[str, Any],
    trial_duration: float,
    expected_ids: list[str],
    transitions: Any,
    *,
    grace_s: float = 0.0,
) -> dict[str, Any]:
    label = "capture document transitions"
    if not isinstance(transitions, list):
        _fail(f"{label} must be a list, got {_type_name(transitions)}")
    gaps: dict[str, Any] = {}
    for index, transition in enumerate(transitions):
        entry_label = f"{label}[{index}]"
        _require_mapping(transition, entry_label)
        _require_keys(transition, entry_label, _TRANSITION_KEYS)
        _require_str(transition["transition_id"], f"{entry_label}.transition_id")
        transition_id = transition["transition_id"]
        if transition_id in gaps:
            _fail(
                f"{entry_label}: transition_id {transition_id!r} appears more than "
                f"once; each expected transition must be recorded exactly once"
            )
        for key in (
            "rule_applied_monotonic_s",
            "last_delivery_before_monotonic_s",
            "first_delivery_after_monotonic_s",
        ):
            _require_number(transition[key], f"{entry_label}.{key}", minimum=0)
        before = transition["last_delivery_before_monotonic_s"]
        applied = transition["rule_applied_monotonic_s"]
        after = transition["first_delivery_after_monotonic_s"]
        if before - anchor["monotonic_s"] < -_EPS:
            _fail(
                f"{entry_label}: bracketing delivery times precede the start "
                f"anchor; no time origin is inferred from transition data"
            )
        if not before < applied < after:
            _fail(
                f"{entry_label}: the packet delivery gap requires strict "
                f"monotonic clock order last_delivery_before_monotonic_s "
                f"({before}) < rule_applied_monotonic_s ({applied}) < "
                f"first_delivery_after_monotonic_s ({after})"
            )
        # The strict upper bound keeps the frozen v1/v2 boundary exactly:
        # an application AT trial_duration_s is outside the trial.  Only
        # a declared grace (M6A.1) extends the window, and then strictly.
        if not 0 < applied - anchor["monotonic_s"] < trial_duration + grace_s:
            _fail(
                f"{entry_label}.rule_applied_monotonic_s is outside the trial"
                + (f" even with the declared {grace_s}s completion grace" if grace_s > 0.0 else "")
            )
        gap_ms = (after - before) * 1000.0
        _require_number(
            transition["packet_delivery_gap_ms"],
            f"{entry_label}.packet_delivery_gap_ms",
            minimum=0.0,
        )
        if not math.isclose(transition["packet_delivery_gap_ms"], gap_ms, **_ISCLOSE):
            _fail(
                f"{entry_label}.packet_delivery_gap_ms "
                f"({transition['packet_delivery_gap_ms']}) disagrees with the "
                f"monotonic clock difference ({gap_ms})"
            )
        gaps[transition["transition_id"]] = transition["packet_delivery_gap_ms"]
    missing = sorted(set(expected_ids) - set(gaps))
    unexpected = sorted(set(gaps) - set(expected_ids))
    if missing or unexpected:
        problems = []
        if missing:
            problems.append(f"missing: {missing}")
        if unexpected:
            problems.append(f"unexpected: {unexpected}")
        _fail(
            f"{label} must contain each expected transition id exactly once; "
            f"{'; '.join(problems)}"
        )
    return gaps


#: First-switch-phase vocabulary (amendment 6.5).
FIRST_SWITCH_PHASES = ("none", "uncongested", "congested", "inter-phase")
#: M6A.1 diagnostics keys (review fixes): the phase-1 set plus the additive
#: review keys -- ``censored_transitions`` (transition ids whose delivery
#: gap was right-censored by the trial end), ``reverse_path_asymmetry``
#: (amendment 6.4) and ``controller_cpu`` (the optional
#: ``capture/controller_cpu.json`` record's summary, null when absent).
_M6A1_KEYS = (
    "first_switch_phase",
    "controller_poll",
    "probe_coverage",
    "duplicate_replies",
    "receiver_flow_metrics",
    "censored_transitions",
    "reverse_path_asymmetry",
    "controller_cpu",
)
_POLL_SUMMARY_KEYS = (
    "poll_count",
    "nominal_interval_s",
    "error_polls",
    "max_interval_s",
    "mean_interval_s",
    "span",
    "teardown_notes",
)
_PROBE_COVERAGE_KEYS = ("expected_replies", "received_replies", "lost_replies")
_FLOW_METRIC_KEYS = ("goodput_bps", "loss_pct")
_REVERSE_ASYMMETRY_KEYS = ("forward_bytes", "reverse_bytes", "reverse_forward_ratio")
_CONTROLLER_CPU_KEYS = ("cpu_seconds", "elapsed_s", "cpu_fraction")


def _validate_m6a1_diagnostics(
    phases: list[dict[str, Any]], diagnostics: Any
) -> None:
    """Validate the additive M6A.1 diagnostics block of a v3 document."""
    label = "capture document m6a1_diagnostics"
    _require_mapping(diagnostics, label)
    _require_keys(diagnostics, label, _M6A1_KEYS)
    first_switch_phase = diagnostics["first_switch_phase"]
    if first_switch_phase not in FIRST_SWITCH_PHASES:
        _fail(
            f"{label}.first_switch_phase must be one of {FIRST_SWITCH_PHASES}, "
            f"got {first_switch_phase!r}"
        )
    poll = diagnostics["controller_poll"]
    if poll is not None:
        entry_label = f"{label}.controller_poll"
        _require_mapping(poll, entry_label)
        _require_keys(poll, entry_label, _POLL_SUMMARY_KEYS)
        _require_int(poll["poll_count"], f"{entry_label}.poll_count", minimum=1)
        _require_number(poll["nominal_interval_s"], f"{entry_label}.nominal_interval_s", exclusive_minimum=0.0)
        _require_int(poll["error_polls"], f"{entry_label}.error_polls", minimum=0)
        for key in ("max_interval_s", "mean_interval_s"):
            if poll[key] is not None:
                _require_number(poll[key], f"{entry_label}.{key}", exclusive_minimum=0.0)
        span = poll["span"]
        if not isinstance(span, list) or len(span) != 2:
            _fail(f"{entry_label}.span must be a two-element list")
        for index, value in enumerate(span):
            _require_number(value, f"{entry_label}.span[{index}]")
        # Post-end teardown notes: non-blocking diagnostics the collector
        # records for error polls, gaps and missing interfaces whose
        # monotonic time is after the trial end.
        notes = poll["teardown_notes"]
        if not isinstance(notes, list):
            _fail(f"{entry_label}.teardown_notes must be a list of strings")
        for index, note in enumerate(notes):
            _require_str(note, f"{entry_label}.teardown_notes[{index}]")
    coverage = diagnostics["probe_coverage"]
    _require_mapping(coverage, f"{label}.probe_coverage")
    expected_ids = [phase["phase_id"] for phase in phases]
    missing = [phase_id for phase_id in expected_ids if phase_id not in coverage]
    unknown = sorted(set(coverage) - set(expected_ids))
    if missing or unknown:
        _fail(
            f"{label}.probe_coverage keys must be exactly the workload phase "
            f"ids; missing: {missing}, unexpected: {unknown}"
        )
    for phase in phases:
        entry_label = f"{label}.probe_coverage[{phase['phase_id']!r}]"
        entry = coverage[phase["phase_id"]]
        _require_mapping(entry, entry_label)
        _require_keys(entry, entry_label, _PROBE_COVERAGE_KEYS)
        expected = entry["expected_replies"]
        received = entry["received_replies"]
        lost = entry["lost_replies"]
        if expected is not None:
            _require_int(expected, f"{entry_label}.expected_replies", minimum=0)
        _require_int(received, f"{entry_label}.received_replies", minimum=0)
        if lost is not None:
            _require_int(lost, f"{entry_label}.lost_replies", minimum=0)
        # Lost replies are floored at zero: a phase may hold MORE replies
        # than the nominal interval count predicts (a reply inside the
        # window plus boundary replies), and a surplus is never a negative
        # loss -- it is recorded as zero lost replies, never imputed.
        if expected is not None and lost is not None and lost != max(0, expected - received):
            _fail(
                f"{entry_label}.lost_replies ({lost}) must equal max(0, expected "
                f"{expected} minus received {received}); nothing is imputed and "
                f"a reply surplus is floored at zero"
            )
    _require_int(
        diagnostics["duplicate_replies"], f"{label}.duplicate_replies", minimum=0
    )
    metrics = diagnostics["receiver_flow_metrics"]
    _require_mapping(metrics, f"{label}.receiver_flow_metrics")
    missing = [phase_id for phase_id in expected_ids if phase_id not in metrics]
    unknown = sorted(set(metrics) - set(expected_ids))
    if missing or unknown:
        _fail(
            f"{label}.receiver_flow_metrics keys must be exactly the workload "
            f"phase ids; missing: {missing}, unexpected: {unknown}"
        )
    for phase in phases:
        phase_id = phase["phase_id"]
        entry_label = f"{label}.receiver_flow_metrics[{phase_id!r}]"
        entry = metrics[phase_id]
        _require_mapping(entry, entry_label)
        _require_keys(entry, entry_label, ("flows", "aggregate"))
        flows = entry["flows"]
        _require_mapping(flows, f"{entry_label}.flows")
        planned = [flow["flow_id"] for flow in phase["flows"]]
        missing_flows = [flow_id for flow_id in planned if flow_id not in flows]
        unknown_flows = sorted(set(flows) - set(planned))
        if missing_flows or unknown_flows:
            _fail(
                f"{entry_label}.flows keys must be exactly the planned "
                f"(phase, flow) set; missing: {missing_flows}, unexpected: "
                f"{unknown_flows}"
            )
        goodputs = []
        losses = []
        for flow_id in planned:
            counts = flows[flow_id]
            counts_label = f"{entry_label}.flows[{flow_id!r}]"
            _require_mapping(counts, counts_label)
            _require_keys(counts, counts_label, _FLOW_METRIC_KEYS)
            _require_number(counts["goodput_bps"], f"{counts_label}.goodput_bps", minimum=0.0)
            _require_number(counts["loss_pct"], f"{counts_label}.loss_pct", minimum=0.0, maximum=100.0)
            goodputs.append(counts["goodput_bps"])
            losses.append(counts["loss_pct"])
        aggregate = entry["aggregate"]
        agg_label = f"{entry_label}.aggregate"
        _require_mapping(aggregate, agg_label)
        _require_keys(aggregate, agg_label, ("goodput_bps", "loss_pct"))
        total_goodput = sequential_float_sum(goodputs)
        if not math.isclose(aggregate["goodput_bps"], total_goodput, **_ISCLOSE):
            _fail(
                f"{agg_label}.goodput_bps ({aggregate['goodput_bps']}) must equal "
                f"the sum of the per-flow goodputs ({total_goodput})"
            )
        mean_loss = sequential_float_sum(losses) / len(losses)
        if not math.isclose(aggregate["loss_pct"], mean_loss, **_ISCLOSE):
            _fail(
                f"{agg_label}.loss_pct ({aggregate['loss_pct']}) must equal the "
                f"arithmetic mean of the per-flow receiver loss percentages "
                f"({mean_loss}); the registered aggregate, amendment 5.1"
            )
    # Transition ids whose delivery gap was right-censored by the trial end
    # (the application completed after the last probe delivery and the trial
    # ended before a further delivery was due): unique non-empty strings.
    censored = diagnostics["censored_transitions"]
    if not isinstance(censored, list):
        _fail(f"{label}.censored_transitions must be a list of transition ids")
    seen_ids: set[str] = set()
    for index, transition_id in enumerate(censored):
        _require_str(transition_id, f"{label}.censored_transitions[{index}]")
        if transition_id in seen_ids:
            _fail(
                f"{label}.censored_transitions contains duplicate id "
                f"{transition_id!r}"
            )
        seen_ids.add(transition_id)
    # Reverse-path asymmetry (amendment 6.4): per phase, the forward
    # data-path byte volume versus the reverse direction on the access
    # links.  Diagnostic only; the ratio is null when no forward volume
    # was observed (nothing is imputed).
    asymmetry = diagnostics["reverse_path_asymmetry"]
    _require_mapping(asymmetry, f"{label}.reverse_path_asymmetry")
    missing = [phase_id for phase_id in expected_ids if phase_id not in asymmetry]
    unknown = sorted(set(asymmetry) - set(expected_ids))
    if missing or unknown:
        _fail(
            f"{label}.reverse_path_asymmetry keys must be exactly the workload "
            f"phase ids; missing: {missing}, unexpected: {unknown}"
        )
    for phase in phases:
        entry_label = f"{label}.reverse_path_asymmetry[{phase['phase_id']!r}]"
        entry = asymmetry[phase["phase_id"]]
        _require_mapping(entry, entry_label)
        _require_keys(entry, entry_label, _REVERSE_ASYMMETRY_KEYS)
        _require_int(entry["forward_bytes"], f"{entry_label}.forward_bytes", minimum=0)
        _require_int(entry["reverse_bytes"], f"{entry_label}.reverse_bytes", minimum=0)
        ratio = entry["reverse_forward_ratio"]
        if ratio is not None:
            _require_number(ratio, f"{entry_label}.reverse_forward_ratio", minimum=0.0)
        elif entry["forward_bytes"] > 0:
            _fail(
                f"{entry_label}.reverse_forward_ratio must carry the "
                f"reverse-to-forward byte ratio whenever forward_bytes is "
                f"positive; a null ratio is reserved for a zero forward volume"
            )
    # Controller CPU (the optional capture/controller_cpu.json record's
    # summary): null when the record is absent (offline runs).
    cpu = diagnostics["controller_cpu"]
    if cpu is not None:
        entry_label = f"{label}.controller_cpu"
        _require_mapping(cpu, entry_label)
        _require_keys(cpu, entry_label, _CONTROLLER_CPU_KEYS)
        _require_number(cpu["cpu_seconds"], f"{entry_label}.cpu_seconds", minimum=0.0)
        _require_number(cpu["elapsed_s"], f"{entry_label}.elapsed_s", exclusive_minimum=0.0)
        _require_number(cpu["cpu_fraction"], f"{entry_label}.cpu_fraction", minimum=0.0)


def _validate_route_events(
    anchor: dict[str, Any], workload: dict[str, Any], events: Any
) -> dict[str, Any]:
    label = "capture document route_rule_events"
    if not isinstance(events, list) or not events:
        _fail(
            f"{label} must be a non-empty list (a trial always records at least "
            f"the initial route install), got {_type_name(events)}"
        )
    trial_duration = workload["trial_duration_s"]
    stage_counts = {stage: 0 for stage in EVENT_STAGES}
    route_counts = dict.fromkeys(EVENT_STAGES, 0)
    kind_counts = {kind: 0 for kind in ENTRY_KINDS}
    initial_add = False
    previous_relative: float | None = None
    for index, event in enumerate(events):
        entry_label = f"{label}[{index}]"
        _require_mapping(event, entry_label)
        _require_keys(event, entry_label, _ROUTE_EVENT_KEYS)
        _require_number(event["monotonic_s"], f"{entry_label}.monotonic_s", minimum=0)
        if event["event_type"] not in ROUTE_EVENT_TYPES:
            _fail(
                f"{entry_label}.event_type must be one of {ROUTE_EVENT_TYPES}, "
                f"got {event['event_type']!r}"
            )
        relative_s = event["monotonic_s"] - anchor["monotonic_s"]
        if previous_relative is not None and relative_s <= previous_relative:
            _fail(
                f"{label} must be chronological with strictly increasing "
                f"monotonic_s; entry {index} does not follow the previous entry"
            )
        previous_relative = relative_s
        if relative_s <= 0:
            stage = "initial"
            initial_add |= event["event_type"] == "route-add"
        elif relative_s < trial_duration:
            stage = "mid-trial"
        else:
            stage = "teardown"
        stage_counts[stage] += 1
        if event["event_type"] in ROUTE_CARRYING_EVENT_TYPES:
            kind_counts["route-carrying"] += 1
            route_counts[stage] += 1
        else:
            kind_counts[event["event_type"]] += 1
    if not initial_add:
        _fail(f"{label} must contain an initial route-carrying route-add")
    return {"stage_counts": stage_counts, "route_carrying_counts_by_stage": route_counts,
            "entry_kind_counts": kind_counts, "event_count": len(events)}


def validate_capture(
    document: Any,
    *,
    workload: Any,
    required_queue_ids: Any,
    expected_transition_ids: Any,
    source_execution_mode: str | None = None,
    transition_grace_s: float = 0.0,
) -> dict[str, Any]:
    """Validate one instrumentation capture document (v1 or v2).

    Args:
        document: The JSON-native capture document to validate.  Its
            ``schema`` key selects the contract: v1 keeps the frozen
            legacy semantics; v2 (the additive schema new collected
            captures use) adds the ``fixture_marker`` provenance key and
            agrees with this validator about kind and provenance (a
            synthetic v2 document REQUIRES the marker and takes no source
            statement; a measured v2 document FORBIDS the marker and
            requires a ``live-mininet`` source statement).
        workload: The existing validated ``mapleleaf.workload-v1`` workload
            document this capture evidences.  It is re-validated here with
            :func:`mapleleaf.workload.validate_workload` (an existing,
            precise helper) and the capture must echo its workload identity.
        required_queue_ids: The expected egress queue ids, supplied from
            outside by the topology/capture plan.  The capture's queue set
            must match exactly: no missing, duplicate or overshoot queues.
        expected_transition_ids: The expected transition ids, supplied from
            outside by the (mock) decision ledger; may be empty, in which
            case the capture must record no transitions.
        source_execution_mode: The execution mode of the source run the
            caller states this capture was collected from.  ``"measured"``
            documents are accepted only when this is ``"live-mininet"``;
            synthetic fixture documents are accepted only WITHOUT any
            source statement (the labels are kept strictly separated).
        transition_grace_s: Optional completion grace (seconds) for M6A.1
            batched route applications: a switch-route decision just before
            the trial end may complete its install batch up to this long
            after the trial end, so ``rule_applied_monotonic_s`` is accepted
            inside ``(0, trial_duration_s + transition_grace_s)``.  The
            default 0.0 keeps the frozen ``(0, trial_duration_s)`` window
            of v1/v2 documents exactly as before.

    Returns:
        A JSON-native diagnostic summary dict::

            {
              "schema": "mapleleaf.instrumentation-capture-v1"
                        | "mapleleaf.instrumentation-capture-v2",
              "capture_kind": "synthetic" | "measured",
              "metrics_label": "synthetic" | "measured",
              "valid": true,
              "workload_id": <echoed>,
              "seed": <echoed>,
              "source_execution_mode": "live-mininet",   # measured only
              "fixture_marker": <marker path>,          # synthetic v2 only
              "diagnostics": {
                "probe_rtt": {
                  "phase_sample_counts": {phase_id: count},
                  "probe_observation_count": count},
                "queue_occupancy": {
                  "queue_ids": [...],
                  "sample_interval_s": value,
                  "occupancy_sample_counts": {queue_id: count}},
                "packet_reordering": {
                  "phase_out_of_order_pct": {phase_id: pct},
                  "phase_received_packets": {phase_id: total}},
                "transition_packet_delivery_gap": {
                  "transition_ids": [...],
                  "packet_delivery_gap_ms": {transition_id: gap_ms}},
                "route_rule_events": {
                  "event_count": count,
                  "stage_counts": {"initial": n, "mid-trial": n, "teardown": n},
                  "route_carrying_counts_by_stage": {"initial": n, "mid-trial": n,
                                                     "teardown": n},
                  "entry_kind_counts": {"route-carrying": n, "table-miss": n,
                                        "other": n}}}}

        A synthetic document's summary labels every metric ``"synthetic"``
        and never claims a measured, live or verified result; a measured
        document's summary is labelled ``"measured"`` and records the
        stated ``live-mininet`` source execution mode.

    Raises:
        CaptureValidationError: A :class:`ValueError` subclass raised with
            a contextual message naming the offending document path for
            malformed, incomplete or inconsistent input.
    """
    if not isinstance(workload, dict):
        _fail(
            f"workload must be a validated workload document (JSON object), "
            f"got {_type_name(workload)}"
        )
    try:
        validate_workload(workload)
    except WorkloadValidationError as error:
        raise CaptureValidationError(
            f"workload is not a valid mapleleaf.workload-v1 document: {error}"
        ) from error
    required_queues = _require_id_collection(
        required_queue_ids, "required_queue_ids", allow_empty=False
    )
    expected_transitions = _require_id_collection(
        expected_transition_ids, "expected_transition_ids", allow_empty=True
    )
    _require_number(
        transition_grace_s, "transition_grace_s", minimum=0.0
    )

    _require_mapping(document, "capture document")
    if "schema" not in document:
        _fail("capture document is missing required key(s): schema")
    schema = document["schema"]
    if schema not in SUPPORTED_SCHEMAS:
        _fail(
            f"capture document schema must be one of {list(SUPPORTED_SCHEMAS)}, "
            f"got {schema!r}"
        )
    # The frozen v1 key set is required under BOTH schema versions; v2
    # additionally permits exactly one additive key, the fixture marker,
    # whose presence is governed by the provenance dispatch below (a
    # plain missing-key message would hide WHY the marker is required).
    if schema == SCHEMA_NAME:
        _require_keys(document, "capture document", _DOCUMENT_KEYS)
    else:
        # v2/v3 key sets.  The fixture marker's presence rule is governed
        # by the provenance dispatch below, never a plain key-set
        # mismatch (the v2 design: a missing-key message would hide WHY).
        allowed = _DOCUMENT_KEYS_V3 if schema == SCHEMA_NAME_V3 else _DOCUMENT_KEYS_V2
        missing = [key for key in _DOCUMENT_KEYS if key not in document]
        if missing:
            _fail(
                f"capture document is missing required key(s): {', '.join(missing)}"
            )
        unknown = sorted(set(document) - set(allowed))
        if unknown:
            _fail(
                f"capture document contains unexpected key(s): {', '.join(unknown)}"
            )
    kind = document["capture_kind"]
    if kind not in CAPTURE_KINDS:
        _fail(
            f"capture document capture_kind must be {CAPTURE_KIND!r} at this "
            f"stage (the only accepted kind; metrics stay synthetic), "
            f"got {kind!r}"
        )
    if kind == MEASURED_KIND:
        if schema in (SCHEMA_NAME_V2, SCHEMA_NAME_V3) and FIXTURE_MARKER_KEY in document:
            _fail(
                f"capture document capture_kind {MEASURED_KIND!r} cannot carry "
                f"the {FIXTURE_MARKER_KEY!r} of a synthetic fixture: "
                f"{MEASURED_KIND!r} is reserved for unmarked captures with "
                f"verified {SOURCE_EXECUTION_MODE_LIVE!r} source provenance, "
                f"and a marked fixture can never be measured"
            )
        if source_execution_mode != SOURCE_EXECUTION_MODE_LIVE:
            _fail(
                f"capture document capture_kind {MEASURED_KIND!r} is accepted "
                f"only when the caller states the source run's execution_mode "
                f"is {SOURCE_EXECUTION_MODE_LIVE!r}; without that statement "
                f"only the fixture kind {CAPTURE_KIND!r} is accepted "
                f"(got source_execution_mode={source_execution_mode!r})"
            )
        _reject_model_quantities(document, "capture document")
    else:
        if source_execution_mode is not None:
            _fail(
                f"a {CAPTURE_KIND!r} capture is an offline fixture document and "
                f"takes no source_execution_mode statement "
                f"(got {source_execution_mode!r}); the synthetic and measured "
                f"labels are kept strictly separated"
            )
        if schema in (SCHEMA_NAME_V2, SCHEMA_NAME_V3):
            if FIXTURE_MARKER_KEY not in document:
                _fail(
                    f"a {CAPTURE_KIND!r} capture document under schema "
                    f"{SCHEMA_NAME_V2!r} or {SCHEMA_NAME_V3!r} must carry the "
                    f"{FIXTURE_MARKER_KEY!r} of a marked synthetic live-format "
                    f"fixture, so the marker stays visible in every synthetic "
                    f"capture document; an unmarked synthetic document is "
                    f"accepted only under the frozen legacy schema "
                    f"{SCHEMA_NAME!r}"
                )
            _require_str(
                document[FIXTURE_MARKER_KEY], f"capture document {FIXTURE_MARKER_KEY}"
            )
    _require_str(document["workload_id"], "capture document workload_id")
    _require_int(document["seed"], "capture document seed", minimum=0)
    if (
        document["workload_id"] != workload["workload_id"]
        or document["seed"] != workload["seed"]
    ):
        _fail(
            f"capture document workload identity (workload_id="
            f"{document['workload_id']!r}, seed={document['seed']!r}) does not "
            f"match the supplied workload (workload_id={workload['workload_id']!r}, "
            f"seed={workload['seed']!r})"
        )

    phases = workload["phases"]
    anchor = _validate_start_anchor(document)
    per_phase_rtts = _validate_probe_observations(
        anchor, phases, document["probe_observations"]
    )
    _validate_probe_summary(phases, per_phase_rtts, document["probe_rtt_by_phase"])
    queue_ids, interval, sample_counts = _validate_queue_capture(
        anchor, phases, required_queues, document["queue_capture"]
    )
    pct_by_phase, received_by_phase = _validate_reordering(
        phases, document["reordering_by_phase"]
    )
    gaps = _validate_transitions(
        anchor, workload["trial_duration_s"], expected_transitions, document["transitions"],
        grace_s=float(transition_grace_s),
    )
    if schema == SCHEMA_NAME_V3 and "m6a1_diagnostics" not in document:
        _fail(
            "capture document is missing required key(s): m6a1_diagnostics"
        )
    if schema == SCHEMA_NAME_V3:
        _validate_m6a1_diagnostics(phases, document["m6a1_diagnostics"])

    summary: dict[str, Any] = {
        "schema": schema,
        "capture_kind": kind,
        "metrics_label": MEASURED_METRICS_LABEL if kind == MEASURED_KIND else METRICS_LABEL,
        "valid": True,
        "workload_id": workload["workload_id"],
        "seed": workload["seed"],
        "diagnostics": {
            "probe_rtt": {
                "phase_sample_counts": {
                    phase_id: len(rtts) for phase_id, rtts in per_phase_rtts.items()
                },
                "probe_observation_count": len(document["probe_observations"]),
            },
            "queue_occupancy": {
                "queue_ids": queue_ids,
                "sample_interval_s": interval,
                "occupancy_sample_counts": sample_counts,
            },
            "packet_reordering": {
                "phase_out_of_order_pct": pct_by_phase,
                "phase_received_packets": received_by_phase,
            },
            "transition_packet_delivery_gap": {
                "transition_ids": sorted(gaps),
                "packet_delivery_gap_ms": {
                    transition_id: gaps[transition_id] for transition_id in sorted(gaps)
                },
            },
            "route_rule_events": _validate_route_events(anchor, workload, document["route_rule_events"]),
        },
    }
    if kind == MEASURED_KIND:
        summary["source_execution_mode"] = SOURCE_EXECUTION_MODE_LIVE
    elif schema in (SCHEMA_NAME_V2, SCHEMA_NAME_V3):
        # Synthetic live-format captures keep their marker visible in the
        # diagnostic summary too (the marker names the run-relative file
        # that visibly flags the source directory as a synthetic fixture).
        # Review fix: v3 synthetic captures carry the marker the same way
        # v2 ones do -- it was previously dropped from the summary.
        summary[FIXTURE_MARKER_KEY] = document[FIXTURE_MARKER_KEY]
    return summary
