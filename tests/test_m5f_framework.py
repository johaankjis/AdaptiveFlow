"""M5F framework integration (worker A): AdaptiveFlow arms through the forwarding interface.

Everything is offline.  The simulator drives
:class:`adaptiveflow.live_engine.AdaptiveFlowExecutionEngine` with
deterministic counter telemetry and the recording fake forwarding plane of
:mod:`adaptiveflow.mock_experiment`; the trial script runs only that
simulated path.  Nothing here starts Mininet, OVS, a controller or a host
process, and nothing is written outside temporary directories.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from adaptiveflow import live_engine, mock_experiment
from adaptiveflow.live_engine import ARMS as ADAPTIVE_ARMS
from adaptiveflow.live_engine import TelemetryError
from adaptiveflow.mock_experiment import (
    EXECUTION_PATH_FORWARDING,
    FORWARDING_DOCUMENTS,
    MANIFEST_SCHEMA_FORWARDING,
    PLANNER,
    MockExperimentError,
    run_mock_experiment,
    verify_mock_run,
)
from mapleleaf import decision_log, runner
from mapleleaf.emulation_contracts import (
    POLICY_ID_BASELINE, ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, RoutePlan,
)
from mapleleaf.mininet_adapter import build_route_plan
from mapleleaf.topology import load_topology
from test_runner import DIAMOND_PATH

REPO = DIAMOND_PATH.parents[1]
BALANCED_PATH = REPO / "protocol" / "m4c" / "diamond-balanced-v1.json"
SCRIPT = REPO / "scripts" / "run_m5f_trial.py"
M5E_SCRIPT = REPO / "scripts" / "run_m5e_trial.py"
TOPOLOGIES = {"diamond-v1": DIAMOND_PATH, "diamond-balanced-v1": BALANCED_PATH}
BASELINES = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)
FOUR_ARMS = (*BASELINES, *ADAPTIVE_ARMS)
SEED = 3001
DEFAULT = ["h1", "s1", "s2", "s4", "h2"]
ALTERNATE = ["h1", "s1", "s3", "s4", "h2"]
#: Expected verified outcome of every arm and topology for seed 3001.
OUTCOMES = {
    (ROUTING_POLICY_CONVENTIONAL, "diamond-v1"): "no-switch",
    (ROUTING_POLICY_CONVENTIONAL, "diamond-balanced-v1"): "no-switch",
    (ROUTING_POLICY_REACTIVE, "diamond-v1"): "route-switch",
    (ROUTING_POLICY_REACTIVE, "diamond-balanced-v1"): "route-switch",
    ("adaptiveflow-r1", "diamond-v1"): "route-switch",
    ("adaptiveflow-r1", "diamond-balanced-v1"): "no-switch",
    ("adaptiveflow-r1-no-forecast", "diamond-v1"): "route-switch",
    ("adaptiveflow-r1-no-forecast", "diamond-balanced-v1"): "no-switch",
}

#: sha256 of every document the APPROVED BASE (04cdc12, m5e-live-integration)
#: writes for seed 3001 with ``scripts/run_m5e_trial.py --mode offline-mock``.
#: Recomputed from ``git archive 04cdc12`` in a temporary directory under
#: Python 3.11.2 and 3.14.10 (identical on both).
BASE_BASELINE_DOCUMENTS = {
    (ROUTING_POLICY_CONVENTIONAL, "diamond-v1"): {
        "configuration.json": "a78c85d476c7d3fc71b68f22ed597fbcacf72256641d59f28af4c9c78fb6017c",
        "decision_log.jsonl": "d48d76634f32c7fa10668679a4efe8e1f1744bb4718bb574b07e9afe4ad33aa7",
        "execution.json": "44c9304a798ea247a9183dcda3b19d9150ab414130ca237b071ef77ec0bcf601",
        "manifest.json": "b84279829fff4781d33b597d4d90d44c742594e8e3e3dc0a8d9b877c289f41e4",
        "summary.json": "f25caf7a8314b790a9920db7cb47780d17b246b044171d315972f672c30ff5c2",
    },
    (ROUTING_POLICY_CONVENTIONAL, "diamond-balanced-v1"): {
        "configuration.json": "b2a3d3f279a37291d1ae3bafe2bec5e01fa9e06da7e276a187fd82643afa9127",
        "decision_log.jsonl": "d48d76634f32c7fa10668679a4efe8e1f1744bb4718bb574b07e9afe4ad33aa7",
        "execution.json": "44c9304a798ea247a9183dcda3b19d9150ab414130ca237b071ef77ec0bcf601",
        "manifest.json": "f14f4fdad7b8eb29ede6f139b8ff3577e561576eeff35cc5b9cc4886a7361a9c",
        "summary.json": "ce568411a9fe653a8d33e7d15104537b6459cd59082f9ed7a2cce5f1c937cfdf",
    },
    (ROUTING_POLICY_REACTIVE, "diamond-v1"): {
        "configuration.json": "ba465b2718e85c65da4d44c80d06fbfdc09db46f63af05be9d2421e2e8d230eb",
        "decision_log.jsonl": "f310418cbe4ca56f2722956ebd43c2fbd339774b0fcb018b86db4a09d8ed3029",
        "execution.json": "574a21e398ba468236e393ffe736a1576c201b265b334dc7c95c57bedbb271a8",
        "manifest.json": "6866f4805cb7efbea4eac9ec94f71f7412e3bdd2cf46e47f0aef0af6da96112f",
        "summary.json": "5a4eadba453ed34d9f26e866dac0557f72f4ab902983bfc6042a0d1ac5ff66b8",
    },
    (ROUTING_POLICY_REACTIVE, "diamond-balanced-v1"): {
        "configuration.json": "8093c8734b9e20d3e9b09ce38f7b9879b5c3ba73424f69fda6c0d163a0cab5e8",
        "decision_log.jsonl": "dd6b222bb19fd13030dbd06c305d89c9e4948b4a59f93cac02cb005f59370175",
        "execution.json": "844ce2df1d53f6e7d87db05aee404066b762651e6fb6b19ab4b5839eefd81f86",
        "manifest.json": "ce0279ecf88388b308880948a00b093d986dad56e0057c785fb2fdda1d754626",
        "summary.json": "ecc80893d7e6487d8f2ba1c3fc6dffa83dbddf0d3040c46316d76acb40ff50c5",
    },
}
#: sha256 of the base's AdaptiveFlow ``decision_log.jsonl`` (direct policy
#: path, seed 3001).  The forwarding-engine path must reproduce these bytes.
BASE_ADAPTIVE_DECISION_LOGS = {
    ("adaptiveflow-r1", "diamond-v1"):
        "5f9098e4556cae250e72496e27250ad57adcc1a8d8bf76ae6dec306de980dffe",
    ("adaptiveflow-r1", "diamond-balanced-v1"):
        "a316975ae8e6e21b37c07baa84680080f057c95a28e6e3cc9c0ca365bf044d2e",
    ("adaptiveflow-r1-no-forecast", "diamond-v1"):
        "e8f8c7676b5371357ce9b97cf45122ff31e6391a2651a09cae1e23d05fd6d471",
    ("adaptiveflow-r1-no-forecast", "diamond-balanced-v1"):
        "468e87d782cff942f7e71269188328440b955f3a91777d271ce956b501e0a0a6",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _refingerprint(run: Path, name: str, data: bytes) -> None:
    (run / name).write_bytes(data)
    path = run / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == name:
            artifact.update(size_bytes=len(data), sha256=_sha(data))
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _load_script(path: Path = SCRIPT):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _TempFixture(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5f-framework-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def forwarding_run(self, arm="adaptiveflow-r1", topology="diamond-v1", name=None):
        run = self.root / (name or f"fwd-{arm}-{topology}")
        result = run_mock_experiment(arm, seed=SEED, topology_path=TOPOLOGIES[topology],
                                     output_dir=run, execution_path=EXECUTION_PATH_FORWARDING)
        return run, result

    def failed_forwarding_run(self, name, fail_on="install", arm="adaptiveflow-r1"):
        """A diamond-v1 run whose fake forwarding plane raises on the first ``fail_on``."""
        original = mock_experiment._OfflineForwarding

        class Failing(original):
            def install_route(self, route):
                if fail_on == "install":
                    self._fail("install-route", tuple(route), "injected install failure")
                super().install_route(route)

            def remove_route(self, route):
                if fail_on == "remove":
                    self._fail("remove-route", tuple(route), "injected remove failure")
                super().remove_route(route)

        run = self.root / name
        with mock.patch.object(mock_experiment, "_OfflineForwarding", Failing):
            with self.assertRaises(MockExperimentError) as caught:
                run_mock_experiment(arm, seed=SEED, topology_path=DIAMOND_PATH, output_dir=run,
                                    execution_path=EXECUTION_PATH_FORWARDING)
        return run, caught.exception


# -- the forwarding-engine path ---------------------------------------------------


class ForwardingEnginePathTest(_TempFixture):
    def test_both_arms_on_both_topologies_verify_with_the_expected_outcome(self):
        for arm in ADAPTIVE_ARMS:
            for topology in TOPOLOGIES:
                with self.subTest(arm=arm, topology=topology):
                    run, result = self.forwarding_run(arm, topology)
                    report = verify_mock_run(run)
                    self.assertEqual((report["status"], report["outcome"]),
                                     ("verified", OUTCOMES[arm, topology]), report["detail"])
                    self.assertEqual(sorted(p.name for p in run.iterdir()),
                                     sorted((*FORWARDING_DOCUMENTS, "manifest.json")))
                    self.assertEqual(result["manifest"]["schema"], MANIFEST_SCHEMA_FORWARDING)
                    self.assertEqual(result["execution"]["status"], "verified")

    def test_policy_identity_agrees_across_every_document(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                run, result = self.forwarding_run(arm)
                configuration = result["configuration"]
                provenance = configuration["plan_provenance"]
                self.assertEqual(provenance["executing_policy_id"], arm)
                self.assertEqual(provenance["planner"], PLANNER)
                # The plan is the static baseline plan; the arm executes over it.
                self.assertEqual(provenance["route_plan_policy_id"], POLICY_ID_BASELINE)
                self.assertEqual(result["route_plan"]["policy_id"], POLICY_ID_BASELINE)
                for document in (configuration, result["execution"], result["summary"],
                                 result["manifest"], *result["decision_log"],
                                 *result["forwarding_log"]):
                    self.assertEqual((document["policy_id"], document["registered_arm"]),
                                     (arm, arm))
                self.assertEqual(result["summary"]["metrics"]["policy"], arm)
                self.assertTrue(result["engine_decision_log"])
                for record in result["engine_decision_log"]:
                    decision_log.validate_decision_record(record)
                    self.assertEqual(record["policy_id"], arm)
                for document in (configuration, result["summary"], result["manifest"]):
                    self.assertEqual(document["execution_path"], EXECUTION_PATH_FORWARDING)
                    self.assertEqual(document["evidence_kind"], "simulated")
                self.assertFalse(result["summary"]["measured"])
                self.assertFalse(configuration["runner_policy_supported"])

    def test_route_plan_is_the_live_planner_plan(self):
        for topology, path in TOPOLOGIES.items():
            with self.subTest(topology=topology):
                run, result = self.forwarding_run(topology=topology)
                plan_bytes = (run / "route_plan.json").read_bytes()
                expected = build_route_plan(load_topology(path)).to_dict()
                self.assertEqual(json.loads(plan_bytes), expected)
                self.assertEqual(result["configuration"]["plan_provenance"]["route_plan_sha256"],
                                 _sha(plan_bytes))
                self.assertEqual(RoutePlan.from_dict(json.loads(plan_bytes)).routes["h1->h2"],
                                 tuple(result["execution"]["initial_route"]))

    def test_forwarding_calls_are_remove_then_install_per_switch(self):
        run, result = self.forwarding_run("adaptiveflow-r1", "diamond-v1")
        switches = [r for r in result["decision_log"] if r["action"] == "switch-route"]
        self.assertEqual(len(switches), 1)
        when = switches[0]["time_s"]
        self.assertEqual([(c["operation"], c["route"], c["time_s"], c["status"])
                          for c in result["forwarding_log"]],
                         [("remove-route", DEFAULT, when, "ok"),
                          ("install-route", ALTERNATE, when, "ok")])
        self.assertEqual(result["execution"]["installed_route"], ALTERNATE)
        self.assertEqual(result["execution"]["final_route"], ALTERNATE)
        self.assertEqual(result["summary"]["forwarding_call_count"], 2)

    def test_zero_switch_runs_make_no_forwarding_call(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                run, result = self.forwarding_run(arm, "diamond-balanced-v1")
                self.assertEqual(result["execution"]["outcome"], "no-switch")
                self.assertEqual(result["execution"]["route_change_count"], 0)
                self.assertEqual(result["forwarding_log"], [])
                self.assertEqual((run / "forwarding_log.jsonl").read_bytes(), b"")
                self.assertEqual(result["execution"]["installed_route"], DEFAULT)
                self.assertTrue(all(r["action"] == "keep-route"
                                    for r in result["engine_decision_log"]))

    def test_engine_decisions_equal_the_direct_policy_path(self):
        """The engine, reading reconstructed counters, makes the policy path's decisions."""
        for arm in ADAPTIVE_ARMS:
            for topology, path in TOPOLOGIES.items():
                with self.subTest(arm=arm, topology=topology):
                    run, forwarded = self.forwarding_run(arm, topology)
                    direct = run_mock_experiment(arm, seed=SEED, topology_path=path)
                    self.assertEqual(forwarded["decision_log"], direct["decision_log"])
                    self.assertEqual(forwarded["summary"]["metrics"],
                                     direct["summary"]["metrics"])
                    self.assertEqual(_sha((run / "decision_log.jsonl").read_bytes()),
                                     BASE_ADAPTIVE_DECISION_LOGS[arm, topology])
                    engine = forwarded["engine_decision_log"]
                    self.assertEqual([(r["action"], r["route"], r["monotonic_s"]) for r in engine],
                                     [("keep-route" if d["action"] == "hold" else d["action"],
                                       d["route"], d["time_s"])
                                      for d in direct["decision_log"]])

    def test_forwarding_runs_are_deterministic(self):
        first, _ = self.forwarding_run(name="first")
        second, _ = self.forwarding_run(name="second")
        for name in (*FORWARDING_DOCUMENTS, "manifest.json"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes(), name)

    def test_forwarding_path_does_not_read_a_clock_or_start_anything(self):
        with mock.patch("time.time", side_effect=AssertionError("clock read")), \
                mock.patch("time.monotonic", side_effect=AssertionError("clock read")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("process")), \
                mock.patch.object(runner, "_load_live_backend",
                                  side_effect=AssertionError("backend")):
            result = run_mock_experiment("adaptiveflow-r1", seed=SEED,
                                         execution_path=EXECUTION_PATH_FORWARDING)
        self.assertEqual(result["execution"]["status"], "verified")
        self.assertIsNone(result["output_dir"])

    def test_forwarding_path_rejects_baselines_and_unknown_paths(self):
        for arm in BASELINES:
            with self.subTest(arm=arm), self.assertRaisesRegex(ValueError, "AdaptiveFlow arms"):
                run_mock_experiment(arm, seed=1, execution_path=EXECUTION_PATH_FORWARDING,
                                    output_dir=self.root / arm)
            self.assertFalse((self.root / arm).exists())
        for path in ("engine", "", None, "live"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "execution_path"):
                run_mock_experiment("adaptiveflow-r1", seed=1, execution_path=path)

    def test_telemetry_mirrors_the_engine_counter_convention(self):
        topology = load_topology(DIAMOND_PATH)
        plan = build_route_plan(topology)
        telemetry = mock_experiment._CounterTelemetry(topology, plan, "h1")
        rates = {"h1-s1": 16.0e6, "s1-s2": 16.0e6, "s2-s4": 8.0e6, "h2-s4": 8.0e6,
                 "s1-s3": 0.0, "s3-s4": 0.0}
        snapshot = telemetry.advance(rates, 0.5)
        self.assertEqual(snapshot["s1-eth1"], {"rx_bytes": 1_000_000, "tx_bytes": 0})
        self.assertEqual(snapshot["s1-eth2"]["tx_bytes"], 1_000_000)   # near side of s1-s2
        self.assertEqual(snapshot["s2-eth1"], {"rx_bytes": 1_000_000, "tx_bytes": 0})
        self.assertEqual(snapshot["s2-eth2"]["tx_bytes"], 500_000)
        self.assertEqual(snapshot["s4-eth1"], {"rx_bytes": 0, "tx_bytes": 500_000})
        with self.assertRaises(TelemetryError):
            telemetry.advance(rates, 0.0)
        with self.assertRaises(TelemetryError):
            telemetry.advance({"h1-s1": float("nan")}, 0.5)


# -- failures and attempted verification ------------------------------------------


class ForwardingFailureTest(_TempFixture):
    def test_forwarding_failure_writes_a_failed_run_that_verifies_as_failed(self):
        for fail_on in ("install", "remove"):
            with self.subTest(fail_on=fail_on):
                run, error = self.failed_forwarding_run(f"failed-{fail_on}", fail_on)
                result = error.result
                self.assertIn(f"injected {fail_on} failure", result["execution"]["error"])
                self.assertEqual(result["execution"]["status"], "failed")
                self.assertIsNone(result["summary"])
                self.assertFalse((run / "summary.json").exists())
                calls = result["forwarding_log"]
                self.assertEqual(calls[-1]["status"], "failed")
                self.assertEqual(calls[-1]["operation"], f"{fail_on}-route")
                self.assertEqual(result["execution"]["forwarding_call_count"], len(calls))
                # The engine raised before recording the switch it could not apply.
                self.assertTrue(all(r["action"] == "keep-route"
                                    for r in result["engine_decision_log"]))
                report = verify_mock_run(run)
                self.assertEqual(report["status"], "failed", report["detail"])
                self.assertIn(f"injected {fail_on} failure", report["detail"])
                self.assertEqual(report["policy_id"], "adaptiveflow-r1")

    def test_telemetry_failure_is_a_failed_run(self):
        original = mock_experiment._CounterTelemetry.snapshot
        calls = {"n": 0}

        def dropping(self):
            snapshot = original(self)
            calls["n"] += 1
            if calls["n"] == 5:
                del snapshot["s2-eth2"]
            return snapshot

        run = self.root / "telemetry-failure"
        with mock.patch.object(mock_experiment._CounterTelemetry, "snapshot", dropping):
            with self.assertRaises(MockExperimentError) as caught:
                run_mock_experiment("adaptiveflow-r1-no-forecast", seed=SEED, output_dir=run,
                                    execution_path=EXECUTION_PATH_FORWARDING)
        self.assertIn("TelemetryError", caught.exception.result["execution"]["error"])
        self.assertEqual(caught.exception.result["execution"]["engine_decision_record_count"], 3)
        self.assertEqual(verify_mock_run(run)["status"], "failed")

    def test_failed_run_rewritten_as_verified_is_invalid(self):
        run, _ = self.failed_forwarding_run("forged")
        execution = json.loads((run / "execution.json").read_text())
        execution.update(status="verified", outcome="no-switch", error=None)
        _refingerprint(run, "execution.json", json.dumps(execution).encode())
        report = verify_mock_run(run)
        self.assertEqual(report["status"], "invalid")
        self.assertIn("status disagree", report["detail"])
        manifest = json.loads((run / "manifest.json").read_text())
        manifest["execution_status"] = "verified"
        (run / "manifest.json").write_text(json.dumps(manifest))
        self.assertEqual(verify_mock_run(run)["status"], "invalid")

    def test_failed_run_counts_are_cross_checked(self):
        for field in ("engine_decision_record_count", "forwarding_call_count"):
            with self.subTest(field=field):
                run, _ = self.failed_forwarding_run(f"count-{field}")
                execution = json.loads((run / "execution.json").read_text())
                execution[field] += 1
                _refingerprint(run, "execution.json", json.dumps(execution).encode())
                report = verify_mock_run(run)
                self.assertEqual(report["status"], "invalid")
                self.assertIn(field, report["detail"])


class ForwardingTamperTest(_TempFixture):
    def assertInvalid(self, run: Path, fragment: str) -> None:
        report = verify_mock_run(run)
        self.assertEqual(report["status"], "invalid", report)
        self.assertIn(fragment, report["detail"])

    def test_engine_record_naming_another_policy(self):
        run, _ = self.forwarding_run()
        records = _jsonl(run / "engine_decision_log.jsonl")
        records[0]["policy_id"] = "adaptiveflow-r1-no-forecast"
        _refingerprint(run, "engine_decision_log.jsonl",
                       "".join(json.dumps(r) + "\n" for r in records).encode())
        self.assertInvalid(run, "another policy")

    def test_engine_record_route_disagreeing_with_the_decision_log(self):
        run, _ = self.forwarding_run()
        records = _jsonl(run / "engine_decision_log.jsonl")
        records[0]["route"] = ALTERNATE
        _refingerprint(run, "engine_decision_log.jsonl",
                       "".join(json.dumps(r) + "\n" for r in records).encode())
        self.assertInvalid(run, "disagree with the decision log")

    def test_forwarding_log_missing_a_call(self):
        run, _ = self.forwarding_run()
        calls = (run / "forwarding_log.jsonl").read_bytes().splitlines(keepends=True)
        _refingerprint(run, "forwarding_log.jsonl", calls[0])
        self.assertInvalid(run, "forwarding_call_count")
        execution = json.loads((run / "execution.json").read_text())
        execution["forwarding_call_count"] = 1
        _refingerprint(run, "execution.json", json.dumps(execution).encode())
        self.assertInvalid(run, "does not match the route changes")

    def test_forwarding_log_with_swapped_order(self):
        run, _ = self.forwarding_run()
        calls = _jsonl(run / "forwarding_log.jsonl")
        calls[0]["operation"], calls[1]["operation"] = "install-route", "remove-route"
        _refingerprint(run, "forwarding_log.jsonl",
                       "".join(json.dumps(c) + "\n" for c in calls).encode())
        self.assertInvalid(run, "does not match the route changes")

    def test_route_plan_provenance(self):
        run, _ = self.forwarding_run()
        plan = json.loads((run / "route_plan.json").read_text())
        plan["policy_id"] = "adaptiveflow-r1"
        _refingerprint(run, "route_plan.json", json.dumps(plan).encode())
        self.assertInvalid(run, "provenance")

    def test_configuration_execution_path_and_planner(self):
        for key, value, fragment in (("execution_path", "policy", "execution path"),
                                     ("telemetry", "live", "telemetry")):
            with self.subTest(key=key):
                run, _ = self.forwarding_run(name=f"config-{key}")
                configuration = json.loads((run / "configuration.json").read_text())
                configuration[key] = value
                _refingerprint(run, "configuration.json", json.dumps(configuration).encode())
                self.assertInvalid(run, fragment)

    def test_missing_forwarding_document_and_v1_disguise(self):
        run, _ = self.forwarding_run(name="missing")
        (run / "route_plan.json").unlink()
        self.assertEqual(verify_mock_run(run)["status"], "missing")
        run, _ = self.forwarding_run(name="v1-disguise")
        manifest = json.loads((run / "manifest.json").read_text())
        manifest.update(schema=mock_experiment.MANIFEST_SCHEMA, schema_version=1)
        (run / "manifest.json").write_text(json.dumps(manifest))
        self.assertInvalid(run, "unexpected manifest artifact")


# -- the M5F trial entry point ----------------------------------------------------


class TrialScriptTest(_TempFixture):
    def _cli(self, *args: str, script: Path = SCRIPT) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(script), *args], cwd=REPO,
                              capture_output=True, text=True, check=False)

    def _main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = _load_script().main(list(args))
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()

    def test_all_eight_arm_and_topology_combinations(self):
        for (arm, topology), outcome in OUTCOMES.items():
            with self.subTest(arm=arm, topology=topology):
                out = self.root / f"{arm}-{topology}"
                done = self._cli("--arm", arm, "--seed", str(SEED), "--mode", "offline-mock",
                                 "--topology", str(TOPOLOGIES[topology]),
                                 "--output-dir", str(out))
                self.assertEqual(done.returncode, 0, done.stderr)
                report = json.loads(done.stdout)
                path = "forwarding-engine" if arm in ADAPTIVE_ARMS else "policy"
                self.assertEqual((report["kind"], report["arm"], report["execution_path"],
                                  report["evidence_kind"], report["measured"]),
                                 ("m5f-trial", arm, path, "simulated", False))
                self.assertEqual((report["verification"]["status"],
                                  report["verification"]["outcome"]), ("verified", outcome))
                self.assertEqual(report["manifest"]["policy_id"], arm)
                if arm in ADAPTIVE_ARMS:
                    self.assertEqual(report["plan_provenance"]["executing_policy_id"], arm)
                else:
                    self.assertIsNone(report["plan_provenance"])

    def test_baseline_documents_are_byte_identical_to_the_approved_base(self):
        for (arm, topology), digests in BASE_BASELINE_DOCUMENTS.items():
            with self.subTest(arm=arm, topology=topology):
                for script in (SCRIPT, M5E_SCRIPT):
                    out = self.root / f"{script.stem}-{arm}-{topology}"
                    done = self._cli("--arm", arm, "--seed", str(SEED), "--mode",
                                     "offline-mock", "--topology", str(TOPOLOGIES[topology]),
                                     "--output-dir", str(out), script=script)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual({p.name: _sha(p.read_bytes()) for p in out.iterdir()},
                                     digests, script.name)

    def test_failed_adaptive_run_exits_1_and_verifies_as_failed(self):
        original = mock_experiment._OfflineForwarding

        class Failing(original):
            def install_route(self, route):
                self._fail("install-route", tuple(route), "injected install failure")

        out = self.root / "failed"
        with mock.patch.object(mock_experiment, "_OfflineForwarding", Failing):
            code, stdout, _ = self._main("--arm", "adaptiveflow-r1", "--seed", str(SEED),
                                         "--mode", "offline-mock", "--output-dir", str(out))
        self.assertEqual(code, 1)
        report = json.loads(stdout)
        self.assertEqual(report["execution"]["status"], "failed")
        self.assertIsNone(report["summary"])
        self.assertEqual(report["verification"]["status"], "failed")
        self.assertEqual(report["execution_path"], "forwarding-engine")

    def test_verification_that_disagrees_with_the_run_exits_1(self):
        out = self.root / "unverifiable"
        module = _load_script()
        out_buffer = io.StringIO()
        with mock.patch.object(module, "verify_mock_run", return_value={"status": "invalid"}), \
                redirect_stdout(out_buffer), redirect_stderr(io.StringIO()):
            code = module.main(["--arm", "adaptiveflow-r1-no-forecast", "--seed", "1",
                                "--mode", "offline-mock", "--output-dir", str(out)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out_buffer.getvalue())["verification"]["status"], "invalid")

    def test_live_mode_is_refused_before_anything_is_created(self):
        missing_topology = self.root / "does-not-exist.json"
        for arm in FOUR_ARMS:
            for topology in (*TOPOLOGIES.values(), missing_topology):
                with self.subTest(arm=arm, topology=topology.name):
                    out = self.root / f"live-{arm}-{topology.stem}"
                    done = self._cli("--arm", arm, "--seed", "1", "--mode", "live",
                                     "--topology", str(topology), "--output-dir", str(out))
                    self.assertEqual(done.returncode, 2)
                    self.assertEqual(done.stdout, "")
                    self.assertFalse(out.exists())
                    self.assertIn("--mode live is refused", done.stderr)
                    self.assertIn("nothing was created", done.stderr)
                    if arm in ADAPTIVE_ARMS:
                        self.assertIn("operator work", done.stderr)
                    else:
                        self.assertIn("python3 -m mapleleaf.runner", done.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_live_refusal_touches_no_engine_backend_output_or_file(self):
        module = _load_script()
        guards = [
            mock.patch.object(module, "run_mock_experiment",
                              side_effect=AssertionError("mock run started")),
            mock.patch.object(module, "verify_mock_run", side_effect=AssertionError("verify")),
            mock.patch.object(live_engine.AdaptiveFlowExecutionEngine, "__init__",
                              side_effect=AssertionError("engine created")),
            mock.patch.object(runner, "_load_live_backend", side_effect=AssertionError("backend")),
            mock.patch.object(runner, "run_experiment", side_effect=AssertionError("runner")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("process")),
            mock.patch.object(Path, "mkdir", side_effect=AssertionError("directory created")),
            mock.patch("builtins.open", side_effect=AssertionError("file opened")),
            mock.patch.object(mock_experiment, "load_topology",
                              side_effect=AssertionError("topology read")),
        ]
        for guard in guards:
            guard.start()
            self.addCleanup(guard.stop)
        for arm in FOUR_ARMS:
            with self.subTest(arm=arm):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = module.main(["--arm", arm, "--seed", "1", "--mode", "live",
                                        "--output-dir", str(self.root / arm)])
                self.assertEqual((code, out.getvalue()), (2, ""))
                self.assertIn("refused", err.getvalue())

    def test_unknown_arm_mode_existing_output_and_bad_topology_exit_2(self):
        for args in (("--arm", "adaptiveflow", "--mode", "offline-mock"),
                     ("--arm", "reactive", "--mode", "offline-mock"),
                     ("--arm", "adaptiveflow-r1", "--mode", "emulated"),
                     ("--arm", "adaptiveflow-r1")):
            with self.subTest(args=args):
                done = self._cli(*args, "--seed", "1")
                self.assertEqual((done.returncode, done.stdout), (2, ""))
        existing = self.root / "existing"
        existing.mkdir()
        code, out, err = self._main("--arm", "adaptiveflow-r1", "--seed", "1",
                                    "--mode", "offline-mock", "--output-dir", str(existing))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("already exists", err)
        self.assertEqual(list(existing.iterdir()), [])
        code, out, _ = self._main("--arm", "adaptiveflow-r1", "--seed", "1", "--mode",
                                  "offline-mock", "--topology", str(self.root / "none.json"))
        self.assertEqual((code, out), (2, ""))


class IsolationTest(unittest.TestCase):
    def test_live_mapleleaf_modules_still_never_name_adaptiveflow(self):
        for name in ("runner.py", "controller.py", "mininet_adapter.py",
                     "reactive_execution.py"):
            with self.subTest(module=name):
                source = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
                self.assertNotIn("adaptiveflow", source.lower())


if __name__ == "__main__":
    unittest.main()
