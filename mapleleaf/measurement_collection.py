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
application is the first mid-trial ``flow_mod_install`` event at or after
the decision whose ``detail["route"]`` is the decision's new route.  The
packet delivery gap brackets that application with probe deliveries: the
probe reply wall times are converted to the monotonic scale through the
shared anchor offset (a recorded-origin conversion, not an inference),
giving the last delivery before and the first delivery after the rule
application.  A decision with no matching rule event, a mid-trial rule
event with no matching decision, or a missing delivery bracket is
inconsistent and BLOCKS the collection.  A healthy zero-switch trial has
no ``switch-route`` decisions and no transitions, and validates.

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
from typing import Any

from . import metrics
from .decision_log import read_decision_log
from .emulation_contracts import ROUTING_POLICY_CONVENTIONAL
from .measurement_evidence import (
    CAPTURE_KIND,
    MEASURED_KIND,
    SCHEMA_NAME_V2 as CAPTURE_SCHEMA_NAME_V2,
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
    "parse_fixture_marker",
    "parse_qdisc_json_snapshots",
    "parse_qdisc_snapshots",
    "parse_receiver_counts",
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

#: Schema of the readiness report returned by :func:`collect_capture`.
COLLECTION_REPORT_SCHEMA = "mapleleaf.m5e-collection-readiness-v1"

#: Raw monotonic clocks read time since boot; a reading at or above this
#: bound (~31.7 years of uptime) is on the unix-epoch wall scale and is
#: rejected as a wall value written into a monotonic field.
MONOTONIC_SCALE_LIMIT_S = 1_000_000_000.0

#: Tolerance for the wall-minus-monotonic offset cross-check (seconds of
#: accumulated clock slew across one trial are far below this).
CLOCK_OFFSET_TOLERANCE_S = 0.1

_EPS = 1e-9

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

    Exactly the keys ``schema``, ``queue_ids`` (non-empty list of unique
    non-empty strings) and ``qdisc_sample_interval_s`` (finite, > 0), with
    the schema const ``mapleleaf.capture-plan-v1``.
    """
    document = _load_json_document(source, "capture plan")
    expected = {"schema", "queue_ids", "qdisc_sample_interval_s"}
    missing = sorted(expected - set(document))
    unknown = sorted(set(document) - expected)
    if missing or unknown:
        raise ValueError(
            f"capture plan must have exactly the keys {sorted(expected)}; "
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
    return {"queue_ids": list(queue_ids), "qdisc_sample_interval_s": interval}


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
) -> tuple[list[dict[str, Any]], list[str]]:
    """Derive transition records aligned to rule application and probe gaps.

    One transition per ``switch-route`` decision, numbered ``swap-001``...
    in decision order.  The rule application is the first unconsumed
    mid-trial ``flow_mod_install`` whose route matches the decision's new
    route at or after the decision time.  The delivery bracket comes from
    the probe replies around the application.  Nothing is imputed: a
    missing application, bracket or correspondence is an explicit reason.
    """
    reasons: list[str] = []
    anchor_mono = anchor["monotonic_s"]
    installs = [
        event
        for event in events
        if event.event_type == "flow_mod_install"
        and 0 < event.monotonic_s - anchor_mono - _EPS < trial_duration_s
    ]
    probe_monos = _probe_monotonic(observations, anchor)
    used: set[int] = set()
    transitions: list[dict[str, Any]] = []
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
        applied = installs[match].monotonic_s
        before = max((m for m in probe_monos if m < applied), default=None)
        after = min((m for m in probe_monos if m > applied), default=None)
        if before is None or after is None:
            reasons.append(
                f"incomplete: transition {transition_id} has no probe delivery "
                f"bracket around the rule application at monotonic {applied}s "
                f"(last delivery before and first delivery after are both required)"
            )
            continue
        transitions.append(
            {
                "transition_id": transition_id,
                "rule_applied_monotonic_s": applied,
                "last_delivery_before_monotonic_s": before,
                "first_delivery_after_monotonic_s": after,
                "packet_delivery_gap_ms": (after - before) * 1000.0,
            }
        )
    for position, event in enumerate(installs):
        if position not in used:
            reasons.append(
                f"inconsistent: mid-trial flow_mod_install at monotonic "
                f"{event.monotonic_s}s has no matching switch-route decision"
            )
    return transitions, reasons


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

    observations: list[dict[str, Any]] = []
    try:
        parsed_ping = metrics.parse_ping_output(
            (root / _PING_LOG_REL).read_text(encoding="utf-8")
        )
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
    if workload is not None:
        for phase in workload["phases"]:
            for flow in phase["flows"]:
                phase_id, flow_id = phase["phase_id"], flow["flow_id"]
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
    transitions, transition_reasons = _derive_transitions(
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

    document: dict[str, Any] = {
        # New collected captures use the additive v2 schema: it documents
        # both provenance kinds and the fixture marker, agreeing with the
        # Python validator's kind/provenance dispatch.
        "schema": CAPTURE_SCHEMA_NAME_V2,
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

    try:
        validation = validate_capture(
            document,
            workload=workload,
            required_queue_ids=plan["queue_ids"],
            expected_transition_ids=[
                f"swap-{index + 1:03d}" for index in range(len(switch_decisions))
            ],
            # A marked fixture's capture is synthetic and takes NO source
            # statement; only an unmarked (measured) capture carries the
            # stated source execution mode to the validator.
            source_execution_mode=(
                source_execution_mode if capture_kind == MEASURED_KIND else None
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
