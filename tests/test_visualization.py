"""Standard-library tests for the M2C visualization package.

Runs on ZimaOS T3 without matplotlib/networkx: the ``visualization``
package must import with the Python standard library only, and all data
handling (loading, validation, view models) is tested without plotting
dependencies.  Rendering tests are skipped when matplotlib is not
installed (they always run on the Ubuntu figure-generation host).

All summaries used here are SYNTHETIC FIXTURES (``offline-dry-run``
execution mode).  They must never be presented as measured results.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf.metrics import SummaryValidationError, build_summary

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATE_FIGURES = REPO_ROOT / "scripts" / "generate_figures.py"

try:
    from visualization import (
        build_view_models,
        load_trial_summary,
        validation_issues,
    )
    HAVE_VISUALIZATION = True
except ImportError:  # pragma: no cover - the package must exist for M2C
    HAVE_VISUALIZATION = False

try:
    import matplotlib

    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False


def _summary(run_id: str, trial_index: int) -> dict:
    """Synthetic trial summary for the diamond topology (NOT measured data)."""
    return build_summary(
        execution_mode="offline-dry-run",
        experiment_id="m2c-synthetic-fixture",
        run_id=run_id,
        trial_index=trial_index,
        topology_id="diamond-v1",
        workload_id="diamond-baseline-udp-v1",
        seed=42,
        policy_id="conventional-shortest-path",
        policy_version=1,
        expected_route=["h1", "s1", "s2", "s4", "h2"],
        bottleneck_link_id="s2-s4",
        bottleneck_capacity_bps=10_000_000,
        link_poll_interval_s=0.5,
        probe_interval_s=0.5,
        phases={
            "uncongested": {
                "flows": [
                    {
                        "flow_id": "flow-1",
                        "offered_rate_bps": 8_000_000,
                        "measured_goodput_bps": 7_900_000,
                        "loss_pct": 0.5,
                        "jitter_ms": 0.2,
                    }
                ],
                "aggregate": {
                    "offered_rate_bps": 8_000_000,
                    "goodput_bps": 7_900_000,
                    "loss_pct": 0.5,
                },
                "probe_rtt": {
                    "transmitted": 40,
                    "received": 40,
                    "loss_pct": 0.0,
                    "rtt_min_ms": 30.1,
                    "rtt_avg_ms": 33.2,
                    "rtt_max_ms": 40.0,
                    "rtt_p95_ms": 38.0,
                },
                "links": {
                    "s2-s4": {
                        "capacity_bps": 10_000_000,
                        "throughput_bps": 7_900_000,
                        "utilization_ratio": 0.79,
                        "tx_bytes": 1_000_000,
                        "rx_bytes": 1_000_000,
                        "tx_dropped": 0,
                        "rx_dropped": 0,
                        "peak_utilization_ratio": 0.85,
                    }
                },
            },
            "congested": {
                "flows": [
                    {
                        "flow_id": "flow-1",
                        "offered_rate_bps": 20_000_000,
                        "measured_goodput_bps": 9_600_000,
                        "loss_pct": 52.0,
                        "jitter_ms": 1.4,
                    }
                ],
                "aggregate": {
                    "offered_rate_bps": 20_000_000,
                    "goodput_bps": 9_600_000,
                    "loss_pct": 52.0,
                },
                "probe_rtt": {
                    "transmitted": 40,
                    "received": 38,
                    "loss_pct": 5.0,
                    "rtt_min_ms": 42.0,
                    "rtt_avg_ms": 55.0,
                    "rtt_max_ms": 90.0,
                    "rtt_p95_ms": 80.0,
                },
                "links": {
                    "s2-s4": {
                        "capacity_bps": 10_000_000,
                        "throughput_bps": 9_600_000,
                        "utilization_ratio": 0.96,
                        "tx_bytes": 3_000_000,
                        "rx_bytes": 3_000_000,
                        "tx_dropped": 5000,
                        "rx_dropped": 0,
                        "peak_utilization_ratio": 1.0,
                    }
                },
            },
        },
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


def _write_summary(path: Path, run_id: str, trial_index: int) -> Path:
    path.write_text(json.dumps(_summary(run_id, trial_index)), encoding="utf-8")
    return path


@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
class VisualizationInputTest(unittest.TestCase):
    """Loading and validation of trial summaries for figure generation."""

    def test_load_valid_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_summary(Path(tmp) / "summary.json", "fixture-001", 1)
            summary = load_trial_summary(path)
            self.assertEqual(summary["run_id"], "fixture-001")

    def test_load_missing_file_raises_input_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Exception) as ctx:
                load_trial_summary(Path(tmp) / "does-not-exist.json")
            self.assertIn("does-not-exist", str(ctx.exception))

    def test_load_invalid_summary_raises_input_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.json"
            path.write_text('{"schema": "wrong"}', encoding="utf-8")
            with self.assertRaises(Exception):
                load_trial_summary(path)

    def test_validation_issues_reports_problems(self):
        summary = _summary("fixture-002", 2)
        issues = validation_issues(summary)
        self.assertEqual(issues, [])
        broken = json.loads(json.dumps(_summary("fixture-004", 4)))
        broken["phases"]["uncongested"]["aggregate"]["goodput_bps"] = None
        issues = validation_issues(broken)
        self.assertTrue(issues, "a summary with a null goodput must report at least one issue")
        self.assertTrue(any("goodput_bps is null" in i for i in issues))

    def test_view_model_extraction(self):
        summary = _summary("fixture-003", 3)
        models = build_view_models([summary])
        self.assertEqual(len(models), 1)
        model = models[0]
        self.assertEqual(model.run_id, "fixture-003")
        self.assertEqual(model.trial_index, 3)
        self.assertEqual(model.policy_id, "conventional-shortest-path")
        self.assertEqual(model.execution_mode, "offline-dry-run")
        self.assertEqual(model.phases["congested"].goodput_bps, 9_600_000)
        self.assertEqual(model.phases["uncongested"].loss_pct, 0.5)
        self.assertAlmostEqual(model.phases["congested"].rtt_p95_ms, 80.0)
        self.assertAlmostEqual(model.phases["uncongested"].bottleneck_utilization_ratio, 0.79)

    def test_validation_issues_reports_problems(self):
        summary = _summary("fixture-002", 2)
        self.assertEqual(validation_issues(summary), [])
        broken = json.loads(json.dumps(_summary("fixture-004", 4)))
        broken["phases"]["uncongested"]["aggregate"]["goodput_bps"] = None
        issues = validation_issues(broken)
        self.assertTrue(issues, "a summary with a null goodput must report at least one issue")
        self.assertTrue(any("goodput_bps is null" in i for i in issues))


@unittest.skipUnless(HAVE_VISUALIZATION, "visualization package not importable")
@unittest.skipUnless(MATPLOTLIB_AVAILABLE, "matplotlib not installed")
class FigureRenderingTest(unittest.TestCase):
    """Rendering tests; they only run where matplotlib is installed."""

    def test_generate_all_figures_writes_formats(self):
        from visualization import generate_all_figures

        with tempfile.TemporaryDirectory() as tmp:
            summaries = [_summary("r1", 1), _summary("r2", 2)]
            topology = json.loads(
                (REPO_ROOT / "scenarios" / "diamond-v1.json").read_text(encoding="utf-8")
            )
            written = generate_all_figures(
                summaries, topology, Path(tmp), formats=("pdf", "svg", "png")
            )
            self.assertEqual(len(written), 15)  # 5 figures x 3 formats
            for path in written:
                self.assertTrue(Path(path).is_file(), f"missing {path}")


class GenerateFiguresCLITest(unittest.TestCase):
    """The scripts/generate_figures.py CLI must degrade gracefully."""

    def test_help_exits_zero(self):
        result = subprocess.run(
            [sys.executable, str(GENERATE_FIGURES), "--help"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            self.fail(f"--help must work without plotting libraries: {result.stderr}")
        self.assertEqual(result.returncode, 0)

    def test_missing_summary_argument_fails_cleanly(self):
        result = subprocess.run(
            [sys.executable, str(GENERATE_FIGURES)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
