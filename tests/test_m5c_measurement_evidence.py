"""M5C: contract tests for the synthetic capture validator ``mapleleaf.measurement_evidence``.

These tests pin the manager's shared public contract:

* ``validate_capture(document, *, workload, required_queue_ids,
  expected_transition_ids)`` validates one proposed
  ``mapleleaf.instrumentation-capture-v1`` capture document against a
  validated ``mapleleaf.workload-v1`` workload and the externally
  supplied queue/transition id plans.  It returns a JSON-native
  diagnostic summary and raises ``ValueError`` with a contextual message
  for malformed, incomplete or inconsistent input.
* Only ``capture_kind="synthetic"`` is accepted; every metric is and
  stays synthetic and the diagnostic summary labels it so.  Nothing here
  is a measured result and no summary or error message may claim a
  measured, live or verified one: the contract is scoped to offline
  synthetic fixtures and no live collector, runner, controller, Mininet
  process, network or physical interface is involved.
* Terminology is pinned: transitions report a "packet delivery gap", never
  a "true outage" or an "install latency".

Validation rules pinned here (matching the brief):

(1) A shared wall/monotonic start anchor is the only time origin (no
    origin inference); probe replies are wall-timestamped with positive
    finite RTT ms in strictly increasing order; each half-open phase
    window [start_s, end_s) must contain at least one reply; claimed
    mean/nearest-rank-p95/sample-count statistics must agree with
    offline recomputation.
(2) The queue set must match the required egress queue ids exactly (no
    missing, duplicate or overshoot queues); HTB rate in bit/s and netem
    limit in packets are strict positive integers; occupancy samples in
    bytes and packets are strictly chronological with gaps bounded by the
    declared sample interval and spans covering every workload phase.
(3) Receiver reordering keys must be the exact planned (phase, flow) set;
    counts are real integers with 0 <= out_of_order <= received, written
    explicitly (an explicit zero, never an omitted key); each aggregated
    phase needs a positive received denominator; the claimed percentage
    must be sum(out_of_order)/sum(received)*100 -- an unweighted
    per-flow mean is rejected.
(4) Transitions must match the expected transition ids exactly (each
    once; the plan may be empty); bracketing delivery times and rule
    application must be in strict finite monotonic clock order and the
    claimed packet_delivery_gap_ms must equal the recomputed gap.
(5) Route rule events must be strictly chronological, use the closed
    event-type vocabulary (route-carrying operations distinguished from
    table-miss/other), include at least one route-carrying entry, and
    separate into initial/mid-trial/teardown stages by monotonic time
    against the workload timeline.

All fixtures are SYNTHETIC and generated locally from the deterministic
workload generator; no historical artifact is read or modified, nothing is
committed remotely, and the validator is exercised in memory only.
"""

from __future__ import annotations

import copy
import json
import math
import re
import unittest

from mapleleaf import measurement_evidence
from mapleleaf.workload import generate_workload

#: The synthetic workload the capture documents evidence (validated by
#: the same generator/validator used in production).
SEED = 7
WORKLOAD = generate_workload(SEED)

#: Externally supplied topology/capture plan: egress queue ids.
REQUIRED_QUEUE_IDS = ("s2-s4-egress", "s3-s4-egress")

#: Externally supplied mock decision ledger transition ids.
EXPECTED_TRANSITION_IDS = ("swap-001", "swap-002")

#: Synthetic start anchor: wall epoch and raw monotonic clock at run start.
ANCHOR_WALL_S = 1_700_000_000.0
ANCHOR_MONOTONIC_S = 1234.5

#: Words that must never appear (as whole words) in a diagnostic summary:
#: they would claim measurement or the wrong transition terminology.
FORBIDDEN_SUMMARY_TOKENS = ("measured", "live", "verified", "outage", "install")


def _nearest_rank_p95(values):
    """Nearest-rank p95, written independently from the module under test."""
    ordered = sorted(values)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[rank - 1]


def _phase_stats(values):
    return {
        "sample_count": len(values),
        "rtt_mean_ms": sum(values) / len(values),
        "rtt_p95_ms": _nearest_rank_p95(values),
    }


def _probe(wall_offset_s, rtt_ms):
    return {"wall_time_s": ANCHOR_WALL_S + wall_offset_s, "rtt_ms": rtt_ms}


def _synthetic_capture():
    """Build a complete, internally consistent synthetic capture document.

    Probes: one setup reply (8s), ten replies inside the uncongested half
    window [10, 30) at even seconds 10..28, two drain-gap replies (32s,
    36s), ten replies inside the congested half window [40, 60) at even
    seconds 40..58.  Queue samples: every 2s from 0s to 60s inclusive.
    Transitions: two route swaps inside the congested window.  Route rule
    events: installs during setup, changes mid-trial, removals at
    teardown, one table-miss and one other entry.
    """
    uncongested_rtts = [10.0 + 0.5 * k for k in range(10)]
    congested_rtts = [20.0 + 1.0 * k for k in range(10)]
    observations = [_probe(8.0, 11.0)]
    observations += [
        _probe(10.0 + 2.0 * k, uncongested_rtts[k]) for k in range(10)
    ]
    observations += [_probe(32.0, 11.25), _probe(36.0, 11.75)]
    observations += [
        _probe(40.0 + 2.0 * k, congested_rtts[k]) for k in range(10)
    ]

    queues = []
    for queue_id, scale in (("s2-s4-egress", 1), ("s3-s4-egress", 2)):
        samples = []
        for rel_s in [2.0 * k for k in range(31)]:
            if 10.0 <= rel_s < 30.0:
                packets = 2
            elif 40.0 <= rel_s < 60.0:
                packets = max(0, int(rel_s) - 38)
            else:
                packets = 0
            packets //= scale
            samples.append(
                {
                    "monotonic_s": ANCHOR_MONOTONIC_S + rel_s,
                    "backlog_bytes": packets * 1024,
                    "backlog_packets": packets,
                }
            )
        queues.append(
            {
                "queue_id": queue_id,
                "htb_rate_bps": 10_000_000,
                "netem_limit_packets": 1000,
                "occupancy_samples": samples,
            }
        )

    congested_counts = {
        "f1": {"received_packets": 1000, "out_of_order_packets": 50},
        "f2": {"received_packets": 500, "out_of_order_packets": 50},
        "f3": {"received_packets": 300, "out_of_order_packets": 12},
        "f4": {"received_packets": 200, "out_of_order_packets": 8},
    }

    return {
        "schema": "mapleleaf.instrumentation-capture-v1",
        "capture_kind": "synthetic",
        "workload_id": WORKLOAD["workload_id"],
        "seed": SEED,
        "start_anchor": {
            "wall_time_s": ANCHOR_WALL_S,
            "monotonic_s": ANCHOR_MONOTONIC_S,
        },
        "probe_observations": observations,
        "probe_rtt_by_phase": {
            "uncongested": _phase_stats(uncongested_rtts),
            "congested": _phase_stats(congested_rtts),
        },
        "queue_capture": {
            "sample_interval_s": 2.0,
            "queues": queues,
        },
        "reordering_by_phase": {
            "uncongested": {
                "flows": {
                    flow_id: {"received_packets": 1200, "out_of_order_packets": 0}
                    for flow_id in ("f1", "f2", "f3", "f4")
                },
                "out_of_order_pct": 0.0,
            },
            "congested": {
                "flows": congested_counts,
                # sum(out) = 120, sum(received) = 2000 -> 6.0 percent.
                "out_of_order_pct": 6.0,
            },
        },
        "transitions": [
            {
                "transition_id": "swap-001",
                "rule_applied_monotonic_s": ANCHOR_MONOTONIC_S + 45.0,
                "last_delivery_before_monotonic_s": ANCHOR_MONOTONIC_S + 44.0,
                "first_delivery_after_monotonic_s": ANCHOR_MONOTONIC_S + 45.5,
                "packet_delivery_gap_ms": 1500.0,
            },
            {
                "transition_id": "swap-002",
                "rule_applied_monotonic_s": ANCHOR_MONOTONIC_S + 50.0,
                "last_delivery_before_monotonic_s": ANCHOR_MONOTONIC_S + 49.5,
                "first_delivery_after_monotonic_s": ANCHOR_MONOTONIC_S + 50.5,
                "packet_delivery_gap_ms": 1000.0,
            },
        ],
        "route_rule_events": [
            {"monotonic_s": ANCHOR_MONOTONIC_S - 2.0, "event_type": "route-add"},
            {"monotonic_s": ANCHOR_MONOTONIC_S, "event_type": "route-add"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 45.0, "event_type": "route-change"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 45.3, "event_type": "table-miss"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 50.0, "event_type": "route-change"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 61.0, "event_type": "route-remove"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 62.0, "event_type": "route-remove"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 62.5, "event_type": "other"},
        ],
    }


def _validate(document, *, workload=WORKLOAD, required_queue_ids=REQUIRED_QUEUE_IDS,
              expected_transition_ids=EXPECTED_TRANSITION_IDS):
    return measurement_evidence.validate_capture(
        document,
        workload=workload,
        required_queue_ids=required_queue_ids,
        expected_transition_ids=expected_transition_ids,
    )


class SyntheticCaptureContractTest(unittest.TestCase):
    """Good-path contract: a consistent synthetic document validates."""

    def test_valid_capture_returns_synthetic_diagnostic_summary(self):
        summary = _validate(_synthetic_capture())
        self.assertEqual(summary["schema"], "mapleleaf.instrumentation-capture-v1")
        self.assertEqual(summary["capture_kind"], "synthetic")
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["workload_id"], WORKLOAD["workload_id"])
        self.assertEqual(summary["seed"], SEED)
        diagnostics = summary["diagnostics"]
        self.assertEqual(
            diagnostics["probe_rtt"]["phase_sample_counts"],
            {"uncongested": 10, "congested": 10},
        )
        self.assertEqual(diagnostics["probe_rtt"]["probe_observation_count"], 23)
        self.assertEqual(
            diagnostics["queue_occupancy"]["queue_ids"],
            ["s2-s4-egress", "s3-s4-egress"],
        )
        self.assertEqual(diagnostics["queue_occupancy"]["sample_interval_s"], 2.0)
        self.assertEqual(
            diagnostics["queue_occupancy"]["occupancy_sample_counts"],
            {"s2-s4-egress": 31, "s3-s4-egress": 31},
        )
        self.assertEqual(
            diagnostics["packet_reordering"]["phase_out_of_order_pct"],
            {"uncongested": 0.0, "congested": 6.0},
        )
        self.assertEqual(
            diagnostics["packet_reordering"]["phase_received_packets"],
            {"uncongested": 4800, "congested": 2000},
        )
        self.assertEqual(
            diagnostics["transition_packet_delivery_gap"]["transition_ids"],
            ["swap-001", "swap-002"],
        )
        self.assertEqual(
            diagnostics["transition_packet_delivery_gap"]["packet_delivery_gap_ms"],
            {"swap-001": 1500.0, "swap-002": 1000.0},
        )
        self.assertEqual(
            diagnostics["route_rule_events"],
            {
                "event_count": 8,
                "stage_counts": {"initial": 2, "mid-trial": 3, "teardown": 3},
                "route_carrying_counts_by_stage": {"initial": 2, "mid-trial": 2, "teardown": 2},
                "entry_kind_counts": {
                    "route-carrying": 6,
                    "table-miss": 1,
                    "other": 1,
                },
            },
        )

    def test_summary_is_json_native_and_never_claims_measured_results(self):
        summary = _validate(_synthetic_capture())
        encoded = json.dumps(summary)
        self.assertEqual(json.loads(encoded), summary)
        text = encoded.lower()
        self.assertIn("synthetic", text)
        for token in FORBIDDEN_SUMMARY_TOKENS:
            # Word-boundary match: e.g. "delivery" must not trip the
            # "live" check while the summary keeps the required
            # "packet delivery gap" terminology.
            self.assertIsNone(
                re.search(rf"\b{token}\b", text),
                f"summary must not contain the word {token!r}",
            )
        self.assertIn("packet_delivery_gap_ms", text)

    def test_validate_capture_does_not_mutate_its_inputs(self):
        document = _synthetic_capture()
        workload = generate_workload(SEED)
        snapshot = copy.deepcopy((document, workload))
        _validate(document, workload=workload)
        self.assertEqual((document, workload), snapshot)

    def test_expected_transition_plan_may_be_empty(self):
        document = _synthetic_capture()
        document["transitions"] = []
        summary = _validate(document, expected_transition_ids=())
        self.assertEqual(
            summary["diagnostics"]["transition_packet_delivery_gap"],
            {"transition_ids": [], "packet_delivery_gap_ms": {}},
        )

    def test_queue_plan_accepts_list_and_set_collections(self):
        document = _synthetic_capture()
        _validate(document, required_queue_ids={"s3-s4-egress", "s2-s4-egress"})
        _validate(document, required_queue_ids=["s2-s4-egress", "s3-s4-egress"])


class ShellArgumentTest(unittest.TestCase):
    """Malformed document shell, workload binding and id-plan arguments."""

    def test_rejects_non_object_document(self):
        with self.assertRaises(ValueError):
            _validate([])

    def test_rejects_missing_and_unknown_top_level_keys(self):
        document = _synthetic_capture()
        del document["start_anchor"]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("missing required key", str(caught.exception))
        self.assertIn("start_anchor", str(caught.exception))
        document = _synthetic_capture()
        document["collector_note"] = "extra"
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("unexpected key", str(caught.exception))
        self.assertIn("collector_note", str(caught.exception))

    def test_rejects_wrong_schema(self):
        document = _synthetic_capture()
        document["schema"] = "mapleleaf.instrumentation-capture-v2"
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("mapleleaf.instrumentation-capture-v1", str(caught.exception))

    def test_accepts_only_synthetic_capture_kind(self):
        for kind in ("live-mininet", "measured", "offline-dry-run", ""):
            document = _synthetic_capture()
            document["capture_kind"] = kind
            with self.assertRaises(ValueError) as caught:
                _validate(document)
            self.assertIn("synthetic", str(caught.exception))

    def test_rejects_workload_identity_mismatch(self):
        document = _synthetic_capture()
        document["seed"] = SEED + 1
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("workload identity", str(caught.exception))
        document = _synthetic_capture()
        document["workload_id"] = "some-other-workload-v1"
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("workload identity", str(caught.exception))

    def test_rejects_invalid_workload_argument(self):
        for workload in (None, {}, {"schema": "mapleleaf.workload-v1"}):
            with self.assertRaises(ValueError):
                _validate(_synthetic_capture(), workload=workload)

    def test_rejects_invalid_queue_id_plan(self):
        document = _synthetic_capture()
        for required in ([], "s2-s4-egress", ["s2-s4-egress", "s2-s4-egress"], [1]):
            with self.assertRaises(ValueError):
                _validate(document, required_queue_ids=required)

    def test_rejects_invalid_transition_id_plan(self):
        document = _synthetic_capture()
        with self.assertRaises(ValueError):
            _validate(
                document,
                expected_transition_ids=["swap-001", "swap-001"],
            )


class AnchorAndProbeTest(unittest.TestCase):
    """Rule (1): shared anchor, probe replies, half-open phases, statistics."""

    def test_rejects_malformed_start_anchor(self):
        document = _synthetic_capture()
        del document["start_anchor"]["monotonic_s"]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("monotonic_s", str(caught.exception))
        document = _synthetic_capture()
        document["start_anchor"]["monotonic_s"] = -1.0
        with self.assertRaises(ValueError):
            _validate(document)
        document = _synthetic_capture()
        document["start_anchor"]["wall_time_s"] = float("inf")
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("finite", str(caught.exception))

    def test_rejects_probe_observations_without_valid_rtt(self):
        for bad_rtt in (0, -0.5, "12", True, float("nan"), float("inf"), None):
            document = _synthetic_capture()
            document["probe_observations"][0]["rtt_ms"] = bad_rtt
            with self.assertRaises(ValueError):
                _validate(document)

    def test_rejects_backward_probe_reply_log(self):
        document = _synthetic_capture()
        document["probe_observations"][0], document["probe_observations"][1] = (
            document["probe_observations"][1],
            document["probe_observations"][0],
        )
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("strictly increase", str(caught.exception))

    def test_rejects_probes_preceding_the_anchor_without_inferring_an_origin(self):
        document = _synthetic_capture()
        document["start_anchor"]["wall_time_s"] = ANCHOR_WALL_S + 100.0
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("precedes the start anchor", str(caught.exception))
        self.assertIn("no time origin is inferred", str(caught.exception))

    def test_phase_with_no_probe_reply_is_rejected(self):
        document = _synthetic_capture()
        document["probe_observations"] = [
            observation
            for observation in document["probe_observations"]
            if observation["wall_time_s"] < ANCHOR_WALL_S + 40.0
            or observation["wall_time_s"] >= ANCHOR_WALL_S + 60.0
        ]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("no probe reply", str(caught.exception))
        self.assertIn("congested", str(caught.exception))
        self.assertIn("[40, 60)", str(caught.exception))

    def test_phase_end_is_exclusive_half_open_window(self):
        document = _synthetic_capture()
        # A reply exactly at end_s (30.0) belongs to no phase; claiming it
        # inside the uncongested summary must fail the recomputation.
        # Insert in chronological position (after the 10..28s replies).
        document["probe_observations"].insert(11, _probe(30.0, 13.0))
        claimed = document["probe_rtt_by_phase"]["uncongested"]
        claimed["sample_count"] = 11
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("sample_count", str(caught.exception))
        self.assertIn("10 probe replies", str(caught.exception))

    def test_phase_start_is_inclusive_half_open_window(self):
        # The valid fixture's first congested reply sits exactly at 40.0;
        # it must count towards the congested phase (10 replies, not 9).
        document = _synthetic_capture()
        congested = [
            observation
            for observation in document["probe_observations"]
            if observation["wall_time_s"] >= ANCHOR_WALL_S + 40.0
        ]
        self.assertEqual(len(congested), 10)
        summary = _validate(document)
        self.assertEqual(
            summary["diagnostics"]["probe_rtt"]["phase_sample_counts"]["congested"], 10
        )

    def test_probe_summary_statistics_must_match_recomputation(self):
        document = _synthetic_capture()
        document["probe_rtt_by_phase"]["uncongested"]["sample_count"] = 9
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("sample_count", str(caught.exception))

        document = _synthetic_capture()
        claimed = document["probe_rtt_by_phase"]["uncongested"]
        claimed["rtt_mean_ms"] = claimed["rtt_mean_ms"] * 1.1
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("rtt_mean_ms", str(caught.exception))

        document = _synthetic_capture()
        claimed = document["probe_rtt_by_phase"]["uncongested"]
        # Nearest rank for n=10 is the 10th value (14.5); a linearly
        # interpolated percentile (14.225) is a different convention.
        claimed["rtt_p95_ms"] = 14.225
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("nearest-rank", str(caught.exception))
        self.assertIn("rtt_p95_ms", str(caught.exception))

    def test_probe_summary_phase_keys_must_match_workload(self):
        document = _synthetic_capture()
        document["probe_rtt_by_phase"]["postload"] = document[
            "probe_rtt_by_phase"
        ].pop("congested")
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("workload phase ids", str(caught.exception))


class QueueCaptureTest(unittest.TestCase):
    """Rule (2): queue-set exactness, configuration, chronology, coverage."""

    def test_rejects_missing_duplicate_and_overshoot_queues(self):
        document = _synthetic_capture()
        document["queue_capture"]["queues"] = document["queue_capture"]["queues"][:1]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("missing queue id", str(caught.exception))
        self.assertIn("s3-s4-egress", str(caught.exception))

        document = _synthetic_capture()
        document["queue_capture"]["queues"].append(
            copy.deepcopy(document["queue_capture"]["queues"][0])
        )
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("duplicate queue id", str(caught.exception))

        document = _synthetic_capture()
        extra = copy.deepcopy(document["queue_capture"]["queues"][0])
        extra["queue_id"] = "s1-loopback-egress"
        document["queue_capture"]["queues"].append(extra)
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("overshoot", str(caught.exception))

    def test_rejects_invalid_queue_configuration(self):
        for key, bad in (
            ("htb_rate_bps", 0),
            ("htb_rate_bps", 10_000_000.5),
            ("netem_limit_packets", 0),
            ("netem_limit_packets", True),
        ):
            document = _synthetic_capture()
            document["queue_capture"]["queues"][0][key] = bad
            with self.assertRaises(ValueError) as caught:
                _validate(document)
            self.assertIn(key, str(caught.exception))

    def test_rejects_invalid_sample_interval(self):
        for bad in (0, -2.0, "2", None):
            document = _synthetic_capture()
            document["queue_capture"]["sample_interval_s"] = bad
            with self.assertRaises(ValueError):
                _validate(document)

    def test_rejects_invalid_occupancy_values(self):
        document = _synthetic_capture()
        sample = document["queue_capture"]["queues"][0]["occupancy_samples"][5]
        sample["backlog_bytes"] = -1
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("backlog_bytes", str(caught.exception))

        document = _synthetic_capture()
        sample = document["queue_capture"]["queues"][0]["occupancy_samples"][5]
        sample["backlog_packets"] = 2.5
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("backlog_packets", str(caught.exception))

        document = _synthetic_capture()
        sample = document["queue_capture"]["queues"][0]["occupancy_samples"][5]
        del sample["backlog_packets"]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("backlog_packets", str(caught.exception))

    def test_rejects_non_chronological_samples(self):
        document = _synthetic_capture()
        samples = document["queue_capture"]["queues"][0]["occupancy_samples"]
        samples[10], samples[11] = samples[11], samples[10]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("strictly chronological", str(caught.exception))

    def test_rejects_sample_gaps_beyond_declared_interval(self):
        document = _synthetic_capture()
        samples = document["queue_capture"]["queues"][0]["occupancy_samples"]
        # Removing samples 10 and 11 leaves one 6s gap; the declared
        # interval is 2s, so the bound is 2 * 2s + epsilon.
        del samples[10:12]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("exceeds twice", str(caught.exception))
        self.assertIn("sample_interval_s", str(caught.exception))

    def test_rejects_samples_missing_a_workload_phase_window(self):
        document = _synthetic_capture()
        samples = document["queue_capture"]["queues"][0]["occupancy_samples"]
        samples = samples[:11]  # span 0..20s does not cover [40, 60)
        document["queue_capture"]["queues"][0]["occupancy_samples"] = samples
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("does not cover phase", str(caught.exception))
        self.assertIn("congested", str(caught.exception))

    def test_rejects_samples_preceding_the_anchor(self):
        document = _synthetic_capture()
        samples = document["queue_capture"]["queues"][0]["occupancy_samples"]
        samples[0]["monotonic_s"] = ANCHOR_MONOTONIC_S - 5.0
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("precedes the start anchor", str(caught.exception))


class PacketReorderingTest(unittest.TestCase):
    """Rule (3): planned (phase, flow) sets, integer counts, weighted ratio."""

    def test_rejects_flow_set_mismatch(self):
        document = _synthetic_capture()
        flows = document["reordering_by_phase"]["congested"]["flows"]
        del flows["f4"]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("planned (phase, flow) set", str(caught.exception))
        self.assertIn("f4", str(caught.exception))

        document = _synthetic_capture()
        flows = document["reordering_by_phase"]["congested"]["flows"]
        flows["f5"] = {"received_packets": 10, "out_of_order_packets": 0}
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("planned (phase, flow) set", str(caught.exception))
        self.assertIn("f5", str(caught.exception))

    def test_rejects_phase_key_mismatch(self):
        document = _synthetic_capture()
        document["reordering_by_phase"]["drain"] = document[
            "reordering_by_phase"
        ].pop("uncongested")
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("workload phase ids", str(caught.exception))

    def test_rejects_non_integer_counts(self):
        for key, bad in (
            ("received_packets", 1000.0),
            ("received_packets", True),
            ("out_of_order_packets", 2.5),
            ("out_of_order_packets", "0"),
        ):
            document = _synthetic_capture()
            counts = document["reordering_by_phase"]["congested"]["flows"]["f1"]
            counts[key] = bad
            with self.assertRaises(ValueError) as caught:
                _validate(document)
            self.assertIn(key, str(caught.exception))

    def test_rejects_out_of_order_above_received(self):
        document = _synthetic_capture()
        counts = document["reordering_by_phase"]["congested"]["flows"]["f1"]
        counts["out_of_order_packets"] = counts["received_packets"] + 1
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("0 <= out_of_order <= received", str(caught.exception))

    def test_rejects_non_positive_aggregated_denominator(self):
        document = _synthetic_capture()
        flows = document["reordering_by_phase"]["congested"]["flows"]
        for counts in flows.values():
            counts["received_packets"] = 0
            counts["out_of_order_packets"] = 0
        document["reordering_by_phase"]["congested"]["out_of_order_pct"] = 0.0
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("aggregated received_packets", str(caught.exception))
        self.assertIn("positive", str(caught.exception))

    def test_rejects_unweighted_per_flow_mean_percentage(self):
        # Per-flow percentages are 5.0, 10.0, 4.0 and 4.0; their unweighted
        # mean is 5.75.  The contract requires the aggregated ratio
        # 120/2000*100 = 6.0 instead.
        document = _synthetic_capture()
        document["reordering_by_phase"]["congested"]["out_of_order_pct"] = 5.75
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("unweighted", str(caught.exception))
        self.assertIn("6", str(caught.exception))

    def test_rejects_out_of_range_percentage(self):
        for bad in (-1.0, 101.0, "6", None):
            document = _synthetic_capture()
            document["reordering_by_phase"]["congested"]["out_of_order_pct"] = bad
            with self.assertRaises(ValueError):
                _validate(document)

    def test_zero_counts_must_be_explicit_not_omitted(self):
        # The valid fixture already carries explicit zeros (all four
        # uncongested flows); removing one must be rejected: no defaults,
        # no imputation.
        document = _synthetic_capture()
        counts = document["reordering_by_phase"]["uncongested"]["flows"]["f1"]
        del counts["out_of_order_packets"]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("out_of_order_packets", str(caught.exception))
        self.assertIn("missing required key", str(caught.exception))


class TransitionDeliveryGapTest(unittest.TestCase):
    """Rule (4): expected ids exactly once, monotonic order, gap recomputation."""

    def test_rejects_transition_id_set_mismatch(self):
        document = _synthetic_capture()
        with self.assertRaises(ValueError) as caught:
            _validate(document, expected_transition_ids=("swap-001", "swap-002", "swap-003"))
        self.assertIn("missing", str(caught.exception))
        self.assertIn("swap-003", str(caught.exception))

        document = _synthetic_capture()
        with self.assertRaises(ValueError) as caught:
            _validate(document, expected_transition_ids=("swap-001",))
        self.assertIn("unexpected", str(caught.exception))
        self.assertIn("swap-002", str(caught.exception))

        document = _synthetic_capture()
        document["transitions"].append(copy.deepcopy(document["transitions"][0]))
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("exactly once", str(caught.exception))
        self.assertIn("swap-001", str(caught.exception))

    def test_rejects_transition_plan_document_disagreement_on_emptiness(self):
        document = _synthetic_capture()
        document["transitions"] = []
        with self.assertRaises(ValueError) as caught:
            _validate(document, expected_transition_ids=("swap-001",))
        self.assertIn("missing", str(caught.exception))

        document = _synthetic_capture()
        with self.assertRaises(ValueError) as caught:
            _validate(document, expected_transition_ids=())
        self.assertIn("unexpected", str(caught.exception))

    def test_rejects_broken_monotonic_clock_order(self):
        document = _synthetic_capture()
        transition = document["transitions"][0]
        transition["last_delivery_before_monotonic_s"] = transition[
            "rule_applied_monotonic_s"
        ]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("packet delivery gap", str(caught.exception))
        self.assertIn("clock order", str(caught.exception))

        document = _synthetic_capture()
        transition = document["transitions"][0]
        transition["first_delivery_after_monotonic_s"] = transition[
            "rule_applied_monotonic_s"
        ]
        with self.assertRaises(ValueError):
            _validate(document)

    def test_rejects_non_finite_transition_times(self):
        document = _synthetic_capture()
        document["transitions"][0]["rule_applied_monotonic_s"] = float("nan")
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("finite", str(caught.exception))

    def test_rejects_gap_disagreeing_with_bracket_times(self):
        document = _synthetic_capture()
        document["transitions"][0]["packet_delivery_gap_ms"] = 700.0
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("packet_delivery_gap_ms", str(caught.exception))
        self.assertIn("700.0", str(caught.exception))
        self.assertIn("1500.0", str(caught.exception))

    def test_rejects_brackets_preceding_the_anchor(self):
        document = _synthetic_capture()
        transition = document["transitions"][0]
        transition["last_delivery_before_monotonic_s"] = ANCHOR_MONOTONIC_S - 1.0
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("precede the start anchor", str(caught.exception))
        self.assertIn("no time origin is inferred", str(caught.exception))

    def test_transitions_may_appear_in_any_list_order(self):
        document = _synthetic_capture()
        document["transitions"].reverse()
        summary = _validate(document)
        self.assertEqual(
            summary["diagnostics"]["transition_packet_delivery_gap"]["transition_ids"],
            ["swap-001", "swap-002"],
        )


class RouteRuleEventTest(unittest.TestCase):
    """Rule (5): chronology, event types, and stage separation."""

    def test_rejects_empty_or_route_less_event_log(self):
        document = _synthetic_capture()
        document["route_rule_events"] = []
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("non-empty", str(caught.exception))

        document = _synthetic_capture()
        document["route_rule_events"] = [
            {"monotonic_s": ANCHOR_MONOTONIC_S + 2.0, "event_type": "table-miss"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 3.0, "event_type": "other"},
        ]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("route-carrying", str(caught.exception))

    def test_rejects_unknown_event_type(self):
        document = _synthetic_capture()
        document["route_rule_events"][0]["event_type"] = "route-delete"
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("event_type", str(caught.exception))
        self.assertIn("route-delete", str(caught.exception))

    def test_rejects_non_chronological_events(self):
        document = _synthetic_capture()
        events = document["route_rule_events"]
        events[0], events[1] = events[1], events[0]
        with self.assertRaises(ValueError) as caught:
            _validate(document)
        self.assertIn("chronological", str(caught.exception))

        document = _synthetic_capture()
        events = document["route_rule_events"]
        events[1]["monotonic_s"] = events[0]["monotonic_s"]
        with self.assertRaises(ValueError):
            _validate(document)

    def test_rejects_negative_clocks(self):
        document = _synthetic_capture()
        document["route_rule_events"][0]["monotonic_s"] = -1.0
        with self.assertRaises(ValueError):
            _validate(document)

    def test_stage_boundaries_follow_run_start_and_trial_duration(self):
        document = _synthetic_capture()
        document["route_rule_events"] = [
            {"monotonic_s": ANCHOR_MONOTONIC_S, "event_type": "route-add"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 2.0, "event_type": "route-change"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 10.0, "event_type": "route-change"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 59.9, "event_type": "table-miss"},
            {"monotonic_s": ANCHOR_MONOTONIC_S + 60.0, "event_type": "route-remove"},
        ]
        summary = _validate(document)
        self.assertEqual(
            summary["diagnostics"]["route_rule_events"]["stage_counts"],
            {"initial": 1, "mid-trial": 3, "teardown": 1},
        )
        self.assertEqual(
            summary["diagnostics"]["route_rule_events"]["entry_kind_counts"],
            {"route-carrying": 4, "table-miss": 1, "other": 0},
        )

    def test_mid_trial_changes_cannot_replace_the_initial_route_add(self):
        document = _synthetic_capture()
        document["route_rule_events"] = document["route_rule_events"][2:]
        with self.assertRaisesRegex(ValueError, "initial route-carrying route-add"):
            _validate(document)

    def test_queue_backlog_above_the_declared_packet_limit_is_rejected(self):
        document = _synthetic_capture()
        queue = document["queue_capture"]["queues"][0]
        queue["occupancy_samples"][0]["backlog_packets"] = queue["netem_limit_packets"] + 1
        with self.assertRaisesRegex(ValueError, "backlog_packets exceeds"):
            _validate(document)

    def test_transition_after_trial_end_is_rejected(self):
        document = _synthetic_capture()
        transition = document["transitions"][0]
        for field in ("rule_applied_monotonic_s", "last_delivery_before_monotonic_s",
                      "first_delivery_after_monotonic_s"):
            transition[field] += WORKLOAD["trial_duration_s"]
        with self.assertRaisesRegex(ValueError, "outside the trial"):
            _validate(document)


if __name__ == "__main__":
    unittest.main()
