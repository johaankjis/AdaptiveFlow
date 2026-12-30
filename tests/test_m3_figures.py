"""Tests for the M3 visualization additions (Worker 3).

Standard-library parts (validation, view models, CLI plumbing) run
everywhere; rendering tests are skipped when matplotlib is not installed.
All trial summaries and decision records used here are SYNTHETIC FIXTURES
and must never be presented as measured results.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf.metrics import build_summary

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATE_FIGURES = REPO_ROOT / "scripts" / "generate_figures.py"

try:
    from visualization import (
        VisualizationInputError,
        build_decision_view_models,
        validate_decision_record,
    )
    from visualization.m3_figures import read_decision_log
    HAVE_VISUALIZATION = True
except ImportError:  # pragma: no cover
    HAVE_VISUALIZATION = False

try:
    import matplotlib
    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _summary(policy_id: str, run_id: str) -> dict:
    """Synthetic trial summary (NOT measured data)."""
    return build_summary(
        execution_mode="offline-dry-run",
        experiment_id="m3-synthetic-fixture",
        run_id=run_id,
        trial_index=1,
        topology_id="diamond-v1",
        workload_id="diamond-baseline-udp-v1",
        seed=42,
        policy_id=policy_id,
        policy_version=1,
        expected_route=["h1", "s1", "s2", "s4", "h2"],
        bottleneck_link_id="s2-s4",
        bottleneck_capacity_bps=10_000_000,
        link_poll_interval_s=0.5,
        probe_interval_s=0.5,
        phases=_phases(),
        controller={
            "connected_switches": 4,
            "initial_rules_installed": 14,
            "mid_trial_rule_changes": 0,
            "total_rule_changes": 14,
            "static_route_retained": True,
        },
        teardown={"clean": True, "leftover_bridges": [], "leftover_interfaces": []},
        baseline_checks={
            "uncongested_delivered": True,
            "congested_bottleneck_confirmed": True,
            "static_route_retained": True,
            "teardown_clean": True,
        },
    )


def _phases() -> dict:
    def phase(offered, goodput, loss, rtt_avg, rtt_p95, util):
        return {
            "flows": [
                {
                    "flow_id": "flow-1",
                    "offered_rate_bps": offered,
                    "measured_goodput_bps": goodput,
                    "loss_pct": loss,
                    "jitter_ms": 0.2,
                }
            ],
            "aggregate": {
                "offered_rate_bps": offered,
                "goodput_bps": goodput,
                "loss_pct": loss,
            },
            "probe_rtt": {
                "transmitted": 40,
                "received": 40,
                "loss_pct": 0.0,
                "rtt_min_ms": rtt_avg - 3.0,
                "rtt_avg_ms": rtt_avg,
                "rtt_max_ms": rtt_p95 + 10.0,
                "rtt_p95_ms": rtt_p95,
            },
            "links": {
                "s2-s4": {
                    "capacity_bps": 10_000_000,
                    "throughput_bps": goodput,
                    "utilization_ratio": util,
                    "tx_bytes": 1_000_000,
                    "rx_bytes": 1_000_000,
                    "tx_dropped": 0,
                    "rx_dropped": 0,
                    "peak_utilization_ratio": util,
                }
            },
        }

    return {
        "uncongested": phase(8_000_000, 7_900_000, 0.5, 33.2, 38.0, 0.79),
        "congested": phase(20_000_000, 9_600_000, 52.0, 55.0, 80.0, 0.96),
    }


def _decision_record(**overrides) -> dict:
    record = {
        "schema": "mapleleaf.decision-log-v1",
        "policy_id": "reactive-congestion-v1",
        "timestamp_s": 1780.123,
        "monotonic_s": 45.5,
        "action": "switch-route",
        "route": ["h1", "s1", "s3", "s4", "h2"],
        "previous_route": ["h1", "s1", "s2", "s4", "h2"],
        "trigger_link_id": "s2-s4",
        "trigger_utilization": 0.86,
        "high_threshold": 0.8,
        "low_threshold": 0.5,
        "decision_latency_s": 0.008,
        "reason": "utilization above high threshold",
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------------------
# Decision-record validation (stdlib only)
# ---------------------------------------------------------------------------

@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
class DecisionRecordValidationTest(unittest.TestCase):
    """Every decision record must validate against the M3 contract."""

    def test_valid_record_builds_view_model(self):
        from visualization import validate_decision_record as vdr
        vm = vdr(_decision_record(), index=1)
        self.assertEqual(vm.action, "switch-route")
        self.assertEqual(vm.policy_id, "reactive-congestion-v1")
        self.assertEqual(vm.trigger_link_id, "s2-s4")
        self.assertAlmostEqual(vm.trigger_utilization, 0.86)
        self.assertEqual(vm.route, ("h1", "s1", "s3", "s4", "h2"))

    def test_bad_schema_rejected(self):
        record = _decision_record(schema="wrong")
        with self.assertRaises(VisualizationInputError) as ctx:
            validate_decision_record(record, 3)
        self.assertIn("#3", str(ctx.exception))
        self.assertIn("schema", str(ctx.exception))

    def test_bad_action_rejected(self):
        record = _decision_record(action="reroute")
        with self.assertRaises(VisualizationInputError) as ctx:
            validate_decision_record(record, 1)
        self.assertIn("action", str(ctx.exception))

    def test_switch_route_requires_trigger(self):
        record = _decision_record(trigger_link_id=None, trigger_utilization=None)
        with self.assertRaises(VisualizationInputError) as ctx:
            validate_decision_record(record, 1)
        self.assertIn("trigger", str(ctx.exception))

    def test_missing_field_rejected(self):
        record = _decision_record()
        del record["monotonic_s"]
        with self.assertRaises(VisualizationInputError) as ctx:
            validate_decision_record(record, 1)
        self.assertIn("monotonic_s", str(ctx.exception))

    def test_non_numeric_utilization_rejected(self):
        record = _decision_record(trigger_utilization="high")
        with self.assertRaises(VisualizationInputError):
            validate_decision_record(record, 1)

    def test_inverted_thresholds_rejected(self):
        record = _decision_record(high_threshold=0.5, low_threshold=0.8)
        with self.assertRaises(VisualizationInputError) as ctx:
            validate_decision_record(record, 1)
        self.assertIn("threshold", str(ctx.exception))

    def test_non_mapping_rejected(self):
        with self.assertRaises(VisualizationInputError):
            validate_decision_record(["not", "a", "mapping"], 1)

    def test_build_view_models_sorts_by_monotonic_time(self):
        records = [
            _decision_record(monotonic_s=30.0),
            _decision_record(monotonic_s=10.0, action="keep-route",
                             trigger_link_id=None, trigger_utilization=None),
            _decision_record(monotonic_s=20.0),
        ]
        vms = build_decision_view_models(records)
        self.assertEqual([vm.monotonic_s for vm in vms], [10.0, 20.0, 30.0])

    def test_build_view_models_rejects_invalid_record(self):
        records = [_decision_record(), _decision_record(action="bogus")]
        with self.assertRaises(VisualizationInputError):
            build_decision_view_models(records)


@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
class DecisionLogReadingTest(unittest.TestCase):
    """JSONL decision-log parsing."""

    def test_read_decision_log_parses_jsonl(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text(
                "\n"
                + json.dumps(_decision_record(monotonic_s=1.0)) + "\n"
                + json.dumps(_decision_record(monotonic_s=2.0,
                                              action="keep-route",
                                              trigger_link_id=None,
                                              trigger_utilization=None)) + "\n",
                encoding="utf-8",
            )
            records = read_decision_log(path)
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]["schema"], "mapleleaf.decision-log-v1")

    def test_read_decision_log_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(VisualizationInputError):
                read_decision_log(Path(tmp) / "nope.jsonl")

    def test_read_decision_log_bad_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text("{not json\n", encoding="utf-8")
            with self.assertRaises(VisualizationInputError) as ctx:
                read_decision_log(path)
            self.assertIn("line 1", str(ctx.exception))


# ---------------------------------------------------------------------------
# Rendering tests (require matplotlib)
# ---------------------------------------------------------------------------

@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
@unittest.skipUnless(MATPLOTLIB_AVAILABLE, "matplotlib not installed")
class M3FigureRenderingTest(unittest.TestCase):
    """Rendering tests; they only run where matplotlib is installed."""

    def test_policy_comparison_figure(self):
        from visualization import figure_policy_comparison
        from visualization.data import build_view_models

        baseline = build_view_models([_summary("conventional-shortest-path", "b1")])
        reactive = build_view_models([_summary("reactive-congestion-v1", "r1")])
        fig = figure_policy_comparison(baseline, reactive, synthetic=True)
        self.assertEqual(len(fig.axes), 3)
        import matplotlib.pyplot as plt
        plt.close(fig)

    def test_policy_comparison_requires_view_models(self):
        from visualization import figure_policy_comparison

        with self.assertRaises(VisualizationInputError):
            figure_policy_comparison([], [])
        try:
            from visualization.data import build_view_models
        except ImportError:  # pragma: no cover
            self.skipTest("visualization.data unavailable")
        baseline = build_view_models([_summary("conventional-shortest-path", "b1")])
        with self.assertRaises(VisualizationInputError):
            figure_policy_comparison(baseline, [])

    def test_timeline_with_zero_changes_renders(self):
        from visualization import figure_route_change_timeline

        records = [
            _decision_record(monotonic_s=10.0, action="keep-route",
                             trigger_link_id=None, trigger_utilization=None),
            _decision_record(monotonic_s=20.0, action="keep-route",
                             trigger_link_id=None, trigger_utilization=None),
        ]
        fig = figure_route_change_timeline(records, synthetic=False)
        import matplotlib.pyplot as plt
        plt.close(fig)

    def test_timeline_with_switches_renders(self):
        from visualization import figure_route_change_timeline

        records = [
            _decision_record(monotonic_s=10.0, action="keep-route",
                             trigger_link_id=None, trigger_utilization=None),
            _decision_record(monotonic_s=45.5),
            _decision_record(monotonic_s=80.0, action="switch-route",
                             route=["h1", "s1", "s2", "s4", "h2"],
                             previous_route=["h1", "s1", "s3", "s4", "h2"],
                             trigger_link_id="s1-s3",
                             trigger_utilization=0.31),
        ]
        fig = figure_route_change_timeline(records, synthetic=True)
        import matplotlib.pyplot as plt
        plt.close(fig)

    def test_timeline_rejects_invalid_records(self):
        from visualization import figure_route_change_timeline

        with self.assertRaises(VisualizationInputError):
            figure_route_change_timeline([{"schema": "wrong"}])

    def test_decision_flowchart_renders(self):
        from visualization import figure_decision_flowchart

        fig = figure_decision_flowchart()
        import matplotlib.pyplot as plt
        plt.close(fig)

    def test_generate_m3_figures_writes_formats(self):
        from visualization import generate_m3_figures

        with tempfile.TemporaryDirectory() as tmp:
            baseline = [_summary("conventional-shortest-path", "b1")]
            reactive = [_summary("reactive-congestion-v1", "r1")]
            records = [
                _decision_record(monotonic_s=45.5),
                _decision_record(monotonic_s=50.0, action="keep-route",
                                 trigger_link_id=None, trigger_utilization=None),
            ]
            written = generate_m3_figures(
                baseline, reactive, records, tmp, formats=("pdf", "svg", "png")
            )
            self.assertEqual(len(written), 9)  # 3 figures x 3 formats
            for path in written:
                self.assertTrue(Path(path).is_file(), f"missing {path}")
            names = {Path(p).name for p in written}
            self.assertEqual(
                names,
                {
                    "policy-comparison.pdf", "policy-comparison.svg", "policy-comparison.png",
                    "route-change-timeline.pdf", "route-change-timeline.svg",
                    "route-change-timeline.png",
                    "decision-flowchart.pdf", "decision-flowchart.svg",
                    "decision-flowchart.png",
                },
            )


@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
@unittest.skipUnless(MATPLOTLIB_AVAILABLE, "matplotlib not installed")
class M3CommandLineTest(unittest.TestCase):
    """End-to-end CLI test with --decision-log and comparison summaries."""

    def test_cli_generates_m3_figures(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary_path = Path(tmp) / "summary.json"
            summary_path.write_text(
                json.dumps(_summary("conventional-shortest-path", "b1")),
                encoding="utf-8",
            )
            reactive_summary = _summary("reactive-congestion-v1", "r1")
            reactive_path = Path(tmp) / "reactive-summary.json"
            reactive_path.write_text(json.dumps(reactive_summary), encoding="utf-8")
            log_path = Path(tmp) / "decisions.jsonl"
            log_path.write_text(
                json.dumps(_decision_record()) + "\n", encoding="utf-8"
            )
            out = Path(tmp) / "figs"
            result = subprocess.run(
                [
                    sys.executable, str(GENERATE_FIGURES),
                    "--summary", str(summary_path),
                    "--decision-log", str(log_path),
                    "--compare-baseline", str(summary_path),
                    "--compare-reactive", str(reactive_path),
                    "--output-dir", str(out),
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in ("policy-comparison", "route-change-timeline", "decision-flowchart"):
                self.assertTrue((out / f"{name}.png").is_file(), result.stdout)


if __name__ == "__main__":
    unittest.main()
