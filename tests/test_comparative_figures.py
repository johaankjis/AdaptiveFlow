"""Contract tests for the M3.3 comparative research figures.

These tests are written from ``docs/m3.3-figure-contract.md`` (the binding
interface contract) alone, and are run against the real implementation of
``visualization/comparative.py`` and ``scripts/generate_comparative_figures.py``
at integration.  In a checkout where ``visualization.comparative`` does not
exist yet, the comparative test classes are skipped; the fixture-builder
tests always run, because ``tests/comparative_fixtures.py`` is this worker's
own code.  Figure tests additionally skip when matplotlib is unavailable
(the same pattern as ``tests/test_m3_figures.py``).

All trial data in these tests is SYNTHETIC
(``tests/comparative_fixtures.py``, ``execution_mode: "offline-dry-run"``);
nothing here is a measured result, and with N = 2 trials per policy no
statistical inference is ever drawn.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import io
import json
import math
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from mapleleaf import controller as ml_controller
from mapleleaf import decision_log as ml_decision_log
from mapleleaf import metrics as ml_metrics
from mapleleaf import workload as ml_workload

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:  # allow running this file directly
    sys.path.insert(0, str(TESTS_DIR))

import comparative_fixtures as fixtures  # noqa: E402

REPO_ROOT = TESTS_DIR.parent
CLI_SCRIPT = REPO_ROOT / "scripts" / "generate_comparative_figures.py"

try:
    from visualization import comparative  # noqa: E402

    HAVE_COMPARATIVE = True
except ImportError:  # pragma: no cover - checkout without the M3.3 module
    comparative = None
    HAVE_COMPARATIVE = False

try:
    import matplotlib  # noqa: E402

    MATPLOTLIB_AVAILABLE = True
except ImportError:  # pragma: no cover - development container
    matplotlib = None
    MATPLOTLIB_AVAILABLE = False


#: The seven figure keys, in contract order (section 6.1).
CONTRACT_FIGURE_KEYS = (
    "cmp-goodput",
    "cmp-packet-loss",
    "cmp-rtt",
    "cmp-bottleneck-utilization",
    "cmp-route-timeline",
    "cmp-rule-overhead",
    "cmp-combined-four-panel",
)
#: metric_rows order: metrics x PHASE_ORDER x POLICY_ORDER (section 5).
CONTRACT_METRIC_ORDER = (
    "goodput",
    "offered_rate",
    "packet_loss",
    "rtt_mean",
    "rtt_p95",
    "bottleneck_utilization",
)
CONTRACT_PHASE_ORDER = ("uncongested", "congested")
CONTRACT_POLICY_ORDER = (
    fixtures.POLICY_CONVENTIONAL,
    fixtures.POLICY_REACTIVE,
)
CONTRACT_METRIC_UNITS = {
    "goodput": "Mbit/s",
    "offered_rate": "Mbit/s",
    "packet_loss": "%",
    "rtt_mean": "ms",
    "rtt_p95": "ms",
    "bottleneck_utilization": "ratio",
}


def _norm(text: str) -> str:
    """Whitespace-normalized, lower-cased text for tolerant wording checks."""
    return re.sub(r"\s+", " ", text).strip().lower()


def _fig_text(fig) -> str:
    """Every text string drawn in ``fig`` (titles, labels, ticks, notes)."""
    from matplotlib.text import Text

    chunks = [t.get_text() for t in fig.findobj(Text)]
    for ax in fig.axes:
        chunks.append(ax.get_title())
        chunks.append(ax.get_xlabel())
        chunks.append(ax.get_ylabel())
    return "\n".join(chunks)


def _marker_points(fig) -> list:
    """(x, y) points of every marker drawn in ``fig``.

    Tolerant of implementation choice: covers Line2D markers *and*
    PathCollection (``scatter``) offsets.
    """
    points: list[tuple[float, float]] = []
    for ax in fig.axes:
        for line in ax.get_lines():
            if line.get_marker() in (None, "", "None", "none"):
                continue
            try:
                data = line.get_xydata()
            except Exception:  # pragma: no cover - defensive
                continue
            if data is None:
                continue
            for row in data:
                points.append((float(row[0]), float(row[1])))
        for collection in ax.collections:
            offsets = collection.get_offsets()
            if offsets is None or len(offsets) == 0:
                continue
            for row in offsets:
                points.append((float(row[0]), float(row[1])))
    return points


def _assert_close(testcase, first, second, message: str, rel_tol: float = 1e-6) -> None:
    testcase.assertTrue(
        math.isclose(first, second, rel_tol=rel_tol, abs_tol=1e-9),
        f"{message}: {first!r} != {second!r}",
    )


# ---------------------------------------------------------------------------
# Fixture builder (always runs; no implementation needed)
# ---------------------------------------------------------------------------


class FixtureBuilderTest(unittest.TestCase):
    """The synthetic run directories must parse with the real parsers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m33-fixtures-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _build(self, **kwargs):
        kwargs.setdefault("policy_id", fixtures.POLICY_REACTIVE)
        kwargs.setdefault("run_id", "fixture-run")
        return fixtures.build_run_dir(self.root, **kwargs)

    def _summary(self, run_dir) -> dict:
        return ml_metrics.read_summary(Path(run_dir) / "summary.json")

    def _events(self, run_dir):
        events, _ = ml_controller.read_controller_events(
            Path(run_dir) / "raw" / "controller_events.jsonl"
        )
        return events

    def test_conventional_run_dir_has_contract_layout(self):
        run = self._build(policy_id=fixtures.POLICY_CONVENTIONAL)
        for name in ("summary.json", "workload.json"):
            self.assertTrue((run / name).is_file(), name)
        for name in ("ping.log", "link_counters.jsonl", "controller_events.jsonl"):
            self.assertTrue((run / "raw" / name).is_file(), name)
        self.assertFalse((run / "raw" / "decision_log.jsonl").exists())
        self.assertFalse((run / "manifest.json").exists())

    def test_reactive_run_dir_has_decision_log(self):
        run = self._build()
        self.assertTrue((run / "raw" / "decision_log.jsonl").is_file())

    def test_summaries_validate_against_summary_v1(self):
        for policy_id in (fixtures.POLICY_CONVENTIONAL, fixtures.POLICY_REACTIVE):
            run = self._build(policy_id=policy_id)
            summary = self._summary(run)
            self.assertEqual(summary["policy_id"], policy_id)
            self.assertEqual(summary["execution_mode"], "offline-dry-run")
            self.assertEqual(summary["bottleneck_link_id"], fixtures.BOTTLENECK_LINK_ID)
            self.assertEqual(list(summary["expected_route"]), list(fixtures.EXPECTED_ROUTE))
            # The runner-style policy_execution block (validate_summary allows it).
            pe = summary["policy_execution"]
            self.assertEqual(
                set(pe),
                {"configured_policy", "execution_verified", "route_change_count",
                 "decision_record_count"},
            )
            self.assertEqual(pe["configured_policy"], policy_id)

    def test_reactive_policy_execution_counts_match_files(self):
        run = self._build(route_change_times=(45.0, 50.0, 55.0))
        pe = self._summary(run)["policy_execution"]
        self.assertTrue(pe["execution_verified"])
        self.assertEqual(pe["route_change_count"], 3)
        records = ml_decision_log.read_decision_log(run / "raw" / "decision_log.jsonl")
        self.assertEqual(pe["decision_record_count"], len(records))
        switches = [r for r in records if r["action"] == "switch-route"]
        self.assertEqual(len(switches), pe["route_change_count"])

    def test_workload_json_is_valid_workload_v1(self):
        run = self._build(policy_id=fixtures.POLICY_CONVENTIONAL)
        workload = ml_workload.read_workload(run / "workload.json")
        self.assertEqual(workload["seed"], 42)
        self.assertEqual(
            [(p["phase_id"], p["start_s"], p["end_s"]) for p in workload["phases"]],
            [("uncongested", 10, 30), ("congested", 40, 60)],
        )
        self.assertEqual(workload["trial_duration_s"], 60)

    def test_ping_log_starts_with_epoch_line(self):
        for policy_id in (fixtures.POLICY_CONVENTIONAL, fixtures.POLICY_REACTIVE):
            run = self._build(policy_id=policy_id)
            first = (run / "raw" / "ping.log").read_text(encoding="utf-8").splitlines()[0]
            self.assertRegex(first, r"^\[\d+\.\d+\]")

    def test_ping_first_epoch_is_the_run_start_epoch(self):
        run = self._build()
        first = (run / "raw" / "ping.log").read_text(encoding="utf-8").splitlines()[0]
        first_epoch = float(first.split("]", 1)[0][1:])
        _assert_close(self, first_epoch, fixtures.RUN_START_EPOCH_S, "first ping epoch")

    def test_link_counters_parse_and_match_bottleneck(self):
        run = self._build(policy_id=fixtures.POLICY_CONVENTIONAL)
        samples = ml_metrics.parse_link_counters_jsonl(
            run / "raw" / "link_counters.jsonl"
        )
        self.assertTrue(samples)
        bottleneck = [s for s in samples if s.link_id == fixtures.BOTTLENECK_LINK_ID]
        self.assertTrue(bottleneck)
        # Both endpoint interfaces of the bottleneck appear (per-timestamp max rule).
        interfaces = {s.interface_name for s in bottleneck}
        self.assertEqual(len(interfaces), 2)
        for sample in samples:
            self.assertGreaterEqual(sample.elapsed_s, 0.0)
            self.assertLessEqual(sample.elapsed_s, fixtures.TRIAL_DURATION_S)
        # Consecutive-sample utilization semantics the data layer must reproduce.
        by_time = {}
        for sample in bottleneck:
            by_time.setdefault(sample.elapsed_s, {})[sample.interface_name] = sample.tx_bytes
        for elapsed in (25.0, 45.0):
            tx_prev = max(by_time[elapsed - 1.0].values())
            tx_now = max(by_time[elapsed].values())
            ratio = (tx_now - tx_prev) * 8.0 / (
                1.0 * fixtures.BOTTLENECK_CAPACITY_BPS
            )
            expected = fixtures.congested_bottleneck_utilization(
                fixtures.POLICY_CONVENTIONAL
            ) if elapsed >= 40.0 else 0.42
            _assert_close(self, ratio, expected, f"counter utilization at {elapsed}")

    def test_controller_events_parse(self):
        for policy_id in (fixtures.POLICY_CONVENTIONAL, fixtures.POLICY_REACTIVE):
            run = self._build(policy_id=policy_id)
            path = run / "raw" / "controller_events.jsonl"
            events, offset = ml_controller.read_controller_events(path)
            self.assertTrue(events)
            self.assertEqual(offset, path.stat().st_size)

    def test_decision_records_validate(self):
        run = self._build(route_change_times=(45.0, 50.0))
        records = ml_decision_log.read_decision_log(run / "raw" / "decision_log.jsonl")
        self.assertTrue(records)
        for record in records:
            self.assertEqual(record["schema"], "mapleleaf.decision-log-v1")
            self.assertIn(record["action"], ("keep-route", "switch-route"))

    def test_reactive_default_writes_one_teardown_error(self):
        run = self._build()  # teardown_error defaults to true for reactive
        errors = [
            e for e in self._events(run)
            if e.event_type == "reactive_loop_error"
        ]
        self.assertEqual(len(errors), 1)
        message = errors[0].detail.get("error", "")
        self.assertTrue(message.startswith(ml_controller.MISSING_TELEMETRY_PREFIX))
        first = (run / "raw" / "ping.log").read_text(encoding="utf-8").splitlines()[0]
        first_epoch = float(first.split("]", 1)[0][1:])
        elapsed = errors[0].timestamp_s - first_epoch
        self.assertGreaterEqual(elapsed, fixtures.TRIAL_DURATION_S)

    def test_teardown_error_opt_out(self):
        run = self._build(teardown_error=False)
        errors = [
            e for e in self._events(run)
            if e.event_type == "reactive_loop_error"
        ]
        self.assertEqual(errors, [])

    def test_conventional_writes_no_loop_errors(self):
        run = self._build(policy_id=fixtures.POLICY_CONVENTIONAL)
        errors = [
            e for e in self._events(run)
            if e.event_type == "reactive_loop_error"
        ]
        self.assertEqual(errors, [])

    def test_mid_trial_error_fixture(self):
        run = self._build(mid_trial_error_at=25.0)
        errors = [
            e for e in self._events(run)
            if e.event_type == "reactive_loop_error"
        ]
        self.assertEqual(len(errors), 2)  # mid-trial error + default teardown error
        first = (run / "raw" / "ping.log").read_text(encoding="utf-8").splitlines()[0]
        first_epoch = float(first.split("]", 1)[0][1:])
        mid = [
            e for e in errors
            if not str(e.detail.get("error", "")).startswith(
                ml_controller.MISSING_TELEMETRY_PREFIX
            )
        ]
        self.assertEqual(len(mid), 1)
        self.assertLess(mid[0].timestamp_s - first_epoch, fixtures.TRIAL_DURATION_S)

    def test_route_swap_events_carry_route(self):
        run = self._build(route_change_times=(45.0,))
        swaps = [
            e for e in self._events(run)
            if e.event_type in ("flow_mod_install", "flow_mod_remove")
            and "route" in e.detail
        ]
        self.assertEqual(len(swaps), 2)  # one remove + one install per change
        routes = {tuple(e.detail["route"]) for e in swaps}
        self.assertEqual(
            routes,
            {fixtures.EXPECTED_ROUTE, fixtures.ALTERNATE_ROUTE},
        )

    def test_fixtures_are_deterministic(self):
        first = self._build(route_change_times=(45.0, 50.0))
        with tempfile.TemporaryDirectory(prefix="m33-fixtures-b-") as other:
            second = fixtures.build_run_dir(
                other,
                policy_id=fixtures.POLICY_REACTIVE,
                run_id="fixture-run",
                route_change_times=(45.0, 50.0),
            )
            names = [
                "summary.json",
                "workload.json",
                "raw/ping.log",
                "raw/link_counters.jsonl",
                "raw/controller_events.jsonl",
                "raw/decision_log.jsonl",
            ]
            for name in names:
                self.assertEqual(
                    (first / name).read_bytes(),
                    (second / name).read_bytes(),
                    f"{name} is not byte-identical across builds",
                )

    def test_manifest_written_only_when_requested(self):
        run_default = self._build()
        self.assertFalse((run_default / "manifest.json").exists())
        run_with_manifest = self._build(run_id="fixture-manifest", git_commit="0" * 40)
        manifest = json.loads((run_with_manifest / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["git_commit"], "0" * 40)

    def test_execution_mode_parameter(self):
        run = self._build(execution_mode="live-mininet")
        summary = self._summary(run)
        self.assertEqual(summary["execution_mode"], "live-mininet")

    def test_seed_and_trial_index_parameters(self):
        run = self._build(policy_id=fixtures.POLICY_CONVENTIONAL, seed=43, trial_index=2)
        summary = self._summary(run)
        self.assertEqual(summary["seed"], 43)
        self.assertEqual(summary["trial_index"], 2)

    def test_standard_inputs_shape(self):
        conventional_dirs, reactive_dirs = fixtures.build_standard_inputs(self.root)
        self.assertEqual(len(conventional_dirs), 2)
        self.assertEqual(len(reactive_dirs), 2)
        self.assertEqual(
            [Path(d).name for d in conventional_dirs],
            ["m2b-run-001", "m2b-run-002"],
        )
        self.assertEqual(
            [Path(d).name for d in reactive_dirs],
            ["m3.2-run-006", "m3.2-run-007"],
        )
        for run in reactive_dirs:
            records = ml_decision_log.read_decision_log(run / "raw" / "decision_log.jsonl")
            changes = [r for r in records if r["action"] == "switch-route"]
            # Oscillation: several route changes, all inside the congested phase.
            self.assertGreaterEqual(len(changes), 3)
            for record in changes:
                self.assertGreaterEqual(record["monotonic_s"], 40.0)
                self.assertLess(record["monotonic_s"], 60.0)

    def test_builder_rejects_inconsistent_arguments(self):
        with self.assertRaises(ValueError):
            self._build(
                policy_id=fixtures.POLICY_CONVENTIONAL, route_change_times=(45.0,)
            )
        with self.assertRaises(ValueError):
            self._build(policy_id=fixtures.POLICY_CONVENTIONAL, teardown_error=True)
        with self.assertRaises(ValueError):
            self._build(policy_id=fixtures.POLICY_CONVENTIONAL, mid_trial_error_at=25.0)
        with self.assertRaises(ValueError):
            self._build(route_change_times=(-1.0,))


# ---------------------------------------------------------------------------
# Contract surface (constants, errors, frozen dataclasses)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAVE_COMPARATIVE, "visualization.comparative not present")
class ComparativeContractTest(unittest.TestCase):
    """The exported surface must match the contract exactly."""

    def test_policy_and_phase_constants(self):
        self.assertEqual(comparative.POLICY_CONVENTIONAL, "conventional-shortest-path")
        self.assertEqual(comparative.POLICY_REACTIVE, "reactive-congestion-v1")
        self.assertEqual(
            comparative.POLICY_ORDER,
            ("conventional-shortest-path", "reactive-congestion-v1"),
        )
        self.assertEqual(
            comparative.POLICY_LABELS,
            {"conventional-shortest-path": "Conventional",
             "reactive-congestion-v1": "Reactive"},
        )
        self.assertEqual(
            comparative.PHASE_LABELS,
            {"uncongested": "Uncongested", "congested": "Congested"},
        )
        self.assertEqual(comparative.LIVE_MODE, "live-mininet")

    def test_comparative_input_error_subclasses_visualization_error(self):
        from visualization.data import VisualizationInputError

        self.assertTrue(
            issubclass(comparative.ComparativeInputError, VisualizationInputError)
        )

    def test_figure_keys_and_functions(self):
        self.assertEqual(tuple(comparative.FIGURE_KEYS), CONTRACT_FIGURE_KEYS)
        for key, name in (
            ("cmp-goodput", "figure_cmp_goodput"),
            ("cmp-packet-loss", "figure_cmp_packet_loss"),
            ("cmp-rtt", "figure_cmp_rtt"),
            ("cmp-bottleneck-utilization", "figure_cmp_bottleneck_utilization"),
            ("cmp-route-timeline", "figure_cmp_route_timeline"),
            ("cmp-rule-overhead", "figure_cmp_rule_overhead"),
            ("cmp-combined-four-panel", "figure_cmp_combined"),
        ):
            self.assertIn(key, comparative.FIGURE_KEYS)
            self.assertTrue(callable(getattr(comparative, name, None)), name)

    def test_trial_artifacts_is_frozen(self):
        with tempfile.TemporaryDirectory(prefix="m33-frozen-") as tmp:
            run = fixtures.build_run_dir(
                tmp, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="frozen-run"
            )
            artifacts = comparative.load_trial_artifacts(run)
            self.assertTrue(dataclasses.is_dataclass(artifacts))
            with self.assertRaises(dataclasses.FrozenInstanceError):
                artifacts.run_id = "mutated"


# ---------------------------------------------------------------------------
# Data layer (no matplotlib required)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAVE_COMPARATIVE, "visualization.comparative not present")
class ComparativeDataLayerTest(unittest.TestCase):
    """Sections 4 and 5: loading, classification, dataset rules, metric rows."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="m33-data-")
        cls.root = Path(cls._tmp.name)
        cls.conv_dirs, cls.reactive_dirs = fixtures.build_standard_inputs(cls.root)
        cls.dataset = comparative.load_comparison(cls.conv_dirs, cls.reactive_dirs)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _tmp_root(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="m33-case-")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _rewrite_summary(self, run_dir, mutate) -> None:
        path = Path(run_dir) / "summary.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        mutate(document)
        path.write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    # -- load_trial_artifacts -------------------------------------------------

    def test_load_trial_artifacts_conventional_fields(self):
        from visualization.data import TrialViewModel

        run = self.conv_dirs[0]
        artifacts = comparative.load_trial_artifacts(run)
        workload = ml_workload.read_workload(Path(run) / "workload.json")
        self.assertEqual(artifacts.run_dir, Path(run))
        self.assertEqual(artifacts.run_id, "m2b-run-001")
        self.assertEqual(artifacts.policy_id, fixtures.POLICY_CONVENTIONAL)
        self.assertEqual(artifacts.execution_mode, "offline-dry-run")
        self.assertEqual(artifacts.seed, 42)
        self.assertIsNone(artifacts.git_commit)
        self.assertIsInstance(artifacts.view, TrialViewModel)
        self.assertEqual(artifacts.view.run_id, "m2b-run-001")
        self.assertEqual(artifacts.trial_duration_s, float(workload["trial_duration_s"]))
        self.assertEqual(artifacts.bottleneck_link_id, fixtures.BOTTLENECK_LINK_ID)
        self.assertEqual(artifacts.expected_route, fixtures.EXPECTED_ROUTE)
        self.assertEqual(artifacts.decision_count, 0)
        self.assertEqual(artifacts.route_changes, ())
        self.assertEqual(artifacts.telemetry_errors, ())
        self.assertTrue(artifacts.execution_verified)
        self.assertIsInstance(artifacts.run_start_epoch_s, float)
        # phase windows: workload order, phase bounds, offered rate
        self.assertEqual(len(artifacts.phase_windows), 2)
        first, second = artifacts.phase_windows
        self.assertEqual(first.phase_id, "uncongested")
        self.assertEqual((first.start_s, first.end_s), (10.0, 30.0))
        self.assertEqual(first.offered_rate_bps, workload["phases"][0]["total_offered_rate_bps"])
        self.assertEqual(second.phase_id, "congested")
        self.assertEqual((second.start_s, second.end_s), (40.0, 60.0))
        # rule overhead comes from the summary controller block
        summary = json.loads((Path(run) / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(
            artifacts.rule_overhead.initial_rules_installed,
            summary["controller"]["initial_rules_installed"],
        )
        self.assertEqual(
            artifacts.rule_overhead.mid_trial_installs, 0
        )
        self.assertEqual(artifacts.rule_overhead.mid_trial_removes, 0)
        self.assertEqual(
            artifacts.rule_overhead.mid_trial_rule_changes,
            summary["controller"]["mid_trial_rule_changes"],
        )
        self.assertEqual(
            artifacts.rule_overhead.total_rule_changes,
            summary["controller"]["total_rule_changes"],
        )

    def test_conventional_single_route_segment(self):
        artifacts = comparative.load_trial_artifacts(self.conv_dirs[0])
        segments = artifacts.route_segments
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].start_s, 0.0)
        self.assertEqual(segments[0].end_s, artifacts.trial_duration_s)
        self.assertEqual(segments[0].route, fixtures.EXPECTED_ROUTE)

    def test_load_trial_artifacts_reactive(self):
        run = self.reactive_dirs[0]
        artifacts = comparative.load_trial_artifacts(run)
        records = ml_decision_log.read_decision_log(
            Path(run) / "raw" / "decision_log.jsonl"
        )
        self.assertEqual(artifacts.run_id, "m3.2-run-006")
        self.assertEqual(artifacts.policy_id, fixtures.POLICY_REACTIVE)
        self.assertEqual(artifacts.decision_count, len(records))
        switches = [r for r in records if r["action"] == "switch-route"]
        self.assertEqual(len(artifacts.route_changes), len(switches))
        self.assertTrue(artifacts.execution_verified)

    def test_time_base_is_elapsed_since_first_ping_epoch(self):
        run = self.reactive_dirs[0]
        artifacts = comparative.load_trial_artifacts(run)
        first = (Path(run) / "raw" / "ping.log").read_text(encoding="utf-8").splitlines()[0]
        first_epoch = float(first.split("]", 1)[0][1:])
        _assert_close(self, artifacts.run_start_epoch_s, first_epoch, "run start epoch")
        for change in artifacts.route_changes:
            record = next(r for r in ml_decision_log.read_decision_log(
                Path(run) / "raw" / "decision_log.jsonl"
            ) if r["action"] == "switch-route" and math.isclose(
                r["monotonic_s"], change.elapsed_s, rel_tol=1e-9))
            _assert_close(
                self,
                change.elapsed_s,
                record["timestamp_s"] - artifacts.run_start_epoch_s,
                "elapsed_s = timestamp_s - run_start_epoch_s",
            )
        _assert_close(
            self,
            artifacts.route_changes[0].elapsed_s,
            45.0,
            "first fixture route change time",
        )

    def test_route_segments_cover_trial_contiguously(self):
        run = self.reactive_dirs[0]
        artifacts = comparative.load_trial_artifacts(run)
        segments = artifacts.route_segments
        self.assertEqual(segments[0].start_s, 0.0)
        self.assertEqual(segments[0].route, fixtures.EXPECTED_ROUTE)
        self.assertEqual(segments[-1].end_s, artifacts.trial_duration_s)
        for previous, following in zip(segments, segments[1:]):
            self.assertEqual(previous.end_s, following.start_s)
        # each route change closes a segment and opens the next
        self.assertEqual(len(segments), len(artifacts.route_changes) + 1)
        for change, (segment, following) in zip(
            artifacts.route_changes, zip(segments, segments[1:])
        ):
            self.assertEqual(segment.end_s, change.elapsed_s)
            self.assertEqual(following.start_s, change.elapsed_s)
            self.assertEqual(following.route, change.route)

    def test_route_changes_clipped_to_trial_duration(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="clip-run",
            route_change_times=(65.0,),
        )
        artifacts = comparative.load_trial_artifacts(run)
        self.assertEqual(len(artifacts.route_changes), 1)
        self.assertEqual(artifacts.route_changes[0].elapsed_s, artifacts.trial_duration_s)
        self.assertEqual(artifacts.route_segments[0].start_s, 0.0)
        self.assertEqual(artifacts.route_segments[-1].end_s, artifacts.trial_duration_s)

    def test_bottleneck_utilization_series(self):
        run = self.reactive_dirs[0]
        artifacts = comparative.load_trial_artifacts(run)
        samples = artifacts.bottleneck_utilization
        self.assertTrue(samples)
        at_45 = [s for s in samples if math.isclose(s.elapsed_s, 45.0, rel_tol=1e-9)]
        self.assertEqual(len(at_45), 1)
        _assert_close(
            self,
            at_45[0].utilization_ratio,
            fixtures.congested_bottleneck_utilization(fixtures.POLICY_REACTIVE),
            "reactive congested bottleneck utilization",
        )
        for sample in samples:
            self.assertGreaterEqual(sample.elapsed_s, 0.0)
            self.assertLessEqual(sample.elapsed_s, fixtures.TRIAL_DURATION_S)

    def test_git_commit_read_from_manifest(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="manifest-run",
            git_commit="ab" * 20,
        )
        artifacts = comparative.load_trial_artifacts(run)
        self.assertEqual(artifacts.git_commit, "ab" * 20)

    def test_conventional_without_ping_log_tolerated(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="no-ping-run"
        )
        (Path(run) / "raw" / "ping.log").unlink()
        artifacts = comparative.load_trial_artifacts(run)
        self.assertIsNone(artifacts.run_start_epoch_s)

    # -- input errors ----------------------------------------------------------

    def _assert_input_error(self, run_dir, missing_name=None):
        with self.assertRaises(comparative.ComparativeInputError) as context:
            comparative.load_trial_artifacts(run_dir)
        message = str(context.exception)
        if missing_name is not None:
            self.assertIn(missing_name, message)

    def test_error_missing_summary(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="err-summary"
        )
        (Path(run) / "summary.json").unlink()
        self._assert_input_error(run, "summary.json")

    def test_error_missing_workload(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="err-workload"
        )
        (Path(run) / "workload.json").unlink()
        self._assert_input_error(run, "workload.json")

    def test_error_invalid_summary(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="err-bad-summary"
        )
        (Path(run) / "summary.json").write_text('{"schema": "wrong"}\n', encoding="utf-8")
        self._assert_input_error(run, "summary.json")

    def test_error_reactive_missing_decision_log(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="err-decision"
        )
        (Path(run) / "raw" / "decision_log.jsonl").unlink()
        self._assert_input_error(run, "decision_log.jsonl")

    def test_error_reactive_missing_ping_log(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="err-ping"
        )
        (Path(run) / "raw" / "ping.log").unlink()
        self._assert_input_error(run, "ping.log")

    def test_error_missing_controller_events(self):
        for policy_id in (fixtures.POLICY_CONVENTIONAL, fixtures.POLICY_REACTIVE):
            root = self._tmp_root()
            run = fixtures.build_run_dir(
                root, policy_id=policy_id, run_id="err-events"
            )
            (Path(run) / "raw" / "controller_events.jsonl").unlink()
            self._assert_input_error(run, "controller_events.jsonl")

    def test_error_missing_link_counters(self):
        for policy_id in (fixtures.POLICY_CONVENTIONAL, fixtures.POLICY_REACTIVE):
            root = self._tmp_root()
            run = fixtures.build_run_dir(
                root, policy_id=policy_id, run_id="err-counters"
            )
            (Path(run) / "raw" / "link_counters.jsonl").unlink()
            self._assert_input_error(run, "link_counters.jsonl")

    def test_error_malformed_jsonl(self):
        root = self._tmp_root()
        run = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="err-jsonl"
        )
        (Path(run) / "raw" / "controller_events.jsonl").write_text(
            "{not json\n", encoding="utf-8"
        )
        self._assert_input_error(run, "controller_events.jsonl")

    # -- load_comparison ------------------------------------------------------

    def test_trials_keyed_by_policy_in_contract_order(self):
        self.assertEqual(list(self.dataset.trials), list(CONTRACT_POLICY_ORDER))
        self.assertEqual(
            [t.run_id for t in self.dataset.trials[fixtures.POLICY_CONVENTIONAL]],
            ["m2b-run-001", "m2b-run-002"],
        )
        self.assertEqual(
            [t.run_id for t in self.dataset.trials[fixtures.POLICY_REACTIVE]],
            ["m3.2-run-006", "m3.2-run-007"],
        )

    def test_synthetic_flag(self):
        self.assertIs(self.dataset.synthetic, True)

    def test_synthetic_flag_false_for_live_mode(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        for run in list(conv) + list(react):
            self._rewrite_summary(run, lambda d: d.__setitem__("execution_mode", "live-mininet"))
        dataset = comparative.load_comparison(conv, react)
        self.assertIs(dataset.synthetic, False)

    def test_clean_dataset_has_no_issues(self):
        self.assertEqual(self.dataset.issues, ())

    def test_notes_cover_teardown_and_time_base(self):
        notes = self.dataset.notes
        joined = "\n".join(notes)
        # one note per teardown error (2 reactive trials) + one time-base note
        teardown_errors = sum(
            1
            for trials in self.dataset.trials.values()
            for trial in trials
            for error in trial.telemetry_errors
            if error.classification == "teardown"
        )
        self.assertGreaterEqual(len(notes), teardown_errors + 1)
        self.assertIn("m3.2-run-006", joined)
        self.assertIn("m3.2-run-007", joined)
        self.assertTrue(
            any(re.search(r"estimat|ping|time.?base", note, re.I) for note in notes),
            f"no time-base note among {notes!r}",
        )

    def test_teardown_error_classified_and_tolerated(self):
        for trial in self.dataset.trials[fixtures.POLICY_REACTIVE]:
            self.assertEqual(len(trial.telemetry_errors), 1)
            error = trial.telemetry_errors[0]
            self.assertEqual(error.classification, "teardown")
            self.assertTrue(
                error.message.startswith(ml_controller.MISSING_TELEMETRY_PREFIX)
            )
            self.assertGreaterEqual(error.elapsed_s, trial.trial_duration_s)
            self.assertTrue(trial.execution_verified)

    def test_mid_trial_error_classification(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        react[0] = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="m3.2-run-006",
            trial_index=1, seed=42,
            route_change_times=(45.0, 50.0, 55.0), mid_trial_error_at=25.0,
        )
        dataset = comparative.load_comparison(conv, react)
        self.assertTrue(dataset.issues)
        trial = dataset.trials[fixtures.POLICY_REACTIVE][0]
        classifications = [e.classification for e in trial.telemetry_errors]
        self.assertIn("mid-trial", classifications)

    def test_issue_execution_not_verified_and_zero_route_changes(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        react[0] = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="m3.2-run-006",
        )  # reactive, zero route changes: execution_verified is False
        dataset = comparative.load_comparison(conv, react)
        self.assertTrue(dataset.issues)
        self.assertFalse(dataset.trials[fixtures.POLICY_REACTIVE][0].execution_verified)

    def test_issue_differing_seeds(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        conv[1] = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_CONVENTIONAL, run_id="m2b-run-002",
            trial_index=2, seed=43,
        )
        dataset = comparative.load_comparison(conv, react)
        self.assertTrue(dataset.issues)

    def test_error_missing_policy_trials(self):
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison([], list(self.reactive_dirs))
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison(list(self.conv_dirs), [])

    def test_error_policy_id_mismatch(self):
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison(list(self.reactive_dirs), list(self.reactive_dirs[:1]))
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison(list(self.reactive_dirs[:1]), list(self.reactive_dirs))

    def test_error_duplicate_run_directory(self):
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison(
                [self.conv_dirs[0], self.conv_dirs[0]], list(self.reactive_dirs)
            )

    def test_error_duplicate_run_id(self):
        root = self._tmp_root()
        first = fixtures.build_run_dir(
            root / "a", policy_id=fixtures.POLICY_CONVENTIONAL, run_id="dup-run"
        )
        second = fixtures.build_run_dir(
            root / "b", policy_id=fixtures.POLICY_CONVENTIONAL, run_id="dup-run"
        )
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.load_comparison([first, second], list(self.reactive_dirs))

    def test_error_trials_differ_in_topology_or_workload_or_bottleneck(self):
        for field, value in (
            ("topology_id", "other-v1"),
            ("workload_id", "other-workload"),
            ("bottleneck_link_id", "s9-s9"),
        ):
            with self.subTest(field=field):
                root = self._tmp_root()
                conv, react = fixtures.build_standard_inputs(root)
                self._rewrite_summary(conv[1], lambda d: d.__setitem__(field, value))
                with self.assertRaises(comparative.ComparativeInputError):
                    comparative.load_comparison(conv, react)

    # -- metric rows -------------------------------------------------------------

    def test_metric_rows_order_keys_and_units(self):
        rows = comparative.metric_rows(self.dataset)
        self.assertEqual(len(rows), 6 * 2 * 2)
        expected_triples = [
            (metric, phase, policy)
            for metric in CONTRACT_METRIC_ORDER
            for phase in CONTRACT_PHASE_ORDER
            for policy in CONTRACT_POLICY_ORDER
        ]
        self.assertEqual(
            [(r["metric"], r["phase_id"], r["policy_id"]) for r in rows],
            expected_triples,
        )
        for row in rows:
            self.assertEqual(
                set(row),
                {"metric", "unit", "phase_id", "policy_id", "run_ids", "values",
                 "mean", "n"},
            )
            self.assertEqual(row["unit"], CONTRACT_METRIC_UNITS[row["metric"]])

    def test_metric_rows_values_match_summaries(self):
        rows = {
            (r["metric"], r["phase_id"], r["policy_id"]): r
            for r in comparative.metric_rows(self.dataset)
        }
        for policy_id, run_dirs in (
            (fixtures.POLICY_CONVENTIONAL, self.conv_dirs),
            (fixtures.POLICY_REACTIVE, self.reactive_dirs),
        ):
            for phase_id in CONTRACT_PHASE_ORDER:
                phase_summaries = []
                for run in run_dirs:
                    summary = json.loads((Path(run) / "summary.json").read_text(encoding="utf-8"))
                    phase_summaries.append(summary["phases"][phase_id])
                # goodput / offered / loss from the aggregate block
                for metric, key in (
                    ("goodput", "goodput_bps"),
                    ("offered_rate", "offered_rate_bps"),
                    ("packet_loss", "loss_pct"),
                ):
                    row = rows[(metric, phase_id, policy_id)]
                    self.assertEqual(row["run_ids"], [Path(r).name for r in run_dirs])
                    for value, phase in zip(row["values"], phase_summaries):
                        expected = phase["aggregate"][key]
                        expected = expected / 1e6 if key.endswith("_bps") else expected
                        _assert_close(self, value, expected, f"{metric}/{phase_id}")
                    self.assertEqual(row["n"], 2)
                    _assert_close(
                        self,
                        row["mean"],
                        sum(v for v in row["values"] if v is not None)
                        / sum(1 for v in row["values"] if v is not None),
                        f"{metric}/{phase_id} mean",
                    )
                # RTT from the probe block; utilization from the bottleneck link
                for metric, getter in (
                    ("rtt_mean", lambda p: p["probe_rtt"]["rtt_avg_ms"]),
                    ("rtt_p95", lambda p: p["probe_rtt"]["rtt_p95_ms"]),
                    ("bottleneck_utilization",
                     lambda p: p["links"][fixtures.BOTTLENECK_LINK_ID]["utilization_ratio"]),
                ):
                    row = rows[(metric, phase_id, policy_id)]
                    for value, phase in zip(row["values"], phase_summaries):
                        _assert_close(self, value, getter(phase), f"{metric}/{phase_id}")

    def test_metric_rows_skip_none_values(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)

        def clear_goodput(document):
            congested = document["phases"]["congested"]
            congested["aggregate"]["goodput_bps"] = None
            for flow in congested["flows"]:
                flow["measured_goodput_bps"] = None

        self._rewrite_summary(conv[1], clear_goodput)
        dataset = comparative.load_comparison(conv, react)
        rows = {
            (r["metric"], r["phase_id"], r["policy_id"]): r
            for r in comparative.metric_rows(dataset)
        }
        row = rows[("goodput", "congested", fixtures.POLICY_CONVENTIONAL)]
        self.assertEqual(row["n"], 1)
        self.assertIsNone(row["values"][1])
        first = json.loads(
            (Path(conv[0]) / "summary.json").read_text(encoding="utf-8")
        )["phases"]["congested"]["aggregate"]["goodput_bps"] / 1e6
        _assert_close(self, row["mean"], first, "mean over non-None values")

    # -- captions ------------------------------------------------------------

    def test_build_captions_keys_and_required_statements(self):
        captions = comparative.build_captions(self.dataset)
        self.assertEqual(set(captions), set(CONTRACT_FIGURE_KEYS))
        for key, caption in captions.items():
            normalized = _norm(caption)
            self.assertRegex(normalized, r"n\s*=\s*2", key)
            self.assertIn("statistical inference", normalized, key)
            if key != "cmp-route-timeline":  # the timeline has no mean bars
                self.assertIn("mean", normalized, key)
            self.assertIn("trial", normalized, key)
        self.assertIn("mbit/s", _norm(captions["cmp-goodput"]))
        self.assertIn("%", captions["cmp-packet-loss"])
        self.assertIn("ms", _norm(captions["cmp-rtt"]))
        self.assertIn("ratio", _norm(captions["cmp-bottleneck-utilization"]))

    def test_timeline_and_combined_captions_mention_oscillation_and_teardown(self):
        captions = comparative.build_captions(self.dataset)
        for key in ("cmp-route-timeline", "cmp-combined-four-panel"):
            normalized = _norm(captions[key])
            self.assertIn("teardown", normalized, key)
            self.assertIn("oscillat", normalized, key)


# ---------------------------------------------------------------------------
# Figures and rendering (matplotlib required)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAVE_COMPARATIVE, "visualization.comparative not present")
@unittest.skipUnless(MATPLOTLIB_AVAILABLE, "matplotlib not installed")
class ComparativeFigureTest(unittest.TestCase):
    """Section 6: figure content, synthetic labelling, rendering, CLI-free."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="m33-figs-")
        cls.root = Path(cls._tmp.name)
        cls.conv_dirs, cls.reactive_dirs = fixtures.build_standard_inputs(cls.root)
        cls.dataset = comparative.load_comparison(cls.conv_dirs, cls.reactive_dirs)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        import matplotlib.pyplot as plt

        self.plt = plt

    def tearDown(self):
        self.plt.close("all")

    def _tmp_root(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="m33-fig-case-")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _assert_marker_value(self, fig, value, message):
        points = _marker_points(fig)
        for _, y in points:
            if math.isclose(y, value, rel_tol=1e-6, abs_tol=1e-9):
                return
        self.fail(f"{message}: {value!r} not found among {len(points)} marker points")

    def _assert_axes_value(self, fig, value, message):
        candidates = [y for _, y in _marker_points(fig)]
        for ax in fig.axes:
            for line in ax.get_lines():
                try:
                    data = line.get_ydata()
                except Exception:  # pragma: no cover - defensive
                    continue
                if data is None:
                    continue
                for y in data:
                    candidates.append(float(y))
            for patch in ax.patches:
                height = getattr(patch, "get_height", None)
                if callable(height):
                    candidates.append(float(height()))
            for collection in ax.collections:
                offsets = collection.get_offsets()
                if offsets is None or len(offsets) == 0:
                    continue
                for row in offsets:
                    candidates.append(float(row[1]))
        for candidate in candidates:
            if math.isclose(candidate, value, rel_tol=1e-6, abs_tol=1e-9):
                return
        self.fail(f"{message}: {value!r} not found in figure data")

    def _row_values(self, metric, phase_id, policy_id):
        rows = comparative.metric_rows(self.dataset)
        row = next(
            r for r in rows
            if (r["metric"], r["phase_id"], r["policy_id"])
            == (metric, phase_id, policy_id)
        )
        return row["values"]

    def _figure(self, name):
        figure = getattr(comparative, name)(self.dataset)
        self.assertIsNotNone(figure, name)
        return figure

    # -- every figure function --------------------------------------------------

    def test_every_figure_function_returns_a_figure(self):
        from matplotlib.figure import Figure

        for name in (
            "figure_cmp_goodput",
            "figure_cmp_packet_loss",
            "figure_cmp_rtt",
            "figure_cmp_bottleneck_utilization",
            "figure_cmp_route_timeline",
            "figure_cmp_rule_overhead",
            "figure_cmp_combined",
        ):
            with self.subTest(figure=name):
                fig = self._figure(name)
                self.assertIsInstance(fig, Figure)

    # -- scientific presentation (6.2) -----------------------------------------

    def test_bar_figures_show_every_individual_trial_value(self):
        for figure_name, metrics in (
            ("figure_cmp_goodput", ("goodput",)),
            ("figure_cmp_packet_loss", ("packet_loss",)),
            ("figure_cmp_bottleneck_utilization", ("bottleneck_utilization",)),
            ("figure_cmp_rtt", ("rtt_mean", "rtt_p95")),
        ):
            fig = self._figure(figure_name)
            for metric in metrics:
                for phase_id in CONTRACT_PHASE_ORDER:
                    for policy_id in CONTRACT_POLICY_ORDER:
                        for index, value in enumerate(
                            self._row_values(metric, phase_id, policy_id)
                        ):
                            if value is None:
                                continue
                            self._assert_marker_value(
                                fig,
                                value,
                                f"{figure_name} {metric}/{phase_id}/{policy_id} trial {index + 1}",
                            )

    def test_goodput_figure_shows_offered_rate_reference(self):
        fig = self._figure("figure_cmp_goodput")
        for phase_id in CONTRACT_PHASE_ORDER:
            for policy_id in CONTRACT_POLICY_ORDER:
                for value in self._row_values("offered_rate", phase_id, policy_id):
                    self._assert_axes_value(
                        fig, value, f"offered-rate reference {phase_id}/{policy_id}"
                    )

    def test_axis_labels_carry_units(self):
        for figure_name, unit in (
            ("figure_cmp_goodput", "mbit/s"),
            ("figure_cmp_packet_loss", "%"),
            ("figure_cmp_rtt", "ms"),
            ("figure_cmp_bottleneck_utilization", "ratio"),
        ):
            with self.subTest(figure=figure_name, unit=unit):
                fig = self._figure(figure_name)
                labels = " | ".join(
                    f"{ax.get_xlabel()} {ax.get_ylabel()}" for ax in fig.axes
                )
                self.assertIn(unit, _norm(labels))

    def test_bar_figure_grouping_labels(self):
        for figure_name in (
            "figure_cmp_goodput",
            "figure_cmp_packet_loss",
            "figure_cmp_rtt",
            "figure_cmp_bottleneck_utilization",
        ):
            with self.subTest(figure=figure_name):
                fig = self._figure(figure_name)
                text = _norm(_fig_text(fig))
                self.assertIn("uncongested", text)
                self.assertIn("congested", text)
                self.assertIn("conventional", text)
                self.assertIn("reactive", text)

    def test_bar_figure_footers_state_n_and_no_inference(self):
        for figure_name in (
            "figure_cmp_goodput",
            "figure_cmp_packet_loss",
            "figure_cmp_rtt",
            "figure_cmp_bottleneck_utilization",
        ):
            with self.subTest(figure=figure_name):
                fig = self._figure(figure_name)
                text = _norm(_fig_text(fig))
                self.assertRegex(text, r"n\s*=\s*2")
                self.assertIn("no statistical inference", text)
                self.assertIn("m2b-run-001", text)

    def test_bottleneck_utilization_figure_has_capacity_line(self):
        fig = self._figure("figure_cmp_bottleneck_utilization")
        found = False
        for ax in fig.axes:
            for line in ax.get_lines():
                data = line.get_ydata()
                if data is None or len(data) == 0:
                    continue
                if all(math.isclose(float(y), 1.0, rel_tol=1e-9) for y in data):
                    found = True
        self.assertTrue(found, "no line at 1.0 (capacity) in the utilization figure")

    def test_missing_values_omitted_and_annotated(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)

        def clear_goodput(document):
            congested = document["phases"]["congested"]
            congested["aggregate"]["goodput_bps"] = None
            for flow in congested["flows"]:
                flow["measured_goodput_bps"] = None

        summary_path = Path(conv[1]) / "summary.json"
        document = json.loads(summary_path.read_text(encoding="utf-8"))
        clear_goodput(document)
        summary_path.write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        dataset = comparative.load_comparison(conv, react)
        fig = comparative.figure_cmp_goodput(dataset)
        self.assertIn("n/a", _norm(_fig_text(fig)))

    # -- route timeline / combined (6.1) --------------------------------------

    def _line_ys(self, fig):
        ys = []
        for ax in fig.axes:
            for line in ax.get_lines():
                data = line.get_ydata()
                if data is None or len(data) == 0:
                    continue
                ys.append([float(y) for y in data])
        return ys

    def test_route_timeline_markers_thresholds_and_phase_shading(self):
        fig = self._figure("figure_cmp_route_timeline")
        xs = [x for x, _ in _marker_points(fig)]
        change_times = [45.0, 50.0, 55.0, 44.0, 49.0, 54.0]
        for change_s in change_times:
            self.assertTrue(
                any(math.isclose(x, change_s, rel_tol=1e-6) for x in xs),
                f"no route-change marker at t={change_s}",
            )
        # thresholds 0.8 / 0.5 drawn as lines
        for threshold in (0.8, 0.5):
            self.assertTrue(
                any(
                    all(math.isclose(y, threshold, rel_tol=1e-6) for y in ys)
                    for ys in self._line_ys(fig)
                ),
                f"no threshold line at {threshold}",
            )
        # route segments / phase shading are drawn as patches
        self.assertTrue(
            any(len(ax.patches) > 0 for ax in fig.axes),
            "no route bars or phase shading in the timeline figure",
        )

    def test_combined_figure_is_2x2_with_panel_letters(self):
        fig = self._figure("figure_cmp_combined")
        self.assertEqual(len(fig.axes), 4)
        text = _norm(_fig_text(fig))
        for letter in ("(a)", "(b)", "(c)", "(d)"):
            self.assertIn(letter, text)
        # panel (d): bottleneck utilization over time with route-change markers
        xs = [x for x, _ in _marker_points(fig)]
        for change_s in (45.0, 44.0):
            self.assertTrue(
                any(math.isclose(x, change_s, rel_tol=1e-6) for x in xs),
                f"no route-change marker at t={change_s} in the combined figure",
            )
        self.assertTrue(
            any(len(ax.patches) > 0 for ax in fig.axes),
            "no phase shading in the combined figure",
        )

    def test_rule_overhead_figure_per_policy(self):
        fig = self._figure("figure_cmp_rule_overhead")
        text = _norm(_fig_text(fig))
        self.assertIn("conventional", text)
        self.assertIn("reactive", text)
        for policy_id, trials in self.dataset.trials.items():
            for trial in trials:
                self._assert_axes_value(
                    fig,
                    float(trial.rule_overhead.initial_rules_installed),
                    f"{policy_id} initial rules",
                )
                for field in ("mid_trial_installs", "mid_trial_removes"):
                    value = float(getattr(trial.rule_overhead, field))
                    if value:
                        self._assert_axes_value(fig, value, f"{policy_id} {field}")

    # -- synthetic labelling (6.4) ---------------------------------------------

    def test_synthetic_figures_carry_caveat(self):
        from visualization.style import CAVEAT_TEXT

        self.assertIs(self.dataset.synthetic, True)
        for name in (
            "figure_cmp_goodput",
            "figure_cmp_packet_loss",
            "figure_cmp_rtt",
            "figure_cmp_bottleneck_utilization",
            "figure_cmp_route_timeline",
            "figure_cmp_rule_overhead",
            "figure_cmp_combined",
        ):
            with self.subTest(figure=name):
                fig = self._figure(name)
                self.assertIn(_norm(CAVEAT_TEXT), _norm(_fig_text(fig)))

    def test_live_figures_carry_no_caveat(self):
        from visualization.style import CAVEAT_TEXT

        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        for run in list(conv) + list(react):
            summary_path = Path(run) / "summary.json"
            document = json.loads(summary_path.read_text(encoding="utf-8"))
            document["execution_mode"] = "live-mininet"
            summary_path.write_text(
                json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        dataset = comparative.load_comparison(conv, react)
        self.assertIs(dataset.synthetic, False)
        fig = comparative.figure_cmp_goodput(dataset)
        self.assertNotIn(_norm(CAVEAT_TEXT), _norm(_fig_text(fig)))

    # -- rendering (6.5) ---------------------------------------------------------

    def test_generate_writes_all_keys_formats_and_sidecars(self):
        out = self._tmp_root() / "figs"
        written = comparative.generate_comparative_figures(
            self.dataset, out, formats=("pdf", "svg", "png")
        )
        names = {Path(p).name for p in written}
        expected = (
            {f"{key}.{fmt}" for key in CONTRACT_FIGURE_KEYS for fmt in ("pdf", "svg", "png")}
            | {"captions.md", "comparison_data.json"}
        )
        self.assertEqual(names, expected)
        for path in written:
            self.assertTrue(Path(path).is_file(), path)

    def test_pngs_are_at_least_300_dpi(self):
        out = self._tmp_root() / "figs-dpi"
        comparative.generate_comparative_figures(
            self.dataset, out, formats=("png",)
        )
        for key in CONTRACT_FIGURE_KEYS:
            dpi = self._png_dpi(out / f"{key}.png")
            self.assertIsNotNone(dpi, f"{key}.png has no pHYs chunk")
            self.assertGreaterEqual(dpi, 299.9, f"{key}.png dpi={dpi}")

    @staticmethod
    def _png_dpi(path) -> "float | None":
        data = Path(path).read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise AssertionError(f"{path} is not a PNG file")
        position = 8
        while position + 12 <= len(data):
            length = int.from_bytes(data[position:position + 4], "big")
            chunk_type = data[position + 4:position + 8]
            if chunk_type == b"pHYs":
                pixels_per_meter = int.from_bytes(
                    data[position + 8:position + 12], "big"
                )
                return pixels_per_meter * 0.0254
            position += 12 + length
        return None

    def test_generate_refuses_dataset_with_issues(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        react[0] = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="m3.2-run-006",
            trial_index=1, seed=42,
            route_change_times=(45.0, 50.0, 55.0), mid_trial_error_at=25.0,
        )
        dataset = comparative.load_comparison(conv, react)
        self.assertTrue(dataset.issues)
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.generate_comparative_figures(dataset, root / "figs")

    def test_generate_with_allow_issues_renders_with_warning(self):
        root = self._tmp_root()
        conv, react = fixtures.build_standard_inputs(root)
        react[0] = fixtures.build_run_dir(
            root, policy_id=fixtures.POLICY_REACTIVE, run_id="m3.2-run-006",
            trial_index=1, seed=42,
            route_change_times=(45.0, 50.0, 55.0), mid_trial_error_at=25.0,
        )
        dataset = comparative.load_comparison(conv, react)
        self.assertTrue(dataset.issues)
        written = comparative.generate_comparative_figures(
            dataset, root / "figs", allow_issues=True
        )
        self.assertTrue(written)
        # the dataset figures themselves carry a visible warning footer
        fig = comparative.figure_cmp_goodput(dataset)
        self.assertIn("issue", _norm(_fig_text(fig)))

    def test_generate_rejects_output_inside_input_run_dir(self):
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.generate_comparative_figures(
                self.dataset, Path(self.conv_dirs[0]) / "figs"
            )
        with self.assertRaises(comparative.ComparativeInputError):
            comparative.generate_comparative_figures(self.dataset, self.reactive_dirs[0])

    def test_generate_never_modifies_input_run_dirs(self):
        def snapshot(run_dir):
            snapshot = {}
            for path in sorted(Path(run_dir).rglob("*")):
                if path.is_file():
                    snapshot[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
            return snapshot

        before = {
            run: snapshot(run)
            for run in list(self.conv_dirs) + list(self.reactive_dirs)
        }
        out = self._tmp_root() / "figs-untouched"
        comparative.generate_comparative_figures(self.dataset, out)
        for run, snap in before.items():
            self.assertEqual(snapshot(run), snap, f"{run} was modified")

    def test_generate_closes_figures(self):
        before = len(self.plt.get_fignums())
        comparative.generate_comparative_figures(self.dataset, self._tmp_root() / "figs-closed")
        self.assertEqual(len(self.plt.get_fignums()), before)

    def test_comparison_data_json_contents(self):
        out = self._tmp_root() / "figs-data"
        comparative.generate_comparative_figures(self.dataset, out)
        document = json.loads((out / "comparison_data.json").read_text(encoding="utf-8"))
        self.assertEqual(document["schema"], "mapleleaf.comparison-data-v1")
        self.assertIs(document["synthetic"], True)
        self.assertEqual(document["issues"], list(self.dataset.issues))
        self.assertEqual(document["notes"], list(self.dataset.notes))
        by_run = {trial["run_id"]: trial for trial in document["trials"]}
        self.assertEqual(
            set(by_run),
            {"m2b-run-001", "m2b-run-002", "m3.2-run-006", "m3.2-run-007"},
        )
        for trials in self.dataset.trials.values():
            for trial in trials:
                entry = by_run[trial.run_id]
                self.assertEqual(entry["policy_id"], trial.policy_id)
                self.assertEqual(entry["seed"], trial.seed)
                self.assertEqual(entry["git_commit"], trial.git_commit)
                self.assertEqual(entry["execution_mode"], trial.execution_mode)
                self.assertEqual(entry["execution_verified"], trial.execution_verified)
                self.assertEqual(
                    entry["route_change_count"], len(trial.route_changes)
                )
                self.assertEqual(entry["decision_count"], trial.decision_count)
                self.assertEqual(
                    entry["rule_overhead"], dataclasses.asdict(trial.rule_overhead)
                )
                self.assertEqual(
                    entry["telemetry_errors"],
                    [dataclasses.asdict(e) for e in trial.telemetry_errors],
                )
        self.assertEqual(
            document["metrics"], comparative.metric_rows(self.dataset)
        )

    def test_captions_file_sections_and_synthetic_warning(self):
        out = self._tmp_root() / "figs-captions"
        comparative.generate_comparative_figures(self.dataset, out)
        text = (out / "captions.md").read_text(encoding="utf-8")
        for key in CONTRACT_FIGURE_KEYS:
            self.assertIn(key, text)
        normalized = _norm(text)
        self.assertTrue(
            "not experimental" in normalized or "synthetic" in normalized,
            "captions.md lacks the synthetic warning line",
        )
        self.assertIn("statistical inference", normalized)


# ---------------------------------------------------------------------------
# CLI (section 7)
# ---------------------------------------------------------------------------


@unittest.skipUnless(HAVE_COMPARATIVE, "visualization.comparative not present")
@unittest.skipUnless(MATPLOTLIB_AVAILABLE, "matplotlib not installed")
class ComparativeCommandLineTest(unittest.TestCase):
    """Section 7: ``main(argv) -> int``, exit codes, JSON output."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "m33_generate_comparative_figures", CLI_SCRIPT
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.cli = module

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m33-cli-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _argv(self, conventional, reactive, output_dir, extra=()):
        argv = []
        for run in conventional:
            argv += ["--conventional", str(run)]
        for run in reactive:
            argv += ["--reactive", str(run)]
        argv += ["--output-dir", str(output_dir)]
        argv += list(extra)
        return argv

    def test_main_renders_and_prints_json(self):
        conventional, reactive = fixtures.build_standard_inputs(self.root)
        output_dir = self.root / "figs"
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.cli.main(
                self._argv(conventional, reactive, output_dir, ["--formats", "pdf,svg,png"])
            )
        self.assertEqual(code, 0, stderr.getvalue())
        payload = json.loads(stdout.getvalue())
        self.assertEqual(
            set(payload), {"output_dir", "files", "synthetic", "issues", "notes"}
        )
        self.assertIs(payload["synthetic"], True)
        self.assertEqual(payload["issues"], [])
        self.assertTrue(payload["files"])
        self.assertTrue((output_dir / "captions.md").is_file())
        self.assertTrue((output_dir / "comparison_data.json").is_file())
        self.assertTrue((output_dir / "cmp-goodput.png").is_file())

    def test_main_exit_2_on_missing_input(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.cli.main(
                self._argv(
                    [self.root / "missing-conv"],
                    [self.root / "missing-react"],
                    self.root / "figs",
                )
            )
        self.assertEqual(code, 2)
        message = stderr.getvalue().strip()
        self.assertTrue(message)
        self.assertNotIn("Traceback", message)

    def test_main_exit_2_refusing_issues_and_allow_issues_flag(self):
        conventional, reactive = fixtures.build_standard_inputs(self.root)
        reactive[0] = fixtures.build_run_dir(
            self.root,
            policy_id=fixtures.POLICY_REACTIVE,
            run_id="m3.2-run-006",
            trial_index=1,
            seed=42,
            route_change_times=(45.0, 50.0, 55.0),
            mid_trial_error_at=25.0,
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.cli.main(self._argv(conventional, reactive, self.root / "figs"))
        self.assertEqual(code, 2)
        self.assertTrue(stderr.getvalue().strip())
        # --allow-issues renders anyway (and the data file records the issues)
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.cli.main(
                self._argv(
                    conventional, reactive, self.root / "figs-allowed",
                    ["--allow-issues"],
                )
            )
        self.assertEqual(code, 0, stderr.getvalue())
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["issues"])

    def test_cli_subprocess_exit_codes(self):
        conventional, reactive = fixtures.build_standard_inputs(self.root)
        output_dir = self.root / "figs-sub"
        good = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                *sum((["--conventional", str(run)] for run in conventional), []),
                *sum((["--reactive", str(run)] for run in reactive), []),
                "--output-dir",
                str(output_dir),
            ],
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertTrue((output_dir / "cmp-combined-four-panel.svg").is_file())
        bad = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                "--conventional",
                str(self.root / "nope-conv"),
                "--reactive",
                str(self.root / "nope-react"),
                "--output-dir",
                str(self.root / "figs-sub-bad"),
            ],
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(bad.returncode, 2)
        self.assertTrue(bad.stderr.strip())
        self.assertNotIn("Traceback", bad.stderr)


if __name__ == "__main__":
    unittest.main()