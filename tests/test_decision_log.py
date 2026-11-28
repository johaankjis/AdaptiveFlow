"""Standard-library tests for mapleleaf.decision_log (M3, Worker 2).

All decision records here are synthetic fixtures; no measured data.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

from mapleleaf.decision_log import (
    DecisionLogError,
    DecisionSummary,
    compare_policies,
    record_from_decision,
    read_decision_log,
    summarize_decisions,
    validate_decision_record,
)


class RecordFromDecisionTest(unittest.TestCase):
    def test_bridge_from_policy_decision_to_log_record(self):
        from mapleleaf.reactive import ReactiveRoutingPolicy, LinkUtilizationSample
        from mapleleaf.topology import load_topology

        topology = load_topology(REPO_ROOT / "scenarios" / "diamond-v1.json")
        policy = ReactiveRoutingPolicy(topology)
        samples = [
            LinkUtilizationSample("s1-s2", 0.92, 20.0),
            LinkUtilizationSample("s2-s4", 0.92, 20.0),
            LinkUtilizationSample("s1-s3", 0.1, 20.0),
            LinkUtilizationSample("s3-s4", 0.1, 20.0),
        ]
        decision = policy.decide(samples, 21.0)
        record = record_from_decision(
            decision,
            monotonic_s=21.0,
            timestamp_s=1780.5,
            decision_latency_s=0.008,
            high_threshold=0.8,
            low_threshold=0.5,
        )
        self.assertEqual(record["action"], "switch-route")
        self.assertEqual(record["route"], ["h1", "s1", "s3", "s4", "h2"])
        self.assertEqual(record["trigger_link_id"], "s1-s2")
        summary = summarize_decisions([record])
        self.assertEqual(summary.route_change_count, 1)


def record(action="switch-route", monotonic_s=12.5, **overrides):
    base = {
        "schema": "mapleleaf.decision-log-v1",
        "policy_id": "reactive-congestion-v1",
        "timestamp_s": 1780.5,
        "monotonic_s": monotonic_s,
        "action": action,
        "route": ["h1", "s1", "s3", "s4", "h2"],
        "previous_route": ["h1", "s1", "s2", "s4", "h2"],
        "trigger_link_id": "s2-s4",
        "trigger_utilization": 0.86,
        "high_threshold": 0.8,
        "low_threshold": 0.5,
        "decision_latency_s": 0.008,
        "reason": "utilization above high threshold",
    }
    base.update(overrides)
    return base


def summary_document():
    return {
        "schema": "mapleleaf.summary-v1",
        "phases": {
            phase: {
                "aggregate": {"goodput_bps": 9_600_000, "loss_pct": 52.0},
                "probe_rtt": {"rtt_avg_ms": 55.0},
            }
            for phase in ("uncongested", "congested")
        },
    }


class ValidationTest(unittest.TestCase):
    def test_valid_record_passes(self):
        validate_decision_record(record())

    def test_missing_key_rejected(self):
        r = record()
        del r["reason"]
        with self.assertRaises(DecisionLogError):
            validate_decision_record(r)

    def test_switch_without_trigger_rejected(self):
        with self.assertRaises(DecisionLogError):
            validate_decision_record(record(trigger_link_id=None))
        with self.assertRaises(DecisionLogError):
            validate_decision_record(record(trigger_utilization=None))

    def test_no_op_switch_rejected(self):
        with self.assertRaises(DecisionLogError):
            validate_decision_record(record(route=record()["previous_route"]))

    def test_bad_thresholds_rejected(self):
        with self.assertRaises(DecisionLogError):
            validate_decision_record(record(low_threshold=0.9, high_threshold=0.8))


class SummarizeTest(unittest.TestCase):
    def test_empty_log(self):
        s = summarize_decisions([])
        self.assertEqual(
            (s.decision_count, s.route_change_count), (0, 0)
        )
        self.assertIsNone(s.first_change_s)
        self.assertIsNone(s.mean_decision_latency_s)

    def test_two_switches_and_a_keep(self):
        records = [
            record(action="keep-route", monotonic_s=5.0, decision_latency_s=0.006),
            record(monotonic_s=20.0),
            record(action="keep-route", monotonic_s=30.0, decision_latency_s=0.007),
            record(monotonic_s=45.0, decision_latency_s=0.009),
        ]
        s = summarize_decisions(records)
        self.assertEqual(s.decision_count, 4)
        self.assertEqual(s.route_change_count, 2)
        self.assertEqual(s.keep_count, 2)
        self.assertEqual(s.first_change_s, 20.0)
        self.assertEqual(s.last_change_s, 45.0)
        self.assertAlmostEqual(s.mean_decision_latency_s, (0.006 + 0.007 + 0.008 + 0.009) / 4)

    def test_read_decision_log_rejects_invalid_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text(json.dumps(record()) + "\n{not json}\n", encoding="utf-8")
            with self.assertRaises(DecisionLogError):
                read_decision_log(path)

    def test_read_decision_log_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            lines = [json.dumps(record(monotonic_s=t)) for t in (1.0, 2.0)]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(len(read_decision_log(path)), 2)


class ComparePoliciesTest(unittest.TestCase):
    def test_comparison_rows(self):
        reactive = summary_document()
        reactive["phases"]["congested"]["aggregate"]["goodput_bps"] = 18_000_000
        rows = compare_policies(summary_document(), reactive, DecisionSummary(3, 1, 1, 2, (), 4.0, 5.0, 0.008))
        self.assertEqual(rows["route_change_count"], 1)
        self.assertAlmostEqual(rows["mean_decision_latency_s"], 0.008)
        self.assertEqual(
            rows["phases"]["congested"]["goodput_bps"],
            {"conventional": 9_600_000, "reactive": 18_000_000},
        )
        baseline_only = compare_policies(summary_document(), summary_document())
        self.assertIsNone(baseline_only["route_change_count"])


if __name__ == "__main__":
    unittest.main()
