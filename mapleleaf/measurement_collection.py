"""Collect one run directory's raw capture files into a capture document (M5E/M5F).

Overview
========

This module is the offline half of the M5E/M5F live measurement path.  A
future live collector records raw evidence during one trial of a
``live-mininet`` run; afterwards, :func:`collect_capture` reads those raw
files READ-ONLY and assembles a ``mapleleaf.instrumentation-capture-v2``
capture document, which is then validated by
:func:`mapleleaf.measurement_evidence.validate_capture` (with the caller
stating the source run's ``execution_mode``).  The module performs no
collection of its own, starts nothing, touches no network or physical
interface, and never writes into the run directory.

Provenance (M5F)
================

The capture kind is decided by the SYNTHETIC FIXTURE MARKER, not by the
caller's label:

* a run directory that carries ``capture/FIXTURE`` (written by the
  deterministic fixture builder) is a synthetic live-format FIXTURE: its
  capture is labelled ``synthetic``, the marker is exposed in every
  readiness and capture output, and the capture can never be labelled
  ``measured``;
* ``measured`` is reserved for UNMARKED captures whose source run's
  ``execution_mode`` is ``live-mininet`` (the caller states the mode and
  the run's own summary must agree);
* a present-but-invalid marker file blocks collection with an explicit
  reason -- never a silent downgrade to a measured capture.

Raw file layout (binding for the future live collector)
======================================================

A live run directory extends the existing runner layout.  ``workload.json``
(``mapleleaf.workload-v1``) and ``summary.json`` (``mapleleaf.summary-v1``)
are written by the runner as before, and the raw telemetry keeps its
existing names and formats.  The live collector additionally writes a
``capture/`` subdirectory with the instrumentation files that were
unavailable historically::

    <run-dir>/
    |-- workload.json                    runner: mapleleaf.workload-v1
    |-- summary.json                     runner: mapleleaf.summary-v1
    |                                        (run identity, policy_id,
    |                                        execution_mode; absent when the
    |                                        execution FAILED)
    |-- raw/                             existing raw telemetry (unchanged)
    |   |-- ping.log                     `ping -D` output: a
    |   |                                "PING <host> ..." banner, then
    |   |                                "[<epoch s>] 64 bytes from <ip>:
    |   |                                icmp_seq=<n> ttl=64 time=<rtt> ms"
    |   |                                reply lines (failed probes are
    |   |                                simply absent; duplicate replies
    |   |                                carry ping's trailing "(DUP!)"
    |   |                                marker and are excluded, never
    |   |                                counted as a received packet or an
    |   |                                RTT sample), then the trailing
    |   |                                statistics block
    |   |-- iperf3_<phase_id>_<flow_id>.json
    |   |                                one iperf3 receiver (server) JSON
    |   |                                per planned (phase, flow): the
    |   |                                receiver block ``end.sum_received``
    |   |                                (or receiver-markered ``end.sum``)
    |   |                                MUST carry integer ``packets``
    |   |                                (RECEIVED packets -- the
    |   |                                reordering denominator) and
    |   |                                ``out_of_order`` (iperf3's
    |   |                                receiver out-of-order count)
    |   |-- controller_events.jsonl      one
    |   |                                mapleleaf.emulation_contracts.ControllerEvent
    |   |                                per line with BOTH the wall
    |   |                                (``timestamp_s``) and raw monotonic
    |   |                                (``monotonic_s``) readings;
    |   |                                route rule applications are
    |   |                                ``flow_mod_install`` /
    |   |                                ``flow_mod_remove`` events (mid-trial
    |   |                                installs carry the new route under
    |   |                                ``detail["route"]``), packet-ins are
    |   |                                ``table-miss`` events
    |   |-- decision_log.jsonl           mapleleaf.decision-log-v1 JSONL
    |   |                                (dynamic policies only; the static
    |   |                                conventional planner makes no
    |   |                                decisions and writes no log)
    |-- controller_polls.jsonl       M6A.1: one
    |   |                                mapleleaf.controller-poll-v1 record
    |   |                                per controller poll of a DYNAMIC arm
    |   |                                (nominal 0.5 s; conventional arms
    |   |                                write no poll log)
    |-- iperf3_server_<phase>_<flow>.json
    |   |                            M6A.1: the iperf3 SERVER (receiver)
    |   |                                JSON -- the source of received
    |   |                                packets and out_of_order; the file
    |   |                                iperf3_<phase>_<flow>.json is then
    |   |                                the CLIENT (sender) report, used
    |   |                                only as a cross-check
    |   `-- link_counters.jsonl          LinkCounterSample JSONL (the
    |                                    shared format the framework's live
    |                                    engine also consumes; unchanged)
    `-- capture/                         NEW: live instrumentation capture
        |-- FIXTURE                     THE SYNTHETIC FIXTURE MARKER (M5F).
        |                                Present ONLY in a synthetic
        |                                live-format fixture run directory
        |                                (the deterministic fixture
        |                                builder writes it).  A
        |                                ``mapleleaf.fixture-marker-v1``
        |                                JSON document with exactly the
        |                                keys ``schema`` (const
        |                                ``mapleleaf.fixture-marker-v1``),
        |                                ``capture_kind`` (const
        |                                ``"synthetic"``) and
        |                                ``description``.  A marked run's
        |                                capture is labelled ``synthetic``
        |                                and can never be labelled
        |                                ``measured``; the marker is
        |                                exposed in every readiness and
        |                                capture output.  A live run has
        |                                NO such file.
        |-- clock_anchor.json            the shared clock anchor captured
        |                                ONCE at run start, AFTER the
        |                                initial route installation is
        |                                confirmed and BEFORE workload
        |                                traffic starts:
        |                                {"schema": "mapleleaf.clock-anchor-v1",
        |                                 "wall_time_s": <unix epoch s>,
        |                                 "monotonic_s": <raw monotonic s>}
        |-- capture_plan.json            the capture plan stated up front
        |                                (nothing is imputed from data):
        |                                {"schema": "mapleleaf.capture-plan-v1",
        |                                 "queue_ids": [<planned egress
        |                                               queue ids>],
        |                                 "qdisc_sample_interval_s":
        |                                              <declared interval>}
        |-- qdisc_<queue_id>.json        NEW (M5F): exact-backlog JSON
        |                                snapshots, one file per planned
        |                                egress queue, preferred over the
        |                                text file below.  One block per
        |                                sample: the ``# mono <raw
        |                                monotonic seconds>`` marker line
        |                                followed by the verbatim JSON the
        |                                live collector captured -- the
        |                                array of ``tc -s -j qdisc show dev
        |                                <if>`` qdisc objects (with FLAT
        |                                stats keys: ``backlog`` is the
        |                                EXACT backlog in bytes and
        |                                ``qlen`` the backlog in packets,
        |                                as raw integers -- JSON mode never
        |                                applies the ``Kb``/``Mb`` size
        |                                rounding of the text form) with the
        |                                array of ``tc -j -s class show dev
        |                                <if>`` class objects appended (the
        |                                HTB rate is a CLASS parameter:
        |                                iproute2 prints it as the class
        |                                object's top-level ``rate`` in
        |                                BYTES per second, which the
        |                                collector multiplies by 8 -- the
        |                                same rate evidence the text layout
        |                                takes from its ``class htb ...
        |                                rate`` line, where tc has already
        |                                converted to bits).  Class statistics (the
        |                                class objects' nested ``stats``)
        |                                are ignored: the netem sample
        |                                comes only from the netem qdisc
        |                                object.
        `-- qdisc_<queue_id>.log         one `tc -s qdisc show` text
                                         snapshot per planned egress queue,
                                         one block per sample, each block
                                         starting with the marker line
                                         ``# mono <raw monotonic seconds>``
                                         followed by the real ``tc`` text:
                                         the HTB qdisc line, its stats and
                                         ``backlog <bytes>b <packets>p``
                                         line, the netem qdisc line with
                                         its ``limit <packets>`` parameter,
                                         its backlog line, and the
                                         ``class htb ... rate <R>Mbit``
                                         line (the HTB rate is a CLASS
                                         parameter in real ``tc`` output;
                                         ``tc -s qdisc show`` alone does
                                         not print it, so the collector
                                         snapshots the class line too).
                                         The block may also carry the
                                         appended ``tc -s class show``
                                         statistics of the class; those
                                         class backlog numbers never
                                         create or replace the netem
                                         sample.  A netem backlog line in
                                         iproute2's ROUNDED text form
                                         (``backlog 4712Kb 12p`` /
                                         ``backlog 4.6Mb 12p``: sizes at
                                         and above 1 KiB print as
                                         ``%gKb``/``%gMb``) blocks
                                         collection with an explicit
                                         reason -- the exact byte count is
                                         lost there and is never
                                         fabricated; the exact JSON
                                         snapshot file above is required.

Time model
==========

``capture/clock_anchor.json`` is the ONLY time origin, exactly as in the
capture contract.  Probe replies carry wall (``ping -D`` epoch) times and
are aligned through the wall anchor; queue snapshots, rule events and
decision records carry raw monotonic times aligned through the monotonic
anchor.  The two scales are never mixed and no origin is ever inferred
from the data.  Two consistency checks verify (never repair) the shared
anchor:

* every wall/monotonic pair in the controller events and the decision log
  must imply the SAME wall-minus-monotonic offset as the anchor (within a
  small tolerance for clock slew) -- a producer that wrote wall-epoch
  numbers into monotonic fields (or vice versa) is BLOCKED, not converted;
* raw monotonic readings far above any plausible machine uptime (>= 1e9
  seconds, i.e. the unix-epoch scale) are rejected as wall-scale values
  in a monotonic field.

Transition (route-switch) delivery evidence
===========================================

For each ``switch-route`` decision in the decision log (numbered
``swap-001``, ``swap-002``, ... in chronological decision order), the rule
application evidence depends on the capture plan layout:

* **Legacy layout (M5E/M5F, unchanged):** the rule application is the
  first unconsumed mid-trial ``flow_mod_install`` event at or after the
  decision whose ``detail["route"]`` is the decision's new route; one
  install is consumed per decision and every other mid-trial install is
  an unexplained inconsistency.  The single-install M5E fixtures collect
  exactly as before.
* **M6A.1 layout (batched applications):** the controller (live and mock
  alike, one code path) applies one route-carrying install -- and remove
  -- per flow-mod spec per switch on the path, so a decision's rule
  application is ONE BATCH: all installs carrying the decision's target
  route at or after the decision, before the next switch-route decision
  and before the trial end plus a bounded completion grace (one nominal
  controller poll interval, so a switch decided just before the end whose
  installs complete just after the end is still corroborated).
  ``rule_applied_monotonic_s`` is the batch COMPLETION (the latest
  monotonic time in the batch), the batch must cover every switch on the
  target route that the controller manages (a switch is "managed" when it
  appears as a ``switch_id`` in the controller event log; the expected
  switches are the target route's nodes that are managed switches), and
  switch-route decisions are corroborated only inside the same window as
  installs, ``(0, trial_duration_s)`` relative to the anchor -- decisions
  at or after the trial end (the live controller keeps polling until
  teardown) are diagnostics only, and so are their installs.

The packet delivery gap brackets the application with probe deliveries:
the probe reply wall times are converted to the monotonic scale through
the shared anchor offset (a recorded-origin conversion, not an inference),
giving the last delivery before and the first delivery after the rule
application.  A decision with no matching batch, a batch that misses an
expected switch, a mid-trial install with no matching decision, or a
missing delivery bracket is inconsistent and BLOCKS the collection.  One
bounded exception (M6A.1): when the application completes after the LAST
recorded probe delivery and the trial ends before a further delivery was
due (less than one probe interval remains), the delivery gap is
RIGHT-CENSORED by the trial end -- the transition id is recorded in the
``censored_transitions`` diagnostic instead of a gap record and nothing
is imputed.  A healthy zero-switch trial has no ``switch-route`` decisions
and no transitions, and validates.

Readiness result
================

:func:`collect_capture` never raises for evidence problems; it returns a
JSON-native readiness report.  Missing, malformed or inconsistent evidence
makes the result ``blocked`` with explicit reasons and NOTHING is imputed
or inferred.  A ``ready`` result carries the capture document and its
``validate_capture`` diagnostic summary.  Historical-format run
directories (no ``capture/`` files, no receiver out-of-order counts, no
persisted anchor) come out blocked, listing what is missing.

The report carries the provenance fields ``capture_kind`` (``synthetic``
for a marked fixture, ``measured`` for an unmarked live-mininet source)
and ``fixture_marker`` (the run-relative marker file path for a marked
fixture, ``None`` otherwise), so the synthetic marker is visible in every
readiness output, ready or blocked.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Sequence

from . import metrics
from .decision_log import read_decision_log
from .emulation_contracts import ROUTING_POLICY_CONVENTIONAL
from .measurement_evidence import (
    CAPTURE_KIND,
    MEASURED_KIND,
    SCHEMA_NAME_V2 as CAPTURE_SCHEMA_NAME_V2,
    SCHEMA_NAME_V3 as CAPTURE_SCHEMA_NAME_V3,
    SOURCE_EXECUTION_MODE_LIVE,
    validate_capture,
)
from .numeric import sequential_float_sum
from .workload import read_workload

__all__ = [
    "CLOCK_ANCHOR_REL",
    "CLOCK_ANCHOR_SCHEMA",
    "CAPTURE_PLAN_REL",
    "CAPTURE_PLAN_SCHEMA",
    "CLOCK_OFFSET_TOLERANCE_S",
    "COLLECTION_REPORT_SCHEMA",
    "FIXTURE_MARKER_REL",
    "FIXTURE_MARKER_SCHEMA",
    "MONOTONIC_SCALE_LIMIT_S",
    "collect_capture",
    "parse_capture_plan",
    "parse_clock_anchor",
    "parse_client_counts",
    "parse_controller_poll_log",
    "parse_environment_snapshot",
    "parse_fixture_marker",
    "parse_qdisc_json_snapshots",
    "parse_qdisc_snapshots",
    "parse_receiver_counts",
    "parse_receiver_flow_metrics",
    "parse_controller_cpu_record",
]

# --- Raw file locations ------------------------------------------------------

CLOCK_ANCHOR_REL = "capture/clock_anchor.json"
CLOCK_ANCHOR_SCHEMA = "mapleleaf.clock-anchor-v1"
CAPTURE_PLAN_REL = "capture/capture_plan.json"
CAPTURE_PLAN_SCHEMA = "mapleleaf.capture-plan-v1"
#: The synthetic live-format fixture marker.  A run directory that carries
#: this file is a SYNTHETIC FIXTURE (built by the deterministic fixture
#: builder, never a live run): the collector labels its capture
#: ``synthetic``, exposes the marker in every readiness and capture
#: output, and the capture can never be labelled ``measured``.
FIXTURE_MARKER_REL = "capture/FIXTURE"
FIXTURE_MARKER_SCHEMA = "mapleleaf.fixture-marker-v1"
_PING_LOG_REL = "raw/ping.log"
_RECEIVER_TEMPLATE = "raw/iperf3_{phase_id}_{flow_id}.json"
_EVENTS_REL = "raw/controller_events.jsonl"
_DECISION_LOG_REL = "raw/decision_log.jsonl"
_COUNTERS_REL = "raw/link_counters.jsonl"
_QDISC_TEMPLATE = "capture/qdisc_{queue_id}.log"
#: Exact-backlog JSON snapshots (M5F): iproute2's ``tc -s qdisc show``
#: TEXT output rounds backlog sizes at and above 1 KiB to ``Kb``/``Mb``/``Gb``
#: (see ``sprint_size`` in iproute2), so the exact integer backlog is
#: captured from ``tc -s -j qdisc show dev <if>`` JSON instead.  The
#: collector prefers this file per queue and falls back to the text file.
_QDISC_JSON_TEMPLATE = "capture/qdisc_{queue_id}.json"
#: M6A.1 additions: receiver-side iperf3 server JSON (the source of
#: received packets and out_of_order), the controller poll log, the
#: environment snapshots and the receiver flow-metric evidence.
_SERVER_RECEIVER_TEMPLATE = "raw/iperf3_server_{phase_id}_{flow_id}.json"
_POLL_LOG_REL = "raw/controller_polls.jsonl"
_ENVIRONMENT_TEMPLATE = "capture/environment_{stage}.json"
CONTROLLER_POLL_SCHEMA = "mapleleaf.controller-poll-v1"
ENVIRONMENT_SNAPSHOT_SCHEMA = "mapleleaf.environment-snapshot-v1"
#: The capture-plan layout version that turns the M6A.1 evidence classes
#: on.  A legacy plan (no ``layout_version`` key) keeps the M5E/M5F
#: behaviour byte-for-byte: the new evidence classes are checked only for
#: a plan that declares this layout.
M6A1_LAYOUT = "m6a1"
#: A poll interval above this factor times the nominal interval blocks
#: readiness (telemetry and controller polls alike).
POLL_GAP_FACTOR = 1.5
#: Documented receiver-vs-client disagreement rule: the loss percentage
#: derived from the client's sent count and the receiver's received count
#: must agree with the receiver's own ``lost_percent`` within this many
#: percentage points.
LOSS_CROSSCHECK_TOLERANCE_PCT = 0.5

#: Schema of the readiness report returned by :func:`collect_capture`.
COLLECTION_REPORT_SCHEMA = "mapleleaf.m5e-collection-readiness-v1"

#: M6A.1 review fix: per-trial capture failures, written by the runner as
#: one ``mapleleaf.capture-error-v1`` JSON object per line.  A non-empty
#: file means at least one capture sample failed: the capture is
#: incomplete and can never be ready.
CAPTURE_ERRORS_REL = "capture/capture_errors.jsonl"
CAPTURE_ERROR_SCHEMA = "mapleleaf.capture-error-v1"

#: M6A.1 review fix: the optional controller CPU record
#: ``capture/controller_cpu.json`` (schema ``mapleleaf.controller-cpu-v1``),
#: written by the runner around the controller's lifetime.  Required for a
#: live-mininet M6A.1-layout capture, optional for offline runs.
CONTROLLER_CPU_REL = "capture/controller_cpu.json"
CONTROLLER_CPU_SCHEMA = "mapleleaf.controller-cpu-v1"
_CONTROLLER_CPU_KEYS = (
    "schema",
    "pid",
    "clock_ticks_per_s",
    "utime_ticks_start",
    "stime_ticks_start",
    "utime_ticks_end",
    "stime_ticks_end",
    "monotonic_start_s",
    "monotonic_end_s",
)

#: Tolerance for matching a rule application batch to its switch-route
#: decision (the controller's monotonic clock and the decision log's share
#: one reading per poll).
_DECISION_MATCH_EPS_S = 1e-9

#: Raw monotonic clocks read time since boot; a reading at or above this
#: bound (~31.7 years of uptime) is on the unix-epoch wall scale and is
#: rejected as a wall value written into a monotonic field.
MONOTONIC_SCALE_LIMIT_S = 1_000_000_000.0

#: Tolerance for the wall-minus-monotonic offset cross-check (seconds of
#: accumulated clock slew across one trial are far below this).
CLOCK_OFFSET_TOLERANCE_S = 0.1

_EPS = 1e-9

#: Tolerance for the summary-aggregate cross-checks (the runner computes
#: the same sums from the same receiver numbers; 1e-9 is far above any
#: legitimate float noise and far below any real disagreement).
_ISCLOSE_TOLERANCES = {"rel_tol": 1e-9, "abs_tol": 1e-9}

#: Errors reading or parsing one raw artifact (mirrors the audit's checks).
_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError)


def _require_finite_number(value: Any, label: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number, got {type(value).__name__}")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{label} must be >= {minimum}, got {value}")
    return float(value)


def _require_count(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be an integer >= 0, got {value!r}")
    return value


# ---------------------------------------------------------------------------
# Raw artifact parsers (real tool output formats)
# ---------------------------------------------------------------------------


def _load_json_document(source: Any, label: str) -> dict[str, Any]:
    if isinstance(source, dict):
        return dict(source)
    document = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{label} must decode to a JSON object")
    return document


def parse_clock_anchor(source: Any) -> dict[str, Any]:
    """Parse ``capture/clock_anchor.json`` (path or mapping).

    Exactly the keys ``schema``, ``wall_time_s`` (unix epoch seconds) and
    ``monotonic_s`` (raw monotonic seconds, >= 0), with the schema const
    ``mapleleaf.clock-anchor-v1``.
    """
    document = _load_json_document(source, "clock anchor")
    expected = {"schema", "wall_time_s", "monotonic_s"}
    missing = sorted(expected - set(document))
    unknown = sorted(set(document) - expected)
    if missing or unknown:
        raise ValueError(
            f"clock anchor must have exactly the keys {sorted(expected)}; "
            f"missing: {missing}, unexpected: {unknown}"
        )
    if document["schema"] != CLOCK_ANCHOR_SCHEMA:
        raise ValueError(
            f"clock anchor schema must be {CLOCK_ANCHOR_SCHEMA!r}, "
            f"got {document['schema']!r}"
        )
    wall = _require_finite_number(document["wall_time_s"], "clock anchor wall_time_s")
    monotonic = _require_finite_number(
        document["monotonic_s"], "clock anchor monotonic_s", minimum=0.0
    )
    return {"wall_time_s": wall, "monotonic_s": monotonic}


def parse_capture_plan(source: Any) -> dict[str, Any]:
    """Parse ``capture/capture_plan.json`` (path or mapping).

    The legacy shape has exactly the keys ``schema``, ``queue_ids``
    (non-empty list of unique non-empty strings) and
    ``qdisc_sample_interval_s`` (finite, > 0), with the schema const
    ``mapleleaf.capture-plan-v1``.  The M6A.1 layout adds exactly the
    optional keys ``layout_version`` (const ``m6a1`` when present),
    ``planned_interfaces`` (unique non-empty interface names, required
    with the layout) and ``nominal_controller_poll_interval_s``
    (finite > 0, required with the layout).  A legacy plan (none of the
    additive keys) parses exactly as before and keeps the legacy
    behaviour everywhere downstream.
    """
    document = _load_json_document(source, "capture plan")
    core = {"schema", "queue_ids", "qdisc_sample_interval_s"}
    additive = ("layout_version", "planned_interfaces", "nominal_controller_poll_interval_s",
                "queue_expectations")
    expected = core | set(additive)
    missing = sorted(core - set(document))
    unknown = sorted(set(document) - expected)
    if missing or unknown:
        raise ValueError(
            f"capture plan must have the keys {sorted(expected)}; "
            f"missing: {missing}, unexpected: {unknown}"
        )
    if document["schema"] != CAPTURE_PLAN_SCHEMA:
        raise ValueError(
            f"capture plan schema must be {CAPTURE_PLAN_SCHEMA!r}, "
            f"got {document['schema']!r}"
        )
    queue_ids = document["queue_ids"]
    if not isinstance(queue_ids, list) or not queue_ids:
        raise ValueError("capture plan queue_ids must be a non-empty list")
    seen: set[str] = set()
    for position, queue_id in enumerate(queue_ids):
        if not isinstance(queue_id, str) or not queue_id:
            raise ValueError(f"capture plan queue_ids[{position}] must be a non-empty string")
        if queue_id in seen:
            raise ValueError(f"capture plan queue_ids contains duplicate {queue_id!r}")
        seen.add(queue_id)
    interval = _require_finite_number(
        document["qdisc_sample_interval_s"],
        "capture plan qdisc_sample_interval_s",
        minimum=0.0,
    )
    if interval <= 0.0:
        raise ValueError(f"capture plan qdisc_sample_interval_s must be > 0, got {interval}")
    plan = {"queue_ids": list(queue_ids), "qdisc_sample_interval_s": interval}
    layout = document.get("layout_version")
    if layout is None:
        return plan
    if layout != M6A1_LAYOUT:
        raise ValueError(
            f"capture plan layout_version must be {M6A1_LAYOUT!r} when "
            f"present, got {layout!r}; unknown layouts are unsupported and "
            f"never silently accepted"
        )
    interfaces = document.get("planned_interfaces")
    if not isinstance(interfaces, list) or not interfaces:
        raise ValueError(
            "an m6a1 capture plan must declare a non-empty planned_interfaces list"
        )
    planned: set[str] = set()
    for position, interface in enumerate(interfaces):
        if not isinstance(interface, str) or not interface:
            raise ValueError(
                f"capture plan planned_interfaces[{position}] must be a non-empty string"
            )
        if interface in planned:
            raise ValueError(f"capture plan planned_interfaces contains duplicate {interface!r}")
        planned.add(interface)
    nominal = _require_finite_number(
        document["nominal_controller_poll_interval_s"],
        "capture plan nominal_controller_poll_interval_s",
        minimum=0.0,
    )
    if nominal <= 0.0:
        raise ValueError(
            f"capture plan nominal_controller_poll_interval_s must be > 0, got {nominal}"
        )
    plan["layout_version"] = M6A1_LAYOUT
    plan["planned_interfaces"] = list(interfaces)
    plan["nominal_controller_poll_interval_s"] = nominal
    # Amendment §1.1(2) hard-stop evidence: the expected HTB rate and netem
    # limit per planned queue (optional in the document so that an older
    # m6a1 plan still parses; its absence blocks readiness downstream).
    expectations = document.get("queue_expectations")
    if expectations is not None:
        if not isinstance(expectations, dict) or sorted(expectations) != sorted(queue_ids):
            raise ValueError(
                "capture plan queue_expectations must map exactly the planned "
                "queue_ids to their expected configuration"
            )
        parsed: dict[str, dict[str, int]] = {}
        for queue_id, expected in expectations.items():
            if not isinstance(expected, dict) or sorted(expected) != [
                    "htb_rate_bps", "netem_limit_packets"]:
                raise ValueError(
                    f"capture plan queue_expectations[{queue_id!r}] must have exactly "
                    f"the keys htb_rate_bps and netem_limit_packets"
                )
            for key in ("htb_rate_bps", "netem_limit_packets"):
                value = expected[key]
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise ValueError(
                        f"capture plan queue_expectations[{queue_id!r}].{key} must be "
                        f"a positive integer, got {value!r}"
                    )
            parsed[queue_id] = dict(expected)
        plan["queue_expectations"] = parsed
    return plan


def parse_fixture_marker(source: Any) -> dict[str, Any]:
    """Parse the synthetic live-format fixture marker (path or mapping).

    Exactly the keys ``schema``, ``capture_kind`` and ``description``:
    the schema const ``mapleleaf.fixture-marker-v1`` and the capture kind
    const ``synthetic`` state that the run directory is a SYNTHETIC
    live-format fixture (built by the deterministic fixture builder, not
    a live run).  The marker is what visibly separates synthetic
    live-format fixtures from live captures: a marked run's capture is
    labelled ``synthetic`` and can never be labelled ``measured``.
    """
    document = _load_json_document(source, "fixture marker")
    expected = {"schema", "capture_kind", "description"}
    missing = sorted(expected - set(document))
    unknown = sorted(set(document) - expected)
    if missing or unknown:
        raise ValueError(
            f"fixture marker must have exactly the keys {sorted(expected)}; "
            f"missing: {missing}, unexpected: {unknown}"
        )
    if document["schema"] != FIXTURE_MARKER_SCHEMA:
        raise ValueError(
            f"fixture marker schema must be {FIXTURE_MARKER_SCHEMA!r}, "
            f"got {document['schema']!r}"
        )
    if document["capture_kind"] != CAPTURE_KIND:
        raise ValueError(
            f"fixture marker capture_kind must be {CAPTURE_KIND!r}; a marked "
            f"run directory is a synthetic fixture and can never carry "
            f"capture_kind {document['capture_kind']!r}"
        )
    if not isinstance(document["description"], str) or not document["description"]:
        raise ValueError("fixture marker description must be a non-empty string")
    return {"capture_kind": CAPTURE_KIND}


def _receiver_block(document: dict[str, Any]) -> dict[str, Any]:
    """The receiver-side iperf3 sum, following the repo's shared convention.

    ``end.sum_received`` is preferred; ``end.sum`` is accepted only when it
    carries the receiver markers (``jitter_ms``/``lost_percent``).
    """
    end = document.get("end")
    if isinstance(end, dict):
        receiver = end.get("sum_received")
        if isinstance(receiver, dict):
            return receiver
        fallback = end.get("sum")
        if isinstance(fallback, dict) and ("jitter_ms" in fallback or "lost_percent" in fallback):
            return fallback
    raise ValueError(
        "no receiver-side iperf3 sum (end.sum_received, or end.sum carrying "
        "the receiver markers jitter_ms/lost_percent)"
    )


def parse_receiver_counts(source: Any) -> dict[str, int]:
    """Parse one iperf3 receiver (server) JSON report into reordering counts.

    Returns ``{"received_packets": int, "out_of_order_packets": int}``.
    The reordering denominator is RECEIVED packets (``end.sum_received``
    ``packets``); the out-of-order count (``out_of_order``) must also be
    persisted -- a report without it cannot evidence reordering.
    """
    document = _load_json_document(source, "iperf3 receiver report")
    receiver = _receiver_block(document)
    received = _require_count(
        receiver.get("packets"),
        "receiver report end.sum_received.packets (the reordering "
        "denominator is received packets)",
    )
    out_of_order = _require_count(
        receiver.get("out_of_order"),
        "receiver report end.sum_received.out_of_order (the iperf3 receiver "
        "out-of-order count must be persisted)",
    )
    return {"received_packets": received, "out_of_order_packets": out_of_order}


def parse_receiver_flow_metrics(source: Any) -> dict[str, Any]:
    """Parse one iperf3 receiver (server) JSON into per-flow evidence.

    Extends :func:`parse_receiver_counts` with the flow's receiver-side
    goodput and loss evidence: ``bytes`` and ``seconds`` give the
    receiver goodput in bit/s, and ``lost_percent`` is iperf3's own
    receiver loss percentage.  Returned keys: ``received_packets``,
    ``out_of_order_packets``, ``received_bytes``, ``duration_s``,
    ``goodput_bps`` and ``loss_pct``.
    """
    document = _load_json_document(source, "iperf3 receiver report")
    receiver = _receiver_block(document)
    counts = parse_receiver_counts(document)
    seconds = _require_finite_number(
        receiver.get("seconds"), "receiver report end.sum_received.seconds"
    )
    if seconds <= 0.0:
        raise ValueError("receiver report end.sum_received.seconds must be > 0")
    received_bytes = _require_count(
        receiver.get("bytes"), "receiver report end.sum_received.bytes"
    )
    loss_pct = receiver.get("lost_percent")
    if isinstance(loss_pct, bool) or not isinstance(loss_pct, (int, float)):
        raise ValueError(
            "receiver report end.sum_received.lost_percent must be a number"
        )
    if not math.isfinite(float(loss_pct)) or not 0.0 <= float(loss_pct) <= 100.0:
        raise ValueError(
            f"receiver report end.sum_received.lost_percent must be within "
            f"[0, 100], got {loss_pct!r}"
        )
    return {
        **counts,
        "received_bytes": received_bytes,
        "duration_s": seconds,
        "goodput_bps": (received_bytes * 8) / seconds,
        "loss_pct": float(loss_pct),
    }


def parse_client_counts(source: Any) -> dict[str, int]:
    """Parse one iperf3 client (sender-side) JSON report into its sent count.

    The client report's ``end.sum_sent.packets`` is the number of datagrams
    the client SENT; it cross-checks the receiver report (the receiver is
    the source of received packets and ``out_of_order``, never the
    client).  Returns ``{"sent_packets": int}``.
    """
    document = _load_json_document(source, "iperf3 client report")
    end = document.get("end")
    if not isinstance(end, dict):
        raise ValueError("client report has no 'end' object")
    sender = end.get("sum_sent")
    if not isinstance(sender, dict):
        raise ValueError(
            "client report has no end.sum_sent object (the sender-side sum)"
        )
    sent = _require_count(
        sender.get("packets"), "client report end.sum_sent.packets (datagrams sent)"
    )
    return {"sent_packets": sent}


def parse_controller_poll_log(path: str | Path) -> list[dict[str, Any]]:
    """Parse ``raw/controller_polls.jsonl`` (one poll record per line).

    Each record is exactly ``{"schema": "mapleleaf.controller-poll-v1",
    "policy_id", "poll_index", "monotonic_s", "timestamp_s", "interval_s",
    "nominal_interval_s", "interfaces_read", "status"}`` with ``status``
    one of ``warm-up``/``decided``/``error`` and ``interval_s`` null on
    the first poll.
    """
    text = Path(path).read_text(encoding="utf-8")
    records: list[dict[str, Any]] = []
    for position, line in enumerate(text.splitlines()):
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError(f"poll log line {position} is not a JSON object")
        expected = {
            "schema",
            "policy_id",
            "poll_index",
            "monotonic_s",
            "timestamp_s",
            "interval_s",
            "nominal_interval_s",
            "interfaces_read",
            "status",
        }
        missing = sorted(expected - set(record))
        unknown = sorted(set(record) - expected)
        if missing or unknown:
            raise ValueError(
                f"poll log line {position} must have exactly the keys "
                f"{sorted(expected)}; missing: {missing}, unexpected: {unknown}"
            )
        if record["schema"] != CONTROLLER_POLL_SCHEMA:
            raise ValueError(
                f"poll log line {position}: schema must be {CONTROLLER_POLL_SCHEMA!r}"
            )
        if not isinstance(record["policy_id"], str) or not record["policy_id"]:
            raise ValueError(f"poll log line {position}: policy_id must be a non-empty string")
        value = record["poll_index"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"poll log line {position}: poll_index must be an integer >= 0")
        names = record["interfaces_read"]
        if (not isinstance(names, list)
                or not all(isinstance(name, str) and name for name in names)
                or names != sorted(set(names))):
            raise ValueError(
                f"poll log line {position}: interfaces_read must be the sorted list "
                f"of unique interface names the controller read"
            )
        for key in ("monotonic_s", "timestamp_s", "nominal_interval_s"):
            _require_finite_number(record[key], f"poll log line {position}: {key}")
        if record["monotonic_s"] < 0:
            raise ValueError(f"poll log line {position}: monotonic_s must be >= 0")
        if record["nominal_interval_s"] <= 0:
            raise ValueError(f"poll log line {position}: nominal_interval_s must be > 0")
        interval = record["interval_s"]
        if interval is not None:
            _require_finite_number(interval, f"poll log line {position}: interval_s")
            if interval <= 0:
                raise ValueError(f"poll log line {position}: interval_s must be > 0")
        if record["status"] not in ("warm-up", "decided", "error"):
            raise ValueError(
                f"poll log line {position}: status must be one of "
                f"('warm-up', 'decided', 'error'), got {record['status']!r}"
            )
        records.append(record)
    if not records:
        raise ValueError("no poll records")
    return records


def parse_environment_snapshot(source: Any, *, stage: str) -> dict[str, Any]:
    """Parse one ``capture/environment_<stage>.json`` snapshot.

    Exactly the constraints the collector relies on: a JSON object with
    the schema const ``mapleleaf.environment-snapshot-v1`` and a
    ``stage`` matching the file it was read from.  All other fields are
    environment evidence and are preserved as read.
    """
    document = _load_json_document(source, "environment snapshot")
    for key in ("schema", "stage"):
        if key not in document:
            raise ValueError(f"environment snapshot is missing the {key!r} key")
    if document["schema"] != ENVIRONMENT_SNAPSHOT_SCHEMA:
        raise ValueError(
            f"environment snapshot schema must be {ENVIRONMENT_SNAPSHOT_SCHEMA!r}, "
            f"got {document['schema']!r}"
        )
    if document["stage"] != stage:
        raise ValueError(
            f"environment snapshot stage must be {stage!r}, got {document['stage']!r}"
        )
    return document


def parse_controller_cpu_record(source: Any) -> dict[str, Any]:
    """Parse ``capture/controller_cpu.json`` (path or mapping).

    Exactly the keys ``schema`` (const ``mapleleaf.controller-cpu-v1``),
    ``pid``, ``clock_ticks_per_s``, ``utime_ticks_start``,
    ``stime_ticks_start``, ``utime_ticks_end``, ``stime_ticks_end``,
    ``monotonic_start_s`` and ``monotonic_end_s``: the controller's CPU
    time in ``/proc`` clock ticks (``utime``+``stime``) sampled around the
    trial, with the raw monotonic seconds of both samples.  Returns the
    CPU summary used in the capture diagnostics: ``cpu_seconds``
    (``(utime_end - utime_start) + (stime_end - stime_start)`` ticks
    divided by ``clock_ticks_per_s``), ``elapsed_s`` and ``cpu_fraction``.
    """
    document = _load_json_document(source, "controller CPU record")
    expected = set(_CONTROLLER_CPU_KEYS)
    missing = sorted(expected - set(document))
    unknown = sorted(set(document) - expected)
    if missing or unknown:
        raise ValueError(
            f"controller CPU record must have exactly the keys "
            f"{sorted(expected)}; missing: {missing}, unexpected: {unknown}"
        )
    if document["schema"] != CONTROLLER_CPU_SCHEMA:
        raise ValueError(
            f"controller CPU record schema must be {CONTROLLER_CPU_SCHEMA!r}, "
            f"got {document['schema']!r}"
        )
    pid = _require_count(document["pid"], "controller CPU record pid")
    if pid < 1:
        raise ValueError(f"controller CPU record pid must be >= 1, got {pid}")
    ticks_per_s = _require_count(
        document["clock_ticks_per_s"], "controller CPU record clock_ticks_per_s"
    )
    if ticks_per_s < 1:
        raise ValueError(
            f"controller CPU record clock_ticks_per_s must be >= 1, got {ticks_per_s}"
        )
    ticks: dict[str, int] = {}
    for key in ("utime_ticks_start", "stime_ticks_start", "utime_ticks_end", "stime_ticks_end"):
        ticks[key] = _require_count(document[key], f"controller CPU record {key}")
    if ticks["utime_ticks_end"] < ticks["utime_ticks_start"]:
        raise ValueError(
            "controller CPU record utime_ticks_end precedes utime_ticks_start; "
            "CPU time never runs backward"
        )
    if ticks["stime_ticks_end"] < ticks["stime_ticks_start"]:
        raise ValueError(
            "controller CPU record stime_ticks_end precedes stime_ticks_start; "
            "CPU time never runs backward"
        )
    start = _require_finite_number(
        document["monotonic_start_s"], "controller CPU record monotonic_start_s", minimum=0.0
    )
    end = _require_finite_number(
        document["monotonic_end_s"], "controller CPU record monotonic_end_s", minimum=0.0
    )
    if not end > start:
        raise ValueError(
            f"controller CPU record monotonic_end_s must be after "
            f"monotonic_start_s, got [{start}, {end}]"
        )
    if end >= MONOTONIC_SCALE_LIMIT_S:
        raise ValueError(
            "controller CPU record monotonic_end_s is on the unix-epoch "
            "wall-clock scale; raw monotonic clocks read time since boot"
        )
    cpu_ticks = (ticks["utime_ticks_end"] - ticks["utime_ticks_start"]) + (
        ticks["stime_ticks_end"] - ticks["stime_ticks_start"]
    )
    return {
        "cpu_seconds": cpu_ticks / ticks_per_s,
        "elapsed_s": end - start,
        "cpu_fraction": (cpu_ticks / ticks_per_s) / (end - start),
    }


_MONO_STAMP = re.compile(r"^#\s*mono\s+(\d+(?:\.\d+)?)\s*$")
_HTB_QDISC_LINE = re.compile(r"^qdisc\s+htb\s+\d+:")
_NETEM_QDISC_LINE = re.compile(r"^qdisc\s+netem\s+\S+\s+parent\s+\S+")
_NETEM_LIMIT = re.compile(r"\blimit\s+(\d+)\b")
#: Exact text backlog: ``backlog <bytes>b <packets>p`` with the raw integer
#: byte count iproute2 prints below 1 KiB (or off a KiB boundary).
_BACKLOG_LINE = re.compile(r"^backlog\s+(\d+)b\s+(\d+)p\b")
#: Rounded text backlog: iproute2's ``sprint_size`` prints sizes at and
#: above 1 KiB as ``%gKb`` (within 16 bytes of a KiB multiple) and sizes
#: at and above 1 MiB as ``%gMb`` (within 1 KiB of a MiB multiple), so
#: the exact integer byte count is LOST in the text form.
_BACKLOG_ROUNDED_LINE = re.compile(
    r"^backlog\s+(\d+(?:\.\d+)?)\s*[KkMmGg]b\s+(\d+)p\b"
)
_CLASS_HTB_LINE = re.compile(r"^class\s+htb\s+\S+\s+.*?\brate\s+([\d.]+)([kmg]?)bit", re.IGNORECASE)
_RATE_UNITS = {"": 1, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000}


def _parse_htb_rate(line: str) -> int:
    match = _CLASS_HTB_LINE.match(line)
    if match is None:
        raise ValueError(f"tc class line without an integral HTB rate: {line!r}")
    value = float(match.group(1)) * _RATE_UNITS[match.group(2).lower()]
    if value != int(value) or value < 1:
        raise ValueError(f"tc class line has a non-integral HTB rate: {line!r}")
    return int(value)


def parse_qdisc_snapshots(text: str) -> list[dict[str, Any]]:
    """Parse one ``capture/qdisc_<queue_id>.log`` snapshot file.

    Real ``tc -s qdisc show`` text, one block per sample: a
    ``# mono <seconds>`` timestamp marker, the HTB qdisc line, the netem
    qdisc line (with its ``limit <packets>`` parameter), the netem stats
    ``backlog <bytes>b <packets>p`` line, and the ``class htb ... rate
    <R><unit>bit`` line (the HTB rate is a class parameter).  A block may
    also carry the appended ``tc -s class show`` statistics of the class
    (a ``Sent`` line and a class ``backlog`` line): those class backlog
    numbers never create or replace the netem sample -- the netem sample
    comes ONLY from the netem qdisc section.

    A netem backlog line in iproute2's ROUNDED text form
    (``backlog 4712Kb 12p`` / ``backlog 4.6Mb 12p``) is rejected with an
    explicit reason: the exact integer byte count is lost there, no exact
    count is fabricated from the rounded value, and the exact-backlog
    ``tc -s -j qdisc show dev <if>`` JSON snapshot file
    (:func:`parse_qdisc_json_snapshots`) is required instead.

    Returns one ``{"monotonic_s", "htb_rate_bps", "netem_limit_packets",
    "backlog_bytes", "backlog_packets"}`` dict per block, in file order.
    """
    snapshots: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        stamp = _MONO_STAMP.match(stripped)
        if stamp is not None:
            if current is not None:
                snapshots.append(_finish_qdisc_snapshot(current))
            current = {
                "monotonic_s": float(stamp.group(1)),
                "htb_qdisc": False,
                "netem_limit": None,
                "netem_backlog": None,
                "class_rates": [],
                # Which tc section the next stats lines belong to: the
                # netem sample is attributed only inside the netem qdisc
                # section; a `class` line switches the section so that
                # appended class statistics can never create or replace
                # the netem sample.
                "open_section": None,
            }
            continue
        if current is None:
            if stripped:
                raise ValueError(
                    f"qdisc snapshot content before the first '# mono' marker: {stripped!r}"
                )
            continue
        if _HTB_QDISC_LINE.match(stripped):
            current["htb_qdisc"] = True
            current["open_section"] = "htb"
        elif _NETEM_QDISC_LINE.match(stripped):
            limit = _NETEM_LIMIT.search(stripped)
            if limit is None:
                raise ValueError(f"netem qdisc line without 'limit <packets>': {stripped!r}")
            current["netem_limit"] = int(limit.group(1))
            current["open_section"] = "netem"
        elif stripped.startswith("qdisc"):
            current["open_section"] = "other"
        elif stripped.startswith("class "):
            current["open_section"] = "class"
            if stripped.startswith("class htb "):
                current["class_rates"].append(_parse_htb_rate(stripped))
        else:
            backlog = _BACKLOG_LINE.match(stripped)
            if backlog is not None:
                if current["open_section"] == "netem":
                    current["netem_backlog"] = (int(backlog.group(1)), int(backlog.group(2)))
                # A backlog line in any other section (the HTB qdisc, an
                # unrelated qdisc, or the appended class statistics) is
                # never the netem sample.
            elif current["open_section"] == "netem" and _BACKLOG_ROUNDED_LINE.match(stripped):
                raise ValueError(
                    f"rounded text backlog at mono {current['monotonic_s']}s: "
                    f"{stripped!r}; iproute2 rounds 'tc -s qdisc show' backlog "
                    f"sizes at and above 1 KiB to Kb/Mb/Gb and the exact "
                    f"integer byte count is lost; capture exact JSON "
                    f"snapshots with 'tc -s -j qdisc show dev <if>' "
                    f"(capture/qdisc_<queue_id>.json) instead; no exact "
                    f"count is fabricated from rounded text"
                )
    if current is None:
        raise ValueError("no '# mono <seconds>' snapshot blocks")
    snapshots.append(_finish_qdisc_snapshot(current))
    return snapshots


def _finish_qdisc_snapshot(block: dict[str, Any]) -> dict[str, Any]:
    problems = []
    if not block["htb_qdisc"]:
        problems.append("no HTB qdisc line")
    if block["netem_limit"] is None:
        problems.append("no netem qdisc line with 'limit <packets>'")
    if block["netem_backlog"] is None:
        problems.append("no netem 'backlog <bytes>b <packets>p' stats line")
    if not block["class_rates"]:
        problems.append("no 'class htb ... rate' line (the HTB rate evidence)")
    elif len(block["class_rates"]) > 1:
        problems.append("multiple HTB class lines; the queue's rate is ambiguous")
    if problems:
        raise ValueError(
            f"incomplete tc snapshot at mono {block['monotonic_s']}: "
            + "; ".join(problems)
        )
    backlog_bytes, backlog_packets = block["netem_backlog"]
    return {
        "monotonic_s": block["monotonic_s"],
        "htb_rate_bps": block["class_rates"][0],
        "netem_limit_packets": block["netem_limit"],
        "backlog_bytes": backlog_bytes,
        "backlog_packets": backlog_packets,
    }


def _require_exact_int(value: Any, label: str, *, minimum: int) -> int:
    """Require an exact JSON integer (never a bool, float or string)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an exact integer, got {value!r}")
    if value < minimum:
        raise ValueError(f"{label} must be >= {minimum}, got {value}")
    return value


def _finish_qdisc_json_snapshot(
    monotonic_s: float, entries: Any
) -> dict[str, Any]:
    """Extract one snapshot's evidence from a ``tc -j`` JSON array."""
    label = f"JSON qdisc snapshot at mono {monotonic_s}s"
    if not isinstance(entries, list):
        raise ValueError(
            f"{label} did not decode to a JSON array of tc qdisc/class "
            f"objects, got {type(entries).__name__}"
        )
    root_htb = 0
    netem: dict[str, Any] | None = None
    htb_classes: list[dict[str, Any]] = []
    for position, entry in enumerate(entries):
        entry_label = f"{label}[{position}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{entry_label} must be a JSON object, got {type(entry).__name__}")
        if "kind" in entry:
            # A qdisc object from `tc -s -j qdisc show dev <if>`.
            if entry["kind"] == "htb":
                if entry.get("root") is True:
                    root_htb += 1
            elif entry["kind"] == "netem":
                if netem is not None:
                    raise ValueError(
                        f"{label} has multiple netem qdisc objects; the "
                        f"queue's netem qdisc is ambiguous"
                    )
                netem = entry
        elif "class" in entry:
            # A class object from `tc -j -s class show dev <if>`; the HTB
            # rate is a CLASS parameter.  The class object carries its own
            # statistics too, and those are deliberately NOT read: the
            # netem sample comes only from the netem qdisc object above.
            if entry["class"] == "htb":
                htb_classes.append(entry)
    problems: list[str] = []
    if root_htb == 0:
        problems.append("no root HTB qdisc object (kind 'htb' with root true)")
    elif root_htb > 1:
        problems.append("multiple root HTB qdisc objects; the queue's HTB qdisc is ambiguous")
    if netem is None:
        problems.append("no netem qdisc object (kind 'netem')")
    if not htb_classes:
        problems.append("no HTB class object (class 'htb') with a rate (the HTB rate evidence)")
    elif len(htb_classes) > 1:
        problems.append("multiple HTB class objects; the queue's rate is ambiguous")
    if problems:
        raise ValueError(f"incomplete tc JSON snapshot at mono {monotonic_s}s: " + "; ".join(problems))

    options = netem["options"] if "options" in netem else None
    if not isinstance(options, dict) or "limit" not in options:
        raise ValueError(
            f"{label}: the netem qdisc object has no options.limit (the "
            f"netem queue limit in packets)"
        )
    netem_limit = _require_exact_int(
        options["limit"], f"{label}: netem options.limit", minimum=1
    )
    for key in ("backlog", "qlen"):
        if key not in netem:
            raise ValueError(
                f"{label}: the netem qdisc object lacks the exact integer "
                f"stats key {key!r} ({'bytes' if key == 'backlog' else 'packets'}); "
                f"'tc -s -j qdisc show dev <if>' prints the exact backlog as "
                f"'backlog' (bytes) and 'qlen' (packets)"
            )
    backlog_bytes = _require_exact_int(
        netem["backlog"], f"{label}: netem stats backlog (exact bytes)", minimum=0
    )
    backlog_packets = _require_exact_int(
        netem["qlen"], f"{label}: netem stats qlen (exact packets)", minimum=0
    )
    htb_class = htb_classes[0]
    if "rate" not in htb_class:
        nested = htb_class.get("options")
        hint = (
            "; it carries options.rate instead, which is not the iproute2 "
            "layout, so its unit cannot be trusted"
            if isinstance(nested, dict) and "rate" in nested else ""
        )
        raise ValueError(
            f"{label}: the HTB class object has no top-level 'rate' (iproute2 "
            f"prints HTB class parameters directly in the class object, "
            f"with the rate in bytes per second){hint}"
        )
    # iproute2's JSON rate printer emits the kernel rate unchanged, in
    # BYTES per second; only its text form converts to bits.  Convert to
    # bit/s exactly.
    htb_rate_bps = 8 * _require_exact_int(
        htb_class["rate"], f"{label}: HTB class rate (bytes/s)", minimum=1
    )
    return {
        "monotonic_s": monotonic_s,
        "htb_rate_bps": htb_rate_bps,
        "netem_limit_packets": netem_limit,
        "backlog_bytes": backlog_bytes,
        "backlog_packets": backlog_packets,
    }


def parse_qdisc_json_snapshots(text: str) -> list[dict[str, Any]]:
    """Parse one ``capture/qdisc_<queue_id>.json`` snapshot file (M5F).

    Exact-backlog JSON snapshots in the established raw block layout: one
    block per sample, each block starting with the ``# mono <raw
    monotonic seconds>`` marker line followed by the verbatim JSON the
    live collector captured -- the array printed by
    ``tc -s -j qdisc show dev <if>`` (qdisc objects with FLAT stats keys:
    ``backlog`` is the exact backlog in BYTES and ``qlen`` the backlog in
    PACKETS, as raw integers -- JSON mode never applies the ``Kb``/``Mb``
    size rounding of the text form) followed by the array printed by
    ``tc -j -s class show dev <if>`` (class objects; the HTB rate is a
    CLASS parameter, so the class objects provide the same rate evidence
    the text layout takes from its ``class htb ... rate`` line).

    Appended class statistics (the class objects' nested ``stats``) are
    deliberately ignored: the netem sample comes only from the netem
    qdisc object, so class statistics can never create or replace a
    netem sample.

    Returns one ``{"monotonic_s", "htb_rate_bps", "netem_limit_packets",
    "backlog_bytes", "backlog_packets"}`` dict per block, in file order --
    the same snapshot shape as :func:`parse_qdisc_snapshots`.
    """
    blocks: list[tuple[float, list[str]]] = []
    current: tuple[float, list[str]] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        stamp = _MONO_STAMP.match(stripped)
        if stamp is not None:
            if current is not None:
                blocks.append(current)
            current = (float(stamp.group(1)), [])
            continue
        if current is None:
            if stripped:
                raise ValueError(
                    f"qdisc snapshot content before the first '# mono' marker: {stripped!r}"
                )
            continue
        current[1].append(line)
    if current is None:
        raise ValueError("no '# mono <seconds>' snapshot blocks")
    blocks.append(current)

    snapshots: list[dict[str, Any]] = []
    for monotonic_s, payload_lines in blocks:
        entries = json.loads("\n".join(payload_lines))
        snapshots.append(_finish_qdisc_json_snapshot(monotonic_s, entries))
    return snapshots


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------


def _report(
    root: Path,
    source_execution_mode: str,
    *,
    ready: bool,
    reasons: list[str],
    document: dict[str, Any] | None = None,
    validation: dict[str, Any] | None = None,
    capture_kind: str = MEASURED_KIND,
    fixture_marker: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": COLLECTION_REPORT_SCHEMA,
        "status": "ready" if ready else "blocked",
        "ready": ready,
        "capture_kind": capture_kind,
        # The synthetic fixture marker (the run-relative marker file
        # path) is exposed in EVERY readiness report, ready or blocked,
        # so synthetic live-format provenance is always visible.
        "fixture_marker": fixture_marker,
        "source_execution_mode": source_execution_mode,
        "run_dir": str(root),
        "reasons": list(reasons),
        "capture": document,
        "validation": validation,
    }


def _phase_probe_summary(
    phases: list[dict[str, Any]], anchor: dict[str, Any], observations: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Per-phase probe statistics using the same order-defined helper as the validator.

    Both the collector and ``measurement_evidence._validate_probe_summary``
    compute ``rtt_mean_ms`` with :func:`mapleleaf.numeric.sequential_float_sum`
    over ``rtt / len(rtts)`` so serialized capture documents stay
    byte-identical across Python versions (matching Python <= 3.11) and agree
    bit-for-bit with the validator's recomputation (which also permits
    ``rel_tol=1e-9, abs_tol=1e-9`` when validating external documents).
    """
    per_phase: dict[str, list[float]] = {phase["phase_id"]: [] for phase in phases}
    for observation in observations:
        relative_s = observation["wall_time_s"] - anchor["wall_time_s"]
        for phase in phases:
            if phase["start_s"] <= relative_s < phase["end_s"]:
                per_phase[phase["phase_id"]].append(observation["rtt_ms"])
                break
    summary: dict[str, dict[str, Any]] = {}
    for phase in phases:
        rtts = per_phase[phase["phase_id"]]
        if rtts:
            ordered = sorted(rtts)
            rank = max(1, math.ceil(0.95 * len(ordered)))
            summary[phase["phase_id"]] = {
                "sample_count": len(rtts),
                "rtt_mean_ms": sequential_float_sum(rtt / len(rtts) for rtt in rtts),
                "rtt_p95_ms": ordered[rank - 1],
            }
        else:
            summary[phase["phase_id"]] = {
                "sample_count": 0,
                "rtt_mean_ms": 0.0,
                "rtt_p95_ms": 0.0,
            }
    return summary


def _map_route_events(
    events: list[Any], anchor: dict[str, Any]
) -> list[dict[str, Any]]:
    """Map raw controller events onto the capture's closed event vocabulary.

    ``flow_mod_install`` at or before the anchor is the initial
    ``route-add``; after the anchor it is a mid-trial ``route-change``.
    ``flow_mod_remove`` is a ``route-remove``; ``table-miss`` packet-in
    events keep their name; every other lifecycle event is ``other``.
    """
    mapped: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda e: e.monotonic_s):
        if event.event_type == "flow_mod_install":
            event_type = "route-add" if event.monotonic_s - anchor["monotonic_s"] <= _EPS else "route-change"
        elif event.event_type == "flow_mod_remove":
            event_type = "route-remove"
        elif event.event_type == "table-miss":
            event_type = "table-miss"
        else:
            event_type = "other"
        mapped.append({"monotonic_s": event.monotonic_s, "event_type": event_type})
    return mapped


def _probe_monotonic(
    observations: list[dict[str, Any]], anchor: dict[str, Any]
) -> list[float]:
    """Probe reply wall times converted to the monotonic scale.

    This is a recorded-origin conversion through the shared anchor's
    wall-minus-monotonic offset -- the anchor pair is exactly the persisted
    mapping between the two clocks, so no origin is inferred from data.
    """
    offset = anchor["wall_time_s"] - anchor["monotonic_s"]
    return [observation["wall_time_s"] - offset for observation in observations]


def _derive_transitions(
    switch_decisions: list[dict[str, Any]],
    events: list[Any],
    observations: list[dict[str, Any]],
    anchor: dict[str, Any],
    trial_duration_s: float,
    *,
    batch: bool = False,
    grace_s: float = 0.0,
    probe_interval_s: float | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Derive transition records aligned to rule application and probe gaps.

    One transition per in-window ``switch-route`` decision, numbered
    ``swap-001``... in decision order.  Legacy layout: the rule application
    is the first unconsumed mid-trial ``flow_mod_install`` whose route
    matches the decision's new route at or after the decision time (the
    M5E single-install behaviour, unchanged).  M6A.1 layout (``batch``):
    the application is one BATCH of installs -- every install carrying the
    decision's target route at or after the decision, before the next
    switch-route decision and before the trial end plus ``grace_s`` --
    whose completion is the latest monotonic time in the batch; the batch
    must cover every managed switch on the target route.  The delivery
    bracket comes from the probe replies around the application; when the
    application completes after the last recorded delivery and the trial
    ends before a further delivery was due (less than one probe interval
    remains), the gap is right-censored and the transition id is reported
    in ``censored`` instead of a transition record.  Nothing is imputed: a
    missing batch, coverage or bracket is an explicit reason.
    """
    reasons: list[str] = []
    anchor_mono = anchor["monotonic_s"]
    trial_end_mono = anchor_mono + trial_duration_s
    installs = [
        event
        for event in events
        if event.event_type == "flow_mod_install"
        and 0 < event.monotonic_s - anchor_mono - _EPS < trial_duration_s
    ]
    probe_monos = _probe_monotonic(observations, anchor)
    used: set[int] = set()
    transitions: list[dict[str, Any]] = []
    censored: list[str] = []

    def _record(transition_id: str, applied: float) -> None:
        before = max((m for m in probe_monos if m < applied), default=None)
        after = min((m for m in probe_monos if m > applied), default=None)
        if before is None:
            reasons.append(
                f"incomplete: transition {transition_id} has no probe delivery "
                f"bracket around the rule application at monotonic {applied}s "
                f"(last delivery before and first delivery after are both required)"
            )
            return
        if after is None:
            # Bounded censoring: the delivery stream ended before the
            # application completed, and the trial ends before a further
            # delivery was due (less than one probe interval remains).
            # The gap is right-censored by the trial end -- recorded as a
            # censored transition id, never imputed as a delivery.
            if (
                probe_interval_s is not None
                and probe_interval_s > 0
                and trial_end_mono - applied < probe_interval_s + _EPS
                and applied >= (max(probe_monos) if probe_monos else -math.inf)
            ):
                censored.append(transition_id)
                return
            reasons.append(
                f"incomplete: transition {transition_id} has no probe delivery "
                f"bracket around the rule application at monotonic {applied}s "
                f"(last delivery before and first delivery after are both required)"
            )
            return
        transitions.append(
            {
                "transition_id": transition_id,
                "rule_applied_monotonic_s": applied,
                "last_delivery_before_monotonic_s": before,
                "first_delivery_after_monotonic_s": after,
                "packet_delivery_gap_ms": (after - before) * 1000.0,
            }
        )

    if not batch:
        # Legacy layout: exactly the M5E single-install pairing.
        for index, decision in enumerate(switch_decisions):
            target_route = list(decision["route"])
            transition_id = f"swap-{index + 1:03d}"
            match = None
            for position, event in enumerate(installs):
                if position in used:
                    continue
                if event.monotonic_s + _EPS < decision["monotonic_s"]:
                    continue
                if list(event.detail.get("route") or []) == target_route:
                    match = position
                    break
            if match is None:
                reasons.append(
                    f"inconsistent: switch-route decision {transition_id} at monotonic "
                    f"{decision['monotonic_s']}s has no matching route rule application "
                    f"event (a mid-trial flow_mod_install carrying route {target_route})"
                )
                continue
            used.add(match)
            _record(transition_id, installs[match].monotonic_s)
        for position, event in enumerate(installs):
            if position not in used:
                reasons.append(
                    f"inconsistent: mid-trial flow_mod_install at monotonic "
                    f"{event.monotonic_s}s has no matching switch-route decision"
                )
        return transitions, reasons, censored

    # M6A.1 layout: batched applications over the same decision window as
    # installs.  Decisions outside (0, trial_duration_s) are diagnostics
    # only -- the live controller keeps polling until teardown -- and so
    # are the installs they emit after the trial end.
    managed_switches = {event.switch_id for event in events if event.switch_id}
    batch_candidates = [
        event
        for event in events
        if event.event_type == "flow_mod_install"
        and 0 < event.monotonic_s - anchor_mono - _EPS
        < trial_duration_s + max(0.0, grace_s)
    ]
    in_window_positions = [
        position
        for position, decision in enumerate(switch_decisions)
        if 0 < decision["monotonic_s"] - anchor_mono < trial_duration_s
    ]
    for ordinal, position in enumerate(in_window_positions):
        decision = switch_decisions[position]
        target_route = list(decision["route"])
        transition_id = f"swap-{ordinal + 1:03d}"
        next_decision_mono = (
            switch_decisions[position + 1]["monotonic_s"]
            if position + 1 < len(switch_decisions)
            else math.inf
        )
        window_end = min(next_decision_mono, trial_end_mono + max(0.0, grace_s))
        application = [
            event
            for index, event in enumerate(batch_candidates)
            if index not in used
            and not event.monotonic_s + _EPS < decision["monotonic_s"]
            and event.monotonic_s < window_end
            and list(event.detail.get("route") or []) == target_route
        ]
        if not application:
            reasons.append(
                f"inconsistent: switch-route decision {transition_id} at monotonic "
                f"{decision['monotonic_s']}s has no matching route rule application "
                f"event (a mid-trial flow_mod_install carrying route {target_route})"
            )
            continue
        used.update(
            index
            for index, event in enumerate(batch_candidates)
            if any(event is candidate for candidate in application)
        )
        covered_switches = {event.switch_id for event in application}
        expected_switches = [node for node in target_route if node in managed_switches]
        missing_switches = [
            node for node in expected_switches if node not in covered_switches
        ]
        if missing_switches:
            reasons.append(
                f"inconsistent: the route rule application batch of switch-route "
                f"decision {transition_id} (route {target_route}, completed at "
                f"monotonic {max(e.monotonic_s for e in application)}s) does not "
                f"cover the expected switch(es) {missing_switches} on the target "
                f"route; the controller emits one route-carrying install per "
                f"flow-mod spec per switch on the path"
            )
            continue
        _record(transition_id, max(event.monotonic_s for event in application))
    for index, event in enumerate(batch_candidates):
        if index in used:
            continue
        if event.monotonic_s - anchor_mono - _EPS < trial_duration_s:
            reasons.append(
                f"inconsistent: mid-trial flow_mod_install at monotonic "
                f"{event.monotonic_s}s has no matching switch-route decision"
            )
    return transitions, reasons, censored


def _check_clock_offsets(
    entries: list[tuple[float, float]], anchor: dict[str, Any], label: str, reasons: list[str]
) -> None:
    """Verify wall/monotonic pairs share the anchor's offset (never repair)."""
    offset = anchor["wall_time_s"] - anchor["monotonic_s"]
    for index, (wall, monotonic) in enumerate(entries):
        entry_offset = wall - monotonic
        if abs(entry_offset - offset) > CLOCK_OFFSET_TOLERANCE_S:
            reasons.append(
                f"clock: {label} entry {index} wall/monotonic offset "
                f"{entry_offset}s disagrees with the shared anchor offset "
                f"{offset}s; the wall and monotonic scales are never mixed, "
                f"converted or repaired"
            )
            break


# ---------------------------------------------------------------------------
# M6A.1 evidence classes (layout "m6a1")
# ---------------------------------------------------------------------------


def _check_link_counter_telemetry(
    samples: list[Any],
    planned_interfaces: list[str],
    nominal_interval_s: float,
    trial_duration_s: float,
    reasons: list[str],
) -> None:
    """Directional access-port telemetry checks (contract 3.3).

    Requires ``rx_bytes``/``tx_bytes`` for every planned interface on
    every poll, reports the actual poll intervals (a gap above 1.5x the
    nominal interval blocks) and blocks on any counter reset or
    regression.
    """
    by_interface: dict[str, list[Any]] = {name: [] for name in planned_interfaces}
    poll_times: dict[float, set[str]] = {}
    for sample in samples:
        if sample.interface_name in by_interface:
            by_interface[sample.interface_name].append(sample)
        poll_times.setdefault(sample.elapsed_s, set()).add(sample.interface_name)
    for interface in planned_interfaces:
        if not by_interface[interface]:
            reasons.append(
                f"missing: raw/link_counters.jsonl - no directional telemetry "
                f"for planned interface {interface!r} (rx_bytes and tx_bytes "
                f"are required on every poll)"
            )
    ordered_times = sorted(poll_times)
    if len(ordered_times) >= 2:
        for earlier, later in zip(ordered_times, ordered_times[1:]):
            gap = later - earlier
            if gap > POLL_GAP_FACTOR * nominal_interval_s:
                reasons.append(
                    f"invalid: raw/link_counters.jsonl - poll gap {gap}s "
                    f"exceeds {POLL_GAP_FACTOR}x the nominal interval "
                    f"{nominal_interval_s}s"
                )
                break
    if ordered_times:
        first, last = ordered_times[0], ordered_times[-1]
        if first > nominal_interval_s + _EPS:
            reasons.append(
                f"incomplete: raw/link_counters.jsonl - first counter poll is "
                f"at {first}s, later than one nominal interval {nominal_interval_s}s "
                f"from the anchor"
            )
        if last < trial_duration_s - POLL_GAP_FACTOR * nominal_interval_s - _EPS:
            reasons.append(
                f"incomplete: raw/link_counters.jsonl - last counter poll is "
                f"at {last}s, the trial ran {trial_duration_s}s; coverage of "
                f"the trial is incomplete"
            )
    for poll_time, present in sorted(poll_times.items()):
        missing = [name for name in planned_interfaces if name not in present]
        if missing:
            reasons.append(
                f"incomplete: raw/link_counters.jsonl - poll at {poll_time}s is "
                f"missing directional counters for planned interface(s) {missing}"
            )
    for interface, interface_samples in sorted(by_interface.items()):
        if not interface_samples:
            continue
        interface_samples.sort(key=lambda s: s.elapsed_s)
        for key in ("tx_bytes", "rx_bytes", "tx_packets", "rx_packets"):
            previous = None
            for sample in interface_samples:
                value = getattr(sample, key)
                if previous is not None and value < previous:
                    reasons.append(
                        f"inconsistent: raw/link_counters.jsonl - interface "
                        f"{interface!r} {key} regressed from {previous} to "
                        f"{value} at {sample.elapsed_s}s; a counter reset or "
                        f"regression blocks readiness"
                    )
                    break
                previous = value


def _check_controller_poll_log(
    records: list[dict[str, Any]],
    *,
    expected_policy_id: str | None,
    planned_interfaces: Sequence[str],
    trial_duration_s: float,
    anchor: dict[str, Any],
    nominal_fallback_s: float,
    reasons: list[str],
) -> dict[str, Any]:
    """Validate ``raw/controller_polls.jsonl`` and summarise the poll loop.

    In-trial polls (monotonic time at or before the trial end) are held to
    the full contract: an error poll, a gap above 1.5x the nominal
    interval or a poll that did not read every planned interface blocks
    readiness.  Polls AFTER the trial end (the live controller keeps
    polling until teardown) are teardown diagnostics: their error polls,
    gaps and missing interfaces are recorded as non-blocking
    ``teardown_notes`` in the summary, never as blocking reasons.
    """
    trial_end_mono = anchor["monotonic_s"] + trial_duration_s

    def _is_teardown(record: dict[str, Any]) -> bool:
        return record["monotonic_s"] > trial_end_mono

    teardown_notes: list[str] = []
    summary = {
        "poll_count": len(records),
        "nominal_interval_s": records[0]["nominal_interval_s"],
        "error_polls": sum(1 for r in records if r["status"] == "error"),
        "max_interval_s": None,
        "mean_interval_s": None,
        "span": [
            records[0]["monotonic_s"] - anchor["monotonic_s"],
            records[-1]["monotonic_s"] - anchor["monotonic_s"],
        ],
        "teardown_notes": teardown_notes,
    }
    for record in records:
        if record["status"] != "error":
            continue
        if _is_teardown(record):
            teardown_notes.append(
                f"poll {record['poll_index']} after the trial end has status "
                f"'error' (teardown; recorded, not blocking)"
            )
        else:
            reasons.append(
                f"invalid: {_POLL_LOG_REL} - poll {record['poll_index']} has "
                f"status 'error'; an error poll blocks readiness"
            )
            break
    for record in records:
        if expected_policy_id is not None and record["policy_id"] != expected_policy_id:
            reasons.append(
                f"inconsistent: {_POLL_LOG_REL} - poll {record['poll_index']} "
                f"names policy {record['policy_id']!r}, expected "
                f"{expected_policy_id!r}"
            )
            break
    monotonics = [r["monotonic_s"] for r in records]
    if any(later <= earlier for earlier, later in zip(monotonics, monotonics[1:])):
        reasons.append(
            f"invalid: {_POLL_LOG_REL} - monotonic timestamps are not strictly "
            f"increasing"
        )
    indices = [r["poll_index"] for r in records]
    if any(later <= earlier for earlier, later in zip(indices, indices[1:])):
        reasons.append(
            f"invalid: {_POLL_LOG_REL} - poll_index values are not strictly "
            f"increasing"
        )
    if records[0]["interval_s"] is not None:
        reasons.append(
            f"invalid: {_POLL_LOG_REL} - the first poll's interval_s must be "
            f"null, got {records[0]['interval_s']!r}"
        )
    intervals = [r["interval_s"] for r in records[1:]]
    derived = [
        later - earlier for earlier, later in zip(monotonics, monotonics[1:])
    ]
    for recorded, actual in zip(intervals, derived):
        if recorded is None or abs(recorded - actual) > _EPS:
            reasons.append(
                f"inconsistent: {_POLL_LOG_REL} - recorded interval_s "
                f"{recorded!r} disagrees with the monotonic clock difference "
                f"{actual!r}"
            )
            break
    summary["max_interval_s"] = max(intervals) if intervals else None
    summary["mean_interval_s"] = (
        sequential_float_sum(intervals) / len(intervals) if intervals else None
    )
    nominal = summary["nominal_interval_s"]
    for interval, later_record in zip(intervals, records[1:]):
        if interval > POLL_GAP_FACTOR * nominal:
            if _is_teardown(later_record):
                # The gap ENDS after the trial end: a teardown boundary,
                # not an in-trial coverage failure.
                teardown_notes.append(
                    f"poll gap {interval}s up to poll "
                    f"{later_record['poll_index']} crosses the trial end "
                    f"(teardown; recorded, not blocking)"
                )
            else:
                reasons.append(
                    f"invalid: {_POLL_LOG_REL} - poll gap {interval}s exceeds "
                    f"{POLL_GAP_FACTOR}x the nominal interval {nominal}s"
                )
                break
    for record in records:
        if record["status"] == "error":
            continue  # error polls are reported separately; they may stop early
        missing = sorted(set(planned_interfaces) - set(record["interfaces_read"]))
        if missing:
            if _is_teardown(record):
                teardown_notes.append(
                    f"poll {record['poll_index']} after the trial end did not "
                    f"read the planned interfaces {missing} (teardown; recorded, "
                    f"not blocking)"
                )
            else:
                reasons.append(
                    f"inconsistent: {_POLL_LOG_REL} - poll {record['poll_index']} "
                    f"did not read the planned interfaces {missing}"
                )
                break
    first_relative = records[0]["monotonic_s"] - anchor["monotonic_s"]
    in_trial = [r for r in records if not _is_teardown(r)]
    if not in_trial:
        reasons.append(
            f"incomplete: {_POLL_LOG_REL} - no poll falls at or before the "
            f"trial end {trial_duration_s}s; poll coverage is incomplete"
        )
    else:
        last_relative = in_trial[-1]["monotonic_s"] - anchor["monotonic_s"]
        if last_relative < trial_duration_s - POLL_GAP_FACTOR * nominal:
            reasons.append(
                f"incomplete: {_POLL_LOG_REL} - the last in-trial poll is at "
                f"{last_relative}s elapsed, before the trial end "
                f"{trial_duration_s}s; poll coverage is incomplete"
            )
    if first_relative > 2.0 * nominal:
        reasons.append(
            f"incomplete: {_POLL_LOG_REL} - the first poll is at "
            f"{first_relative}s elapsed, later than two nominal intervals"
        )
    _check_clock_offsets(
        [(r["timestamp_s"], r["monotonic_s"]) for r in records], anchor, _POLL_LOG_REL, reasons
    )
    return summary

def _first_switch_phase(
    switch_decisions: list[dict[str, Any]],
    anchor: dict[str, Any],
    phases: list[dict[str, Any]],
) -> str:
    """Amendment 6.5: the phase of the first route switch, or 'none'."""
    if not switch_decisions:
        return "none"
    relative_s = switch_decisions[0]["monotonic_s"] - anchor["monotonic_s"]
    for phase in phases:
        if phase["start_s"] <= relative_s < phase["end_s"]:
            return phase["phase_id"]
    return "inter-phase"


def _probe_duplicate_counts(
    ping_text: str, anchor: dict[str, Any], phases: list[dict[str, Any]]
) -> dict[str, Any]:
    """Count ping duplicate (DUP!) replies in total and per phase.

    Duplicate replies carry ping's trailing ``(DUP!)`` marker; they never
    add a received packet or an RTT sample (M5F behaviour, unchanged).
    A duplicate's wall timestamp places it in a phase half-open window
    exactly like a regular reply.  The statistics block's ``+N
    duplicates`` clause is parsed and cross-checked against the counted
    DUP lines: a disagreement is an explicit inconsistency.
    """
    dup_lines = [
        line for line in ping_text.splitlines() if "(DUP!)" in line and _DUP_STAMP.search(line)
    ]
    by_phase = {phase["phase_id"]: 0 for phase in phases}
    for line in dup_lines:
        wall = float(_DUP_STAMP.search(line).group(1))
        relative_s = wall - anchor["wall_time_s"]
        for phase in phases:
            if phase["start_s"] <= relative_s < phase["end_s"]:
                by_phase[phase["phase_id"]] += 1
                break
    stats_duplicates = None
    stats_match = re.search(r"\+\s*(\d+)\s+duplicates?", ping_text)
    if stats_match:
        stats_duplicates = int(stats_match.group(1))
    return {
        "total": len(dup_lines),
        "by_phase": by_phase,
        "stats_duplicates": stats_duplicates,
    }


#: A ``ping -D`` duplicate-reply line's epoch timestamp.
_DUP_STAMP = re.compile(r"^\[(\d+(?:\.\d+)?)\]")


def _check_environment_snapshots(root: Path, reasons: list[str]) -> None:
    """Both environment stages are required for an M6A.1 capture."""
    for stage in ("before", "after"):
        relative = _ENVIRONMENT_TEMPLATE.format(stage=stage)
        try:
            parse_environment_snapshot(root / relative, stage=stage)
        except FileNotFoundError:
            reasons.append(
                f"missing: {relative} - no {stage}-traffic environment "
                f"snapshot (kernel/tool versions, CPU governors, load)"
            )
        except _READ_ERRORS as error:
            reasons.append(f"invalid: {relative} - {error}")


def _check_capture_errors_log(root: Path, reasons: list[str]) -> None:
    """A non-empty ``capture/capture_errors.jsonl`` blocks readiness.

    The runner appends one ``mapleleaf.capture-error-v1`` record per failed
    capture sample (a qdisc sample whose ``tc`` call failed, an environment
    snapshot that raised, ...).  Any recorded failure means the capture is
    incomplete: readiness is blocked and the failed stages are named in
    the reason.  An unreadable file blocks too -- never a silent pass.
    """
    path = root / CAPTURE_ERRORS_REL
    if not path.exists():
        return
    try:
        lines = [
            line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {CAPTURE_ERRORS_REL} - {error}")
        return
    if not lines:
        return
    stages: set[str] = set()
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue  # the count alone blocks; a malformed line is kept out of the stage list
        if isinstance(record, dict) and isinstance(record.get("stage"), str):
            stages.add(record["stage"])
    detail = f" (stage(s): {sorted(stages)})" if stages else ""
    reasons.append(
        f"incomplete: {CAPTURE_ERRORS_REL} - {len(lines)} recorded capture "
        f"failure(s){detail}; a capture with failed samples is incomplete and "
        f"can never be ready"
    )


def _read_controller_cpu(
    root: Path, *, live: bool, reasons: list[str]
) -> dict[str, Any] | None:
    """Read the optional ``capture/controller_cpu.json`` (M6A.1 review fix).

    When present the record's CPU summary is reported in the capture
    diagnostics.  Its absence blocks only a live-mininet M6A.1 capture
    (the controller's CPU cost is amendment 6.4 evidence); for offline
    runs the record is optional and the diagnostic is ``null``.
    """
    path = root / CONTROLLER_CPU_REL
    try:
        return parse_controller_cpu_record(path)
    except FileNotFoundError:
        if live:
            reasons.append(
                f"missing: {CONTROLLER_CPU_REL} - no controller CPU record "
                f"(utime/stime ticks and monotonic span of the controller "
                f"process); a live-mininet M6A.1 capture requires it"
            )
        return None
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {CONTROLLER_CPU_REL} - {error}")
        return None


def _reverse_path_asymmetry(
    counter_samples: Sequence[Any],
    phases: list[dict[str, Any]],
    *,
    managed_switches: set[str],
    expected_route: Sequence[str],
    reasons: list[str],
) -> dict[str, dict[str, Any]]:
    """Per-phase forward vs reverse byte volumes on the access links (6.4).

    The forward direction is the workload's data path (``expected_route``'s
    first node toward its last).  Access links are the counter-sampled
    links with one endpoint that is not a managed switch (a host); the
    interface of such a link belongs to its switch endpoint (the interface
    name carries it as its prefix).  Forward bytes on the source host's
    access link are the bytes RECEIVED by the switch (traffic leaving the
    source host); on the destination host's access link they are the bytes
    TRANSMITTED by the switch (traffic arriving at the destination host).
    The reverse direction is the opposite counter of the same interfaces.
    Diagnostic only; missing inputs (no source or destination access
    interface among the samples) block with an explicit reason.
    """
    source_host = str(expected_route[0])
    destination_host = str(expected_route[-1])
    by_interface: dict[tuple[str, str], list[Any]] = {}
    endpoints_of: dict[tuple[str, str], tuple[str, str]] = {}
    for sample in counter_samples:
        key = (sample.link_id, sample.interface_name)
        by_interface.setdefault(key, []).append(sample)
        endpoints_of[key] = tuple(sample.endpoints)
    # Per access interface: (interface key, forward field, reverse field).
    # On the source host's access link the forward traffic (source host ->
    # data path) ARRIVES at the switch (rx); on the destination host's
    # access link it LEAVES the switch toward the host (tx).  The reverse
    # direction is the opposite counter of the same interface.
    sides: dict[str, list[tuple[tuple[str, str], str, str]]] = {
        source_host: [],
        destination_host: [],
    }
    for key in sorted(by_interface):
        endpoints = endpoints_of[key]
        owners = [end for end in endpoints if key[1].startswith(f"{end}-")]
        if len(owners) != 1:
            continue  # the interface's switch endpoint is ambiguous
        owner = owners[0]
        hosts = [end for end in endpoints if end != owner]
        if len(hosts) != 1:
            continue
        host = hosts[0]
        if host in managed_switches or owner in (source_host, destination_host):
            continue  # a core link, or an interface owned by a host endpoint
        if host not in sides:
            continue  # an access link off the data path
        if host == source_host:
            sides[host].append((key, "rx_bytes", "tx_bytes"))
        else:
            sides[host].append((key, "tx_bytes", "rx_bytes"))
    for host, found in sorted(sides.items()):
        if not found:
            reasons.append(
                f"missing: {_COUNTERS_REL} - no directional counters on the "
                f"{host!r} access link of the {source_host}->{destination_host} "
                f"data path; the reverse-path asymmetry diagnostic (amendment "
                f"6.4) requires rx_bytes and tx_bytes on both access links"
            )
    asymmetry: dict[str, dict[str, Any]] = {}
    for phase in phases:
        forward_bytes = 0
        reverse_bytes = 0
        for _key, forward_field, reverse_field in (
            sides[source_host] + sides[destination_host]
        ):
            series = sorted(by_interface[_key], key=lambda s: s.elapsed_s)
            baseline = None
            end_sample = None
            for sample in series:
                if sample.elapsed_s <= phase["start_s"] + 0.05:
                    baseline = sample
                if sample.elapsed_s <= phase["end_s"] + 0.05:
                    end_sample = sample
            if baseline is None or end_sample is None or baseline is end_sample:
                reasons.append(
                    f"incomplete: {_COUNTERS_REL} - no counter pair inside "
                    f"phase {phase['phase_id']!r} on the "
                    f"{source_host}->{destination_host} access links; the "
                    f"reverse-path asymmetry diagnostic needs a counter "
                    f"sample at or before the phase start and one inside it"
                )
                continue
            forward_bytes += getattr(end_sample, forward_field) - getattr(
                baseline, forward_field
            )
            reverse_bytes += getattr(end_sample, reverse_field) - getattr(
                baseline, reverse_field
            )
        asymmetry[phase["phase_id"]] = {
            "forward_bytes": forward_bytes,
            "reverse_bytes": reverse_bytes,
            "reverse_forward_ratio": (
                reverse_bytes / forward_bytes if forward_bytes > 0 else None
            ),
        }
    return asymmetry


def _validate_poll_log_for_layout(
    root: Path,
    reasons: list[str],
    *,
    summary: dict[str, Any] | None,
    plan: dict[str, Any] | None,
    anchor: dict[str, Any] | None,
    workload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Read and validate ``raw/controller_polls.jsonl`` for an M6A.1 run.

    The poll log is REQUIRED for every dynamic arm and optional for the
    conventional arm (which has no policy loop); when present it is
    validated either way.  Returns the poll summary for the capture
    document's diagnostics, or ``None`` when the log is legitimately
    absent (conventional arm) or unreadable.
    """
    policy_id = summary["policy_id"] if summary is not None else None
    dynamic = policy_id is not None and policy_id != ROUTING_POLICY_CONVENTIONAL
    try:
        records = parse_controller_poll_log(root / _POLL_LOG_REL)
    except FileNotFoundError:
        if dynamic:
            reasons.append(
                f"missing: {_POLL_LOG_REL} - a dynamic policy "
                f"({policy_id!r}) must persist its controller poll log"
            )
        return None
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {_POLL_LOG_REL} - {error}")
        return None
    if anchor is None:
        return None  # the missing anchor is already a blocking reason
    trial_duration_s = workload["trial_duration_s"] if workload is not None else 0.0
    return _check_controller_poll_log(
        records,
        expected_policy_id=policy_id,
        planned_interfaces=plan["planned_interfaces"],
        trial_duration_s=trial_duration_s,
        anchor=anchor,
        nominal_fallback_s=plan["nominal_controller_poll_interval_s"],
        reasons=reasons,
    )


def collect_capture(run_dir: str | Path, *, source_execution_mode: str) -> dict[str, Any]:
    """Collect one run directory's raw capture files into a capture document.

    Args:
        run_dir: The run directory to read (READ-ONLY; nothing is written,
            created or modified inside it).
        source_execution_mode: The execution mode of the source run, stated
            by the caller.  Only ``"live-mininet"`` may carry the
            ``"measured"`` capture kind; any other mode blocks collection
            of an unmarked run.  A run directory marked with
            ``capture/FIXTURE`` collects as a SYNTHETIC fixture regardless:
            its capture kind is ``"synthetic"``.

    Returns:
        A JSON-native readiness report (``mapleleaf.m5e-collection-readiness-v1``):
        ``{"schema", "status": "ready"|"blocked", "ready", "capture_kind":
        "synthetic"|"measured" (synthetic iff the run directory carries
        the fixture marker), "fixture_marker": <run-relative marker path
        or null>, "source_execution_mode", "run_dir", "reasons": [...],
        "capture": <document or null>, "validation": <the validate_capture
        result or null>}``.  Missing or inconsistent evidence produces
        ``blocked`` with explicit reasons and nothing is imputed or inferred
        (in particular no clock origin is inferred from the data); ``ready``
        carries the validated capture document and its validation summary.
        The capture document uses the additive
        ``mapleleaf.instrumentation-capture-v2`` schema and, for a marked
        fixture, names the marker in its ``fixture_marker`` key so the
        synthetic provenance is visible in the capture output too.
    """
    root = Path(run_dir)
    if source_execution_mode not in metrics.EXECUTION_MODES:
        raise ValueError(
            f"source_execution_mode must be one of {metrics.EXECUTION_MODES}, "
            f"got {source_execution_mode!r}"
        )
    if not root.is_dir():
        raise ValueError(f"run directory {root} does not exist")

    reasons: list[str] = []

    # --- Synthetic live-format fixture marker (M5F) -----------------------
    # A run directory that carries the marker file is a SYNTHETIC fixture:
    # its capture is labelled synthetic (and can never be measured).  A
    # present-but-invalid marker is an explicit error, never a silent
    # downgrade to an unmarked measured capture.
    if (root / FIXTURE_MARKER_REL).exists():
        fixture_marker = FIXTURE_MARKER_REL
        capture_kind = CAPTURE_KIND
        try:
            parse_fixture_marker(root / FIXTURE_MARKER_REL)
        except _READ_ERRORS as error:
            reasons.append(f"invalid: {FIXTURE_MARKER_REL} - {error}")
    else:
        fixture_marker = None
        capture_kind = MEASURED_KIND
        if source_execution_mode != SOURCE_EXECUTION_MODE_LIVE:
            reasons.append(
                f"label: capture_kind {MEASURED_KIND!r} is refused for source "
                f"execution mode {source_execution_mode!r}; only a source run "
                f"whose execution_mode is {SOURCE_EXECUTION_MODE_LIVE!r} may be "
                f"labelled measured"
            )

    workload: dict[str, Any] | None = None
    try:
        workload = read_workload(root / "workload.json")
    except FileNotFoundError:
        reasons.append("missing: workload.json - no workload document")
    except _READ_ERRORS as error:
        reasons.append(f"invalid: workload.json - {error}")

    summary: dict[str, Any] | None = None
    try:
        summary = metrics.read_summary(root / "summary.json")
    except FileNotFoundError:
        reasons.append(
            "missing: summary.json - failed or incomplete execution: no "
            "validated trial summary"
        )
    except _READ_ERRORS as error:
        reasons.append(f"invalid: summary.json - {error}")

    if workload is not None and summary is not None:
        if (
            summary["workload_id"] != workload["workload_id"]
            or summary["seed"] != workload["seed"]
        ):
            reasons.append(
                f"inconsistent: summary workload identity "
                f"(workload_id={summary['workload_id']!r}, seed={summary['seed']!r}) "
                f"does not match workload.json "
                f"(workload_id={workload['workload_id']!r}, seed={workload['seed']!r})"
            )
        if summary["execution_mode"] != source_execution_mode:
            reasons.append(
                f"inconsistent: summary execution_mode "
                f"{summary['execution_mode']!r} contradicts the stated source "
                f"execution mode {source_execution_mode!r}"
            )
        execution = summary.get("policy_execution")
        if execution is not None and execution["configured_policy"] != summary["policy_id"]:
            reasons.append(
                f"inconsistent: summary policy_execution.configured_policy "
                f"{execution['configured_policy']!r} differs from the reported "
                f"policy_id {summary['policy_id']!r}"
            )

    anchor: dict[str, Any] | None = None
    try:
        anchor = parse_clock_anchor(root / CLOCK_ANCHOR_REL)
    except FileNotFoundError:
        reasons.append(
            f"missing: {CLOCK_ANCHOR_REL} - no shared wall/monotonic clock "
            "anchor was persisted at run start; no time origin can be "
            "stated (and none is inferred from the data)"
        )
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {CLOCK_ANCHOR_REL} - {error}")
    else:
        if anchor["monotonic_s"] >= MONOTONIC_SCALE_LIMIT_S:
            reasons.append(
                f"invalid: {CLOCK_ANCHOR_REL} monotonic_s "
                f"{anchor['monotonic_s']!r} is on the unix-epoch wall-clock "
                f"scale; a raw monotonic clock reads time since boot and the "
                f"scales are never mixed, converted or repaired"
            )
            anchor = None

    plan: dict[str, Any] | None = None
    try:
        plan = parse_capture_plan(root / CAPTURE_PLAN_REL)
    except FileNotFoundError:
        reasons.append(
            f"missing: {CAPTURE_PLAN_REL} - no capture plan (planned egress "
            "queue ids and declared qdisc sample interval); queue evidence "
            "cannot be checked"
        )
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {CAPTURE_PLAN_REL} - {error}")
    m6a1 = plan is not None and plan.get("layout_version") == M6A1_LAYOUT

    observations: list[dict[str, Any]] = []
    ping_text: str | None = None
    parsed_ping: dict[str, Any] | None = None
    try:
        ping_text = (root / _PING_LOG_REL).read_text(encoding="utf-8")
        parsed_ping = metrics.parse_ping_output(ping_text)
        samples = parsed_ping["samples"]
        if not samples:
            reasons.append(f"invalid: {_PING_LOG_REL} - no probe replies parsed")
        elif any(sample["timestamp_s"] is None for sample in samples):
            reasons.append(
                f"invalid: {_PING_LOG_REL} - probe replies lack 'ping -D' "
                "wall timestamps; no phase alignment is possible and no time "
                "origin is inferred"
            )
        else:
            observations = [
                {"wall_time_s": sample["timestamp_s"], "rtt_ms": sample["rtt_ms"]}
                for sample in samples
            ]
    except FileNotFoundError:
        reasons.append(f"missing: {_PING_LOG_REL} - no 'ping -D' probe log")
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {_PING_LOG_REL} - {error}")

    receiver_counts: dict[tuple[str, str], dict[str, int]] = {}
    receiver_metrics: dict[tuple[str, str], dict[str, Any]] = {}
    client_counts: dict[tuple[str, str], dict[str, int]] = {}
    if workload is not None:
        for phase in workload["phases"]:
            for flow in phase["flows"]:
                phase_id, flow_id = phase["phase_id"], flow["flow_id"]
                if m6a1:
                    # The M6A.1 layout: the iperf3 SERVER JSON is the
                    # receiver-side source of received packets and
                    # out_of_order; the client JSON is a cross-check.
                    server_rel = _SERVER_RECEIVER_TEMPLATE.format(
                        phase_id=phase_id, flow_id=flow_id
                    )
                    try:
                        metrics_parsed = parse_receiver_flow_metrics(root / server_rel)
                        receiver_metrics[(phase_id, flow_id)] = metrics_parsed
                        receiver_counts[(phase_id, flow_id)] = {
                            "received_packets": metrics_parsed["received_packets"],
                            "out_of_order_packets": metrics_parsed["out_of_order_packets"],
                        }
                    except FileNotFoundError:
                        reasons.append(
                            f"missing: {server_rel} - no iperf3 receiver "
                            f"(server) report for the planned (phase, flow) pair"
                        )
                        continue
                    except _READ_ERRORS as error:
                        reasons.append(f"invalid: {server_rel} - {error}")
                        continue
                    client_rel = _RECEIVER_TEMPLATE.format(
                        phase_id=phase_id, flow_id=flow_id
                    )
                    try:
                        client_counts[(phase_id, flow_id)] = parse_client_counts(
                            root / client_rel
                        )
                    except FileNotFoundError:
                        reasons.append(
                            f"missing: {client_rel} - no iperf3 client "
                            f"(sender-side) report to cross-check the receiver "
                            f"report"
                        )
                    except _READ_ERRORS as error:
                        reasons.append(f"invalid: {client_rel} - {error}")
                else:
                    relative = _RECEIVER_TEMPLATE.format(phase_id=phase_id, flow_id=flow_id)
                    try:
                        receiver_counts[(phase_id, flow_id)] = parse_receiver_counts(
                            root / relative
                        )
                    except FileNotFoundError:
                        reasons.append(
                            f"missing: {relative} - no iperf3 receiver (server) "
                            f"report for the planned (phase, flow) pair"
                        )
                    except _READ_ERRORS as error:
                        reasons.append(f"invalid: {relative} - {error}")

    queue_snapshots: dict[str, list[dict[str, Any]]] = {}
    if plan is not None:
        for queue_id in plan["queue_ids"]:
            text_relative = _QDISC_TEMPLATE.format(queue_id=queue_id)
            json_relative = _QDISC_JSON_TEMPLATE.format(queue_id=queue_id)
            snapshots: list[dict[str, Any]] | None = None
            relative: str | None = None
            try:
                # Exact JSON snapshots are preferred per queue: iproute2's
                # 'tc -s qdisc show' text rounds backlog sizes at and above
                # 1 KiB to Kb/Mb/Gb, so only the JSON form is guaranteed to
                # carry the exact integer byte count.
                snapshots = parse_qdisc_json_snapshots(
                    (root / json_relative).read_text(encoding="utf-8")
                )
                relative = json_relative
            except FileNotFoundError:
                try:
                    snapshots = parse_qdisc_snapshots(
                        (root / text_relative).read_text(encoding="utf-8")
                    )
                    relative = text_relative
                except FileNotFoundError:
                    reasons.append(
                        f"missing: {text_relative} - no 'tc -s qdisc show' "
                        f"snapshots for the planned egress queue (neither the "
                        f"exact JSON {json_relative} nor the text "
                        f"{text_relative} was found)"
                    )
                    continue
                except _READ_ERRORS as error:
                    reasons.append(f"invalid: {text_relative} - {error}")
                    continue
            except _READ_ERRORS as error:
                reasons.append(f"invalid: {json_relative} - {error}")
                continue
            assert snapshots is not None and relative is not None
            times = [snapshot["monotonic_s"] for snapshot in snapshots]
            if m6a1 and anchor is not None:
                # M6A.1 review fix: qdisc coverage.  A gap between
                # consecutive samples above 1.5x the declared sample
                # interval, or a sample span that does not cover the
                # trial, blocks readiness -- the queue evidence is
                # incomplete and no occupancy is imputed for the gap.
                # (A missing clock anchor is already a blocking reason;
                # without it no sample time can be placed.)
                declared_interval = plan["qdisc_sample_interval_s"]
                for earlier, later in zip(times, times[1:]):
                    if later - earlier > POLL_GAP_FACTOR * declared_interval + _EPS:
                        reasons.append(
                            f"incomplete: {relative} - qdisc sample gap "
                            f"{later - earlier}s at monotonic {later}s exceeds "
                            f"{POLL_GAP_FACTOR}x the declared sample interval "
                            f"{declared_interval}s"
                        )
                        break
                first_relative_qdisc = times[0] - anchor["monotonic_s"]
                last_relative_qdisc = times[-1] - anchor["monotonic_s"]
                trial_duration_qdisc = (
                    workload["trial_duration_s"] if workload is not None else 0.0
                )
                if first_relative_qdisc > declared_interval + _EPS:
                    reasons.append(
                        f"incomplete: {relative} - the first qdisc sample is at "
                        f"{first_relative_qdisc}s elapsed, later than one "
                        f"declared sample interval {declared_interval}s from "
                        f"the anchor"
                    )
                if (
                    last_relative_qdisc
                    < trial_duration_qdisc
                    - POLL_GAP_FACTOR * declared_interval
                    - _EPS
                ):
                    reasons.append(
                        f"incomplete: {relative} - the last qdisc sample is at "
                        f"{last_relative_qdisc}s elapsed, the trial ran "
                        f"{trial_duration_qdisc}s; sample coverage of the "
                        f"trial is incomplete"
                    )
            if any(later <= earlier for earlier, later in zip(times, times[1:])):
                reasons.append(
                    f"invalid: {relative} - qdisc snapshot timestamps are not "
                    "strictly chronological"
                )
            if any(t >= MONOTONIC_SCALE_LIMIT_S for t in times):
                reasons.append(
                    f"invalid: {relative} - a qdisc snapshot timestamp is on "
                    "the unix-epoch wall-clock scale; snapshots must carry "
                    "raw monotonic timestamps"
                )
            rates = {snapshot["htb_rate_bps"] for snapshot in snapshots}
            limits = {snapshot["netem_limit_packets"] for snapshot in snapshots}
            if plan.get("layout_version") == M6A1_LAYOUT:
                expected = (plan.get("queue_expectations") or {}).get(queue_id)
                if expected is None:
                    reasons.append(
                        f"missing: capture/capture_plan.json - no queue_expectations "
                        f"entry for {queue_id!r}; the expected HTB rate and netem "
                        f"limit are required to verify the queue configuration "
                        f"(amendment section 1.1(2) hard-stop check)"
                    )
                else:
                    wrong_rate = sorted(r for r in rates if r != expected["htb_rate_bps"])
                    wrong_limit = sorted(
                        n for n in limits if n != expected["netem_limit_packets"])
                    if wrong_rate or wrong_limit:
                        reasons.append(
                            f"invalid: {relative} - queue configuration does not match "
                            f"the plan: HTB rate {sorted(rates)} bit/s (expected "
                            f"{expected['htb_rate_bps']}), netem limit {sorted(limits)} "
                            f"packets (expected {expected['netem_limit_packets']}); "
                            f"amendment section 1.1(2) hard-stop check"
                        )
            if len(rates) > 1 or len(limits) > 1:
                reasons.append(
                    f"inconsistent: {relative} - the HTB rate or netem limit "
                    f"changes between snapshots (rates {sorted(rates)}, "
                    f"limits {sorted(limits)}); the queue configuration is "
                    "not stable across the run"
                )
            for snapshot in snapshots:
                if snapshot["backlog_packets"] > 0 and snapshot["backlog_bytes"] <= 0:
                    reasons.append(
                        f"inconsistent: {relative} - backlog "
                        f"{snapshot['backlog_bytes']}b with "
                        f"{snapshot['backlog_packets']}p at monotonic "
                        f"{snapshot['monotonic_s']}s; queued packets always "
                        "occupy bytes"
                    )
                    break
            queue_snapshots[queue_id] = snapshots

    events: list[Any] = []
    try:
        events = metrics.parse_controller_events_jsonl(root / _EVENTS_REL)
    except FileNotFoundError:
        reasons.append(
            f"missing: {_EVENTS_REL} - no controller rule event log"
        )
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {_EVENTS_REL} - {error}")
    else:
        if not events:
            reasons.append(f"invalid: {_EVENTS_REL} - no controller events")
        else:
            monotonics = [event.monotonic_s for event in events]
            if any(later <= earlier for earlier, later in zip(monotonics, monotonics[1:])):
                reasons.append(
                    f"invalid: {_EVENTS_REL} - event monotonic timestamps are "
                    "not strictly increasing; rule events cannot be aligned"
                )
            if any(t >= MONOTONIC_SCALE_LIMIT_S for t in monotonics):
                reasons.append(
                    f"invalid: {_EVENTS_REL} - an event monotonic timestamp is "
                    "on the unix-epoch wall-clock scale"
                )
            if anchor is not None:
                _check_clock_offsets(
                    [(event.timestamp_s, event.monotonic_s) for event in events],
                    anchor,
                    _EVENTS_REL,
                    reasons,
                )

    switch_decisions: list[dict[str, Any]] = []
    policy_id = summary["policy_id"] if summary is not None else None
    dynamic_policy = policy_id is not None and policy_id != ROUTING_POLICY_CONVENTIONAL
    if dynamic_policy:
        try:
            records = read_decision_log(root / _DECISION_LOG_REL)
        except FileNotFoundError:
            reasons.append(
                f"missing: {_DECISION_LOG_REL} - a dynamic routing policy "
                f"({policy_id!r}) must persist its decision log"
            )
        except _READ_ERRORS as error:
            reasons.append(f"invalid: {_DECISION_LOG_REL} - {error}")
        else:
            if not records:
                reasons.append(f"invalid: {_DECISION_LOG_REL} - empty decision log")
            else:
                switches = [r for r in records if r["action"] == "switch-route"]
                switch_monotonics = [r["monotonic_s"] for r in switches]
                if any(
                    later <= earlier
                    for earlier, later in zip(switch_monotonics, switch_monotonics[1:])
                ):
                    reasons.append(
                        f"invalid: {_DECISION_LOG_REL} - switch-route "
                        "decision times are not strictly chronological"
                    )
                if any(t >= MONOTONIC_SCALE_LIMIT_S for t in switch_monotonics):
                    reasons.append(
                        f"invalid: {_DECISION_LOG_REL} - a decision monotonic "
                        "timestamp is on the unix-epoch wall-clock scale"
                    )
                if anchor is not None:
                    _check_clock_offsets(
                        [(r["timestamp_s"], r["monotonic_s"]) for r in records],
                        anchor,
                        _DECISION_LOG_REL,
                        reasons,
                    )
                switch_decisions = switches

    try:
        counter_samples = metrics.parse_link_counters_jsonl(root / _COUNTERS_REL)
        if not counter_samples:
            reasons.append(
                f"invalid: {_COUNTERS_REL} - no interface counter snapshots"
            )
    except FileNotFoundError:
        reasons.append(
            f"missing: {_COUNTERS_REL} - no interface counter snapshots (the "
            "shared LinkCounterSample JSONL format)"
        )
    except _READ_ERRORS as error:
        reasons.append(f"invalid: {_COUNTERS_REL} - {error}")
    else:
        if m6a1 and summary is not None:
            nominal = summary["measurement_intervals"]["link_poll_interval_s"]
            _check_link_counter_telemetry(
                counter_samples,
                plan["planned_interfaces"],
                nominal,
                workload["trial_duration_s"] if workload is not None else 0.0,
                reasons,
            )
    if m6a1:
        for (phase_id, flow_id), metrics_parsed in sorted(receiver_metrics.items()):
            client = client_counts.get((phase_id, flow_id))
            if client is None:
                continue  # already reported as missing/invalid above
            received = metrics_parsed["received_packets"]
            sent = client["sent_packets"]
            if received > sent:
                reasons.append(
                    f"inconsistent: {_SERVER_RECEIVER_TEMPLATE.format(phase_id=phase_id, flow_id=flow_id)} "
                    f"- receiver reports {received} received packets but "
                    f"the client sent only {sent}; the receiver cannot "
                    f"receive more than was sent"
                )
                continue
            if sent > 0:
                derived_loss_pct = (sent - received) / sent * 100.0
                if abs(derived_loss_pct - metrics_parsed["loss_pct"]) > LOSS_CROSSCHECK_TOLERANCE_PCT:
                    reasons.append(
                        f"inconsistent: receiver report for phase "
                        f"{phase_id!r} flow {flow_id!r} disagrees with the "
                        f"client cross-check: the client sent {sent} "
                        f"datagrams and the receiver received {received} "
                        f"(derived loss {derived_loss_pct:.6f}%) but the "
                        f"receiver's own lost_percent is "
                        f"{metrics_parsed['loss_pct']}%, beyond the "
                        f"documented {LOSS_CROSSCHECK_TOLERANCE_PCT} "
                        f"percentage-point cross-check tolerance"
                    )
        _check_environment_snapshots(root, reasons)
        _check_capture_errors_log(root, reasons)
        controller_cpu = _read_controller_cpu(
            root,
            live=source_execution_mode == SOURCE_EXECUTION_MODE_LIVE,
            reasons=reasons,
        )
        poll_summary = _validate_poll_log_for_layout(
            root,
            reasons,
            summary=summary,
            plan=plan,
            anchor=anchor,
            workload=workload,
        )
    else:
        poll_summary = None
        controller_cpu = None

    if reasons:
        return _report(
            root,
            source_execution_mode,
            ready=False,
            reasons=reasons,
            capture_kind=capture_kind,
            fixture_marker=fixture_marker,
        )

    assert workload is not None and anchor is not None and plan is not None
    assert summary is not None and events is not None
    phases = workload["phases"]

    # Pre-checks that keep the builder from ever imputing a statistic.
    per_phase_rtts: dict[str, list[float]] = {phase["phase_id"]: [] for phase in phases}
    for observation in observations:
        relative_s = observation["wall_time_s"] - anchor["wall_time_s"]
        for phase in phases:
            if phase["start_s"] <= relative_s < phase["end_s"]:
                per_phase_rtts[phase["phase_id"]].append(observation["rtt_ms"])
                break
    for phase in phases:
        if not per_phase_rtts[phase["phase_id"]]:
            reasons.append(
                f"incomplete: no 'ping -D' probe reply falls inside phase "
                f"{phase['phase_id']!r} half-open window "
                f"[{phase['start_s']}, {phase['end_s']}) relative to the anchor"
            )
    for phase in phases:
        received_total = sum(
            receiver_counts[(phase["phase_id"], flow["flow_id"])]["received_packets"]
            for flow in phase["flows"]
        )
        if received_total <= 0:
            reasons.append(
                f"incomplete: phase {phase['phase_id']!r} receiver reports "
                f"aggregate to {received_total} received packets; a positive "
                "received-packet denominator is required (the reordering "
                "denominator is received packets)"
            )

    route_rule_events = _map_route_events(events, anchor)
    censored_transitions: list[str] = []
    if m6a1:
        # M6A.1 layout: one application BATCH per in-window switch-route
        # decision, with the bounded completion grace of the declared
        # nominal controller poll interval.
        transitions, transition_reasons, censored_transitions = _derive_transitions(
            switch_decisions,
            events,
            observations,
            anchor,
            workload["trial_duration_s"],
            batch=True,
            grace_s=plan["nominal_controller_poll_interval_s"],
            probe_interval_s=(
                summary["measurement_intervals"]["probe_interval_s"]
                if summary is not None
                else None
            ),
        )
    else:
        transitions, transition_reasons, censored_transitions = _derive_transitions(
            switch_decisions, events, observations, anchor, workload["trial_duration_s"]
        )
    reasons.extend(transition_reasons)

    if reasons:
        return _report(
            root,
            source_execution_mode,
            ready=False,
            reasons=reasons,
            capture_kind=capture_kind,
            fixture_marker=fixture_marker,
        )

    reordering_by_phase: dict[str, dict[str, Any]] = {}
    for phase in phases:
        phase_id = phase["phase_id"]
        flows: dict[str, dict[str, int]] = {}
        received_total = 0
        out_total = 0
        for flow in phase["flows"]:
            counts = receiver_counts[(phase_id, flow["flow_id"])]
            flows[flow["flow_id"]] = {
                "received_packets": counts["received_packets"],
                "out_of_order_packets": counts["out_of_order_packets"],
            }
            received_total += counts["received_packets"]
            out_total += counts["out_of_order_packets"]
        reordering_by_phase[phase_id] = {
            "flows": flows,
            "out_of_order_pct": (out_total / received_total) * 100.0,
        }

    m6a1_diagnostics: dict[str, Any] | None = None
    if m6a1:
        # Amendment 6.5: the first-switch phase, per-phase probe coverage,
        # duplicate accounting and receiver flow metrics.
        probe_interval_s = summary["measurement_intervals"]["probe_interval_s"]
        probe_coverage: dict[str, dict[str, Any]] = {}
        for phase in phases:
            expected = (
                int((phase["end_s"] - phase["start_s"]) / probe_interval_s)
                if probe_interval_s and probe_interval_s > 0
                else None
            )
            received_replies = len(per_phase_rtts[phase["phase_id"]])
            # Review fix: lost replies are floored at zero.  A phase may
            # hold MORE replies than the nominal interval count predicts
            # (e.g. 41 replies in a 20 s window at a 0.5 s interval); the
            # surplus is never a negative loss and never blocks.
            probe_coverage[phase["phase_id"]] = {
                "expected_replies": expected,
                "received_replies": received_replies,
                "lost_replies": (
                    None if expected is None else max(0, expected - received_replies)
                ),
            }
        receiver_flow_metrics: dict[str, Any] = {}
        for phase in phases:
            phase_id = phase["phase_id"]
            flows_metrics = {
                flow["flow_id"]: {
                    "goodput_bps": receiver_metrics[(phase_id, flow["flow_id"])]["goodput_bps"],
                    "loss_pct": receiver_metrics[(phase_id, flow["flow_id"])]["loss_pct"],
                }
                for flow in phase["flows"]
            }
            losses = [flows_metrics[flow["flow_id"]]["loss_pct"] for flow in phase["flows"]]
            receiver_flow_metrics[phase_id] = {
                "flows": flows_metrics,
                "aggregate": {
                    "goodput_bps": sequential_float_sum(
                        flows_metrics[flow["flow_id"]]["goodput_bps"]
                        for flow in phase["flows"]
                    ),
                    "loss_pct": sequential_float_sum(losses) / len(losses),
                },
            }
        duplicates = (
            _probe_duplicate_counts(ping_text, anchor, phases)
            if ping_text is not None and parsed_ping is not None
            else None
        )
        if duplicates is None:
            reasons.append(
                f"missing: {_PING_LOG_REL} - probe duplicate accounting is "
                f"impossible without the probe log"
            )
        else:
            if duplicates["stats_duplicates"] is not None and (
                duplicates["stats_duplicates"] != duplicates["total"]
            ):
                reasons.append(
                    f"inconsistent: {_PING_LOG_REL} - the statistics block "
                    f"reports {duplicates['stats_duplicates']} duplicate "
                    f"replies but {duplicates['total']} '(DUP!)' reply lines "
                    f"were counted; nothing is imputed and the duplicate "
                    f"accounting must be self-consistent"
                )
        m6a1_diagnostics = {
            "first_switch_phase": _first_switch_phase(switch_decisions, anchor, phases),
            "controller_poll": poll_summary,
            "probe_coverage": probe_coverage,
            "duplicate_replies": (
                None if duplicates is None else duplicates["total"]
            ),
            "receiver_flow_metrics": receiver_flow_metrics,
            # Review fix: transition ids whose delivery gap was
            # right-censored by the trial end (no delivery followed the
            # application and the trial ended before one was due).
            "censored_transitions": list(censored_transitions),
            # Review fix (amendment 6.4): per-phase forward data-path
            # volume versus the reverse direction on the access links.
            "reverse_path_asymmetry": _reverse_path_asymmetry(
                counter_samples,
                phases,
                managed_switches={
                    event.switch_id for event in events if event.switch_id
                },
                expected_route=summary["expected_route"],
                reasons=reasons,
            ),
            # Review fix: the optional capture/controller_cpu.json record's
            # summary (null when the record is absent: offline runs).
            "controller_cpu": controller_cpu,
        }
        # Cross-check the summary's registered aggregate against the
        # receiver reports (the registered aggregate is the arithmetic
        # mean of per-flow receiver loss percentages, amendment 5.1).
        for phase in phases:
            phase_id = phase["phase_id"]
            summary_aggregate = summary["phases"][phase_id]["aggregate"]
            recomputed = receiver_flow_metrics[phase_id]["aggregate"]
            if not math.isclose(
                summary_aggregate["loss_pct"], recomputed["loss_pct"], **_ISCLOSE_TOLERANCES
            ):
                reasons.append(
                    f"inconsistent: summary.json aggregate loss_pct for phase "
                    f"{phase_id!r} ({summary_aggregate['loss_pct']}) disagrees "
                    f"with the registered aggregate recomputed from the "
                    f"receiver reports ({recomputed['loss_pct']})"
                )

    if reasons:
        return _report(
            root,
            source_execution_mode,
            ready=False,
            reasons=reasons,
            capture_kind=capture_kind,
            fixture_marker=fixture_marker,
        )

    document: dict[str, Any] = {
        # New collected captures use the additive v2 schema: it documents
        # both provenance kinds and the fixture marker, agreeing with the
        # Python validator's kind/provenance dispatch.  An M6A.1-layout
        # run uses the additive v3 schema, which carries the M6A.1
        # diagnostics block on top of v2.
        "schema": CAPTURE_SCHEMA_NAME_V3 if m6a1 else CAPTURE_SCHEMA_NAME_V2,
        "capture_kind": capture_kind,
        "workload_id": workload["workload_id"],
        "seed": workload["seed"],
        "start_anchor": {
            "wall_time_s": anchor["wall_time_s"],
            "monotonic_s": anchor["monotonic_s"],
        },
        "probe_observations": observations,
        "probe_rtt_by_phase": _phase_probe_summary(phases, anchor, observations),
        "queue_capture": {
            "sample_interval_s": plan["qdisc_sample_interval_s"],
            "queues": [
                {
                    "queue_id": queue_id,
                    "htb_rate_bps": queue_snapshots[queue_id][0]["htb_rate_bps"],
                    "netem_limit_packets": queue_snapshots[queue_id][0]["netem_limit_packets"],
                    "occupancy_samples": [
                        {
                            "monotonic_s": snapshot["monotonic_s"],
                            "backlog_bytes": snapshot["backlog_bytes"],
                            "backlog_packets": snapshot["backlog_packets"],
                        }
                        for snapshot in queue_snapshots[queue_id]
                    ],
                }
                for queue_id in plan["queue_ids"]
            ],
        },
        "reordering_by_phase": reordering_by_phase,
        "transitions": transitions,
        "route_rule_events": route_rule_events,
    }
    if fixture_marker is not None:
        # The synthetic marker stays visible in the capture document
        # itself: a synthetic live-format capture names the run-relative
        # marker file that flags its source directory as a fixture.
        document["fixture_marker"] = fixture_marker
    if m6a1:
        assert m6a1_diagnostics is not None
        document["m6a1_diagnostics"] = m6a1_diagnostics

    try:
        validation = validate_capture(
            document,
            workload=workload,
            required_queue_ids=plan["queue_ids"],
            expected_transition_ids=(
                # M6A.1: exactly the transitions the collector recorded --
                # the in-window decisions' ids minus the trial-end-censored
                # ones (which carry no delivery-gap record).  Legacy: one
                # id per switch-route decision, as before.
                [transition["transition_id"] for transition in transitions]
                if m6a1
                else [
                    f"swap-{index + 1:03d}" for index in range(len(switch_decisions))
                ]
            ),
            # A marked fixture's capture is synthetic and takes NO source
            # statement; only an unmarked (measured) capture carries the
            # stated source execution mode to the validator.
            source_execution_mode=(
                source_execution_mode if capture_kind == MEASURED_KIND else None
            ),
            # M6A.1: the batched application window extends to the trial
            # end plus the declared completion grace; legacy keeps the
            # frozen (0, trial_duration_s) window.
            transition_grace_s=(
                plan["nominal_controller_poll_interval_s"] if m6a1 else 0.0
            ),
        )
    except ValueError as error:
        reasons.append(
            f"invalid: the collected capture document failed "
            f"{document['schema']} validation: {error}"
        )
        return _report(
            root,
            source_execution_mode,
            ready=False,
            reasons=reasons,
            capture_kind=capture_kind,
            fixture_marker=fixture_marker,
        )

    return _report(
        root,
        source_execution_mode,
        ready=True,
        reasons=reasons,
        document=document,
        validation=validation,
        capture_kind=capture_kind,
        fixture_marker=fixture_marker,
    )
