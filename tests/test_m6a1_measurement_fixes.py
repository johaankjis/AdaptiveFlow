"""M6A.1 review fixes: regression tests for the measurement instrumentation.

One regression test per independent-methodology finding, plus worker A's
integration report, on the collector, the capture writer, the validator,
metrics and the v3 JSON Schema:

1. Transitions: a route application is ONE BATCH of installs (one per
   flow-mod spec per switch on the path); the batch completion is the
   application time; the batch must cover every managed switch on the
   target route; the M5E legacy single-install fixtures stay compatible.
2. Decision window: switch-route decisions are corroborated inside
   (0, trial_duration_s); decisions at or after the trial end are
   diagnostics only, and a bounded grace lets a decision just before the
   end complete its installs just after the end.
3. Qdisc coverage: sample gaps above 1.5x the declared interval,
   incomplete trial coverage and a non-empty capture_errors.jsonl block.
4. metrics.compute_link_utilization groups samples by
   (link_id, interface_name) and selects one canonical interface per
   link, so both ends of a link never mix into one delta.
5. Post-end controller polls (error polls, gaps, missing interfaces) are
   non-blocking teardown notes; in-trial ones still block.
6. lost_replies = max(0, expected - received): a probe surplus is never a
   negative loss and never blocks.
7. The environment snapshot records os-ken from package metadata and the
   CPU list from /sys/devices/system/cpu/online; osken-manager and nproc
   are never called.
8. The v3 JSON Schema is self-contained and consistent with
   validate_capture for v3 documents.
9. The validator's diagnostic summary keeps fixture_marker for v3
   synthetic captures.
10. Reverse-path asymmetry (amendment 6.4) per phase from
    raw/link_counters.jsonl, and the optional controller CPU record
    capture/controller_cpu.json (blocking only for live-mininet runs).

Safety framing: everything runs offline with fakes, synthetic fixtures
and temporary directories; no test runs ``tc``, ``iperf3``, ``ping`` or
any network process.
"""

from __future__ import annotations

import json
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

import test_m6a1_measurement as m6a1  # noqa: E402
import test_m5e_measurement as m5e  # noqa: E402
from mapleleaf import capture_writer, metrics  # noqa: E402
from mapleleaf.emulation_contracts import ControllerEvent, LinkCounterSample  # noqa: E402
from mapleleaf.measurement_collection import (  # noqa: E402
    _derive_transitions,
    collect_capture,
    parse_controller_cpu_record,
)
from mapleleaf import measurement_evidence  # noqa: E402
from mapleleaf.measurement_evidence import validate_capture  # noqa: E402

ANCHOR_WALL_S = m5e.ANCHOR_WALL_S
ANCHOR_MONOTONIC_S = m5e.ANCHOR_MONOTONIC_S
TRIAL_DURATION_S = m5e.TRIAL_DURATION_S
FIXTURE_RUN_DIR = m6a1.FIXTURE_RUN_DIR
WORKLOAD = m6a1.WORKLOAD
QUEUE_IDS = m6a1.QUEUE_IDS
PLANNED_INTERFACES = m6a1.PLANNED_INTERFACES
NOMINAL_CONTROLLER_POLL_INTERVAL_S = m6a1.NOMINAL_CONTROLLER_POLL_INTERVAL_S
PROBE_INTERVAL_S = m5e.PROBE_INTERVAL_S
EXPECTED_ROUTE = m5e.EXPECTED_ROUTE
ALTERNATE_ROUTE = m5e.ALTERNATE_ROUTE

_FORWARD_ROUTE = list(ALTERNATE_ROUTE)          # h1, s1, s3, s4, h2


def collect(run_dir, mode: str = "live-mininet") -> dict:
    return collect_capture(run_dir, source_execution_mode=mode)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


class FixesTestCase(unittest.TestCase):
    """Per-test temporary root; every fixture written here is synthetic."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m6a1-fixes-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def fixture_copy(self) -> Path:
        copied = self.tmp / FIXTURE_RUN_DIR.name
        shutil.copytree(FIXTURE_RUN_DIR, copied)
        return copied

    def _blocked(self, mutate) -> tuple[dict, str]:
        run = self.fixture_copy()
        mutate(run)
        report = collect(run)
        self.assertFalse(report["ready"])
        return report, "\n".join(report["reasons"])


def _event(event_type: str, switch_id: str, elapsed_s: float, detail: dict) -> ControllerEvent:
    return ControllerEvent(
        timestamp_s=ANCHOR_WALL_S + elapsed_s,
        monotonic_s=ANCHOR_MONOTONIC_S + elapsed_s,
        event_type=event_type,
        dpid=int(switch_id[1:]) if switch_id else 0,
        switch_id=switch_id,
        detail=dict(detail),
    )


def _initial_events() -> list[ControllerEvent]:
    """Initial setup installs naming the managed switches s1..s4."""
    return [
        _event("flow_mod_install", f"s{1 + (index % 4)}", -9.0 + 0.05 * index,
               {"priority": 100})
        for index in range(8)
    ]


def _decision(elapsed_s: float, route) -> dict:
    return {"monotonic_s": ANCHOR_MONOTONIC_S + elapsed_s, "route": list(route)}


def _observations(*elapsed_seconds: float) -> list[dict]:
    """Probe replies at the given elapsed times (rel 1 ms RTT each)."""
    return [
        {
            "wall_time_s": ANCHOR_WALL_S + elapsed,
            "rtt_ms": 1.0,
        }
        for elapsed in elapsed_seconds
    ]


_ANCHOR = {"wall_time_s": ANCHOR_WALL_S, "monotonic_s": ANCHOR_MONOTONIC_S}


def _batch_install_events(elapsed_s: float, route, switches) -> list[ControllerEvent]:
    """One install per flow-mod spec per switch, the controller's shape."""
    events = []
    step = 0
    for switch in switches:
        for spec in ("ipv4_unicast", "arp_unicast"):
            step += 1
            events.append(
                _event("flow_mod_install", switch, elapsed_s + 0.0001 * step,
                       {"route": list(route), "kind": spec})
            )
    return events


# ---------------------------------------------------------------------------
# Findings 1 and 2: batched transition derivation and the decision window
# ---------------------------------------------------------------------------


class TransitionBatchTest(FixesTestCase):
    """A route application is one batch of installs per switch and spec."""

    PROBES = tuple(0.5 * index for index in range(0, 121))   # 0.0 .. 60.0

    def _derive(self, decisions, events, *, batch=True, grace_s=0.5,
                probes=None, probe_interval_s=PROBE_INTERVAL_S):
        return _derive_transitions(
            decisions,
            events,
            _observations(*(probes if probes is not None else self.PROBES)),
            _ANCHOR,
            TRIAL_DURATION_S,
            batch=batch,
            grace_s=grace_s,
            probe_interval_s=probe_interval_s,
        )

    def test_one_batch_per_decision_consumes_all_per_switch_installs(self):
        decision = _decision(30.0, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            30.0, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        transitions, reasons, censored = self._derive([decision], events)
        self.assertEqual(reasons, [])
        self.assertEqual(censored, [])
        self.assertEqual(len(transitions), 1)
        # The application is the batch COMPLETION: the latest install of
        # the 6-install batch (3 switches x IPv4+ARP).
        self.assertEqual(
            transitions[0]["rule_applied_monotonic_s"],
            ANCHOR_MONOTONIC_S + 30.0 + 0.0006,
        )
        self.assertEqual(transitions[0]["transition_id"], "swap-001")
        self.assertEqual(
            transitions[0]["packet_delivery_gap_ms"],
            (30.5 - 30.0) * 1000.0,
        )

    def test_batch_missing_an_expected_switch_blocks(self):
        decision = _decision(30.0, _FORWARD_ROUTE)
        # Only s1 and s3 installed the target route: s4 is missing.
        events = _initial_events() + _batch_install_events(
            30.0, _FORWARD_ROUTE, ["s1", "s3"]
        )
        transitions, reasons, _ = self._derive([decision], events)
        self.assertEqual(transitions, [])
        self.assertTrue(any(
            "does not cover the expected switch(es) ['s4']" in reason
            for reason in reasons
        ), reasons)

    def test_unexplained_mid_trial_install_still_blocks(self):
        decision = _decision(30.0, _FORWARD_ROUTE)
        stray = _batch_install_events(20.0, list(EXPECTED_ROUTE), ["s1", "s2", "s4"])
        events = _initial_events() + stray + _batch_install_events(
            30.0, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        transitions, reasons, _ = self._derive([decision], events)
        self.assertEqual(len(transitions), 1)
        # All six stray installs (a whole unexplained batch) are flagged.
        self.assertEqual(
            sum("has no matching switch-route decision" in reason for reason in reasons),
            6,
        )

    def test_legacy_mode_keeps_the_single_install_pairing(self):
        """Legacy layout (no batching): the first matching install is the
        application and every further install is an unexplained
        inconsistency -- the frozen M5E behaviour, unchanged."""
        decision = _decision(30.0, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            30.0, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        transitions, reasons, censored = self._derive(
            [decision], events, batch=False, grace_s=0.0
        )
        self.assertEqual(censored, [])
        self.assertEqual(len(transitions), 1)
        self.assertEqual(
            transitions[0]["rule_applied_monotonic_s"],
            ANCHOR_MONOTONIC_S + 30.0 + 0.0001,
        )
        self.assertEqual(
            sum("has no matching switch-route decision" in r for r in reasons), 5
        )

    def test_collect_keeps_the_m5e_legacy_fixture_compatible(self):
        report = collect(m5e.FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture"]["schema"],
                         "mapleleaf.instrumentation-capture-v2")
        self.assertEqual([t["transition_id"] for t in report["capture"]["transitions"]],
                         ["swap-001", "swap-002"])

    def test_collected_m6a1_fixture_records_batch_completions(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        transitions = report["capture"]["transitions"]
        self.assertEqual([t["transition_id"] for t in transitions],
                         ["swap-001", "swap-002"])
        for transition, change_s in zip(transitions, m5e.CHANGE_TIMES):
            # The fixture's controller emits 6 removes then 6 installs per
            # decision (3 switches x 2 specs): the completion is +0.0012 s.
            self.assertEqual(
                transition["rule_applied_monotonic_s"],
                ANCHOR_MONOTONIC_S + change_s + 0.0012,
            )


class DecisionWindowTest(FixesTestCase):
    """Decisions outside (0, trial_duration_s) are diagnostics only."""

    def test_decision_at_the_trial_end_is_diagnostics_only(self):
        """A decision AT the trial end has its installs just outside the
        window; it is not corroborated, and it never blocks."""
        run = m6a1.build_m6a1_run(self.tmp, route_change_times=(45.0, 60.0))
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(
            [t["transition_id"] for t in report["capture"]["transitions"]],
            ["swap-001"],
        )
        self.assertEqual(report["capture"]["m6a1_diagnostics"]["censored_transitions"], [])

    def test_post_trial_end_decision_and_installs_never_block(self):
        decisions = [_decision(45.0, _FORWARD_ROUTE), _decision(61.0, list(EXPECTED_ROUTE))]
        events = (
            _initial_events()
            + _batch_install_events(45.0, _FORWARD_ROUTE, ["s1", "s3", "s4"])
            + _batch_install_events(61.0, list(EXPECTED_ROUTE), ["s1", "s2", "s4"])
        )
        transitions, reasons, censored = _derive_transitions(
            decisions, events, _observations(*tuple(0.5 * i for i in range(121))),
            _ANCHOR, TRIAL_DURATION_S,
            batch=True, grace_s=NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            probe_interval_s=PROBE_INTERVAL_S,
        )
        self.assertEqual(reasons, [])
        self.assertEqual(censored, [])
        self.assertEqual([t["transition_id"] for t in transitions], ["swap-001"])

    def test_grace_corroborates_installs_completing_just_after_the_end(self):
        """A switch decided just before the end whose install batch
        completes just after the end is still corroborated: the batch
        window extends to the trial end plus one nominal poll interval."""
        decision = _decision(59.9, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            60.02, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        probes = tuple(list(0.5 * i for i in range(121)) + [60.3])
        transitions, reasons, censored = _derive_transitions(
            [decision], events, _observations(*probes), _ANCHOR, TRIAL_DURATION_S,
            batch=True, grace_s=NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            probe_interval_s=PROBE_INTERVAL_S,
        )
        self.assertEqual(reasons, [])
        self.assertEqual(censored, [])
        self.assertEqual(len(transitions), 1)
        self.assertAlmostEqual(
            transitions[0]["rule_applied_monotonic_s"],
            ANCHOR_MONOTONIC_S + 60.02 + 0.0006,
            places=9,
        )

    def test_without_grace_the_post_end_completion_is_unmatched(self):
        decision = _decision(59.9, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            60.02, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        transitions, reasons, _ = _derive_transitions(
            [decision], events, _observations(*tuple(0.5 * i for i in range(121))),
            _ANCHOR, TRIAL_DURATION_S,
            batch=True, grace_s=0.0, probe_interval_s=PROBE_INTERVAL_S,
        )
        self.assertEqual(transitions, [])
        self.assertTrue(any(
            "has no matching route rule application event" in reason
            for reason in reasons
        ), reasons)

    def test_validator_accepts_a_graced_application_and_rejects_it_without_grace(self):
        transition = {
            "transition_id": "swap-001",
            "rule_applied_monotonic_s": ANCHOR_MONOTONIC_S + 60.02,
            "last_delivery_before_monotonic_s": ANCHOR_MONOTONIC_S + 59.5,
            "first_delivery_after_monotonic_s": ANCHOR_MONOTONIC_S + 60.3,
            "packet_delivery_gap_ms": 800.0,
        }
        measurement_evidence._validate_transitions(
            _ANCHOR, TRIAL_DURATION_S, ["swap-001"], [transition], grace_s=0.5
        )
        with self.assertRaises(ValueError) as caught:
            measurement_evidence._validate_transitions(
                _ANCHOR, TRIAL_DURATION_S, ["swap-001"], [transition], grace_s=0.0
            )
        self.assertIn("outside the trial", str(caught.exception))


class CensoredBracketTest(FixesTestCase):
    """A delivery gap truncated by the trial end is right-censored."""

    def test_application_after_the_last_delivery_in_the_tail_interval_is_censored(self):
        decision = _decision(59.5, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            59.5, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        probes = tuple(0.5 * i for i in range(120))   # 0.0 .. 59.5, none after
        transitions, reasons, censored = _derive_transitions(
            [decision], events, _observations(*probes), _ANCHOR, TRIAL_DURATION_S,
            batch=True, grace_s=NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            probe_interval_s=PROBE_INTERVAL_S,
        )
        self.assertEqual(reasons, [])
        self.assertEqual(transitions, [])
        self.assertEqual(censored, ["swap-001"])

    def test_missing_after_delivery_mid_trial_still_blocks(self):
        decision = _decision(30.0, _FORWARD_ROUTE)
        events = _initial_events() + _batch_install_events(
            30.0, _FORWARD_ROUTE, ["s1", "s3", "s4"]
        )
        probes = tuple(0.5 * i for i in range(60))     # 0.0 .. 29.5, none after
        transitions, reasons, censored = _derive_transitions(
            [decision], events, _observations(*probes), _ANCHOR, TRIAL_DURATION_S,
            batch=True, grace_s=NOMINAL_CONTROLLER_POLL_INTERVAL_S,
            probe_interval_s=PROBE_INTERVAL_S,
        )
        self.assertEqual(transitions, [])
        self.assertEqual(censored, [])
        self.assertTrue(any(
            "has no probe delivery bracket" in reason for reason in reasons
        ), reasons)

    def test_switching_run_with_a_censored_tail_transition_collects_ready(self):
        run = m6a1.build_m6a1_run(self.tmp, route_change_times=(45.0, 59.5))
        # Remove the probe replies after 59.5 so the 59.5 application's
        # bracket is truncated by the trial end (the real mock's shape).
        lines = (run / "raw/ping.log").read_text().splitlines()
        kept = [
            line for line in lines
            if not (line.startswith("[") and float(line.split("]")[0][1:]) - ANCHOR_WALL_S > 59.5)
        ]
        (run / "raw/ping.log").write_text("\n".join(kept) + "\n", encoding="utf-8")
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        diagnostics = report["capture"]["m6a1_diagnostics"]
        self.assertEqual(diagnostics["censored_transitions"], ["swap-002"])
        self.assertEqual(
            [t["transition_id"] for t in report["capture"]["transitions"]],
            ["swap-001"],
        )


# ---------------------------------------------------------------------------
# Finding 3: qdisc coverage and recorded capture errors
# ---------------------------------------------------------------------------


def _qdisc_blocks(path: Path) -> list[str]:
    """The '# mono ...' blocks of one qdisc snapshot file."""
    blocks: list[str] = []
    current: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# mono"):
            if current:
                blocks.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    blocks.append("\n".join(current))
    return blocks


class QdiscCoverageTest(FixesTestCase):

    def test_sample_gap_above_one_and_a_half_intervals_blocks(self):
        def mutate(run):
            path = run / "capture/qdisc_s2-s4-egress.json"
            blocks = _qdisc_blocks(path)
            # Drop the block at elapsed 30 s: a 4 s gap > 1.5 x 2 s.
            kept = [b for b in blocks if not b.startswith("# mono 5030.")]
            path.write_text("\n".join(kept) + "\n", encoding="utf-8")

        report, text = self._blocked(mutate)
        self.assertIn("qdisc sample gap 4.0s", text)
        self.assertIn("exceeds 1.5x the declared sample interval 2.0s", text)

    def test_incomplete_trial_coverage_blocks(self):
        def mutate(run):
            path = run / "capture/qdisc_s2-s4-egress.json"
            blocks = _qdisc_blocks(path)
            # Keep samples only up to elapsed 56 s: the trial ran 60 s.
            kept = [b for b in blocks if float(b.split()[2]) - ANCHOR_MONOTONIC_S <= 56.0]
            path.write_text("\n".join(kept) + "\n", encoding="utf-8")

        report, text = self._blocked(mutate)
        self.assertIn("the last qdisc sample is at 56.0s elapsed", text)
        self.assertIn("sample coverage of the trial is incomplete", text)

    def test_non_empty_capture_errors_log_blocks(self):
        def mutate(run):
            (run / "capture/capture_errors.jsonl").write_text(
                json.dumps({
                    "schema": "mapleleaf.capture-error-v1",
                    "stage": "qdisc-sample",
                    "elapsed_s": 5.0,
                    "error": "CaptureError: tc exited with code 2",
                }, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        report, text = self._blocked(mutate)
        self.assertIn("capture/capture_errors.jsonl", text)
        self.assertIn("1 recorded capture failure(s)", text)
        self.assertIn("qdisc-sample", text)

    def test_an_empty_capture_errors_log_does_not_block(self):
        run = self.fixture_copy()
        (run / "capture/capture_errors.jsonl").write_text("", encoding="utf-8")
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])


# ---------------------------------------------------------------------------
# Finding 4: per-interface link-utilisation deltas
# ---------------------------------------------------------------------------


class LinkUtilizationBothEndsTest(unittest.TestCase):

    PHASES = ({"phase_id": "uncongested", "start_s": 0, "end_s": 10},)

    @staticmethod
    def _sample(elapsed_s, interface, tx_bytes, rx_bytes):
        return LinkCounterSample(
            elapsed_s=elapsed_s,
            link_id="s2-s4",
            endpoints=("s2", "s4"),
            interface_name=interface,
            capacity_bps=100_000_000,
            tx_bytes=tx_bytes,
            rx_bytes=rx_bytes,
            tx_packets=0,
            rx_packets=0,
            tx_dropped=0,
            rx_dropped=0,
        )

    def test_both_ends_present_deltas_stay_within_one_interface(self):
        """The counter file may carry BOTH ends of a link: the deltas are
        taken within one canonical interface (the lexically smallest
        switch endpoint's), never across the two ends."""
        both_ends = [
            self._sample(0.0, "s2-eth2", 0, 0),
            self._sample(10.0, "s2-eth2", 1_000, 400),    # s2 -> s4 (forward)
            self._sample(0.0, "s4-eth2", 0, 0),
            self._sample(10.0, "s4-eth2", 300, 1_000),    # s4's view: rx == s2 tx
        ]
        result = metrics.compute_link_utilization(both_ends, self.PHASES)
        stats = result["uncongested"]["s2-s4"]
        # Exactly the canonical interface's (s2-eth2) deltas: no mixed and
        # never negative sums across both ends of the link.
        self.assertEqual(stats["tx_bytes"], 1_000)
        self.assertEqual(stats["rx_bytes"], 400)
        self.assertEqual(stats["tx_dropped"], 0)
        self.assertEqual(stats["rx_dropped"], 0)
        self.assertEqual(stats["throughput_bps"], (1_000 + 400) * 8.0 / 10)

    def test_single_interface_history_is_reproduced_exactly(self):
        """With one interface per link (the historical layout) the result
        equals the historical summary -- and equals what the both-ends
        computation selects."""
        canonical_only = [
            self._sample(0.0, "s2-eth2", 0, 0),
            self._sample(10.0, "s2-eth2", 1_000, 400),
        ]
        single = metrics.compute_link_utilization(canonical_only, self.PHASES)
        both_ends = canonical_only + [
            self._sample(0.0, "s4-eth2", 0, 0),
            self._sample(10.0, "s4-eth2", 300, 1_000),
        ]
        mixed = metrics.compute_link_utilization(both_ends, self.PHASES)
        self.assertEqual(single["uncongested"]["s2-s4"], mixed["uncongested"]["s2-s4"])

    def test_the_missing_canonical_interface_falls_back_deterministically(self):
        """When only the far end was sampled, that interface is used."""
        far_end_only = [
            self._sample(0.0, "s4-eth2", 0, 0),
            self._sample(10.0, "s4-eth2", 300, 1_000),
        ]
        result = metrics.compute_link_utilization(far_end_only, self.PHASES)
        stats = result["uncongested"]["s2-s4"]
        self.assertEqual(stats["tx_bytes"], 300)
        self.assertEqual(stats["rx_bytes"], 1_000)


# ---------------------------------------------------------------------------
# Finding 5: post-end teardown polls are non-blocking notes
# ---------------------------------------------------------------------------


class TeardownPollTest(FixesTestCase):

    @staticmethod
    def _append_polls(run, records):
        path = run / "raw/controller_polls.jsonl"
        existing = [json.loads(line) for line in path.read_text().splitlines()]
        offset = ANCHOR_WALL_S - ANCHOR_MONOTONIC_S
        lines = [json.dumps(r, sort_keys=True) for r in existing]
        previous_mono = existing[-1]["monotonic_s"]
        next_index = existing[-1]["poll_index"] + 1
        for elapsed_s, status, interfaces in records:
            mono = ANCHOR_MONOTONIC_S + elapsed_s
            record = {
                "schema": "mapleleaf.controller-poll-v1",
                "policy_id": existing[0]["policy_id"],
                "poll_index": next_index,
                "monotonic_s": mono,
                "timestamp_s": mono + offset,
                "interval_s": mono - previous_mono,
                "nominal_interval_s": NOMINAL_CONTROLLER_POLL_INTERVAL_S,
                "interfaces_read": sorted(interfaces),
                "status": status,
            }
            lines.append(json.dumps(record, sort_keys=True))
            previous_mono = mono
            next_index += 1
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_post_end_error_gap_and_missing_interfaces_are_teardown_notes(self):
        run = self.fixture_copy()
        self._append_polls(run, [
            (60.5, "error", PLANNED_INTERFACES),
            (63.0, "decided", PLANNED_INTERFACES[:-1]),   # one interface missing
        ])
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        poll = report["capture"]["m6a1_diagnostics"]["controller_poll"]
        notes = poll["teardown_notes"]
        self.assertEqual(len(notes), 3)
        self.assertTrue(any("status 'error' (teardown" in note for note in notes))
        self.assertTrue(any("poll gap 2.5s" in note and "crosses the trial end" in note
                            for note in notes))
        self.assertTrue(any("did not read the planned interfaces" in note
                            for note in notes))

    def test_in_trial_error_polls_still_block(self):
        def mutate(run):
            m5e._edit_jsonl_file(
                run / "raw/controller_polls.jsonl",
                lambda records: [
                    {**record, "status": "error"} if record["poll_index"] == 30 else record
                    for record in records
                ],
            )

        report, text = self._blocked(mutate)
        self.assertIn("has status 'error'; an error poll blocks readiness", text)

    def test_post_end_polls_do_not_rescue_in_trial_coverage(self):
        run = self.fixture_copy()
        # Truncate the in-trial polls at 50 s and append one post-end poll:
        # a teardown poll never fills an in-trial coverage hole.
        m5e._edit_jsonl_file(
            run / "raw/controller_polls.jsonl",
            lambda records: [
                record for record in records
                if record["monotonic_s"] - ANCHOR_MONOTONIC_S <= 50.0
            ],
        )
        self._append_polls(run, [(62.0, "decided", PLANNED_INTERFACES)])
        report = collect(run)
        self.assertFalse(report["ready"])
        self.assertTrue(any(
            "the last in-trial poll is at 50.0s elapsed" in reason
            for reason in report["reasons"]
        ), report["reasons"])


# ---------------------------------------------------------------------------
# Finding 6: probe coverage lost replies are floored at zero
# ---------------------------------------------------------------------------


class ProbeCoverageSurplusTest(FixesTestCase):

    @staticmethod
    def _add_reply_in_phase(run, elapsed_s: float) -> None:
        """Insert one extra probe reply line inside the uncongested phase."""
        lines = (run / "raw/ping.log").read_text(encoding="utf-8").splitlines()
        new_line = (
            f"[{ANCHOR_WALL_S + elapsed_s:.6f}] 64 bytes from 10.10.0.2: "
            f"icmp_seq=99 ttl=64 time=1.050 ms"
        )
        position = next(
            index for index, line in enumerate(lines)
            if line.startswith("[") and float(line.split("]")[0][1:]) - ANCHOR_WALL_S > elapsed_s
        )
        lines.insert(position, new_line)
        (run / "raw/ping.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_forty_one_replies_in_a_twenty_second_window_do_not_block(self):
        run = self.fixture_copy()
        self._add_reply_in_phase(run, 20.25)   # inside [10.0, 30.0)
        report = collect(run)
        self.assertTrue(report["ready"], report["reasons"])
        coverage = report["capture"]["m6a1_diagnostics"]["probe_coverage"]["uncongested"]
        self.assertEqual(coverage["expected_replies"], 40)
        self.assertEqual(coverage["received_replies"], 41)
        self.assertEqual(coverage["lost_replies"], 0)

    def test_the_validator_floors_lost_replies_at_zero(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        document = report["capture"]
        entry = document["m6a1_diagnostics"]["probe_coverage"]["uncongested"]
        entry["received_replies"] = entry["expected_replies"] + 1
        entry["lost_replies"] = 0     # floored: a surplus is not a negative loss
        validate_capture(
            document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
            expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
        )
        entry["lost_replies"] = 5     # a made-up loss is rejected: 5 != max(0, 40-41)
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )
        self.assertIn("max(0, expected 40 minus received 41", str(caught.exception))
        entry["lost_replies"] = -1    # a negative loss is never accepted
        with self.assertRaises(ValueError) as caught:
            validate_capture(
                document, workload=WORKLOAD, required_queue_ids=list(QUEUE_IDS),
                expected_transition_ids=["swap-001", "swap-002"], source_execution_mode=None,
            )
        self.assertIn("must be >= 0", str(caught.exception))


# ---------------------------------------------------------------------------
# Finding 7: the environment snapshot's version and CPU sources
# ---------------------------------------------------------------------------


class EnvironmentSnapshotSourcesTest(unittest.TestCase):

    def test_only_the_four_version_probes_are_configured(self):
        """osken-manager no longer exists in os-ken >= 4 and nproc is not
        needed: neither command is among the snapshot's probes."""
        commands = {tuple(argv) for argv in capture_writer._VERSION_COMMANDS.values()}
        self.assertEqual(commands, {
            ("mn", "--version"),
            ("ovs-vsctl", "--version"),
            ("iperf3", "--version"),
            ("tc", "-V"),
        })
        for argv in commands:
            self.assertNotIn("osken-manager", argv)
            self.assertNotIn("nproc", argv)

    def test_the_cpu_online_list_is_parsed_from_ranges(self):
        self.assertEqual(capture_writer._parse_cpu_online("0-3,5\n"), [0, 1, 2, 3, 5])
        self.assertEqual(capture_writer._parse_cpu_online("2\n"), [2])
        with self.assertRaises(ValueError):
            capture_writer._parse_cpu_online("5-2\n")
        with self.assertRaises(ValueError):
            capture_writer._parse_cpu_online("\n")


# ---------------------------------------------------------------------------
# Finding 8: the v3 JSON Schema is self-contained and consistent
# ---------------------------------------------------------------------------


class V3SchemaConsistencyTest(unittest.TestCase):

    SCHEMA_PATH = REPO / "schemas" / "instrumentation-capture-v3.schema.json"

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(cls.SCHEMA_PATH.read_text(encoding="utf-8"))

    def test_the_schema_is_self_contained_draft_2020_12(self):
        """No $ref composition (the previous allOf $ref v2 was
        unsatisfiable with v2's additionalProperties:false and schema
        const); a v3 document validates against this schema alone."""
        self.assertEqual(self.schema["$schema"],
                         "https://json-schema.org/draft/2020-12/schema")
        self.assertNotIn("$ref", json.dumps(self.schema))
        self.assertEqual(self.schema["properties"]["schema"]["const"],
                         "mapleleaf.instrumentation-capture-v3")

    def test_top_level_keys_match_the_validator(self):
        document_keys = set(measurement_evidence._DOCUMENT_KEYS_V3)
        # fixture_marker is the one key whose PRESENCE is governed by the
        # provenance rules (the allOf if/then), exactly as in the v2
        # schema: it is a declared property but not unconditionally
        # required.
        self.assertEqual(set(self.schema["properties"]), document_keys)
        self.assertEqual(set(self.schema["required"]),
                         document_keys - {"fixture_marker"})
        diagnostics = self.schema["properties"]["m6a1_diagnostics"]
        self.assertEqual(set(diagnostics["required"]),
                         set(measurement_evidence._M6A1_KEYS))
        self.assertEqual(set(diagnostics["properties"]),
                         set(measurement_evidence._M6A1_KEYS))

    def test_nested_key_sets_match_the_validator(self):
        diagnostics = self.schema["properties"]["m6a1_diagnostics"]
        poll = diagnostics["properties"]["controller_poll"]
        poll_required = poll["oneOf"][1]["required"]
        self.assertEqual(set(poll_required),
                         set(measurement_evidence._POLL_SUMMARY_KEYS))
        coverage = diagnostics["properties"]["probe_coverage"]
        self.assertEqual(
            set(coverage["additionalProperties"]["required"]),
            set(measurement_evidence._PROBE_COVERAGE_KEYS),
        )
        asymmetry = diagnostics["properties"]["reverse_path_asymmetry"]
        self.assertEqual(
            set(asymmetry["additionalProperties"]["required"]),
            set(measurement_evidence._REVERSE_ASYMMETRY_KEYS),
        )
        cpu = diagnostics["properties"]["controller_cpu"]
        self.assertEqual(set(cpu["oneOf"][1]["required"]),
                         set(measurement_evidence._CONTROLLER_CPU_KEYS))
        transitions = self.schema["properties"]["transitions"]
        self.assertEqual(set(transitions["items"]["required"]),
                         set(measurement_evidence._TRANSITION_KEYS))
        queues = self.schema["properties"]["queue_capture"]["properties"]["queues"]
        self.assertEqual(set(queues["items"]["required"]),
                         set(measurement_evidence._QUEUE_KEYS))

    def test_the_collected_fixture_capture_validates_when_jsonschema_is_available(self):
        try:
            import jsonschema  # noqa: F401
        except ImportError:
            self.skipTest("jsonschema is not installed; structural consistency is covered")
        import jsonschema

        report = collect_capture(FIXTURE_RUN_DIR, source_execution_mode="live-mininet")
        self.assertTrue(report["ready"], report["reasons"])
        jsonschema.validate(report["capture"], self.schema)


# ---------------------------------------------------------------------------
# Finding 9: the validator summary keeps the fixture marker for v3
# ---------------------------------------------------------------------------


class V3SummaryFixtureMarkerTest(unittest.TestCase):

    def test_synthetic_v3_summary_carries_the_fixture_marker(self):
        report = collect_capture(FIXTURE_RUN_DIR, source_execution_mode="live-mininet")
        self.assertTrue(report["ready"], report["reasons"])
        self.assertEqual(report["capture"]["schema"],
                         "mapleleaf.instrumentation-capture-v3")
        self.assertEqual(report["capture"]["fixture_marker"], "capture/FIXTURE")
        self.assertEqual(report["validation"]["fixture_marker"], "capture/FIXTURE")


# ---------------------------------------------------------------------------
# Finding 10: reverse-path asymmetry and the controller CPU record
# ---------------------------------------------------------------------------


class ReversePathAsymmetryTest(FixesTestCase):

    @staticmethod
    def _expected_volumes(run, phase):
        """The forward/reverse access-link byte volumes, computed directly
        from the fixture's cumulative counters (the diagnostic's rule)."""
        samples: dict[str, list] = {"s1-eth1": [], "s4-eth1": []}
        for line in (run / "raw/link_counters.jsonl").read_text().splitlines():
            record = json.loads(line)
            if record["interface_name"] in samples:
                samples[record["interface_name"]].append(record)
        forward = reverse = 0
        for name, series in samples.items():
            series.sort(key=lambda r: r["elapsed_s"])
            baseline = next(r for r in series if r["elapsed_s"] >= phase["start_s"])
            end = next(r for r in series if r["elapsed_s"] >= phase["end_s"])
            # s1-eth1 is the source host's access link (forward = rx on the
            # switch); s4-eth1 is the destination's (forward = tx).
            forward_field = "rx_bytes" if name == "s1-eth1" else "tx_bytes"
            reverse_field = "tx_bytes" if name == "s1-eth1" else "rx_bytes"
            forward += end[forward_field] - baseline[forward_field]
            reverse += end[reverse_field] - baseline[reverse_field]
        return forward, reverse

    def test_per_phase_forward_and_reverse_volumes_are_recorded(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        asymmetry = report["capture"]["m6a1_diagnostics"]["reverse_path_asymmetry"]
        self.assertEqual(sorted(asymmetry), ["congested", "uncongested"])
        for phase in WORKLOAD["phases"]:
            forward, reverse = self._expected_volumes(FIXTURE_RUN_DIR, phase)
            entry = asymmetry[phase["phase_id"]]
            self.assertEqual(entry["forward_bytes"], forward)
            self.assertEqual(entry["reverse_bytes"], reverse)
            self.assertEqual(
                entry["reverse_forward_ratio"],
                reverse / forward if forward else None,
            )

    def test_missing_access_link_telemetry_blocks_the_diagnostic(self):
        """The asymmetry diagnostic blocks when its inputs are missing:
        no counters on one of the data path's access links, and no
        counter pair inside a phase window.  (Unit level: through the
        full collector the generic planned-interface telemetry check
        already blocks the same run directory.)"""
        from mapleleaf.measurement_collection import _reverse_path_asymmetry

        def counter(elapsed, interface, endpoints, tx, rx):
            return LinkCounterSample(
                elapsed_s=elapsed, link_id="-".join(endpoints), endpoints=endpoints,
                interface_name=interface, capacity_bps=100_000_000,
                tx_bytes=tx, rx_bytes=rx, tx_packets=0, rx_packets=0,
                tx_dropped=0, rx_dropped=0,
            )

        phases = [{"phase_id": "uncongested", "start_s": 10.0, "end_s": 30.0}]
        managed = {"s1", "s2", "s3", "s4"}
        route = ["h1", "s1", "s2", "s4", "h2"]
        # Only the source access link is sampled: the destination side is
        # missing and the diagnostic blocks on its missing inputs.
        reasons: list[str] = []
        _reverse_path_asymmetry(
            [counter(0.0, "s1-eth1", ("h1", "s1"), 0, 0),
             counter(10.0, "s1-eth1", ("h1", "s1"), 100, 5),
             counter(30.0, "s1-eth1", ("h1", "s1"), 200, 10)],
            phases, managed_switches=managed, expected_route=route,
            reasons=reasons,
        )
        self.assertTrue(any(
            "'h2' access link" in reason
            and "requires rx_bytes and tx_bytes on both access links" in reason
            for reason in reasons
        ), reasons)
        # No counter pair inside the phase window (one sample only):
        reasons = []
        _reverse_path_asymmetry(
            [counter(0.0, "s1-eth1", ("h1", "s1"), 0, 0),
             counter(0.0, "s4-eth1", ("h2", "s4"), 0, 0)],
            phases, managed_switches=managed, expected_route=route,
            reasons=reasons,
        )
        self.assertTrue(any(
            "no counter pair inside phase 'uncongested'" in reason
            for reason in reasons
        ), reasons)


class ControllerCpuTest(FixesTestCase):

    def test_present_record_reports_cpu_seconds_and_fraction(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], report["reasons"])
        cpu = report["capture"]["m6a1_diagnostics"]["controller_cpu"]
        self.assertEqual(cpu["cpu_seconds"], 12.0)
        self.assertEqual(cpu["elapsed_s"], 60.0)
        self.assertEqual(cpu["cpu_fraction"], 0.2)

    def test_absence_blocks_only_a_live_mininet_capture(self):
        run = self.fixture_copy()
        (run / "capture/controller_cpu.json").unlink()
        blocked = collect(run, mode="live-mininet")
        self.assertFalse(blocked["ready"])
        self.assertTrue(any(
            "missing: capture/controller_cpu.json" in reason
            for reason in blocked["reasons"]
        ), blocked["reasons"])
        # The same directory as an offline run: the record is optional and
        # the diagnostic is null (the summary's execution mode is patched
        # to match the stated offline source mode).
        summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        summary["execution_mode"] = "offline-dry-run"
        (run / "summary.json").write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        offline = collect(run, mode="offline-dry-run")
        self.assertTrue(offline["ready"], offline["reasons"])
        self.assertIsNone(
            offline["capture"]["m6a1_diagnostics"]["controller_cpu"]
        )

    def test_malformed_records_block_with_explicit_reasons(self):
        for mutate_document, expected in (
            (lambda d: d.update({"utime_ticks_end": d["utime_ticks_start"] - 1}),
             "utime_ticks_end precedes utime_ticks_start"),
            (lambda d: d.update({"monotonic_end_s": d["monotonic_start_s"]}),
             "monotonic_end_s must be after monotonic_start_s"),
            (lambda d: d.update({"schema": "mapleleaf.controller-cpu-v2"}),
             "schema must be 'mapleleaf.controller-cpu-v1'"),
            (lambda d: d.pop("pid"),
             "must have exactly the keys"),
        ):
            with self.subTest(expected=expected):
                document = m6a1._controller_cpu_document()
                mutate_document(document)
                with self.assertRaises(ValueError) as caught:
                    parse_controller_cpu_record(document)
                self.assertIn(expected, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
