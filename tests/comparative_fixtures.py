"""Synthetic run-directory fixtures for the M3.3 comparative figure tests.

Everything produced by this module is SYNTHETIC test data and must never be
presented as a measured result.  By default every summary carries
``execution_mode: "offline-dry-run"`` so any figure rendered from these
fixtures is labelled synthetic (``visualization.style.CAVEAT_TEXT``).

The fixtures mirror the real M3.3 input layout
(``docs/m3.3-figure-contract.md`` section 4): one run directory per trial
with ``summary.json`` (``mapleleaf.summary-v1`` plus the ``policy_execution``
block the runner writes), ``workload.json`` (``mapleleaf.workload-v1``,
built by ``mapleleaf.workload.generate_workload``), the optional
``manifest.json``, and the raw telemetry files:

* ``raw/ping.log``            ``ping -D`` output; every line starts with ``[<epoch seconds>]``
* ``raw/link_counters.jsonl``  one :class:`~mapleleaf.emulation_contracts.LinkCounterSample` per line
* ``raw/controller_events.jsonl``  one :class:`~mapleleaf.emulation_contracts.ControllerEvent` per line
* ``raw/decision_log.jsonl``  reactive trials only; one validated
  ``mapleleaf.decision-log-v1`` record per line

Determinism: a fixed epoch base stands in for the wall clock, offered rates
come from the seed-controlled workload generator, and nothing random is
used, so building the same run twice yields byte-identical files.  Files
are only ever written under the caller-supplied ``root``.

This module is standard library only, like the rest of ``mapleleaf``.
"""

from __future__ import annotations

import json
from pathlib import Path

from mapleleaf import metrics as ml_metrics
from mapleleaf import workload as ml_workload
from mapleleaf.decision_log import validate_decision_record
from mapleleaf.emulation_contracts import ControllerEvent, LinkCounterSample

__all__ = [
    "ALTERNATE_ROUTE",
    "BOTTLENECK_CAPACITY_BPS",
    "BOTTLENECK_LINK_ID",
    "EXPECTED_ROUTE",
    "HIGH_THRESHOLD",
    "LOW_THRESHOLD",
    "POLICY_CONVENTIONAL",
    "POLICY_REACTIVE",
    "POLL_INTERVAL_S",
    "PROBE_INTERVAL_S",
    "RUN_START_EPOCH_S",
    "TEARDOWN_ERROR_ELAPSED_S",
    "TOPOLOGY_ID",
    "TRIAL_DURATION_S",
    "build_run_dir",
    "build_standard_inputs",
    "congested_bottleneck_utilization",
]

POLICY_CONVENTIONAL = "conventional-shortest-path"
POLICY_REACTIVE = "reactive-congestion-v1"

TOPOLOGY_ID = "diamond-v1"
BOTTLENECK_LINK_ID = "s2-s4"
BOTTLENECK_CAPACITY_BPS = 10_000_000
ALT_LINK_ID = "s1-s3"
ALT_LINK_CAPACITY_BPS = 100_000_000

#: Deterministic synthetic routes (the diamond's two h1->h2 paths).
EXPECTED_ROUTE = ("h1", "s1", "s2", "s4", "h2")
ALTERNATE_ROUTE = ("h1", "s1", "s3", "s4", "h2")

#: Reactive policy thresholds (contract section 6.1: 0.8 / 0.5).
HIGH_THRESHOLD = 0.8
LOW_THRESHOLD = 0.5

#: Fixed synthetic epoch for "trial start" (not a wall-clock read).
RUN_START_EPOCH_S = 1_800_000_000.0

#: Workload timeline (``mapleleaf.workload`` defaults), seconds since start.
TRIAL_DURATION_S = float(ml_workload.TRIAL_DURATION_S)

POLL_INTERVAL_S = 1.0
PROBE_INTERVAL_S = 0.5
_PING_SAMPLES = 120

#: Teardown-related telemetry exception timing (after the workload ends).
_TEARDOWN_DISCONNECT_S = 60.2
TEARDOWN_ERROR_ELAPSED_S = 60.5

#: Controller counts written into the synthetic summaries.
_INITIAL_RULES_INSTALLED = 14
_SWITCH_DPIDS = (1, 2, 3, 4)

#: One interface row per (link endpoints, interface name, capacity).
_INTERFACES = (
    (("h1", "s1"), "s1-eth1", 100_000_000),
    (("h2", "s4"), "s4-eth1", 100_000_000),
    (("s1", "s2"), "s1-eth2", 100_000_000),
    (("s1", "s2"), "s2-eth1", 100_000_000),
    (("s1", "s3"), "s1-eth3", 100_000_000),
    (("s1", "s3"), "s3-eth1", 100_000_000),
    (("s2", "s4"), "s2-eth2", BOTTLENECK_CAPACITY_BPS),
    (("s2", "s4"), "s4-eth2", BOTTLENECK_CAPACITY_BPS),
    (("s3", "s4"), "s3-eth2", 100_000_000),
    (("s3", "s4"), "s4-eth3", 100_000_000),
)


# ---------------------------------------------------------------------------
# Synthetic load model (deterministic, piecewise-constant)
# ---------------------------------------------------------------------------


def congested_bottleneck_utilization(policy_id: str) -> float:
    """Synthetic congested-phase bottleneck utilization for ``policy_id``."""
    return 0.62 if policy_id == POLICY_REACTIVE else 0.96


def _utilization(elapsed_s: float, policy_id: str) -> float:
    """Piecewise-constant synthetic offered load on every emulated link."""
    if elapsed_s < 10.0:
        return 0.05
    if elapsed_s < 30.0:
        return 0.42
    if elapsed_s < 40.0:
        return 0.10
    return congested_bottleneck_utilization(policy_id)


def _tx_bytes(elapsed_s: float, capacity_bps: int, policy_id: str) -> int:
    """Cumulative tx bytes: the exact running integral of :func:`_utilization`."""
    seconds = 0.05 * min(elapsed_s, 10.0)
    if elapsed_s > 10.0:
        seconds += 0.42 * (min(elapsed_s, 30.0) - 10.0)
    if elapsed_s > 30.0:
        seconds += 0.10 * (min(elapsed_s, 40.0) - 30.0)
    if elapsed_s > 40.0:
        seconds += congested_bottleneck_utilization(policy_id) * (
            min(elapsed_s, TRIAL_DURATION_S) - 40.0
        )
    return int(round(capacity_bps / 8.0 * seconds))


# ---------------------------------------------------------------------------
# Raw file builders
# ---------------------------------------------------------------------------


def _ping_lines() -> list[str]:
    """``ping -D`` reply lines; the FIRST line is an ``[epoch]`` line."""
    lines = []
    for seq in range(1, _PING_SAMPLES + 1):
        stamp = RUN_START_EPOCH_S + PROBE_INTERVAL_S * (seq - 1)
        rtt_ms = 1.0 + 0.05 * ((seq - 1) % 5)
        lines.append(
            f"[{stamp:.6f}] 64 bytes from 10.10.0.2: "
            f"icmp_seq={seq} ttl=64 time={rtt_ms:.3f} ms"
        )
    return lines


def _first_ping_epoch_s() -> float:
    """The epoch of the first ``[epoch]`` line (the trial-start estimate)."""
    return RUN_START_EPOCH_S


def _link_counter_lines(policy_id: str) -> list[str]:
    """One JSONL line per interface snapshot, polled every second to 60 s."""
    lines = []
    for poll in range(int(TRIAL_DURATION_S) + 1):
        elapsed_s = float(poll)
        for endpoints, interface_name, capacity_bps in _INTERFACES:
            tx_bytes = _tx_bytes(elapsed_s, capacity_bps, policy_id)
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


def _decision_record(
    *,
    action: str,
    route: tuple[str, ...],
    previous_route: tuple[str, ...],
    elapsed_s: float,
    trigger_link_id: str | None,
    trigger_utilization: float | None,
    reason: str,
) -> dict:
    """One validated ``mapleleaf.decision-log-v1`` record."""
    record = {
        "schema": "mapleleaf.decision-log-v1",
        "policy_id": POLICY_REACTIVE,
        "timestamp_s": RUN_START_EPOCH_S + elapsed_s,
        "monotonic_s": elapsed_s,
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


def _switch_record(previous: tuple[str, ...], route: tuple[str, ...], elapsed_s: float) -> dict:
    if route == ALTERNATE_ROUTE:
        return _decision_record(
            action="switch-route",
            route=route,
            previous_route=previous,
            elapsed_s=elapsed_s,
            trigger_link_id=BOTTLENECK_LINK_ID,
            trigger_utilization=0.86,
            reason="utilization above high threshold",
        )
    return _decision_record(
        action="switch-route",
        route=route,
        previous_route=previous,
        elapsed_s=elapsed_s,
        trigger_link_id=ALT_LINK_ID,
        trigger_utilization=0.31,
        reason="alternate route below low threshold; minimum dwell elapsed",
    )


def _active_route(route_change_times: list[float], elapsed_s: float) -> tuple[str, ...]:
    """Replay the route changes to get the active route at ``elapsed_s``."""
    route = EXPECTED_ROUTE
    for change_s in route_change_times:
        if change_s <= elapsed_s:
            route = ALTERNATE_ROUTE if route == EXPECTED_ROUTE else EXPECTED_ROUTE
    return route


def _decision_records(route_change_times: tuple[float, ...]) -> list[dict]:
    """Time-ordered decision records: keep-route polls plus each switch."""
    change_times = sorted(float(t) for t in route_change_times)
    keep_times = [10.5 + 2.0 * index for index in range(25)]  # 10.5 .. 58.5 s
    entries = [(t, "switch") for t in change_times] + [(t, "keep") for t in keep_times]
    entries.sort(key=lambda entry: entry[0])
    records: list[dict] = []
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
            records.append(_switch_record(current, target, elapsed_s))
            current = target
    return records


def _controller_event_lines(
    policy_id: str,
    route_change_times: tuple[float, ...],
    teardown_error: bool,
    mid_trial_error_at: float | None,
) -> list[str]:
    """JSONL lines: connects, initial installs, route swaps, teardown, errors."""
    events: list[ControllerEvent] = []

    def add(event_type: str, dpid: int, switch_id: str | None, elapsed_s: float, detail: dict) -> None:
        events.append(
            ControllerEvent(
                timestamp_s=RUN_START_EPOCH_S + elapsed_s,
                monotonic_s=elapsed_s,
                event_type=event_type,
                dpid=dpid,
                switch_id=switch_id,
                detail=dict(detail),
            )
        )

    for dpid in _SWITCH_DPIDS:
        add("switch_connected", dpid, None, 0.5 + 0.1 * dpid, {"dpid": dpid})
    add("controller_ready", 0, None, 1.0, {"ready": True})
    for index in range(_INITIAL_RULES_INSTALLED):
        dpid = 1 + (index % 4)
        # Initial installs deliberately carry NO "route" key (contract 5).
        add("flow_mod_install", dpid, f"s{dpid}", 1.5 + 0.05 * index,
            {"priority": 100, "table_id": 0})

    current = EXPECTED_ROUTE
    for change_s in sorted(float(t) for t in route_change_times):
        target = ALTERNATE_ROUTE if current == EXPECTED_ROUTE else EXPECTED_ROUTE
        add("flow_mod_remove", 2, "s2", change_s,
            {"route": list(current), "kind": "l2_unicast"})
        add("flow_mod_install", 2, "s2", change_s,
            {"route": list(target), "kind": "l2_unicast"})
        current = target

    if mid_trial_error_at is not None:
        # Any reactive_loop_error that is not a teardown "missing telemetry"
        # error is a mid-trial data-quality problem (contract 4.2).
        add("reactive_loop_error", 0, None, float(mid_trial_error_at),
            {"error": "controller poll loop failed: ValueError('negative counter delta')"})

    for dpid in _SWITCH_DPIDS:
        add("switch_disconnected", dpid, f"s{dpid}", _TEARDOWN_DISCONNECT_S, {})
    if teardown_error:
        add("reactive_loop_error", 0, None, TEARDOWN_ERROR_ELAPSED_S,
            {"error": "missing telemetry: no counter sample for interface "
                      "'s4-eth2' (teardown removed the switch interfaces)"})

    return [json.dumps(event.to_dict(), sort_keys=True) for event in events]


# ---------------------------------------------------------------------------
# Summary builder
# ---------------------------------------------------------------------------


def _probe_rtt_block(rtt_avg_ms: float, rtt_p95_ms: float) -> dict:
    return {
        "transmitted": 40,
        "received": 40,
        "loss_pct": 0.0,
        "rtt_min_ms": round(rtt_avg_ms - 0.1, 3),
        "rtt_avg_ms": rtt_avg_ms,
        "rtt_max_ms": round(rtt_p95_ms + 0.4, 3),
        "rtt_p95_ms": rtt_p95_ms,
    }


def _link_stats(capacity_bps: int, utilization: float, throughput_bps: int) -> dict:
    tx_bytes = int(round(throughput_bps / 8.0 * 20.0))
    return {
        "capacity_bps": capacity_bps,
        "throughput_bps": throughput_bps,
        "utilization_ratio": utilization,
        "tx_bytes": tx_bytes,
        "rx_bytes": tx_bytes,
        "tx_dropped": 0,
        "rx_dropped": 0,
        "peak_utilization_ratio": round(utilization + 0.02, 3),
    }


def _phase_measurements(policy_id: str, trial_index: int, phase_id: str, offered_total: int):
    """Deterministic per-phase synthetic measurement parameters."""
    if phase_id == "uncongested":
        goodput_total = int(round(offered_total * (0.98 - 0.005 * (trial_index - 1))))
        loss_pct = 0.4 + 0.1 * (trial_index - 1)
        rtt_avg = 1.10 + 0.05 * (trial_index - 1)
        rtt_p95 = 1.25 + 0.05 * (trial_index - 1)
        jitter = 0.2 + 0.01 * (trial_index - 1)
        bottleneck_util = 0.42
        alt = (0.03, 3_000_000)
    elif policy_id == POLICY_REACTIVE:
        goodput_total = 9_800_000 + 40_000 * (trial_index - 1)
        loss_pct = 12.0 + 1.0 * (trial_index - 1)
        rtt_avg = 2.4 + 0.1 * (trial_index - 1)
        rtt_p95 = 3.6 + 0.1 * (trial_index - 1)
        jitter = 0.4 + 0.05 * (trial_index - 1)
        bottleneck_util = congested_bottleneck_utilization(policy_id)
        alt = (0.036, 3_600_000)
    else:
        goodput_total = 9_600_000 + 50_000 * (trial_index - 1)
        loss_pct = 26.0 + 1.0 * (trial_index - 1)
        rtt_avg = 4.2 + 0.1 * (trial_index - 1)
        rtt_p95 = 6.4 + 0.1 * (trial_index - 1)
        jitter = 0.8 + 0.05 * (trial_index - 1)
        bottleneck_util = congested_bottleneck_utilization(policy_id)
        alt = (0.0, 0)
    return goodput_total, loss_pct, rtt_avg, rtt_p95, jitter, bottleneck_util, alt


def _phases_block(policy_id: str, trial_index: int, workload: dict) -> dict:
    """The ``phases`` mapping of a summary, in workload order."""
    phases: dict = {}
    for workload_phase in workload["phases"]:
        phase_id = workload_phase["phase_id"]
        offered_total = workload_phase["total_offered_rate_bps"]
        (goodput_total, loss_pct, rtt_avg, rtt_p95, jitter,
         bottleneck_util, alt) = _phase_measurements(
            policy_id, trial_index, phase_id, offered_total
        )
        flows = []
        for flow in workload_phase["flows"]:
            share = flow["offered_rate_bps"] / offered_total
            flows.append(
                {
                    "flow_id": flow["flow_id"],
                    "offered_rate_bps": flow["offered_rate_bps"],
                    "measured_goodput_bps": int(round(goodput_total * share)),
                    "loss_pct": loss_pct,
                    "jitter_ms": jitter,
                }
            )
        phases[phase_id] = {
            "flows": flows,
            "aggregate": {
                "offered_rate_bps": offered_total,
                "goodput_bps": goodput_total,
                "loss_pct": loss_pct,
            },
            "probe_rtt": _probe_rtt_block(rtt_avg, rtt_p95),
            "links": {
                BOTTLENECK_LINK_ID: _link_stats(
                    BOTTLENECK_CAPACITY_BPS,
                    bottleneck_util,
                    int(round(BOTTLENECK_CAPACITY_BPS * bottleneck_util)),
                ),
                ALT_LINK_ID: _link_stats(
                    ALT_LINK_CAPACITY_BPS, alt[0], alt[1]
                ),
            },
        }
    return phases


# ---------------------------------------------------------------------------
# Public fixture builders
# ---------------------------------------------------------------------------


def build_run_dir(
    root,
    *,
    policy_id: str,
    run_id: str,
    trial_index: int = 1,
    seed: int = 42,
    route_change_times: tuple[float, ...] = (),
    teardown_error: bool | None = None,
    mid_trial_error_at: float | None = None,
    execution_mode: str = "offline-dry-run",
    git_commit: str | None = None,
) -> Path:
    """Write one complete synthetic run directory under ``<root>/<run_id>``.

    Args:
        root: caller-supplied parent directory (a temporary directory in
            the tests); nothing is ever written outside ``<root>/<run_id>``.
        policy_id: ``conventional-shortest-path`` or ``reactive-congestion-v1``.
        run_id: the run id used for the directory name and the summary.
        trial_index: 1-based trial index; varies the synthetic measurements.
        seed: workload seed (drives ``generate_workload`` and the summary).
        route_change_times: elapsed seconds (since trial start) at which the
            reactive policy switches routes.  Conventional trials must pass
            the empty tuple.
        teardown_error: whether a teardown ``reactive_loop_error`` (a
            ``missing telemetry`` event after the workload ends) is written.
            ``None`` (the default) means *true for reactive trials only*.
        mid_trial_error_at: elapsed seconds for one additional
            ``reactive_loop_error`` whose message does **not** start with
            ``missing telemetry`` (a mid-trial data-quality error), or None.
        execution_mode: written into the summary; the default
            ``offline-dry-run`` marks every derived figure as synthetic.
        git_commit: when given, a minimal ``manifest.json`` carrying this
            commit is written (provenance for ``TrialArtifacts.git_commit``).

    Returns the run directory path.  All files are deterministic: building
    the same run twice yields byte-identical artifacts.
    """
    if policy_id not in (POLICY_CONVENTIONAL, POLICY_REACTIVE):
        raise ValueError(f"unknown policy_id {policy_id!r}")
    change_times = tuple(sorted(float(t) for t in route_change_times))
    if any(t < 0.0 for t in change_times):
        raise ValueError("route_change_times must be non-negative elapsed seconds")
    if policy_id == POLICY_CONVENTIONAL:
        if change_times:
            raise ValueError("a conventional trial makes no route changes")
        if mid_trial_error_at is not None:
            raise ValueError("a reactive_loop_error can only occur in reactive trials")
        teardown = bool(teardown_error)
        if teardown:
            raise ValueError("a conventional trial has no reactive poll loop")
    else:
        teardown = policy_id == POLICY_REACTIVE if teardown_error is None else bool(teardown_error)

    run_dir = Path(root) / run_id
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    workload = ml_workload.generate_workload(seed)
    ml_workload.write_workload(run_dir / "workload.json", workload)

    (raw_dir / "ping.log").write_text("\n".join(_ping_lines()) + "\n", encoding="utf-8")
    (raw_dir / "link_counters.jsonl").write_text(
        "\n".join(_link_counter_lines(policy_id)) + "\n", encoding="utf-8"
    )
    (raw_dir / "controller_events.jsonl").write_text(
        "\n".join(_controller_event_lines(policy_id, change_times, teardown, mid_trial_error_at))
        + "\n",
        encoding="utf-8",
    )

    decision_count = 0
    if policy_id == POLICY_REACTIVE:
        records = _decision_records(change_times)
        (raw_dir / "decision_log.jsonl").write_text(
            "\n".join(json.dumps(record, sort_keys=True) for record in records) + "\n",
            encoding="utf-8",
        )
        decision_count = len(records)

    mid_rule_changes = 0 if policy_id == POLICY_CONVENTIONAL else 2 * len(change_times)
    total_rule_changes = _INITIAL_RULES_INSTALLED + mid_rule_changes
    static_retained = mid_rule_changes == 0 and total_rule_changes > 0
    controller_block = {
        "connected_switches": len(_SWITCH_DPIDS),
        "initial_rules_installed": _INITIAL_RULES_INSTALLED,
        "mid_trial_rule_changes": mid_rule_changes,
        "total_rule_changes": total_rule_changes,
        "static_route_retained": static_retained,
    }

    if policy_id == POLICY_REACTIVE:
        execution_verified = decision_count > 0 and mid_rule_changes > 0
    else:
        execution_verified = mid_rule_changes == 0 and total_rule_changes > 0

    summary = ml_metrics.build_summary(
        execution_mode=execution_mode,
        experiment_id="m3.3-synthetic-fixture",
        run_id=run_id,
        trial_index=trial_index,
        topology_id=TOPOLOGY_ID,
        workload_id=workload["workload_id"],
        seed=seed,
        policy_id=policy_id,
        policy_version=1,
        expected_route=list(EXPECTED_ROUTE),
        bottleneck_link_id=BOTTLENECK_LINK_ID,
        bottleneck_capacity_bps=BOTTLENECK_CAPACITY_BPS,
        link_poll_interval_s=POLL_INTERVAL_S,
        probe_interval_s=PROBE_INTERVAL_S,
        phases=_phases_block(policy_id, trial_index, workload),
        controller=controller_block,
        teardown={"clean": True, "leftover_bridges": [], "leftover_interfaces": []},
        baseline_checks={
            "uncongested_delivered": True,
            "congested_bottleneck_confirmed": True,
            "static_route_retained": static_retained,
            "teardown_clean": True,
        },
    )
    # The same policy_execution block the runner writes (mapleleaf/runner.py).
    summary["policy_execution"] = {
        "configured_policy": policy_id,
        "execution_verified": execution_verified,
        "route_change_count": len(change_times),
        "decision_record_count": decision_count,
    }
    ml_metrics.validate_summary(summary)
    ml_metrics.write_summary(run_dir / "summary.json", summary)

    if git_commit is not None:
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {"git_commit": git_commit, "run_id": run_id}, indent=2, sort_keys=True
            )
            + "\n",
            encoding="utf-8",
        )
    return run_dir


def build_standard_inputs(root):
    """The standard M3.3 input shape: ``(conventional_dirs, reactive_dirs)``.

    Two trials per policy, mirroring the real inputs
    (``m2b-run-001``/``-002`` and ``m3.2-run-006``/``-007``, N = 2 each).
    The reactive trials oscillate: several route changes inside the
    congested phase (40-60 s), plus the expected teardown telemetry error.
    """
    root = Path(root)
    conventional_dirs = [
        build_run_dir(
            root, policy_id=POLICY_CONVENTIONAL, run_id="m2b-run-001", trial_index=1, seed=42
        ),
        build_run_dir(
            root, policy_id=POLICY_CONVENTIONAL, run_id="m2b-run-002", trial_index=2, seed=42
        ),
    ]
    reactive_dirs = [
        build_run_dir(
            root,
            policy_id=POLICY_REACTIVE,
            run_id="m3.2-run-006",
            trial_index=1,
            seed=42,
            route_change_times=(45.0, 50.0, 55.0),
        ),
        build_run_dir(
            root,
            policy_id=POLICY_REACTIVE,
            run_id="m3.2-run-007",
            trial_index=2,
            seed=42,
            route_change_times=(44.0, 49.0, 54.0),
        ),
    ]
    return conventional_dirs, reactive_dirs