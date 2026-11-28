"""Offline tests for mapleleaf.metrics (parsers, summary, comparisons)."""

from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from pathlib import Path

from mapleleaf import metrics
from mapleleaf.emulation_contracts import ControllerEvent, LinkCounterSample

REPO_ROOT = Path(__file__).resolve().parents[1]
SUMMARY_SCHEMA_PATH = REPO_ROOT / "schemas" / "summary-v1.schema.json"


def _iperf_udp_doc():
    return {
        "start": {"test_start": {"protocol": "UDP", "duration": 20, "target_bitrate": 3_000_000}},
        "end": {
            "sum_sent": {
                "bits_per_second": 3_000_000.0, "bytes": 7_500_000,
                "packets": 58_593, "seconds": 20.0,
            },
            "sum_received": {
                "bits_per_second": 2_400_000.0, "bytes": 6_000_000,
                "packets": 46_875, "seconds": 20.0,
                "jitter_ms": 0.42, "lost_percent": 20.0,
            },
        },
    }


class Iperf3UdpJsonTest(unittest.TestCase):
    def test_sum_received_preferred(self):
        parsed = metrics.parse_iperf3_udp_json(_iperf_udp_doc())
        self.assertEqual(parsed["bytes_received"], 6_000_000)
        self.assertEqual(parsed["achieved_goodput_bps"], 2_400_000.0)
        self.assertEqual(parsed["jitter_ms"], 0.42)
        self.assertEqual(parsed["loss_percent"], 20.0)
        self.assertEqual(parsed["packets_sent"], 58_593)
        self.assertEqual(parsed["packets_lost"], 58_593 - 46_875)
        self.assertEqual(parsed["duration_s"], 20.0)
        self.assertEqual(parsed["offered_rate_bps"], 3_000_000)

    def test_sum_only_layout(self):
        doc = {
            "start": {"test_start": {"duration": 10, "target_bitrate": 5_000_000}},
            "end": {"sum": {
                "bits_per_second": 4_800_000.0, "bytes": 6_000_000,
                "packets": 58_593, "seconds": 10.0,
                "jitter_ms": 0.5, "lost_percent": 4.0,
            }},
        }
        parsed = metrics.parse_iperf3_udp_json(doc, offered_rate_bps=5_000_000)
        self.assertEqual(parsed["achieved_goodput_bps"], 4_800_000.0)
        self.assertEqual(parsed["jitter_ms"], 0.5)
        self.assertEqual(parsed["loss_percent"], 4.0)
        self.assertEqual(parsed["offered_rate_bps"], 5_000_000)
        # sent unknown -> derived from received count and loss percentage
        self.assertAlmostEqual(parsed["packets_sent"], 58_593 / 0.96, delta=1)

    def test_sender_side_sum_layout(self):
        doc = {
            "start": {"test_start": {"duration": 20}},
            "end": {"sum": {"bits_per_second": 3_000_000.0, "bytes": 7_500_000,
                            "packets": 58_593, "seconds": 20.0}},
        }
        parsed = metrics.parse_iperf3_udp_json(doc)
        self.assertEqual(parsed["achieved_goodput_bps"], 3_000_000.0)
        self.assertEqual(parsed["packets_sent"], 58_593)
        self.assertIsNone(parsed["jitter_ms"])

    def test_file_input_and_missing_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "iperf.json"
            path.write_text(json.dumps({
                "start": {"test_start": {}},
                "end": {"sum": {"seconds": 5.0, "bytes": 1250}},
            }), encoding="utf-8")
            parsed = metrics.parse_iperf3_udp_json(os.fspath(path))
        self.assertEqual(parsed["duration_s"], 5.0)
        self.assertEqual(parsed["bytes_received"], 1250)
        self.assertAlmostEqual(parsed["achieved_goodput_bps"], 1250 * 8 / 5.0)
        self.assertIsNone(parsed["packets_sent"])
        self.assertIsNone(parsed["offered_rate_bps"])

    def test_rejects_non_object(self):
        with self.assertRaises(metrics.MetricsParseError):
            metrics.parse_iperf3_udp_json("[1, 2, 3]")


class PingParsingTest(unittest.TestCase):
    def _ping_text(self, base_epoch, count=10, with_summary=True):
        lines = ["PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data."]
        rtts = [1.0 + 0.1 * i for i in range(count)]
        for i, rtt in enumerate(rtts, start=1):
            stamp = base_epoch + i * 0.5
            lines.append(
                f"[{stamp:.6f}] 64 bytes from 10.10.0.2: icmp_seq={i} "
                f"ttl=64 time={rtt:.3f} ms"
            )
        if with_summary:
            lines.append(f"{count} packets transmitted, {count - 1} received, "
                         f"10% packet loss, time 4500ms")
        return "\n".join(lines) + "\n"

    def test_samples_and_aggregate_stats(self):
        result = metrics.parse_ping_output(self._ping_text(1700000000.0))
        self.assertEqual(len(result["samples"]), 10)
        self.assertEqual(result["transmitted"], 10)
        self.assertEqual(result["received"], 9)
        self.assertEqual(result["loss_pct"], 10.0)
        self.assertAlmostEqual(result["rtt_min_ms"], 1.0)
        self.assertAlmostEqual(result["rtt_max_ms"], 1.9)
        self.assertAlmostEqual(result["rtt_avg_ms"], sum(1.0 + 0.1 * i for i in range(10)) / 10)
        # nearest-rank p95 of 10 samples is the 10th smallest (index 9)
        self.assertAlmostEqual(result["rtt_p95_ms"], 1.9)

    def test_phase_slicing_with_run_start_epoch(self):
        base = 1700000000.0
        result = metrics.parse_ping_output(
            self._ping_text(base, count=120),
            phase_windows=[
                {"phase_id": "uncongested", "start_s": 10, "end_s": 30},
            ],
            probe_interval_s=0.5,
            run_start_epoch_s=base,
        )
        phase = result["phases"]["uncongested"]
        # samples at rel 10.5 .. 30.0 (interval 0.5, first sample at 0.5)
        expected_count = 40
        self.assertEqual(phase["received"], expected_count)
        self.assertEqual(phase["transmitted"], expected_count)
        self.assertEqual(phase["loss_pct"], 0.0)

    def test_phase_slicing_without_timestamps_uses_interval(self):
        text = "\n".join(
            f"64 bytes from 10.10.0.2: icmp_seq={i} ttl=64 time={1.0 + 0.01 * i:.3f} ms"
            for i in range(1, 121)
        )
        result = metrics.parse_ping_output(
            text,
            phase_windows=[{"phase_id": "congested", "start_s": 40, "end_s": 60}],
            probe_interval_s=0.5,
        )
        phase = result["phases"]["congested"]
        self.assertEqual(phase["received"], 40)
        self.assertGreater(phase["rtt_avg_ms"], 0)


class LinkUtilizationTest(unittest.TestCase):
    def _sample(self, elapsed, tx_bytes, tx_dropped=0, capacity=100_000_000):
        return LinkCounterSample(
            elapsed_s=elapsed, link_id="s2-s4", endpoints=("s2", "s4"),
            interface_name="s2-eth2", capacity_bps=capacity,
            tx_bytes=tx_bytes, rx_bytes=0, tx_packets=tx_bytes // 1024, rx_packets=0,
            tx_dropped=tx_dropped, rx_dropped=0,
        )

    def test_jsonl_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "link_counters.jsonl"
            sample = self._sample(0.0, 0)
            path.write_text(json.dumps(sample.to_dict()) + "\n", encoding="utf-8")
            parsed = metrics.parse_link_counters_jsonl(path)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].to_dict(), sample.to_dict())

    def test_per_phase_throughput_and_utilization(self):
        samples = [
            self._sample(0.0, 0),
            self._sample(10.0, 1_000_000),
            self._sample(30.0, 6_000_000),
            self._sample(40.0, 6_000_000),
            self._sample(60.0, 30_000_000, tx_dropped=5_000_000),
        ]
        phases = ({"phase_id": "uncongested", "start_s": 10, "end_s": 30},
                  {"phase_id": "congested", "start_s": 40, "end_s": 60})
        result = metrics.compute_link_utilization(samples, phases)

        uncongested = result["uncongested"]["s2-s4"]
        self.assertEqual(uncongested["tx_bytes"], 5_000_000)
        self.assertEqual(uncongested["rx_bytes"], 0)
        expected_throughput = 5_000_000 * 8 / 20
        self.assertAlmostEqual(uncongested["throughput_bps"], expected_throughput)
        self.assertAlmostEqual(
            uncongested["utilization_ratio"], expected_throughput / 100_000_000)
        # peak = max interval utilisation within the window series:
        # for the uncongested window the series is [t=10, t=30], so the
        # interval throughput is (6_000_000-1_000_000)*8/20 over 20 s.
        self.assertAlmostEqual(uncongested["peak_utilization_ratio"],
                               (6_000_000 - 1_000_000) * 8 / 20 / 100_000_000)

        congested = result["congested"]["s2-s4"]
        self.assertEqual(congested["tx_bytes"], 24_000_000)
        self.assertEqual(congested["tx_dropped"], 5_000_000)
        self.assertAlmostEqual(congested["throughput_bps"], 24_000_000 * 8 / 20)

    def test_empty_window_yields_zeros(self):
        result = metrics.compute_link_utilization(
            [self._sample(5.0, 123)],
            ({"phase_id": "uncongested", "start_s": 10, "end_s": 30},),
        )
        stats = result["uncongested"]["s2-s4"]
        self.assertEqual(stats["throughput_bps"], 0.0)
        self.assertEqual(stats["utilization_ratio"], 0.0)


class ControllerEventsTest(unittest.TestCase):
    def _event(self, monotonic_s, event_type, dpid=1):
        return ControllerEvent(
            timestamp_s=1700000000.0 + monotonic_s, monotonic_s=monotonic_s,
            event_type=event_type, dpid=dpid, switch_id="s1", detail={},
        )

    def test_parse_and_summarize(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "controller_events.jsonl"
            events = [
                self._event(0.1, "switch_connected", 1),
                self._event(0.2, "switch_connected", 2),
                self._event(0.3, "switch_connected", 2),  # duplicate dpid
                self._event(0.4, "flow_mod_install"),
                self._event(0.5, "flow_mod_install"),
                self._event(5.0, "flow_mod_remove"),
            ]
            with open(path, "w", encoding="utf-8") as fh:
                for event in events:
                    fh.write(json.dumps(event.to_dict()) + "\n")
            parsed = metrics.parse_controller_events_jsonl(path)
            self.assertEqual(len(parsed), 6)
            summary = metrics.summarize_controller_events(parsed, trial_start_monotonic_s=1.0)
        self.assertEqual(summary["connected_switches"], 2)
        self.assertEqual(summary["initial_rules_installed"], 2)
        self.assertEqual(summary["mid_trial_rule_changes"], 1)
        self.assertEqual(summary["total_rule_changes"], 3)

    def test_missing_file_behaviour_is_caller_responsibility(self):
        # The runner treats a missing events file as "no events"; parse of a
        # blank file yields nothing.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text("\n\n", encoding="utf-8")
            self.assertEqual(metrics.parse_controller_events_jsonl(path), [])


# ---------------------------------------------------------------------------
# Summary document helpers
# ---------------------------------------------------------------------------


def sample_summary(**overrides):
    doc = {
        "schema": "mapleleaf.summary-v1",
        "execution_mode": "live-mininet",
        "experiment_id": "m2b-conventional-baseline",
        "run_id": "m2b-run-001",
        "trial_index": 1,
        "topology_id": "diamond-v1",
        "workload_id": "diamond-baseline-udp-v1",
        "seed": 42,
        "policy_id": "conventional-shortest-path",
        "policy_version": 1,
        "expected_route": ["h1", "s1", "s2", "s4", "h2"],
        "bottleneck_link_id": "s2-s4",
        "bottleneck_capacity_bps": 10_000_000,
        "measurement_intervals": {"link_poll_interval_s": 1.0, "probe_interval_s": 0.5},
        "phases": {
            "uncongested": {
                "flows": [{
                    "flow_id": "f1", "offered_rate_bps": 1_000_000,
                    "measured_goodput_bps": 980_000.0,
                    "loss_pct": 0.0, "jitter_ms": 0.1,
                }],
                "aggregate": {"offered_rate_bps": 1_000_000,
                              "goodput_bps": 980_000.0, "loss_pct": 0.0},
                "probe_rtt": {
                    "transmitted": 40, "received": 40, "loss_pct": 0.0,
                    "rtt_min_ms": 1.0, "rtt_avg_ms": 1.2,
                    "rtt_max_ms": 1.5, "rtt_p95_ms": 1.4,
                },
                "links": {
                    "s2-s4": {
                        "capacity_bps": 10_000_000, "throughput_bps": 1_000_000.0,
                        "utilization_ratio": 0.1, "tx_bytes": 2_500_000, "rx_bytes": 0,
                        "tx_dropped": 0, "rx_dropped": 0,
                        "peak_utilization_ratio": 0.11,
                    }
                },
            },
            "congested": {
                "flows": [{
                    "flow_id": "f1", "offered_rate_bps": 4_000_000,
                    "measured_goodput_bps": 2_500_000.0,
                    "loss_pct": 37.5, "jitter_ms": 0.3,
                }],
                "aggregate": {"offered_rate_bps": 4_000_000,
                              "goodput_bps": 2_500_000.0, "loss_pct": 37.5},
                "probe_rtt": None,
                "links": {
                    "s2-s4": {
                        "capacity_bps": 10_000_000, "throughput_bps": 9_800_000.0,
                        "utilization_ratio": 0.98, "tx_bytes": 24_500_000, "rx_bytes": 0,
                        "tx_dropped": 9_000_000, "rx_dropped": 0,
                        "peak_utilization_ratio": 0.99,
                    }
                },
            },
        },
        "controller": {
            "connected_switches": 4, "initial_rules_installed": 24,
            "mid_trial_rule_changes": 0, "total_rule_changes": 24,
            "static_route_retained": True,
        },
        "teardown": {"clean": True, "leftover_bridges": [], "leftover_interfaces": []},
        "baseline_checks": {
            "uncongested_delivered": True, "congested_bottleneck_confirmed": True,
            "static_route_retained": True, "teardown_clean": True,
        },
    }
    doc.update(overrides)
    return doc


class SummaryValidationTest(unittest.TestCase):
    def test_valid_document_round_trip(self):
        doc = sample_summary()
        metrics.validate_summary(doc)
        text = metrics.summary_json_text(doc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.json"
            metrics.write_summary(path, doc)
            loaded = metrics.read_summary(path)
        self.assertEqual(loaded, doc)
        self.assertEqual(metrics.summary_json_text(doc), text)

    def test_rejects_bad_schema_and_mode(self):
        metrics.validate_summary(sample_summary())
        for mutation in (
            lambda d: d.update({"schema": "mapleleaf.other-v1"}),
            lambda d: d.update({"execution_mode": "live"}),
            lambda d: d.update({"trial_index": 0}),
            lambda d: d.update({"expected_route": ["h1"]}),
            lambda d: d.update({"bottleneck_capacity_bps": 0}),
            lambda d: d["controller"].update({"mid_trial_rule_changes": -1}),
            lambda d: d["teardown"].update({"leftover_bridges": "s1"}),
            lambda d: d["baseline_checks"].update({"teardown_clean": "yes"}),
        ):
            doc = sample_summary()
            mutation(doc)
            with self.assertRaises(metrics.SummaryValidationError):
                metrics.validate_summary(doc)

    def test_missing_and_unknown_keys_rejected(self):
        for key in list(sample_summary().keys()):
            doc = sample_summary()
            del doc[key]
            with self.assertRaises(metrics.SummaryValidationError):
                metrics.validate_summary(doc)
        doc = sample_summary()
        doc["unexpected"] = True
        with self.assertRaises(metrics.SummaryValidationError):
            metrics.validate_summary(doc)
        doc = sample_summary()
        del doc["phases"]["uncongested"]
        with self.assertRaises(metrics.SummaryValidationError):
            metrics.validate_summary(doc)

    def test_missing_phase_flow_fields_rejected(self):
        doc = sample_summary()
        del doc["phases"]["congested"]["flows"][0]["loss_pct"]
        with self.assertRaises(metrics.SummaryValidationError):
            metrics.validate_summary(doc)
        doc = sample_summary()
        doc["phases"]["uncongested"]["aggregate"]["goodput_bps"] = "x"
        with self.assertRaises(metrics.SummaryValidationError):
            metrics.validate_summary(doc)


class SchemaSyncTest(unittest.TestCase):
    """The JSON schema file and validate_summary must enforce the same shape."""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SUMMARY_SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.required = cls.schema["required"]
        cls.properties = cls.schema["properties"]

    def test_schema_metadata(self):
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["properties"]["schema"]["const"], metrics.SCHEMA_NAME)
        self.assertEqual(self.schema["additionalProperties"], False)

    def test_top_level_keys_mirror_validator(self):
        doc = sample_summary()
        metrics.validate_summary(doc)  # baseline is valid
        for key in self.required:
            broken = sample_summary()
            del broken[key]
            with self.assertRaises(metrics.SummaryValidationError, msg=key):
                metrics.validate_summary(broken)
        self.assertEqual(
            set(self.properties),
            set(metrics._TOP_REQUIRED) | set(metrics._TOP_OPTIONAL),
            "schema properties and validator key set must match",
        )
        doc = sample_summary()
        doc["rogue_key"] = 1
        with self.assertRaises(metrics.SummaryValidationError):
            metrics.validate_summary(doc)

    def test_phase_and_link_definitions_match_validator(self):
        phase_properties = set(self.schema["properties"]["phases"]["properties"])
        self.assertEqual(phase_properties, set(metrics.PHASE_IDS))
        self.assertEqual(
            set(self.schema["$defs"]["phase"]["required"]),
            {"flows", "aggregate", "probe_rtt", "links"},
        )
        self.assertEqual(
            set(self.schema["$defs"]["link_stats"]["required"]),
            set(metrics._LINK_STAT_KEYS),
        )
        self.assertEqual(
            set(self.schema["properties"]["controller"]["required"]),
            set(metrics._CONTROLLER_KEYS),
        )
        self.assertEqual(
            set(self.schema["properties"]["teardown"]["required"]),
            set(metrics._TEARDOWN_KEYS),
        )
        self.assertEqual(
            set(self.schema["properties"]["baseline_checks"]["required"]),
            set(metrics._BASELINE_KEYS),
        )


class CompareSummariesTest(unittest.TestCase):
    def test_identical_summaries_match_with_zero_variability(self):
        a, b = sample_summary(), sample_summary()
        comparison = metrics.compare_summaries(a, b)
        self.assertTrue(comparison["matches"])
        self.assertEqual(comparison["mismatches"], [])
        self.assertTrue(comparison["expected_route_match"])
        self.assertTrue(comparison["seed_match"])
        self.assertTrue(comparison["schedule_match"])
        for phase_variability in comparison["phase_variability"].values():
            for entry in phase_variability.values():
                # Null-valued entries (e.g. absent probe RTT) stay null;
                # measured quantities must show zero variability.
                if entry["a"] is not None:
                    self.assertEqual(entry["delta"], 0.0)
                    self.assertEqual(entry["relative_delta"], 0.0)
                else:
                    self.assertIsNone(entry["delta"])

    def test_config_mismatches_reported(self):
        a = sample_summary()
        b = sample_summary()
        b["expected_route"] = ["h1", "s1", "s3", "s4", "h2"]
        b["seed"] = 7
        b["phases"]["congested"]["flows"][0]["offered_rate_bps"] = 3_000_000
        comparison = metrics.compare_summaries(a, b)
        self.assertFalse(comparison["matches"])
        self.assertFalse(comparison["expected_route_match"])
        self.assertFalse(comparison["seed_match"])
        self.assertFalse(comparison["schedule_match"])

    def test_variability_values(self):
        a = sample_summary()
        b = sample_summary()
        congested_a = a["phases"]["congested"]["aggregate"]
        congested_b = b["phases"]["congested"]["aggregate"]
        congested_b["goodput_bps"] = congested_a["goodput_bps"] * 2
        congested_b["loss_pct"] = 40.0
        comparison = metrics.compare_summaries(a, b)
        congested = comparison["phase_variability"]["congested"]
        self.assertAlmostEqual(congested["aggregate_goodput_bps"]["delta"],
                               congested_a["goodput_bps"])
        self.assertAlmostEqual(congested["aggregate_goodput_bps"]["relative_delta"], 1.0)
        self.assertAlmostEqual(congested["aggregate_loss_pct"]["delta"], 2.5)
        self.assertEqual(congested["bottleneck_utilization_ratio"]["delta"], 0.0)


if __name__ == "__main__":
    unittest.main()
