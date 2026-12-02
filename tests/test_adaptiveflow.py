"""Unit tests for the AdaptiveFlow offline research model (M4A).

Standard library only; no matplotlib, no controller, no network.  All
demand here is synthetic.
"""

from __future__ import annotations

import hashlib
import io
import importlib.util
import json
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import comparative_fixtures as fixtures
from adaptiveflow import (
    AdaptiveFlowParams,
    AdaptiveFlowPolicy,
    ConventionalPolicy,
    FluidNetwork,
    HoltPredictor,
    LastValuePredictor,
    Observation,
    ReactiveBaselinePolicy,
    simulate,
    summarize,
)
from adaptiveflow import evaluate, scenarios
from adaptiveflow.recorded import _resample, load_recorded_trace, validate_fluid_model
from mapleleaf.emulation_contracts import LinkCounterSample
from mapleleaf.reactive import LinkUtilizationSample, ReactiveRoutingPolicy

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "evaluate_adaptiveflow_offline.py"
MBIT = 1e6
DEFAULT = ("h1", "s1", "s2", "s4", "h2")
ALTERNATE = ("h1", "s1", "s3", "s4", "h2")


def _diamond():
    topology = scenarios.diamond_topology()
    return topology, FluidNetwork(topology)


def _trace(*segments):
    """``_trace((seconds, mbit), ...)`` at the default 0.5 s interval."""
    out = []
    for seconds, mbit in segments:
        out += [mbit * MBIT] * int(seconds * 2)
    return out


# ---------------------------------------------------------------------------
# Predictor
# ---------------------------------------------------------------------------


class PredictorTest(unittest.TestCase):
    def test_constant_series_is_forecast_exactly(self):
        predictor = HoltPredictor()
        for _ in range(50):
            predictor.update(5e6)
        for horizon in (1, 4, 20):
            self.assertAlmostEqual(predictor.forecast(horizon), 5e6, places=3)
        self.assertAlmostEqual(predictor.abs_error, 0.0, places=3)
        self.assertAlmostEqual(predictor.upper(4), predictor.forecast(4), places=3)

    def test_linear_ramp_is_extrapolated_upwards(self):
        predictor = HoltPredictor()
        for k in range(60):
            predictor.update(1e6 + k * 1e5)
        last = 1e6 + 59 * 1e5
        self.assertGreater(predictor.forecast(1), last)
        self.assertGreater(predictor.forecast(4), predictor.forecast(1))
        # Damping keeps the extrapolation below the undamped straight line.
        self.assertLess(predictor.forecast(4), last + 4 * 1e5 + 1.0)
        self.assertGreater(predictor.trend, 0.0)

    def test_forecast_is_never_negative_and_upper_dominates(self):
        predictor = HoltPredictor()
        for value in (9e6, 6e6, 3e6, 0.0, 0.0):
            predictor.update(value)
            for horizon in (1, 8):
                self.assertGreaterEqual(predictor.forecast(horizon), 0.0)
                self.assertGreaterEqual(predictor.upper(horizon), predictor.forecast(horizon))

    def test_first_sample_initialises_level_without_error(self):
        predictor = HoltPredictor()
        self.assertFalse(predictor.ready)
        self.assertEqual(predictor.forecast(3), 0.0)
        predictor.update(7e6)
        self.assertTrue(predictor.ready)
        self.assertEqual(predictor.forecast(3), 7e6)
        self.assertIsNone(predictor.last_error)

    def test_update_equations(self):
        predictor = HoltPredictor(alpha=0.5, beta=0.3, phi=0.9, gamma=0.2)
        predictor.update(0.0)
        predictor.update(10.0)   # e = 10, l = 5, t = 0.3 * 5 = 1.5, s = 2
        self.assertAlmostEqual(predictor.level, 5.0)
        self.assertAlmostEqual(predictor.trend, 1.5)
        self.assertAlmostEqual(predictor.abs_error, 2.0)
        self.assertAlmostEqual(predictor.forecast(2), 5.0 + (0.9 + 0.81) * 1.5)

    def test_last_value_predictor(self):
        predictor = LastValuePredictor()
        self.assertEqual(predictor.forecast(), 0.0)
        predictor.update(3e6)
        predictor.update(4e6)
        self.assertEqual((predictor.forecast(5), predictor.upper(5)), (4e6, 4e6))

    def test_parameter_validation(self):
        for kwargs in ({"alpha": 0.0}, {"alpha": 1.5}, {"beta": -0.1}, {"phi": 1.2},
                       {"gamma": 0.0}, {"z": -1.0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                HoltPredictor(**kwargs)
        with self.assertRaises(ValueError):
            HoltPredictor().forecast(0)


# ---------------------------------------------------------------------------
# Fluid network
# ---------------------------------------------------------------------------


class FluidNetworkTest(unittest.TestCase):
    def setUp(self):
        self.topology, self.network = _diamond()

    def test_structure_matches_the_live_system(self):
        n = self.network
        self.assertEqual(n.default_route, DEFAULT)
        self.assertEqual(n.routes, (DEFAULT, ALTERNATE))
        self.assertEqual((n.ingress_link, n.egress_link), ("h1-s1", "h2-s4"))
        self.assertEqual(n.core_links, {"s1-s2", "s2-s4", "s1-s3", "s3-s4"})
        self.assertEqual(n.capacity_bps["s2-s4"], 10e6)
        self.assertEqual(n.switches_on(DEFAULT), 3)

    def test_demand_below_capacity_is_delivered_in_full(self):
        loads, delivered = self.network.propagate(DEFAULT, 5e6)
        self.assertEqual(delivered, 5e6)
        self.assertEqual(loads["s2-s4"].carried_bps, 5e6)
        self.assertEqual(loads["s1-s3"].measured_bps, 0.0)

    def test_bottleneck_caps_delivery_and_everything_downstream(self):
        loads, delivered = self.network.propagate(DEFAULT, 14e6)
        self.assertEqual(delivered, 10e6)
        self.assertEqual(loads["s1-s2"].carried_bps, 14e6)     # upstream: full demand
        self.assertEqual(loads["s2-s4"].arriving_bps, 14e6)
        self.assertEqual(loads["s2-s4"].carried_bps, 10e6)
        self.assertEqual(loads["h2-s4"].carried_bps, 10e6)     # downstream: capped

    def test_background_takes_capacity_first(self):
        loads, delivered = self.network.propagate(DEFAULT, 9e6, {"s2-s4": 4e6})
        self.assertEqual(delivered, 6e6)
        self.assertEqual(loads["s2-s4"].measured_bps, 10e6)

    def test_delivery_never_exceeds_demand_or_goes_negative(self):
        rng = random.Random(7)
        for _ in range(200):
            demand = rng.uniform(0, 30e6)
            background = {lid: rng.uniform(0, 1.2 * cap)
                          for lid, cap in self.network.capacity_bps.items()}
            for route in self.network.routes:
                loads, delivered = self.network.propagate(route, demand, background)
                self.assertGreaterEqual(delivered, 0.0)
                self.assertLessEqual(delivered, demand + 1e-6)
                for lid, load in loads.items():
                    self.assertLessEqual(load.measured_bps, self.network.capacity_bps[lid] + 1e-6)


# ---------------------------------------------------------------------------
# Baseline policies
# ---------------------------------------------------------------------------


class BaselinePolicyTest(unittest.TestCase):
    def setUp(self):
        self.topology, self.network = _diamond()

    def test_conventional_never_changes_route(self):
        result = simulate(self.network, ConventionalPolicy(self.network), _trace((30, 20)))
        self.assertEqual(result.changes, [])
        self.assertTrue(all(step.route == DEFAULT for step in result.steps))

    def test_reactive_adapter_is_the_unmodified_m3_policy(self):
        """Same inputs to the adapter and to the M3 class give the same routes."""
        demand = _trace((5, 2), (20, 14), (5, 2))
        result = simulate(self.network, ReactiveBaselinePolicy(self.network, self.topology),
                          demand, switch_outage_s=0.0)
        reference = ReactiveRoutingPolicy(self.topology)
        route, expected = DEFAULT, []
        for k, d in enumerate(demand):
            loads, _delivered = self.network.propagate(route, d)
            now = (k + 1) * 0.5
            samples = [
                LinkUtilizationSample(lid, loads[lid].measured_bps / self.network.capacity_bps[lid], now)
                for lid in sorted(self.network.core_links)
            ]
            decision = reference.decide(samples, now)
            if decision.action == "switch-route":
                expected.append(now)
            route = tuple(decision.route)
        self.assertEqual([c["time_s"] for c in result.changes], expected)
        self.assertGreater(len(expected), 4)   # it oscillates under sustained overload

    def test_reactive_oscillates_because_the_alternate_looks_idle(self):
        result = simulate(self.network, ReactiveBaselinePolicy(self.network, self.topology),
                          _trace((60, 14)))
        summary = summarize(result, self.network)
        self.assertGreater(summary["route_changes"], 20)
        self.assertGreaterEqual(summary["flaps"], summary["route_changes"] - 1)


# ---------------------------------------------------------------------------
# AdaptiveFlow decision rule
# ---------------------------------------------------------------------------


class AdaptiveFlowPolicyTest(unittest.TestCase):
    def setUp(self):
        self.topology, self.network = _diamond()

    def _run(self, demand, **kwargs):
        params = kwargs.pop("params", None)
        policy = AdaptiveFlowPolicy(self.network, params)
        return policy, simulate(self.network, policy, demand, **kwargs)

    def test_stationary_overload_gives_exactly_one_change_and_no_return(self):
        # Proposition 1 of the design.
        _policy, result = self._run(_trace((5, 2), (120, 14)))
        self.assertEqual(len(result.changes), 1)
        self.assertEqual(result.changes[0]["route"], ALTERNATE)
        self.assertEqual(summarize(result, self.network)["flaps"], 0)

    def test_no_change_while_demand_stays_below_the_high_threshold(self):
        _policy, result = self._run(_trace((60, 7.5)))
        self.assertEqual(result.changes, [])

    def test_step_onset_does_not_trigger_a_spurious_change(self):
        # A 0 -> 5.2 Mbit/s step makes the trend forecast overshoot; the
        # point forecast must still stay below 0.8 of the 10 Mbit/s bottleneck.
        policy, result = self._run(_trace((10, 0), (20, 5.2)))
        self.assertEqual(result.changes, [])
        self.assertLess(max(t["rho_active"] for t in policy.trace), 0.8)

    def test_stays_put_inside_the_hysteresis_band(self):
        _policy, result = self._run(_trace((20, 14), (60, 7)))
        self.assertEqual(len(result.changes), 1)

    def test_returns_to_default_only_after_the_return_hold(self):
        _policy, result = self._run(_trace((20, 14), (60, 3)))
        self.assertEqual([c["route"] for c in result.changes], [ALTERNATE, DEFAULT])
        left_overload_at = 20.0
        self.assertGreaterEqual(result.changes[1]["time_s"] - left_overload_at, 15.0)

    def test_return_hold_restarts_when_a_burst_interrupts_it(self):
        demand = _trace((10, 14), (10, 3), (1, 14), (10, 3), (1, 14), (10, 3))
        _policy, result = self._run(demand)
        self.assertEqual(len(result.changes), 1)

    def test_minimum_dwell_is_respected_on_random_demand(self):
        for seed in range(15):
            rng = random.Random(seed)
            demand = [rng.choice((2, 6, 9, 14, 20)) * MBIT for _ in range(400)]
            params = AdaptiveFlowParams(return_hold_s=1.0, switch_budget=1000)
            _policy, result = self._run(demand, params=params, measurement_noise=0.1, seed=seed)
            times = [c["time_s"] for c in result.changes]
            for earlier, later in zip(times, times[1:]):
                self.assertGreaterEqual(later - earlier, params.min_dwell_s - 1e-9, seed)

    def test_switch_budget_bounds_changes_in_every_window(self):
        for seed in range(15):
            rng = random.Random(100 + seed)
            demand = [rng.choice((2, 14)) * MBIT for _ in range(600)]
            params = AdaptiveFlowParams(return_hold_s=0.0, min_dwell_s=0.0,
                                        switch_budget=3, budget_window_s=20.0)
            _policy, result = self._run(demand, params=params)
            times = [c["time_s"] for c in result.changes]
            for index, start in enumerate(times):
                in_window = [t for t in times[index:] if t - start < params.budget_window_s]
                self.assertLessEqual(len(in_window), params.switch_budget, seed)

    def test_leaves_a_busy_alternate_using_measured_loss(self):
        scenario = scenarios.constrained_alternate()
        network = FluidNetwork(scenario.topology)
        policy = AdaptiveFlowPolicy(network)
        result = simulate(network, policy, scenario.demand_bps,
                          background_bps=scenario.background_bps)
        routes = [c["route"] for c in result.changes]
        self.assertEqual(routes, [ALTERNATE, DEFAULT, ALTERNATE])
        # Back on the default route within 2 s of the background appearing.
        self.assertLess(result.changes[1]["time_s"], 22.0 + 1e-9)
        self.assertLess(summarize(result, network)["loss_pct"], 2.0)

    def test_without_egress_telemetry_no_loss_is_assumed(self):
        policy = AdaptiveFlowPolicy(self.network)
        for k in range(10):
            policy.decide(Observation((k + 1) * 0.5, {"h1-s1": 5e6, "s1-s2": 5e6, "s2-s4": 5e6},
                                      5e6, None))
        self.assertEqual(policy.current_route, DEFAULT)
        self.assertEqual(policy._state.delivery_ratio, 1.0)

    def test_telemetry_noise_does_not_cause_flapping_at_default_parameters(self):
        for seed in range(10):
            scenario = scenarios.threshold_noise(seed=seed)
            policy = AdaptiveFlowPolicy(self.network)
            result = simulate(self.network, policy, scenario.demand_bps,
                              measurement_noise=0.05, seed=seed)
            self.assertLessEqual(len(result.changes), 2, seed)
            self.assertEqual(summarize(result, self.network)["flaps"], 0, seed)

    def test_forecast_uncertainty_never_adds_changes(self):
        """A wider upper bound (larger z) can only delay or remove returns."""
        demand = _trace((15, 14), (30, 3), (15, 14), (30, 3))
        counts = []
        for z in (0.0, 1.0, 4.0):
            policy = AdaptiveFlowPolicy(self.network, predictor=HoltPredictor(z=z))
            counts.append(len(simulate(self.network, policy, demand, measurement_noise=0.05,
                                       seed=3).changes))
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_decisions_are_recorded_with_their_evidence(self):
        policy, _result = self._run(_trace((5, 2), (20, 14)))
        (decision,) = policy.decisions
        self.assertEqual(decision["reason"], "predicted overload on the active route")
        self.assertGreaterEqual(decision["rho_previous"], 0.8)
        self.assertLess(decision["rho_target"], decision["rho_previous"] - 0.1)

    def test_determinism(self):
        demand = scenarios.threshold_noise(seed=5).demand_bps
        runs = [
            [c["time_s"] for c in simulate(self.network, AdaptiveFlowPolicy(self.network), demand,
                                           measurement_noise=0.05, seed=9).changes]
            for _ in range(2)
        ]
        self.assertEqual(runs[0], runs[1])

    def test_parameter_validation(self):
        for kwargs in ({"low": 0.9, "high": 0.8}, {"high": 0.0, "low": 0.0}, {"gain_margin": -0.1},
                       {"min_dwell_s": -1.0}, {"budget_window_s": 0.0}, {"leave_hold_s": -1.0},
                       {"loss_tolerance": 1.0}, {"horizon": 0}, {"switch_budget": 0},
                       {"background_alpha": 0.0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                AdaptiveFlowParams(**kwargs)


# ---------------------------------------------------------------------------
# Simulator and metrics
# ---------------------------------------------------------------------------


class SimulatorTest(unittest.TestCase):
    def setUp(self):
        self.topology, self.network = _diamond()

    def test_every_policy_reacts_with_one_interval_of_delay(self):
        demand = _trace((5, 2), (20, 14))
        for policy in (ReactiveBaselinePolicy(self.network, self.topology),
                       AdaptiveFlowPolicy(self.network, AdaptiveFlowParams(leave_hold_s=0.0))):
            result = simulate(self.network, policy, demand)
            self.assertGreaterEqual(result.changes[0]["time_s"], 5.0 + 0.5, policy.name)

    def test_route_swap_outage_costs_delivery_in_the_first_interval(self):
        demand = _trace((5, 2), (20, 14))
        delivered = {}
        for outage in (0.0, 0.25):
            policy = AdaptiveFlowPolicy(self.network)
            result = simulate(self.network, policy, demand, switch_outage_s=outage)
            first = next(step for step in result.steps if step.switched)
            delivered[outage] = first.delivered_bps
        self.assertAlmostEqual(delivered[0.25], delivered[0.0] * 0.5)

    def test_summary_metrics(self):
        demand = _trace((5, 2), (20, 14))
        result = simulate(self.network, ConventionalPolicy(self.network), demand)
        summary = summarize(result, self.network, phases=[("low", 0, 5), ("high", 5, 25)])
        self.assertAlmostEqual(summary["offered_mbit"], 2 * 5 + 14 * 20)
        self.assertAlmostEqual(summary["delivered_mbit"], 2 * 5 + 10 * 20)
        self.assertAlmostEqual(summary["loss_pct_low"], 0.0)
        self.assertAlmostEqual(summary["loss_pct_high"], 100 * 4 / 14)
        self.assertEqual(summary["overload_time_s"], 20.0)
        self.assertEqual(summary["overload_episodes"], 1)
        self.assertEqual(summary["mean_time_to_mitigate_s"], 20.0)
        self.assertEqual((summary["route_changes"], summary["flaps"], summary["flow_mods"]), (0, 0, 0))

    def test_flow_mods_and_flaps_are_counted_per_change(self):
        result = simulate(self.network, ReactiveBaselinePolicy(self.network, self.topology),
                          _trace((20, 14)))
        summary = summarize(result, self.network)
        # 3 switches per route, 2 rules per switch, removed and installed.
        self.assertEqual(summary["flow_mods"], 12 * summary["route_changes"])
        self.assertEqual(summary["flaps"], summary["route_changes"] - 1)
        self.assertEqual(summarize(result, self.network, flap_window_s=0.0)["flaps"], 0)

    def test_argument_validation(self):
        policy = ConventionalPolicy(self.network)
        with self.assertRaises(ValueError):
            simulate(self.network, policy, [1.0], dt_s=0.0)
        with self.assertRaises(ValueError):
            simulate(self.network, policy, [1.0], switch_outage_s=-1.0)


# ---------------------------------------------------------------------------
# Recorded-artifact replay (on a SYNTHETIC run directory in the real format)
# ---------------------------------------------------------------------------


def _write_consistent_counters(run_dir: Path, network: FluidNetwork, demand_mbit) -> None:
    """Replace link_counters.jsonl with counters of a conventional fluid run.

    ``demand_mbit[i]`` is the offered rate during second ``i``.  Host access
    links are polled on the switch side: traffic from h1 is *received* there.
    """
    interfaces = {"h1-s1": "s1-eth1", "s1-s2": "s1-eth2", "s2-s4": "s2-eth2",
                  "s1-s3": "s1-eth3", "s3-s4": "s3-eth2", "h2-s4": "s4-eth1"}
    totals = {lid: 0 for lid in interfaces}
    lines = []
    for second in range(len(demand_mbit) + 1):
        if second:
            loads, _ = network.propagate(network.default_route, demand_mbit[second - 1] * MBIT)
            for lid in totals:
                totals[lid] += int(loads[lid].measured_bps / 8)
        for lid, name in interfaces.items():
            rx_side = lid == "h1-s1"
            sample = LinkCounterSample(
                elapsed_s=float(second), link_id=lid, endpoints=tuple(lid.split("-")),
                interface_name=name, capacity_bps=int(network.capacity_bps[lid]),
                tx_bytes=0 if rx_side else totals[lid], rx_bytes=totals[lid] if rx_side else 0,
                tx_packets=0, rx_packets=0, tx_dropped=0, rx_dropped=0,
            )
            lines.append(json.dumps(sample.to_dict(), sort_keys=True))
    (run_dir / "raw" / "link_counters.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


class RecordedTraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m4a-recorded-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.topology, self.network = _diamond()
        self.demand = [0.0] * 10 + [5.2] * 20 + [0.0] * 10 + [14.7] * 20
        self.run_dir = fixtures.build_run_dir(
            self.root, policy_id="conventional-shortest-path", run_id="synthetic-conv")
        _write_consistent_counters(self.run_dir, self.network, self.demand)

    def test_demand_is_recovered_from_the_ingress_link(self):
        trace = load_recorded_trace(self.run_dir, self.network)
        self.assertEqual(trace.run_id, "synthetic-conv")
        self.assertEqual(trace.source_interval_s, 1.0)
        self.assertEqual(len(trace.demand_bps), 120)
        for second, mbit in enumerate(self.demand):
            for half in (0, 1):
                self.assertAlmostEqual(trace.demand_bps[2 * second + half] / MBIT, mbit, places=3)
        self.assertEqual(trace.recorded_change_times_s, ())
        self.assertEqual(trace.phases, (("uncongested", 10.0, 30.0), ("congested", 40.0, 60.0)))

    def test_fluid_model_reproduces_a_consistent_conventional_trial(self):
        trace = load_recorded_trace(self.run_dir, self.network)
        report = validate_fluid_model(trace, self.network, self.topology)
        self.assertEqual((report["recorded_route_changes"], report["simulated_route_changes"]), (0, 0))
        self.assertGreater(report["utilization_samples_compared"], 50)
        self.assertLess(report["bottleneck_utilization_mae"], 0.01)

    def test_inconsistent_counters_are_exposed_by_validation(self):
        # The stock M3.3 fixture counters are not a fluid-model run.
        other = fixtures.build_run_dir(
            self.root, policy_id="conventional-shortest-path", run_id="synthetic-arbitrary")
        report = validate_fluid_model(load_recorded_trace(other, self.network),
                                      self.network, self.topology)
        self.assertGreater(report["bottleneck_utilization_mae"], 0.1)

    def test_missing_ingress_counters_is_an_error(self):
        path = self.run_dir / "raw" / "link_counters.jsonl"
        kept = [line for line in path.read_text().splitlines() if '"h1-s1"' not in line]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ingress link"):
            load_recorded_trace(self.run_dir, self.network)

    def test_resample_holds_interval_rates_and_zero_fills_gaps(self):
        intervals = [(0.0, 1.0, 4.0), (1.0, 2.0, 8.0), (3.0, 4.0, 2.0)]
        self.assertEqual(_resample(intervals, 5.0, 0.5),
                         (4.0, 4.0, 8.0, 8.0, 0.0, 0.0, 2.0, 2.0, 0.0, 0.0))

    def test_resample_conserves_bits_across_unaligned_boundaries(self):
        self.assertEqual(_resample([(0.125, 0.625, 8.0), (0.625, 0.75, 16.0)], 0.75, 0.5),
                         (6.0, 6.0))

    def test_loading_never_modifies_the_run_directory(self):
        def digest():
            return {
                str(p.relative_to(self.run_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.run_dir.rglob("*")) if p.is_file()
            }
        before = digest()
        trace = load_recorded_trace(self.run_dir, self.network)
        evaluate.evaluate_recorded([trace], self.network, self.topology)
        self.assertEqual(digest(), before)


# ---------------------------------------------------------------------------
# Evaluation harness, report and script
# ---------------------------------------------------------------------------


class EvaluationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.synthetic = evaluate.evaluate_synthetic(seeds=(0, 1))

    def test_every_scenario_reports_every_policy(self):
        names = [s["name"] for s in self.synthetic["scenarios"]]
        self.assertIn("experiment-workload", names)
        self.assertNotIn("threshold-noise", names)   # reported per seed instead
        for scenario in self.synthetic["scenarios"]:
            self.assertEqual(set(scenario["policies"]), set(evaluate.POLICY_LABELS))

    def test_headline_properties_hold_in_every_synthetic_scenario(self):
        for scenario in self.synthetic["scenarios"]:
            rows = scenario["policies"]
            with self.subTest(scenario=scenario["name"]):
                self.assertEqual(rows["conventional"]["route_changes"], 0)
                self.assertLess(rows["adaptiveflow"]["route_changes"],
                                rows["reactive"]["route_changes"])
                self.assertLessEqual(rows["adaptiveflow"]["flaps"], 1)
                self.assertLessEqual(rows["adaptiveflow"]["loss_pct"],
                                     rows["reactive"]["loss_pct"])

    def test_report_separates_synthetic_from_recorded(self):
        text = evaluate.render_report(self.synthetic, None)
        self.assertIn("Part A - SYNTHETIC scenarios", text)
        self.assertIn("Part B - RECORDED trials", text)
        self.assertIn("No recorded run directories were supplied", text)
        self.assertIn("None of it is a live measurement", text)
        self.assertLess(text.index("SYNTHETIC"), text.index("RECORDED"))

    def test_scenarios_are_deterministic(self):
        first = scenarios.build_scenarios(seed=3)
        second = scenarios.build_scenarios(seed=3)
        self.assertEqual([s.demand_bps for s in first], [s.demand_bps for s in second])
        self.assertNotEqual(scenarios.threshold_noise(seed=1).demand_bps,
                            scenarios.threshold_noise(seed=2).demand_bps)


class ScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("m4a_offline_eval", SCRIPT)
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m4a-script-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_writes_report_and_results_with_a_recorded_trial(self):
        _topology, network = _diamond()
        run_dir = fixtures.build_run_dir(
            self.root, policy_id="conventional-shortest-path", run_id="synthetic-conv")
        _write_consistent_counters(run_dir, network, [5.0] * 30 + [14.0] * 30)
        out_dir = self.root / "eval"
        code, out, err = self._main("--recorded", str(run_dir), "--seeds", "2",
                                    "--output-dir", str(out_dir))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["recorded_trials"], 1)
        results = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(results["schema"], "mapleleaf.adaptiveflow-offline-eval-v1")
        self.assertEqual(results["synthetic"]["kind"], "synthetic")
        (trial,) = results["recorded"]["trials"]
        self.assertEqual(trial["run_id"], "synthetic-conv")
        self.assertEqual(trial["execution_mode"], "offline-dry-run")
        self.assertEqual(trial["policies"]["adaptiveflow"]["route_changes"], 1)
        report = (out_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("Fluid-model validation against the record", report)
        self.assertIn("synthetic-conv", report)

    def test_refuses_to_overwrite_or_write_into_a_run_directory(self):
        run_dir = fixtures.build_run_dir(
            self.root, policy_id="conventional-shortest-path", run_id="synthetic-conv")
        code, _out, err = self._main("--recorded", str(run_dir),
                                     "--output-dir", str(run_dir / "eval"))
        self.assertEqual(code, 2)
        self.assertIn("must not be inside the run directory", err)
        self.assertFalse((run_dir / "eval").exists())
        occupied = self.root / "occupied"
        occupied.mkdir()
        (occupied / "keep.txt").write_text("x", encoding="utf-8")
        code, _out, err = self._main("--output-dir", str(occupied))
        self.assertEqual(code, 2)
        self.assertIn("non-empty", err)

    def test_missing_run_directory_is_exit_2(self):
        code, _out, err = self._main("--recorded", str(self.root / "nope"),
                                     "--output-dir", str(self.root / "eval"))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("error:"))


# ---------------------------------------------------------------------------
# Isolation from the live system
# ---------------------------------------------------------------------------


class IsolationTest(unittest.TestCase):
    def test_live_code_does_not_import_the_research_model(self):
        for name in ("controller.py", "mininet_adapter.py", "runner.py", "reactive.py",
                     "reactive_execution.py", "routing.py"):
            source = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
            self.assertNotIn("adaptiveflow", source, name)

    def test_core_model_imports_only_pure_modules(self):
        import re
        allowed = {"mapleleaf.reactive", "mapleleaf.routing", "mapleleaf.topology",
                   "mapleleaf.workload"}
        for name in ("predictor.py", "network.py", "policies.py", "simulator.py", "scenarios.py"):
            source = (REPO / "adaptiveflow" / name).read_text(encoding="utf-8")
            imported = set(re.findall(r"^\s*(?:from|import)\s+(mapleleaf[\w.]*)", source, re.M))
            self.assertLessEqual(imported, allowed, name)
            for forbidden in ("import socket", "import subprocess", "import os_ken"):
                self.assertNotIn(forbidden, source, f"{name}: {forbidden}")

    def test_importing_the_core_model_needs_no_plotting_or_controller_runtime(self):
        # ``mapleleaf/__init__`` eagerly imports its submodules, so the pure
        # topology code brings the controller *module* along as plain Python.
        # What must stay out is everything with a runtime: OS-Ken, Mininet,
        # matplotlib and the visualization package.
        import subprocess
        code = ("import sys, adaptiveflow, adaptiveflow.scenarios; "
                "bad=[m for m in sys.modules if m.split('.')[0] in "
                "('os_ken','mininet','matplotlib','visualization')]; print(bad)")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)


if __name__ == "__main__":
    unittest.main()
