"""Measurement parsing, summary representation, and reproducibility metrics for M2B.

This module is pure Python (standard library only) and runs on both Python
3.11 and 3.12.  It never imports Mininet, Open vSwitch, OS-Ken, or any other
emulation dependency: all inputs are text/JSON artifacts or stdlib data
structures.  It provides:

* Parsers for raw measurement artifacts produced during a trial:
  :func:`parse_iperf3_udp_json` (iperf3 UDP JSON), :func:`parse_ping_output`
  (ping RTT logs), :func:`parse_link_counters_jsonl` +
  :func:`compute_link_utilization` (per-link throughput/utilisation), and
  :func:`parse_controller_events_jsonl` +
  :func:`summarize_controller_events` (OpenFlow controller JSONL events).
* The ``mapleleaf.summary-v1`` trial summary representation, mirrored by
  ``schemas/summary-v1.schema.json`` (JSON Schema draft 2020-12) and the
  stdlib validator :func:`validate_summary`, with deterministic
  serialisation (:func:`summary_json_text`, :func:`write_summary`,
  :func:`read_summary`).
* :func:`compare_summaries`, the M2B multi-run reproducibility and
  variability helper (criterion #4).
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from mapleleaf.emulation_contracts import (
    ControllerEvent,
    LinkCounterSample,
    SUMMARY_SCHEMA_NAME,
)
from mapleleaf.numeric import sequential_float_sum

__all__ = [
    "MetricsParseError",
    "SummaryValidationError",
    "SCHEMA_NAME",
    "EXECUTION_MODES",
    "PHASE_IDS",
    "parse_iperf3_udp_json",
    "parse_ping_output",
    "parse_link_counters_jsonl",
    "compute_link_utilization",
    "parse_controller_events_jsonl",
    "summarize_controller_events",
    "summarize_controller_events",
    "build_summary",
    "validate_summary",
    "PHASE_IDS",
    "summary_json_text",
    "write_summary",
    "read_summary",
    "compare_summaries",
]

SCHEMA_NAME = SUMMARY_SCHEMA_NAME  # "mapleleaf.summary-v1"
EXECUTION_MODES = ("offline-dry-run", "live-mininet")
PHASE_IDS = ("uncongested", "congested")

RULE_EVENT_PREFIX = "flow_mod"


class MetricsParseError(ValueError):
    """A raw measurement artifact could not be parsed."""


class SummaryValidationError(ValueError):
    """A summary document failed ``mapleleaf.summary-v1`` validation."""


# ---------------------------------------------------------------------------
# iperf3 UDP JSON
# ---------------------------------------------------------------------------


def _load_json_input(data_or_path: Any) -> Any:
    """Return decoded JSON from a path, JSON text, or an in-memory document."""
    if isinstance(data_or_path, Mapping):
        return dict(data_or_path)
    if isinstance(data_or_path, (str, os.PathLike)):
        text: str
        path_or_text = os.fspath(data_or_path)
        if os.path.exists(path_or_text):
            text = Path(path_or_text).read_text(encoding="utf-8")
        else:
            text = path_or_text
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise MetricsParseError(f"input is not valid JSON: {error}") from error
    raise MetricsParseError(
        f"unsupported iperf3 input of type {type(data_or_path).__name__}"
    )


def _number(value: Any) -> float | None:
    """Return ``value`` as a float when it is a real number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_iperf3_udp_json(data_or_path: Any, *, offered_rate_bps: int | None = None) -> dict[str, Any]:
    """Parse an iperf3 UDP JSON report into the common measurement dict.

    Handles the ``end.sum`` / ``end.sum_received`` / ``end.sum_sent`` layouts
    robustly:

    * ``end.sum_received`` (receiver-side) is preferred for goodput, loss and
      jitter; ``end.sum`` is used when the receiver block is absent.  A
      ``sum`` block that carries ``jitter_ms``/``lost_percent`` is treated as
      receiver-reported, otherwise as sender-reported.
    * ``end.sum_sent`` (sender-side) is the source for packets sent.
    * Missing values stay ``None`` rather than raising, so a partially
      captured artifact still yields a usable record.

    Returns a dict with keys ``offered_rate_bps`` (None when neither the
    caller nor the report supplies it), ``achieved_goodput_bps``,
    ``packets_sent``, ``packets_lost``, ``loss_percent``, ``jitter_ms``,
    ``bytes_received``, ``duration_s``, ``packets_received`` and ``error``.
    """
    result: dict[str, Any] = {
        "offered_rate_bps": None,
        "achieved_goodput_bps": None,
        "packets_sent": None,
        "packets_received": None,
        "packets_lost": None,
        "loss_percent": None,
        "jitter_ms": None,
        "bytes_received": None,
        "duration_s": None,
        "error": None,
    }
    document = _load_json_input(data_or_path)
    if not isinstance(document, Mapping):
        raise MetricsParseError("iperf3 report must decode to a JSON object")
    result["error"] = document.get("error")

    start_block = document.get("start")
    test_start = (start_block or {}).get("test_start", {})
    end_block = document.get("end")
    sums = end_block if isinstance(end_block, Mapping) else {}
    candidate_keys = ("sum_received", "sum", "sum_sent")
    blocks = {key: sums[key] for key in candidate_keys if isinstance(sums.get(key), Mapping)}

    def _receiver_markers(block: Mapping[str, Any]) -> bool:
        return "jitter_ms" in block or "lost_percent" in block

    receiver = blocks.get("sum_received")
    if receiver is None:
        fallback = blocks.get("sum")
        if fallback is not None and _receiver_markers(fallback):
            receiver = fallback
    sender = blocks.get("sum_sent")
    if sender is None and "sum" in blocks and receiver is not blocks["sum"]:
        sender = blocks["sum"]

    seconds = None
    for block in (receiver, sender):
        if block and block.get("seconds") is not None:
            seconds = _number(block.get("seconds"))
            if seconds is not None:
                break
    if seconds is None:
        seconds = _number(test_start.get("duration"))
    result["duration_s"] = seconds

    bytes_received = receiver.get("bytes") if receiver else None
    if bytes_received is None and sender:
        bytes_received = sender.get("bytes")
    result["bytes_received"] = _number(bytes_received)

    goodput = None
    if receiver and receiver.get("bits_per_second") is not None:
        goodput = _number(receiver["bits_per_second"])
    elif result["bytes_received"] is not None and seconds:
        goodput = result["bytes_received"] * 8.0 / seconds
    elif sender and sender.get("bits_per_second") is not None:
        goodput = _number(sender["bits_per_second"])
    result["achieved_goodput_bps"] = goodput

    result["jitter_ms"] = _number(receiver.get("jitter_ms")) if receiver else None

    packets_received = _number(receiver.get("packets")) if receiver else None
    packets_sent = _number(sender.get("packets")) if sender else None
    loss_percent = _number(receiver.get("lost_percent")) if receiver else None

    if packets_sent is None and packets_received is not None and loss_percent is not None:
        if loss_percent < 100.0:
            packets_sent = packets_received / (1.0 - loss_percent / 100.0)

    if packets_sent is not None and packets_received is not None:
        packets_lost = packets_sent - packets_received
    elif loss_percent is not None and packets_received is not None:
        packets_lost = packets_received * loss_percent / (100.0 - loss_percent)
    else:
        packets_lost = None

    if loss_percent is None and packets_sent and packets_lost is not None:
        loss_percent = packets_lost / packets_sent * 100.0

    result["packets_received"] = packets_received
    result["packets_sent"] = packets_sent
    result["packets_lost"] = packets_lost
    result["loss_percent"] = loss_percent

    offered = offered_rate_bps
    if offered is None:
        offered = _number(test_start.get("target_bitrate"))
    result["offered_rate_bps"] = int(offered) if offered is not None else None
    return result


# ---------------------------------------------------------------------------
# ping output
# ---------------------------------------------------------------------------

_REPLY_LINE = re.compile(
    r"^\s*(?:\[(?P<stamp>\d+(?:\.\d+)?)\]\s+)?.*?"
    r"icmp_seq=(?P<seq>\d+).*?time=(?P<rtt>[\d.]+)\s*ms"
)
#: Duplicate-reply marker: real ping appends ``" (DUP!)"`` to a reply line
#: when the same probe sequence number was answered more than once
#: (iputils ping prints the marker after the ``time=... ms`` field).  A
#: duplicate reply is NOT another received packet and NOT another RTT
#: sample: it is excluded from the samples and from the received count.
_DUP_REPLY_MARKER = re.compile(r"\(DUP!\)")
_PING_SUMMARY = re.compile(
    r"(?P<tx>\d+)\s+packets?\s+transmitted,\s+(?P<rx>\d+)\s+(?:packets\s+)?"
    r"received(?:,\s*\+?(?P<dups>\d+)\s+duplicates?)?"
    r"(?:,\s+(?P<loss>[\d.]+)%\s+packet\s+loss)?"
)


def _percentile(values: Sequence[float], percent: float) -> float | None:
    """Nearest-rank percentile of a non-empty sample list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _rtt_stats(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rtts = [float(s["rtt_ms"]) for s in samples]
    count = len(rtts)
    average = sequential_float_sum(rtts) / count if count else None
    return {
        "sample_count": count,
        "rtt_min_ms": min(rtts) if rtts else None,
        "rtt_avg_ms": average,
        "rtt_max_ms": max(rtts) if rtts else None,
        "rtt_p95_ms": _percentile(rtts, 95),
    }


def parse_ping_output(
    text: str,
    *,
    phase_windows: Sequence[Mapping[str, Any]] | None = None,
    probe_interval_s: float | None = None,
    run_start_epoch_s: float | None = None,
) -> dict[str, Any]:
    """Parse ``ping`` output into RTT samples, aggregate stats, and optional
    per-phase slices.

    Handles both plain ping output and ``ping -D`` lines (epoch-timestamped
    probe replies).  ``phase_windows`` is a sequence of mappings with
    ``phase_id``, ``start_s`` and ``end_s`` relative to run start.  Sample
    times relative to run start are taken from the ``-D`` timestamps minus
    ``run_start_epoch_s`` when both are available, otherwise from
    ``icmp_seq``-based interpolation with ``probe_interval_s``.

    Duplicate replies (a reply line carrying ping's ``"(DUP!)"`` marker, or
    the ``+N duplicates`` clause of the statistics block) are duplicates of
    an already-counted probe sequence number: a duplicate NEVER adds a
    received packet or an RTT sample.  ``(DUP!)`` lines are excluded from
    ``samples`` and every statistic derived from them, and ping's summary
    ``received`` count already excludes its ``+N duplicates`` (iputils
    counts duplicates in a separate ``nrepeats`` counter), so ``received``
    is the count of uniquely received probes either way.  The result
    carries the number of skipped duplicate reply lines under
    ``duplicate_replies``.  Inputs without duplicates parse exactly as
    before.
    """
    samples: list[dict[str, Any]] = []
    duplicate_replies = 0
    first_stamp: float | None = None
    for line in text.splitlines():
        match = _REPLY_LINE.search(line)
        if not match:
            continue
        if _DUP_REPLY_MARKER.search(line):
            # A duplicate reply is not a received packet and not an RTT
            # sample; it is counted and skipped.
            duplicate_replies += 1
            continue
        stamp = float(match.group("stamp")) if match.group("stamp") else None
        sample = {
            "timestamp_s": stamp,
            "icmp_seq": int(match.group("seq")),
            "rtt_ms": float(match.group("rtt")),
        }
        if stamp is not None and first_stamp is None:
            first_stamp = stamp
        samples.append(sample)

    transmitted = None
    received = None
    loss_pct = None
    for line in text.splitlines():
        summary = _PING_SUMMARY.search(line)
        if summary:
            transmitted = int(summary.group("tx"))
            # iputils' summary "received" count excludes duplicates (they
            # are reported separately as "+N duplicates"), so no
            # adjustment is made: duplicates never add a received packet.
            received = int(summary.group("rx"))
            if summary.group("loss") is not None:
                loss_pct = float(summary.group("loss"))
            break
    if transmitted is None:
        transmitted = max([s["icmp_seq"] for s in samples], default=0) or len(samples)
    if received is None:
        received = len(samples)
    if loss_pct is None:
        loss_pct = (transmitted - received) / transmitted * 100.0 if transmitted else 0.0

    result: dict[str, Any] = {
        "samples": samples,
        "transmitted": transmitted,
        "received": received,
        "loss_pct": loss_pct,
        "duplicate_replies": duplicate_replies,
        "rtt_min_ms": None,
        "rtt_avg_ms": None,
        "rtt_max_ms": None,
        "rtt_p95_ms": None,
        "phases": {},
    }
    result.update(_rtt_stats(samples))

    # Resolve each sample's time relative to run start.
    if samples and run_start_epoch_s is not None:
        origin = run_start_epoch_s
    elif samples and samples[0]["timestamp_s"] is not None:
        origin = samples[0]["timestamp_s"]
        if run_start_epoch_s is not None:
            origin = run_start_epoch_s
    else:
        origin = None

    for sample in samples:
        rel: float | None = None
        if sample["timestamp_s"] is not None and origin is not None:
            rel = sample["timestamp_s"] - origin
        elif probe_interval_s is not None and probe_interval_s > 0:
            rel = (sample["icmp_seq"] - 1) * probe_interval_s
        sample["elapsed_s"] = rel

    if phase_windows:
        for window in phase_windows:
            phase_id = str(window["phase_id"])
            start_s = float(window["start_s"])
            end_s = float(window["end_s"])
            in_phase = [
                s for s in samples
                if s["elapsed_s"] is not None and start_s <= s["elapsed_s"] < end_s
            ]
            stats = _rtt_stats(in_phase)
            expected = None
            if probe_interval_s and probe_interval_s > 0:
                expected = max(0, math.floor((end_s - start_s) / probe_interval_s))
            phase_loss = None
            if expected:
                phase_loss = (expected - len(in_phase)) / expected * 100.0
                phase_loss = max(0.0, phase_loss)
            result["phases"][phase_id] = {
                "transmitted": expected,
                "received": len(in_phase),
                "loss_pct": phase_loss,
                **{k: stats[k] for k in ("rtt_min_ms", "rtt_avg_ms", "rtt_max_ms", "rtt_p95_ms")},
            }
    return result


# ---------------------------------------------------------------------------
# Link counters
# ---------------------------------------------------------------------------


def parse_link_counters_jsonl(path: str | os.PathLike[str]) -> list[LinkCounterSample]:
    """Read a JSONL file of cumulative link-counter snapshots."""
    text = Path(path).read_text(encoding="utf-8")
    samples: list[LinkCounterSample] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        samples.append(LinkCounterSample.from_dict(json.loads(line)))
    return samples


def _interface_owner_matches(endpoint: str, interface_name: str) -> bool:
    """True when ``interface_name`` carries ``endpoint`` as its switch prefix.

    The emulated interface names are ``<switch_id>-eth<N>`` (e.g. ``s2-eth2``
    is switch ``s2``'s second port), so an interface whose name starts with
    ``<endpoint>-`` belongs to that endpoint.
    """
    return interface_name.startswith(f"{endpoint}-")


def compute_link_utilization(
    samples: Iterable[LinkCounterSample],
    phases: Iterable[Mapping[str, Any]],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Compute per-phase, per-link throughput and utilisation statistics.

    ``phases`` is a sequence of mappings with ``phase_id``, ``start_s`` and
    ``end_s`` (seconds relative to run start).  Counters are cumulative, so
    each phase's byte/packet counts are deltas between the sample just before
    the window opens and the last sample inside the window (inclusive).

    Samples are grouped by ``(link_id, interface_name)`` and ONE canonical
    interface is selected per link before any delta is taken: the counter
    file may carry BOTH ends of a link, and subtracting consecutive
    samples across different interfaces of the same link mixes the two
    directions and yields wrong (even negative) deltas.  The canonical
    interface is the one on the link's lexically smallest switch
    endpoint -- the endpoint the interface name carries as its prefix --
    matching the live backend's canonical choice; when that interface is
    not among the sampled ones, or no interface name carries a link
    endpoint as its prefix, the lexically smallest sampled interface name
    is used instead.  With one interface per link (the historical
    layout) the selection is that interface, so historical summaries are
    reproduced exactly.
    """
    by_interface: dict[tuple[str, str], list[LinkCounterSample]] = {}
    endpoints_of: dict[tuple[str, str], tuple[str, str]] = {}
    for sample in samples:
        key = (sample.link_id, sample.interface_name)
        by_interface.setdefault(key, []).append(sample)
        endpoints_of.setdefault(key, tuple(sample.endpoints))
    for interface_samples in by_interface.values():
        interface_samples.sort(key=lambda s: s.elapsed_s)

    # One canonical interface per link, selected deterministically.
    interfaces_by_link: dict[str, list[tuple[str, str]]] = {}
    for link_id, interface_name in by_interface:
        interfaces_by_link.setdefault(link_id, []).append((link_id, interface_name))
    canonical: dict[str, tuple[str, str]] = {}
    for link_id, keys in interfaces_by_link.items():
        if len(keys) == 1:
            canonical[link_id] = keys[0]
            continue
        owned: list[tuple[str, tuple[str, str]]] = []
        for key in keys:
            endpoints = endpoints_of[key]
            owners = [end for end in endpoints if _interface_owner_matches(end, key[1])]
            if len(owners) == 1:
                owned.append((owners[0], key))
        if owned:
            canonical[link_id] = min(owned, key=lambda item: (item[0], item[1][1]))[1]
        else:
            canonical[link_id] = min(keys, key=lambda key: key[1])
    by_link: dict[str, list[LinkCounterSample]] = {
        link_id: by_interface[key] for link_id, key in canonical.items()
    }

    utilisation: dict[str, dict[str, dict[str, Any]]] = {}
    for phase in phases:
        phase_id = str(phase["phase_id"])
        start_s = float(phase["start_s"])
        end_s = float(phase["end_s"])
        duration_s = end_s - start_s
        phase_result: dict[str, dict[str, Any]] = {}

        for link_id, link_samples in sorted(by_link.items()):
            capacity = max(s.capacity_bps for s in link_samples) if link_samples else 0
            # Baseline: the last snapshot at or before the window opens (with a
            # small tolerance for real Linux timer wake-up jitter) so the phase
            # is credited accurately with the bytes it produced.
            boundary_tol = 0.05
            baseline = None
            for s in reversed(link_samples):
                if s.elapsed_s <= start_s + boundary_tol:
                    baseline = s
                    break
            window = [
                s for s in link_samples
                if (baseline is None or s.elapsed_s > baseline.elapsed_s)
                and s.elapsed_s <= end_s + boundary_tol
            ]
            series = ([baseline] if baseline is not None else []) + window
            tx_bytes = rx_bytes = tx_dropped = rx_dropped = 0
            for prev, nxt in zip(series, series[1:]):
                tx_bytes += nxt.tx_bytes - prev.tx_bytes
                rx_bytes += nxt.rx_bytes - prev.rx_bytes
                tx_dropped += nxt.tx_dropped - prev.tx_dropped
                rx_dropped += nxt.rx_dropped - prev.rx_dropped

            throughput = None
            if duration_s > 0:
                throughput = (tx_bytes + rx_bytes) * 8.0 / duration_s
            utilization_ratio = (
                throughput / capacity if throughput is not None and capacity > 0 else None
            )

            peak = None
            for prev, nxt in zip(series, series[1:]):
                dt = nxt.elapsed_s - prev.elapsed_s
                if dt <= 0:
                    continue
                interval_bps = (nxt.tx_bytes - prev.tx_bytes + nxt.rx_bytes - prev.rx_bytes) * 8.0 / dt
                ratio = interval_bps / capacity if capacity > 0 else None
                if ratio is not None and (peak is None or ratio > peak):
                    peak = ratio

            phase_result[link_id] = {
                "capacity_bps": capacity,
                "throughput_bps": throughput,
                "utilization_ratio": utilization_ratio,
                "tx_bytes": tx_bytes,
                "rx_bytes": rx_bytes,
                "tx_dropped": tx_dropped,
                "rx_dropped": rx_dropped,
                "peak_utilization_ratio": peak if peak is not None else 0.0,
            }
        utilisation[phase_id] = phase_result
    return utilisation


# ---------------------------------------------------------------------------
# Controller events
# ---------------------------------------------------------------------------


def parse_controller_events_jsonl(path: str | os.PathLike[str]) -> list[ControllerEvent]:
    """Read a controller-events JSONL file into :class:`ControllerEvent` items."""
    text = Path(path).read_text(encoding="utf-8")
    events: list[ControllerEvent] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        events.append(ControllerEvent.from_dict(json.loads(line)))
    return events


def summarize_controller_events(
    events: Iterable[ControllerEvent], trial_start_monotonic_s: float
) -> dict[str, int]:
    """Summarise controller events relative to the trial start.

    Rule changes after ``trial_start_monotonic_s`` are "mid-trial" changes;
    everything at or before the trial start belongs to initial setup.
    """
    connected: set[int] = set()
    initial_rules = 0
    mid_trial_changes = 0
    total_changes = 0
    for event in events:
        if event.event_type == "switch_connected":
            connected.add(event.dpid)
        elif event.event_type.startswith(RULE_EVENT_PREFIX):
            total_changes += 1
            if event.monotonic_s > trial_start_monotonic_s:
                mid_trial_changes += 1
            else:
                initial_rules += 1
    return {
        "connected_switches": len(connected),
        "initial_rules_installed": initial_rules,
        "mid_trial_rule_changes": mid_trial_changes,
        "total_rule_changes": total_changes,
    }


# ---------------------------------------------------------------------------
# Summary representation
# ---------------------------------------------------------------------------

_TOP_REQUIRED = (
    "schema",
    "execution_mode",
    "experiment_id",
    "run_id",
    "trial_index",
    "topology_id",
    "workload_id",
    "seed",
    "policy_id",
    "policy_version",
    "expected_route",
    "bottleneck_link_id",
    "bottleneck_capacity_bps",
    "measurement_intervals",
    "phases",
    "controller",
    "teardown",
    "baseline_checks",
)
#: Optional top-level block distinguishing the *configured* policy from the
#: *observed* policy execution (M3.1: prevents mislabeled reactive trials).
_TOP_OPTIONAL = ("policy_execution",)
_POLICY_EXECUTION_KEYS = (
    "configured_policy",
    "execution_verified",
    "route_change_count",
    "decision_record_count",
)
_CONTROLLER_KEYS = (
    "connected_switches",
    "initial_rules_installed",
    "mid_trial_rule_changes",
    "total_rule_changes",
    "static_route_retained",
)
_TEARDOWN_KEYS = ("clean", "leftover_bridges", "leftover_interfaces")
_BASELINE_KEYS = (
    "uncongested_delivered",
    "congested_bottleneck_confirmed",
    "static_route_retained",
    "teardown_clean",
)
_INTERVAL_KEYS = ("link_poll_interval_s", "probe_interval_s")
_PHASE_FLOW_KEYS = ("flow_id", "offered_rate_bps", "measured_goodput_bps", "loss_pct", "jitter_ms")
_AGGREGATE_KEYS = ("offered_rate_bps", "goodput_bps", "loss_pct")
_LINK_STAT_KEYS = (
    "capacity_bps",
    "throughput_bps",
    "utilization_ratio",
    "tx_bytes",
    "rx_bytes",
    "tx_dropped",
    "rx_dropped",
    "peak_utilization_ratio",
)
_PROBE_KEYS = (
    "transmitted",
    "received",
    "loss_pct",
    "rtt_min_ms",
    "rtt_avg_ms",
    "rtt_max_ms",
    "rtt_p95_ms",
)


def build_summary(
    *,
    execution_mode: str,
    experiment_id: str,
    run_id: str,
    trial_index: int,
    topology_id: str,
    workload_id: str,
    seed: int,
    policy_id: str,
    policy_version: int,
    expected_route: Sequence[str],
    bottleneck_link_id: str,
    bottleneck_capacity_bps: int,
    link_poll_interval_s: float,
    probe_interval_s: float,
    phases: Mapping[str, Mapping[str, Any]],
    controller: Mapping[str, Any],
    teardown: Mapping[str, Any],
    baseline_checks: Mapping[str, bool],
) -> dict[str, Any]:
    """Assemble and validate a ``mapleleaf.summary-v1`` document."""
    document = {
        "schema": SCHEMA_NAME,
        "execution_mode": execution_mode,
        "experiment_id": experiment_id,
        "run_id": run_id,
        "trial_index": trial_index,
        "topology_id": topology_id,
        "workload_id": workload_id,
        "seed": seed,
        "policy_id": policy_id,
        "policy_version": policy_version,
        "expected_route": list(expected_route),
        "bottleneck_link_id": bottleneck_link_id,
        "bottleneck_capacity_bps": bottleneck_capacity_bps,
        "measurement_intervals": {
            "link_poll_interval_s": link_poll_interval_s,
            "probe_interval_s": probe_interval_s,
        },
        "phases": {
            phase_id: {
                "flows": [dict(flow) for flow in phases[phase_id]["flows"]],
                "aggregate": dict(phases[phase_id]["aggregate"]),
                "probe_rtt": phases[phase_id]["probe_rtt"],
                "links": {
                    link_id: dict(stats)
                    for link_id, stats in phases[phase_id]["links"].items()
                },
            }
            for phase_id in PHASE_IDS
        },
        "controller": dict(controller),
        "teardown": dict(teardown),
        "baseline_checks": dict(baseline_checks),
    }
    validate_summary(document)
    return document


def _require_summary_mapping(value: Any, label: str) -> None:
    if not isinstance(value, Mapping):
        raise SummaryValidationError(f"summary {label} must be a JSON object")


def _check_keys(block: Mapping[str, Any], keys: tuple[str, ...], label: str, optional: tuple[str, ...] = ()) -> None:
    missing = [key for key in keys if key not in block]
    if missing:
        raise SummaryValidationError(f"summary {label} is missing key(s): {', '.join(missing)}")
    unknown = sorted(set(block) - set(keys) - set(optional))
    if unknown:
        raise SummaryValidationError(f"summary {label} has unexpected key(s): {', '.join(unknown)}")


def _summary_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SummaryValidationError(f"summary {label} must be a non-empty string")
    return value


def _summary_number(value: Any, label: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SummaryValidationError(f"summary {label} must be a number")
    if minimum is not None and value < minimum:
        raise SummaryValidationError(f"summary {label} must be >= {minimum}, got {value}")
    return float(value)


def _nullable_number(value: Any, label: str, *, minimum: float | None = None) -> None:
    if value is None:
        return
    _summary_number(value, label, minimum=minimum)


def validate_summary(document: Any) -> None:
    """Validate a ``mapleleaf.summary-v1`` document (mirrors
    ``schemas/summary-v1.schema.json``)."""
    if not isinstance(document, Mapping):
        raise SummaryValidationError("summary must be a JSON object")
    _check_keys(document, _TOP_REQUIRED, "document", optional=_TOP_OPTIONAL)

    pe = document.get("policy_execution")
    if pe is not None:
        _check_keys(pe, _POLICY_EXECUTION_KEYS, "policy_execution")
        _summary_str(pe["configured_policy"], "policy_execution.configured_policy")
        if not isinstance(pe["execution_verified"], bool):
            raise SummaryValidationError(
                "summary policy_execution.execution_verified must be a boolean"
            )
        for key in ("route_change_count", "decision_record_count"):
            if isinstance(pe[key], bool) or not isinstance(pe[key], int) or pe[key] < 0:
                raise SummaryValidationError(
                    f"summary policy_execution.{key} must be a non-negative integer"
                )

    if document["schema"] != SCHEMA_NAME:
        raise SummaryValidationError(f"summary schema must be {SCHEMA_NAME!r}")
    if document["execution_mode"] not in EXECUTION_MODES:
        raise SummaryValidationError(
            f"summary execution_mode must be one of {list(EXECUTION_MODES)}, "
            f"got {document['execution_mode']!r}"
        )
    _summary_str(document["experiment_id"], "experiment_id")
    _summary_str(document["run_id"], "run_id")
    if isinstance(document["trial_index"], bool) or not isinstance(document["trial_index"], int):
        raise SummaryValidationError("summary trial_index must be an integer")
    if document["trial_index"] < 1:
        raise SummaryValidationError("summary trial_index must be >= 1")
    _summary_str(document["topology_id"], "topology_id")
    _summary_str(document["workload_id"], "workload_id")
    if isinstance(document["seed"], bool) or not isinstance(document["seed"], int):
        raise SummaryValidationError("summary seed must be an integer")
    if document["seed"] < 0:
        raise SummaryValidationError("summary seed must be >= 0")
    _summary_str(document["policy_id"], "policy_id")
    if isinstance(document["policy_version"], bool) or not isinstance(document["policy_version"], int):
        raise SummaryValidationError("summary policy_version must be an integer")
    if document["policy_version"] < 1:
        raise SummaryValidationError("summary policy_version must be >= 1")

    route = document["expected_route"]
    if (
        not isinstance(route, list)
        or len(route) < 2
        or not all(isinstance(node, str) and node for node in route)
    ):
        raise SummaryValidationError(
            "summary expected_route must be a list of at least 2 node IDs"
        )
    _summary_str(document["bottleneck_link_id"], "bottleneck_link_id")
    capacity = document["bottleneck_capacity_bps"]
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
        raise SummaryValidationError("summary bottleneck_capacity_bps must be a positive integer")

    intervals = document["measurement_intervals"]
    _require_summary_mapping(intervals, "measurement_intervals")
    _check_keys(intervals, _INTERVAL_KEYS, "measurement_intervals")
    for key in _INTERVAL_KEYS:
        _summary_number(intervals[key], f"measurement_intervals.{key}", minimum=0)
        if intervals[key] <= 0:
            raise SummaryValidationError(f"summary measurement_intervals.{key} must be > 0")

    phases = document["phases"]
    _require_summary_mapping(phases, "phases")
    _check_keys(phases, PHASE_IDS, "phases")
    for phase_id in PHASE_IDS:
        phase = phases[phase_id]
        _require_summary_mapping(phase, f"phases.{phase_id}")
        _check_keys(phase, ("flows", "aggregate", "probe_rtt", "links"), f"phases.{phase_id}")
        flows = phase["flows"]
        if not isinstance(flows, list) or not flows:
            raise SummaryValidationError(f"summary phases.{phase_id}.flows must be a non-empty list")
        for position, flow in enumerate(flows):
            _require_summary_mapping(flow, f"phases.{phase_id}.flows[{position}]")
            _check_keys(flow, _PHASE_FLOW_KEYS, f"phases.{phase_id}.flows[{position}]")
            _summary_str(flow["flow_id"], f"phases.{phase_id}.flows[{position}].flow_id")
            _summary_number(flow["offered_rate_bps"], f"phases.{phase_id}.flows[{position}].offered_rate_bps", minimum=1)
            _nullable_number(flow["measured_goodput_bps"], f"phases.{phase_id}.flows[{position}].measured_goodput_bps", minimum=0)
            _nullable_number(flow["loss_pct"], f"phases.{phase_id}.flows[{position}].loss_pct", minimum=0)
            if flow["loss_pct"] is not None and flow["loss_pct"] > 100:
                raise SummaryValidationError("summary flow loss_pct must be <= 100")
            _nullable_number(flow["jitter_ms"], f"phases.{phase_id}.flows[{position}].jitter_ms", minimum=0)

        aggregate = phase["aggregate"]
        _require_summary_mapping(aggregate, f"phases.{phase_id}.aggregate")
        _check_keys(aggregate, _AGGREGATE_KEYS, f"phases.{phase_id}.aggregate")
        _summary_number(aggregate["offered_rate_bps"], f"phases.{phase_id}.aggregate.offered_rate_bps", minimum=1)
        _nullable_number(aggregate["goodput_bps"], f"phases.{phase_id}.aggregate.goodput_bps", minimum=0)
        _nullable_number(aggregate["loss_pct"], f"phases.{phase_id}.aggregate.loss_pct", minimum=0)
        if aggregate["loss_pct"] is not None and aggregate["loss_pct"] > 100:
            raise SummaryValidationError("summary aggregate loss_pct must be <= 100")

        probe = phase["probe_rtt"]
        if probe is not None:
            _require_summary_mapping(probe, f"phases.{phase_id}.probe_rtt")
            _check_keys(probe, _PROBE_KEYS, f"phases.{phase_id}.probe_rtt")
            for key in ("transmitted", "received"):
                if probe[key] is not None and (
                    isinstance(probe[key], bool) or not isinstance(probe[key], int)
                ):
                    raise SummaryValidationError(f"summary phases.{phase_id}.probe_rtt.{key} must be an integer or null")
            _nullable_number(probe["loss_pct"], f"phases.{phase_id}.probe_rtt.loss_pct", minimum=0)
            for key in ("rtt_min_ms", "rtt_avg_ms", "rtt_max_ms", "rtt_p95_ms"):
                _nullable_number(probe[key], f"phases.{phase_id}.probe_rtt.{key}", minimum=0)

        links = phase["links"]
        _require_summary_mapping(links, f"phases.{phase_id}.links")
        for link_id, stats in links.items():
            _summary_str(link_id, f"phases.{phase_id}.links link id")
            _require_summary_mapping(stats, f"phases.{phase_id}.links[{link_id!r}]")
            _check_keys(stats, _LINK_STAT_KEYS, f"phases.{phase_id}.links[{link_id!r}]")
            capacity_bps = stats["capacity_bps"]
            if isinstance(capacity_bps, bool) or not isinstance(capacity_bps, int) or capacity_bps < 1:
                raise SummaryValidationError("summary link capacity_bps must be a positive integer")
            for key in ("throughput_bps", "utilization_ratio", "peak_utilization_ratio"):
                _nullable_number(stats[key], f"phases.{phase_id}.links[{link_id!r}].{key}", minimum=0)
            for key in ("tx_bytes", "rx_bytes", "tx_dropped", "rx_dropped"):
                if isinstance(stats[key], bool) or not isinstance(stats[key], int) or stats[key] < 0:
                    raise SummaryValidationError(
                        f"summary phases.{phase_id}.links[{link_id!r}].{key} must be a non-negative integer"
                    )

    controller = document["controller"]
    _require_summary_mapping(controller, "controller")
    _check_keys(controller, _CONTROLLER_KEYS, "controller")
    for key in ("connected_switches", "initial_rules_installed", "mid_trial_rule_changes", "total_rule_changes"):
        value = controller[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SummaryValidationError(f"summary controller.{key} must be a non-negative integer")
    if not isinstance(controller["static_route_retained"], bool):
        raise SummaryValidationError("summary controller.static_route_retained must be a boolean")

    teardown = document["teardown"]
    _require_summary_mapping(teardown, "teardown")
    _check_keys(teardown, _TEARDOWN_KEYS, "teardown")
    if not isinstance(teardown["clean"], bool):
        raise SummaryValidationError("summary teardown.clean must be a boolean")
    for key in ("leftover_bridges", "leftover_interfaces"):
        value = teardown[key]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise SummaryValidationError(f"summary teardown.{key} must be a list of strings")

    checks = document["baseline_checks"]
    _require_summary_mapping(checks, "baseline_checks")
    _check_keys(checks, _BASELINE_KEYS, "baseline_checks")
    for key in _BASELINE_KEYS:
        if not isinstance(checks[key], bool):
            raise SummaryValidationError(f"summary baseline_checks.{key} must be a boolean")


def summary_json_text(document: Any) -> str:
    """Return the deterministic JSON text for a validated summary document."""
    validate_summary(document)
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def write_summary(path: str | os.PathLike[str], document: Any) -> None:
    """Validate ``document`` and write it as JSON text to ``path``."""
    Path(path).write_text(summary_json_text(document), encoding="utf-8")


def read_summary(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read, parse, and validate the summary document at ``path``."""
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise SummaryValidationError(
            f"summary file {os.fspath(path)!r} is not valid JSON: {error}"
        ) from error
    validate_summary(document)
    return document


# ---------------------------------------------------------------------------
# Multi-run reproducibility comparison (M2B criterion #4)
# ---------------------------------------------------------------------------


def _variability(a: Any, b: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"a": a, "b": b, "delta": None, "relative_delta": None}
    if a is None or b is None:
        return entry
    delta = b - a
    entry["delta"] = delta
    if a == 0 and b == 0:
        entry["relative_delta"] = 0.0
    elif a == 0:
        entry["relative_delta"] = None
    else:
        entry["relative_delta"] = delta / a
    return entry


def compare_summaries(summary_a: Mapping[str, Any], summary_b: Mapping[str, Any]) -> dict[str, Any]:
    """Compare two trial summaries for reproducibility and variability.

    Verifies identical configuration (expected route, workload seed, and
    schedule) and reports observed variability in per-phase goodput, loss,
    probe RTT, and bottleneck link utilisation.
    """
    mismatches: list[str] = []
    if summary_a["expected_route"] != summary_b["expected_route"]:
        mismatches.append("expected_route differs")
    if summary_a["seed"] != summary_b["seed"]:
        mismatches.append("workload seed differs")
    if summary_a["workload_id"] != summary_b["workload_id"]:
        mismatches.append("workload_id differs")

    schedule_match = True
    for phase_id in PHASE_IDS:
        flows_a = {f["flow_id"]: f["offered_rate_bps"] for f in summary_a["phases"][phase_id]["flows"]}
        flows_b = {f["flow_id"]: f["offered_rate_bps"] for f in summary_b["phases"][phase_id]["flows"]}
        if flows_a != flows_b:
            schedule_match = False
            mismatches.append(f"{phase_id} schedule (offered rates) differs")

    bottleneck_link_id = summary_a["bottleneck_link_id"]
    if summary_b["bottleneck_link_id"] != bottleneck_link_id:
        mismatches.append("bottleneck_link_id differs")

    phase_variability: dict[str, dict[str, Any]] = {}
    for phase_id in PHASE_IDS:
        phase_a = summary_a["phases"][phase_id]
        phase_b = summary_b["phases"][phase_id]
        probe_a = phase_a["probe_rtt"] or {}
        probe_b = phase_b["probe_rtt"] or {}
        link_stats = (
            phase_a["links"].get(bottleneck_link_id, {}) or {}
            if bottleneck_link_id else {}
        )
        link_stats_b = (
            phase_b["links"].get(summary_b["bottleneck_link_id"], {}) or {}
            if summary_b["bottleneck_link_id"] else {}
        )
        phase_variability[phase_id] = {
            "aggregate_goodput_bps": _variability(
                phase_a["aggregate"]["goodput_bps"], phase_b["aggregate"]["goodput_bps"]
            ),
            "aggregate_loss_pct": _variability(
                phase_a["aggregate"]["loss_pct"], phase_b["aggregate"]["loss_pct"]
            ),
            "probe_rtt_avg_ms": _variability(
                probe_a.get("rtt_avg_ms"), probe_b.get("rtt_avg_ms")
            ),
            "probe_rtt_p95_ms": _variability(
                probe_a.get("rtt_p95_ms"), probe_b.get("rtt_p95_ms")
            ),
            "bottleneck_utilization_ratio": _variability(
                link_stats.get("utilization_ratio"),
                link_stats_b.get("utilization_ratio"),
            ),
        }

    return {
        "schema": "mapleleaf.summary-comparison-v1",
        "matches": not mismatches,
        "mismatches": mismatches,
        "expected_route_match": summary_a["expected_route"] == summary_b["expected_route"],
        "seed_match": summary_a["seed"] == summary_b["seed"],
        "schedule_match": schedule_match,
        "bottleneck_link_id": bottleneck_link_id,
        "phase_variability": phase_variability,
    }
