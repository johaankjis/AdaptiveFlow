"""M6A.1 phase 2b: runner capture wiring, the block runner and end-to-end collection.

Everything here is offline.  No Mininet, Open vSwitch, controller, ``tc``,
``ip``, ``iperf3`` or ``ping`` is started: trials run on the offline mock
backend (which runs the REAL engines through ``mapleleaf.policy_loop``);
the live backend's root and version-probe runners are exercised through an
injected command runner that executes nothing; the live controller's poll
loop is driven through the in-process ``os_ken`` stub of ``test_controller``.

Covered (brief items): (a) all four arms on both diamonds through
``scripts/run_m6a_trial.py`` offline, collected with the M6A.1 collector;
(b) healthy zero-switch dynamic runs verify and collect ready; (c) each
missing capture component blocks; (d) the block runner (order, cooldown,
purpose gating, exclusion, hard stops); (e) live command construction;
plus the shared trial origin, mock telemetry consistency, the controller
startup race and isolation.
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from adaptiveflow import block_runner
from adaptiveflow.live_binding import ENGINE_SPEC
from adaptiveflow.live_engine import ARMS as ADAPTIVE_ARMS
from adaptiveflow.m4c import arm_order
from mapleleaf import capture_writer, runner
from mapleleaf.emulation_contracts import (
    CONTROLLER_POLL_LOG_FILENAME,
    DEFAULT_POLL_INTERVAL_S,
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    TeardownReport,
)
from mapleleaf.measurement_collection import (
    M6A1_LAYOUT,
    collect_capture,
    parse_capture_plan,
    parse_clock_anchor,
    parse_qdisc_json_snapshots,
)
from mapleleaf.mininet_adapter import (
    ENVIRONMENT_TEXT_PATHS,
    VERSION_PROBE_COMMANDS,
    MininetBackend,
    build_route_plan,
    check_environment_path,
    check_version_probe,
)
from mapleleaf.policy_loop import (
    SWITCH_WAIT_TIMEOUT_S,
    read_poll_log,
    snapshot_interfaces,
    wait_for_planned_switches,
)
from mapleleaf.topology import load_topology

import test_m6a1_framework as framework

REPO = Path(__file__).resolve().parents[1]
TOPOLOGIES = framework.TOPOLOGIES
FOUR_ARMS = framework.FOUR_ARMS
DYNAMIC_ARMS = framework.DYNAMIC_ARMS
COMMIT = framework.COMMIT
QUIET = framework.QUIET
SEED = 3001
VALIDATION_SEED = 9001
QUEUES = {"s2-s4-egress": "s2-eth2", "s3-s4-egress": "s3-eth2"}
#: The runner's poll events (link counters and qdisc samples) of a 60 s
#: trial at the default 1 s poll interval; the controller polls every 0.5 s.
RUNNER_POLLS = 61


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


trial_script = framework.trial_script
block_script = _load("run_m6a_block", REPO / "scripts" / "run_m6a_block.py")

#: The ONLY collector reasons the switching runs block on today: transition
#: derivation in mapleleaf.measurement_collection (worker B's module) pairs
#: ONE flow_mod_install with each switch-route decision, while the
#: controller (and the mock, which shares its code path) emits one
#: route-carrying install per flow-mod of the new route; and a decision at
#: the trial end has its installs just outside the (0, duration) window.
#: Reported to the manager; see KnownCollectorLimitationTest.
TRANSITION_REASON = re.compile(
    r"^(inconsistent: mid-trial flow_mod_install at monotonic .* has no matching "
    r"switch-route decision"
    r"|inconsistent: switch-route decision swap-\d+ at monotonic .* has no matching "
    r"route rule application event .*"
    r"|incomplete: transition swap-\d+ has no probe delivery bracket .*)$")


def run_cli(out, arm, topology="diamond-v1", *, seed=VALIDATION_SEED, backend_factory=None):
    # Review finding 6: the trial script's default purpose
    # (non-pilot-validation) refuses protocol seeds 3001-3040.
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
        code = trial_script.main(
            ["--arm", arm, "--seed", str(seed), "--topology", str(TOPOLOGIES[topology]),
             "--output-dir", str(out), "--mode", "offline", "--git-commit", COMMIT],
            backend_factory=backend_factory)
    return code, json.loads(stdout.getvalue())


def quiet_factory(mode, clock):
    return runner.OfflineMockBackend(monotonic_clock=clock, wall_clock=clock.wall, **QUIET)


def collect(run):
    return collect_capture(run, source_execution_mode="offline-dry-run")


def _switches(run):
    path = run / "raw" / "decision_log.jsonl"
    if not path.exists():
        return 0
    return sum(json.loads(line)["action"] == "switch-route"
               for line in path.read_text().splitlines())


class _Shared(unittest.TestCase):
    """The eight offline trials (four arms x two diamonds), run once."""

    @classmethod
    def setUpClass(cls):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-e2e-")
        cls.addClassCleanup(handle.cleanup)
        cls.root = Path(handle.name)
        cls.runs = {}
        for topology in TOPOLOGIES:
            for arm in FOUR_ARMS:
                out = cls.root / topology / arm
                code, report = run_cli(out, arm, topology)
                cls.runs[topology, arm] = (out, code, report, collect(out))

    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-e2e-case-")
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)


# ---------------------------------------------------------------------------
# (a) four arms x two diamonds: trial script -> collector
# ---------------------------------------------------------------------------


class FourArmCaptureTest(_Shared):
    def test_every_trial_exits_0_verified_and_writes_the_m6a1_layout(self):
        for (topology, arm), (run, code, report, _) in self.runs.items():
            with self.subTest(topology=topology, arm=arm):
                self.assertEqual(code, 0, report)
                self.assertTrue(report["execution_verified"])
                self.assertEqual(report["capture_errors"], [])
                self.assertFalse(report["measured"])
                plan = build_route_plan(load_topology(TOPOLOGIES[topology]))
                capture_plan = parse_capture_plan(run / "capture" / "capture_plan.json")
                self.assertEqual(capture_plan["layout_version"], M6A1_LAYOUT)
                self.assertEqual(capture_plan["queue_ids"], sorted(QUEUES))
                self.assertEqual(capture_plan["planned_interfaces"],
                                 list(snapshot_interfaces(plan)))
                self.assertEqual(capture_plan["nominal_controller_poll_interval_s"], 0.5)
                self.assertEqual(capture_plan["qdisc_sample_interval_s"],
                                 DEFAULT_POLL_INTERVAL_S)
                parse_clock_anchor(run / "capture" / "clock_anchor.json")
                marker = json.loads((run / "capture" / "FIXTURE").read_text())
                self.assertEqual(marker["capture_kind"], "synthetic")
                self.assertIn("never measured", marker["description"])
                for queue in QUEUES:
                    snapshots = parse_qdisc_json_snapshots(
                        (run / "capture" / f"qdisc_{queue}.json").read_text())
                    self.assertEqual(len(snapshots), RUNNER_POLLS)    # one per poll event
                for stage in ("before", "after"):
                    env = json.loads((run / "capture" / f"environment_{stage}.json").read_text())
                    self.assertEqual(env["stage"], stage)
                    self.assertEqual(env["unreadable_fields"], {})
                    self.assertIn("offline", env["tool_versions"]["iproute2"])
                for phase in ("uncongested", "congested"):
                    for flow in ("f1", "f2", "f3", "f4"):
                        server = json.loads(
                            (run / "raw" / f"iperf3_server_{phase}_{flow}.json").read_text())
                        client = json.loads(
                            (run / "raw" / f"iperf3_{phase}_{flow}.json").read_text())
                        self.assertEqual(server["end"]["sum_received"]["packets"],
                                         client["end"]["sum_received"]["packets"])
                        self.assertEqual(server["end"]["sum_received"]["out_of_order"], 0)
                polls = run / "raw" / CONTROLLER_POLL_LOG_FILENAME
                self.assertEqual(polls.exists(), arm != ROUTING_POLICY_CONVENTIONAL)
                manifest = json.loads((run / "manifest.json").read_text())
                paths = {Path(a["path"]).relative_to(run).as_posix()
                         for a in manifest["artifacts"]}
                self.assertIn("raw/iperf3_server_congested_f1.json", paths)
                # capture/ is collected separately, never a manifest artifact
                # (the M5B provenance audit resolves top-level and raw/ only).
                self.assertFalse([p for p in paths if p.startswith("capture/")])

    def test_every_capture_is_synthetic_and_blocks_only_on_known_transition_reasons(self):
        for (topology, arm), (run, _, _, readiness) in self.runs.items():
            with self.subTest(topology=topology, arm=arm):
                self.assertEqual(readiness["capture_kind"], "synthetic")
                self.assertEqual(readiness["fixture_marker"], "capture/FIXTURE")
                self.assertNotIn("measured", json.dumps(readiness["capture"] or {}))
                unexplained = [r for r in readiness["reasons"] if not TRANSITION_REASON.match(r)]
                self.assertEqual(unexplained, [])
                if _switches(run) == 0:
                    self.assertTrue(readiness["ready"], readiness["reasons"])

    def test_ready_captures_are_v3_documents_with_every_m6a1_evidence_class(self):
        ready = [(key, value) for key, value in self.runs.items() if value[3]["ready"]]
        self.assertEqual(len(ready), len(self.runs))    # every arm on both diamonds
        for (topology, arm), (run, _, _, readiness) in ready:
            with self.subTest(topology=topology, arm=arm):
                document = readiness["capture"]
                self.assertEqual(document["schema"], "mapleleaf.instrumentation-capture-v3")
                self.assertEqual(document["capture_kind"], "synthetic")
                self.assertEqual(document["fixture_marker"], "capture/FIXTURE")
                self.assertEqual([q["queue_id"] for q in document["queue_capture"]["queues"]],
                                 sorted(QUEUES))
                diagnostics = document["m6a1_diagnostics"]
                # Manager reconciliation: since worker B's batched transition
                # derivation, route-switching runs collect ready too; only
                # zero-switch runs have no first-switch phase.
                if _switches(run) == 0:
                    self.assertEqual(diagnostics["first_switch_phase"], "none")
                else:
                    self.assertNotEqual(diagnostics["first_switch_phase"], "none")
                self.assertEqual(sorted(diagnostics["receiver_flow_metrics"]),
                                 ["congested", "uncongested"])
                for coverage in diagnostics["probe_coverage"].values():
                    self.assertEqual(coverage["lost_replies"], 0)
                poll = diagnostics["controller_poll"]
                if arm == ROUTING_POLICY_CONVENTIONAL:
                    self.assertIsNone(poll)
                else:
                    self.assertEqual((poll["poll_count"], poll["error_polls"]), (121, 0))
                    self.assertEqual(poll["max_interval_s"], 0.5)


class EveryTrialCollectsReadyTest(_Shared):
    def test_every_trial_collects_ready(self):
        """Every arm on both diamonds collects ready, switching runs included.

        Formerly an expected failure: the collector paired one
        ``flow_mod_install`` with each ``switch-route`` decision.  Worker B's
        batched transition derivation (M6A.1 review finding B1) fixed it.
        """
        for (topology, arm), (_, _, _, readiness) in self.runs.items():
            with self.subTest(topology=topology, arm=arm):
                self.assertTrue(readiness["ready"], readiness["reasons"][:3])


# ---------------------------------------------------------------------------
# (b) healthy zero-switch dynamic trials
# ---------------------------------------------------------------------------


class ZeroSwitchTest(_Shared):
    def test_zero_switch_dynamic_trials_verify_and_collect_ready(self):
        for topology in TOPOLOGIES:
            for arm in DYNAMIC_ARMS:
                with self.subTest(topology=topology, arm=arm):
                    run = self.tmp / topology / arm
                    code, report = run_cli(run, arm, topology, backend_factory=quiet_factory)
                    self.assertEqual(code, 0, report)
                    self.assertEqual(report["policy_verification"]["in_trial_switch_count"], 0)
                    self.assertEqual(_switches(run), 0)
                    readiness = collect(run)
                    self.assertTrue(readiness["ready"], readiness["reasons"])
                    self.assertEqual(readiness["capture_kind"], "synthetic")
                    self.assertEqual(
                        readiness["capture"]["m6a1_diagnostics"]["first_switch_phase"], "none")


# ---------------------------------------------------------------------------
# (c) each missing capture component blocks readiness
# ---------------------------------------------------------------------------


class MissingComponentTest(_Shared):
    COMPONENTS = {
        "capture/clock_anchor.json": "missing: capture/clock_anchor.json",
        "capture/capture_plan.json": "missing: capture/capture_plan.json",
        "capture/qdisc_s2-s4-egress.json": "qdisc_s2-s4-egress",
        "capture/qdisc_s3-s4-egress.json": "qdisc_s3-s4-egress",
        "raw/iperf3_server_uncongested_f2.json": "missing: raw/iperf3_server_uncongested_f2.json",
        "raw/iperf3_server_congested_f4.json": "missing: raw/iperf3_server_congested_f4.json",
        "raw/iperf3_congested_f1.json": "missing: raw/iperf3_congested_f1.json",
        "capture/environment_before.json": "missing: capture/environment_before.json",
        "capture/environment_after.json": "missing: capture/environment_after.json",
        "raw/controller_polls.jsonl": "missing: raw/controller_polls.jsonl",
        "raw/link_counters.jsonl": "missing: raw/link_counters.jsonl",
        "raw/ping.log": "missing: raw/ping.log",
    }

    def test_each_missing_component_blocks_with_a_reason(self):
        source, _, _, readiness = self.runs["diamond-balanced-v1", "adaptiveflow-r1"]
        self.assertTrue(readiness["ready"], readiness["reasons"])  # zero-switch run
        for relative, expected in self.COMPONENTS.items():
            with self.subTest(component=relative):
                copy = self.tmp / relative.replace("/", "_")
                shutil.copytree(source, copy)
                (copy / relative).unlink()
                result = collect(copy)
                self.assertFalse(result["ready"])
                self.assertEqual(result["status"], "blocked")
                self.assertTrue(any(expected in reason for reason in result["reasons"]),
                                result["reasons"])

    def test_a_failed_qdisc_sample_is_recorded_and_keeps_the_trial_running(self):
        class FailingTc(runner.OfflineMockBackend):
            calls = 0

            def run_root_command(self, argv, *, timeout_s):
                FailingTc.calls += 1
                result = super().run_root_command(argv, timeout_s=timeout_s)
                if FailingTc.calls == 21:     # the first tc call of poll event 5
                    return result.__class__(**{**result.__dict__, "returncode": 2})
                return result

        run = self.tmp / "tc-fails"
        code, report = run_cli(run, "adaptiveflow-r1", "diamond-balanced-v1",
                               backend_factory=lambda mode, clock: FailingTc(
                                   monotonic_clock=clock, wall_clock=clock.wall))
        self.assertEqual(code, 0, report)                 # execution is unaffected
        self.assertTrue(report["execution_verified"])
        errors = report["capture_errors"]
        self.assertEqual([(e["stage"], e["elapsed_s"]) for e in errors], [("qdisc-sample", 5.0)])
        self.assertIn("exited with code 2", errors[0]["error"])
        recorded = [json.loads(line) for line in
                    (run / "capture" / "capture_errors.jsonl").read_text().splitlines()]
        self.assertEqual(recorded, errors)
        for queue in QUEUES:      # all-or-nothing: no partial sample was written
            text = (run / "capture" / f"qdisc_{queue}.json").read_text()
            self.assertEqual(len(parse_qdisc_json_snapshots(text)), RUNNER_POLLS - 1)


# ---------------------------------------------------------------------------
# The shared trial origin and the mock's telemetry consistency
# ---------------------------------------------------------------------------


class SharedOriginTest(_Shared):
    def test_the_anchor_is_the_origin_of_polls_probes_and_the_policy_loop(self):
        for arm in DYNAMIC_ARMS:
            with self.subTest(arm=arm):
                run, _, report, _ = self.runs["diamond-v1", arm]
                anchor = parse_clock_anchor(run / "capture" / "clock_anchor.json")
                offset = anchor["wall_time_s"] - anchor["monotonic_s"]
                verification = report["policy_verification"]
                self.assertEqual(verification["trial_start_monotonic_s"], anchor["monotonic_s"])
                polls = read_poll_log(run / "raw" / CONTROLLER_POLL_LOG_FILENAME)
                self.assertEqual(polls[0]["monotonic_s"], anchor["monotonic_s"])
                for poll in polls:
                    self.assertAlmostEqual(poll["timestamp_s"] - poll["monotonic_s"], offset,
                                           places=6)
                counters = [json.loads(line) for line in
                            (run / "raw" / "link_counters.jsonl").read_text().splitlines()]
                self.assertEqual(counters[0]["elapsed_s"], 0.0)
                first_probe = re.search(r"^\[(\d+\.\d+)\]", (run / "raw" / "ping.log")
                                        .read_text().splitlines()[1]).group(1)
                self.assertAlmostEqual(float(first_probe), anchor["wall_time_s"], places=5)
                events = [json.loads(line) for line in
                          (run / "raw" / "controller_events.jsonl").read_text().splitlines()]
                initial = [e for e in events if "route" not in e["detail"]]
                self.assertTrue(all(e["monotonic_s"] < anchor["monotonic_s"] for e in initial))
                for event in events:
                    self.assertAlmostEqual(event["timestamp_s"] - event["monotonic_s"], offset,
                                           places=6)

    def test_the_anchor_is_written_exactly_once(self):
        capture = runner._TrialCapture(
            self.tmp, build_route_plan(load_topology(TOPOLOGIES["diamond-v1"])),
            runner.OfflineMockBackend(), execution_mode="offline-dry-run",
            poll_interval_s=0.5, clock=lambda: 5.0)
        capture.anchor(wall_time_s=1_800_000_000.0, monotonic_s=5.0)
        with self.assertRaises(RuntimeError):
            capture.anchor(wall_time_s=1_800_000_001.0, monotonic_s=6.0)

    def test_offline_outputs_are_reproducible_byte_for_byte(self):
        digests = []
        for index in range(2):
            run = self.tmp / f"repro-{index}"
            run_cli(run, "adaptiveflow-r1", "diamond-v1")
            digests.append({
                str(p.relative_to(run)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(run.rglob("*")) if p.is_file() and p.name != "manifest.json"})
        self.assertEqual(digests[0], digests[1])


class MockTelemetryConsistencyTest(_Shared):
    def test_link_counters_follow_the_installed_route_in_both_directions(self):
        run, _, _, _ = self.runs["diamond-v1", "adaptiveflow-r1"]
        self.assertGreater(_switches(run), 0)
        plan = build_route_plan(load_topology(TOPOLOGIES["diamond-v1"]))
        anchor = parse_clock_anchor(run / "capture" / "clock_anchor.json")
        port_of = {(b.switch_id, b.peer_id): b.interface_name for b in plan.port_bindings}
        installs = [(e["monotonic_s"] - anchor["monotonic_s"], tuple(e["detail"]["route"]))
                    for e in map(json.loads, (run / "raw" / "controller_events.jsonl")
                                 .read_text().splitlines())
                    if e["event_type"] == "flow_mod_install" and "route" in e["detail"]]
        static = tuple(plan.routes["h1->h2"])
        samples = {}
        for line in (run / "raw" / "link_counters.jsonl").read_text().splitlines():
            sample = json.loads(line)
            samples.setdefault(sample["elapsed_s"], {})[sample["interface_name"]] = sample
        times = sorted(samples)

        def route_at(t):
            route = static
            for at, installed in installs:
                if at <= t:
                    route = installed
            return route

        moved = set()
        checked = 0
        for earlier, later in zip(times, times[1:]):
            route = route_at(earlier + 1e-6)
            if route_at(later) != route:
                continue          # a route change inside this interval
            checked += 1
            delta = {name: {k: samples[later][name][k] - samples[earlier][name][k]
                            for k in ("tx_bytes", "rx_bytes")}
                     for name in samples[later]}
            carrying = set()
            for u, v in zip(route, route[1:]):
                up, down = port_of.get((u, v)), port_of.get((v, u))
                if up and down:
                    self.assertAlmostEqual(delta[up]["tx_bytes"], delta[down]["rx_bytes"],
                                           delta=1)
                carrying.update(n for n in (up, down) if n)
            for name, values in delta.items():
                if name not in carrying:
                    self.assertEqual(values, {"tx_bytes": 0, "rx_bytes": 0}, (later, name))
            if route != static and any(v["tx_bytes"] for v in delta.values()):
                moved.add(route)
        self.assertEqual(moved, {("h1", "s1", "s3", "s4", "h2")})
        self.assertGreater(checked, 50)


# ---------------------------------------------------------------------------
# (d) the block runner
# ---------------------------------------------------------------------------


def recording_sleeper(sink):
    def sleep(seconds):
        sink.append(("sleep", seconds))
    return sleep


class _FakeEnvironment:
    """Version probes and environment files without any process."""

    def __init__(self):
        self.backend = runner.OfflineMockBackend()

    def run_version_probe(self, argv, *, timeout_s):
        return self.backend.run_version_probe(argv, timeout_s=timeout_s)

    def read_environment_text(self, path):
        return self.backend.read_environment_text(path)


def trial_runner_with(backend_for, sink=None):
    """A trial runner like the default one, with a chosen offline backend."""
    def run(arm, run_dir, *, seed, topology_path, mode, git_commit):
        if sink is not None:
            sink.append(("trial", arm))
        args = trial_script.build_parser().parse_args(
            ["--arm", arm, "--seed", str(seed), "--topology", str(topology_path),
             "--output-dir", str(run_dir), "--mode", mode, "--git-commit", git_commit])
        clock = trial_script.VirtualClock()
        backend = backend_for(arm, clock)
        call = trial_script.build_trial_call(args, backend=backend, clock=clock,
                                             sleeper=clock.sleep)
        return runner.run_experiment(**call), backend
    return run


class _NoRealCooldownSleep:
    """The block runner's ``time`` with a ``sleep`` that must never be called.

    The offline guard watches the block runner's own real-sleep source
    (``adaptiveflow.block_runner.time.sleep``, its live cooldown default).
    It does not patch the process-wide ``time.sleep``: CPython's
    ``subprocess`` calls ``time.sleep`` inside ``Popen.wait(timeout=...)``
    while a child is still exiting, and every offline trial runs real
    read-only probes (``probe_git_state``, ``probe_tool_versions``) through
    ``subprocess.run(..., timeout=10)``. Under host load a process-wide guard
    therefore fired on those library polls and hard-stopped the block (the
    intermittent M6A.1 Ubuntu failure).
    """

    def __init__(self, message):
        self.message = message

    def sleep(self, seconds):
        raise AssertionError(f"{self.message} (block runner slept {seconds} s)")

    def __getattr__(self, name):
        import time as real_time
        return getattr(real_time, name)


def no_real_block_sleep(message="no real sleep offline"):
    """Guard: the block runner itself must not call ``time.sleep``."""
    return mock.patch.object(block_runner, "time", _NoRealCooldownSleep(message))


def lingering_tool_on_path(test, name):
    """Put a fake ``name`` on PATH whose process outlives its closed output.

    It prints a version line, closes stdout and stderr, then lingers 50 ms
    before exiting. ``subprocess.run(..., timeout=...)`` therefore always
    reaches CPython's ``time.sleep`` poll while reaping it, which makes the
    otherwise load-dependent race deterministic. Returns the file counting
    its invocations.
    """
    import os
    tools = Path(tempfile.mkdtemp(prefix=f"m6a1-lingering-{name}-"))
    test.addCleanup(shutil.rmtree, tools, True)
    counter = tools / "calls"
    counter.write_text("0", encoding="utf-8")
    script = tools / name
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        f"path = {str(counter)!r}\n"
        "n = int(open(path).read() or 0)\n"
        "open(path, 'w').write(str(n + 1))\n"
        f"sys.stdout.write('{name} lingering fake 0.0\\n')\n"
        "sys.stdout.flush()\n"
        "os.close(1); os.close(2)\n"
        "time.sleep(0.05)\n",
        encoding="utf-8")
    script.chmod(0o755)
    patcher = mock.patch.dict(os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"})
    patcher.start()
    test.addCleanup(patcher.stop)
    return counter


def quiet_backend(arm, clock):
    return runner.OfflineMockBackend(monotonic_clock=clock, wall_clock=clock.wall, **QUIET)


class BlockRunnerTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-block-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def _block(self, name="block", *, seed=VALIDATION_SEED, topology="diamond-v1",
               backend_for=quiet_backend, sink=None, **kwargs):
        sink = [] if sink is None else sink
        log = block_runner.run_block(
            seed=seed, topology=topology, output_dir=self.root / name, mode="offline",
            purpose="non-pilot-validation", git_commit=COMMIT,
            trial_runner=trial_runner_with(backend_for, sink),
            environment=_FakeEnvironment(), sleeper=recording_sleeper(sink), **kwargs)
        return log, sink

    def test_a_healthy_block_runs_the_frozen_order_with_30_s_cooldowns(self):
        log, sink = self._block()
        expected = [block_runner.PROTOCOL_ARM_POLICY[a] for a in arm_order(VALIDATION_SEED)]
        self.assertEqual(log["arm_order"], arm_order(VALIDATION_SEED))
        self.assertEqual(log["policy_order"], expected)
        self.assertEqual([t["policy_id"] for t in log["trials"]], expected)
        self.assertEqual(sink, [step for arm in expected
                                for step in (("trial", arm), ("sleep", 30.0))])
        self.assertEqual(block_runner.COOLDOWN_S, 30.0)
        self.assertEqual([c["seconds"] for c in log["cooldowns"]], [30.0] * 4)
        self.assertEqual((log["status"], log["block_excluded"], log["exclusions"]),
                         ("eligible", False, []))
        self.assertIsNone(log["hard_stop"])
        self.assertEqual(log["commit_sha"], COMMIT)
        self.assertEqual((log["purpose"], log["evidence_kind"], log["measured"]),
                         ("non-pilot-validation", "synthetic", False))
        for trial in log["trials"]:
            self.assertTrue(trial["execution_verified"])
            self.assertTrue(trial["teardown_clean"])
            self.assertEqual((trial["capture"]["status"], trial["capture"]["capture_kind"]),
                             ("ready", "synthetic"))
            self.assertTrue((self.root / "block" / trial["run_dir"] / "summary.json").exists())
        for stage in ("before", "after"):
            self.assertTrue((self.root / "block" / log["environment"][stage]).exists())
        self.assertEqual(json.loads((self.root / "block" / "block_log.json").read_text()), log)
        self.assertEqual(block_runner.block_exit_code(log), 0)

    def test_an_unverified_trial_excludes_the_whole_block(self):
        def backend_for(arm, clock):
            fault = framework._drop_interface_at(10) if arm == ROUTING_POLICY_REACTIVE else None
            return runner.OfflineMockBackend(monotonic_clock=clock, wall_clock=clock.wall,
                                              controller_snapshot_filter=fault, **QUIET)

        log, sink = self._block(backend_for=backend_for)
        self.assertEqual(len(log["trials"]), 4)       # the block is completed
        self.assertEqual(log["status"], "excluded")
        self.assertTrue(log["block_excluded"])
        self.assertIsNone(log["hard_stop"])
        excluded = {e["policy_id"] for e in log["exclusions"]}
        self.assertEqual(excluded, {ROUTING_POLICY_REACTIVE})
        entry = next(e for e in log["exclusions"] if e["reason"].startswith("execution_verified"))
        self.assertEqual((entry["seed"], entry["topology"], entry["arm"], entry["commit_sha"]),
                         (VALIDATION_SEED, "diamond-v1", "reactive", COMMIT))
        self.assertEqual(block_runner.block_exit_code(log), 1)

    def test_a_capture_error_excludes_the_block(self):
        class FailingTc(runner.OfflineMockBackend):
            def run_root_command(self, argv, *, timeout_s):
                raise OSError("tc vanished")

        def backend_for(arm, clock):
            cls = FailingTc if arm == ROUTING_POLICY_CONVENTIONAL else runner.OfflineMockBackend
            return cls(monotonic_clock=clock, wall_clock=clock.wall, **QUIET)

        log, _ = self._block(backend_for=backend_for)
        self.assertEqual(log["status"], "excluded")
        reasons = [e["reason"] for e in log["exclusions"]]
        self.assertTrue(any(r.startswith(f"capture incomplete: {RUNNER_POLLS} recorded")
                            for r in reasons), reasons)
        self.assertTrue(any(r.startswith("capture blocked:") for r in reasons))

    def test_unclean_teardown_is_a_hard_stop(self):
        class Unclean(runner.OfflineMockBackend):
            def stop(self):
                super().stop()
                return TeardownReport(clean=False, leftover_bridges=("s1",),
                                      leftover_interfaces=())

        victim = block_runner.PROTOCOL_ARM_POLICY[arm_order(VALIDATION_SEED)[1]]

        def backend_for(arm, clock):
            cls = Unclean if arm == victim else runner.OfflineMockBackend
            return cls(monotonic_clock=clock, wall_clock=clock.wall, **QUIET)

        log, sink = self._block(backend_for=backend_for)
        self.assertEqual(log["status"], "hard-stop")
        self.assertEqual((log["hard_stop"]["class"], log["hard_stop"]["position"]),
                         ("teardown-not-clean", 2))
        self.assertEqual(len(log["trials"]), 2)       # nothing after the hard stop
        self.assertEqual([s for s in sink if s[0] == "sleep"], [("sleep", 30.0)])
        self.assertTrue((self.root / "block" / "capture" / "environment_after.json").exists())
        self.assertEqual(block_runner.block_exit_code(log), 3)

    def test_identity_mismatch_and_a_raising_trial_are_hard_stops(self):
        class Liar(runner.OfflineMockBackend):
            def start(self, *args, **kwargs):
                super().start(*args, **kwargs)
                self.controller_env = dict(self.controller_env,
                                           **{ENV_ROUTING_POLICY: "adaptiveflow-r1"})

        class Broken(runner.OfflineMockBackend):
            def wait_for_switches(self, timeout_s=15.0):
                raise TimeoutError("switches not ready")

        first = block_runner.PROTOCOL_ARM_POLICY[arm_order(VALIDATION_SEED)[0]]
        for name, cls, expected in (("liar", Liar, "identity-mismatch"),
                                    ("broken", Broken, "startup-or-execution-failure")):
            with self.subTest(case=name):
                log, sink = self._block(name, backend_for=lambda arm, clock, cls=cls: cls(
                    monotonic_clock=clock, wall_clock=clock.wall, **QUIET))
                self.assertEqual(log["hard_stop"]["class"], expected)
                self.assertEqual((log["hard_stop"]["policy_id"], len(log["trials"])), (first, 1))
                self.assertEqual(sink, [("trial", first)])
                self.assertTrue(log["block_excluded"])

    def test_purpose_gating_refuses_before_creating_anything(self):
        cases = [
            ("non-pilot-validation", 3001, "offline", None),
            ("non-pilot-validation", 3040, "live", "Johaan"),
            ("pilot", 9001, "live", "Johaan"),
            ("pilot", 3001, "offline", "Johaan"),
            ("pilot", 3001, "live", None),
            ("formal", 3002, "live", "   "),
            ("formal", 3041, "live", "Johaan"),
            ("formal", 3010, "offline", None),
        ]
        for purpose, seed, mode, approver in cases:
            with self.subTest(purpose=purpose, seed=seed, mode=mode, approver=approver):
                out = self.root / "refused"
                argv = ["--seed", str(seed), "--topology", "diamond-v1", "--mode", mode,
                        "--purpose", purpose, "--output-dir", str(out), "--git-commit", COMMIT]
                if approver is not None:
                    argv += ["--authorized-by", approver]
                calls = []
                with contextlib.redirect_stderr(io.StringIO()) as err, \
                        contextlib.redirect_stdout(io.StringIO()):
                    code = block_script.main(
                        argv, trial_runner=lambda *a, **k: calls.append(a),
                        environment=_FakeEnvironment(), sleeper=calls.append,
                        is_root=lambda: True)
                self.assertEqual(code, 2)
                self.assertIn("nothing was created", err.getvalue())
                self.assertEqual(calls, [])
                self.assertFalse(out.exists())
        # The gating accepts exactly the documented combinations.
        block_runner.check_block_request(seed=9001, topology="diamond-v1", mode="offline",
                                         purpose="non-pilot-validation", authorized_by=None)
        block_runner.check_block_request(seed=3021, topology="diamond-balanced-v1",
                                         mode="live", purpose="formal", authorized_by="Johaan")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [])

    def test_other_refusals_create_nothing(self):
        existing = self.root / "exists"
        existing.mkdir()
        base = ["--topology", "diamond-v1", "--purpose", "non-pilot-validation",
                "--git-commit", COMMIT]
        cases = {
            "existing": ["--seed", "9001", "--mode", "offline", "--output-dir", str(existing)],
            "live-no-root": ["--seed", "9001", "--mode", "live", "--output-dir",
                             str(self.root / "a")],
            "bad-topology": ["--seed", "9001", "--mode", "offline", "--output-dir",
                             str(self.root / "b"), "--topology", "triangle"],
            "bad-commit": ["--seed", "9001", "--mode", "offline", "--output-dir",
                           str(self.root / "c"), "--git-commit", "xyz"],
        }
        for name, argv in cases.items():
            with self.subTest(case=name), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(block_script.main(base + argv, is_root=lambda: False), 2)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["exists"])
        self.assertEqual(list(existing.iterdir()), [])

    def test_the_cli_runs_an_offline_block_through_the_real_trial_runner(self):
        out = self.root / "cli"
        stdout = io.StringIO()
        sleeps = []
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = block_script.main(
                ["--seed", str(VALIDATION_SEED), "--topology", "diamond-balanced-v1",
                 "--mode", "offline", "--purpose", "non-pilot-validation",
                 "--output-dir", str(out), "--git-commit", COMMIT],
                sleeper=sleeps.append)
        log = json.loads(stdout.getvalue())
        self.assertEqual(sleeps, [30.0] * 4)
        self.assertEqual(len(log["trials"]), 4)
        self.assertEqual(log["cooldown_clock"], "injected")
        for trial in log["trials"]:
            self.assertTrue(trial["execution_verified"], trial)
            self.assertEqual(trial["capture"]["capture_kind"], "synthetic")
        # Excluded only when a switching run hits the collector limitation.
        self.assertEqual(code, 0 if log["status"] == "eligible" else 1)
        for exclusion in log["exclusions"]:
            self.assertTrue(exclusion["reason"].startswith("capture blocked:"), exclusion)

    def _offline_virtual_block(self, name="v"):
        with no_real_block_sleep():
            return block_runner.run_block(
                seed=VALIDATION_SEED, topology="diamond-v1", output_dir=self.root / name,
                mode="offline", purpose="non-pilot-validation", git_commit=COMMIT,
                trial_runner=trial_runner_with(quiet_backend), environment=_FakeEnvironment())

    def test_offline_cooldown_defaults_to_a_recorded_virtual_wait(self):
        log = self._offline_virtual_block()
        # The block must have run to completion; a premature stop names its cause.
        self.assertIsNone(log["hard_stop"], log["hard_stop"])
        self.assertEqual(log["status"], "eligible", log["exclusions"])
        self.assertEqual(log["cooldown_clock"], "virtual")
        self.assertEqual([c["seconds"] for c in log["cooldowns"]], [30.0] * 4)

    def test_a_probe_child_lingering_past_eof_does_not_stop_the_offline_block(self):
        """Regression: the intermittent Ubuntu failure, made deterministic.

        Each trial's manifest probes real tool versions through
        ``subprocess.run(..., timeout=10)``. A probe child that has closed its
        output but not yet exited makes CPython call ``time.sleep`` while
        reaping it. A process-wide no-sleep guard turned that library poll
        into a trial failure, so the block hard-stopped after one cooldown or
        none. The guard now covers only the block runner's own sleep source.
        """
        counter = lingering_tool_on_path(self, "mn")
        log = self._offline_virtual_block()
        self.assertGreaterEqual(int(counter.read_text()), 4)   # one probe per trial ran
        self.assertIsNone(log["hard_stop"], log["hard_stop"])
        self.assertEqual(log["status"], "eligible", log["exclusions"])
        self.assertEqual([c["seconds"] for c in log["cooldowns"]], [30.0] * 4)

    def test_the_guard_still_catches_a_real_offline_cooldown_sleep(self):
        """The scoped guard is not vacuous: had the offline cooldown default
        been the real ``time.sleep``, the first cooldown would raise."""
        with mock.patch.object(block_runner, "_virtual_sleep",
                               lambda seconds: block_runner.time.sleep(seconds)):
            with self.assertRaisesRegex(AssertionError, "no real sleep offline"):
                self._offline_virtual_block("regressed")
        log = json.loads((self.root / "regressed" / "block_log.json").read_text())
        self.assertEqual(log["status"], "hard-stop")
        self.assertEqual(len(log["trials"]), 1)


# ---------------------------------------------------------------------------
# (e) live command construction through injection (nothing is executed)
# ---------------------------------------------------------------------------


class _RecordingRunner:
    """Injected command runner of MininetBackend: records, executes nothing."""

    def __init__(self, mock_backend):
        self.calls = []
        self.mock = mock_backend

    def __call__(self, argv, timeout):
        self.calls.append(tuple(argv))
        if argv[0] == "tc" and len(argv) > 2:
            return self.mock._root_command_output(tuple(argv))
        return 0, f"{argv[0]} (recorded, not executed)\n", ""


class LiveConstructionTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-live-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def test_qdisc_samples_and_version_probes_go_through_the_live_runners(self):
        for topology in TOPOLOGIES:
            with self.subTest(topology=topology):
                clock = framework.Clock()
                inner = runner.OfflineMockBackend(monotonic_clock=clock)
                recorder = _RecordingRunner(inner)
                reads = []
                live = MininetBackend(
                    command_runner=recorder,
                    text_reader=lambda path: reads.append(path) or "recorded\n")

                class Hybrid(runner.OfflineMockBackend):
                    """Mock hosts and controller; LIVE root/version runners."""
                    run_root_command = staticmethod(live.run_root_command)
                    run_version_probe = staticmethod(live.run_version_probe)
                    read_environment_text = staticmethod(live.read_environment_text)

                backend = Hybrid(monotonic_clock=clock)
                inner.plan = None
                real_start = backend.start

                def start(plan, **kwargs):
                    real_start(plan, **kwargs)
                    inner.plan = plan
                    inner._traffic = backend._traffic

                backend.start = start
                run = self.root / topology
                result = runner.run_experiment(
                    topology_path=str(TOPOLOGIES[topology]), seed=SEED,
                    experiment_id="m6a1-live-construction", run_id=topology, trial_index=1,
                    output_dir=str(run), backend=backend, execution_mode="live-mininet",
                    routing_policy=ROUTING_POLICY_CONVENTIONAL, git_commit=COMMIT,
                    git_dirty=False, clock=clock, sleeper=clock.sleep)
                self.assertEqual(result["capture_errors"], [])
                probes = [c for c in recorder.calls if c in VERSION_PROBE_COMMANDS]
                tc = [c for c in recorder.calls if c not in VERSION_PROBE_COMMANDS]
                expected_poll = [
                    ("tc", "-s", "-j", "qdisc", "show", "dev", "s2-eth2"),
                    ("tc", "-j", "-s", "class", "show", "dev", "s2-eth2"),
                    ("tc", "-s", "-j", "qdisc", "show", "dev", "s3-eth2"),
                    ("tc", "-j", "-s", "class", "show", "dev", "s3-eth2"),
                ]
                self.assertEqual(tc, expected_poll * RUNNER_POLLS)
                self.assertEqual(sorted(set(probes)), sorted(VERSION_PROBE_COMMANDS))
                self.assertEqual(len(probes), 2 * len(VERSION_PROBE_COMMANDS))  # before+after
                self.assertTrue(set(reads) <= set(ENVIRONMENT_TEXT_PATHS) | {
                    "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"})
                self.assertFalse((run / "capture" / "FIXTURE").exists())   # live: no marker
                env = json.loads((run / "capture" / "environment_before.json").read_text())
                self.assertEqual(env["tool_versions"]["iproute2"], "tc (recorded, not executed)")

    def test_the_planned_queues_are_the_destination_egress_interfaces(self):
        for topology in TOPOLOGIES:
            with self.subTest(topology=topology):
                plan = build_route_plan(load_topology(TOPOLOGIES[topology]))
                self.assertEqual(capture_writer.planned_queue_interfaces(plan), QUEUES)

    def test_version_probe_and_environment_allow_lists(self):
        self.assertEqual(
            set(VERSION_PROBE_COMMANDS),
            set(capture_writer._VERSION_COMMANDS.values()))
        calls = []
        backend = MininetBackend(command_runner=lambda argv, t: calls.append(argv) or (0, "", ""))
        for argv in (["tc", "-s", "qdisc"], ["ip", "-V"], ["bash", "-c", "id"],
                     ["ovs-vsctl", "show"], ["mn", "-c"], "tc -V", ["/usr/bin/iperf3", "--version"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                backend.run_version_probe(argv, timeout_s=1.0)
        self.assertEqual(calls, [])
        for argv in VERSION_PROBE_COMMANDS:
            self.assertEqual(check_version_probe(list(argv)), argv)
        for path in ("/etc/shadow", "/proc/self/environ", "/sys/class/net/s1-eth1/address",
                     "/sys/devices/system/cpu/cpu0/../../../../etc/shadow", ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                check_environment_path(path)
        check_environment_path("/sys/devices/system/cpu/cpu12/cpufreq/scaling_governor")

    def test_version_probe_failures_are_return_codes(self):
        def missing(argv, timeout):
            raise FileNotFoundError(argv[0])

        def slow(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        self.assertEqual(MininetBackend(command_runner=missing).run_version_probe(
            ["mn", "--version"], timeout_s=1.0).returncode, 127)
        self.assertEqual(MininetBackend(command_runner=slow).run_version_probe(
            ["mn", "--version"], timeout_s=1.0).returncode, 124)

    def test_the_block_runner_builds_the_live_trial_call_without_running_it(self):
        seen = {}

        class NeverStarts(runner.OfflineMockBackend):
            def start(self, plan, **kwargs):
                seen.update(kwargs)
                raise RuntimeError("live start refused in tests")

        script = block_runner._trial_script()
        # A fake git that lingers past EOF forces CPython's reaping poll in
        # run_block's own probe_git_state; the scoped guard must ignore it.
        counter = lingering_tool_on_path(self, "git")
        with mock.patch.object(script, "_live_backend", lambda: NeverStarts()), \
                no_real_block_sleep("no sleep"):
            log = block_runner.run_block(
                seed=3001, topology="diamond-v1", output_dir=self.root / "live",
                mode="live", purpose="pilot", authorized_by="Johaan", git_commit=COMMIT,
                environment=_FakeEnvironment())
        first = block_runner.PROTOCOL_ARM_POLICY[arm_order(3001)[0]]
        self.assertEqual(seen["routing_policy"], first)
        self.assertEqual(seen["policy_engine"], ENGINE_SPEC if first in ADAPTIVE_ARMS else None)
        self.assertEqual((log["status"], log["hard_stop"]["class"]),
                         ("hard-stop", "startup-or-execution-failure"))
        self.assertEqual((log["execution_mode"], log["evidence_kind"]),
                         ("live-mininet", "live-unvalidated"))
        self.assertEqual(log["authorized_by"], "Johaan")
        self.assertGreaterEqual(int(counter.read_text()), 2)   # git probes really ran
        self.assertIn("live start refused in tests", log["hard_stop"]["reason"])
        self.assertNotIn("no sleep", log["hard_stop"]["reason"])


# ---------------------------------------------------------------------------
# Controller startup race (task 2)
# ---------------------------------------------------------------------------


class _Stop(BaseException):
    pass


class StartupRaceTest(unittest.TestCase):
    def _app(self, arm):
        app = framework._StubController(self, arm, engine=framework.engine_spec_for(arm))
        app.app.start()                     # readiness and the loop; NO switch yet
        self.assertEqual([f.__name__ for f in app.hub.spawned], ["_announce_ready", "_poll"])
        return app

    def _drive(self, app, *, connect_after=None, max_polls=4):
        clock = {"t": 100.0, "sleeps": 0}
        connected = []
        sequence = framework._counter_sequence(app.plan, polls=max_polls + 1)
        real_open = builtins.open

        def sleep(seconds):
            clock["sleeps"] += 1
            clock["t"] += seconds
            if connect_after is not None and clock["sleeps"] == connect_after:
                for dpid in app.app.engine.dpids():
                    app.app.switch_features_handler(types.SimpleNamespace(
                        msg=types.SimpleNamespace(datapath=framework._SwapDatapath(dpid))))
                connected.append(clock["t"])
            if app.polls.exists() and len(app.polls.read_text().splitlines()) >= max_polls:
                raise _Stop

        def fake_open(path, *args, **kwargs):
            text = str(path)
            if text.startswith("/sys/class/net/"):
                parts = text.split("/")
                polls = len(app.polls.read_text().splitlines()) if app.polls.exists() else 0
                return io.StringIO(str(sequence[polls][parts[4]][parts[6]]))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(app.mod._hub, "sleep", sleep), \
                mock.patch("builtins.open", fake_open), \
                mock.patch.object(app.mod.time, "monotonic", lambda: clock["t"]):
            try:
                app.hub.spawned[1]()
            except _Stop:
                pass
        return clock, connected

    def _events(self, app):
        return [json.loads(line) for line in app.events.read_text().splitlines()]

    def test_the_loop_refuses_when_switches_never_connect(self):
        for arm, error_type in (("adaptiveflow-r1", "policy_loop_error"),
                                (ROUTING_POLICY_REACTIVE, "reactive_loop_error")):
            with self.subTest(arm=arm):
                app = self._app(arm)
                clock, _ = self._drive(app)
                self.assertFalse(app.polls.exists())          # never polled
                self.assertFalse(app.decisions.exists())
                errors = [e for e in self._events(app) if e["event_type"] == error_type]
                self.assertEqual(len(errors), 1)
                self.assertIn("did not connect within 15.0s", errors[0]["detail"]["error"])
                self.assertIn("[1, 2, 3, 4]", errors[0]["detail"]["error"])
                self.assertGreaterEqual(clock["t"] - 100.0, SWITCH_WAIT_TIMEOUT_S)

    def test_the_loop_starts_only_after_every_planned_switch_connected(self):
        app = self._app("adaptiveflow-r1")
        clock, connected = self._drive(app, connect_after=5)
        polls = read_poll_log(app.polls)
        self.assertEqual(len(polls), 4)
        # M6A.1 review finding 3: the warm-up poll runs at loop entry, i.e.
        # right when the wait sees every switch (never before).
        self.assertGreaterEqual(polls[0]["monotonic_s"], connected[0])
        self.assertEqual(polls[1]["monotonic_s"] - polls[0]["monotonic_s"], 0.5)
        self.assertFalse([e for e in self._events(app)
                          if e["event_type"].endswith("loop_error")])

    def test_wait_for_planned_switches(self):
        state = {"t": 0.0, "connected": set()}

        def sleep(seconds):
            state["t"] += seconds
            if state["t"] >= 0.3:
                state["connected"] = {1, 2}

        kwargs = dict(sleep=sleep, monotonic=lambda: state["t"], timeout_s=1.0, poll_s=0.1)
        self.assertEqual(wait_for_planned_switches([1, 2], lambda: {1, 2}, **kwargs), ())
        self.assertEqual(state["t"], 0.0)           # connected: no clock read, no sleep
        self.assertEqual(wait_for_planned_switches([1, 2], lambda: state["connected"],
                                                   **kwargs), ())
        self.assertEqual(wait_for_planned_switches([1, 2, 3], lambda: state["connected"],
                                                   **kwargs), (3,))


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


class IsolationTest(unittest.TestCase):
    def test_the_capture_modules_the_runner_loads_never_name_adaptiveflow(self):
        code = ("import sys, mapleleaf.runner, mapleleaf.capture_writer; "
                "print(sorted(m.split('.')[1] + '.py' for m in sys.modules "
                "if m.startswith('mapleleaf.')))")
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True,
                                text=True, cwd=str(REPO), check=True)
        for name in json.loads(result.stdout.replace("'", '"')):
            with self.subTest(module=name):
                source = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
                self.assertNotIn("adaptiveflow", source.lower())

    def test_importing_the_runner_does_not_load_the_capture_modules(self):
        code = ("import sys, mapleleaf.runner; "
                "print(sorted(m for m in sys.modules if m.startswith('mapleleaf.')))")
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True,
                                text=True, cwd=str(REPO), check=True)
        self.assertNotIn("mapleleaf.capture_writer", result.stdout)


if __name__ == "__main__":
    unittest.main()
