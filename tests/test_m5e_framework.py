"""M5E framework integration (worker A): live engine, trial entry point, findings 3 and 4.

Everything is offline.  The engine is driven by a fake forwarding plane and
synthetic counter snapshots; the trial script runs only the simulated mock
path; the runner uses the in-test fake backend.  Nothing here starts
Mininet, OVS, a controller or a host process.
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

from adaptiveflow import mock_experiment
from adaptiveflow.live_engine import (
    ARMS as ADAPTIVE_ARMS,
    AdaptiveFlowExecutionEngine,
    EngineFailedError,
    TelemetryError,
)
from adaptiveflow.mock_experiment import MockExperimentError, run_mock_experiment, verify_mock_run
from adaptiveflow.network import FluidNetwork
from adaptiveflow.study import ABLATIONS
from mapleleaf import decision_log, runner
from mapleleaf.emulation_contracts import (
    POLICY_ID_BASELINE, ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, RoutePlan,
)
from mapleleaf.topology import load_topology
from test_m5d_offline_framework import ReactiveFakeBackend
from test_runner import DIAMOND_PATH, FakeBackend, FakeClock, FakeSleeper, SAMPLE_COMMIT

REPO = DIAMOND_PATH.parents[1]
BALANCED_PATH = REPO / "protocol" / "m4c" / "diamond-balanced-v1.json"
SCRIPT = REPO / "scripts" / "run_m5e_trial.py"
FOUR_ARMS = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, *ADAPTIVE_ARMS)
DEFAULT = ("h1", "s1", "s2", "s4", "h2")
ALTERNATE = ("h1", "s1", "s3", "s4", "h2")
DT = 0.5
MB = 1_000_000


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- synthetic telemetry ---------------------------------------------------------


class FakeForwarding:
    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self._fail_on = fail_on

    def install_route(self, route) -> None:
        self.calls.append(("install", tuple(route)))
        if self._fail_on == "install":
            raise OSError("injected install failure")

    def remove_route(self, route) -> None:
        self.calls.append(("remove", tuple(route)))


class Counters:
    """Cumulative interface counters of the diamond plan, advanced by link rates.

    Each link's rate (bit/s) is credited to the counter the engine must read
    for it: rx of the source-facing port, tx of the destination-facing port,
    and tx of the forward-direction interface of a core link (the reverse
    interface carries a tenth of it, so the engine must take the maximum).
    """

    FORWARD = {"h1-s1": ("s1-eth1", "rx_bytes"), "h2-s4": ("s4-eth1", "tx_bytes"),
               "s1-s2": ("s1-eth2", "tx_bytes"), "s2-s4": ("s2-eth2", "tx_bytes"),
               "s1-s3": ("s1-eth3", "tx_bytes"), "s3-s4": ("s3-eth2", "tx_bytes")}
    REVERSE = {"s1-s2": "s2-eth1", "s2-s4": "s4-eth2", "s1-s3": "s3-eth1", "s3-s4": "s4-eth3"}

    def __init__(self, interfaces) -> None:
        self.values = {name: {"tx_bytes": 1000, "rx_bytes": 2000} for name in interfaces}

    def advance(self, rates_bps: dict[str, float], dt_s: float = DT) -> dict:
        for lid, rate in rates_bps.items():
            name, counter = self.FORWARD[lid]
            self.values[name][counter] += int(round(rate * dt_s / 8))
            if lid in self.REVERSE:
                self.values[self.REVERSE[lid]]["tx_bytes"] += int(round(rate * dt_s / 80))
        return self.snapshot()

    def snapshot(self) -> dict:
        return json.loads(json.dumps(self.values))


def _rates(route, offered: float, delivered: float | None = None) -> dict[str, float]:
    """Traffic of ``offered`` bit/s on ``route``; the default route's s2-s4 caps at 10 Mb/s."""
    delivered = offered if delivered is None else delivered
    rates = dict.fromkeys(Counters.FORWARD, 0.0)
    rates["h1-s1"] = offered
    rates["h2-s4"] = delivered
    if route == DEFAULT:
        rates.update({"s1-s2": offered, "s2-s4": delivered})
    else:
        rates.update({"s1-s3": offered, "s3-s4": delivered})
    return rates


class EngineFixture(unittest.TestCase):
    def setUp(self):
        self.topology = load_topology(DIAMOND_PATH)
        self.plan = runner._fallback_route_plan(self.topology)

    def engine(self, arm="adaptiveflow-r1", forwarding=None):
        forwarding = forwarding if forwarding is not None else FakeForwarding()
        engine = AdaptiveFlowExecutionEngine(self.topology, self.plan, arm, forwarding, dt_s=DT)
        return engine, forwarding, Counters(engine.required_interfaces)

    def overload_run(self, arm="adaptiveflow-r1", steps=12):
        """Warm-up, overload of the 10 Mb/s s2-s4 link, then traffic on the active route."""
        engine, forwarding, counters = self.engine(arm)
        self.assertIsNone(engine.observe(counters.snapshot(), 10.0))
        records = []
        for k in range(1, steps + 1):
            route = engine.current_route
            rates = _rates(route, 20 * MB, 10 * MB) if route == DEFAULT else _rates(route, 20 * MB)
            records.append(engine.observe(counters.advance(rates), 10.0 + k * DT,
                                          timestamp_s=1_700_000_000.0 + k * DT))
        return engine, forwarding, records


# -- engine ----------------------------------------------------------------------


class LiveEngineTest(EngineFixture):
    def test_warm_up_returns_none_and_touches_nothing(self):
        engine, forwarding, counters = self.engine()
        self.assertIsNone(engine.observe(counters.snapshot(), 1.0))
        self.assertEqual(forwarding.calls, [])
        self.assertEqual(engine.decision_records, ())
        self.assertEqual(engine.observations, ())
        self.assertEqual(engine.current_route, DEFAULT)

    def test_no_switch_under_light_load(self):
        engine, forwarding, counters = self.engine()
        engine.observe(counters.snapshot(), 0.0)
        for k in range(1, 21):
            record = engine.observe(counters.advance(_rates(DEFAULT, 2 * MB)), k * DT)
            decision_log.validate_decision_record(record)
            self.assertEqual(record["policy_id"], "adaptiveflow-r1")
            self.assertEqual(record["action"], "keep-route")
            self.assertEqual(record["route"], list(DEFAULT))
        self.assertEqual(forwarding.calls, [])
        self.assertEqual(engine.switch_count, 0)
        self.assertEqual(len(engine.decision_records), 20)

    def test_overload_switches_with_remove_then_install(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                engine, forwarding, records = self.overload_run(arm)
                switches = [r for r in records if r["action"] == "switch-route"]
                self.assertEqual(len(switches), 1)
                self.assertEqual(forwarding.calls, [("remove", DEFAULT), ("install", ALTERNATE)])
                switch = switches[0]
                self.assertEqual((switch["previous_route"], switch["route"]),
                                 (list(DEFAULT), list(ALTERNATE)))
                self.assertEqual(switch["trigger_link_id"], "s2-s4")
                self.assertAlmostEqual(switch["trigger_utilization"], 1.0, places=3)
                self.assertEqual(switch["reason"], "predicted overload on the active route")
                self.assertEqual(engine.current_route, ALTERNATE)
                for record in records:
                    decision_log.validate_decision_record(record)
                    self.assertEqual(record["policy_id"], arm)
                    self.assertEqual((record["high_threshold"], record["low_threshold"]),
                                     (0.8, 0.5))

    def test_adapter_maps_counters_to_the_simulator_observation(self):
        engine, _, counters = self.engine()
        engine.observe(counters.snapshot(), 4.0)
        engine.observe(counters.advance(_rates(DEFAULT, 20 * MB, 10 * MB)), 4.5)
        observation = engine.observations[0]
        self.assertEqual(observation.now_s, 4.5)
        self.assertEqual(observation.ingress_rate_bps, 20 * MB)   # rx of s1-eth1
        self.assertEqual(observation.egress_rate_bps, 10 * MB)    # tx of s4-eth1
        self.assertEqual(dict(observation.link_rates_bps), {
            "h1-s1": 20 * MB, "h2-s4": 10 * MB, "s1-s2": 20 * MB, "s2-s4": 10 * MB,
            "s1-s3": 0.0, "s3-s4": 0.0})
        self.assertEqual(set(observation.link_rates_bps),
                         set(FluidNetwork(self.topology).capacity_bps))

    def test_rates_use_the_measured_elapsed_time(self):
        engine, _, counters = self.engine()
        engine.observe(counters.snapshot(), 0.0)
        engine.observe(counters.advance(_rates(DEFAULT, 4 * MB), dt_s=1.0), 2.0)
        self.assertEqual(engine.observations[0].ingress_rate_bps, 2 * MB)

    def test_decisions_equal_the_registered_policy_on_the_same_observations(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                engine, _, records = self.overload_run(arm, steps=40)
                policy = ABLATIONS[arm](FluidNetwork(self.topology), self.topology)
                routes = []
                for observation in engine.observations:
                    routes.append(list(policy.decide(observation)))
                self.assertEqual([r["route"] for r in records], routes)
                self.assertEqual([r["reason"] for r in records],
                                 [entry["reason"] for entry in policy.trace])
                self.assertEqual(len(policy.decisions), engine.switch_count)

    def test_missing_interface_raises_and_keeps_state(self):
        engine, forwarding, counters = self.engine()
        engine.observe(counters.snapshot(), 0.0)
        partial = counters.advance(_rates(DEFAULT, 2 * MB))
        del partial["s2-eth2"]
        with self.assertRaisesRegex(TelemetryError, "s2-eth2.*idle"):
            engine.observe(partial, DT)
        missing_counter = counters.snapshot()
        del missing_counter["s1-eth1"]["rx_bytes"]
        with self.assertRaisesRegex(TelemetryError, "rx_bytes"):
            engine.observe(missing_counter, DT)
        self.assertEqual(engine.decision_records, ())
        # The state is unchanged: the complete snapshot is accepted next.
        self.assertEqual(engine.observe(counters.snapshot(), DT)["action"], "keep-route")
        self.assertEqual(engine.observations[0].ingress_rate_bps, 2 * MB)

    def test_missing_interface_on_warm_up_is_not_idle_either(self):
        engine, _, counters = self.engine()
        snapshot = counters.snapshot()
        del snapshot["s4-eth1"]
        with self.assertRaises(TelemetryError):
            engine.observe(snapshot, 0.0)
        self.assertIsNone(engine.observe(counters.snapshot(), 0.0))

    def test_counter_regression_and_bad_values_raise(self):
        engine, _, counters = self.engine()
        engine.observe(counters.advance(_rates(DEFAULT, 2 * MB)), 0.0)
        regressed = counters.snapshot()
        regressed["s3-eth2"]["tx_bytes"] -= 1
        with self.assertRaisesRegex(TelemetryError, "regression on interface 's3-eth2'"):
            engine.observe(regressed, DT)
        for bad in (-1, 1.5, True, None, "10"):
            snapshot = counters.snapshot()
            snapshot["s1-eth2"]["tx_bytes"] = bad
            with self.subTest(value=bad), self.assertRaises(TelemetryError):
                engine.observe(snapshot, DT)
        with self.assertRaises(TelemetryError):
            engine.observe([], DT)
        self.assertEqual(engine.decision_records, ())

    def test_time_must_increase(self):
        engine, _, counters = self.engine()
        engine.observe(counters.snapshot(), 5.0)
        for when in (5.0, 4.0, float("nan"), float("inf"), -1.0, "6"):
            with self.subTest(when=when), self.assertRaises(TelemetryError):
                engine.observe(counters.snapshot(), when)
        self.assertEqual(engine.decision_records, ())
        self.assertIsNotNone(engine.observe(counters.snapshot(), 5.5))

    def test_unregistered_arms_and_bad_wiring_are_rejected(self):
        for arm in ("adaptiveflow", "adaptiveflow-no-forecast", ROUTING_POLICY_REACTIVE,
                    ROUTING_POLICY_CONVENTIONAL, "unknown", None):
            with self.subTest(arm=arm), self.assertRaisesRegex(ValueError, "unregistered"):
                AdaptiveFlowExecutionEngine(self.topology, self.plan, arm, FakeForwarding())
        with self.assertRaisesRegex(ValueError, "install_route"):
            AdaptiveFlowExecutionEngine(self.topology, self.plan, "adaptiveflow-r1", object())
        other = RoutePlan.from_dict(dict(self.plan.to_dict(), topology_id="elsewhere"))
        with self.assertRaisesRegex(ValueError, "does not match"):
            AdaptiveFlowExecutionEngine(self.topology, other, "adaptiveflow-r1", FakeForwarding())
        no_ingress = RoutePlan.from_dict(dict(self.plan.to_dict(), port_bindings=[
            b.to_dict() for b in self.plan.port_bindings if b.interface_name != "s1-eth1"]))
        with self.assertRaisesRegex(ValueError, "h1-s1"):
            AdaptiveFlowExecutionEngine(self.topology, no_ingress, "adaptiveflow-r1",
                                        FakeForwarding())
        for dt in (0, -0.5, float("nan"), True):
            with self.subTest(dt=dt), self.assertRaises(ValueError):
                AdaptiveFlowExecutionEngine(self.topology, self.plan, "adaptiveflow-r1",
                                            FakeForwarding(), dt_s=dt)

    def test_forwarding_failure_stops_the_engine(self):
        engine, forwarding, counters = self.engine(forwarding=FakeForwarding(fail_on="install"))
        engine.observe(counters.snapshot(), 0.0)
        with self.assertRaisesRegex(OSError, "injected install failure"):
            for k in range(1, 20):
                engine.observe(counters.advance(_rates(DEFAULT, 20 * MB, 10 * MB)), k * DT)
        self.assertEqual(forwarding.calls, [("remove", DEFAULT), ("install", ALTERNATE)])
        with self.assertRaisesRegex(EngineFailedError, "injected install failure"):
            engine.observe(counters.snapshot(), 100.0)

    def test_engine_is_pure(self):
        with mock.patch("time.time", side_effect=AssertionError("clock read")), \
                mock.patch("time.monotonic", side_effect=AssertionError("clock read")), \
                mock.patch("builtins.open", side_effect=AssertionError("I/O")):
            _, _, records = self.overload_run()
        self.assertEqual(records[0]["timestamp_s"], 1_700_000_000.0 + DT)


# -- trial entry point ----------------------------------------------------------


def _load_script():
    spec = importlib.util.spec_from_file_location("run_m5e_trial", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TrialScriptTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5e-trial-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], cwd=REPO,
                              capture_output=True, text=True, check=False)

    def _main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = _load_script().main(list(args))
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()

    def test_offline_mock_succeeds_for_all_four_arms(self):
        expected = {ROUTING_POLICY_CONVENTIONAL: "no-switch", ROUTING_POLICY_REACTIVE: "route-switch",
                    "adaptiveflow-r1": "route-switch",
                    "adaptiveflow-r1-no-forecast": "route-switch"}
        for arm in FOUR_ARMS:
            with self.subTest(arm=arm):
                out = self.root / arm
                done = self._cli("--arm", arm, "--seed", "3001", "--mode", "offline-mock",
                                 "--output-dir", str(out))
                self.assertEqual(done.returncode, 0, done.stderr)
                report = json.loads(done.stdout)
                self.assertEqual((report["arm"], report["mode"], report["evidence_kind"],
                                  report["measured"]),
                                 (arm, "offline-mock", "simulated", False))
                self.assertEqual(report["execution"]["status"], "verified")
                self.assertEqual(report["verification"]["status"], "verified")
                self.assertEqual(report["verification"]["outcome"], expected[arm])
                self.assertEqual(report["manifest"]["policy_id"], arm)
                self.assertEqual(verify_mock_run(out)["status"], "verified")

    def test_zero_switch_arm_is_a_verified_no_switch(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                done = self._cli("--arm", arm, "--seed", "3001", "--mode", "offline-mock",
                                 "--topology", str(BALANCED_PATH),
                                 "--output-dir", str(self.root / arm))
                self.assertEqual(done.returncode, 0, done.stderr)
                report = json.loads(done.stdout)
                self.assertEqual((report["verification"]["status"],
                                  report["verification"]["outcome"]), ("verified", "no-switch"))
                self.assertEqual(report["execution"]["route_change_count"], 0)

    def test_without_output_dir_nothing_is_written_or_verified(self):
        code, out, _ = self._main("--arm", "adaptiveflow-r1", "--seed", "1",
                                  "--mode", "offline-mock")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertIsNone(report["verification"])
        self.assertIsNone(report["output_dir"])

    def test_failed_run_exits_1_and_verifies_as_failed(self):
        out = self.root / "failed"
        with mock.patch.object(mock_experiment, "simulate",
                               side_effect=RuntimeError("injected simulation failure")):
            code, stdout, _ = self._main("--arm", "adaptiveflow-r1-no-forecast", "--seed", "3001",
                                         "--mode", "offline-mock", "--output-dir", str(out))
        self.assertEqual(code, 1)
        report = json.loads(stdout)
        self.assertEqual(report["execution"]["status"], "failed")
        self.assertIn("injected simulation failure", report["execution"]["error"])
        self.assertIsNone(report["summary"])
        self.assertEqual(report["verification"]["status"], "failed")
        self.assertFalse((out / "summary.json").exists())

    def test_live_mode_is_refused_for_every_arm(self):
        for arm in FOUR_ARMS:
            with self.subTest(arm=arm):
                out = self.root / f"live-{arm}"
                done = self._cli("--arm", arm, "--seed", "1", "--mode", "live",
                                 "--output-dir", str(out))
                self.assertEqual(done.returncode, 2)
                self.assertEqual(done.stdout, "")
                self.assertFalse(out.exists())
                if arm in ADAPTIVE_ARMS:
                    self.assertIn("not wired into the controller", done.stderr)
                    self.assertIn("M6A", done.stderr)
                else:
                    self.assertIn("python3 -m mapleleaf.runner", done.stderr)

    def test_unknown_arm_or_mode_exits_2(self):
        for args in (("--arm", "adaptiveflow", "--mode", "offline-mock"),
                     ("--arm", "reactive", "--mode", "offline-mock"),
                     ("--arm", "adaptiveflow-r1", "--mode", "emulated"),
                     ("--arm", "adaptiveflow-r1",)):
            with self.subTest(args=args):
                done = self._cli(*args, "--seed", "1")
                self.assertEqual(done.returncode, 2)
                self.assertEqual(done.stdout, "")

    def test_existing_output_and_bad_topology_exit_2(self):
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

    def test_script_never_activates_a_backend(self):
        with mock.patch.object(runner, "_load_live_backend",
                               side_effect=AssertionError("backend activated")), \
                mock.patch.object(runner, "run_experiment",
                                  side_effect=AssertionError("runner used")), \
                mock.patch.object(subprocess, "Popen",
                                  side_effect=AssertionError("process started")):
            for arm in FOUR_ARMS:
                for mode in ("offline-mock", "live"):
                    with self.subTest(arm=arm, mode=mode):
                        code, _, _ = self._main("--arm", arm, "--seed", "2", "--mode", mode)
                        self.assertEqual(code, 0 if mode == "offline-mock" else 2)


# -- finding 3: verify_mock_run --------------------------------------------------


def _refingerprint(run: Path, name: str, data: bytes) -> None:
    (run / name).write_bytes(data)
    path = run / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == name:
            artifact.update(size_bytes=len(data), sha256=_sha(data))
    path.write_text(json.dumps(manifest), encoding="utf-8")


class VerifyMockRunFindingThreeTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5e-verify-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def _verified(self, name: str) -> Path:
        run = self.root / name
        run_mock_experiment("adaptiveflow-r1", seed=3001, output_dir=run)
        self.assertEqual(verify_mock_run(run)["status"], "verified")
        return run

    def _failed(self, name: str) -> Path:
        run = self.root / name
        with mock.patch.object(mock_experiment, "simulate",
                               side_effect=RuntimeError("injected simulation failure")):
            with self.assertRaises(MockExperimentError):
                run_mock_experiment("adaptiveflow-r1", seed=3001, output_dir=run)
        self.assertEqual(verify_mock_run(run)["status"], "failed")
        return run

    def test_stray_summary_on_a_failed_run_is_invalid(self):
        run = self._failed("stray-summary")
        verified = self._verified("donor")
        (run / "summary.json").write_bytes((verified / "summary.json").read_bytes())
        report = verify_mock_run(run)
        self.assertEqual(report["status"], "invalid")
        self.assertIn("summary.json", report["detail"])
        self.assertIn("does not list", report["detail"])

    def test_any_unlisted_file_or_directory_is_invalid(self):
        for name, make in (("notes.txt", lambda p: p.write_text("x")),
                           ("extra", lambda p: p.mkdir()),
                           (".hidden", lambda p: p.write_text("x"))):
            with self.subTest(name=name):
                run = self._verified(f"unlisted-{name.strip('.')}")
                make(run / name)
                report = verify_mock_run(run)
                self.assertEqual(report["status"], "invalid")
                self.assertIn(name, report["detail"])

    def test_decision_count_is_cross_checked_for_verified_runs(self):
        run = self._verified("verified-count")
        execution = json.loads((run / "execution.json").read_text())
        execution["decision_record_count"] += 1
        _refingerprint(run, "execution.json", json.dumps(execution).encode())
        report = verify_mock_run(run)
        self.assertEqual(report["status"], "invalid")
        self.assertIn("execution record counts", report["detail"])

    def test_decision_count_is_cross_checked_for_failed_runs(self):
        for count in (3, None, True, "0"):
            with self.subTest(count=count):
                run = self._failed(f"failed-count-{count}")
                execution = json.loads((run / "execution.json").read_text())
                self.assertEqual(execution["decision_record_count"], 0)
                execution["decision_record_count"] = count
                _refingerprint(run, "execution.json", json.dumps(execution).encode())
                report = verify_mock_run(run)
                self.assertEqual(report["status"], "invalid")
                self.assertIn("execution record counts", report["detail"])

    def test_failed_run_with_extra_decisions_is_invalid(self):
        run = self._failed("failed-extra-records")
        verified = self._verified("records-donor")
        line = (verified / "decision_log.jsonl").read_bytes().splitlines(keepends=True)[0]
        _refingerprint(run, "decision_log.jsonl", line)
        self.assertEqual(verify_mock_run(run)["status"], "invalid")


# -- finding 4: runner provenance -------------------------------------------------


class _RunnerFixture(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5e-runner-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)
        self.topology = load_topology(DIAMOND_PATH)

    def _run(self, name, policy, backend=None, clock=None, **kwargs):
        clock = clock or FakeClock()
        backend = backend or FakeBackend()
        result = runner.run_experiment(
            topology_path=str(DIAMOND_PATH), seed=42, experiment_id="m5d-mock",
            run_id=name, trial_index=1, output_dir=self.root / name, backend=backend,
            execution_mode="offline-dry-run", routing_policy=policy,
            git_commit=SAMPLE_COMMIT, git_dirty=False, clock=clock,
            sleeper=FakeSleeper(clock), **kwargs)
        return result, backend


class RunnerProvenanceTest(_RunnerFixture):
    def test_every_policy_rejects_a_plan_not_built_by_the_static_planner(self):
        for policy in (ROUTING_POLICY_REACTIVE, ROUTING_POLICY_CONVENTIONAL):
            for plan_policy in (ROUTING_POLICY_REACTIVE, "adaptiveflow-r1", "something-else"):
                if plan_policy == policy:
                    continue
                with self.subTest(policy=policy, plan_policy=plan_policy):
                    plan = runner._fallback_route_plan(self.topology).to_dict()
                    plan["policy_id"] = plan_policy
                    name = f"{policy}-{plan_policy}"
                    backend = FakeBackend()
                    with self.assertRaisesRegex(ValueError, "static shortest-path planner"):
                        self._run(name, policy, backend, route_plan=RoutePlan.from_dict(plan))
                    self.assertIsNone(backend.plan)
                    self.assertEqual(backend.stop_calls, 0)
                    self.assertFalse((self.root / name).exists())
        # A reactive plan is rejected even for the reactive policy.
        plan = runner._fallback_route_plan(self.topology).to_dict()
        plan["policy_id"] = ROUTING_POLICY_REACTIVE
        backend = FakeBackend()
        with self.assertRaisesRegex(ValueError, "does not match the configured"):
            self._run("reactive-self", ROUTING_POLICY_REACTIVE, backend,
                      route_plan=RoutePlan.from_dict(plan))
        self.assertIsNone(backend.plan)
        self.assertFalse((self.root / "reactive-self").exists())

    def test_static_plan_is_accepted_for_both_policies(self):
        plan = runner._fallback_route_plan(self.topology)
        self.assertEqual(plan.policy_id, POLICY_ID_BASELINE)
        for policy in (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE):
            with self.subTest(policy=policy):
                result, backend = self._run(f"ok-{policy}", policy, route_plan=plan)
                self.assertEqual(result["manifest"]["policy"]["policy_id"], policy)
                self.assertIsNotNone(backend.plan)

    def test_runner_never_names_adaptiveflow(self):
        source = (REPO / "mapleleaf" / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("adaptiveflow", source.lower())


# -- baselines unchanged versus d9df3e0 -------------------------------------------

#: sha256 of artifacts produced by the d9df3e0 tree (m5d-final-readiness) for
#: the same inputs; recomputed there before this milestone changed anything.
GOLDEN_MOCK = {
    (ROUTING_POLICY_CONVENTIONAL, "diamond-v1"): (
        "d48d76634f32c7fa10668679a4efe8e1f1744bb4718bb574b07e9afe4ad33aa7",
        "44c9304a798ea247a9183dcda3b19d9150ab414130ca237b071ef77ec0bcf601"),
    (ROUTING_POLICY_CONVENTIONAL, "diamond-balanced-v1"): (
        "d48d76634f32c7fa10668679a4efe8e1f1744bb4718bb574b07e9afe4ad33aa7",
        "44c9304a798ea247a9183dcda3b19d9150ab414130ca237b071ef77ec0bcf601"),
    (ROUTING_POLICY_REACTIVE, "diamond-v1"): (
        "f310418cbe4ca56f2722956ebd43c2fbd339774b0fcb018b86db4a09d8ed3029",
        "574a21e398ba468236e393ffe736a1576c201b265b334dc7c95c57bedbb271a8"),
    (ROUTING_POLICY_REACTIVE, "diamond-balanced-v1"): (
        "dd6b222bb19fd13030dbd06c305d89c9e4948b4a59f93cac02cb005f59370175",
        "844ce2df1d53f6e7d87db05aee404066b762651e6fb6b19ab4b5839eefd81f86"),
}
GOLDEN_RUNNER = {
    ROUTING_POLICY_CONVENTIONAL: {
        "route_plan.json": "44b610eb9fb357ae213cb8c6d6ea1e77e6eb7ac370bf70c773496eea2164bcb7",
        "workload.json": "62756a82096ed538ab947405633913f5e55ad2c68691ff11330593ac7cdc0208",
        "policy_execution": "8370c35977ec0b2820f126fb1110c53312429b7da6f1209a6435c7bb0705554e",
    },
    # M6A.1 contract decision 2: ReactiveFakeBackend must now write a decision
    # log covering the trial (120 records instead of 2) for the reactive run
    # to verify, so the decision log and policy_execution digests changed
    # (d9df3e0: decision log f2532ec0..., policy_execution 71abd96c...).  The
    # verdict (verified, one route change) and the plan/workload are unchanged.
    ROUTING_POLICY_REACTIVE: {
        "route_plan.json": "44b610eb9fb357ae213cb8c6d6ea1e77e6eb7ac370bf70c773496eea2164bcb7",
        "workload.json": "62756a82096ed538ab947405633913f5e55ad2c68691ff11330593ac7cdc0208",
        "raw/decision_log.jsonl":
            "bd59007f5aedda87fe1f06d135728e80189bce512bb532b7cc12d74123d85aa5",
        "policy_execution": "fd13d52848bb89c616b4d4e629725b7fff45c4000483571dee582c1f60f9edbf",
    },
}


class BaselineUnchangedTest(_RunnerFixture):
    def test_mock_baseline_routes_and_decisions_match_d9df3e0(self):
        topologies = {"diamond-v1": DIAMOND_PATH, "diamond-balanced-v1": BALANCED_PATH}
        for (arm, topology), (decisions, execution) in GOLDEN_MOCK.items():
            with self.subTest(arm=arm, topology=topology):
                run = self.root / f"mock-{arm}-{topology}"
                run_mock_experiment(arm, seed=3001, topology_path=topologies[topology],
                                    output_dir=run)
                self.assertEqual(_sha((run / "decision_log.jsonl").read_bytes()), decisions)
                self.assertEqual(_sha((run / "execution.json").read_bytes()), execution)
                self.assertEqual(verify_mock_run(run)["status"], "verified")

    def test_runner_baseline_artifacts_match_d9df3e0(self):
        for policy, golden in GOLDEN_RUNNER.items():
            with self.subTest(policy=policy):
                clock = FakeClock()
                backend = (ReactiveFakeBackend(clock) if policy == ROUTING_POLICY_REACTIVE
                           else FakeBackend())
                result, _ = self._run(f"golden-{policy}", policy, backend, clock)
                run = self.root / f"golden-{policy}"
                for name, digest in golden.items():
                    if name == "policy_execution":
                        data = json.dumps(result["policy_execution"], sort_keys=True).encode()
                    else:
                        data = (run / name).read_bytes()
                    self.assertEqual(_sha(data), digest, name)


if __name__ == "__main__":
    unittest.main()
