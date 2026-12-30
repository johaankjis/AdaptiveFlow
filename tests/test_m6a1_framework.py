"""M6A.1 phase 2a: the shared policy loop, the external engine, the runner's
dynamic-arm verification and the trial entry point.

Everything here is offline.  No Mininet, Open vSwitch, controller, ``tc``,
``ip``, ``iperf3`` or ``ping`` is started: the runner uses the offline mock
backend (which runs the REAL engines through ``mapleleaf.policy_loop``) or
test subclasses of it; the live controller is driven through the in-process
``os_ken`` stub of ``test_controller``; the live backend's root commands and
controller start go through injected runners and a fake ``Popen``.

Contract acceptance criteria covered: 1 (four arms on both diamonds), 2
(policy identity), 3 (reactive behaviour preserved), 4 (zero-switch and
uncorroborated/missing decisions), 5 (failed execution never verifies) and 9
(live code paths through injection).
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import mapleleaf.mininet_adapter as adapter
from adaptiveflow import live_binding
from adaptiveflow.live_binding import ENGINE_SPEC
from adaptiveflow.live_engine import ARMS as ADAPTIVE_ARMS, AdaptiveFlowExecutionEngine
from mapleleaf import controller as controller_module, decision_log, metrics, policy_loop, runner
from mapleleaf.controller import (
    ControllerEventLog,
    ControllerPlanError,
    EVENT_POLICY_CONFIG_ERROR,
    EVENT_POLICY_LOOP_ERROR,
    EVENT_REACTIVE_LOOP_ERROR,
    MISSING_TELEMETRY_PREFIX,
    build_link_deltas,
    make_sysfs_snapshot_reader,
    read_policy_configuration,
    read_routing_config,
    run_policy_poll,
    topology_from_plan,
)
from mapleleaf.emulation_contracts import (
    CONTROLLER_POLL_LOG_FILENAME,
    ENV_CONTROLLER_POLLS,
    ENV_DECISION_LOG,
    ENV_POLICY_ENGINE,
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    RootCommandRunner,
    TeardownReport,
)
from mapleleaf.manifest import read_manifest, validate_manifest
from mapleleaf.measurement_collection import parse_qdisc_json_snapshots
from mapleleaf.mininet_adapter import (
    CONTROLLER_PLAN_FILENAME,
    MininetBackend,
    build_controller_env,
    build_controller_plan_document,
    build_route_plan,
    check_root_command,
)
from mapleleaf.policy_loop import (
    POLL_SCHEMA,
    PolicyEngineError,
    PolicyLoop,
    PolicyLoopError,
    ReactiveLoopAdapter,
    load_policy_engine,
    read_poll_log,
    resolve_policy_configuration,
    snapshot_interfaces,
    verify_dynamic_execution,
)
from mapleleaf.reactive_execution import (
    LinkCounterDelta,
    ReactiveExecutionEngine,
    write_decision_log,
)
from mapleleaf.topology import load_topology
from test_controller import _build_osken_stub, _Datapath, _load_controller_copy

REPO = Path(__file__).resolve().parents[1]
TOPOLOGIES = {
    "diamond-v1": REPO / "scenarios" / "diamond-v1.json",
    "diamond-balanced-v1": REPO / "protocol" / "m4c" / "diamond-balanced-v1.json",
}
FOUR_ARMS = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, *ADAPTIVE_ARMS)
DYNAMIC_ARMS = (ROUTING_POLICY_REACTIVE, *ADAPTIVE_ARMS)
COMMIT = "a" * 40
#: Trial-script seed for offline runs: review finding 6 gates the default
#: purpose ``non-pilot-validation`` to seeds outside 3001-3040.
VALIDATION_SEED = "9001"
SCRIPT = REPO / "scripts" / "run_m6a_trial.py"
OLD_ROUTE = ("h1", "s1", "s2", "s4", "h2")
NEW_ROUTE = ("h1", "s1", "s3", "s4", "h2")
#: Offered rates low enough that no dynamic arm ever switches.
QUIET = {"uncongested_rate_bps": 1_000_000, "congested_rate_bps": 2_000_000}


def _load_script():
    spec = importlib.util.spec_from_file_location("run_m6a_trial", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


trial_script = _load_script()


def engine_spec_for(arm):
    return ENGINE_SPEC if arm in ADAPTIVE_ARMS else None


def _plan(topology="diamond-v1"):
    return build_route_plan(load_topology(TOPOLOGIES[topology]))


class Clock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(0.0, seconds)


class RecordingForwarding:
    def __init__(self):
        self.calls = []

    def install_route(self, route):
        self.calls.append(("install", tuple(route)))

    def remove_route(self, route):
        self.calls.append(("remove", tuple(route)))


# -- test engine factories (loaded through "test_m6a1_framework:<name>") ------


class _ForeignIdEngine:
    policy_id = "someone-else"
    current_route = OLD_ROUTE
    required_interfaces = ()

    def observe(self, snapshot, monotonic_s, timestamp_s=None):  # pragma: no cover
        return None


def foreign_policy_factory(plan, policy_id, forwarding, *, dt_s):
    return _ForeignIdEngine()


class _ForeignRecordEngine:
    """Claims the configured id, but its records name another policy."""

    def __init__(self, inner):
        self._inner = inner
        self.policy_id = inner.policy_id
        self.required_interfaces = inner.required_interfaces

    @property
    def current_route(self):
        return self._inner.current_route

    def observe(self, snapshot, monotonic_s, timestamp_s=None):
        record = self._inner.observe(snapshot, monotonic_s, timestamp_s=timestamp_s)
        if record is not None:
            record = dict(record, policy_id="adaptiveflow-r1-no-forecast")
        return record


def foreign_record_factory(plan, policy_id, forwarding, *, dt_s):
    return _ForeignRecordEngine(live_binding.build_engine(plan, policy_id, forwarding, dt_s=dt_s))


class _FailingEngine(_ForeignRecordEngine):
    """The real engine, raising on its 30th poll (an engine failure)."""

    def __init__(self, inner):
        super().__init__(inner)
        self.polls = 0

    def observe(self, snapshot, monotonic_s, timestamp_s=None):
        self.polls += 1
        if self.polls == 30:
            raise RuntimeError("injected engine failure")
        return self._inner.observe(snapshot, monotonic_s, timestamp_s=timestamp_s)


def failing_engine_factory(plan, policy_id, forwarding, *, dt_s):
    return _FailingEngine(live_binding.build_engine(plan, policy_id, forwarding, dt_s=dt_s))


def refusing_factory(plan, policy_id, forwarding, *, dt_s):
    raise ValueError("this factory refuses every policy")


# -- backends ------------------------------------------------------------------


class _TamperingBackend(runner.OfflineMockBackend):
    """Offline mock whose stop() damages the evidence the way a defect would."""

    def __init__(self, tamper, **kwargs):
        super().__init__(**kwargs)
        self._tamper = tamper
        self.paths = {}

    def start(self, plan, *, controller_events_path, **kwargs):
        self.paths = {"events": Path(controller_events_path),
                      "decisions": kwargs.get("decision_log_path")}
        super().start(plan, controller_events_path=controller_events_path, **kwargs)

    def stop(self):
        report = super().stop()
        return self._tamper(self, report) or report


def _delete_decision_log(backend, report):
    Path(backend.paths["decisions"]).unlink()


def _rename_policy_in_records(backend, report):
    path = Path(backend.paths["decisions"])
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps(dict(r, policy_id="someone-else"),
                                       sort_keys=True) + "\n" for r in lines))


def _drop_route_removals(backend, report):
    path = backend.paths["events"]
    kept = [line for line in path.read_text().splitlines()
            if not ('"flow_mod_remove"' in line and '"route"' in line)]
    path.write_text("\n".join(kept) + "\n")


def _unclean_teardown(backend, report):
    return TeardownReport(clean=False, leftover_bridges=("s1",), leftover_interfaces=())


class _ForwardingFailureBackend(runner.OfflineMockBackend):
    def _on_route_change(self, route, install):
        if install:
            raise RuntimeError("injected forwarding failure")


def _drop_interface_at(poll_index):
    def fault(snapshot, index):
        if index >= poll_index:
            snapshot = dict(snapshot)
            snapshot.pop(sorted(snapshot)[0])
        return snapshot
    return fault


def run_trial(root, name, arm, *, topology="diamond-v1", backend=None, engine=None,
              clock=None, **backend_kwargs):
    clock = clock or Clock()
    backend = backend or runner.OfflineMockBackend(monotonic_clock=clock, **backend_kwargs)
    result = runner.run_experiment(
        topology_path=str(TOPOLOGIES[topology]), seed=3001, experiment_id="m6a1-test",
        run_id=name, trial_index=1, output_dir=str(Path(root) / name), backend=backend,
        execution_mode="offline-dry-run", routing_policy=arm,
        policy_engine=engine if engine is not None else engine_spec_for(arm),
        git_commit=COMMIT, git_dirty=False, clock=clock, sleeper=clock.sleep)
    return result, backend


class _TempDir(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)


# ---------------------------------------------------------------------------
# Criteria 1 and 2: four arms, both diamonds, one identity
# ---------------------------------------------------------------------------


class FourArmTrialTest(_TempDir):
    def test_every_arm_on_both_diamonds_runs_and_verifies_through_the_cli(self):
        for topology, path in TOPOLOGIES.items():
            for arm in FOUR_ARMS:
                with self.subTest(topology=topology, arm=arm):
                    out = self.root / topology / arm
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        code = trial_script.main([
                            "--arm", arm, "--seed", VALIDATION_SEED, "--topology", str(path),
                            "--output-dir", str(out), "--mode", "offline",
                            "--git-commit", COMMIT])
                    report = json.loads(stdout.getvalue())
                    self.assertEqual(code, 0, report)
                    self.assertTrue(report["execution_verified"])
                    self.assertEqual(report["execution_mode"], "offline-dry-run")
                    self.assertEqual(report["evidence_kind"], "synthetic")
                    self.assertFalse(report["measured"])
                    self.assertEqual(report["policy_engine"], engine_spec_for(arm))
                    summary = metrics.read_summary(out / "summary.json")
                    self.assertEqual(summary["execution_mode"], "offline-dry-run")
                    validate_manifest(read_manifest(out / "manifest.json"))
                    if arm == ROUTING_POLICY_CONVENTIONAL:
                        self.assertIsNone(report["policy_verification"])
                        self.assertFalse((out / "raw" / CONTROLLER_POLL_LOG_FILENAME).exists())
                    else:
                        verification = report["policy_verification"]
                        self.assertEqual(verification["reasons"], [])
                        self.assertEqual(verification["decision_record_count"], 120)
                        self.assertEqual(verification["poll_count"], 121)

    def test_congestion_makes_the_engines_switch_on_diamond_v1(self):
        for arm in DYNAMIC_ARMS:
            with self.subTest(arm=arm):
                result, _ = run_trial(self.root, arm, arm)
                self.assertTrue(result["policy_execution"]["execution_verified"])
                self.assertGreater(result["policy_execution"]["route_change_count"], 0)
                verification = result["policy_verification"]
                self.assertGreater(verification["in_trial_switch_count"], 0)
                self.assertGreater(verification["route_flow_mod_count"], 0)

    def test_policy_identity_is_one_value_everywhere(self):
        for arm in FOUR_ARMS:
            with self.subTest(arm=arm):
                result, backend = run_trial(self.root, arm, arm)
                run = self.root / arm
                values = {
                    "runner": arm,
                    "controller_env": backend.controller_env[ENV_ROUTING_POLICY],
                    "summary": result["summary"]["policy_id"],
                    "policy_execution": result["policy_execution"]["configured_policy"],
                    "manifest": read_manifest(run / "manifest.json")["policy"]["policy_id"],
                }
                if arm != ROUTING_POLICY_CONVENTIONAL:
                    records = decision_log.read_decision_log(run / "raw" / "decision_log.jsonl")
                    polls = read_poll_log(run / "raw" / CONTROLLER_POLL_LOG_FILENAME)
                    values["decision_records"] = {r["policy_id"] for r in records}.pop()
                    values["poll_log"] = {p["policy_id"] for p in polls}.pop()
                    self.assertEqual(len({r["policy_id"] for r in records}), 1)
                    self.assertEqual(len({p["policy_id"] for p in polls}), 1)
                    values["verification"] = result["policy_verification"]["policy_id"]
                    values["verification.controller"] = (
                        result["policy_verification"]["controller_policy_id"])
                    self.assertEqual(backend.controller_env[ENV_POLICY_ENGINE] if
                                     arm in ADAPTIVE_ARMS else None,
                                     engine_spec_for(arm) if arm in ADAPTIVE_ARMS else None)
                self.assertEqual(set(values.values()), {arm}, values)

    def test_controller_env_disagreement_leaves_the_trial_unverified(self):
        class Liar(runner.OfflineMockBackend):
            def start(self, *args, **kwargs):
                super().start(*args, **kwargs)
                self.controller_env = dict(self.controller_env,
                                           **{ENV_ROUTING_POLICY: "adaptiveflow-r1-no-forecast"})
        for arm in (ROUTING_POLICY_CONVENTIONAL, "adaptiveflow-r1"):
            with self.subTest(arm=arm):
                clock = Clock()
                result, _ = run_trial(self.root, f"liar-{arm}", arm, clock=clock,
                                      backend=Liar(monotonic_clock=clock))
                self.assertFalse(result["policy_execution"]["execution_verified"])

    def test_offline_runs_are_deterministic_with_fixed_clocks(self):
        digests = []
        for index in range(2):
            clock = Clock()
            backend = runner.OfflineMockBackend(monotonic_clock=clock,
                                                wall_clock=lambda: 1_800_000_000.0)
            run_trial(self.root, f"det-{index}", "adaptiveflow-r1", clock=clock, backend=backend)
            raw = self.root / f"det-{index}" / "raw"
            digests.append([hashlib.sha256((raw / name).read_bytes()).hexdigest()
                            for name in ("decision_log.jsonl", CONTROLLER_POLL_LOG_FILENAME)])
        self.assertEqual(digests[0], digests[1])

    def test_runner_cli_accepts_an_external_engine(self):
        from test_runner import _FakeTimeModule

        clock = Clock()
        parser = runner.build_arg_parser()
        policy = next(a for a in parser._actions if a.dest == "policy")
        self.assertEqual(tuple(policy.choices), ("conventional", "reactive"))
        with mock.patch.object(runner, "time", _FakeTimeModule(clock)):
            out = self.root / "cli"
            with contextlib.redirect_stdout(io.StringIO()):
                code = runner.main([
                    "--mode", "offline", "--topology", str(TOPOLOGIES["diamond-v1"]),
                    "--seed", "3001", "--output-dir", str(out), "--git-commit", COMMIT,
                    "--policy-id", "adaptiveflow-r1", "--policy-engine", ENGINE_SPEC])
        self.assertEqual(code, 0)
        self.assertEqual(metrics.read_summary(out / "summary.json")["policy_id"],
                         "adaptiveflow-r1")
        for argv in (["--policy-id", "adaptiveflow-r1"],
                     ["--policy-engine", ENGINE_SPEC],
                     ["--policy", "reactive", "--policy-id", "x", "--policy-engine", ENGINE_SPEC]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                runner.main(["--mode", "offline", "--topology",
                             str(TOPOLOGIES["diamond-v1"]), "--seed", "1",
                             "--output-dir", str(self.root / "never"), *argv])
        self.assertFalse((self.root / "never").exists())

    def test_runner_rejects_engine_specs_where_they_do_not_belong(self):
        cases = (
            (ROUTING_POLICY_CONVENTIONAL, ENGINE_SPEC, "built in"),
            (ROUTING_POLICY_REACTIVE, ENGINE_SPEC, "built in"),
            ("adaptiveflow-r1", None, "unknown routing policy"),
            ("adaptiveflow-r1", "not a spec", "package.module:factory"),
            ("Bad Id", ENGINE_SPEC, "invalid routing policy id"),
        )
        for arm, engine, message in cases:
            with self.subTest(arm=arm, engine=engine):
                with self.assertRaisesRegex(ValueError, message):
                    runner.run_experiment(
                        topology_path=str(TOPOLOGIES["diamond-v1"]), seed=1,
                        experiment_id="x", run_id="x", trial_index=1,
                        output_dir=str(self.root / "never"), backend=None,
                        routing_policy=arm, policy_engine=engine)
                self.assertFalse((self.root / "never").exists())


# ---------------------------------------------------------------------------
# Criterion 3: reactive records through the policy loop equal the base path
# ---------------------------------------------------------------------------


def _counter_sequence(plan, polls=24):
    """Cumulative counters: idle, then 100% on the default path, then idle."""
    hot = {frozenset(p) for p in zip(OLD_ROUTE[1:-1], OLD_ROUTE[2:-1])}
    alt = {frozenset(p) for p in zip(NEW_ROUTE[1:-1], NEW_ROUTE[2:-1])}
    totals = {b.interface_name: [0, 0] for b in plan.port_bindings}
    sequence = []
    for k in range(polls):
        for b in plan.port_bindings:
            pair = frozenset(b.link_endpoints)
            if 4 <= k < 12 and pair in hot:
                totals[b.interface_name][0] += b.capacity_bps // 16  # 100% of 0.5 s
            elif 12 <= k < 18 and pair in alt:
                totals[b.interface_name][0] += b.capacity_bps // 20  # 80%
            totals[b.interface_name][1] += 1000 * k
        sequence.append({name: {"tx_bytes": tx, "rx_bytes": rx}
                         for name, (tx, rx) in totals.items()})
    return sequence


def _base_controller_records(plan, sequence, clocks, path):
    """The M3.1 controller loop body (ad9f490), verbatim in its semantics."""
    switch_bindings = [b for b in plan.port_bindings if b.peer_kind == "switch"]
    capacities = {f"{min(*b.link_endpoints)}-{max(*b.link_endpoints)}": b.capacity_bps
                  for b in switch_bindings}
    engine = ReactiveExecutionEngine(topology_from_plan(plan), RecordingForwarding())
    previous = {}
    for snapshot, (mono, wall) in zip(sequence, clocks):
        current = {b.interface_name: snapshot[b.interface_name]["tx_bytes"]
                   for b in switch_bindings}
        if previous:
            link_deltas = build_link_deltas(switch_bindings, previous, current)
            records = engine.observe(
                [LinkCounterDelta(link_id=link, tx_bytes_delta=delta, interval_s=0.5)
                 for link, delta in link_deltas.items()],
                capacities, mono, timestamp_s=wall)
            if records and path:
                write_decision_log(path, records)
        previous = current
    return engine


class ReactiveEquivalenceTest(_TempDir):
    def test_policy_loop_records_are_byte_identical_to_the_base_controller_path(self):
        for topology in TOPOLOGIES:
            with self.subTest(topology=topology):
                plan = _plan(topology)
                sequence = _counter_sequence(plan)
                clocks = [(50.0 + 0.5 * k + 0.001 * (k % 3), 1.8e9 + 0.5 * k)
                          for k in range(len(sequence))]
                base_path = self.root / f"{topology}-base.jsonl"
                base_engine = _base_controller_records(plan, sequence, clocks, base_path)

                forwarding = RecordingForwarding()
                adapter_ = ReactiveLoopAdapter(
                    ReactiveExecutionEngine(topology_from_plan(plan), forwarding), plan)
                feed = iter(sequence)
                ticks = iter(clocks)
                current = {}

                def mono():
                    current["tick"] = next(ticks)
                    return current["tick"][0]

                loop = PolicyLoop(
                    adapter_, policy_id=ROUTING_POLICY_REACTIVE,
                    read_snapshot=lambda: next(feed),
                    interfaces=snapshot_interfaces(plan),
                    monotonic_clock=mono, wall_clock=lambda: current["tick"][1],
                    decision_log_path=self.root / f"{topology}-loop.jsonl",
                    poll_log_path=self.root / f"{topology}-polls.jsonl")
                for _ in sequence:
                    loop.step()
                self.assertEqual((self.root / f"{topology}-loop.jsonl").read_bytes(),
                                 base_path.read_bytes())
                self.assertGreater(base_engine.switch_count, 0)
                self.assertEqual(adapter_.engine.switch_count, base_engine.switch_count)
                polls = read_poll_log(self.root / f"{topology}-polls.jsonl")
                self.assertEqual([p["status"] for p in polls],
                                 ["warm-up"] + ["decided"] * (len(sequence) - 1))
                self.assertIsNone(polls[0]["interval_s"])

    def test_live_controller_app_records_equal_the_base_path(self):
        """The stubbed OS-Ken app (reactive) through sysfs and the policy loop."""
        app = _StubController(self, ROUTING_POLICY_REACTIVE)
        sequence = _counter_sequence(app.plan, polls=20)
        app.run_polls(sequence)
        polls = read_poll_log(app.polls)
        decided = [(p["monotonic_s"], p["timestamp_s"]) for p in polls
                   if p["status"] == "decided"]
        reference = self.root / "reference.jsonl"
        _base_controller_records(
            app.plan, sequence, [(None, None)] + decided, reference)
        self.assertEqual(app.decisions.read_bytes(), reference.read_bytes())
        self.assertIn("switch-route", app.decisions.read_text())
        swaps = [json.loads(line) for line in app.events.read_text().splitlines()
                 if '"route"' in line]
        self.assertEqual({e["event_type"] for e in swaps},
                         {"flow_mod_remove", "flow_mod_install"})


# ---------------------------------------------------------------------------
# Criteria 4 and 5: zero-switch trials verify; failures never do
# ---------------------------------------------------------------------------


class DynamicVerificationTest(_TempDir):
    def test_healthy_zero_switch_trials_verify_for_every_dynamic_arm(self):
        for topology in TOPOLOGIES:
            for arm in DYNAMIC_ARMS:
                with self.subTest(topology=topology, arm=arm):
                    result, _ = run_trial(self.root, f"quiet-{topology}-{arm}", arm,
                                          topology=topology, **QUIET)
                    execution = result["policy_execution"]
                    self.assertEqual(execution["route_change_count"], 0)
                    self.assertEqual(execution["decision_record_count"], 120)
                    self.assertTrue(execution["execution_verified"],
                                    result["policy_verification"]["reasons"])
                    self.assertEqual(result["policy_verification"]["route_flow_mod_count"], 0)

    def _expect_unverified(self, name, arm, reason, **kwargs):
        result, _ = run_trial(self.root, name, arm, **kwargs)
        self.assertFalse(result["policy_execution"]["execution_verified"])
        self.assertFalse(result["manifest"]["policy"]["execution_verified"])
        reasons = " | ".join(result["policy_verification"]["reasons"])
        self.assertIn(reason, reasons)
        on_disk = json.loads((self.root / name / "policy_verification.json").read_text())
        self.assertFalse(on_disk["verified"])
        return result

    def test_missing_decision_log(self):
        for arm in DYNAMIC_ARMS:
            with self.subTest(arm=arm):
                clock = Clock()
                self._expect_unverified(
                    f"missing-{arm}", arm, "decision log is missing", clock=clock,
                    backend=_TamperingBackend(_delete_decision_log, monotonic_clock=clock))

    def test_foreign_policy_in_records(self):
        clock = Clock()
        self._expect_unverified(
            "foreign-records", "adaptiveflow-r1", "foreign policy id", clock=clock,
            backend=_TamperingBackend(_rename_policy_in_records, monotonic_clock=clock))

    def test_engine_emitting_foreign_records_is_a_loop_error(self):
        result = self._expect_unverified(
            "foreign-engine", "adaptiveflow-r1", "inside the trial",
            engine="test_m6a1_framework:foreign_record_factory")
        events = metrics.parse_controller_events_jsonl(
            self.root / "foreign-engine" / "raw" / "controller_events.jsonl")
        errors = [e for e in events if e.event_type == EVENT_POLICY_LOOP_ERROR]
        self.assertEqual(len(errors), 1)
        self.assertIn("names policy", errors[0].detail["error"])
        self.assertEqual(result["policy_execution"]["decision_record_count"], 0)

    def test_uncorroborated_switch(self):
        clock = Clock()
        self._expect_unverified(
            "uncorroborated", "adaptiveflow-r1", "not corroborated", clock=clock,
            backend=_TamperingBackend(_drop_route_removals, monotonic_clock=clock))

    def test_engine_failure(self):
        # The 30th observe() is poll index 29.
        self._expect_unverified("engine-failure", "adaptiveflow-r1", "error poll 29",
                                engine="test_m6a1_framework:failing_engine_factory")

    def test_forwarding_failure(self):
        clock = Clock()
        result = self._expect_unverified(
            "forwarding-failure", ROUTING_POLICY_REACTIVE, "inside the trial", clock=clock,
            backend=_ForwardingFailureBackend(monotonic_clock=clock))
        self.assertTrue(any("injected forwarding failure" in r
                            for r in result["policy_verification"]["reasons"]))

    def test_telemetry_error(self):
        for arm in DYNAMIC_ARMS:
            with self.subTest(arm=arm):
                result = self._expect_unverified(
                    f"telemetry-{arm}", arm, "error poll 40",
                    controller_snapshot_filter=_drop_interface_at(40))
                reasons = " ".join(result["policy_verification"]["reasons"])
                self.assertIn(MISSING_TELEMETRY_PREFIX, reasons)
                self.assertIn("coverage gap", reasons)

    def test_failed_teardown(self):
        for arm in FOUR_ARMS:
            with self.subTest(arm=arm):
                clock = Clock()
                result, _ = run_trial(
                    self.root, f"teardown-{arm}", arm, clock=clock,
                    backend=_TamperingBackend(_unclean_teardown, monotonic_clock=clock))
                self.assertFalse(result["policy_execution"]["execution_verified"])

    def test_each_failure_exits_1_through_the_trial_cli(self):
        cases = {
            "missing-log": ("adaptiveflow-r1",
                            lambda c: _TamperingBackend(_delete_decision_log, monotonic_clock=c)),
            "foreign-id": ("reactive-congestion-v1",
                           lambda c: _TamperingBackend(_rename_policy_in_records,
                                                       monotonic_clock=c)),
            "uncorroborated": ("adaptiveflow-r1-no-forecast",
                               lambda c: _TamperingBackend(_drop_route_removals,
                                                           monotonic_clock=c)),
            "forwarding": ("adaptiveflow-r1",
                           lambda c: _ForwardingFailureBackend(monotonic_clock=c)),
            "telemetry": ("reactive-congestion-v1",
                          lambda c: runner.OfflineMockBackend(
                              monotonic_clock=c,
                              controller_snapshot_filter=_drop_interface_at(10))),
            "teardown": ("conventional-shortest-path",
                         lambda c: _TamperingBackend(_unclean_teardown, monotonic_clock=c)),
            "backend-start": ("adaptiveflow-r1", lambda c: _StartFailure(monotonic_clock=c)),
        }
        for name, (arm, factory) in cases.items():
            with self.subTest(case=name):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(io.StringIO()):
                    code = trial_script.main(
                        ["--arm", arm, "--seed", VALIDATION_SEED, "--output-dir",
                         str(self.root / name), "--mode", "offline", "--git-commit", COMMIT],
                        backend_factory=lambda mode, clock: factory(clock))
                self.assertEqual(code, 1)
                self.assertFalse(json.loads(stdout.getvalue())["execution_verified"])

    def test_runner_cli_exits_1_for_a_failed_trial(self):
        from test_runner import _FakeTimeModule

        clock = Clock()
        with mock.patch.object(runner, "time", _FakeTimeModule(clock)), \
                mock.patch.object(runner, "OfflineMockBackend", _StartFailure), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = runner.main(["--mode", "offline", "--topology",
                                str(TOPOLOGIES["diamond-v1"]), "--seed", "3001",
                                "--output-dir", str(self.root / "failed"),
                                "--git-commit", COMMIT, "--policy", "reactive"])
        self.assertEqual(code, 1)
        self.assertIn("FAILED", stderr.getvalue())


class _StartFailure(runner.OfflineMockBackend):
    def start(self, *args, **kwargs):
        raise RuntimeError("injected backend start failure")


# ---------------------------------------------------------------------------
# The verification rule itself (synthetic logs)
# ---------------------------------------------------------------------------


#: The interfaces the synthetic poll lines of VerificationRuleTest read.
PLANNED = ("s1-eth1", "s2-eth1")


class VerificationRuleTest(_TempDir):
    T0, D, I = 100.0, 10.0, 0.5

    def _write(self, name, *, switch_at=None, skip=(), first=1, last=None, mods=True,
               extra_mods=(), error_at=None, policy="p-1"):
        run = self.root / name
        run.mkdir()
        last = int(self.D / self.I) if last is None else last
        records, polls, events = [], [], []
        route, previous = list(OLD_ROUTE), list(OLD_ROUTE)
        for k in range(0, last + 1):
            now = self.T0 + k * self.I
            status = "warm-up" if k < first else "decided"
            if error_at is not None and k == error_at:
                status = "error"
            if status == "decided" and k not in skip:
                action = "keep-route"
                if switch_at is not None and k == switch_at:
                    action, previous, route = "switch-route", list(OLD_ROUTE), list(NEW_ROUTE)
                    if mods:
                        # As the controller does (review finding 5(b)): the
                        # previous route's rule is removed on each of its
                        # switches, then the new route's installed on each.
                        steps = [("flow_mod_remove", previous, sw) for sw in previous[1:-1]]
                        steps += [("flow_mod_install", route, sw) for sw in route[1:-1]]
                        for step, (kind, r, sw) in enumerate(steps):
                            events.append({"event_type": kind, "monotonic_s": now + 0.01 * (step + 1),
                                           "switch_id": sw, "detail": {"route": r}})
                records.append({
                    "schema": decision_log.SCHEMA_NAME, "policy_id": policy,
                    "timestamp_s": now, "monotonic_s": now, "action": action,
                    "route": route, "previous_route": previous if action == "switch-route" else route,
                    "trigger_link_id": "s2-s4", "trigger_utilization": 0.9,
                    "high_threshold": 0.8, "low_threshold": 0.5,
                    "decision_latency_s": 0.0, "reason": "test"})
            if k in skip:
                continue
            polls.append({"schema": POLL_SCHEMA, "policy_id": policy,
                          "poll_index": len(polls), "monotonic_s": now, "timestamp_s": now,
                          "interval_s": None, "nominal_interval_s": self.I,
                          "interfaces_read": [] if status == "error" else list(PLANNED),
                          "status": status})
        events.extend({"event_type": kind, "monotonic_s": when, "detail": {"route": r}}
                      for kind, when, r in extra_mods)
        (run / "decisions.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records))
        (run / "polls.jsonl").write_text("".join(json.dumps(p) + "\n" for p in polls))
        return run, events

    def _verify(self, run, events, **kwargs):
        return verify_dynamic_execution(
            policy_id=kwargs.pop("policy_id", "p-1"),
            decision_log_path=run / "decisions.jsonl", poll_log_path=run / "polls.jsonl",
            controller_events=events, trial_start_monotonic_s=self.T0,
            trial_duration_s=self.D, **kwargs)

    def test_zero_switch_and_one_switch_verify(self):
        for name, kwargs in (("zero", {}), ("one", {"switch_at": 8})):
            with self.subTest(case=name):
                result = self._verify(*self._write(name, **kwargs))
                self.assertTrue(result["verified"], result["reasons"])

    def test_one_missed_poll_is_within_tolerance_two_are_not(self):
        self.assertTrue(self._verify(*self._write("one-gap", skip=(7,)))["verified"])
        result = self._verify(*self._write("two-gap", skip=(7, 8)))
        self.assertFalse(result["verified"])
        self.assertIn("coverage gap", " ".join(result["reasons"]))

    def test_late_start_and_early_end_are_not_covered(self):
        late = self._verify(*self._write("late", first=4))
        self.assertIn("later than the first post-warm-up poll", " ".join(late["reasons"]))
        early = self._verify(*self._write("early", last=16))
        self.assertIn("coverage gap", " ".join(early["reasons"]))

    def test_route_changes_must_match_decisions(self):
        unexplained = self._verify(*self._write(
            "unexplained", extra_mods=(("flow_mod_install", self.T0 + 3.0, list(NEW_ROUTE)),)))
        self.assertIn("without any switch-route", " ".join(unexplained["reasons"]))
        missing = self._verify(*self._write("no-mods", switch_at=8, mods=False))
        self.assertIn("not corroborated", " ".join(missing["reasons"]))
        before = self._verify(*self._write(
            "before", switch_at=8,
            extra_mods=(("flow_mod_install", self.T0 + 1.0, list(OLD_ROUTE)),)))
        self.assertIn("precede any switch-route", " ".join(before["reasons"]))

    def test_errors_inside_fail_after_the_end_are_teardown_notes(self):
        inside = self._verify(*self._write("err-in", error_at=10))
        self.assertIn("error poll", " ".join(inside["reasons"]))
        run, events = self._write("err-after")
        events.append({"event_type": "reactive_loop_error", "monotonic_s": self.T0 + self.D + 0.3,
                       "detail": {"error": f"{MISSING_TELEMETRY_PREFIX}: gone"}})
        after = self._verify(run, events)
        self.assertTrue(after["verified"], after["reasons"])
        self.assertEqual(len(after["notes"]), 1)

    def test_identity_and_record_poll_agreement(self):
        self.assertIn("foreign policy",
                      " ".join(self._verify(*self._write("id"), policy_id="p-2")["reasons"]))
        result = self._verify(*self._write("ctl"), controller_policy_id="p-2")
        self.assertIn("controller was configured", " ".join(result["reasons"]))
        run, events = self._write("mismatch")
        lines = (run / "decisions.jsonl").read_text().splitlines()
        (run / "decisions.jsonl").write_text("\n".join(lines[:-1]) + "\n")
        self.assertIn("do not match one-to-one",
                      " ".join(self._verify(run, events)["reasons"]))

    def test_missing_or_invalid_logs(self):
        run, events = self._write("gone")
        (run / "polls.jsonl").unlink()
        self.assertIn("poll log is missing", " ".join(self._verify(run, events)["reasons"]))
        run, events = self._write("bad")
        (run / "decisions.jsonl").write_text("{not json\n")
        self.assertIn("decision log is invalid", " ".join(self._verify(run, events)["reasons"]))


# ---------------------------------------------------------------------------
# The policy loop and engine loading
# ---------------------------------------------------------------------------


class PolicyLoopTest(_TempDir):
    def _af_loop(self, snapshots, **kwargs):
        plan = _plan()
        engine = live_binding.build_engine(plan, "adaptiveflow-r1", RecordingForwarding(),
                                           dt_s=0.5)
        feed = iter(snapshots)
        ticks = iter(range(1, 100))
        return PolicyLoop(
            engine, policy_id="adaptiveflow-r1", read_snapshot=lambda: next(feed),
            interfaces=snapshot_interfaces(plan),
            monotonic_clock=lambda: 0.5 * next(ticks), wall_clock=lambda: 7.0,
            decision_log_path=self.root / "d.jsonl", poll_log_path=self.root / "p.jsonl",
            **kwargs), plan

    def test_missing_counter_is_an_error_poll_never_idle(self):
        plan = _plan()
        full = {b.interface_name: {"tx_bytes": 0, "rx_bytes": 0} for b in plan.port_bindings}
        partial = dict(full)
        partial.pop("s1-eth1")
        loop, _ = self._af_loop([full, partial])
        self.assertEqual(loop.step().status, "warm-up")
        with self.assertRaises(policy_loop.TelemetryReadError) as caught:
            loop.step()
        self.assertTrue(str(caught.exception).startswith(MISSING_TELEMETRY_PREFIX))
        polls = read_poll_log(self.root / "p.jsonl")
        self.assertEqual([p["status"] for p in polls], ["warm-up", "error"])
        self.assertEqual(polls[1]["interfaces_read"], [])
        self.assertFalse((self.root / "d.jsonl").exists())
        with self.assertRaisesRegex(PolicyLoopError, "stopped after an error"):
            loop.step()

    def test_engine_must_keep_deciding_after_warm_up(self):
        class Silent:
            policy_id = "p-1"
            current_route = OLD_ROUTE
            required_interfaces = ()

            def observe(self, snapshot, monotonic_s, timestamp_s=None):
                self.calls = getattr(self, "calls", 0) + 1
                if self.calls == 1:
                    return None
                if self.calls == 2:
                    return {"schema": decision_log.SCHEMA_NAME, "policy_id": "p-1",
                            "timestamp_s": 1.0, "monotonic_s": monotonic_s,
                            "action": "keep-route", "route": list(OLD_ROUTE),
                            "previous_route": list(OLD_ROUTE), "trigger_link_id": None,
                            "trigger_utilization": 0.0, "high_threshold": 0.8,
                            "low_threshold": 0.5, "decision_latency_s": 0.0, "reason": "r"}
                return None

        clock = iter(range(10))
        loop = PolicyLoop(Silent(), policy_id="p-1", read_snapshot=lambda: {},
                          interfaces=(), monotonic_clock=lambda: float(next(clock)),
                          wall_clock=lambda: 0.0, decision_log_path=self.root / "d.jsonl",
                          poll_log_path=None)
        self.assertEqual(loop.step().status, "warm-up")
        self.assertEqual(loop.step().status, "decided")
        with self.assertRaisesRegex(PolicyLoopError, "no decision after warm-up"):
            loop.step()

    def test_configuration_rules(self):
        self.assertFalse(resolve_policy_configuration(ROUTING_POLICY_CONVENTIONAL).dynamic)
        reactive = resolve_policy_configuration(ROUTING_POLICY_REACTIVE,
                                                decision_log="/r/raw/decision_log.jsonl")
        self.assertEqual(reactive.poll_log, "/r/raw/controller_polls.jsonl")
        self.assertFalse(reactive.external)
        external = resolve_policy_configuration(
            "adaptiveflow-r1", decision_log="/d.jsonl", engine_spec=ENGINE_SPEC,
            poll_log="/p.jsonl")
        self.assertTrue(external.external)
        refusals = (
            ("adaptiveflow-r1", {"decision_log": "/d"}, "no policy engine spec"),
            ("adaptiveflow-r1", {"engine_spec": ENGINE_SPEC}, "decision log"),
            (ROUTING_POLICY_REACTIVE, {}, "decision log"),
            (ROUTING_POLICY_REACTIVE, {"decision_log": "/d", "engine_spec": ENGINE_SPEC},
             "built-in"),
            (ROUTING_POLICY_CONVENTIONAL, {"engine_spec": ENGINE_SPEC}, "control group"),
            ("adaptiveflow-r1", {"decision_log": "/d", "engine_spec": "a.b"}, "package"),
            ("", {}, "invalid routing policy id"),
        )
        for policy_id, kwargs, message in refusals:
            with self.subTest(policy=policy_id, kwargs=kwargs):
                with self.assertRaisesRegex(PolicyEngineError, message):
                    resolve_policy_configuration(policy_id, **kwargs)

    def test_engine_loading_refusals(self):
        plan = _plan()
        forwarding = RecordingForwarding()
        engine = load_policy_engine(ENGINE_SPEC, plan, "adaptiveflow-r1", forwarding)
        self.assertIsInstance(engine, AdaptiveFlowExecutionEngine)
        self.assertEqual(engine.policy_id, "adaptiveflow-r1")
        cases = (
            ("no_such_package_m6a1.module:factory", "adaptiveflow-r1", "cannot import"),
            ("adaptiveflow.live_binding:ENGINE_SPEC", "adaptiveflow-r1", "callable factory"),
            ("adaptiveflow.live_binding:build_engine", "reactive-congestion-v1", "refused"),
            ("test_m6a1_framework:refusing_factory", "adaptiveflow-r1", "refused"),
            ("test_m6a1_framework:foreign_policy_factory", "adaptiveflow-r1",
             "reports policy_id 'someone-else'"),
        )
        for spec, policy_id, message in cases:
            with self.subTest(spec=spec):
                with self.assertRaisesRegex(PolicyEngineError, message):
                    load_policy_engine(spec, plan, policy_id, forwarding)

    def test_live_binding_builds_only_registered_arms(self):
        plan = _plan()
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                engine = live_binding.build_engine(plan, arm, RecordingForwarding(), dt_s=0.5)
                self.assertEqual(engine.policy_id, arm)
                self.assertEqual(engine.current_route, plan.routes["h1->h2"])
                self.assertTrue(set(engine.required_interfaces)
                                <= set(snapshot_interfaces(plan)))
        for bad in (ROUTING_POLICY_REACTIVE, ROUTING_POLICY_CONVENTIONAL, "adaptiveflow", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                live_binding.build_engine(plan, bad, RecordingForwarding(), dt_s=0.5)
        self.assertEqual(ENGINE_SPEC, "adaptiveflow.live_binding:build_engine")


# ---------------------------------------------------------------------------
# Criterion 9: live code paths through injection
# ---------------------------------------------------------------------------


class _StubController:
    """The real OS-Ken app class against the in-process os_ken stub."""

    def __init__(self, case, policy, *, engine=None, decision_log=True, env_extra=None):
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        self.plan = _plan()
        self.events = d / "controller_events.jsonl"
        self.ready = d / "controller_ready.json"
        self.decisions = d / "decision_log.jsonl"
        self.polls = d / CONTROLLER_POLL_LOG_FILENAME
        plan_path = d / CONTROLLER_PLAN_FILENAME
        adapter.write_controller_plan_document(plan_path, self.plan, policy)
        env = build_controller_env(
            {}, plan_path=plan_path, events_path=self.events, ready_path=self.ready,
            routing_policy=policy, decision_log_path=self.decisions if decision_log else None,
            policy_engine=engine)
        env.update(env_extra or {})
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        case.addCleanup(patcher.stop)
        for key in [k for k in os.environ if k.startswith("MAPLELEAF_") and k not in env]:
            del os.environ[key]     # restored by the patcher
        self.stub = _build_osken_stub()
        self.hub = self.stub["os_ken.lib.hub"]
        self.mod = _load_controller_copy(
            "mapleleaf._m6a1_probe_" + policy.replace("-", "_").replace(".", "_"), self.stub)
        self.app = self.mod.BaselineOpenFlow13Controller()

    def start(self):
        self.app.start()
        for dpid in self.app.engine.dpids():
            self.app.switch_features_handler(types.SimpleNamespace(
                msg=types.SimpleNamespace(datapath=_SwapDatapath(dpid))))

    def run_polls(self, sequence):
        """Run the spawned poll loop once per snapshot, with fake sysfs/clock."""
        self.start()
        # M6A.1 review finding 3: the warm-up poll runs at loop entry, before
        # any sleep, so poll k reads sequence[k] after the k-th sleep.
        state = {"i": 0, "t": 50.0}

        class Stop(BaseException):
            pass

        def sleep(_seconds):
            state["i"] += 1
            if state["i"] >= len(sequence):
                raise Stop

        def monotonic():
            state["t"] += 0.5
            return state["t"]

        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            text = str(path)
            if text.startswith("/sys/class/net/"):
                parts = text.split("/")
                value = sequence[state["i"]].get(parts[4], {}).get(parts[6])
                if value is None:
                    raise FileNotFoundError(text)
                return io.StringIO(str(value))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(self.mod._hub, "sleep", sleep), \
                mock.patch("builtins.open", fake_open), \
                mock.patch.object(self.mod.time, "monotonic", monotonic):
            try:
                self.hub.spawned[1]()
            except Stop:
                pass


class _SwapDatapath(_Datapath):
    ofproto = types.SimpleNamespace(
        OFPIT_APPLY_ACTIONS=4, OFPFC_ADD=0, OFPFC_DELETE_STRICT=4, OFPP_ANY=0xFFFFFFFF)


class LiveControllerPathTest(_TempDir):
    def test_adaptiveflow_arm_runs_in_the_controller_through_the_engine_spec(self):
        for arm in ADAPTIVE_ARMS:
            with self.subTest(arm=arm):
                app = _StubController(self, arm, engine=ENGINE_SPEC)
                sequence = _counter_sequence(app.plan, polls=16)
                app.run_polls(sequence)
                self.assertEqual([f.__name__ for f in app.hub.spawned],
                                 ["_announce_ready", "_poll"])
                self.assertIsInstance(app.app._policy_engine, AdaptiveFlowExecutionEngine)
                records = decision_log.read_decision_log(app.decisions)
                self.assertEqual(len(records), 15)
                self.assertEqual({r["policy_id"] for r in records}, {arm})
                polls = read_poll_log(app.polls)
                self.assertEqual(len(polls), 16)
                self.assertEqual({p["policy_id"] for p in polls}, {arm})
                self.assertEqual(polls[1]["interfaces_read"],
                                 sorted(snapshot_interfaces(app.plan)))
                self.assertFalse(app.events.exists() and EVENT_POLICY_LOOP_ERROR
                                 in app.events.read_text())

    def test_controller_missing_telemetry_for_an_external_engine(self):
        app = _StubController(self, "adaptiveflow-r1", engine=ENGINE_SPEC)
        sequence = _counter_sequence(app.plan, polls=4)
        sequence[2] = {k: v for k, v in sequence[2].items() if k != "s2-eth2"}
        with self.assertRaises(app.mod.ControllerPlanError) as caught:
            app.run_polls(sequence)
        self.assertTrue(str(caught.exception).startswith(MISSING_TELEMETRY_PREFIX))
        events = [json.loads(line) for line in app.events.read_text().splitlines()]
        errors = [e for e in events if e["event_type"] == EVENT_POLICY_LOOP_ERROR]
        self.assertEqual(len(errors), 1)
        self.assertEqual([p["status"] for p in read_poll_log(app.polls)],
                         ["warm-up", "decided", "error"])

    def test_bad_engine_configuration_refuses_before_readiness(self):
        cases = {
            "no-engine": dict(engine=None),
            "no-decision-log": dict(engine=ENGINE_SPEC, decision_log=False),
            "foreign-id": dict(engine="test_m6a1_framework:foreign_policy_factory"),
            "refusing": dict(engine="test_m6a1_framework:refusing_factory"),
            "bad-spec": dict(engine=None, env_extra={ENV_POLICY_ENGINE: "nope"}),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                app = _StubController(self, "adaptiveflow-r1", **kwargs)
                with self.assertRaises(app.mod.ControllerPlanError):
                    app.app.start()
                self.assertEqual(app.hub.spawned, [])      # no readiness, no loop
                self.assertFalse(app.ready.exists())
                events = [json.loads(line) for line in app.events.read_text().splitlines()]
                self.assertEqual([e["event_type"] for e in events], [EVENT_POLICY_CONFIG_ERROR])

    def test_read_policy_configuration_keeps_the_m3_reader(self):
        self.assertEqual(read_routing_config({ENV_ROUTING_POLICY: "adaptiveflow-r1"}),
                         ("adaptiveflow-r1", None))
        with self.assertRaisesRegex(ControllerPlanError, "no policy engine spec"):
            read_policy_configuration({ENV_ROUTING_POLICY: "adaptiveflow-r1",
                                       ENV_DECISION_LOG: "/d.jsonl"})
        config = read_policy_configuration({
            ENV_ROUTING_POLICY: "adaptiveflow-r1", ENV_DECISION_LOG: "/r/d.jsonl",
            ENV_POLICY_ENGINE: ENGINE_SPEC, ENV_CONTROLLER_POLLS: "/r/p.jsonl"})
        self.assertEqual((config.policy_id, config.engine_spec, config.poll_log),
                         ("adaptiveflow-r1", ENGINE_SPEC, "/r/p.jsonl"))

    def test_sysfs_reader_reads_tx_and_rx_of_every_binding(self):
        plan = _plan()
        root = self.root / "sys"
        for index, name in enumerate(snapshot_interfaces(plan)):
            stats = root / name / "statistics"
            stats.mkdir(parents=True)
            (stats / "tx_bytes").write_text(f"{index}\n")
            (stats / "rx_bytes").write_text(f"{index * 10}\n")
        snapshot = make_sysfs_snapshot_reader(plan, str(root))()
        self.assertEqual(set(snapshot), {b.interface_name for b in plan.port_bindings})
        self.assertEqual(snapshot["s1-eth2"], {"tx_bytes": 1, "rx_bytes": 10})
        (root / "s3-eth2" / "statistics" / "rx_bytes").unlink()
        with self.assertRaises(ControllerPlanError) as caught:
            make_sysfs_snapshot_reader(plan, str(root))()
        self.assertTrue(str(caught.exception).startswith(MISSING_TELEMETRY_PREFIX))

    def test_run_policy_poll_reports_every_failure_as_an_event(self):
        class Boom:
            def __init__(self, error):
                self.error = error

            def step(self):
                raise self.error

        log = ControllerEventLog(self.root / "ev.jsonl", clock=lambda: 1.0, monotonic=lambda: 2.0)
        for error, expected in ((ControllerPlanError("missing telemetry: x"),
                                 "missing telemetry: x"),
                                (KeyError("k"), "KeyError: 'k'")):
            with self.subTest(error=error), self.assertRaises(type(error)):
                run_policy_poll(Boom(error), log, error_event=EVENT_POLICY_LOOP_ERROR)
        details = [json.loads(line)["detail"]["error"]
                   for line in (self.root / "ev.jsonl").read_text().splitlines()]
        self.assertEqual(details, ["missing telemetry: x", "KeyError: 'k'"])
        self.assertEqual(controller_module.loop_error_event_type(
            resolve_policy_configuration(ROUTING_POLICY_REACTIVE, decision_log="/d")),
            EVENT_REACTIVE_LOOP_ERROR)


class AdapterTest(_TempDir):
    def test_controller_env_per_policy(self):
        common = dict(plan_path="/r/plan.json", events_path="/r/ev.jsonl",
                      ready_path="/r/ready.json", repo_root="/repo")
        conventional = build_controller_env({}, **common, decision_log_path="/r/d.jsonl")
        self.assertNotIn(ENV_CONTROLLER_POLLS, conventional)
        self.assertNotIn(ENV_POLICY_ENGINE, conventional)
        reactive = build_controller_env({}, **common, routing_policy=ROUTING_POLICY_REACTIVE,
                                        decision_log_path="/r/d.jsonl")
        self.assertEqual(set(reactive) - set(conventional), {ENV_CONTROLLER_POLLS})
        self.assertEqual(reactive[ENV_CONTROLLER_POLLS], "/r/controller_polls.jsonl")
        external = build_controller_env(
            {}, **common, routing_policy="adaptiveflow-r1", decision_log_path="/r/d.jsonl",
            policy_engine=ENGINE_SPEC, poll_log_path="/r/polls.jsonl")
        self.assertEqual(external[ENV_ROUTING_POLICY], "adaptiveflow-r1")
        self.assertEqual(external[ENV_POLICY_ENGINE], ENGINE_SPEC)
        self.assertEqual(external[ENV_CONTROLLER_POLLS], "/r/polls.jsonl")
        with self.assertRaises(ValueError):
            build_controller_env({}, **common, routing_policy=ROUTING_POLICY_REACTIVE,
                                 decision_log_path="/d", policy_engine=ENGINE_SPEC)

    def test_plan_document_for_external_engines_carries_candidate_routes(self):
        plan = _plan()
        self.assertEqual(build_controller_plan_document(plan, ROUTING_POLICY_CONVENTIONAL),
                         plan.to_dict())
        self.assertEqual(build_controller_plan_document(plan, "adaptiveflow-r1"),
                         build_controller_plan_document(plan, ROUTING_POLICY_REACTIVE))

    def test_start_controller_passes_the_external_engine_through(self):
        from test_controller_startup import _FakeControllerPopen

        _FakeControllerPopen.instances = []
        _FakeControllerPopen.exit_code = None
        backend = MininetBackend(command_runner=lambda argv, timeout: (0, "", ""))
        raw = self.root / "raw"
        with mock.patch.object(adapter.subprocess, "Popen", _FakeControllerPopen):
            backend._start_controller(
                _plan(), raw / "controller_events.jsonl", raw / "controller_ready.json",
                "127.0.0.1", 6653, routing_policy="adaptiveflow-r1",
                decision_log_path=raw / "decision_log.jsonl", policy_engine=ENGINE_SPEC,
                poll_log_path=raw / CONTROLLER_POLL_LOG_FILENAME)
        self.addCleanup(backend._controller_log.close)
        env = _FakeControllerPopen.instances[-1].env
        self.assertEqual(env[ENV_ROUTING_POLICY], "adaptiveflow-r1")
        self.assertEqual(env[ENV_POLICY_ENGINE], ENGINE_SPEC)
        self.assertEqual(env[ENV_CONTROLLER_POLLS], str(raw / CONTROLLER_POLL_LOG_FILENAME))
        self.assertEqual(backend.controller_env[ENV_ROUTING_POLICY], "adaptiveflow-r1")
        document = json.loads((raw / CONTROLLER_PLAN_FILENAME).read_text())
        self.assertIn("candidate_routes", document)

    def test_live_start_refuses_bad_dynamic_configuration_before_anything(self):
        calls = []
        backend = MininetBackend(command_runner=lambda argv, timeout: calls.append(argv))
        for kwargs in ({"routing_policy": "adaptiveflow-r1",
                        "decision_log_path": self.root / "d.jsonl"},
                       {"routing_policy": "adaptiveflow-r1", "policy_engine": ENGINE_SPEC}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PolicyEngineError):
                backend.start(_plan(), controller_events_path=self.root / "ev.jsonl",
                              controller_ready_path=self.root / "ready.json", **kwargs)
        self.assertEqual(calls, [])
        self.assertFalse((self.root / "ev.jsonl").exists())

    def test_mock_start_refuses_before_readiness(self):
        for engine in ("test_m6a1_framework:foreign_policy_factory",
                       "test_m6a1_framework:refusing_factory"):
            with self.subTest(engine=engine):
                raw = self.root / engine.split(":")[1] / "raw"
                backend = runner.OfflineMockBackend()
                with self.assertRaises(ControllerPlanError):
                    backend.start(_plan(), controller_events_path=raw / "ev.jsonl",
                                  controller_ready_path=raw / "ready.json",
                                  routing_policy="adaptiveflow-r1",
                                  decision_log_path=raw / "d.jsonl", policy_engine=engine)
                self.assertFalse((raw / "ready.json").exists())
                self.assertIn(EVENT_POLICY_CONFIG_ERROR, (raw / "ev.jsonl").read_text())

    def test_root_command_allow_list(self):
        calls = []

        def run(argv, timeout):
            calls.append((list(argv), timeout))
            return 0, "[]\n", ""

        backend = MininetBackend(command_runner=run)
        self.assertIsInstance(backend, RootCommandRunner)
        result = backend.run_root_command(["tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"],
                                          timeout_s=5.0)
        self.assertEqual((result.host_id, result.returncode, result.stdout), ("root", 0, "[]\n"))
        backend.run_root_command(("ip", "-V"), timeout_s=1.0)
        self.assertEqual(calls, [(["tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"], 5.0),
                                 (["ip", "-V"], 1.0)])
        for argv in (["sh", "-c", "tc"], ["/sbin/tc", "-V"], ["tcpdump"], ["iperf3"],
                     ["ping", "10.10.0.2"], [], "tc -V", ["tc", ""], ["tc", 5], ["ovs-vsctl"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                backend.run_root_command(argv, timeout_s=1.0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(check_root_command(["ip", "link"]), ("ip", "link"))

    def test_root_command_timeout(self):
        def run(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        result = MininetBackend(command_runner=run).run_root_command(["tc", "-V"], timeout_s=0.1)
        self.assertEqual(result.returncode, 124)
        self.assertIn("timed out", result.stderr)

    def test_mock_root_commands_follow_the_iproute2_layout(self):
        clock = Clock()
        result, backend = run_trial(self.root, "tc", ROUTING_POLICY_CONVENTIONAL, clock=clock)
        self.assertIsInstance(backend, RootCommandRunner)
        plan = backend.plan
        for binding in plan.port_bindings:
            with self.subTest(interface=binding.interface_name):
                qdisc = backend.run_root_command(
                    ["tc", "-s", "-j", "qdisc", "show", "dev", binding.interface_name],
                    timeout_s=2.0)
                klass = backend.run_root_command(
                    ["tc", "-j", "-s", "class", "show", "dev", binding.interface_name],
                    timeout_s=2.0)
                self.assertEqual((qdisc.returncode, klass.returncode), (0, 0))
                entries = json.loads(qdisc.stdout) + json.loads(klass.stdout)
                netem = next(e for e in entries if e.get("kind") == "netem")
                self.assertEqual(netem["options"]["limit"], 1000)
                htb_class = next(e for e in entries if e.get("class") == "htb")
                self.assertEqual(htb_class["rate"] * 8, binding.capacity_bps)
                parsed = parse_qdisc_json_snapshots(f"# mono 12.5\n{json.dumps(entries)}\n")
                self.assertEqual(parsed[0]["htb_rate_bps"], binding.capacity_bps)
                self.assertEqual(parsed[0]["netem_limit_packets"], 1000)
        self.assertEqual(backend.run_root_command(["tc", "-V"], timeout_s=1).returncode, 0)
        missing = backend.run_root_command(
            ["tc", "-s", "-j", "qdisc", "show", "dev", "eth0"], timeout_s=1)
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(backend.run_root_command(["ip", "route"], timeout_s=1).returncode, 1)
        with self.assertRaises(ValueError):
            backend.run_root_command(["bash"], timeout_s=1)

    def test_mock_backlog_reflects_congestion_on_the_active_route(self):
        clock = Clock()
        backend = runner.OfflineMockBackend(monotonic_clock=clock)
        run_trial(self.root, "congested", ROUTING_POLICY_CONVENTIONAL, clock=clock,
                  backend=backend)
        backend._last_elapsed_s = 50.0   # the congested phase, static s2 route
        sample = json.loads(backend.run_root_command(
            ["tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"], timeout_s=1).stdout)
        self.assertEqual(sample[1]["qlen"], 1000)
        self.assertEqual(sample[1]["backlog"], 1000 * 1500)
        backend._last_elapsed_s = 20.0
        sample = json.loads(backend.run_root_command(
            ["tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"], timeout_s=1).stdout)
        self.assertEqual(sample[1]["qlen"], 0)


# ---------------------------------------------------------------------------
# The trial entry point
# ---------------------------------------------------------------------------


class TrialScriptTest(_TempDir):
    def _args(self, *extra):
        return trial_script.build_parser().parse_args(
            ["--arm", "adaptiveflow-r1", "--seed", "3001", "--output-dir",
             str(self.root / "out"), *extra])

    def test_live_and_offline_build_the_same_runner_call(self):
        offline = trial_script.build_trial_call(
            self._args("--mode", "offline"), backend="mock", clock="c", sleeper="s")
        live = trial_script.build_trial_call(self._args("--mode", "live"), backend="live")
        differing = {key for key in offline if offline[key] != live[key]}
        self.assertEqual(differing, {"backend", "execution_mode", "clock", "sleeper"})
        self.assertEqual(live["execution_mode"], "live-mininet")
        self.assertIsNone(live["clock"])
        self.assertEqual(live["routing_policy"], "adaptiveflow-r1")
        self.assertEqual(live["policy_engine"], ENGINE_SPEC)
        baseline = trial_script.build_trial_call(trial_script.build_parser().parse_args(
            ["--arm", "reactive-congestion-v1", "--seed", "1", "--output-dir", "x",
             "--mode", "live"]), backend="live")
        self.assertIsNone(baseline["policy_engine"])

    def test_live_mode_uses_the_injected_backend_and_the_real_clock(self):
        seen = {}

        def factory(mode, clock):
            seen["mode"], seen["clock"] = mode, clock
            return _StartFailure()

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = trial_script.main(
                ["--arm", "adaptiveflow-r1", "--seed", VALIDATION_SEED, "--output-dir",
                 str(self.root / "live"), "--mode", "live", "--git-commit", COMMIT],
                backend_factory=factory, is_root=lambda: True)
        self.assertEqual(code, 1)
        self.assertEqual(seen, {"mode": "live", "clock": None})

    def test_usage_errors_exit_2_and_create_nothing(self):
        existing = self.root / "exists"
        existing.mkdir()
        cases = (
            ["--arm", "adaptiveflow", "--seed", "1", "--output-dir", str(self.root / "a"),
             "--mode", "offline"],
            ["--arm", "adaptiveflow-r1", "--seed", "1", "--output-dir", str(self.root / "b"),
             "--mode", "dry"],
            ["--arm", "adaptiveflow-r1", "--seed", "1", "--output-dir", str(existing),
             "--mode", "offline"],
            ["--arm", "adaptiveflow-r1", "--seed", "1", "--output-dir", str(self.root / "c"),
             "--mode", "offline", "--topology", str(self.root / "missing.json")],
        )
        for argv in cases:
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(trial_script.main(argv), 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(trial_script.main(
                ["--arm", "adaptiveflow-r1", "--seed", "1", "--output-dir",
                 str(self.root / "d"), "--mode", "live"], is_root=lambda: False), 2)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["exists"])
        self.assertEqual(list(existing.iterdir()), [])

    def test_script_runs_as_a_subprocess(self):
        out = self.root / "sub"
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--arm", "adaptiveflow-r1-no-forecast",
             "--seed", "9002", "--topology", str(TOPOLOGIES["diamond-balanced-v1"]),
             "--output-dir", str(out), "--mode", "offline", "--git-commit", COMMIT],
            capture_output=True, text=True, cwd=str(self.root), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["execution_verified"])


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


#: Every mapleleaf module the controller and runner paths import.
CONTROLLER_PATH_MODULES = (
    "controller.py", "decision_log.py", "emulation_contracts.py", "manifest.py",
    "metrics.py", "mininet_adapter.py", "numeric.py", "policy_loop.py", "reactive.py",
    "reactive_execution.py", "routing.py", "runner.py", "topology.py", "workload.py",
)


class IsolationTest(unittest.TestCase):
    def test_controller_path_modules_never_name_adaptiveflow(self):
        for name in CONTROLLER_PATH_MODULES:
            with self.subTest(module=name):
                source = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
                self.assertNotIn("adaptiveflow", source.lower())

    def test_importing_the_controller_path_loads_no_adaptiveflow_module(self):
        code = ("import sys, mapleleaf.controller, mapleleaf.runner, mapleleaf.mininet_adapter,"
                " mapleleaf.policy_loop; "
                "print(sorted(m for m in sys.modules if m.split('.')[0] == 'adaptiveflow'))")
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True,
                                text=True, cwd=str(REPO), check=True)
        self.assertEqual(result.stdout.strip(), "[]")

    def test_the_module_list_covers_what_the_controller_path_imports(self):
        code = ("import sys, mapleleaf.controller, mapleleaf.runner, mapleleaf.mininet_adapter,"
                " mapleleaf.policy_loop; "
                "print(sorted(m.split('.')[1] + '.py' for m in sys.modules "
                "if m.startswith('mapleleaf.')))")
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True,
                                text=True, cwd=str(REPO), check=True)
        imported = set(json.loads(result.stdout.replace("'", '"')))
        self.assertLessEqual(imported, set(CONTROLLER_PATH_MODULES))


if __name__ == "__main__":
    unittest.main()
