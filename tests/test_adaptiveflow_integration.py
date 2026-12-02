"""Tests for adaptiveflow.integration (M5A offline integration entry points).

All inputs are SYNTHETIC: hand-made observations and generated run
directories (tests/comparative_fixtures.py) in temporary directories.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path

import comparative_fixtures as fixtures
from adaptiveflow import integration
from adaptiveflow.network import FluidNetwork
from adaptiveflow.policies import AdaptiveFlowParams, AdaptiveFlowPolicy, Observation
from adaptiveflow.predictor import HoltPredictor, LastValuePredictor
from adaptiveflow.queueing import QueueingNetwork
from adaptiveflow.simulator import simulate
from adaptiveflow.study import ABLATIONS
from mapleleaf.topology import load_topology, parse_topology

REPO = Path(__file__).resolve().parents[1]
TOPOLOGY = load_topology(REPO / "scenarios" / "diamond-v1.json")
NETWORK = FluidNetwork(TOPOLOGY)
LINKS = sorted(NETWORK.capacity_bps)
MBIT = 1e6
IDS = ("adaptiveflow-r1", "adaptiveflow-r1-no-forecast")


def _observation(now_s, demand_bps, *, egress_bps=None, **overrides):
    """Telemetry for the default route carrying ``demand_bps`` (bottleneck capped)."""
    rates = {lid: 0.0 for lid in LINKS}
    delivered = min(demand_bps, NETWORK.capacity_bps[fixtures.BOTTLENECK_LINK_ID])
    for lid in NETWORK.route_links(NETWORK.default_route):
        rates[lid] = delivered
    rates[NETWORK.ingress_link] = demand_bps
    rates.update(overrides)
    return Observation(now_s=now_s, link_rates_bps=rates, ingress_rate_bps=demand_bps,
                       egress_rate_bps=delivered if egress_bps is None else egress_bps)


def _overload_trace(steps=20):
    """Light load, then a sustained overload of the 10 Mbit/s default route."""
    return [_observation(0.5 * (k + 1), (2 if k < 4 else 30) * MBIT) for k in range(steps)]


def _digest(root: Path) -> dict[str, tuple[str, int]]:
    return {
        str(path.relative_to(root)): (hashlib.sha256(path.read_bytes()).hexdigest(),
                                      path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def _rewrite_ingress(run_dir: Path, keep) -> None:
    """Keep only the ingress-link counter samples whose elapsed time passes ``keep``."""
    path = run_dir / "raw" / "link_counters.jsonl"
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["link_id"] == NETWORK.ingress_link and not keep(record["elapsed_s"]):
            continue
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rewrite_summary(run_dir: Path, **changes) -> None:
    path = run_dir / "summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary.update(changes)
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")


class BuildPolicyTest(unittest.TestCase):
    def test_registered_factories_with_r1_params(self):
        for policy_id, predictor in zip(IDS, (HoltPredictor, LastValuePredictor)):
            policy = integration.build_policy(policy_id, TOPOLOGY)
            self.assertIsInstance(policy, AdaptiveFlowPolicy)
            self.assertIsInstance(policy.predictor, predictor)
            self.assertEqual(policy.params, AdaptiveFlowParams(fresh_loss_evidence=True))
            self.assertEqual(policy.current_route, NETWORK.default_route)
            self.assertIsInstance(policy._network, FluidNetwork)
            reference = ABLATIONS[policy_id](NETWORK, TOPOLOGY)
            self.assertEqual(policy.params, reference.params)

    def test_fresh_instances(self):
        first = integration.build_policy("adaptiveflow-r1", TOPOLOGY)
        second = integration.build_policy("adaptiveflow-r1", TOPOLOGY)
        self.assertIsNot(first, second)
        self.assertIsNot(first.predictor, second.predictor)
        self.assertIsNot(first.decisions, second.decisions)

    def test_rejects_other_ids(self):
        for bad in ("adaptiveflow", "adaptiveflow-no-forecast", "conventional", "reactive",
                    "ADAPTIVEFLOW-R1", "", None, True, 1):
            with self.subTest(policy_id=bad), self.assertRaises(ValueError):
                integration.build_policy(bad, TOPOLOGY)

    def test_rejects_non_topology(self):
        with self.assertRaises(ValueError):
            integration.build_policy("adaptiveflow-r1", {"topology_id": "diamond-v1"})


class ReplayObservationsTest(unittest.TestCase):
    def test_result_shape_and_actual_policy_decisions(self):
        trace = _overload_trace()
        for policy_id in IDS:
            with self.subTest(policy_id=policy_id):
                result = integration.replay_observations(policy_id, TOPOLOGY, trace)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["replay_kind"], "observations")
                self.assertEqual(result["initial_route"], list(NETWORK.default_route))
                self.assertGreaterEqual(result["route_changes"], 1)
                self.assertIs(type(result["route_changes"]), int)
                self.assertEqual(result["route_changes"], len(result["decisions"]))
                for decision in result["decisions"]:
                    self.assertEqual(set(decision), {"time_s", "route", "previous_route"})
                    self.assertIsInstance(decision["route"], list)
                    self.assertIsInstance(decision["previous_route"], list)
                self.assertEqual(result["final_route"], result["decisions"][-1]["route"])
                # Same decisions as driving the registered policy directly.
                reference = ABLATIONS[policy_id](FluidNetwork(TOPOLOGY), TOPOLOGY)
                for observation in trace:
                    reference.decide(observation)
                self.assertEqual(
                    [(d["time_s"], tuple(d["route"]), tuple(d["previous_route"]))
                     for d in result["decisions"]],
                    [(d["time_s"], d["route"], d["previous_route"])
                     for d in reference.decisions])
                self.assertEqual(json.loads(json.dumps(result)), result)
                self.assertNotIn("measured_reordering", json.dumps(result))

    def test_light_load_keeps_default(self):
        trace = [_observation(0.5 * (k + 1), 1 * MBIT) for k in range(10)]
        result = integration.replay_observations("adaptiveflow-r1", TOPOLOGY, trace)
        self.assertEqual(result["route_changes"], 0)
        self.assertEqual(result["decisions"], [])
        self.assertEqual(result["final_route"], result["initial_route"])

    def test_generator_input_and_fresh_state_and_determinism(self):
        trace = _overload_trace()
        first = integration.replay_observations("adaptiveflow-r1", TOPOLOGY, iter(trace))
        second = integration.replay_observations(
            "adaptiveflow-r1", TOPOLOGY, (observation for observation in trace))
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))

    def test_accepts_integer_numbers(self):
        rates = {lid: 0 for lid in LINKS}
        result = integration.replay_observations(
            "adaptiveflow-r1", TOPOLOGY,
            [Observation(now_s=1, link_rates_bps=rates, ingress_rate_bps=0, egress_rate_bps=0)])
        self.assertEqual(result["route_changes"], 0)

    def test_invalid_inputs(self):
        good = _observation(0.5, 1 * MBIT)
        rates = dict(good.link_rates_bps)
        missing = {lid: v for lid, v in rates.items() if lid != LINKS[0]}
        cases = {
            "empty": [],
            "empty generator": (o for o in ()),
            "not iterable": 5,
            "not an observation": [{"now_s": 0.5}],
            "zero time": [dataclasses.replace(good, now_s=0.0)],
            "negative time": [dataclasses.replace(good, now_s=-1.0)],
            "nan time": [dataclasses.replace(good, now_s=math.nan)],
            "inf time": [dataclasses.replace(good, now_s=math.inf)],
            "bool time": [dataclasses.replace(good, now_s=True)],
            "string time": [dataclasses.replace(good, now_s="1")],
            "repeated time": [good, good],
            "decreasing time": [dataclasses.replace(good, now_s=1.0), good],
            "missing link": [dataclasses.replace(good, link_rates_bps=missing)],
            "unknown link": [dataclasses.replace(good, link_rates_bps={**rates, "s9-s8": 0.0})],
            "not a mapping": [dataclasses.replace(good, link_rates_bps=list(rates))],
            "negative rate": [dataclasses.replace(good, link_rates_bps={**rates, LINKS[0]: -1.0})],
            "nan rate": [dataclasses.replace(good, link_rates_bps={**rates, LINKS[0]: math.nan})],
            "bool rate": [dataclasses.replace(good, link_rates_bps={**rates, LINKS[0]: False})],
            "none rate": [dataclasses.replace(good, link_rates_bps={**rates, LINKS[0]: None})],
            "huge int rate": [dataclasses.replace(good, link_rates_bps={**rates, LINKS[0]: 10 ** 400})],
            "negative ingress": [dataclasses.replace(good, ingress_rate_bps=-1.0)],
            "inf ingress": [dataclasses.replace(good, ingress_rate_bps=math.inf)],
            "bool ingress": [dataclasses.replace(good, ingress_rate_bps=True)],
            "none egress": [dataclasses.replace(good, egress_rate_bps=None)],
            "nan egress": [dataclasses.replace(good, egress_rate_bps=math.nan)],
            "negative egress": [dataclasses.replace(good, egress_rate_bps=-0.5)],
        }
        for label, observations in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                integration.replay_observations("adaptiveflow-r1", TOPOLOGY, observations)

    def test_error_messages_have_context(self):
        good = _observation(0.5, 1 * MBIT)
        rates = {lid: v for lid, v in good.link_rates_bps.items() if lid != "s2-s4"}
        with self.assertRaisesRegex(ValueError, r"observation 1 .*missing.*s2-s4"):
            integration.replay_observations(
                "adaptiveflow-r1", TOPOLOGY,
                [good, dataclasses.replace(good, now_s=1.0, link_rates_bps=rates)])
        with self.assertRaisesRegex(ValueError, "egress_rate_bps"):
            integration.replay_observations(
                "adaptiveflow-r1", TOPOLOGY, [dataclasses.replace(good, egress_rate_bps=None)])

    def test_rejects_bad_id_and_topology(self):
        with self.assertRaises(ValueError):
            integration.replay_observations("adaptiveflow", TOPOLOGY, _overload_trace())
        with self.assertRaises(ValueError):
            integration.replay_observations("adaptiveflow-r1", None, _overload_trace())


class EvaluateArtifactTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, run_id="run-a", **kwargs):
        kwargs.setdefault("policy_id", fixtures.POLICY_CONVENTIONAL)
        return fixtures.build_run_dir(self.root, run_id=run_id, **kwargs)

    def test_result_shape(self):
        run_dir = self._run(git_commit="abc123")
        for policy_id in IDS:
            with self.subTest(policy_id=policy_id):
                result = integration.evaluate_artifact(policy_id, TOPOLOGY, run_dir)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["replay_kind"], "recorded-demand")
                self.assertEqual(result["model"], "queue")
                self.assertEqual(result["dt_s"], 0.5)
                self.assertEqual(result["switch_outage_s"], 0.0)
                source = result["source"]
                self.assertEqual(source["run_id"], "run-a")
                self.assertEqual(source["policy_id"], fixtures.POLICY_CONVENTIONAL)
                self.assertEqual(source["execution_mode"], "offline-dry-run")
                self.assertEqual(source["git_commit"], "abc123")
                self.assertEqual(result["metrics"]["policy"], policy_id)
                self.assertIn("reorder_exposed_pct", result["metrics"])
                self.assertIn("loss_pct_congested", result["metrics"])
                self.assertEqual(set(result["ingress_coverage"]), {"uncongested", "congested"})
                for entry in result["ingress_coverage"].values():
                    self.assertEqual(entry["observed_s"], entry["expected_s"])
                    self.assertEqual(entry["zero_filled_s"], 0.0)
                self.assertEqual(result["route_changes"], len(result["decisions"]))
                self.assertEqual(result["metrics"]["route_changes"], result["route_changes"])
                self.assertGreaterEqual(result["route_changes"], 1)
                for decision in result["decisions"]:
                    self.assertEqual(set(decision), {"time_s", "route", "previous_route"})
                    self.assertIsInstance(decision["route"], list)
                text = json.dumps(result, allow_nan=False)
                self.assertEqual(json.loads(text), result)
                self.assertNotIn("measured_reordering", text)
                self.assertNotIn(str(self.root), text)
                self.assertNotIn("timestamp", text)

    def test_matches_direct_queue_simulation_of_recorded_ingress(self):
        from adaptiveflow.recorded import load_recorded_trace
        run_dir = self._run()
        result = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        trace = load_recorded_trace(run_dir, FluidNetwork(TOPOLOGY), dt_s=0.5)
        network = QueueingNetwork(TOPOLOGY)
        policy = ABLATIONS["adaptiveflow-r1"](network, TOPOLOGY)
        expected = simulate(network, policy, trace.demand_bps, dt_s=0.5, switch_outage_s=0.0)
        self.assertEqual([d["time_s"] for d in result["decisions"]],
                         [c["time_s"] for c in expected.changes])
        self.assertEqual(result["final_route"], list(policy.current_route))

    def test_source_policy_and_live_status_do_not_leak(self):
        reactive = self._run("run-r", policy_id=fixtures.POLICY_REACTIVE,
                             route_change_times=(45.0, 50.0, 55.0))
        live = self._run("run-live", execution_mode="live-mininet")
        r = integration.evaluate_artifact("adaptiveflow-r1-no-forecast", TOPOLOGY, reactive)
        self.assertEqual(r["source"]["policy_id"], fixtures.POLICY_REACTIVE)
        self.assertEqual(r["source"]["recorded_route_changes"], 3)
        self.assertEqual(r["policy_id"], "adaptiveflow-r1-no-forecast")
        self.assertEqual(r["metrics"]["policy"], "adaptiveflow-r1-no-forecast")
        result = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, live)
        self.assertEqual(result["source"]["execution_mode"], "live-mininet")
        self.assertEqual(result["execution_mode"], "offline-replay")
        self.assertEqual(result["evidence_kind"], "simulated")

    def test_recorded_egress_is_not_used(self):
        # Change everything except the ingress counters: the result must not move.
        run_dir = self._run()
        baseline = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        _rewrite_ingress(run_dir, lambda elapsed: True)  # no-op rewrite
        path = run_dir / "raw" / "link_counters.jsonl"
        lines = []
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record["link_id"] != NETWORK.ingress_link:
                record["tx_bytes"] = record["rx_bytes"] = 0
            lines.append(json.dumps(record, sort_keys=True))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir),
                         baseline)

    def test_deterministic_and_read_only(self):
        run_dir = self._run(git_commit="deadbeef")
        before = _digest(self.root)
        first = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        second = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, str(run_dir))
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        self.assertEqual(_digest(self.root), before)

    def test_manifest_optional(self):
        run_dir = self._run()
        self.assertFalse((run_dir / "manifest.json").exists())
        result = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        self.assertIsNone(result["source"]["git_commit"])
        self.assertFalse((run_dir / "manifest.json").exists())

    def test_partial_coverage_is_reported(self):
        run_dir = self._run()
        _rewrite_ingress(run_dir, lambda elapsed: elapsed >= 15.0)
        result = integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        uncongested = result["ingress_coverage"]["uncongested"]
        self.assertEqual(uncongested["expected_s"], 20.0)
        self.assertAlmostEqual(uncongested["observed_s"], 15.0)
        self.assertAlmostEqual(uncongested["zero_filled_s"], 5.0)
        self.assertEqual(result["ingress_coverage"]["congested"]["zero_filled_s"], 0.0)

    def test_phase_without_coverage_is_rejected(self):
        for label, keep in (("uncongested", lambda e: e >= 31.0),
                            ("congested", lambda e: e <= 39.0)):
            with self.subTest(phase=label):
                run_dir = self._run(f"run-{label}")
                _rewrite_ingress(run_dir, keep)
                with self.assertRaisesRegex(ValueError, label):
                    integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)

    def test_missing_or_invalid_inputs(self):
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, self.root / "absent")
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, None)
        run_dir = self._run("no-summary")
        (run_dir / "summary.json").unlink()
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        run_dir = self._run("bad-summary")
        (run_dir / "summary.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        run_dir = self._run("no-counters")
        (run_dir / "raw" / "link_counters.jsonl").unlink()
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        run_dir = self._run("no-ingress")
        _rewrite_ingress(run_dir, lambda elapsed: False)
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        run_dir = self._run("no-workload")
        (run_dir / "workload.json").unlink()
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("conventional", TOPOLOGY, self._run("bad-id"))

    def test_source_mismatches_are_rejected(self):
        cases = {
            "mode": dict(execution_mode="live-emulated"),
            "topology": dict(topology_id="other-v1"),
            "route": dict(expected_route=list(fixtures.ALTERNATE_ROUTE)),
            "bottleneck": dict(bottleneck_link_id="s1-s2"),
            "capacity": dict(bottleneck_capacity_bps=20_000_000),
        }
        for label, changes in cases.items():
            with self.subTest(label):
                run_dir = self._run(f"run-{label}")
                _rewrite_summary(run_dir, **changes)
                with self.assertRaises(ValueError):
                    integration.evaluate_artifact("adaptiveflow-r1", TOPOLOGY, run_dir)

    def test_topology_mismatch_from_caller(self):
        data = json.loads((REPO / "scenarios" / "diamond-v1.json").read_text(encoding="utf-8"))
        data["links"][3]["capacity_bps"] = 20_000_000
        changed = parse_topology(data)
        with self.assertRaises(ValueError):
            integration.evaluate_artifact("adaptiveflow-r1", changed, self._run())


if __name__ == "__main__":
    unittest.main()
