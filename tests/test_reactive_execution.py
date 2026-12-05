"""Tests for mapleleaf.reactive_execution (M3.1 execution engine).

Utilization numbers are synthetic: they sit at known positions
relative to the policy thresholds.  No Mininet, OS-Ken, or live
network is involved -- the forwarding plane is a recording fake.
"""

import json
import tempfile
import unittest
from pathlib import Path

from mapleleaf.decision_log import (
    DecisionLogError,
    read_decision_log,
    validate_decision_record,
)
from mapleleaf.reactive_execution import (
    LinkCounterDelta,
    ReactiveExecutionEngine,
    compute_utilization,
    write_decision_log,
)
from mapleleaf.topology import load_topology

DIAMOND = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"

CONVENTIONAL = ("h1", "s1", "s2", "s4", "h2")  # via s2 (10 Mbps bottleneck)
ALTERNATE = ("h1", "s1", "s3", "s4", "h2")  # via s3

# diamond-v1 capacities in bits per second.
CAPACITIES = {
    "h1-s1": 100_000_000,
    "s1-s2": 100_000_000,
    "s2-s4": 10_000_000,
    "s1-s3": 100_000_000,
    "s3-s4": 100_000_000,
    "s4-h2": 100_000_000,
}


class FakeForwarding:
    """Recording fake of the ForwardingInterface protocol."""

    def __init__(self):
        self.calls = []

    def install_route(self, route):
        self.calls.append(("install", tuple(route)))

    def remove_route(self, route):
        self.calls.append(("remove", tuple(route)))


def _engine(**kwargs):
    forwarding = FakeForwarding()
    defaults = {"min_dwell_s": 2.0}
    defaults.update(kwargs)
    engine = ReactiveExecutionEngine(load_topology(DIAMOND), forwarding, **defaults)
    return engine, forwarding


class ComputeUtilizationTest(unittest.TestCase):
    def test_utilization_formula(self):
        samples = compute_utilization(
            [LinkCounterDelta("s2-s4", 1_250_000, 1.0)], CAPACITIES
        )
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].link_id, "s2-s4")
        self.assertEqual(samples[0].monotonic_s, 0.0)
        self.assertAlmostEqual(samples[0].utilization_ratio, 1.0)

    def test_multiple_deltas_and_monotonic_stamp(self):
        samples = compute_utilization(
            [
                LinkCounterDelta("s2-s4", 125_000, 0.5),
                LinkCounterDelta("s1-s3", 3_125_000, 0.5),
            ],
            CAPACITIES,
            monotonic_s=7.5,
        )
        self.assertEqual([s.monotonic_s for s in samples], [7.5, 7.5])
        self.assertAlmostEqual(samples[0].utilization_ratio, 0.2)  # 1Mbps/10Mbps
        self.assertAlmostEqual(samples[1].utilization_ratio, 0.5)  # 50Mbps/100Mbps

    def test_nonpositive_interval_rejected(self):
        for interval in (0, -1.0):
            with self.assertRaises(ValueError):
                compute_utilization(
                    [LinkCounterDelta("s2-s4", 100, interval)], CAPACITIES
                )

    def test_missing_capacity_rejected(self):
        with self.assertRaises(ValueError):
            compute_utilization([LinkCounterDelta("s9-s10", 100, 1.0)], CAPACITIES)

    def test_nonpositive_capacity_rejected(self):
        caps = dict(CAPACITIES, **{"s2-s4": 0})
        with self.assertRaises(ValueError):
            compute_utilization([LinkCounterDelta("s2-s4", 100, 1.0)], caps)

    def test_negative_delta_rejected(self):
        with self.assertRaises(ValueError):
            compute_utilization([LinkCounterDelta("s2-s4", -1, 1.0)], CAPACITIES)

    def test_non_delta_entry_rejected(self):
        with self.assertRaises(TypeError):
            compute_utilization(["s2-s4"], CAPACITIES)


class EngineSwitchTest(unittest.TestCase):
    def test_switch_on_threshold_crossing(self):
        engine, forwarding = _engine()
        # 1,250,000 bytes over 1 s on the 10 Mbps bottleneck = 100% util.
        records = engine.observe(
            [LinkCounterDelta("s2-s4", 1_250_000, 1.0)], CAPACITIES, 0.0
        )
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["action"], "switch-route")
        self.assertEqual(record["route"], list(ALTERNATE))
        self.assertEqual(record["previous_route"], list(CONVENTIONAL))
        self.assertEqual(record["trigger_link_id"], "s2-s4")
        self.assertAlmostEqual(record["trigger_utilization"], 1.0)
        self.assertEqual(record["high_threshold"], 0.8)
        self.assertEqual(record["low_threshold"], 0.5)
        self.assertEqual(record["decision_latency_s"], 0.01)
        # Forwarding order: remove previous route, then install new one.
        self.assertEqual(
            forwarding.calls,
            [("remove", CONVENTIONAL), ("install", ALTERNATE)],
        )
        self.assertEqual(engine.switch_count, 1)
        self.assertEqual(engine.current_route, ALTERNATE)

    def test_keep_below_threshold_makes_no_forwarding_calls(self):
        engine, forwarding = _engine()
        records = engine.observe(
            [LinkCounterDelta("s2-s4", 100_000, 1.0)], CAPACITIES, 0.0
        )  # 0.08 utilization on the bottleneck: well below the thresholds.
        self.assertEqual(records[0]["action"], "keep-route")
        self.assertEqual(forwarding.calls, [])
        self.assertEqual(engine.switch_count, 0)
        self.assertEqual(engine.current_route, CONVENTIONAL)

    def test_records_validate_against_decision_log(self):
        engine, _ = _engine()
        for record in engine.decision_records:
            validate_decision_record(record)  # must not raise
        engine.observe([LinkCounterDelta("s2-s4", 1_250_000, 1.0)], CAPACITIES, 0.0)
        engine.observe([], CAPACITIES, 1.0)
        for record in engine.decision_records:
            validate_decision_record(record)
        self.assertEqual(len(engine.decision_records), 2)

    def test_engine_state_untouched_when_observe_fails(self):
        engine, forwarding = _engine()
        engine.observe([LinkCounterDelta("s2-s4", 100, 1.0)], CAPACITIES, 0.0)
        before = len(engine.decision_records)
        with self.assertRaises(ValueError):
            engine.observe([LinkCounterDelta("unknown-link", 10, 1.0)], CAPACITIES, 1.0)
        self.assertEqual(len(engine.decision_records), before)
        self.assertEqual(forwarding.calls, [])
        # Same timestamp is still acceptable (equal time is monotonic).
        engine.observe([LinkCounterDelta("s2-s4", 100, 1.0)], CAPACITIES, 1.0)


class HysteresisDwellTest(unittest.TestCase):
    def test_switch_then_dwell_then_switch_back(self):
        engine, forwarding = _engine()
        # t=0: bottleneck saturated -> switch to the alternate.
        r = engine.observe([LinkCounterDelta("s2-s4", 1_250_000, 1.0)], CAPACITIES, 0.0)
        self.assertEqual(r[0]["action"], "switch-route")
        self.assertEqual(engine.switch_count, 1)
        self.assertEqual(len(forwarding.calls), 2)
        # t=1.0: idle but min_dwell_s=2.0 not elapsed -> keep.
        r = engine.observe([], CAPACITIES, 1.0)
        self.assertEqual(r[0]["action"], "keep-route")
        self.assertEqual(r[0]["reason"], "minimum dwell time not yet elapsed")
        self.assertEqual(engine.switch_count, 1)
        # t=2.5: dwell elapsed and utilization below low threshold -> switch back.
        r = engine.observe([], CAPACITIES, 2.5)
        self.assertEqual(r[0]["action"], "switch-route")
        self.assertEqual(r[0]["route"], list(CONVENTIONAL))
        self.assertEqual(r[0]["previous_route"], list(ALTERNATE))
        # Switch-back records still require a trigger link; the engine
        # derives one from the observation (idle -> utilization 0.0).
        self.assertTrue(r[0]["trigger_link_id"])
        self.assertEqual(r[0]["trigger_utilization"], 0.0)
        self.assertEqual(engine.switch_count, 2)
        self.assertEqual(
            forwarding.calls,
            [
                ("remove", CONVENTIONAL),
                ("install", ALTERNATE),
                ("remove", ALTERNATE),
                ("install", CONVENTIONAL),
            ],
        )

    def test_alternate_not_less_congested_keeps_route(self):
        engine, forwarding = _engine()
        # Both routes equally saturated: no strictly better alternate.
        deltas = [LinkCounterDelta("s2-s4", 1_250_000, 1.0),
                  LinkCounterDelta("s1-s3", 12_500_000, 1.0)]
        r = engine.observe(deltas, CAPACITIES, 0.0)
        self.assertEqual(r[0]["action"], "keep-route")
        self.assertEqual(r[0]["reason"], "alternate route not less congested")
        self.assertEqual(forwarding.calls, [])


class MonotonicTimeTest(unittest.TestCase):
    def test_time_must_not_go_backwards(self):
        engine, _ = _engine()
        engine.observe([LinkCounterDelta("s2-s4", 100, 1.0)], CAPACITIES, 5.0)
        with self.assertRaises(ValueError):
            engine.observe([], CAPACITIES, 4.999)

    def test_negative_time_rejected(self):
        engine, _ = _engine()
        with self.assertRaises(ValueError):
            engine.observe([], CAPACITIES, -0.1)
        # The failed attempt must not count as an observation.
        self.assertEqual(len(engine.decision_records), 0)

    def test_equal_timestamp_allowed(self):
        engine, _ = _engine()
        engine.observe([], CAPACITIES, 3.0)
        engine.observe([], CAPACITIES, 3.0)  # must not raise


class WriteDecisionLogTest(unittest.TestCase):
    def test_roundtrip_through_read_decision_log(self):
        engine, _ = _engine()
        engine.observe([LinkCounterDelta("s2-s4", 1_250_000, 1.0)], CAPACITIES, 0.0)
        engine.observe([], CAPACITIES, 1.0)
        engine.observe([], CAPACITIES, 2.5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            write_decision_log(path, engine.decision_records)
            loaded = read_decision_log(path)
            self.assertEqual(loaded, list(engine.decision_records))
            # Appending extends the log without truncating it.
            write_decision_log(path, engine.decision_records)
            self.assertEqual(len(read_decision_log(path)), 6)

    def test_invalid_record_rejected_before_writing(self):
        engine, _ = _engine()
        engine.observe([], CAPACITIES, 0.0)
        bad = dict(engine.decision_records[0])
        bad["action"] = "explode"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            with self.assertRaises(DecisionLogError):
                write_decision_log(path, [bad])
            self.assertFalse(path.exists())

    def test_empty_records_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            write_decision_log(path, [])
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
