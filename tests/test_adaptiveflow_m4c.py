"""Tests for the M4C queue-aware model, validation split, r1 rule and protocol.

All demand is synthetic.  "Recorded" inputs are synthetic run directories in
the real artifact format, or the operator-reported M4B summary values.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import random
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import comparative_fixtures as fixtures
from adaptiveflow import (AdaptiveFlowPolicy, ConventionalPolicy,
                          FluidNetwork, ReactiveBaselinePolicy, simulate, summarize)
from adaptiveflow import m4c, queueing, validation
from adaptiveflow.recorded_validation import render_recorded_validation, validate_recorded_trial
from adaptiveflow.scenarios import diamond_topology
from adaptiveflow.suite import parallel_paths
from mapleleaf.topology import load_topology, parse_topology

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "run_m4c.py"
HAVE_MATPLOTLIB = importlib.util.find_spec("matplotlib") is not None
MBIT = 1e6


class QueueModelTest(unittest.TestCase):
    def setUp(self):
        self.topology = diamond_topology()
        self.net = queueing.QueueingNetwork(self.topology)
        self.default = self.net.default_route

    def test_parameters_come_from_the_emulator_configuration(self):
        self.assertEqual(queueing.FRAME_BYTES, 1066)
        self.assertEqual(queueing.DEFAULT_QUEUE_PACKETS, 1000)
        self.assertAlmostEqual(queueing.FRAME_FACTOR, 1066 / 1024)
        self.assertEqual(self.net.buffer_bits, 1000 * 1066 * 8)

    def test_conservation_on_random_inputs(self):
        rng = random.Random(4)
        offered = delivered = dropped = 0.0
        for _ in range(500):
            route = rng.choice(self.net.routes)
            demand = rng.uniform(0, 30 * MBIT)
            up = rng.choice((1.0, 1.0, 0.5))
            out = self.net.step(route, demand, {"s2-s4": rng.uniform(0, 3 * MBIT)}, 0.5,
                                forwarding_up=up)
            offered += demand * 0.5
            delivered += out.delivered_bps * 0.5
            dropped += out.dropped_bps * 0.5
            for lid, bits in out.queue_bits.items():
                self.assertGreaterEqual(bits, -1e-6)
                self.assertLessEqual(bits, self.net.buffer_bits + 1e-6)
            for lid, rate in out.link_tx_bps.items():
                self.assertLessEqual(rate, self.net.capacity_bps[lid] + 1e-6, lid)
        backlog_managed = sum(self.net.managed_backlog_bits(r) for r in self.net.routes)
        self.assertAlmostEqual(offered, delivered + dropped + backlog_managed, delta=1.0)

    def test_zero_buffer_equals_the_fluid_model_without_background(self):
        zero = queueing.QueueingNetwork(self.topology, queue_packets=0)
        fluid = FluidNetwork(self.topology)
        for demand in (0.0, 4 * MBIT, 10 * MBIT, 14.7 * MBIT, 40 * MBIT):
            for route in self.net.routes:
                self.assertAlmostEqual(zero.step(route, demand, None, 0.5).delivered_bps,
                                       fluid.propagate(route, demand)[1], places=6)

    def test_buffer_fills_then_drops_then_drains_after_the_load_stops(self):
        excess = 4 * MBIT * 0.5  # bits per interval above 10 Mbit/s
        out = self.net.step(self.default, 14 * MBIT, None, 0.5)
        self.assertEqual(out.dropped_bps, 0.0)
        self.assertAlmostEqual(out.queue_bits["s2-s4"], excess)
        self.assertAlmostEqual(out.route_delay_s, excess / 10e6)
        for _ in range(10):
            out = self.net.step(self.default, 14 * MBIT, None, 0.5)
        self.assertAlmostEqual(out.queue_bits["s2-s4"], self.net.buffer_bits)
        self.assertAlmostEqual(out.dropped_bps, 4 * MBIT)
        drained = 0.0
        for _ in range(4):
            out = self.net.step(self.default, 0.0, None, 0.5)
            drained += out.delivered_bps * 0.5
        self.assertAlmostEqual(drained, self.net.buffer_bits)
        self.assertEqual(out.queue_bits["s2-s4"], 0.0)

    def test_queue_on_an_abandoned_route_keeps_draining(self):
        for _ in range(3):
            self.net.step(self.default, 14 * MBIT, None, 0.5)
        stranded = self.net.managed_backlog_bits(self.default)
        self.assertGreater(stranded, 0.0)
        alternate = next(r for r in self.net.routes if r != self.default)
        out = self.net.step(alternate, 14 * MBIT, None, 0.5)
        drained = min(stranded, 10 * MBIT * 0.5)   # one interval at the link rate
        self.assertAlmostEqual(out.delivered_bps, 14 * MBIT + drained / 0.5)
        self.assertAlmostEqual(out.link_tx_bps["s2-s4"], drained / 0.5)
        self.assertAlmostEqual(self.net.managed_backlog_bits(self.default), stranded - drained)

    def test_outage_drops_fresh_traffic_only(self):
        for _ in range(2):
            self.net.step(self.default, 14 * MBIT, None, 0.5)
        backlog = self.net.managed_backlog_bits(self.default)
        out = self.net.step(self.default, 14 * MBIT, None, 0.5, forwarding_up=0.0)
        self.assertAlmostEqual(out.dropped_bps, 14 * MBIT)
        self.assertAlmostEqual(out.delivered_bps, backlog / 0.5)

    def test_shared_core_links_are_rejected(self):
        document = {
            "schema_version": 1, "topology_id": "shared",
            "nodes": [{"id": n, "kind": "host" if n.startswith("h") else "switch"}
                      for n in ("h1", "h2", "s1", "s2", "s3", "s4", "s5")],
            "links": [{"endpoints": e, "capacity_bps": 10_000_000, "delay_ms": 1}
                      for e in (["h1", "s1"], ["s1", "s2"], ["s2", "s3"], ["s2", "s4"],
                                ["s3", "s5"], ["s4", "s5"], ["s5", "h2"])],
        }
        with self.assertRaises(NotImplementedError):
            queueing.QueueingNetwork(parse_topology(document))
        with self.assertRaises(ValueError):
            queueing.QueueingNetwork(self.topology, queue_packets=-1)

    def test_parallel_path_suite_satisfies_the_model_assumptions(self):
        net = queueing.QueueingNetwork(parallel_paths((10, 10, 10), "t"))
        self.assertEqual(len(net.routes), 3)


class QueueSimulationTest(unittest.TestCase):
    def setUp(self):
        self.topology = diamond_topology()

    def _run(self, policy_factory, demand, **kwargs):
        net = queueing.QueueingNetwork(self.topology)
        return net, simulate(net, policy_factory(net), demand, **kwargs)

    def test_loss_is_counted_from_drops_and_delay_is_reported(self):
        demand = [14 * MBIT] * 40 + [0.0] * 20
        net, result = self._run(ConventionalPolicy, demand)
        self.assertEqual(result.model, "queue")
        summary = summarize(result, net)
        offered = 14 * MBIT * 40 * 0.5
        expected = (offered - 10 * MBIT * 20 - net.buffer_bits) / offered * 100
        self.assertAlmostEqual(summary["loss_pct"], expected, places=6)
        self.assertGreater(summary["p95_queue_delay_ms"], 800.0)
        self.assertEqual(summary["reorder_exposed_pct"], 0.0)

    def test_simulation_resets_buffers_between_runs(self):
        demand = [14 * MBIT] * 20
        net = queueing.QueueingNetwork(self.topology)
        first = summarize(simulate(net, ConventionalPolicy(net), demand), net)
        second = summarize(simulate(net, ConventionalPolicy(net), demand), net)
        self.assertEqual(first["loss_pct"], second["loss_pct"])

    def test_outage_spans_multiple_intervals(self):
        for factory in (FluidNetwork, queueing.QueueingNetwork):
            with self.subTest(model=factory.__name__):
                network = factory(self.topology)
                routes = network.routes
                alternate = next(route for route in routes if route != network.default_route)

                class SwitchOnce(ConventionalPolicy):
                    def decide(self, observation):
                        return alternate

                result = simulate(network, SwitchOnce(network), [MBIT] * 5,
                                  dt_s=0.5, switch_outage_s=1.25)
                self.assertEqual([step.dropped_bps for step in result.steps],
                                 [0.0, MBIT, MBIT, MBIT / 2.0, 0.0])

    def test_route_changes_record_stranded_traffic(self):
        net, result = self._run(lambda n: ReactiveBaselinePolicy(n, self.topology),
                                [14 * MBIT] * 40)
        self.assertGreater(len(result.changes), 5)
        self.assertTrue(any(c["stranded_bits"] > 0 for c in result.changes))
        self.assertGreater(summarize(result, net)["reorder_exposed_pct"], 0.0)

    def test_stranded_sensitivity_discards_old_route_backlog_once(self):
        network = queueing.QueueingNetwork(self.topology)
        alternate = next(route for route in network.routes if route != network.default_route)

        class FixedAfterSwitch(ConventionalPolicy):
            def decide(self, observation):
                return alternate

        result = simulate(network, FixedAfterSwitch(network), [14 * MBIT, 0.0, 0.0],
                          switch_outage_s=0.0, drop_stranded=True)
        self.assertEqual(sum(step.dropped_bps * 0.5 for step in result.steps), 2 * MBIT)
        self.assertEqual(sum(step.delivered_bps * 0.5 for step in result.steps), 5 * MBIT)
        self.assertEqual(network.managed_backlog_bits(network.default_route), 0.0)

    def test_fluid_results_are_unchanged(self):
        fluid = FluidNetwork(self.topology)
        result = simulate(fluid, ConventionalPolicy(fluid), [14 * MBIT] * 10)
        self.assertEqual(result.model, "fluid")
        summary = summarize(result, fluid)
        self.assertAlmostEqual(summary["loss_pct"], 100 * 4 / 14)
        self.assertNotIn("p95_queue_delay_ms", summary)
        self.assertTrue(all(abs(s.dropped_bps - 4 * MBIT) < 1e-6 for s in result.steps))


class ValidationTest(unittest.TestCase):
    """Regression tests of the M4C validation numbers (no fitted parameter)."""

    @classmethod
    def setUpClass(cls):
        cls.rows = {(r["policy"], r["model"], r["switch_outage_s"]): r
                    for r in validation.validate_against_reported()["rows"]}

    def test_data_sets_are_disjoint_and_labelled(self):
        self.assertFalse(set(validation.CALIBRATION_RUNS) & set(validation.EVALUATION_RUNS))
        self.assertEqual(validation.RECORDED_M4B["conventional"]["set"], "calibration")
        self.assertEqual(validation.RECORDED_M4B["reactive"]["set"], "evaluation")
        self.assertEqual(validation.validate_against_reported()["fitted_parameters"], [])

    def test_queue_model_reproduces_the_calibration_trials(self):
        queue = self.rows[("conventional", "queue", 0.0)]
        fluid = self.rows[("conventional", "fluid", 0.0)]
        self.assertLess(abs(queue["loss_error_pp"]), 0.5)
        self.assertGreater(abs(fluid["loss_error_pp"]), 2.5)

    def test_queue_model_without_outage_reproduces_the_evaluation_trials(self):
        self.assertAlmostEqual(self.rows[("reactive", "queue", 0.0)]
                               ["simulated_congested_loss_pct"], 0.0, places=6)
        self.assertGreater(self.rows[("reactive", "queue", 0.1)]
                           ["simulated_congested_loss_pct"], 5.0)
        self.assertGreater(self.rows[("reactive", "fluid", 0.0)]
                           ["simulated_congested_loss_pct"], 5.0)
        changes = self.rows[("reactive", "queue", 0.0)]["simulated_route_changes"]
        self.assertLessEqual(abs(changes - 15) / 15, 0.3)

    def test_outage_bound(self):
        strict = validation.outage_bound(recorded_loss_pct=0.0, resolution_pct=0.005)
        loose = validation.outage_bound(recorded_loss_pct=0.0, resolution_pct=0.5)
        self.assertEqual(strict["kind"], "inference-from-evaluation-data")
        curve = [p["congested_loss_pct"] for p in strict["curve"]]
        self.assertEqual(curve, sorted(curve))
        self.assertLess(strict["largest_consistent_grid_outage_s"], 1e-3)
        self.assertLess(loose["largest_consistent_grid_outage_s"], 0.01)
        self.assertGreaterEqual(loose["largest_consistent_grid_outage_s"],
                                strict["largest_consistent_grid_outage_s"])

    def test_forecast_overshoot_defect_is_documented(self):
        from adaptiveflow.m4c_report import overshoot_trace

        trace, change = overshoot_trace()
        self.assertLess(change, 30.0)   # leaves during the UNcongested phase
        peak = max(p["demand_point_bps"] for p in trace if p["time_s"] < 20)
        self.assertGreater(peak / 10e6, 0.8)
        self.assertLess(max(p["demand_bps"] for p in trace if p["time_s"] < 20) / 10e6, 0.6)
        scenario, demand = validation.planned_demand_frame_bps()
        net = queueing.QueueingNetwork(scenario.topology)
        from adaptiveflow import LastValuePredictor
        policy = AdaptiveFlowPolicy(net, predictor=LastValuePredictor())
        simulate(net, policy, demand)
        self.assertGreaterEqual(policy.decisions[0]["time_s"], 40.0)


class RecordedValidationTest(unittest.TestCase):
    def test_trace_replay_reports_both_models_and_rtt(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = fixtures.build_run_dir(tmp, policy_id="reactive-congestion-v1", run_id="r",
                                         route_change_times=(45.0, 50.0))
            result = validate_recorded_trial(run, "evaluation", diamond_topology(),
                                             allow_offline_fixtures=True)
        self.assertEqual(result["set"], "evaluation")
        self.assertEqual({(r["model"], r["switch_outage_s"]) for r in result["simulated"]},
                         {(model, outage) for model in ("fluid", "queue", "queue-drop-stranded")
                          for outage in (0.0, 0.1)})
        self.assertEqual(result["recorded"]["route_changes"], 2)
        for row in result["simulated"]:
            if row["model"] == "fluid":
                self.assertAlmostEqual(row["predicted_congested_rtt_p95_ms"],
                                       result["recorded"]["uncongested_rtt"]["avg_ms"])
        text = render_recorded_validation([result])
        self.assertIn("EVALUATION", text)
        self.assertIn("offline-fixture", text)
        self.assertIn("Input quality", text)
        self.assertIn("No model parameter was fitted", text)
        with self.assertRaises(ValueError):
            validate_recorded_trial(run, "training", diamond_topology())

    def test_fixture_requires_opt_in_and_policy_must_match_data_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            conv = fixtures.build_run_dir(tmp, policy_id="conventional-shortest-path", run_id="c")
            with self.assertRaisesRegex(ValueError, "expected live-mininet evidence"):
                validate_recorded_trial(conv, "calibration", diamond_topology())
            with self.assertRaisesRegex(ValueError, "evaluation requires policy"):
                validate_recorded_trial(conv, "evaluation", diamond_topology(),
                                        allow_offline_fixtures=True)


class R1RuleTest(unittest.TestCase):
    def _study(self, loss_upper, changes_upper, topology_lower):
        def block():
            return {
                "r1_minus_original": {
                    "loss_pct": {"ci95": [loss_upper - 1, loss_upper]},
                    "route_changes": {"ci95": [changes_upper - 1, changes_upper]},
                },
                "r1_minus_original_by_topology": {
                    "a": {"loss_pct": {"ci95": [topology_lower, topology_lower + 1]}},
                    "b": {"loss_pct": {"ci95": [-1.0, 0.0]}},
                },
            }
        return {"runs": {f"{m}@{m4c.PRIMARY_OUTAGE_S}": block() for m in ("fluid", "queue")}}

    def test_rule_is_applied_mechanically(self):
        self.assertTrue(m4c.apply_r1_rule(self._study(0.05, -0.1, 0.1))["adopt_r1"])
        self.assertFalse(m4c.apply_r1_rule(self._study(0.2, -0.1, 0.1))["adopt_r1"])
        self.assertFalse(m4c.apply_r1_rule(self._study(0.05, 0.1, 0.1))["adopt_r1"])
        decision = m4c.apply_r1_rule(self._study(0.05, -0.1, 0.3))
        self.assertFalse(decision["adopt_r1"])
        self.assertEqual(decision["checks"][0]["c_worst_topology"], "a")

    def test_confirmation_seeds_are_new(self):
        from adaptiveflow import study
        seen = set(study.DEVELOPMENT_SEEDS) | set(study.EVALUATION_SEEDS)
        self.assertFalse(seen & set(m4c.CONFIRMATION_SEEDS))
        self.assertFalse(seen & set(m4c.PROTOCOL["block_seeds"]))
        self.assertFalse(set(m4c.CONFIRMATION_SEEDS) & set(m4c.PROTOCOL["block_seeds"]))

    def test_small_confirmation_run_structure(self):
        result = m4c.run_confirmation(seeds=m4c.CONFIRMATION_SEEDS[:1], jobs=4)
        self.assertEqual(set(result["runs"]), {"fluid@0.0", "fluid@0.1", "queue@0.0", "queue@0.1"})
        self.assertIn("p95_queue_delay_ms", result["runs"]["queue@0.0"]["overall"]["reactive"])
        self.assertNotIn("p95_queue_delay_ms", result["runs"]["fluid@0.0"]["overall"]["reactive"])
        self.assertIn("adopt_r1", result["r1_decision"])


class ProtocolTest(unittest.TestCase):
    def test_topologies_load_and_meet_the_model_assumptions(self):
        for name, relative in m4c.PROTOCOL["topologies"].items():
            topology = load_topology(REPO / relative)
            self.assertEqual(topology.topology_id, name)
            net = queueing.QueueingNetwork(topology)
            self.assertEqual(len(net.routes), 2)
        balanced = FluidNetwork(load_topology(REPO / m4c.PROTOCOL["topologies"]["diamond-balanced-v1"]))
        self.assertEqual(balanced.capacity_bps["s2-s4"], balanced.capacity_bps["s3-s4"])

    def test_arm_order_is_a_deterministic_permutation(self):
        for seed in m4c.PROTOCOL["block_seeds"]:
            order = m4c.arm_order(seed)
            self.assertEqual(sorted(order), sorted(m4c.PROTOCOL["arms"]))
            self.assertEqual(order, m4c.arm_order(seed))
        self.assertGreater(len({tuple(m4c.arm_order(s)) for s in m4c.PROTOCOL["block_seeds"]}), 5)

    def test_frozen_predictions_are_reproducible(self):
        frozen = json.loads((REPO / "protocol" / "m4c" / "predictions.json").read_text())
        regenerated = m4c.pre_registered_predictions()
        self.assertEqual(json.dumps(frozen, sort_keys=True),
                         json.dumps(regenerated, sort_keys=True))
        self.assertEqual(frozen["protocol_id"], m4c.PROTOCOL["protocol_id"])
        self.assertEqual(len(frozen["cells"]), 2 * 2 * len(m4c.PROTOCOL["arms"]))

    def test_protocol_document_matches_the_machine_readable_protocol(self):
        text = (REPO / "docs" / "m4c-experimental-protocol.md").read_text(encoding="utf-8")
        self.assertIn(m4c.PROTOCOL["protocol_id"], text)
        for arm in m4c.PROTOCOL["arms"]:
            self.assertIn(f"`{arm}`", text)
        for name in m4c.PROTOCOL["topologies"]:
            self.assertIn(name, text)
        self.assertIn("3001", text)


class PredictionAgreementTest(unittest.TestCase):
    def test_exact_match_ignores_mapping_order(self):
        self.assertEqual(m4c.compare_predictions({"a": 1, "b": [2.0]},
                                                 {"b": [2.0], "a": 1}),
                         m4c.PredictionAgreement.EXACT)

    def test_roundoff_requires_close_float_values_at_every_changed_leaf(self):
        frozen = {"cells": [{"loss": 0.0, "delay": 852.8, "seed": 3001}]}
        generated = {"cells": [{"loss": 1e-14, "delay": math.nextafter(852.8, math.inf),
                                "seed": 3001}]}
        self.assertEqual(m4c.compare_predictions(frozen, generated),
                         m4c.PredictionAgreement.ROUNDOFF_EQUIVALENT)
        generated["cells"][0]["delay"] = 852.81
        self.assertEqual(m4c.compare_predictions(frozen, generated),
                         m4c.PredictionAgreement.SUBSTANTIVE_MISMATCH)

    def test_structural_and_discrete_mismatches(self):
        frozen = {"cells": [{"seed": 3001}, {"seed": 3002}], "route_changes": 16}
        for generated in (
            {"cells": frozen["cells"]},
            {**frozen, "extra": 0.0},
            {**frozen, "cells": frozen["cells"][:1]},
            {**frozen, "cells": frozen["cells"][::-1]},
            {**frozen, "cells": {}},
            {**frozen, "route_changes": 16.0},
            {**frozen, "route_changes": 15},
        ):
            with self.subTest(generated=generated):
                self.assertEqual(m4c.compare_predictions(frozen, generated),
                                 m4c.PredictionAgreement.SUBSTANTIVE_MISMATCH)


@unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib not installed")
class FigureTest(unittest.TestCase):
    def test_figures_and_captions(self):
        from adaptiveflow import m4c_figures
        from adaptiveflow.m4c_report import overshoot_trace
        import matplotlib.pyplot as plt

        confirmation = m4c.run_confirmation(seeds=m4c.CONFIRMATION_SEEDS[:1], jobs=4)
        bound = validation.outage_bound(recorded_loss_pct=0.0, resolution_pct=0.005)
        fluid_curve = validation.outage_bound(recorded_loss_pct=0.0, resolution_pct=0.005,
                                              model="fluid")["curve"]
        trace, change = overshoot_trace()
        before = len(plt.get_fignums())
        with tempfile.TemporaryDirectory() as tmp:
            written = m4c_figures.generate_m4c_figures(
                validation=validation.validate_against_reported(), bounds=bound,
                fluid_curve=fluid_curve,
                mechanism={k: validation.queue_timeseries(k) for k in ("conventional", "reactive")},
                confirmation=confirmation, overshoot_trace=trace, overshoot_change_s=change,
                output_dir=tmp)
            names = sorted(Path(p).name for p in written)
            self.assertEqual(names, sorted([f"{k}.{f}" for k in m4c_figures.M4C_FIGURE_KEYS
                                            for f in ("pdf", "svg", "png")] + ["captions.md"]))
            captions = (Path(tmp) / "captions.md").read_text(encoding="utf-8")
        for key in m4c_figures.M4C_FIGURE_KEYS:
            self.assertIn(f"## {key}", captions)
        self.assertIn("not blind", captions)
        self.assertIn("inference from the evaluation", captions)
        self.assertEqual(len(plt.get_fignums()), before)


class ScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("m4c_cli", SCRIPT)
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_run_with_labelled_recorded_trials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cal = fixtures.build_run_dir(root, policy_id="conventional-shortest-path", run_id="c")
            ev = fixtures.build_run_dir(root, policy_id="reactive-congestion-v1", run_id="e",
                                        route_change_times=(45.0,))
            out_dir = root / "m4c"
            code, out, err = self._main("--output-dir", str(out_dir), "--seeds", "1",
                                        "--jobs", "4", "--no-figures", "--allow-offline-fixtures",
                                        "--calibration", str(cal), "--evaluation", str(ev))
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["predictions_match_frozen"])
            self.assertEqual(payload["prediction_agreement"], "exact")
            self.assertEqual(payload["recorded_trials"], 2)
            recorded = json.loads((out_dir / "recorded_validation.json").read_text())
            self.assertEqual([t["set"] for t in recorded["trials"]], ["calibration", "evaluation"])
            self.assertTrue(all(t["evidence_kind"] == "offline-fixture"
                                for t in recorded["trials"]))
            self.assertIn("Pre-declared r1 rule", (out_dir / "report.md").read_text())

    def test_nonexact_predictions_are_reported_and_fail_the_cli(self):
        confirmation = m4c.run_confirmation(seeds=m4c.CONFIRMATION_SEEDS[:1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frozen = root / "frozen.json"
            frozen.write_text('{"loss": 1.0}', encoding="utf-8")
            with patch.object(self.cli, "FROZEN_PREDICTIONS", frozen), \
                    patch.object(self.cli, "run_confirmation", return_value=confirmation):
                for status, loss in (("roundoff-equivalent", math.nextafter(1.0, math.inf)),
                                     ("substantive-mismatch", 1.01)):
                    with self.subTest(status=status):
                        output = root / status
                        with patch.object(self.cli, "pre_registered_predictions",
                                          return_value={"loss": loss}):
                            code, out, err = self._main("--output-dir", str(output), "--no-figures")
                        self.assertEqual(code, 1, err)
                        payload = json.loads(out)
                        self.assertFalse(payload["predictions_match_frozen"])
                        self.assertEqual(payload["prediction_agreement"], status)
                        self.assertIn(status, (output / "report.md").read_text())

    def test_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = fixtures.build_run_dir(root, policy_id="conventional-shortest-path", run_id="c")
            code, _o, err = self._main("--output-dir", str(root / "x"),
                                       "--calibration", str(run), "--evaluation", str(run))
            self.assertEqual(code, 2)
            self.assertIn("only one data set", err)
            code, _o, err = self._main("--output-dir", str(run / "x"), "--calibration", str(run))
            self.assertEqual(code, 2)
            self.assertEqual(self._main("--output-dir", str(root / "y"), "--seeds", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
