"""M5E: measurement collection and validation tests (worker B).

These tests pin the M5E measurement-collection contract for one run
directory:

* ``mapleleaf.measurement_collection.collect_capture(run_dir,
  source_execution_mode=...)`` reads a run directory READ-ONLY, assembles
  a ``mapleleaf.instrumentation-capture-v2`` capture document from the raw
  capture files (shared clock anchor, ``ping -D`` probe log, iperf3
  receiver JSON per (phase, flow) with received and out-of-order counts,
  ``tc -s qdisc show`` snapshots, controller rule events and the decision
  log) and validates it with
  ``mapleleaf.measurement_evidence.validate_capture``.  The capture kind
  is decided by the SYNTHETIC FIXTURE MARKER: the committed fixture (and
  every ``build_live_run`` product) carries ``capture/FIXTURE``, so its
  capture is labelled ``synthetic`` and the marker is exposed in every
  readiness and capture output; ``measured`` is reserved for UNMARKED
  live-mininet run directories (a marker-removed copy of the fixture
  stands in for one in the tests).
* The wall and monotonic clock scales are never mixed: wall-epoch values
  written into monotonic fields are blocked, never converted, and no clock
  origin is inferred from the data.
* Missing or inconsistent evidence produces a BLOCKED readiness result with
  explicit reasons; nothing is imputed.  Historical-format run directories
  (``comparative_fixtures.build_run_dir``: no anchor, no queue samples, no
  receiver out-of-order counts) come out blocked, listing what is missing.
* ``validate_capture`` accepts ``capture_kind`` ``"measured"`` ONLY when
  the caller states the source run's execution_mode is ``live-mininet``;
  synthetic fixture documents are accepted only WITHOUT a source statement
  and a model quantity (``reorder_exposed_pct``, queue-model delay,
  predictions) can never be accepted as measured.
* A healthy zero-switch trial is valid with no transitions.
* ``scripts/collect_m5e_capture.py`` is a read-only CLI: exit 0 ready, 2
  blocked or invalid input; it never writes into the run directory.

The committed fixture under ``tests/fixtures/m5e_capture/live-run-001/``
holds representative raw files in the exact formats a future live
collector must write (real ``ping -D`` output with a ``PING ...`` banner;
real ``tc -s qdisc show`` HTB and netem blocks with ``backlog Nb Np``;
iperf3 receiver JSON with ``out_of_order`` counts) and is byte-identical
to a fresh build by this file's ``build_live_run``.  The fixture is a
SYNTHETIC live-format fixture and is visibly MARKED as such: it carries
the ``capture/FIXTURE`` marker document, so it can never be collected or
labelled ``measured``.

Safety framing (unchanged from the earlier milestones): every fixture
here is generated locally in per-test temporary directories or committed
under ``tests/fixtures``; no historical artifact is modified (input run
directories are hashed before and after collection and stay
byte-for-byte unchanged); nothing starts a controller, Mininet process,
network or physical interface; the standard library is the only
dependency.  Run offline from the repository root:

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import comparative_fixtures as fixtures  # noqa: E402
from mapleleaf import measurement_collection, metrics  # noqa: E402
from mapleleaf.decision_log import validate_decision_record  # noqa: E402
from mapleleaf.emulation_contracts import (  # noqa: E402
    ControllerEvent,
    LinkCounterSample,
)
from mapleleaf.measurement_evidence import (  # noqa: E402
    SOURCE_EXECUTION_MODE_LIVE,
    validate_capture,
)
from mapleleaf.workload import (  # noqa: E402
    generate_workload,
    read_workload,
    write_workload,
)
from test_m5c_measurement_evidence import _synthetic_capture  # noqa: E402

#: The committed representative live-format fixture run directory.
FIXTURE_RUN_DIR = TESTS_DIR / "fixtures" / "m5e_capture" / "live-run-001"

#: The synthetic live-format fixture marker: a run directory carrying
#: ``capture/FIXTURE`` is a SYNTHETIC fixture (built by ``build_live_run``
#: below), never a live run.  The collector labels its capture
#: ``synthetic`` and exposes the marker in every readiness and capture
#: output; ``measured`` stays reserved for unmarked live-mininet runs.
FIXTURE_MARKER_REL = "capture/FIXTURE"
FIXTURE_MARKER_TEXT = (
    json.dumps(
        {
            "schema": "mapleleaf.fixture-marker-v1",
            "capture_kind": "synthetic",
            "description": (
                "Synthetic live-format fixture built deterministically by "
                "tests/test_m5e_measurement.py::build_live_run. This "
                "directory is not a live-mininet run; every metric derived "
                "from it stays synthetic."
            ),
        },
        indent=2,
        sort_keys=True,
    )
    + "\n"
)

#: Synthetic fixture constants (deterministic; never a measured claim).
SEED = 7
WORKLOAD = generate_workload(SEED)
ANCHOR_WALL_S = 1_796_000_000.0
ANCHOR_MONOTONIC_S = 5_000.0
TRIAL_DURATION_S = float(WORKLOAD["trial_duration_s"])
QUEUE_IDS = ("s2-s4-egress", "s3-s4-egress")
HTB_RATE_BPS = {"s2-s4-egress": 10_000_000, "s3-s4-egress": 100_000_000}
NETEM_LIMIT_PACKETS = 1000
QDISC_SAMPLE_INTERVAL_S = 2.0
PROBE_INTERVAL_S = 0.5
POLL_INTERVAL_S = 2.0
CHANGE_TIMES = (45.0, 50.0)

POLICY_REACTIVE = fixtures.POLICY_REACTIVE
POLICY_CONVENTIONAL = fixtures.POLICY_CONVENTIONAL
EXPECTED_ROUTE = fixtures.EXPECTED_ROUTE
ALTERNATE_ROUTE = fixtures.ALTERNATE_ROUTE
SWITCH_DPIDS = (1, 2, 3, 4)
INITIAL_RULES = 14
HIGH_THRESHOLD, LOW_THRESHOLD = 0.8, 0.5

#: The diamond's emulated interfaces (endpoints, name, capacity).
INTERFACES = (
    (("h1", "s1"), "s1-eth1", 100_000_000),
    (("h2", "s4"), "s4-eth1", 100_000_000),
    (("s1", "s2"), "s1-eth2", 100_000_000),
    (("s1", "s2"), "s2-eth1", 100_000_000),
    (("s1", "s3"), "s1-eth3", 100_000_000),
    (("s1", "s3"), "s3-eth1", 100_000_000),
    (("s2", "s4"), "s2-eth2", 10_000_000),
    (("s2", "s4"), "s4-eth2", 10_000_000),
    (("s3", "s4"), "s3-eth2", 100_000_000),
    (("s3", "s4"), "s4-eth3", 100_000_000),
)


# ---------------------------------------------------------------------------
# Deterministic live-format fixture builder (the committed fixture is a
# byte-identical product of this function).
# ---------------------------------------------------------------------------


from mapleleaf.numeric import sequential_float_sum  # noqa: E402


def neumaier_float_sum(values, start: float = 0.0) -> float:
    """Reference Neumaier compensated float sum (CPython 3.12+ ``sum`` algorithm).

    Starting in Python 3.12, built-in ``sum`` over floats accumulates using
    Neumaier's improved Kahan-Babuska algorithm (one running sum plus one
    compensation term), rather than plain left-to-right addition (Python <=
    3.11) or Shewchuk's exact-rounded ``math.fsum``.  All three algorithms
    can return different floats on the same input.
    """
    total = float(start)
    compensation = 0.0
    for value in values:
        item = float(value)
        tentative = total + item
        if math.isfinite(tentative):
            if abs(total) >= abs(item):
                compensation += (total - tentative) + item
            else:
                compensation += (item - tentative) + total
        else:
            compensation = 0.0
        total = tentative
    return total + compensation


def _probe_rtt_ms(elapsed_s: float) -> float:
    """Deterministic per-reply RTT: ~1 ms off-load, ~2.6 ms congested."""
    tick = int(round(elapsed_s * 10))
    if 10.0 <= elapsed_s < 30.0:
        return 1.0 + 0.02 * (tick % 5)
    if 40.0 <= elapsed_s < 60.0:
        return 2.0 + 0.10 * (tick % 7)
    return 1.0 + 0.01 * (tick % 3)


def _ping_replies() -> list[tuple[float, int, float]]:
    """``ping -D`` replies every 0.5 s from run start to trial end."""
    replies = []
    seq = 0
    elapsed = 0.0
    while elapsed <= TRIAL_DURATION_S + 1e-9:
        seq += 1
        replies.append((elapsed, seq, _probe_rtt_ms(elapsed)))
        elapsed += PROBE_INTERVAL_S
    return replies


def _ping_log_text() -> str:
    lines = ["PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data."]
    for elapsed, seq, rtt in _ping_replies():
        lines.append(
            f"[{ANCHOR_WALL_S + elapsed:.6f}] 64 bytes from 10.10.0.2: "
            f"icmp_seq={seq} ttl=64 time={rtt:.3f} ms"
        )
    lines.append("--- 10.10.0.2 ping statistics ---")
    lines.append(
        f"{len(_ping_replies())} packets transmitted, {len(_ping_replies())} "
        f"received, 0% packet loss, time 60000ms"
    )
    lines.append("rtt min/avg/max/mdev = 1.000/1.417/2.600/0.245 ms")
    return "\n".join(lines) + "\n"


def _phase_probe_block(phase: dict) -> dict:
    """Summary probe-RTT block computed from the same probe series."""
    rtts = [
        rtt
        for elapsed, _seq, rtt in _ping_replies()
        if phase["start_s"] <= elapsed < phase["end_s"]
    ]
    ordered = sorted(rtts)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return {
        "transmitted": len(rtts),
        "received": len(rtts),
        "loss_pct": 0.0,
        "rtt_min_ms": min(rtts),
        "rtt_avg_ms": round(sequential_float_sum(rtts) / len(rtts), 3),
        "rtt_max_ms": max(rtts),
        "rtt_p95_ms": ordered[rank - 1],
    }


def _receiver_numbers() -> dict:
    """Deterministic per-(phase, flow) iperf3 receiver numbers."""
    numbers = {}
    for phase in WORKLOAD["phases"]:
        phase_id = phase["phase_id"]
        congested = phase_id == "congested"
        for flow in phase["flows"]:
            size = flow["packet_size_bytes"]
            offered = flow["offered_rate_bps"]
            sent = max(1, round(offered * phase["duration_s"] / (8 * size)))
            received = max(1, round(sent * (0.88 if congested else 0.995)))
            out_of_order = round(received * 0.06) if congested else 0
            numbers[(phase_id, flow["flow_id"])] = {
                "packets_sent": sent,
                "received_packets": received,
                "out_of_order_packets": out_of_order,
                "bytes": received * size,
                "lost_percent": round((sent - received) / sent * 100.0, 6),
                "jitter_ms": 0.42 if congested else 0.25,
                "bits_per_second": received * size * 8 / phase["duration_s"],
                "seconds": float(phase["duration_s"]),
            }
    return numbers


def _iperf3_document(info: dict, offered_bps: int, blksize: int, duration_s: int) -> dict:
    """One iperf3 receiver (server) JSON report with reordering counts."""
    receiver = {
        "bytes": info["bytes"],
        "jitter_ms": info["jitter_ms"],
        "lost_percent": info["lost_percent"],
        "packets": info["received_packets"],
        "seconds": info["seconds"],
        "out_of_order": info["out_of_order_packets"],
    }
    return {
        "start": {
            "connected": [
                {
                    "remote_host": "10.10.0.1",
                    "remote_port": 5201,
                    "local_host": "10.10.0.2",
                    "local_port": 5001,
                }
            ],
            "timestamp": {"timesecs": int(ANCHOR_WALL_S + 10)},
            "version": "iperf 3.16",
            "system": "Linux mininet-host 6.8.0",
            "test_start": {
                "protocol": "UDP",
                "num_streams": 1,
                "blksize": blksize,
                "omit": 0,
                "duration": duration_s,
                "bytes": 0,
                "blocks": 0,
                "reverse": 0,
                "tos": 0,
                "target_bitrate": offered_bps,
            },
        },
        "end": {
            "streams": [
                {
                    "udp": {
                        "bytes": info["bytes"],
                        "jitter_ms": info["jitter_ms"],
                        "lost_percent": info["lost_percent"],
                        "packets": info["received_packets"],
                        "seconds": info["seconds"],
                        "out_of_order": info["out_of_order_packets"],
                    }
                }
            ],
            "sum": dict(receiver),
            "sum_received": dict(receiver),
            "cpu_utilization_percent": {
                "host_total": 3.4,
                "host_user": 1.1,
                "host_system": 2.3,
                "remote_total": 0.0,
                "remote_user": 0.0,
                "remote_system": 0.0,
                "remote_idle": 100.0,
            },
        },
    }


def _controller_events(route_change_times: tuple) -> list[ControllerEvent]:
    """Controller events with RAW monotonic times around the anchor.

    The anchor is captured after the initial route installation: connects,
    ready marker and the 14 initial installs precede it, mid-trial remove/
    install pairs follow each switch decision (removal first, then the
    application 5 ms and 10 ms after the decision), teardown removals and
    disconnects come after trial end.
    """
    events = []

    def add(event_type, dpid, switch_id, elapsed_s, detail):
        events.append(
            ControllerEvent(
                timestamp_s=ANCHOR_WALL_S + elapsed_s,
                monotonic_s=ANCHOR_MONOTONIC_S + elapsed_s,
                event_type=event_type,
                dpid=dpid,
                switch_id=switch_id,
                detail=dict(detail),
            )
        )

    for dpid in SWITCH_DPIDS:
        add("switch_connected", dpid, None, -10.0 + 0.1 * dpid, {"dpid": dpid})
    add("controller_ready", 0, None, -9.5, {"ready": True})
    for index in range(INITIAL_RULES):
        dpid = 1 + (index % 4)
        add("flow_mod_install", dpid, f"s{dpid}", -9.0 + 0.05 * index,
            {"priority": 100, "table_id": 0})
    current = EXPECTED_ROUTE
    for change_s in sorted(float(t) for t in route_change_times):
        target = ALTERNATE_ROUTE if current == EXPECTED_ROUTE else EXPECTED_ROUTE
        add("flow_mod_remove", 2, "s2", change_s + 0.005,
            {"route": list(current), "kind": "l2_unicast"})
        add("flow_mod_install", 2, "s2", change_s + 0.010,
            {"route": list(target), "kind": "l2_unicast"})
        current = target
    if route_change_times:
        add("table-miss", 2, "s2", max(route_change_times) + 0.3,
            {"table_id": 0, "reason": "packet-in"})
    add("flow_mod_remove", 2, "s2", 60.5,
        {"route": list(EXPECTED_ROUTE), "kind": "teardown"})
    add("flow_mod_remove", 3, "s3", 60.8,
        {"route": list(ALTERNATE_ROUTE), "kind": "teardown"})
    for dpid in SWITCH_DPIDS:
        add("switch_disconnected", dpid, f"s{dpid}", 61.0 + 0.1 * dpid, {})
    return events


def _decision_record(*, action, route, previous_route, elapsed_s,
                     trigger_link_id, trigger_utilization, reason) -> dict:
    record = {
        "schema": "mapleleaf.decision-log-v1",
        "policy_id": POLICY_REACTIVE,
        "timestamp_s": ANCHOR_WALL_S + elapsed_s,
        "monotonic_s": ANCHOR_MONOTONIC_S + elapsed_s,
        "action": action,
        "route": list(route),
        "previous_route": list(previous_route),
        "trigger_link_id": trigger_link_id,
        "trigger_utilization": trigger_utilization,
        "high_threshold": HIGH_THRESHOLD,
        "low_threshold": LOW_THRESHOLD,
        "decision_latency_s": 0.008,
        "reason": reason,
    }
    validate_decision_record(record)
    return record


def _active_route(change_times, elapsed_s):
    route = EXPECTED_ROUTE
    for change_s in change_times:
        if change_s <= elapsed_s:
            route = ALTERNATE_ROUTE if route == EXPECTED_ROUTE else EXPECTED_ROUTE
    return route


def _decision_records(route_change_times: tuple) -> list[dict]:
    """Time-ordered decision records: keep polls plus each route switch."""
    change_times = sorted(float(t) for t in route_change_times)
    keep_times = [10.5 + 2.0 * index for index in range(25)]
    entries = [(t, "switch") for t in change_times] + [(t, "keep") for t in keep_times]
    entries.sort(key=lambda entry: entry[0])
    records = []
    current = EXPECTED_ROUTE
    for elapsed_s, kind in entries:
        if kind == "keep":
            active = _active_route(change_times, elapsed_s)
            records.append(
                _decision_record(
                    action="keep-route",
                    route=active,
                    previous_route=active,
                    elapsed_s=elapsed_s,
                    trigger_link_id=None,
                    trigger_utilization=None,
                    reason="utilization within hysteresis band",
                )
            )
        else:
            target = ALTERNATE_ROUTE if current == EXPECTED_ROUTE else EXPECTED_ROUTE
            trigger = ("s2-s4", 0.86) if target == ALTERNATE_ROUTE else ("s1-s3", 0.31)
            records.append(
                _decision_record(
                    action="switch-route",
                    route=target,
                    previous_route=current,
                    elapsed_s=elapsed_s,
                    trigger_link_id=trigger[0],
                    trigger_utilization=trigger[1],
                    reason="threshold crossing with hysteresis",
                )
            )
            current = target
    return records


def _qdisc_log_text(queue_id: str) -> str:
    """One ``tc -s qdisc show`` snapshot file for a planned egress queue.

    Each block: the ``# mono`` timestamp marker, the real tc text (HTB
    qdisc line, stats, backlog, netem line with its ``limit`` in packets,
    backlog, and the ``class htb ... rate`` line carrying the HTB rate).
    """
    rate_token = "10Mbit" if HTB_RATE_BPS[queue_id] == 10_000_000 else "100Mbit"
    blocks = []
    step = int(QDISC_SAMPLE_INTERVAL_S)
    for elapsed in range(0, int(TRIAL_DURATION_S) + 1, step):
        if queue_id == "s2-s4-egress":
            if elapsed >= 40:
                packets = min(20, (elapsed - 40) // 2 + 1)
            elif elapsed >= 10:
                packets = 2
            else:
                packets = 0
        else:
            packets = 1 if 45 <= elapsed < 55 else 0
        bytes_ = packets * 1024
        sent_bytes = 1_000_000 + elapsed * 500_000
        sent_pkt = 1_000 + elapsed * 500
        blocks.append(
            f"# mono {ANCHOR_MONOTONIC_S + elapsed:.6f}\n"
            "qdisc htb 8001: root refcnt 2 r2q 10 default 30 "
            "direct_packets_stat 0 direct_qlen 4294\n"
            f" Sent {sent_bytes} bytes {sent_pkt} pkt "
            "(dropped 0, overlimits 0 requeues 0)\n"
            " backlog 0b 0p requeues 0\n"
            "qdisc netem 8002: parent 8001:30 limit "
            f"{NETEM_LIMIT_PACKETS} delay 10.0ms\n"
            f" Sent {sent_bytes} bytes {sent_pkt} pkt "
            "(dropped 0, overlimits 0 requeues 0)\n"
            f" backlog {bytes_}b {packets}p requeues 0\n"
            "class htb 8001:30 root leaf 8002: prio 0 rate "
            f"{rate_token} ceil {rate_token} burst 1600b cburst 1600b"
        )
    return "\n".join(blocks) + "\n"


def _link_counter_lines() -> list[str]:
    """One LinkCounterSample JSONL line per interface per poll."""
    lines = []
    for poll in range(0, int(TRIAL_DURATION_S) + 1, int(POLL_INTERVAL_S)):
        elapsed_s = float(poll)
        for endpoints, interface_name, capacity_bps in INTERFACES:
            tx_bytes = int(capacity_bps / 8.0 * elapsed_s * 0.20)
            sample = LinkCounterSample(
                elapsed_s=elapsed_s,
                link_id=f"{endpoints[0]}-{endpoints[1]}",
                endpoints=endpoints,
                interface_name=interface_name,
                capacity_bps=capacity_bps,
                tx_bytes=tx_bytes,
                rx_bytes=tx_bytes,
                tx_packets=tx_bytes // 1024,
                rx_packets=tx_bytes // 1024,
                tx_dropped=0,
                rx_dropped=0,
            )
            lines.append(json.dumps(sample.to_dict(), sort_keys=True))
    return lines


def _summary_document(run_id: str, policy_id: str, route_change_times: tuple) -> dict:
    """A valid live-labelled ``mapleleaf.summary-v1`` for the fixture."""
    numbers = _receiver_numbers()
    phases_block = {}
    for phase in WORKLOAD["phases"]:
        phase_id = phase["phase_id"]
        flows = []
        goodputs = []
        losses = []
        for flow in phase["flows"]:
            info = numbers[(phase_id, flow["flow_id"])]
            flows.append(
                {
                    "flow_id": flow["flow_id"],
                    "offered_rate_bps": flow["offered_rate_bps"],
                    "measured_goodput_bps": info["bits_per_second"],
                    "loss_pct": info["lost_percent"],
                    "jitter_ms": info["jitter_ms"],
                }
            )
            goodputs.append(info["bits_per_second"])
            losses.append(info["lost_percent"])
        phases_block[phase_id] = {
            "flows": flows,
            "aggregate": {
                "offered_rate_bps": phase["total_offered_rate_bps"],
                "goodput_bps": sequential_float_sum(goodputs),
                "loss_pct": sequential_float_sum(losses) / len(losses),
            },
            "probe_rtt": _phase_probe_block(phase),
            "links": {
                "s2-s4": {
                    "capacity_bps": 10_000_000,
                    "throughput_bps": 4_500_000
                    if phase_id == "uncongested"
                    else 9_200_000,
                    "utilization_ratio": 0.45 if phase_id == "uncongested" else 0.92,
                    "tx_bytes": 11_250_000 if phase_id == "uncongested" else 23_000_000,
                    "rx_bytes": 11_250_000 if phase_id == "uncongested" else 23_000_000,
                    "tx_dropped": 0,
                    "rx_dropped": 0,
                    "peak_utilization_ratio": 0.47 if phase_id == "uncongested" else 0.94,
                },
                "s1-s3": {
                    "capacity_bps": 100_000_000,
                    "throughput_bps": 3_000_000 if phase_id == "uncongested" else 5_000_000,
                    "utilization_ratio": 0.03 if phase_id == "uncongested" else 0.05,
                    "tx_bytes": 7_500_000 if phase_id == "uncongested" else 12_500_000,
                    "rx_bytes": 7_500_000 if phase_id == "uncongested" else 12_500_000,
                    "tx_dropped": 0,
                    "rx_dropped": 0,
                    "peak_utilization_ratio": 0.04 if phase_id == "uncongested" else 0.06,
                },
            },
        }
    mid_rule_changes = 2 * len(route_change_times)
    total_rule_changes = INITIAL_RULES + mid_rule_changes
    decision_count = 25 + len(route_change_times) if policy_id == POLICY_REACTIVE else 0
    summary = metrics.build_summary(
        execution_mode="live-mininet",
        experiment_id="m5e-live-capture-fixture",
        run_id=run_id,
        trial_index=1,
        topology_id="diamond-v1",
        workload_id=WORKLOAD["workload_id"],
        seed=SEED,
        policy_id=policy_id,
        policy_version=1,
        expected_route=list(EXPECTED_ROUTE),
        bottleneck_link_id="s2-s4",
        bottleneck_capacity_bps=10_000_000,
        link_poll_interval_s=POLL_INTERVAL_S,
        probe_interval_s=PROBE_INTERVAL_S,
        phases=phases_block,
        controller={
            "connected_switches": len(SWITCH_DPIDS),
            "initial_rules_installed": INITIAL_RULES,
            "mid_trial_rule_changes": mid_rule_changes,
            "total_rule_changes": total_rule_changes,
            "static_route_retained": mid_rule_changes == 0,
        },
        teardown={"clean": True, "leftover_bridges": [], "leftover_interfaces": []},
        baseline_checks={
            "uncongested_delivered": True,
            "congested_bottleneck_confirmed": True,
            "static_route_retained": mid_rule_changes == 0,
            "teardown_clean": True,
        },
    )
    summary["policy_execution"] = {
        "configured_policy": policy_id,
        "execution_verified": True,
        "route_change_count": len(route_change_times),
        "decision_record_count": decision_count,
    }
    metrics.validate_summary(summary)
    return summary


def build_live_run(root, *, run_id: str = "live-run-001",
                   policy_id: str = POLICY_REACTIVE,
                   route_change_times: tuple = CHANGE_TIMES) -> Path:
    """Write one complete live-format run directory under ``<root>/<run_id>``.

    The committed fixture ``tests/fixtures/m5e_capture/live-run-001`` is a
    byte-identical product of this function (default arguments).  The
    directory is a SYNTHETIC live-format fixture and is visibly marked as
    such: the builder writes the fixture marker ``capture/FIXTURE``, so
    the collector labels the run's capture ``synthetic`` (never
    ``measured``) and the marker stays visible in every readiness and
    capture output.
    """
    root = Path(root)
    run_dir = root / run_id
    raw_dir = run_dir / "raw"
    capture_dir = run_dir / "capture"
    raw_dir.mkdir(parents=True, exist_ok=True)
    capture_dir.mkdir(parents=True, exist_ok=True)

    write_workload(run_dir / "workload.json", WORKLOAD)
    metrics.write_summary(run_dir / "summary.json",
                          _summary_document(run_id, policy_id, route_change_times))

    (raw_dir / "ping.log").write_text(_ping_log_text(), encoding="utf-8")
    (raw_dir / "link_counters.jsonl").write_text(
        "\n".join(_link_counter_lines()) + "\n", encoding="utf-8"
    )
    (raw_dir / "controller_events.jsonl").write_text(
        "\n".join(
            json.dumps(event.to_dict(), sort_keys=True)
            for event in _controller_events(route_change_times)
        )
        + "\n",
        encoding="utf-8",
    )
    if policy_id == POLICY_REACTIVE:
        (raw_dir / "decision_log.jsonl").write_text(
            "\n".join(
                json.dumps(record, sort_keys=True)
                for record in _decision_records(route_change_times)
            )
            + "\n",
            encoding="utf-8",
        )
    numbers = _receiver_numbers()
    for phase in WORKLOAD["phases"]:
        for flow in phase["flows"]:
            document = _iperf3_document(
                numbers[(phase["phase_id"], flow["flow_id"])],
                flow["offered_rate_bps"],
                flow["packet_size_bytes"],
                int(phase["duration_s"]),
            )
            (raw_dir / f"iperf3_{phase['phase_id']}_{flow['flow_id']}.json").write_text(
                json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
    (capture_dir / "clock_anchor.json").write_text(
        json.dumps(
            {
                "schema": "mapleleaf.clock-anchor-v1",
                "wall_time_s": ANCHOR_WALL_S,
                "monotonic_s": ANCHOR_MONOTONIC_S,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    (capture_dir / "capture_plan.json").write_text(
        json.dumps(
            {
                "schema": "mapleleaf.capture-plan-v1",
                "queue_ids": list(QUEUE_IDS),
                "qdisc_sample_interval_s": QDISC_SAMPLE_INTERVAL_S,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    for queue_id in QUEUE_IDS:
        (capture_dir / f"qdisc_{queue_id}.log").write_text(
            _qdisc_log_text(queue_id), encoding="utf-8"
        )
    (run_dir / FIXTURE_MARKER_REL).write_text(
        FIXTURE_MARKER_TEXT, encoding="utf-8"
    )
    return run_dir


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def collect(run_dir, mode: str = "live-mininet") -> dict:
    """Call the collector under test exactly as the contract spells it."""
    return measurement_collection.collect_capture(
        run_dir, source_execution_mode=mode
    )


def reasons_text(report: dict) -> str:
    """All blocked reasons joined for substring assertions."""
    return "\n".join(report["reasons"])


def snapshot_tree(root) -> dict:
    """``{relative posix path: file digest or "<dir>"}`` of a directory."""
    root = Path(root)
    tree = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            tree[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            tree[relative] = "<dir>"
    return tree


def _edit_json_file(path, mutate) -> None:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    mutate(document)
    Path(path).write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _edit_jsonl_file(path, mutate_records) -> None:
    records = [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    records = mutate_records(records)
    Path(path).write_text(
        "\n".join(json.dumps(record, sort_keys=True) for record in records) + "\n",
        encoding="utf-8",
    )


def _qdisc_blocks(text: str) -> list[list[str]]:
    lines = text.splitlines()
    blocks: list[list[str]] = [[]]
    for line in lines:
        if line.startswith("# mono"):
            blocks.append([line])
        else:
            blocks[-1].append(line)
    return [block for block in blocks if block]


class M5ETestCase(unittest.TestCase):
    """Per-test temporary root; every fixture written here is synthetic."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m5e-measurement-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def fixture_copy(self) -> Path:
        """A writable copy of the committed live-format fixture run."""
        copied = self.tmp / FIXTURE_RUN_DIR.name
        shutil.copytree(FIXTURE_RUN_DIR, copied)
        return copied

    def unmarked_fixture_copy(self) -> Path:
        """A writable copy of the fixture with the marker REMOVED.

        The committed fixture is a marked synthetic fixture (its capture
        is labelled ``synthetic``); removing ``capture/FIXTURE`` turns the
        copy into what a real unmarked live-mininet run directory looks
        like, which is the only shape that may collect as ``measured``.
        """
        copied = self.fixture_copy()
        (copied / FIXTURE_MARKER_REL).unlink()
        return copied


# ---------------------------------------------------------------------------
# Raw artifact parsers: real tool output formats
# ---------------------------------------------------------------------------


class RawParserTest(unittest.TestCase):
    """The parsers read real ``ping -D``, ``tc`` and iperf3 output shapes."""

    def test_qdisc_snapshots_parse_real_tc_text(self):
        blocks = _qdisc_blocks(_qdisc_log_text("s2-s4-egress"))
        snapshots = measurement_collection.parse_qdisc_snapshots(
            "\n".join(blocks[5])
        )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["htb_rate_bps"], 10_000_000)
        self.assertEqual(snapshots[0]["netem_limit_packets"], NETEM_LIMIT_PACKETS)
        self.assertEqual(snapshots[0]["backlog_bytes"], 2 * 1024)
        self.assertEqual(snapshots[0]["backlog_packets"], 2)
        self.assertEqual(snapshots[0]["monotonic_s"], ANCHOR_MONOTONIC_S + 10.0)

    def test_qdisc_parser_rejects_incomplete_or_ambiguous_blocks(self):
        complete = _qdisc_blocks(_qdisc_log_text("s2-s4-egress"))[5]

        def drop(prefix):
            return "\n".join(
                line for line in complete if not line.startswith(prefix)
            )

        for prefix, needle in (
            ("qdisc netem", "netem"),
            ("class htb", "rate"),
            (" backlog", "backlog"),
        ):
            with self.assertRaises(ValueError) as caught:
                measurement_collection.parse_qdisc_snapshots(drop(prefix))
            self.assertIn(needle, str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_snapshots("qdisc htb 1: root\n")
        self.assertIn("before the first '# mono'", str(caught.exception))
        doubled = "\n".join(complete + [complete[-1]])
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_snapshots(doubled)
        self.assertIn("ambiguous", str(caught.exception))

    def test_qdisc_parser_handles_kbit_rates(self):
        block = _qdisc_blocks(_qdisc_log_text("s2-s4-egress"))[5]
        block = [
            line.replace("rate 10Mbit", "rate 9600Kbit").replace(
                "ceil 10Mbit", "ceil 9600Kbit")
            for line in block
        ]
        snapshots = measurement_collection.parse_qdisc_snapshots("\n".join(block))
        self.assertEqual(snapshots[0]["htb_rate_bps"], 9_600_000)

    def test_receiver_counts_require_packets_and_out_of_order(self):
        numbers = _receiver_numbers()
        document = _iperf3_document(numbers[("congested", "f1")], 4_000_000, 1024, 20)
        counts = measurement_collection.parse_receiver_counts(document)
        self.assertEqual(counts["received_packets"], numbers[("congested", "f1")]["received_packets"])
        self.assertEqual(counts["out_of_order_packets"], numbers[("congested", "f1")]["out_of_order_packets"])
        without_ooo = copy.deepcopy(document)
        del without_ooo["end"]["sum_received"]["out_of_order"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_receiver_counts(without_ooo)
        self.assertIn("out_of_order", str(caught.exception))
        sender_only = {"end": {"sum_sent": {"packets": 10}}}
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_receiver_counts(sender_only)
        self.assertIn("receiver", str(caught.exception))

    def test_clock_anchor_and_capture_plan_parse_strictly(self):
        anchor = measurement_collection.parse_clock_anchor(
            {"schema": "mapleleaf.clock-anchor-v1",
             "wall_time_s": ANCHOR_WALL_S, "monotonic_s": ANCHOR_MONOTONIC_S}
        )
        self.assertEqual(anchor, {"wall_time_s": ANCHOR_WALL_S,
                                  "monotonic_s": ANCHOR_MONOTONIC_S})
        with self.assertRaises(ValueError):
            measurement_collection.parse_clock_anchor(
                {"schema": "mapleleaf.clock-anchor-v1", "wall_time_s": 1.0}
            )
        with self.assertRaises(ValueError):
            measurement_collection.parse_clock_anchor(
                {"schema": "other", "wall_time_s": 1.0, "monotonic_s": 1.0}
            )
        plan = measurement_collection.parse_capture_plan(
            {"schema": "mapleleaf.capture-plan-v1", "queue_ids": ["q1"],
             "qdisc_sample_interval_s": 2.0}
        )
        self.assertEqual(plan, {"queue_ids": ["q1"], "qdisc_sample_interval_s": 2.0})
        for bad in ({"queue_ids": [], "qdisc_sample_interval_s": 2.0},
                    {"queue_ids": ["q1", "q1"], "qdisc_sample_interval_s": 2.0},
                    {"queue_ids": ["q1"], "qdisc_sample_interval_s": 0.0},
                    {"queue_ids": ["q1"], "qdisc_sample_interval_s": "2"}):
            with self.assertRaises(ValueError):
                measurement_collection.parse_capture_plan(
                    {"schema": "mapleleaf.capture-plan-v1", **bad}
                )


# ---------------------------------------------------------------------------
# Ready collection from the committed fixture
# ---------------------------------------------------------------------------


class ReadyCollectionTest(M5ETestCase):
    """A complete live-format run collects, validates and labels measured."""

    def test_committed_fixture_collects_ready(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"])
        self.assertEqual(report["status"], "ready")
        # The committed fixture is MARKED (capture/FIXTURE): its capture is
        # synthetic, never measured, and the marker is visible in the
        # readiness report.
        self.assertEqual(report["capture_kind"], "synthetic")
        self.assertEqual(report["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertEqual(report["reasons"], [])
        capture = report["capture"]
        self.assertEqual(capture["schema"], "mapleleaf.instrumentation-capture-v2")
        self.assertEqual(capture["capture_kind"], "synthetic")
        self.assertEqual(capture["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertEqual(capture["workload_id"], WORKLOAD["workload_id"])
        self.assertEqual(capture["seed"], SEED)
        validation = report["validation"]
        self.assertEqual(validation["metrics_label"], "synthetic")
        self.assertEqual(validation["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertNotIn("source_execution_mode", validation)
        diagnostics = validation["diagnostics"]
        self.assertEqual(
            diagnostics["queue_occupancy"]["queue_ids"], sorted(QUEUE_IDS)
        )
        self.assertEqual(
            diagnostics["queue_occupancy"]["occupancy_sample_counts"],
            {queue_id: 31 for queue_id in QUEUE_IDS},
        )
        self.assertEqual(
            diagnostics["probe_rtt"]["phase_sample_counts"],
            {"uncongested": 40, "congested": 40},
        )
        self.assertEqual(
            diagnostics["probe_rtt"]["probe_observation_count"], 121
        )
        self.assertAlmostEqual(
            diagnostics["packet_reordering"]["phase_out_of_order_pct"]["congested"],
            6.0,
            places=2,
        )

    def test_transitions_align_rule_events_to_probe_gaps(self):
        report = collect(FIXTURE_RUN_DIR)
        transitions = report["capture"]["transitions"]
        self.assertEqual([t["transition_id"] for t in transitions],
                         ["swap-001", "swap-002"])
        self.assertEqual(transitions[0]["rule_applied_monotonic_s"],
                         ANCHOR_MONOTONIC_S + 45.010)
        self.assertEqual(transitions[0]["last_delivery_before_monotonic_s"],
                         ANCHOR_MONOTONIC_S + 45.0)
        self.assertEqual(transitions[0]["first_delivery_after_monotonic_s"],
                         ANCHOR_MONOTONIC_S + 45.5)
        self.assertEqual(transitions[0]["packet_delivery_gap_ms"], 500.0)
        self.assertEqual(transitions[1]["rule_applied_monotonic_s"],
                         ANCHOR_MONOTONIC_S + 50.010)
        self.assertEqual(transitions[1]["packet_delivery_gap_ms"], 500.0)
        self.assertEqual(
            report["validation"]["diagnostics"]
            ["transition_packet_delivery_gap"]["packet_delivery_gap_ms"],
            {"swap-001": 500.0, "swap-002": 500.0},
        )

    def test_ready_capture_revalidates_as_synthetic_without_source(self):
        """The marked fixture's capture is synthetic: no source statement.

        A synthetic capture takes NO ``source_execution_mode`` statement
        (the synthetic and measured labels are strictly separated); the
        M5F test file covers the unmarked (measured) path.
        """
        report = collect(FIXTURE_RUN_DIR)
        summary = validate_capture(
            report["capture"],
            workload=read_workload(FIXTURE_RUN_DIR / "workload.json"),
            required_queue_ids=QUEUE_IDS,
            expected_transition_ids=("swap-001", "swap-002"),
        )
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["capture_kind"], "synthetic")
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertEqual(summary["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertNotIn("source_execution_mode", summary)
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                report["capture"],
                workload=read_workload(FIXTURE_RUN_DIR / "workload.json"),
                required_queue_ids=QUEUE_IDS,
                expected_transition_ids=("swap-001", "swap-002"),
                source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
            )
        self.assertIn("strictly separated", str(caught.exception))

    def test_route_rule_events_map_onto_the_capture_vocabulary(self):
        report = collect(FIXTURE_RUN_DIR)
        events = report["capture"]["route_rule_events"]
        by_type = {}
        for event in events:
            by_type.setdefault(event["event_type"], []).append(event)
        self.assertTrue(by_type["route-add"])
        self.assertTrue(all(
            e["monotonic_s"] <= ANCHOR_MONOTONIC_S for e in by_type["route-add"]))
        self.assertEqual(len(by_type["route-change"]), 2)
        self.assertTrue(all(
            e["monotonic_s"] > ANCHOR_MONOTONIC_S for e in by_type["route-change"]))
        self.assertEqual(len(by_type["table-miss"]), 1)
        self.assertEqual(len(by_type["route-remove"]), 4)
        self.assertIn("other", by_type)

    def test_committed_fixture_is_a_byte_identical_rebuild(self):
        fresh = build_live_run(self.tmp)
        self.assertEqual(snapshot_tree(fresh), snapshot_tree(FIXTURE_RUN_DIR))

    def test_committed_fixture_rebuild_does_not_depend_on_builtin_sum(self):
        """Regression: Python 3.12+ ``sum`` changed the fixture's last bit.

        The rebuild is repeated with built-in ``sum`` replaced by three
        distinct float-summation semantics:

        * ``plain`` -- left-to-right IEEE-754 binary64 addition (Python <= 3.11);
        * ``neumaier`` -- Neumaier compensated summation with one compensation
          term (the actual CPython 3.12+ built-in ``sum`` algorithm);
        * ``fsum`` -- Shewchuk's exact-rounded ``math.fsum`` (a stricter
          algorithm that is NOT the same as CPython 3.12+ ``sum`` and can
          differ from both plain and Neumaier).

        The rebuild must stay byte-identical to the committed fixture under all
        three replacements, proving ``build_live_run`` does not depend on the
        interpreter's built-in ``sum`` semantics.
        """
        import builtins
        from unittest import mock

        original_sum = builtins.sum

        def _floats_present(items, start):
            return isinstance(start, float) or any(
                isinstance(item, float) for item in items)

        def plain_sum(iterable, start=0):
            items = list(iterable)
            if not _floats_present(items, start):
                return original_sum(items, start)
            total = start
            for item in items:
                total = total + item
            return total

        def neumaier_sum(iterable, start=0):
            items = list(iterable)
            if not _floats_present(items, start):
                return original_sum(items, start)
            return neumaier_float_sum(items, start=float(start))

        def fsum_sum(iterable, start=0):
            items = list(iterable)
            if not _floats_present(items, start):
                return original_sum(items, start)
            return math.fsum([start, *items])

        expected = snapshot_tree(FIXTURE_RUN_DIR)
        for name, replacement in (
            ("plain", plain_sum),
            ("neumaier", neumaier_sum),
            ("fsum", fsum_sum),
        ):
            with self.subTest(sum_semantics=name):
                with mock.patch.object(builtins, "sum", replacement):
                    fresh = build_live_run(self.tmp / name)
                self.assertEqual(snapshot_tree(fresh), expected)

    def test_fixture_aggregate_loss_is_the_sequential_mean_of_flow_losses(self):
        """The committed congested aggregate is pinned to the plain sum.

        The four congested flow losses are a case where plain left-to-right
        addition differs in the last bit from both Neumaier (Python 3.12+
        built-in ``sum``) and exact-rounded ``math.fsum``, so this pins which
        value the fixture defines and that ``sequential_float_sum`` reproduces
        it.
        """
        summary = json.loads(
            (FIXTURE_RUN_DIR / "summary.json").read_text(encoding="utf-8"))
        congested = summary["phases"]["congested"]
        losses = [flow["loss_pct"] for flow in congested["flows"]]
        self.assertEqual(losses, [12.003641, 12.000443, 12.002601, 12.001638])
        plain_total = sequential_float_sum(losses)
        # Precondition (test-sensitivity guard, not an assertion about the
        # fix): verify that these four fixture losses actually separate plain
        # left-to-right summation from both Neumaier (Python 3.12+ built-in
        # sum) and math.fsum.  If they ever coincided, the assertions below
        # would no longer detect which summation algorithm the builder used.
        self.assertNotEqual(
            neumaier_float_sum(losses),
            plain_total,
            "Test-sensitivity precondition failed: congested fixture losses "
            "no longer distinguish Neumaier (Python 3.12+ sum) from plain "
            "left-to-right summation.",
        )
        self.assertNotEqual(
            math.fsum(losses),
            plain_total,
            "Test-sensitivity precondition failed: congested fixture losses "
            "no longer distinguish math.fsum from plain left-to-right "
            "summation.",
        )
        self.assertEqual(plain_total, 48.008323)
        self.assertEqual(congested["aggregate"]["loss_pct"], 12.00208075)
        self.assertEqual(congested["aggregate"]["loss_pct"],
                         plain_total / len(losses))
        for phase_id, phase in summary["phases"].items():
            with self.subTest(phase=phase_id):
                flows = phase["flows"]
                self.assertEqual(
                    phase["aggregate"]["loss_pct"],
                    sequential_float_sum(f["loss_pct"] for f in flows) / len(flows))
                self.assertEqual(
                    phase["aggregate"]["goodput_bps"],
                    sequential_float_sum(f["measured_goodput_bps"] for f in flows))

    def test_sequential_float_sum_is_left_to_right(self):
        self.assertEqual(sequential_float_sum([]), 0.0)
        # Precondition (test-sensitivity guard, not an assertion about the
        # fix): in IEEE-754 binary64, ulp(1e16) == 2.0, so [1e16, 1.0, -1e16]
        # yields 1.0 under both Neumaier and math.fsum but 0.0 under plain
        # left-to-right addition.  Checking the witness against both
        # compensated/exact algorithms confirms this input distinguishes
        # sequential_float_sum from them.
        cancellation_witness = [1e16, 1.0, -1e16]
        self.assertEqual(
            neumaier_float_sum(cancellation_witness),
            1.0,
            "Test-sensitivity precondition failed: Neumaier summation must "
            "return 1.0 on [1e16, 1.0, -1e16] so the 0.0 assertion below "
            "distinguishes plain left-to-right order from Python 3.12+ sum.",
        )
        self.assertEqual(
            math.fsum(cancellation_witness),
            1.0,
            "Test-sensitivity precondition failed: math.fsum must return 1.0 "
            "on [1e16, 1.0, -1e16] so the 0.0 assertion below distinguishes "
            "plain left-to-right order from exact-rounded summation.",
        )
        self.assertEqual(
            sequential_float_sum(cancellation_witness),
            0.0,
            "sequential_float_sum must accumulate strictly left-to-right "
            "(absorbing 1.0 into 1e16 before subtracting 1e16).",
        )
        self.assertEqual(sequential_float_sum([1e16, -1e16, 1.0]), 1.0)
        self.assertEqual(sequential_float_sum(iter([1, 2, 3])), 6.0)
        self.assertIsInstance(sequential_float_sum([1, 2]), float)

    def test_collector_never_writes_into_the_run_directory(self):
        before = snapshot_tree(FIXTURE_RUN_DIR)
        collect(FIXTURE_RUN_DIR)
        collect(FIXTURE_RUN_DIR, mode="offline-dry-run")
        self.assertEqual(snapshot_tree(FIXTURE_RUN_DIR), before)

    def test_reactive_zero_switch_trial_is_ready_with_no_transitions(self):
        run_dir = build_live_run(self.tmp / "reactive", run_id="m5e-zero-switch",
                                 policy_id=POLICY_REACTIVE, route_change_times=())
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        self.assertEqual(report["capture"]["transitions"], [])
        self.assertEqual(
            report["validation"]["diagnostics"]
            ["transition_packet_delivery_gap"],
            {"transition_ids": [], "packet_delivery_gap_ms": {}},
        )

    def test_conventional_zero_switch_trial_is_ready_with_no_transitions(self):
        run_dir = build_live_run(self.tmp / "conventional", run_id="m5e-static",
                                 policy_id=POLICY_CONVENTIONAL, route_change_times=())
        self.assertFalse((run_dir / "raw" / "decision_log.jsonl").exists())
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        self.assertEqual(report["capture"]["transitions"], [])


# ---------------------------------------------------------------------------
# Clock alignment: the scales are never mixed, no origin inferred
# ---------------------------------------------------------------------------


class ClockAlignmentTest(M5ETestCase):
    """Wall-epoch values in monotonic fields block; nothing is converted."""

    def test_missing_clock_anchor_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "clock_anchor.json").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("no shared wall/monotonic clock anchor",
                      reasons_text(report))
        self.assertIn("no time origin", reasons_text(report))

    def test_wall_epoch_value_in_the_anchor_monotonic_field_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(anchor):
            anchor["monotonic_s"] = ANCHOR_WALL_S

        _edit_json_file(run_dir / "capture" / "clock_anchor.json", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("unix-epoch wall-clock scale", reasons_text(report))
        self.assertIn("never mixed", reasons_text(report))

    def test_wall_epoch_qdisc_timestamps_block(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s2-s4-egress.log"
        shift = ANCHOR_WALL_S - ANCHOR_MONOTONIC_S
        text = re.sub(
            r"^# mono (\d+(?:\.\d+)?)$",
            lambda match: f"# mono {float(match.group(1)) + shift:.6f}",
            path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        path.write_text(text, encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("unix-epoch wall-clock scale", reasons_text(report))

    def test_wall_epoch_controller_events_block(self):
        run_dir = self.fixture_copy()
        shift = ANCHOR_WALL_S - ANCHOR_MONOTONIC_S

        def mutate(records):
            for record in records:
                record["monotonic_s"] += shift
            return records

        _edit_jsonl_file(run_dir / "raw" / "controller_events.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("unix-epoch wall-clock scale", reasons_text(report))

    def test_controller_event_clock_offset_disagreement_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(records):
            for record in records:
                record["timestamp_s"] += 1000.0
            return records

        _edit_jsonl_file(run_dir / "raw" / "controller_events.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("offset", reasons_text(report))
        self.assertIn("disagrees with the shared anchor offset",
                      reasons_text(report))
        self.assertIn("never mixed", reasons_text(report))

    def test_decision_record_clock_offset_disagreement_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(records):
            for record in records:
                record["timestamp_s"] += 500.0
            return records

        _edit_jsonl_file(run_dir / "raw" / "decision_log.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("clock:", text)
        self.assertIn("disagrees with the shared anchor offset", text)

    def test_probe_log_without_d_timestamps_blocks(self):
        run_dir = self.fixture_copy()
        path = run_dir / "raw" / "ping.log"
        stripped = re.sub(r"^\[\d+(?:\.\d+)?\]\s+", "", path.read_text(encoding="utf-8"),
                          flags=re.MULTILINE)
        path.write_text(stripped, encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("'ping -D' wall timestamps", reasons_text(report))
        self.assertIn("no time origin is inferred", reasons_text(report))


# ---------------------------------------------------------------------------
# Receiver denominators
# ---------------------------------------------------------------------------


class ReceiverDenominatorTest(M5ETestCase):
    """The reordering denominator is received packets."""

    @staticmethod
    def _edit_receiver(run_dir, phase_id, flow_id, mutate):
        _edit_json_file(
            run_dir / "raw" / f"iperf3_{phase_id}_{flow_id}.json", mutate
        )

    def test_zero_received_phase_denominator_blocks(self):
        run_dir = self.fixture_copy()
        for flow_id in ("f1", "f2", "f3", "f4"):
            self._edit_receiver(
                run_dir, "congested", flow_id,
                lambda document: document["end"]["sum_received"].update(packets=0),
            )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("0 received packets", text)
        self.assertIn("received-packet denominator", text)

    def test_out_of_order_above_received_blocks(self):
        run_dir = self.fixture_copy()
        self._edit_receiver(
            run_dir, "congested", "f2",
            lambda document: document["end"]["sum_received"].update(
                out_of_order=document["end"]["sum_received"]["packets"] + 5
            ),
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("exceeds received_packets", reasons_text(report))
        self.assertIn("0 <= out_of_order <= received", reasons_text(report))

    def test_receiver_report_without_out_of_order_count_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(document):
            del document["end"]["sum_received"]["out_of_order"]
            del document["end"]["sum"]["out_of_order"]
            del document["end"]["streams"][0]["udp"]["out_of_order"]

        self._edit_receiver(run_dir, "uncongested", "f3", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("out_of_order", reasons_text(report))
        self.assertIn("must be persisted", reasons_text(report))

    def test_missing_receiver_report_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "iperf3_congested_f4.json").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("iperf3_congested_f4.json", text)
        self.assertIn("no iperf3 receiver (server) report", text)

    def test_corrupt_receiver_report_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "iperf3_uncongested_f1.json").write_text(
            '{"end": {"sum_received": ', encoding="utf-8"
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("invalid: raw/iperf3_uncongested_f1.json", reasons_text(report))


# ---------------------------------------------------------------------------
# Queue evidence
# ---------------------------------------------------------------------------


class QueueEvidenceTest(M5ETestCase):
    """HTB rate, netem limit and backlog evidence per planned egress."""

    def test_missing_qdisc_snapshot_file_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "qdisc_s3-s4-egress.log").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("qdisc_s3-s4-egress.log", text)
        self.assertIn("no 'tc -s qdisc show' snapshots", text)

    def test_netem_limit_mismatch_between_snapshots_blocks(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s2-s4-egress.log"
        blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
        blocks[-1] = [re.sub(r"limit \d+", "limit 999", line) for line in blocks[-1]]
        path.write_text("\n".join("\n".join(b) for b in blocks) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("changes between snapshots", text)
        self.assertIn("not stable across the run", text)

    def test_backlog_above_the_netem_limit_blocks(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s2-s4-egress.log"
        blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
        blocks[-1] = [re.sub(r"backlog \d+b \d+p requeues",
                             "backlog 2048000b 2000p requeues", line)
                      for line in blocks[-1]]
        path.write_text("\n".join("\n".join(b) for b in blocks) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("exceeds the declared netem_limit_packets",
                      reasons_text(report))

    def test_incomplete_sample_span_blocks_phase_coverage(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s2-s4-egress.log"
        blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
        kept = [
            block for block in blocks
            if float(block[0].split()[-1]) >= ANCHOR_MONOTONIC_S + 12.0
        ]
        path.write_text("\n".join("\n".join(b) for b in kept) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("does not cover phase", reasons_text(report))

    def test_missing_capture_plan_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "capture_plan.json").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("capture_plan.json", text)
        self.assertIn("no capture plan", text)

    def test_backlog_packets_without_bytes_blocks(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s2-s4-egress.log"
        blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
        blocks[5] = [re.sub(r"backlog 2048b 2p", "backlog 0b 2p", line)
                     for line in blocks[5]]
        path.write_text("\n".join("\n".join(b) for b in blocks) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("queued packets always occupy bytes", text)

    def test_unchronological_qdisc_timestamps_block(self):
        run_dir = self.fixture_copy()
        path = run_dir / "capture" / "qdisc_s3-s4-egress.log"
        blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
        blocks[3], blocks[4] = blocks[4], blocks[3]
        path.write_text("\n".join("\n".join(b) for b in blocks) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("not strictly chronological", reasons_text(report))


# ---------------------------------------------------------------------------
# Transitions and rule-event alignment
# ---------------------------------------------------------------------------


class TransitionEvidenceTest(M5ETestCase):
    """Rule applications must align with decisions and probe gaps."""

    def test_decision_without_matching_rule_installation_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(records):
            return [
                record for record in records
                if not (record["event_type"] == "flow_mod_install"
                        and "route" in record["detail"])
            ]

        _edit_jsonl_file(run_dir / "raw" / "controller_events.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("no matching route rule application", text)
        self.assertIn("swap-001", text)

    def test_extra_mid_trial_install_without_decision_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(records):
            records.append({
                "timestamp_s": ANCHOR_WALL_S + 47.0,
                "monotonic_s": ANCHOR_MONOTONIC_S + 47.0,
                "event_type": "flow_mod_install",
                "dpid": 2,
                "switch_id": "s2",
                "detail": {"route": list(ALTERNATE_ROUTE), "kind": "l2_unicast"},
            })
            return sorted(records, key=lambda record: record["monotonic_s"])

        _edit_jsonl_file(run_dir / "raw" / "controller_events.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("no matching switch-route decision", reasons_text(report))

    def test_equal_rule_event_timestamps_block(self):
        run_dir = self.fixture_copy()

        def mutate(records):
            for record in records:
                if record["event_type"] == "flow_mod_install" and "route" in record["detail"]:
                    record["monotonic_s"] = ANCHOR_MONOTONIC_S + 45.005
                    break
            return records

        _edit_jsonl_file(run_dir / "raw" / "controller_events.jsonl", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("not strictly increasing", reasons_text(report))

    def test_dynamic_policy_without_decision_log_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "decision_log.jsonl").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("decision_log.jsonl", text)
        self.assertIn("must persist its decision log", text)


# ---------------------------------------------------------------------------
# Incomplete, inconsistent and failed executions; historical runs
# ---------------------------------------------------------------------------


class BlockedEvidenceTest(M5ETestCase):
    """Missing or inconsistent evidence blocks with explicit reasons."""

    def test_failed_execution_without_summary_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "summary.json").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("failed or incomplete execution", text)
        self.assertIn("summary.json", text)

    def test_stated_mode_contradicting_the_summary_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(document):
            document["execution_mode"] = "offline-dry-run"

        _edit_json_file(run_dir / "summary.json", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("contradicts the stated source execution mode",
                      reasons_text(report))

    def test_workload_identity_mismatch_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(document):
            document["seed"] = SEED + 1

        _edit_json_file(run_dir / "summary.json", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("does not match workload.json", reasons_text(report))

    def test_configured_policy_mismatch_blocks(self):
        run_dir = self.fixture_copy()

        def mutate(document):
            document["policy_execution"]["configured_policy"] = POLICY_CONVENTIONAL

        _edit_json_file(run_dir / "summary.json", mutate)
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("configured_policy", reasons_text(report))

    def test_missing_probe_log_blocks(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "ping.log").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("no 'ping -D' probe log", reasons_text(report))

    def test_missing_controller_events_block(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "controller_events.jsonl").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("no controller rule event log", reasons_text(report))

    def test_missing_link_counters_block(self):
        run_dir = self.fixture_copy()
        (run_dir / "raw" / "link_counters.jsonl").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("link_counters.jsonl", text)
        self.assertIn("LinkCounterSample", text)

    def test_empty_phase_probe_window_blocks(self):
        run_dir = self.fixture_copy()
        path = run_dir / "raw" / "ping.log"
        lines = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.startswith("[") or not (
                ANCHOR_WALL_S + 40.0
                <= float(line.split("]")[0].lstrip("["))
                < ANCHOR_WALL_S + 60.0
            )
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("no 'ping -D' probe reply falls inside phase", text)
        self.assertIn("congested", text)

    def test_historical_reactive_run_is_blocked_listing_missing_evidence(self):
        run_dir = fixtures.build_run_dir(
            self.tmp, policy_id=POLICY_REACTIVE, run_id="m3.2-run-006",
            route_change_times=(45.0, 50.0, 55.0),
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("clock_anchor.json", text)
        self.assertIn("no shared wall/monotonic clock anchor", text)
        self.assertIn("capture_plan.json", text)
        self.assertIn("iperf3_congested_f1.json", text)
        self.assertIn("contradicts the stated source execution mode", text)
        self.assertIsNone(report["capture"])
        self.assertIsNone(report["validation"])

    def test_historical_conventional_run_is_blocked(self):
        run_dir = fixtures.build_run_dir(
            self.tmp, policy_id=POLICY_CONVENTIONAL, run_id="m2b-run-001",
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("no shared wall/monotonic clock anchor", text)
        self.assertIn("no capture plan", text)
        self.assertIn("iperf3_uncongested_f1.json", text)

    def test_historical_live_labelled_run_still_blocks_on_missing_capture(self):
        run_dir = fixtures.build_run_dir(
            self.tmp, policy_id=POLICY_REACTIVE, run_id="m3.2-run-006",
            route_change_times=(45.0,), execution_mode="live-mininet",
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("no shared wall/monotonic clock anchor", text)
        self.assertIn("no capture plan", text)
        self.assertNotIn("contradicts the stated source execution mode", text)

    def test_offline_dry_run_source_refuses_the_measured_label(self):
        # The label refusal belongs to UNMARKED runs; the marked fixture
        # is synthetic and covered by the M5F tests.
        run_dir = self.unmarked_fixture_copy()
        report = collect(run_dir, mode="offline-dry-run")
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("label:", text)
        self.assertIn("is refused for source execution mode", text)
        self.assertIn("live-mininet", text)
        self.assertIn("contradicts the stated source execution mode", text)


# ---------------------------------------------------------------------------
# Label separation at the validator
# ---------------------------------------------------------------------------


class LabelSeparationTest(M5ETestCase):
    """``synthetic`` stays the fixture kind; ``measured`` needs a live source."""

    def _measured_document(self):
        # The committed fixture is MARKED (synthetic); ``measured`` is
        # reserved for an UNMARKED live-mininet run directory, so the
        # measured document is collected from a marker-removed copy.
        run_dir = self.unmarked_fixture_copy()
        report = collect(run_dir)
        self.assertTrue(report["ready"])
        self.assertEqual(report["capture_kind"], "measured")
        self.assertIsNone(report["fixture_marker"])
        self.assertNotIn("fixture_marker", report["capture"])
        return report["capture"]

    def test_measured_kind_requires_a_live_mininet_source_statement(self):
        document = self._measured_document()
        workload = read_workload(FIXTURE_RUN_DIR / "workload.json")
        summary = validate_capture(
            document, workload=workload, required_queue_ids=QUEUE_IDS,
            expected_transition_ids=("swap-001", "swap-002"),
            source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
        )
        self.assertEqual(summary["capture_kind"], "measured")
        self.assertEqual(summary["metrics_label"], "measured")

        for mode in (None, "offline-dry-run"):
            with self.assertRaises(ValueError) as caught:
                validate_capture(
                    document, workload=workload, required_queue_ids=QUEUE_IDS,
                    expected_transition_ids=("swap-001", "swap-002"),
                    source_execution_mode=mode,
                )
            message = str(caught.exception)
            self.assertIn("live-mininet", message)
            self.assertIn("synthetic", message)

    def test_synthetic_fixture_kind_takes_no_source_statement(self):
        document = _synthetic_capture()
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                document, workload=generate_workload(7),
                required_queue_ids=("s2-s4-egress", "s3-s4-egress"),
                expected_transition_ids=("swap-001", "swap-002"),
                source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
            )
        self.assertIn("strictly separated", str(caught.exception))
        # Without a statement the synthetic behaviour is unchanged.
        summary = validate_capture(
            document, workload=generate_workload(7),
            required_queue_ids=("s2-s4-egress", "s3-s4-egress"),
            expected_transition_ids=("swap-001", "swap-002"),
        )
        self.assertEqual(summary["capture_kind"], "synthetic")
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertNotIn("source_execution_mode", summary)

    def test_model_quantities_are_never_accepted_as_measured(self):
        document = self._measured_document()
        workload = read_workload(FIXTURE_RUN_DIR / "workload.json")
        # Nested model quantities get the explicit model-quantity rejection.
        for mutation in (
            lambda doc: doc["reordering_by_phase"]["congested"]["flows"]["f1"].update(
                {"reorder_exposed_pct": 6.0}),
            lambda doc: doc["queue_capture"]["queues"][0].update(
                {"queue_model_delay_ms": 1.5}),
        ):
            mutated = copy.deepcopy(document)
            mutation(mutated)
            with self.assertRaises(ValueError) as caught:
                validate_capture(
                    mutated, workload=workload, required_queue_ids=QUEUE_IDS,
                    expected_transition_ids=("swap-001", "swap-002"),
                    source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
                )
            message = str(caught.exception)
            self.assertIn("model quantity", message)
            self.assertIn("never be accepted as measured", message)
        # A model quantity at the top level is an unexpected key: the
        # closed key set also never accepts it as measured.
        mutated = copy.deepcopy(document)
        mutated["predictions"] = []
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                mutated, workload=workload, required_queue_ids=QUEUE_IDS,
                expected_transition_ids=("swap-001", "swap-002"),
                source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
            )
        self.assertIn("unexpected key", str(caught.exception))
        self.assertIn("predictions", str(caught.exception))


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------


class CollectCliTest(M5ETestCase):
    """``scripts/collect_m5e_capture.py``: exit codes, fresh output, read-only."""

    def _run_cli(self, run_dir, output, mode="live-mininet"):
        command = [
            sys.executable, "-B",
            str(REPO / "scripts" / "collect_m5e_capture.py"),
            "--run-dir", str(run_dir),
            "--output", str(output),
            "--source-execution-mode", mode,
        ]
        return subprocess.run(command, cwd=REPO, capture_output=True,
                               text=True, check=False)

    def test_ready_run_exits_0_and_writes_capture_and_readiness(self):
        output = self.tmp / "out"
        result = self._run_cli(FIXTURE_RUN_DIR, output)
        self.assertEqual(result.returncode, 0, result.stderr)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertTrue(readiness["ready"])
        self.assertEqual(readiness["status"], "ready")
        self.assertEqual(readiness["capture_document"], "capture.json")
        self.assertIsNone(readiness["capture"])
        # The marked fixture collects as SYNTHETIC and the CLI readiness
        # report exposes the marker.
        self.assertEqual(readiness["capture_kind"], "synthetic")
        self.assertEqual(readiness["fixture_marker"], FIXTURE_MARKER_REL)
        capture = json.loads((output / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual(capture["capture_kind"], "synthetic")
        self.assertEqual(capture["fixture_marker"], FIXTURE_MARKER_REL)
        summary = validate_capture(
            capture,
            workload=read_workload(FIXTURE_RUN_DIR / "workload.json"),
            required_queue_ids=QUEUE_IDS,
            expected_transition_ids=("swap-001", "swap-002"),
        )
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertEqual(summary["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertNotIn("source_execution_mode", summary)

    def test_blocked_run_exits_2_with_reasons_and_no_capture(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "clock_anchor.json").unlink()
        output = self.tmp / "out"
        result = self._run_cli(run_dir, output)
        self.assertEqual(result.returncode, 2)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertFalse(readiness["ready"])
        self.assertEqual(readiness["status"], "blocked")
        self.assertIsNone(readiness["capture_document"])
        self.assertTrue(any("clock_anchor" in reason for reason in readiness["reasons"]))
        self.assertFalse((output / "capture.json").exists())

    def test_existing_output_path_is_rejected(self):
        output = self.tmp / "existing"
        output.mkdir()
        (output / "keep.txt").write_text("keep", encoding="utf-8")
        result = self._run_cli(FIXTURE_RUN_DIR, output)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already exists", result.stderr)
        self.assertTrue((output / "keep.txt").exists())
        self.assertEqual(list(output.iterdir()), [output / "keep.txt"])

    def test_output_inside_the_run_directory_is_rejected(self):
        result = self._run_cli(
            FIXTURE_RUN_DIR, FIXTURE_RUN_DIR / "capture" / "escape"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("read-only", result.stderr)
        self.assertFalse((FIXTURE_RUN_DIR / "capture" / "escape").exists())

    def test_missing_run_directory_and_unknown_mode_exit_2(self):
        result = self._run_cli(self.tmp / "nope", self.tmp / "out")
        self.assertEqual(result.returncode, 2)
        self.assertIn("error:", result.stderr)
        result = self._run_cli(FIXTURE_RUN_DIR, self.tmp / "out", mode="bogus-mode")
        self.assertEqual(result.returncode, 2)

    def test_cli_never_writes_into_the_run_directory(self):
        before = snapshot_tree(FIXTURE_RUN_DIR)
        self._run_cli(FIXTURE_RUN_DIR, self.tmp / "out-a")
        blocked = self.fixture_copy()
        (blocked / "capture" / "clock_anchor.json").unlink()
        self._run_cli(blocked, self.tmp / "out-b")
        self._run_cli(blocked, self.tmp / "out-c", mode="offline-dry-run")
        self.assertEqual(snapshot_tree(FIXTURE_RUN_DIR), before)

    def test_offline_source_mode_exits_2_with_label_reason(self):
        # The label refusal belongs to an UNMARKED run collected with a
        # non-live source mode (the marked fixture is synthetic and never
        # hits the measured-label refusal).
        run_dir = self.unmarked_fixture_copy()
        output = self.tmp / "out"
        result = self._run_cli(run_dir, output, mode="offline-dry-run")
        self.assertEqual(result.returncode, 2)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertFalse(readiness["ready"])
        self.assertTrue(any(reason.startswith("label:")
                           for reason in readiness["reasons"]))

    def test_marked_fixture_cli_report_exposes_synthetic_provenance(self):
        output = self.tmp / "out"
        result = self._run_cli(FIXTURE_RUN_DIR, output)
        self.assertEqual(result.returncode, 0, result.stderr)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertEqual(readiness["capture_kind"], "synthetic")
        self.assertEqual(readiness["fixture_marker"], FIXTURE_MARKER_REL)
        # The printed readiness JSON exposes the synthetic provenance too.
        printed = json.loads(result.stdout)
        self.assertEqual(printed["capture_kind"], "synthetic")
        self.assertEqual(printed["fixture_marker"], FIXTURE_MARKER_REL)


if __name__ == "__main__":
    unittest.main()
