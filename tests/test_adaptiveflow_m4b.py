"""Tests for the M4B model-validation and ablation study.

Standard library only except the figure tests, which are skipped without
matplotlib.  All demand is synthetic; "recorded" inputs are synthetic run
directories in the real artifact format.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import comparative_fixtures as fixtures
from adaptiveflow import AdaptiveFlowParams, AdaptiveFlowPolicy, FluidNetwork, simulate, summarize
from adaptiveflow import discrepancy, study, suite
from adaptiveflow.study_report import render_study_report
from test_adaptiveflow import _write_consistent_counters

HAVE_MATPLOTLIB = importlib.util.find_spec("matplotlib") is not None

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "run_m4b_study.py"


class SuiteTest(unittest.TestCase):
    def test_twenty_four_cases(self):
        self.assertEqual(len(suite.case_ids()), 24)
        self.assertEqual(len(set(suite.case_ids())), 24)

    def test_topology_structure(self):
        for name, (bottlenecks, _text) in suite.TOPOLOGIES.items():
            network = FluidNetwork(suite.parallel_paths(bottlenecks, name))
            with self.subTest(topology=name):
                self.assertEqual(network.default_route, ("h1", "sa", "m1", "sz", "h2"))
                self.assertEqual(len(network.routes), len(bottlenecks))
                self.assertEqual((network.ingress_link, network.egress_link), ("h1-sa", "h2-sz"))
                for index, capacity in enumerate(bottlenecks):
                    self.assertEqual(network.capacity_bps[suite.bottleneck_link(index)],
                                     capacity * 1e6)

    def test_same_demand_is_offered_to_every_topology(self):
        for workload in ("onoff-bursty", "sinusoid", "near-threshold"):
            traces = {suite.build_case(t, workload, 7).demand_bps for t in suite.TOPOLOGIES}
            self.assertEqual(len(traces), 1, workload)

    def test_cases_are_deterministic_and_seed_dependent(self):
        a = suite.build_case("balanced", "onoff-bursty", 3)
        b = suite.build_case("balanced", "onoff-bursty", 3)
        c = suite.build_case("balanced", "onoff-bursty", 4)
        self.assertEqual(a.demand_bps, b.demand_bps)
        self.assertNotEqual(a.demand_bps, c.demand_bps)
        self.assertEqual(len(a.demand_bps), 240)

    def test_moving_background_sits_on_one_real_bottleneck_at_a_time(self):
        case = suite.build_case("three-balanced", "moving-background", 1)
        network = FluidNetwork(case.topology)
        used = set()
        for step in case.background_bps:
            self.assertEqual(len(step), 1)
            (link, rate), = step.items()
            self.assertIn(link, network.capacity_bps)
            self.assertEqual(rate, 5e6)
            used.add(link)
        self.assertGreater(len(used), 1)
        self.assertIsNone(suite.build_case("balanced", "light", 1).background_bps)


class AblationSwitchTest(unittest.TestCase):
    def _changes(self, topology, workload, seed, **params):
        case = suite.build_case(topology, workload, seed)
        network = FluidNetwork(case.topology)
        policy = AdaptiveFlowPolicy(network, AdaptiveFlowParams(**params))
        result = simulate(network, policy, case.demand_bps, background_bps=case.background_bps,
                          seed=seed)
        return summarize(result, network)

    def test_defaults_are_the_m4a_design(self):
        params = AdaptiveFlowParams()
        self.assertTrue(params.counterfactual_return)
        self.assertTrue(params.use_loss_evidence)
        self.assertFalse(params.fresh_loss_evidence)

    def test_reactive_style_return_brings_the_oscillation_back(self):
        full = self._changes("dominant-alternate", "steady-overload", 0, return_hold_s=0.0)
        ablated = self._changes("dominant-alternate", "steady-overload", 0, return_hold_s=0.0,
                                counterfactual_return=False)
        self.assertEqual(full["route_changes"], 1)
        self.assertGreater(ablated["route_changes"], 10)

    def test_stale_loss_evidence_defect_and_its_post_hoc_fix(self):
        # M4B finding: after a burst ends the smoothed delivery ratio is still
        # low, so the frozen design moves onto a WEAKER path for nothing.
        frozen = self._changes("weaker-alternate", "onoff-bursty", 0)
        revised = self._changes("weaker-alternate", "onoff-bursty", 0, fresh_loss_evidence=True)
        self.assertGreater(frozen["route_changes"], 4)
        self.assertLess(revised["route_changes"], frozen["route_changes"])
        self.assertLess(revised["loss_pct"], frozen["loss_pct"])

    def test_loss_evidence_can_be_switched_off(self):
        on = self._changes("balanced", "moving-background", 0)
        off = self._changes("balanced", "moving-background", 0, use_loss_evidence=False)
        self.assertNotEqual((on["route_changes"], on["loss_pct"]),
                            (off["route_changes"], off["loss_pct"]))


class StatisticsTest(unittest.TestCase):
    def _rows(self, table):
        return [
            {"topology": "t", "workload": "w", "seed": seed, "variant": variant,
             **{m: (value if m in ("loss_pct", "route_changes") else 0.0) for m in study.METRICS}}
            for variant, per_seed in table.items() for seed, value in per_seed.items()
        ]

    def test_bootstrap_interval(self):
        values = [1.0, 2.0, 3.0, 4.0, 10.0]
        low, high = study.bootstrap_ci(values)
        self.assertEqual((low, high), study.bootstrap_ci(values))   # deterministic
        self.assertLess(low, 4.0)
        self.assertGreater(high, 4.0)
        self.assertEqual(study.bootstrap_ci([2.5] * 6), (2.5, 2.5))

    def test_paired_difference(self):
        rows = self._rows({"a": {1: 5.0, 2: 7.0}, "b": {1: 4.0, 2: 4.0}})
        diff = study.paired_differences(rows, "a", "b", "loss_pct")
        self.assertEqual((diff["mean"], diff["seeds"]), (2.0, 2))

    def test_factorial_effects_arithmetic(self):
        rows = self._rows({
            "adaptiveflow": {1: 2.0}, "adaptiveflow-no-forecast": {1: 3.0},
            "no-stability": {1: 10.0}, "no-forecast-no-stability": {1: 12.0},
        })
        effects = study.factorial_effects(rows, "loss_pct")
        self.assertEqual(effects["forecasting_effect"]["mean"], ((2 - 3) + (10 - 12)) / 2)
        self.assertEqual(effects["stability_effect"]["mean"], ((2 - 10) + (3 - 12)) / 2)
        self.assertEqual(effects["interaction"]["mean"], (2 - 3) - (10 - 12))


class StudyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seeds = study.EVALUATION_SEEDS[:2]
        cls.study = study.run_study(seeds=cls.seeds, sweep_seeds=cls.seeds[:1], jobs=4)

    def test_seed_sets_are_disjoint(self):
        self.assertFalse(set(study.DEVELOPMENT_SEEDS) & set(study.EVALUATION_SEEDS))
        self.assertEqual(len(study.EVALUATION_SEEDS), 30)

    def test_parallel_and_serial_runs_are_identical(self):
        keys = ["conventional", "reactive", "adaptiveflow"]
        serial = study.run_variants(keys, self.seeds[:1], oracles=True, jobs=1)
        parallel = study.run_variants(keys, self.seeds[:1], oracles=True, jobs=3)
        self.assertEqual(serial, parallel)
        self.assertEqual(len(serial), 24 * 5)

    def test_oracle_bounds_order(self):
        rows = study.run_variants(list(study.POLICIES), self.seeds[:1], oracles=True, jobs=4)
        by_case = {}
        for row in rows:
            by_case.setdefault((row["topology"], row["workload"]), {})[row["variant"]] = row
        for case, variants in by_case.items():
            dynamic = variants["oracle-dynamic"]["loss_pct"]
            static = variants["oracle-static"]["loss_pct"]
            with self.subTest(case=case):
                self.assertLessEqual(dynamic, static + 1e-9)
                self.assertLessEqual(static, variants["conventional"]["loss_pct"] + 1e-9)
                for policy in study.POLICIES:
                    self.assertLessEqual(dynamic, variants[policy]["loss_pct"] + 1e-9, policy)

    def test_structure_and_labelling(self):
        s = self.study
        self.assertEqual(s["kind"], "simulated-synthetic")
        self.assertIn("SIMULATED", s["label"])
        self.assertIn("not measurements", s["label"])
        self.assertEqual(s["config"]["evaluation_seeds"], list(self.seeds))
        self.assertEqual(s["config"]["topology_order"], list(suite.TOPOLOGIES))
        self.assertEqual(len(s["cases"]), 24)
        self.assertEqual(set(s["overall"]),
                         set(study.POLICIES) | {"oracle-static", "oracle-dynamic"})
        self.assertEqual(set(s["ablation"]["variants"]), set(study.ABLATIONS))
        self.assertEqual(set(s["sensitivity"]), set(study.SENSITIVITY_GRID))
        self.assertEqual(len(s["robustness"]["switch_outage_s"]), len(study.OUTAGE_GRID))
        self.assertEqual(s["config"]["adaptiveflow_params_frozen_in_m4a"]["return_hold_s"], 15.0)
        json.dumps(s)   # serialisable

    def test_study_is_reproducible(self):
        again = study.run_study(seeds=self.seeds, sweep_seeds=self.seeds[:1], jobs=2)
        self.assertEqual(json.dumps(again, sort_keys=True),
                         json.dumps(self.study, sort_keys=True))

    def test_conventional_never_changes_and_light_load_moves_nobody(self):
        self.assertEqual(self.study["overall"]["conventional"]["route_changes"]["mean"], 0.0)
        for case in self.study["cases"]:
            if case["workload"] == "light":
                for policy in study.POLICIES:
                    self.assertEqual(case["variants"][policy]["route_changes"]["mean"], 0.0)

    def test_report_states_what_the_numbers_are(self):
        text = render_study_report(self.study)
        self.assertIn("SIMULATED on SYNTHETIC demand", text)
        self.assertIn("Cases where AdaptiveFlow loses more than a baseline", text)
        self.assertIn("2x2 factorial", text)
        self.assertIn("not agreement with a real network", text)


class DiscrepancyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m4b-disc-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        from adaptiveflow import scenarios
        self.topology = scenarios.diamond_topology()
        self.network = FluidNetwork(self.topology)

    def test_consistent_conventional_trial_has_small_gaps(self):
        run = fixtures.build_run_dir(self.root, policy_id="conventional-shortest-path",
                                     run_id="synthetic-conv")
        _write_consistent_counters(run, self.network,
                                   [0.0] * 10 + [5.2] * 20 + [0.0] * 10 + [14.7] * 20)
        analysis = discrepancy.analyze_recorded_trial(run, self.network, self.topology)
        self.assertEqual(analysis["execution_mode"], "offline-dry-run")
        self.assertEqual(analysis["gaps_simulated_minus_recorded"]["route_changes"], 0)
        self.assertAlmostEqual(analysis["simulated"]["congested_loss_pct"], 100 * 4.7 / 14.7,
                               places=2)
        self.assertAlmostEqual(analysis["demand_check"]["congested"]["measured_mbit"], 14.7,
                               places=3)
        self.assertTrue(analysis["telemetry"]["available"])
        self.assertAlmostEqual(analysis["telemetry"]["delivery_ratio_mean"], 1.0, places=6)
        self.assertTrue(any("Sampling" in f for f in analysis["findings"]))

    def test_probe_gaps_estimate_the_swap_outage(self):
        run = fixtures.build_run_dir(self.root, policy_id="reactive-congestion-v1",
                                     run_id="synthetic-react", route_change_times=(45.0, 50.0))
        start = 1_795_841_364.0
        lines = ["PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data."]
        seq = 0
        for k in range(120):
            seq += 1
            t = k * 0.5
            if 45.0 <= t < 46.0 or 50.0 <= t < 51.0:   # two probes lost per change
                continue
            lines.append(f"[{start + t:.6f}] 64 bytes from 10.10.0.2: icmp_seq={seq} ttl=64 "
                         "time=24.3 ms")
        (run / "raw" / "ping.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        probe = discrepancy._probe_outage(run, (45.0, 50.0))
        self.assertTrue(probe["available"])
        self.assertAlmostEqual(probe["probe_interval_s"], 0.5, places=6)
        self.assertEqual(len(probe["per_change_outage_s"]), 2)
        self.assertAlmostEqual(probe["median_outage_s"], 1.0, places=6)
        self.assertEqual(probe["probes_lost_total"], 4)

    def test_inconsistent_trial_is_flagged_and_reported(self):
        run = fixtures.build_run_dir(self.root, policy_id="reactive-congestion-v1",
                                     run_id="synthetic-react", route_change_times=(45.0, 50.0, 55.0))
        analysis = discrepancy.analyze_recorded_trial(run, self.network, self.topology)
        self.assertEqual(analysis["recorded"]["route_changes"], 3)
        self.assertNotEqual(analysis["findings"], ["No discrepancy above the reporting thresholds."])
        self.assertEqual(len(analysis["outage_calibration"]), len(discrepancy.OUTAGE_GRID))
        text = discrepancy.render_discrepancy_report([analysis])
        self.assertIn("RECORDED", text)
        self.assertIn("synthetic-react", text)
        self.assertIn("is fitted to these same trials", text)
        self.assertIn("No recorded run directories", discrepancy.render_discrepancy_report([]))


@unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib not installed")
class FigureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seeds = study.EVALUATION_SEEDS[:2]
        cls.study = study.run_study(seeds=seeds, sweep_seeds=seeds[:1], jobs=4)

    def test_every_figure_is_written_and_labelled_simulated(self):
        from adaptiveflow import figures
        import matplotlib.pyplot as plt

        for key, builder in figures._BUILDERS.items():
            fig = builder(self.study)
            text = " ".join(t.get_text() for t in fig.findobj(match=lambda a: hasattr(a, "get_text")))
            with self.subTest(figure=key):
                self.assertIn("SIMULATED", text)
                self.assertIn("Not measurements", text)
            plt.close(fig)
        with tempfile.TemporaryDirectory() as tmp:
            before = len(plt.get_fignums())
            written = figures.generate_study_figures(self.study, tmp)
            names = sorted(Path(p).name for p in written)
            self.assertEqual(names, sorted(f"{k}.{f}" for k in figures.FIGURE_KEYS
                                           for f in ("pdf", "svg", "png")))
            self.assertTrue(all(Path(p).stat().st_size > 0 for p in written))
            self.assertEqual(len(plt.get_fignums()), before)

    def test_recorded_comparison_figure_labels_both_kinds(self):
        from adaptiveflow import figures
        import matplotlib.pyplot as plt

        analyses = [{"run_id": "r1", "recorded": {"route_changes": 9, "congested_loss_pct": 12.0},
                     "simulated": {"route_changes": 13, "congested_loss_pct": 11.0}}]
        fig = figures.figure_recorded_comparison(analyses)
        text = " ".join(t.get_text() for t in fig.findobj(match=lambda a: hasattr(a, "get_text")))
        self.assertIn("RECORDED", text)
        self.assertIn("SIMULATED", text)
        plt.close(fig)


class ScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("m4b_study_cli", SCRIPT)
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_full_run_with_a_recorded_trial_leaves_inputs_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            from adaptiveflow import scenarios
            network = FluidNetwork(scenarios.diamond_topology())
            run = fixtures.build_run_dir(root, policy_id="conventional-shortest-path",
                                         run_id="synthetic-conv")
            _write_consistent_counters(run, network, [5.0] * 30 + [14.0] * 30)

            def digest():
                return {str(p.relative_to(run)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(run.rglob("*")) if p.is_file()}

            before = digest()
            out_dir = root / "study"
            code, out, err = self._main("--output-dir", str(out_dir), "--seeds", "1",
                                        "--sweep-seeds", "1", "--jobs", "4", "--no-figures",
                                        "--recorded", str(run))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["recorded_trials"], 1)
            self.assertEqual(digest(), before)
            self.assertEqual(sorted(p.name for p in out_dir.iterdir()),
                             ["discrepancy.json", "discrepancy.md", "report.md", "study.json"])
            saved = json.loads((out_dir / "study.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["kind"], "simulated-synthetic")
            disc = json.loads((out_dir / "discrepancy.json").read_text(encoding="utf-8"))
            self.assertEqual(disc["kind"], "recorded-versus-simulated")
            self.assertEqual(disc["trials"][0]["run_id"], "synthetic-conv")

    def test_argument_and_path_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = fixtures.build_run_dir(root, policy_id="conventional-shortest-path",
                                         run_id="synthetic-conv")
            code, _out, err = self._main("--output-dir", str(run / "x"), "--recorded", str(run))
            self.assertEqual(code, 2)
            self.assertIn("must not be inside the run directory", err)
            (root / "full").mkdir()
            (root / "full" / "keep").write_text("x", encoding="utf-8")
            self.assertEqual(self._main("--output-dir", str(root / "full"))[0], 2)
            self.assertEqual(self._main("--output-dir", str(root / "a"), "--seeds", "0")[0], 2)
            code, _out, err = self._main("--output-dir", str(root / "b"),
                                         "--recorded", str(root / "missing"))
            self.assertEqual(code, 2)
            self.assertTrue(err.startswith("error:"))


if __name__ == "__main__":
    unittest.main()
