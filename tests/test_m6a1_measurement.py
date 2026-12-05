"""M6A.1: measurement instrumentation tests (worker B, phase 3).

These tests pin the M6A.1 capture-writer and collector extensions:

* ``mapleleaf/capture_writer.py`` is pure and injectable: planned queue
  interfaces derived from the route plan, the clock anchor / capture plan
  / fixture-marker writers, an all-or-nothing ``QdiscSampler`` and the
  environment snapshot with null-plus-reason for unreadable fields.
* The collector's M6A.1 evidence classes: directional access-port
  telemetry (rx/tx on every planned interface every poll, interval and
  reset/regression checks), the controller poll log (coverage, intervals,
  drift, error polls), receiver-side iperf3 server JSON as the source of
  received/out-of-order counts with the client JSON as cross-check,
  environment snapshots, first-switch phase, probe coverage, duplicate
  accounting and the receiver flow metrics with the registered
  aggregate.
* Every missing/inconsistent evidence class blocks readiness with an
  explicit reason; a legacy-plan run keeps the M5E/M5F behaviour
  byte-for-byte.
* The committed synthetic live-format fixture
  ``tests/fixtures/m6a1_capture/live-run-002`` is built byte-identically
  by :func:`build_m6a1_run` (deterministic; float sums use
  ``mapleleaf.numeric.sequential_float_sum`` so the rebuild is
  interpreter-independent).

Safety framing: everything runs offline with fakes, synthetic fixtures
and temporary directories.  No test runs ``tc``, ``iperf3``, ``ping`` or
any network process; live code paths are exercised only through
injected callables.
"""

from __future__ import annotations

import builtins
import json
import math
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import test_m5e_measurement as m5e  # noqa: E402
from mapleleaf import capture_writer, measurement_collection, metrics  # noqa: E402
from mapleleaf.capture_writer import CaptureError, QdiscSampler  # noqa: E402
from mapleleaf.emulation_contracts import ControllerEvent, HostCommandResult  # noqa: E402
from mapleleaf.measurement_evidence import (  # noqa: E402
    SCHEMA_NAME_V3,
    validate_capture,
)
from mapleleaf.numeric import sequential_float_sum  # noqa: E402

#: The committed M6A.1-layout synthetic fixture run directory.
FIXTURE_RUN_DIR = TESTS_DIR / "fixtures" / "m6a1_capture" / "live-run-002"

# --- Shared constants with the M5E fixture builder ---------------------

WORKLOAD = m5e.WORKLOAD
ANCHOR_WALL_S = m5e.ANCHOR_WALL_S
ANCHOR_MONOTONIC_S = m5e.ANCHOR_MONOTONIC_S
TRIAL_DURATION_S = m5e.TRIAL_DURATION_S
QUEUE_IDS = m5e.QUEUE_IDS
HTB_RATE_BPS = m5e.HTB_RATE_BPS
NETEM_LIMIT_PACKETS = m5e.NETEM_LIMIT_PACKETS
QDISC_SAMPLE_INTERVAL_S = m5e.QDISC_SAMPLE_INTERVAL_S
PROBE_INTERVAL_S = m5e.PROBE_INTERVAL_S
LINK_POLL_INTERVAL_S = m5e.POLL_INTERVAL_S
INTERFACES = m5e.INTERFACES
PLANNED_INTERFACES = [name for _ends, name, _cap in INTERFACES]
NOMINAL_CONTROLLER_POLL_INTERVAL_S = 0.5
M6A1_RUN_ID = "live-run-002"
SWITCH_DPIDS = m5e.SWITCH_DPIDS
INITIAL_RULES = m5e.INITIAL_RULES
EXPECTED_ROUTE = m5e.EXPECTED_ROUTE
ALTERNATE_ROUTE = m5e.ALTERNATE_ROUTE

# --- The iperf3 client (sender-side) numbers --------------------------

_client_numbers_cache: dict | None = None


def _client_numbers() -> dict:
    """Sent-datagram counts matching the M5E receiver numbers."""
    global _client_numbers_cache
    if _client_numbers_cache is None:
        numbers = m5e._receiver_numbers()
        _client_numbers_cache = {
            key: value["packets_sent"] for key, value in numbers.items()
        }
    return _client_numbers_cache


# ---------------------------------------------------------------------------
# Deterministic M6A.1-layout fixture builder
# ---------------------------------------------------------------------------


def _ping_log_text() -> str:
    """The m5e ping log plus one duplicate (DUP!) reply inside the
    uncongested phase; duplicates never add a received packet."""
    text = m5e._ping_log_text()
    lines = text.splitlines()
    dup_stamp = ANCHOR_WALL_S + 12.0
    dup_line = (
        f"[{dup_stamp:.6f}] 64 bytes from 10.10.0.2: icmp_seq=25 ttl=64 "
        f"time=1.200 ms (DUP!)"
    )
    lines.insert(lines.index(lines[-2]), dup_line)
    statistics = len(m5e._ping_replies())
    lines[-2] = (
        f"{statistics} packets transmitted, {statistics} received, "
        f"+1 duplicates, 0% packet loss, time 60000ms"
    )
    return "\n".join(lines) + "\n"


def _controller_poll_lines() -> list[str]:
    """One poll record per 0.5 s controller poll (schema controller-poll-v1)."""
    lines = []
    polls = int(round(TRIAL_DURATION_S / NOMINAL_CONTROLLER_POLL_INTERVAL_S))
    offset = ANCHOR_WALL_S - ANCHOR_MONOTONIC_S
    for index in range(polls + 1):
        elapsed = index * NOMINAL_CONTROLLER_POLL_INTERVAL_S
        record = {
            "schema": "mapleleaf.controller-poll-v1",
            "policy_id": m5e.POLICY_REACTIVE,
            "poll_index": index,
            "monotonic_s": ANCHOR_MONOTONIC_S + elapsed,
            "timestamp_s": ANCHOR_MONOTONIC_S + elapsed + offset,
            "interval_s": None if index == 0 else NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            "nominal_interval_s": NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            "interfaces_read": sorted(PLANNED_INTERFACES),
            "status": "warm-up" if index == 0 else "decided",
        }
        lines.append(json.dumps(record, sort_keys=True))
    return lines


def _client_iperf_document(sent: int, seconds: float) -> dict:
    """One iperf3 client (sender-side) JSON report."""
    return {
        "start": {
            "timestamp": {"timesecs": int(ANCHOR_WALL_S) + 10},
            "version": "iperf 3.16",
            "test_start": {"protocol": "UDP"},
        },
        "end": {
            "sum_sent": {
                "bytes": sent * 1400,
                "packets": sent,
                "seconds": seconds,
            },
        },
    }


def _environment_document(stage: str) -> dict:
    """A deterministic synthetic environment snapshot.

    Review fix: the os-ken version is recorded from package metadata (a
    bare version string), not an ``osken-manager --version`` probe.
    """
    return {
        "schema": "mapleleaf.environment-snapshot-v1",
        "stage": stage,
        "kernel": "Linux version 6.8.0-45-generic (buildd) SMP PREEMPTIVE_DYNAMIC",
        "os_release": "NAME=\"Ubuntu\"\nID=ubuntu\nVERSION_ID=\"24.04\"",
        "python_version": "3.11.2",
        "tool_versions": {
            "iperf3": "iperf 3.9+ (cJSON 1.7.17)",
            "iproute2": "iproute2-5.15.0",
            "mininet": "2.3.0",
            "openvswitch": "ovs-vsctl (Open vSwitch) 2.17.5",
            "os-ken": "4.2.0",
        },
        "cpu_count": 4,
        "scaling_governors": {str(cpu): "performance" for cpu in range(4)},
        "loadavg": "0.31 0.24 0.19 1/987 12345",
        "meminfo": "MemTotal: 16332060 kB\nMemFree: 12000432 kB",
        "unreadable_fields": {},
    }


#: The flow-mod specs a route application carries (IPv4 and ARP).
_FLOW_MOD_SPECS = ("ipv4_unicast", "arp_unicast")


def _m6a1_controller_events(route_change_times: tuple) -> list[ControllerEvent]:
    """Controller events in the real controller's emission shape.

    The controller (the live one and the offline mock share one code path
    through ``mapleleaf.policy_loop``) applies one route change with one
    route-carrying remove AND one install per flow-mod spec per switch on
    the path: 3 switches x (IPv4 + ARP) = 6 removes then 6 installs per
    decision, the removes of the outgoing route first.  Initial setup,
    the table-miss packet-in and the teardown/disconnect events follow
    the M5E fixture's shape.
    """
    events: list[ControllerEvent] = []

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
        step = 0
        for switch in current[1:-1]:
            for spec in _FLOW_MOD_SPECS:
                step += 1
                add("flow_mod_remove", int(switch[1]), switch,
                    change_s + 0.0001 * step, {"route": list(current), "kind": spec})
        for switch in target[1:-1]:
            for spec in _FLOW_MOD_SPECS:
                step += 1
                add("flow_mod_install", int(switch[1]), switch,
                    change_s + 0.0001 * step, {"route": list(target), "kind": spec})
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


def _controller_cpu_document() -> dict:
    """A deterministic synthetic controller CPU record (review fix).

    ``capture/controller_cpu.json`` (schema ``mapleleaf.controller-cpu-v1``)
    is required for a live-mininet M6A.1-layout capture, so the synthetic
    live-format fixture carries one: 1200 ticks of controller CPU over the
    60 s trial (12.0 CPU seconds, a 0.2 CPU fraction).
    """
    return {
        "schema": "mapleleaf.controller-cpu-v1",
        "pid": 4242,
        "clock_ticks_per_s": 100,
        "utime_ticks_start": 3_000,
        "stime_ticks_start": 1_200,
        "utime_ticks_end": 3_800,
        "stime_ticks_end": 1_600,
        "monotonic_start_s": ANCHOR_MONOTONIC_S,
        "monotonic_end_s": ANCHOR_MONOTONIC_S + TRIAL_DURATION_S,
    }


def build_m6a1_run(root, *, run_id: str = M6A1_RUN_ID, route_change_times=None) -> Path:
    """Write one complete M6A.1-layout run directory under ``<root>/<run_id>``.

    The committed fixture ``tests/fixtures/m6a1_capture/live-run-002`` is a
    byte-identical product of this function with default arguments.  The
    directory is a SYNTHETIC live-format fixture and carries the
    ``capture/FIXTURE`` marker, so its capture is labelled ``synthetic``
    and can never be labelled ``measured``.
    """
    if route_change_times is None:
        route_change_times = m5e.CHANGE_TIMES
    route_change_times = tuple(route_change_times)
    root = Path(root)
    run_dir = root / run_id
    raw_dir = run_dir / "raw"
    capture_dir = run_dir / "capture"
    raw_dir.mkdir(parents=True, exist_ok=True)
    capture_dir.mkdir(parents=True, exist_ok=True)

    m5e.write_workload(run_dir / "workload.json", WORKLOAD)
    metrics.write_summary(
        run_dir / "summary.json",
        m5e._summary_document(run_id, m5e.POLICY_REACTIVE, route_change_times),
    )

    (raw_dir / "ping.log").write_text(_ping_log_text(), encoding="utf-8")
    (raw_dir / "link_counters.jsonl").write_text(
        "\n".join(m5e._link_counter_lines()) + "\n", encoding="utf-8"
    )
    (raw_dir / "controller_polls.jsonl").write_text(
        "\n".join(_controller_poll_lines()) + "\n", encoding="utf-8"
    )
    (raw_dir / "controller_events.jsonl").write_text(
        "\n".join(
            json.dumps(event.to_dict(), sort_keys=True)
            for event in _m6a1_controller_events(route_change_times)
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "decision_log.jsonl").write_text(
        "\n".join(
            json.dumps(record, sort_keys=True)
            for record in m5e._decision_records(route_change_times)
        )
        + "\n",
        encoding="utf-8",
    )
    numbers = m5e._receiver_numbers()
    for phase in WORKLOAD["phases"]:
        for flow in phase["flows"]:
            key = (phase["phase_id"], flow["flow_id"])
            receiver = m5e._iperf3_document(
                numbers[key],
                flow["offered_rate_bps"],
                flow["packet_size_bytes"],
                int(phase["duration_s"]),
            )
            (raw_dir / f"iperf3_server_{phase['phase_id']}_{flow['flow_id']}.json").write_text(
                json.dumps(receiver, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            client = _client_iperf_document(
                _client_numbers()[key], float(phase["duration_s"])
            )
            (raw_dir / f"iperf3_{phase['phase_id']}_{flow['flow_id']}.json").write_text(
                json.dumps(client, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

    capture_writer.write_clock_anchor(
        run_dir, wall_time_s=ANCHOR_WALL_S, monotonic_s=ANCHOR_MONOTONIC_S
    )
    capture_writer.write_capture_plan(
        run_dir,
        queue_ids=list(QUEUE_IDS),
        qdisc_sample_interval_s=QDISC_SAMPLE_INTERVAL_S,
        layout_version="m6a1",
        planned_interfaces=PLANNED_INTERFACES,
        nominal_controller_poll_interval_s=NOMINAL_CONTROLLER_POLL_INTERVAL_S,
        queue_expectations={
            queue_id: {"htb_rate_bps": HTB_RATE_BPS[queue_id],
                       "netem_limit_packets": m5e.NETEM_LIMIT_PACKETS}
            for queue_id in QUEUE_IDS
        },
    )
    for queue_id in QUEUE_IDS:
        (capture_dir / f"qdisc_{queue_id}.json").write_text(
            _qdisc_json_text(queue_id), encoding="utf-8"
        )
    for stage in ("before", "after"):
        document = _environment_document(stage)
        (capture_dir / f"environment_{stage}.json").write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    (capture_dir / "controller_cpu.json").write_text(
        json.dumps(_controller_cpu_document(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    capture_writer.write_fixture_marker(
        run_dir,
        "Synthetic M6A.1-layout live-format fixture built deterministically "
        "by tests/test_m6a1_measurement.py::build_m6a1_run. This directory "
        "is not a live-mininet run; every metric derived from it stays "
        "synthetic.",
    )
    return run_dir


def _qdisc_json_text(queue_id: str) -> str:
    """The ``capture/qdisc_<queue_id>.json`` M5F-format snapshot text."""
    blocks = []
    step = int(QDISC_SAMPLE_INTERVAL_S)
    for elapsed in range(0, int(TRIAL_DURATION_S) + 1, step):
        blocks.append(
            f"# mono {ANCHOR_MONOTONIC_S + elapsed:.6f}\n"
            + json.dumps(m5f_qdisc_entries(queue_id, elapsed), sort_keys=True)
        )
    return "\n".join(blocks) + "\n"


def m5f_qdisc_entries(queue_id: str, elapsed: int) -> list[dict]:
    """One sample of the real ``tc -j`` output for the queue."""
    from test_m5f_measurement import _tc_qdisc_json_array

    return _tc_qdisc_json_array(queue_id, elapsed)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def collect(run_dir, mode: str = "live-mininet") -> dict:
    return measurement_collection.collect_capture(
        run_dir, source_execution_mode=mode
    )


def _drop_polls_and_repair(records, drop):
    """Drop a poll range the way a stalled poll loop would: the first
    surviving record's ``interval_s`` is rewritten to the actual clock
    distance so the record stays self-consistent and only the genuine
    GAP is left to be caught."""
    records = records[: drop.start] + records[drop.stop :]
    repaired = dict(records[drop.start])
    repaired["interval_s"] = repaired["monotonic_s"] - records[drop.start - 1]["monotonic_s"]
    records[drop.start] = repaired
    return records


def snapshot_tree(root) -> dict:
    return m5e.snapshot_tree(root)


class M6A1TestCase(unittest.TestCase):
    """Per-test temporary root; every fixture written here is synthetic."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m6a1-measurement-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def fixture_copy(self) -> Path:
        copied = self.tmp / FIXTURE_RUN_DIR.name
        shutil.copytree(FIXTURE_RUN_DIR, copied)
        return copied

    def unmarked_fixture_copy(self) -> Path:
        copied = self.fixture_copy()
        (copied / "capture/FIXTURE").unlink()
        return copied


def neumaier_float_sum(values, start=0.0):
    """Reference Neumaier compensated float sum (CPython 3.12+ ``sum``)."""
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


def fsum_like(values):
    import math as _math

    return _math.fsum(values)


#: Replacement regimes for ``builtins.sum`` (plain, Neumaier, fsum).
SUM_SEMANTICS = {
    "plain": lambda values, start=0: sequential_float_sum(values),
    "neumaier": lambda values, start=0: neumaier_float_sum(values, start),
    "fsum": fsum_like,
}


# ---------------------------------------------------------------------------
# Fixture determinism
# ---------------------------------------------------------------------------


class FixtureRebuildTest(unittest.TestCase):
    """The committed M6A.1 fixture is a byte-identical rebuild product."""

    def test_committed_fixture_rebuild_is_byte_identical(self):
        with tempfile.TemporaryDirectory(prefix="m6a1-rebuild-") as tmp:
            fresh = build_m6a1_run(tmp)
            self.assertEqual(snapshot_tree(fresh), snapshot_tree(FIXTURE_RUN_DIR))

    def test_rebuild_does_not_depend_on_builtin_sum_semantics(self):
        """The rebuilt fixture is identical under plain, Neumaier and fsum
        float summation regimes (cross-version reproducibility)."""
        original_sum = builtins.sum
        try:
            trees = []
            for name, replacement in SUM_SEMANTICS.items():
                builtins.sum = replacement
                with tempfile.TemporaryDirectory(prefix=f"m6a1-sum-{name}-") as tmp:
                    trees.append((name, snapshot_tree(build_m6a1_run(tmp))))
            self.assertEqual(trees[0][1], snapshot_tree(FIXTURE_RUN_DIR))
            for name, tree in trees[1:]:
                self.assertEqual(trees[0][1], tree, f"regime {name} diverged")
        finally:
            builtins.sum = original_sum


# ---------------------------------------------------------------------------
# capture_writer unit tests
# ---------------------------------------------------------------------------


class PlannedQueueInterfacesTest(unittest.TestCase):
    """planned_queue_interfaces derives from the plan, never hard-coded."""

    def test_diamond_v1_plans_s2_and_s3_egress(self):
        from mapleleaf.mininet_adapter import build_route_plan
        from mapleleaf.topology import parse_topology

        for topology_path in (
            "scenarios/diamond-v1.json",
            "protocol/m4c/diamond-balanced-v1.json",
        ):
            with self.subTest(topology=topology_path):
                plan = build_route_plan(
                    parse_topology(
                        json.loads((REPO / topology_path).read_text(encoding="utf-8"))
                    )
                )
                self.assertEqual(
                    capture_writer.planned_queue_interfaces(plan),
                    {"s2-s4-egress": "s2-eth2", "s3-s4-egress": "s3-eth2"},
                )


class CaptureWriterFilesTest(M6A1TestCase):
    """The pure writers produce exactly the formats the collector parses."""

    def test_clock_anchor_shape(self):
        run = self.tmp / "run"
        path = capture_writer.write_clock_anchor(
            run, wall_time_s=ANCHOR_WALL_S, monotonic_s=ANCHOR_MONOTONIC_S
        )
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8")),
            {
                "schema": "mapleleaf.clock-anchor-v1",
                "wall_time_s": ANCHOR_WALL_S,
                "monotonic_s": ANCHOR_MONOTONIC_S,
            },
        )
        self.assertEqual(
            measurement_collection.parse_clock_anchor(path),
            {"wall_time_s": ANCHOR_WALL_S, "monotonic_s": ANCHOR_MONOTONIC_S},
        )

    def test_capture_plan_writes_core_and_extended_shapes(self):
        run = self.tmp / "run"
        legacy = capture_writer.write_capture_plan(
            run, queue_ids=["s2-s4-egress"], qdisc_sample_interval_s=2.0
        )
        self.assertEqual(
            measurement_collection.parse_capture_plan(legacy),
            {"queue_ids": ["s2-s4-egress"], "qdisc_sample_interval_s": 2.0},
        )
        extended = capture_writer.write_capture_plan(
            run,
            queue_ids=list(QUEUE_IDS),
            qdisc_sample_interval_s=2.0,
            layout_version="m6a1",
            planned_interfaces=PLANNED_INTERFACES,
            nominal_controller_poll_interval_s=0.5,
        )
        parsed = measurement_collection.parse_capture_plan(extended)
        self.assertEqual(parsed["layout_version"], "m6a1")
        self.assertEqual(parsed["planned_interfaces"], PLANNED_INTERFACES)
        self.assertEqual(parsed["nominal_controller_poll_interval_s"], 0.5)
        with self.assertRaises(ValueError):
            capture_writer.write_capture_plan(
                run, queue_ids=["q"], qdisc_sample_interval_s=1.0, layout_version="m6a1"
            )

    def test_fixture_marker_matches_the_m5f_marker_contract(self):
        run = self.tmp / "run"
        path = capture_writer.write_fixture_marker(run, "description text")
        self.assertEqual(path.name, "FIXTURE")
        self.assertEqual(
            measurement_collection.parse_fixture_marker(path), {"capture_kind": "synthetic"}
        )


class _FakeRootRunner:
    """Injected root-command runner fake (argv -> canned results)."""

    def __init__(self, results, calls=None):
        self.results = dict(results)
        self.calls = calls if calls is not None else []

    def __call__(self, argv, *, timeout_s):
        self.calls.append((tuple(argv), timeout_s))
        outcome = self.results[tuple(argv)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _result(returncode=0, stdout="", stderr=""):
    return HostCommandResult(
        host_id="root",
        command=(),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        started_s=0.0,
        ended_s=0.0,
    )


class QdiscSamplerTest(M6A1TestCase):
    """QdiscSampler appends M5F-format blocks, all-or-nothing."""

    QUEUE_INTERFACES = {"s2-s4-egress": "s2-eth2", "s3-s4-egress": "s3-eth2"}

    def _entries(self, queue_id):
        return m5f_qdisc_entries(queue_id, 0)

    def test_sample_appends_m5f_blocks(self):
        run = self.tmp / "run"
        outputs = {}
        for queue_id, interface in self.QUEUE_INTERFACES.items():
            outputs[("tc", "-s", "-j", "qdisc", "show", "dev", interface)] = _result(
                stdout=json.dumps(self._entries(queue_id)[:-1])
            )
            outputs[
                ("tc", "-j", "-s", "class", "show", "dev", interface)
            ] = _result(stdout=json.dumps(self._entries(queue_id)[-1:]))
        calls = []
        sampler = QdiscSampler(
            run,
            self.QUEUE_INTERFACES,
            run_root_command=_FakeRootRunner(outputs, calls),
            monotonic_clock=lambda: 123.456789,
        )
        sampler.sample()
        sampler.sample()
        for queue_id, interface in self.QUEUE_INTERFACES.items():
            text = (run / "capture" / f"qdisc_{queue_id}.json").read_text(encoding="utf-8")
            lines = text.splitlines()
            self.assertEqual(len(lines), 4)
            self.assertTrue(lines[0].startswith("# mono 123.456789"))
            self.assertTrue(lines[2].startswith("# mono 123.456789"))
            # the qdisc and class JSON arrays merge into one array per block
            for line in (lines[1], lines[3]):
                entries = json.loads(line)
                self.assertTrue(isinstance(entries, list))
        for argv, timeout_s in calls:
            self.assertGreater(timeout_s, 0)

    def _failing_sampler(self, run, results):
        sampler = QdiscSampler(
            run,
            self.QUEUE_INTERFACES,
            run_root_command=_FakeRootRunner(results),
            monotonic_clock=lambda: 1.0,
        )
        return sampler

    def test_nonzero_exit_raises_and_writes_nothing(self):
        run = self.tmp / "run"
        outputs = {
            ("tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"): _result(
                returncode=1, stderr="RTNETLINK: no such device"
            )
        }
        with self.assertRaises(CaptureError) as caught:
            self._failing_sampler(run, outputs).sample()
        self.assertIn("exited with code 1", str(caught.exception))
        self.assertFalse((run / "capture").exists() or any(run.rglob("qdisc_*")))

    def test_bad_json_raises_and_writes_nothing(self):
        run = self.tmp / "run"
        outputs = {
            ("tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"): _result(
                stdout="{not json"
            )
        }
        with self.assertRaises(CaptureError):
            self._failing_sampler(run, outputs).sample()
        self.assertEqual(list(run.rglob("qdisc_*")), [])

    def test_non_array_json_raises_and_writes_nothing(self):
        run = self.tmp / "run"
        outputs = {
            ("tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"): _result(
                stdout=json.dumps({"kind": "htb"})
            )
        }
        with self.assertRaises(CaptureError):
            self._failing_sampler(run, outputs).sample()
        self.assertEqual(list(run.rglob("qdisc_*")), [])

    def test_second_queue_failure_writes_nothing_for_the_whole_sample(self):
        run = self.tmp / "run"
        entries = self._entries("s2-s4-egress")
        outputs = {
            ("tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"): _result(
                stdout=json.dumps(entries[:-1])
            ),
            ("tc", "-j", "-s", "class", "show", "dev", "s2-eth2"): _result(
                stdout=json.dumps(entries[-1:])
            ),
            ("tc", "-s", "-j", "qdisc", "show", "dev", "s3-eth2"): _result(
                stdout=json.dumps(self._entries("s3-s4-egress")[:-1])
            ),
            ("tc", "-j", "-s", "class", "show", "dev", "s3-eth2"): _result(
                returncode=2, stderr="boom"
            ),
        }
        with self.assertRaises(CaptureError):
            self._failing_sampler(run, outputs).sample()
        self.assertEqual(list(run.rglob("qdisc_*")), [])


class EnvironmentSnapshotTest(M6A1TestCase):
    """write_environment_snapshot records fields or null+reason.

    Review fix: the os-ken version comes from the injected
    ``package_version`` probe (package metadata; osken-manager no longer
    exists in os-ken >= 4) and the CPU list from
    ``/sys/devices/system/cpu/online`` -- no ``osken-manager`` and no
    ``nproc`` command is ever run.
    """

    def _write(self, run, *, runner, read_text, package_version=None):
        return capture_writer.write_environment_snapshot(
            run, "before", run_root_command=runner, read_text=read_text,
            package_version=package_version,
        )

    def test_full_snapshot(self):
        run = self.tmp / "run"
        outputs = {
            ("mn", "--version"): _result(stdout="Mininet 2.3.0\n"),
            ("ovs-vsctl", "--version"): _result(stdout="ovs-vsctl (Open vSwitch) 2.17.5\n"),
            ("iperf3", "--version"): _result(stdout="iperf 3.9\n"),
            ("tc", "-V"): _result(stdout="", stderr="iproute2-5.15.0\n"),
        }
        files = {
            "/proc/version": "Linux version 6.8.0\n",
            "/etc/os-release": "ID=ubuntu\n",
            "/proc/loadavg": "0.31 0.24 0.19 1/987 12345\n",
            "/proc/meminfo": "MemTotal: 16332060 kB\n",
            "/sys/devices/system/cpu/online": "0-1\n",
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "performance\n",
            "/sys/devices/system/cpu/cpu1/cpufreq/scaling_governor": "powersave\n",
        }
        calls = []
        path = self._write(
            run,
            runner=_FakeRootRunner(outputs, calls),
            read_text=files.__getitem__,
            package_version=lambda name: "4.2.0" if name == "os-ken" else None,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["schema"], "mapleleaf.environment-snapshot-v1")
        self.assertEqual(document["stage"], "before")
        self.assertEqual(document["kernel"], "Linux version 6.8.0")
        self.assertEqual(document["os_release"], "ID=ubuntu")
        self.assertEqual(document["tool_versions"]["mininet"], "Mininet 2.3.0")
        self.assertEqual(document["tool_versions"]["iproute2"], "iproute2-5.15.0")
        self.assertEqual(document["tool_versions"]["os-ken"], "4.2.0")
        self.assertEqual(document["cpu_count"], 2)
        self.assertEqual(
            document["scaling_governors"], {"0": "performance", "1": "powersave"}
        )
        self.assertEqual(document["loadavg"], "0.31 0.24 0.19 1/987 12345")
        self.assertEqual(document["unreadable_fields"], {})
        # No osken-manager and no nproc: the only commands probed are the
        # four remaining version probes.
        self.assertEqual(
            sorted(argv for argv, _timeout in calls),
            sorted({("iperf3", "--version"), ("mn", "--version"),
                    ("ovs-vsctl", "--version"), ("tc", "-V")}),
        )

    def test_cpu_online_ranges_are_parsed(self):
        run = self.tmp / "run"
        outputs = {
            ("mn", "--version"): _result(returncode=127),
            ("ovs-vsctl", "--version"): _result(returncode=127),
            ("iperf3", "--version"): _result(returncode=127),
            ("tc", "-V"): _result(returncode=127),
        }

        def read_text(path):
            if path == "/sys/devices/system/cpu/online":
                return "0-3,5\n"
            if path.startswith("/sys/devices/system/cpu/cpu"):
                return "performance\n"
            return "placeholder\n"

        path = self._write(
            run, runner=_FakeRootRunner(outputs), read_text=read_text,
            package_version=lambda name: "9.9.9",
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["cpu_count"], 5)
        self.assertEqual(
            document["scaling_governors"],
            {str(cpu): "performance" for cpu in (0, 1, 2, 3, 5)},
        )
        self.assertNotIn("cpu_count", document["unreadable_fields"])

    def test_unreadable_fields_are_null_with_reason(self):
        run = self.tmp / "run"
        outputs = {
            ("mn", "--version"): _result(returncode=127, stderr="not found"),
            ("ovs-vsctl", "--version"): _result(stdout="ovs-vsctl (Open vSwitch) 2.17.5\n"),
            ("iperf3", "--version"): _result(stdout="iperf 3.9\n"),
            ("tc", "-V"): _result(stdout="", stderr="iproute2-5.15.0\n"),
        }

        def read_text(path):
            if path == "/proc/version":
                raise FileNotFoundError(path)
            if path == "/proc/meminfo":
                raise PermissionError(path)
            return "placeholder\n"

        # No package_version probe: the os-ken version is null with a reason.
        path = self._write(run, runner=_FakeRootRunner(outputs), read_text=read_text)
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["kernel"], None)
        self.assertEqual(document["meminfo"], None)
        self.assertEqual(document["tool_versions"]["mininet"], None)
        self.assertEqual(document["tool_versions"]["os-ken"], None)
        self.assertEqual(document["cpu_count"], None)
        self.assertEqual(document["scaling_governors"], None)
        for field in ("kernel", "meminfo", "tool_versions.mininet",
                      "tool_versions.os-ken", "cpu_count"):
            self.assertIn(field, document["unreadable_fields"])
        self.assertIn("scaling_governors", document["unreadable_fields"])

    def test_a_raising_package_version_probe_is_null_with_reason(self):
        run = self.tmp / "run"
        outputs = {}
        for argv in (("mn", "--version"), ("ovs-vsctl", "--version"),
                     ("iperf3", "--version"), ("tc", "-V")):
            outputs[argv] = _result(returncode=127)

        def broken_probe(name):
            raise ModuleNotFoundError(name)

        path = self._write(
            run, runner=_FakeRootRunner(outputs), read_text=lambda p: "x\n",
            package_version=broken_probe,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["tool_versions"]["os-ken"], None)
        self.assertIn("tool_versions.os-ken", document["unreadable_fields"])

    def test_bad_stage_is_rejected(self):
        with self.assertRaises(ValueError):
            capture_writer.write_environment_snapshot(
                self.tmp / "run",
                "during",
                run_root_command=_FakeRootRunner({}),
                read_text=lambda p: "",
                package_version=lambda name: None,
            )


# ---------------------------------------------------------------------------
# Collector: ready collection and evidence-class blocking
# ---------------------------------------------------------------------------


class CollectReadyTest(M6A1TestCase):
    """The M6A.1 fixture collects ready with a v3 capture document."""

    def test_ready_collection_diagnostics(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture_kind"], "synthetic")
        capture = report["capture"]
        self.assertEqual(capture["schema"], SCHEMA_NAME_V3)
        diagnostics = capture["m6a1_diagnostics"]
        self.assertEqual(diagnostics["first_switch_phase"], "congested")
        self.assertEqual(diagnostics["duplicate_replies"], 1)
        poll = diagnostics["controller_poll"]
        self.assertEqual(poll["poll_count"], 121)
        self.assertEqual(poll["error_polls"], 0)
        self.assertEqual(poll["max_interval_s"], 0.5)
        for phase in ("uncongested", "congested"):
            self.assertEqual(
                diagnostics["probe_coverage"][phase],
                {"expected_replies": 40, "received_replies": 40, "lost_replies": 0},
            )
            aggregate = diagnostics["receiver_flow_metrics"][phase]["aggregate"]
            self.assertEqual(aggregate["loss_pct"], m5e_fixture_aggregate_loss(phase))
        # duplicate replies never add a received packet or RTT sample: the
        # phase reply counts stay 40/40 with one duplicate excluded.
        self.assertEqual(
            len(capture["probe_observations"]), 121
        )

    def test_unmarked_copy_collects_as_measured(self):
        report = collect(self.unmarked_fixture_copy())
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture_kind"], "measured")
        self.assertIsNone(report["fixture_marker"])
        self.assertEqual(report["capture"]["capture_kind"], "measured")
        self.assertEqual(report["validation"]["metrics_label"], "measured")

    def test_marked_fixture_is_synthetic_and_marked_live_mode_is_refused_kind(self):
        report = collect(FIXTURE_RUN_DIR, mode="offline-dry-run")
        self.assertEqual(report["capture_kind"], "synthetic")
        self.assertEqual(report["fixture_marker"], "capture/FIXTURE")

    def test_inputs_are_read_only(self):
        before = snapshot_tree(FIXTURE_RUN_DIR)
        collect(FIXTURE_RUN_DIR)
        collect(self.unmarked_fixture_copy(), mode="live-mininet")
        self.assertEqual(snapshot_tree(FIXTURE_RUN_DIR), before)


def m5e_fixture_aggregate_loss(phase_id: str) -> float:
    """The fixture's registered aggregate loss for one phase (mean of the
    per-flow receiver loss percentages, amendment 5.1)."""
    numbers = m5e._receiver_numbers()
    losses = [
        numbers[(phase_id, flow["flow_id"])]["lost_percent"]
        for phase in WORKLOAD["phases"]
        if phase["phase_id"] == phase_id
        for flow in phase["flows"]
    ]
    return sequential_float_sum(losses) / len(losses)


class EvidenceClassBlockingTest(M6A1TestCase):
    """One test per evidence class: missing/inconsistent evidence blocks."""

    def _blocked(self, mutate) -> tuple[dict, str]:
        run = self.fixture_copy()
        mutate(run)
        report = collect(run)
        self.assertFalse(report["ready"])
        return report, "\n".join(report["reasons"])

    # --- Access-port telemetry (raw/link_counters.jsonl) ----------------

    def test_missing_interface_in_a_poll_blocks(self):
        def mutate(run):
            lines = (run / "raw/link_counters.jsonl").read_text().splitlines()
            kept = [
                line
                for line in lines
                if not ('"elapsed_s": 30.0' in line and '"s1-eth1"' in line)
            ]
            (run / "raw/link_counters.jsonl").write_text("\n".join(kept) + "\n")

        report, text = self._blocked(mutate)
        self.assertIn("missing directional counters for planned interface(s) ['s1-eth1']", text)

    def test_poll_interval_gap_blocks(self):
        def mutate(run):
            lines = (run / "raw/link_counters.jsonl").read_text().splitlines()
            # drop the whole poll at elapsed 30 (all ten interfaces)
            kept = [line for line in lines if '"elapsed_s": 30.0' not in line]
            (run / "raw/link_counters.jsonl").write_text("\n".join(kept) + "\n")

        report, text = self._blocked(mutate)
        self.assertIn("poll gap 4.0s exceeds 1.5x the nominal interval", text)

    def test_counter_regression_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/link_counters.jsonl",
                lambda records: [
                    {
                        **record,
                        "tx_bytes": 1,
                    }
                    if record["interface_name"] == "s2-eth2" and record["elapsed_s"] == 8.0
                    else record
                    for record in records
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("tx_bytes regressed", text)

    def test_missing_interface_everywhere_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/link_counters.jsonl",
                lambda records: [
                    record for record in records if record["interface_name"] != "s4-eth3"
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("no directional telemetry for planned interface 's4-eth3'", text)

    # --- Controller poll log (raw/controller_polls.jsonl) ---------------

    def test_missing_poll_log_blocks(self):
        def mutate(run):
            (run / "raw/controller_polls.jsonl").unlink()

        report, text = self._blocked(mutate)
        self.assertIn("missing: raw/controller_polls.jsonl", text)

    def test_error_poll_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: [
                    {**record, "status": "error"} if record["poll_index"] == 57 else record
                    for record in records
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("has status 'error'", text)

    def test_poll_gap_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: _drop_polls_and_repair(records, drop=slice(40, 90)),
            )

        report, text = self._blocked(mutate)
        self.assertIn("poll gap 25.5s exceeds 1.5x the nominal interval", text)

    def test_incomplete_poll_coverage_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: records[:10],
            )

        report, text = self._blocked(mutate)
        self.assertIn("poll coverage is incomplete", text)

    def test_poll_policy_identity_mismatch_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: [
                    {**record, "policy_id": "some-other-policy"} if i == 3 else record
                    for i, record in enumerate(records)
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("names policy 'some-other-policy', expected", text)

    # Manager integration fix: the controller (worker A, mapleleaf.policy_loop)
    # writes interfaces_read as the sorted list of interface names it read;
    # every planned interface must be among them on every non-error poll.
    def test_poll_missing_a_planned_interface_blocks(self):
        dropped = sorted(PLANNED_INTERFACES)[0]

        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: [
                    {**record, "interfaces_read": [
                        name for name in record["interfaces_read"] if name != dropped]}
                    if i == 4 else record
                    for i, record in enumerate(records)
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn(f"did not read the planned interfaces ['{dropped}']", text)

    def test_poll_interfaces_read_count_instead_of_names_blocks(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: [
                    {**record, "interfaces_read": len(record["interfaces_read"])}
                    if i == 2 else record
                    for i, record in enumerate(records)
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("interfaces_read must be the sorted list", text)

    # --- Receiver-side iperf3 evidence -----------------------------------

    def test_missing_receiver_report_blocks(self):
        def mutate(run):
            (run / "raw/iperf3_server_congested_f3.json").unlink()

        report, text = self._blocked(mutate)
        self.assertIn("missing: raw/iperf3_server_congested_f3.json", text)

    def test_missing_client_cross_check_blocks(self):
        def mutate(run):
            (run / "raw/iperf3_uncongested_f2.json").unlink()

        report, text = self._blocked(mutate)
        self.assertIn("no iperf3 client (sender-side) report to cross-check", text)

    def test_receiver_exceeding_client_sent_blocks(self):
        def mutate(run):
            path = run / "raw/iperf3_uncongested_f1.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["end"]["sum_sent"]["packets"] = 10
            path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")

        report, text = self._blocked(mutate)
        self.assertIn("cannot receive more than was sent", text)

    def test_client_receiver_disagreement_blocks(self):
        def mutate(run):
            # Make the client cross-check disagree with the receiver's own
            # lost_percent beyond the documented 0.5 percentage-point rule.
            numbers = m5e._receiver_numbers()
            key = ("uncongested", "f1")
            received = numbers[key]["received_packets"]
            path = run / "raw/iperf3_uncongested_f1.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["end"]["sum_sent"]["packets"] = received
            path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")

        report, text = self._blocked(mutate)
        self.assertIn("disagrees with the client cross-check", text)

    # --- Environment snapshots -------------------------------------------

    def test_missing_after_environment_snapshot_blocks(self):
        def mutate(run):
            (run / "capture/environment_after.json").unlink()

        report, text = self._blocked(mutate)
        self.assertIn("missing: capture/environment_after.json", text)

    def test_wrong_stage_environment_snapshot_blocks(self):
        def mutate(run):
            path = run / "capture/environment_before.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["stage"] = "after"
            path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")

        report, text = self._blocked(mutate)
        self.assertIn("stage must be 'before'", text)


class FirstSwitchPhaseTest(M6A1TestCase):
    """First-switch phase diagnostics (amendment 6.5)."""

    def test_first_switch_in_congested_phase(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertEqual(report["capture"]["m6a1_diagnostics"]["first_switch_phase"], "congested")

    def test_zero_switch_trial_reports_none(self):
        run = build_m6a1_run(self.tmp, route_change_times=())
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture"]["m6a1_diagnostics"]["first_switch_phase"], "none")
        self.assertEqual(report["capture"]["transitions"], [])

    def test_inter_phase_switch_reports_inter_phase(self):
        run = build_m6a1_run(self.tmp, route_change_times=(35.0,))
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(
            report["capture"]["m6a1_diagnostics"]["first_switch_phase"], "inter-phase"
        )


class DuplicateAccountingTest(M6A1TestCase):
    """Duplicate packet and probe accounting stays explicit."""

    def test_duplicate_replies_are_counted_not_received(self):
        report = collect(FIXTURE_RUN_DIR)
        diagnostics = report["capture"]["m6a1_diagnostics"]
        self.assertEqual(diagnostics["duplicate_replies"], 1)
        # The DUP reply adds neither a received reply nor an RTT sample:
        # the uncongested phase still counts exactly its 40 real replies.
        coverage = diagnostics["probe_coverage"]["uncongested"]
        self.assertEqual(coverage["received_replies"], 40)
        # iperf3's receiver out_of_order is the reordering denominator
        # evidence; a duplicate/reordered datagram can only increase the
        # out_of_order count (iperf3 has no separate duplicate counter).
        reordering = report["capture"]["reordering_by_phase"]["uncongested"]["flows"]
        for flow_counts in reordering.values():
            self.assertGreaterEqual(
                flow_counts["received_packets"], flow_counts["out_of_order_packets"]
            )

    def test_ping_duplicate_count_disagreement_blocks(self):
        run = self.fixture_copy()
        # Remove the DUP line from ping.log: the parser and the duplicate
        # scan must agree on the duplicate accounting.
        text = (run / "raw/ping.log").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if "(DUP!)" not in line]
        (run / "raw/ping.log").write_text("\n".join(lines) + "\n")
        report = collect(run)
        self.assertFalse(report["ready"])
        self.assertTrue(any("statistics block" in r and "duplicate" in r for r in report["reasons"]))


class LabelSeparationTest(M6A1TestCase):
    """simulated / synthetic / measured stay strictly separated."""

    def test_marked_fixture_is_synthetic_even_for_live_source_statement(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertEqual(report["capture_kind"], "synthetic")
        self.assertEqual(report["capture"]["capture_kind"], "synthetic")
        self.assertEqual(report["validation"]["metrics_label"], "synthetic")

    def test_unmarked_fixture_with_wrong_source_mode_blocks(self):
        report = collect(self.unmarked_fixture_copy(), mode="offline-dry-run")
        self.assertFalse(report["ready"])
        self.assertTrue(any("is refused for source execution mode" in r for r in report["reasons"]))

    def test_v3_measured_document_rejects_fixture_marker(self):
        base = collect(self.unmarked_fixture_copy())["capture"]
        base["fixture_marker"] = "capture/FIXTURE"
        with self.assertRaises(Exception) as caught:
            validate_capture(
                base,
                workload=WORKLOAD,
                required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"],
                source_execution_mode="live-mininet",
            )
        self.assertIn("can never be measured", str(caught.exception))


class LegacyCompatibilityTest(unittest.TestCase):
    """Legacy-plan runs keep the M5E/M5F behaviour byte-for-byte."""

    def test_legacy_fixture_collects_as_before(self):
        report = collect(m5e.FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture"]["schema"], "mapleleaf.instrumentation-capture-v2")
        self.assertNotIn("m6a1_diagnostics", report["capture"])
        self.assertEqual(report["capture_kind"], "synthetic")

    def test_unknown_layout_version_is_rejected(self):
        with self.assertRaises(ValueError):
            measurement_collection.parse_capture_plan(
                {
                    "schema": "mapleleaf.capture-plan-v1",
                    "queue_ids": ["q"],
                    "qdisc_sample_interval_s": 1.0,
                    "layout_version": "m7x",
                }
            )


class V3ValidatorTest(unittest.TestCase):
    """The additive v3 schema rules in the Python validator."""

    def _document(self):
        return collect(FIXTURE_RUN_DIR)["capture"]

    def test_v3_without_diagnostics_is_rejected(self):
        document = self._document()
        del document["m6a1_diagnostics"]
        with self.assertRaises(ValueError):
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )

    def test_v3_with_bad_aggregate_mean_is_rejected(self):
        document = self._document()
        document["m6a1_diagnostics"]["receiver_flow_metrics"]["congested"]["aggregate"][
            "loss_pct"
        ] = 0.0  # an unweighted or wrong aggregate is rejected
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )
        self.assertIn("arithmetic mean", str(caught.exception))

    def test_v3_with_bad_lost_replies_is_rejected(self):
        document = self._document()
        document["m6a1_diagnostics"]["probe_coverage"]["congested"]["lost_replies"] = 99
        with self.assertRaises(ValueError):
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )

    def test_v3_first_switch_phase_vocabulary(self):
        document = self._document()
        document["m6a1_diagnostics"]["first_switch_phase"] = "sometimes"
        with self.assertRaises(ValueError):
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )


class IsolationTest(unittest.TestCase):
    """No mapleleaf module I own or changed names the policy engine package.

    ``mapleleaf/measurement_audit.py`` legitimately maps AdaptiveFlow policy
    ids to arm names (pre-existing base content); the isolation contract is
    enforced per module, and the modules owned or changed in M6A.1 phase 3
    are checked here in addition to the framework's existing set.
    """

    MODULES = (
        "runner.py",
        "controller.py",
        "mininet_adapter.py",
        "reactive_execution.py",
        "capture_writer.py",
        "measurement_collection.py",
        "measurement_evidence.py",
    )

    def test_no_owned_mapleleaf_module_names_adaptiveflow(self):
        for name in self.MODULES:
            with self.subTest(module=name):
                source = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
                self.assertNotIn("adaptiveflow", source.lower())
