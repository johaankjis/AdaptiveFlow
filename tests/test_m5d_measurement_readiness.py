"""M5D: focused extensions of the offline synthetic measurement validation.

This file owns the M5D test surface only and changes no production code.
It reuses the mature milestone fixtures -- the M5C synthetic capture
(``test_m5c_measurement_evidence._synthetic_capture``) and the M5B audit
run directories (``test_m5b_measurement_audit`` over
``comparative_fixtures``) -- and adds focused cases for coverage gaps the
existing suites leave open:

* clock alignment: a producer that writes wall-epoch numbers into
  monotonic fields must be rejected class by class, never repaired (no
  cross-scale conversion, no origin inference), and queue phase coverage
  is measured against the monotonic anchor with inclusive boundaries;
* transition record semantics: rule application completes strictly
  before trial end, and ``packet_delivery_gap_ms`` follows the delivery
  bracket, not the application moment (it is not an install latency);
* receiver stats/denominators: a fully reordered flow is legal, the
  aggregate reordering percentage stays packet-weighted, one positive
  flow can carry a phase denominator, and the audit's registered
  per-flow receiver loss aggregate stays the unweighted arithmetic mean;
* queue evidence: an occupancy gap of exactly twice the declared
  interval, backlog exactly at the declared netem limit, and any
  document order of the queue records are accepted;
* missing and incomplete captures: the capture CLI reports missing,
  malformed and internally incomplete documents on exit 2, writing
  nothing and keeping stdout empty;
* a healthy zero-switch trial: a complete capture with an empty
  transition plan and no mid-trial route operations validates (the CLI
  omits ``--transition-id``), and a healthy audited zero-switch reactive
  trial verifies zero route changes while staying blocked at the gate;
* failed execution / explicit blocked audit: unverified policy execution
  and an unclean teardown each block the trial check and readiness, and
  a complete live-labelled synthetic run still exits 2 at the readiness
  gate.

The milestone distinction stays explicit: a synthetic capture that
validates is labelled ``"synthetic"`` and passing its schema and semantic
checks never makes a file live measurement evidence.  The historical
readiness gate remains blocked (``audit_m5b.py`` exit 2) even when every
auditable check verifies and a contract-valid capture document sits in
the run directory.  Integration with a future live collector, AdaptiveFlow
arm capture paths, and operator-led Ubuntu validation remain
intentionally pending.

Safety framing (unchanged from the earlier milestones): every fixture
here is SYNTHETIC and generated locally in per-test temporary
directories; no historical artifact is read, copied or modified (the
original recorded bytes stay byte-for-byte); the audits are read-only;
nothing starts a controller, Mininet process, network or physical
interface; the standard library is the only dependency.  Run offline
from the repository root:

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
# Allow this file to run standalone as well as under unittest discovery.
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from mapleleaf.emulation_contracts import (  # noqa: E402
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.measurement_audit import audit_trial  # noqa: E402
from mapleleaf.measurement_evidence import validate_capture  # noqa: E402

# Mature M5B audit fixtures and contract helpers (same milestone family).
from test_m5b_measurement_audit import (  # noqa: E402
    ALWAYS_UNAVAILABLE,
    TOPOLOGY,
    assert_audit_contract,
    assert_unavailable,
    build_conventional_run,
    build_reactive_run,
    edit_summary,
    snapshot_tree,
    write_valid_manifest,
)
# Mature M5C synthetic capture fixture and its public plan constants.
from test_m5c_measurement_evidence import (  # noqa: E402
    ANCHOR_MONOTONIC_S,
    ANCHOR_WALL_S,
    EXPECTED_TRANSITION_IDS,
    REQUIRED_QUEUE_IDS,
    WORKLOAD,
    _synthetic_capture,
)

TRIAL_DURATION_S = WORKLOAD["trial_duration_s"]


def _validate(document, *, workload=WORKLOAD, required_queue_ids=REQUIRED_QUEUE_IDS,
              expected_transition_ids=EXPECTED_TRANSITION_IDS):
    """Validate one synthetic capture exactly as the public contract spells it."""
    return validate_capture(
        document,
        workload=workload,
        required_queue_ids=required_queue_ids,
        expected_transition_ids=expected_transition_ids,
    )


def _write_capture_pair(root, capture):
    """Write one synthetic capture and its matching workload under ``root``."""
    workload_path = Path(root) / "workload.json"
    capture_path = Path(root) / "capture.json"
    workload_path.write_text(json.dumps(WORKLOAD), encoding="utf-8")
    capture_path.write_text(json.dumps(capture), encoding="utf-8")
    return capture_path, workload_path


def _run_capture_cli(capture_path, workload_path, *, queue_ids=REQUIRED_QUEUE_IDS,
                     transition_ids=()):
    """Run the offline capture validator CLI in a subprocess (no network)."""
    command = [
        sys.executable, "-B", str(REPO / "scripts" / "validate_m5c_capture.py"),
        str(capture_path), "--workload", str(workload_path),
    ]
    for queue_id in queue_ids:
        command.extend(("--queue-id", queue_id))
    for transition_id in transition_ids:
        command.extend(("--transition-id", transition_id))
    return subprocess.run(command, cwd=REPO, capture_output=True, text=True, check=False)


def _write_wall_epoch_values_into_monotonic_fields(capture, section):
    """Simulate a producer mistake: wall-epoch numbers in monotonic fields.

    The validator must reject the section, never convert between the wall
    and monotonic scales or infer an origin.
    """
    if section == "queue_capture":
        for queue in capture["queue_capture"]["queues"]:
            for sample in queue["occupancy_samples"]:
                sample["monotonic_s"] = ANCHOR_WALL_S + (
                    sample["monotonic_s"] - ANCHOR_MONOTONIC_S)
    elif section == "transitions":
        for transition in capture["transitions"]:
            for key in ("last_delivery_before_monotonic_s", "rule_applied_monotonic_s",
                        "first_delivery_after_monotonic_s"):
                transition[key] = ANCHOR_WALL_S + (transition[key] - ANCHOR_MONOTONIC_S)
    elif section == "route_rule_events":
        for event in capture["route_rule_events"]:
            event["monotonic_s"] = ANCHOR_WALL_S + (
                event["monotonic_s"] - ANCHOR_MONOTONIC_S)
    else:
        raise ValueError(f"unknown capture section {section!r}")


def _respan_queue_samples(capture, first_rel_s, *, step_s=2.0, last_rel_s=60.0):
    """Rewrite every queue's occupancy samples to span
    ``[first_rel_s, last_rel_s]`` seconds after the monotonic anchor
    (flat zero backlog, strictly chronological ``step_s`` cadence)."""
    for queue in capture["queue_capture"]["queues"]:
        samples = []
        rel_s = float(first_rel_s)
        while rel_s <= last_rel_s + 1e-9:
            samples.append({
                "monotonic_s": ANCHOR_MONOTONIC_S + rel_s,
                "backlog_bytes": 0,
                "backlog_packets": 0,
            })
            rel_s += step_s
        queue["occupancy_samples"] = samples


def _zero_switch_capture():
    """A complete, healthy zero-switch dynamic trial.

    No transitions and no mid-trial route operations: initial route
    installs, one mid-trial table-miss, teardown route removals and one
    ``other`` entry.  Probes, queues and receiver counts stay healthy.
    """
    capture = _synthetic_capture()
    capture["transitions"] = []
    capture["route_rule_events"] = [
        {"monotonic_s": ANCHOR_MONOTONIC_S - 2.0, "event_type": "route-add"},
        {"monotonic_s": ANCHOR_MONOTONIC_S, "event_type": "route-add"},
        {"monotonic_s": ANCHOR_MONOTONIC_S + 45.3, "event_type": "table-miss"},
        {"monotonic_s": ANCHOR_MONOTONIC_S + 61.0, "event_type": "route-remove"},
        {"monotonic_s": ANCHOR_MONOTONIC_S + 62.0, "event_type": "route-remove"},
        {"monotonic_s": ANCHOR_MONOTONIC_S + 62.5, "event_type": "other"},
    ]
    return capture


#: Distinct synthetic per-flow receiver loss percentages.  The registered
#: aggregate is the unweighted arithmetic mean of the per-flow values.
LOSS_BY_PHASE_FLOW = {
    "uncongested": {"f1": 0.4, "f2": 0.5, "f3": 0.6, "f4": 0.7},   # mean 0.55
    "congested": {"f1": 10.0, "f2": 12.0, "f3": 14.0, "f4": 16.0},  # mean 13.0
}


class M5DTestCase(unittest.TestCase):
    """Per-test temporary root; every fixture written here is synthetic."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m5d-measurement-readiness-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


# ---------------------------------------------------------------------------
# Clock alignment (capture): no cross-scale conversion, anchor-relative
# inclusive coverage boundaries.
# ---------------------------------------------------------------------------


class CaptureClockAlignmentTest(M5DTestCase):
    """Gaps: cross-scale timestamps and anchor-relative coverage boundaries.

    The wall and monotonic anchors are the only time origins and are never
    converted into each other.  Wall-epoch numbers written into monotonic
    fields are rejected per evidence class: queue samples fail
    anchor-relative phase coverage, transitions fail the trial window, and
    route events lose their initial stage.  The queue coverage window
    itself is inclusive at both ends, measured relative to the anchor.
    """

    def test_wall_epoch_values_in_monotonic_fields_are_rejected_not_converted(self):
        for section, fragment in (
            ("queue_capture", "does not cover phase"),
            ("transitions", "outside the trial"),
            ("route_rule_events", "initial route-carrying route-add"),
        ):
            with self.subTest(section=section):
                capture = _synthetic_capture()
                _write_wall_epoch_values_into_monotonic_fields(capture, section)
                with self.assertRaises(ValueError) as caught:
                    _validate(capture)
                self.assertIn(fragment, str(caught.exception))

    def test_queue_phase_coverage_is_anchor_relative_and_inclusive(self):
        # A span that starts exactly at the first phase window start and
        # ends exactly at the trial end covers every phase (inclusive).
        capture = _synthetic_capture()
        _respan_queue_samples(capture, first_rel_s=10.0)
        summary = _validate(capture)
        counts = summary["diagnostics"]["queue_occupancy"]["occupancy_sample_counts"]
        self.assertEqual(counts, {"s2-s4-egress": 26, "s3-s4-egress": 26})

        # One second later the span misses the uncongested window start.
        capture = _synthetic_capture()
        _respan_queue_samples(capture, first_rel_s=11.0)
        with self.assertRaises(ValueError) as caught:
            _validate(capture)
        self.assertIn("does not cover phase", str(caught.exception))
        self.assertIn("uncongested", str(caught.exception))


# ---------------------------------------------------------------------------
# Transition record semantics (capture): strict trial window, bracket gap.
# ---------------------------------------------------------------------------


class TransitionRecordSemanticsTest(M5DTestCase):
    """Gaps: trial-window strictness and the bracket-based delivery gap.

    Rule application must complete strictly before trial end: a swap
    attempted at the boundary is not auditable as mid-trial.  The packet
    delivery gap measures the delivery bracket (last delivery before the
    application to the first delivery after it), so moving the application
    moment inside the bracket cannot change the recorded gap -- the
    transition record is not an install latency.
    """

    def test_rule_application_at_the_trial_boundary_is_rejected(self):
        # Applied exactly at trial end: rejected.
        capture = _synthetic_capture()
        transition = capture["transitions"][0]
        transition["last_delivery_before_monotonic_s"] = ANCHOR_MONOTONIC_S + 59.0
        transition["rule_applied_monotonic_s"] = ANCHOR_MONOTONIC_S + TRIAL_DURATION_S
        transition["first_delivery_after_monotonic_s"] = ANCHOR_MONOTONIC_S + 60.5
        transition["packet_delivery_gap_ms"] = 1500.0
        with self.assertRaises(ValueError) as caught:
            _validate(capture)
        self.assertIn("outside the trial", str(caught.exception))

        # Applied just before trial end: valid, with the recomputed gap.
        capture = _synthetic_capture()
        transition = capture["transitions"][0]
        transition["last_delivery_before_monotonic_s"] = ANCHOR_MONOTONIC_S + 59.0
        transition["rule_applied_monotonic_s"] = ANCHOR_MONOTONIC_S + 59.999
        transition["first_delivery_after_monotonic_s"] = ANCHOR_MONOTONIC_S + 60.4
        transition["packet_delivery_gap_ms"] = 1400.0
        summary = _validate(capture)
        self.assertEqual(
            summary["diagnostics"]["transition_packet_delivery_gap"]["packet_delivery_gap_ms"],
            {"swap-001": 1400.0, "swap-002": 1000.0},
        )

    def test_delivery_gap_follows_the_bracket_not_the_application_moment(self):
        baseline = _validate(_synthetic_capture())["diagnostics"][
            "transition_packet_delivery_gap"]
        # Move the application moment inside the (44.0, 45.5) bracket: the
        # recorded delivery gap cannot change with it.
        capture = _synthetic_capture()
        capture["transitions"][0]["rule_applied_monotonic_s"] = ANCHOR_MONOTONIC_S + 44.25
        summary = _validate(capture)
        self.assertEqual(
            summary["diagnostics"]["transition_packet_delivery_gap"], baseline)


# ---------------------------------------------------------------------------
# Receiver stats and denominators (capture): per-flow boundaries, the
# packet-weighted aggregate, and single-flow phase denominators.
# ---------------------------------------------------------------------------


class ReceiverDenominatorTest(M5DTestCase):
    """Gaps: reordering boundaries, weighting and phase denominators.

    A flow may be fully reordered (``out_of_order == received``); the
    phase percentage must remain the packet-weighted aggregate ratio, not
    an unweighted per-flow mean.  The aggregated received denominator may
    come from a single positive flow while the other planned flows carry
    explicit zeros.  The diagnostics echo the denominator per phase.
    """

    @staticmethod
    def _fully_reordered_congested_flows(capture):
        flows = capture["reordering_by_phase"]["congested"]["flows"]
        flows["f1"] = {"received_packets": 1000, "out_of_order_packets": 1000}
        flows["f2"] = {"received_packets": 500, "out_of_order_packets": 0}
        # f3 (300/12) and f4 (200/8) stay: sum(out) = 1020 of 2000 received.

    def test_fully_reordered_flow_keeps_the_packet_weighted_ratio(self):
        capture = _synthetic_capture()
        self._fully_reordered_congested_flows(capture)
        capture["reordering_by_phase"]["congested"]["out_of_order_pct"] = 51.0
        summary = _validate(capture)
        reordering = summary["diagnostics"]["packet_reordering"]
        self.assertEqual(reordering["phase_out_of_order_pct"]["congested"], 51.0)
        self.assertEqual(reordering["phase_received_packets"]["congested"], 2000)

        # The unweighted per-flow mean (100 + 0 + 4 + 4) / 4 = 27.0 is a
        # different statistic and must stay rejected.
        capture = _synthetic_capture()
        self._fully_reordered_congested_flows(capture)
        capture["reordering_by_phase"]["congested"]["out_of_order_pct"] = 27.0
        with self.assertRaises(ValueError) as caught:
            _validate(capture)
        self.assertIn("unweighted", str(caught.exception))

    def test_one_positive_flow_can_carry_the_phase_denominator(self):
        capture = _synthetic_capture()
        flows = capture["reordering_by_phase"]["congested"]["flows"]
        flows["f1"] = {"received_packets": 400, "out_of_order_packets": 10}
        for flow_id in ("f2", "f3", "f4"):
            flows[flow_id] = {"received_packets": 0, "out_of_order_packets": 0}
        capture["reordering_by_phase"]["congested"]["out_of_order_pct"] = 2.5
        summary = _validate(capture)
        reordering = summary["diagnostics"]["packet_reordering"]
        self.assertEqual(reordering["phase_received_packets"]["congested"], 400)
        self.assertEqual(reordering["phase_out_of_order_pct"]["congested"], 2.5)


# ---------------------------------------------------------------------------
# Queue evidence (capture): exact interval and limit boundaries; free order.
# ---------------------------------------------------------------------------


class QueueEvidenceTest(M5DTestCase):
    """Gaps: exact boundary values and document record order.

    An occupancy gap of exactly twice the declared sample interval is
    within the bound; backlog exactly at the declared netem limit fits the
    queue; and queue records are keyed by identity, so their document list
    order is free while the diagnostics report sorted ids.
    """

    def test_gap_exactly_twice_the_sample_interval_is_accepted(self):
        capture = _synthetic_capture()
        for queue in capture["queue_capture"]["queues"]:
            queue["occupancy_samples"] = queue["occupancy_samples"][::2]  # 4 s gaps
        summary = _validate(capture)
        counts = summary["diagnostics"]["queue_occupancy"]["occupancy_sample_counts"]
        self.assertEqual(counts, {"s2-s4-egress": 16, "s3-s4-egress": 16})

        # One 8 s gap is above twice the declared 2 s interval.
        capture = _synthetic_capture()
        for queue in capture["queue_capture"]["queues"]:
            queue["occupancy_samples"] = queue["occupancy_samples"][::2]
            del queue["occupancy_samples"][5]  # removes the 20 s sample
        with self.assertRaises(ValueError) as caught:
            _validate(capture)
        self.assertIn("exceeds twice", str(caught.exception))

    def test_backlog_exactly_at_the_netem_limit_is_accepted(self):
        capture = _synthetic_capture()
        queue = capture["queue_capture"]["queues"][0]
        sample = queue["occupancy_samples"][0]
        sample["backlog_packets"] = queue["netem_limit_packets"]
        sample["backlog_bytes"] = queue["netem_limit_packets"] * 1024
        summary = _validate(capture)
        self.assertTrue(summary["valid"])

    def test_queue_records_may_appear_in_any_document_order(self):
        capture = _synthetic_capture()
        capture["queue_capture"]["queues"].reverse()
        summary = _validate(capture)
        occupancy = summary["diagnostics"]["queue_occupancy"]
        self.assertEqual(occupancy["queue_ids"], ["s2-s4-egress", "s3-s4-egress"])
        self.assertEqual(
            occupancy["occupancy_sample_counts"],
            {"s2-s4-egress": 31, "s3-s4-egress": 31},
        )


# ---------------------------------------------------------------------------
# A healthy zero-switch trial (capture and CLI).
# ---------------------------------------------------------------------------


class ZeroSwitchCaptureTest(M5DTestCase):
    """Gap: a complete healthy zero-switch dynamic trial.

    The documented CLI contract: omit every ``--transition-id`` for a
    complete, healthy zero-switch fixture.  Such a trial still installs
    its initial routes, may log table-miss noise mid-trial, and tears its
    routes down afterwards; it records no transitions and no mid-trial
    route operations.
    """

    def test_zero_switch_capture_validates_with_an_empty_transition_plan(self):
        summary = _validate(_zero_switch_capture(), expected_transition_ids=())
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertEqual(
            summary["diagnostics"]["transition_packet_delivery_gap"],
            {"transition_ids": [], "packet_delivery_gap_ms": {}},
        )
        self.assertEqual(
            summary["diagnostics"]["route_rule_events"],
            {
                "event_count": 6,
                "stage_counts": {"initial": 2, "mid-trial": 1, "teardown": 3},
                "route_carrying_counts_by_stage": {
                    "initial": 2, "mid-trial": 0, "teardown": 2},
                "entry_kind_counts": {
                    "route-carrying": 4, "table-miss": 1, "other": 1},
            },
        )
        # The healthy receiver-side evidence is unchanged by zero switches.
        self.assertEqual(
            summary["diagnostics"]["probe_rtt"]["phase_sample_counts"],
            {"uncongested": 10, "congested": 10},
        )
        self.assertEqual(
            summary["diagnostics"]["packet_reordering"]["phase_out_of_order_pct"],
            {"uncongested": 0.0, "congested": 6.0},
        )

    def test_zero_switch_cli_omits_transition_flags_and_stays_synthetic(self):
        capture_path, workload_path = _write_capture_pair(self.tmp, _zero_switch_capture())
        result = _run_capture_cli(capture_path, workload_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["valid"])
        self.assertEqual(report["metrics_label"], "synthetic")
        self.assertEqual(
            report["diagnostics"]["transition_packet_delivery_gap"]["transition_ids"], [])

        # A capture that does record transitions cannot pass an empty plan.
        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        result = _run_capture_cli(capture_path, workload_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("unexpected", result.stderr)


# ---------------------------------------------------------------------------
# Missing and incomplete captures (capture CLI).
# ---------------------------------------------------------------------------


class MissingIncompleteCaptureCLITest(M5DTestCase):
    """Gap: the capture CLI on missing, malformed and incomplete inputs.

    ``validate_m5c_capture.py`` reports every failure on exit 2 with a
    contextual ``error:`` line on stderr, writes nothing, and keeps stdout
    empty (the diagnostic report is printed only on success).
    """

    def test_missing_capture_and_workload_files_exit_two(self):
        workload_path = self.tmp / "workload.json"
        workload_path.write_text(json.dumps(WORKLOAD), encoding="utf-8")
        result = _run_capture_cli(self.tmp / "absent-capture.json", workload_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("error:", result.stderr)

        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        result = _run_capture_cli(capture_path, self.tmp / "absent-workload.json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("error:", result.stderr)

    def test_malformed_capture_json_exits_two(self):
        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        capture_path.write_text("{ broken", encoding="utf-8")
        result = _run_capture_cli(capture_path, workload_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("error:", result.stderr)

    def test_incomplete_capture_missing_a_required_block_exits_two(self):
        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        document = json.loads(capture_path.read_text(encoding="utf-8"))
        del document["reordering_by_phase"]
        capture_path.write_text(json.dumps(document), encoding="utf-8")
        result = _run_capture_cli(capture_path, workload_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("missing required key", result.stderr)
        self.assertIn("reordering_by_phase", result.stderr)

    def test_capture_with_no_probe_replies_exits_two(self):
        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        document = json.loads(capture_path.read_text(encoding="utf-8"))
        document["probe_observations"] = []
        capture_path.write_text(json.dumps(document), encoding="utf-8")
        result = _run_capture_cli(capture_path, workload_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("no probe reply", result.stderr)
        self.assertIn("uncongested", result.stderr)

    def test_missing_queue_plan_argument_exits_two(self):
        capture_path, workload_path = _write_capture_pair(self.tmp, _synthetic_capture())
        result = _run_capture_cli(capture_path, workload_path, queue_ids=())
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("--queue-id", result.stderr)
        self.assertIn("required", result.stderr)


# ---------------------------------------------------------------------------
# Audit receiver stats: the registered per-flow loss aggregate.
# ---------------------------------------------------------------------------


class AuditReceiverStatsTest(M5DTestCase):
    """Gap: the audit's registered per-flow receiver loss aggregate.

    The registered loss aggregate is the arithmetic mean of per-flow
    receiver percentages.  Any other aggregate value -- for example a
    pooled, packet-weighted style statistic (the convention the capture
    contract requires for reordering) -- is a different quantity and
    cannot pass the audit's loss aggregate check.
    """

    def _write_distinct_flow_loss(self, run):
        """Give every (phase, flow) a distinct receiver loss percentage,
        aligned across the summary and the raw iperf3 reports."""

        def apply(summary):
            for phase_id, flows in LOSS_BY_PHASE_FLOW.items():
                entry = summary["phases"][phase_id]
                for flow in entry["flows"]:
                    flow["loss_pct"] = flows[flow["flow_id"]]
                entry["aggregate"]["loss_pct"] = sum(flows.values()) / len(flows)

        edit_summary(run, apply)
        for phase_id, flows in LOSS_BY_PHASE_FLOW.items():
            for flow_id, loss_pct in flows.items():
                path = Path(run) / "raw" / f"iperf3_{phase_id}_{flow_id}.json"
                report = json.loads(path.read_text(encoding="utf-8"))
                for block in ("sum", "sum_received"):
                    if isinstance(report["end"].get(block), dict):
                        report["end"][block]["lost_percent"] = loss_pct
                path.write_text(json.dumps(report) + "\n", encoding="utf-8")

    def test_distinct_per_flow_loss_verifies_only_the_registered_mean(self):
        run = build_conventional_run(self, run_id="m5d-loss-agg-001")
        self._write_distinct_flow_loss(run)
        write_valid_manifest(run, policy_id=ROUTING_POLICY_CONVENTIONAL,
                             observed_route_changes=0)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")

        # A different plausible aggregate (a pooled style value) cannot
        # pass: only the recomputed unweighted per-flow mean verifies.
        edit_summary(run, lambda doc: doc["phases"]["uncongested"]["aggregate"].update(
            loss_pct=0.6))
        write_valid_manifest(run, policy_id=ROUTING_POLICY_CONVENTIONAL,
                             observed_route_changes=0)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["packet_loss"]["status"], "invalid")
        self.assertIn("packet_loss", result["checks"]["packet_loss"]["detail"])
        self.assertIs(result["ready"], False)


# ---------------------------------------------------------------------------
# Audit trial semantics: healthy zero-switch vs failed execution.
# ---------------------------------------------------------------------------


class TrialExecutionAuditTest(M5DTestCase):
    """Gaps: a recorded healthy zero-switch execution and failed execution.

    The trial check verifies a *recorded healthy* execution: a zero-switch
    reactive trial with a complete decision log and verified execution
    verifies zero route changes, while unverified execution and an
    unclean teardown each block the trial check and overall readiness.
    """

    def test_healthy_zero_switch_reactive_trial_verifies_zero_route_changes(self):
        run = build_reactive_run(self, run_id="m5d-zero-switch-101", route_change_times=())
        # The fixture's historical recorder marks a zero-switch reactive
        # trial unverified (it required at least one switch).  A healthy
        # zero-switch dynamic trial records verified execution with zero
        # switches and a complete decision log.
        edit_summary(run, lambda doc: doc["policy_execution"].update(execution_verified=True))
        write_valid_manifest(run, policy_id=ROUTING_POLICY_REACTIVE,
                            observed_route_changes=0)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        self.assertEqual(result["registered_arm"], "reactive")
        self.assertEqual(result["checks"]["trial"]["status"], "verified")
        self.assertEqual(result["checks"]["route_changes"]["status"], "verified")
        self.assertIn("0 logged route changes",
                      result["checks"]["route_changes"]["detail"])
        self.assertEqual(result["checks"]["flow_mods"]["status"], "verified")
        # The overall gate stays blocked: RTT lacks a shared run-start
        # anchor and the four instrumentation captures stay unavailable.
        self.assertEqual(result["checks"]["rtt"]["status"], "unverified")
        assert_unavailable(self, result)
        self.assertIs(result["ready"], False)

    def test_unverified_policy_execution_blocks_the_trial_check(self):
        run = build_reactive_run(self, run_id="m5d-failed-exec-001")
        edit_summary(run, lambda doc: doc["policy_execution"].update(execution_verified=False))
        write_valid_manifest(run, policy_id=ROUTING_POLICY_REACTIVE,
                            observed_route_changes=3, execution_verified=False)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        trial = result["checks"]["trial"]
        self.assertEqual(trial["status"], "unverified")
        self.assertIn("verified policy execution", trial["detail"])
        # Identity and fingerprints stay consistent, so the manifest itself
        # verifies; the failed execution is isolated at the trial check.
        self.assertEqual(result["checks"]["manifest"]["status"], "verified")
        self.assertEqual(result["checks"]["route_changes"]["status"], "verified")
        self.assertIs(result["ready"], False)

    def test_unclean_teardown_marks_the_trial_invalid(self):
        run = build_conventional_run(self, run_id="m5d-teardown-001")
        edit_summary(run, lambda doc: doc["teardown"].update(
            clean=False, leftover_bridges=["mininet-ovs-br0"],
            leftover_interfaces=["s1-eth1"]))
        write_valid_manifest(run, policy_id=ROUTING_POLICY_CONVENTIONAL,
                             observed_route_changes=0)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        trial = result["checks"]["trial"]
        self.assertEqual(trial["status"], "invalid")
        self.assertIn("teardown was not clean", trial["detail"])
        self.assertEqual(result["checks"]["manifest"]["status"], "verified")
        self.assertIs(result["ready"], False)


# ---------------------------------------------------------------------------
# The explicit blocked gate: synthetic validation never flips readiness.
# ---------------------------------------------------------------------------


class BlockedGateAuditTest(M5DTestCase):
    """Gaps: the explicit blocked gate and planted contract-valid captures.

    The overall readiness gate is the distinction this milestone keeps
    explicit: synthetic schemas can validate numbers offline, but the
    historical gate stays blocked.  A complete, live-labelled synthetic
    run verifies every auditable check and still exits 2 at the gate, and
    a contract-valid capture document planted in a run directory flips
    nothing: the four instrumentation checks remain ``unavailable``, the
    audit stays read-only, and the planted document still validates only
    as synthetic.
    """

    def test_complete_live_labelled_run_is_explicitly_blocked_at_the_gate(self):
        run = build_conventional_run(self, run_id="m5d-gate-001",
                                     execution_mode="live-mininet")
        command = [sys.executable, "-B", str(REPO / "scripts" / "audit_m5b.py"), str(run)]
        result = subprocess.run(command, cwd=REPO, capture_output=True, text=True,
                                check=False)
        # Exit 2 is the explicit blocked-gate signal.
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["kind"], "measurement-readiness-audit")
        self.assertIs(report["ready"], False)
        trial, = report["trials"]
        self.assertEqual(trial["source_execution_mode"], "live-mininet")
        self.assertIs(trial["ready"], False)
        for name in ("manifest", "trial", "link_counters", "goodput", "packet_loss",
                     "route_changes", "flow_mods"):
            with self.subTest(check=name):
                self.assertEqual(trial["checks"][name]["status"], "verified")
        self.assertEqual(trial["checks"]["rtt"]["status"], "unverified")
        self.assertIn("run-start", trial["checks"]["rtt"]["detail"])
        for name in ALWAYS_UNAVAILABLE:
            with self.subTest(unavailable=name):
                self.assertEqual(trial["checks"][name]["status"], "unavailable")

    def test_planted_valid_capture_never_flips_the_blocked_checks(self):
        run = build_conventional_run(self, run_id="m5d-planted-001")
        planted = Path(run) / "capture.json"
        planted.write_text(json.dumps(_synthetic_capture()), encoding="utf-8")
        before = snapshot_tree(run)
        result = audit_trial(run, TOPOLOGY)
        assert_audit_contract(self, result)
        assert_unavailable(self, result)
        self.assertEqual(result["checks"]["manifest"]["status"], "verified")
        self.assertIs(result["ready"], False)
        # The audit is read-only and does not consume the planted document.
        self.assertEqual(snapshot_tree(run), before)
        # The planted document itself still validates, labelled synthetic,
        # outside the audit: contract validity is not audit evidence.
        summary = _validate(json.loads(planted.read_text(encoding="utf-8")))
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["metrics_label"], "synthetic")


if __name__ == "__main__":
    unittest.main()