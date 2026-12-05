"""Controller input-document contract and startup verification (M3.2 audit).

Regression coverage for Ubuntu attempt 005, where the OS-Ken application
died in ``__init__`` with ``KeyError: 'topology_id'`` because the reactive
plan envelope written by the adapter was read by a bare-plan-only loader.

Everything here is offline.  The subprocess tests launch the controller
through the real launcher against the fake ``os_ken`` fixture in
``tests/fixtures/fake_osken`` (NOT real OS-Ken); they verify *startup*
only and never reactive execution.
"""

from __future__ import annotations

import builtins
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import mapleleaf.mininet_adapter as adapter
from mapleleaf.controller import (
    EVENT_CONTROLLER_READY,
    EVENT_FLOW_MOD_INSTALL,
    EVENT_FLOW_MOD_REMOVE,
    EVENT_REACTIVE_LOOP_ERROR,
    MISSING_TELEMETRY_PREFIX,
    READY_MARKER_SCHEMA,
    BaselineRuleEngine,
    load_controller_configuration,
    load_route_plan,
    topology_from_plan,
    validate_candidate_rules,
)
from mapleleaf.emulation_contracts import (
    ENV_CONTROLLER_PLAN,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.mininet_adapter import (
    CONTROLLER_PLAN_FILENAME,
    MininetBackend,
    build_controller_env,
    build_controller_plan_document,
    build_route_plan,
    write_controller_plan_document,
)
from mapleleaf.topology import load_topology

from test_controller import (
    _build_osken_stub,
    _Datapath,
    _load_controller_copy,
)

REPO = Path(__file__).resolve().parents[1]
TOPOLOGY_PATH = REPO / "scenarios" / "diamond-v1.json"
FAKE_OSKEN = REPO / "tests" / "fixtures" / "fake_osken"
SCRIPT_PATH = REPO / "scripts" / "verify_controller_startup.py"
POLICIES = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)


def _plan():
    return build_route_plan(load_topology(TOPOLOGY_PATH))


def _load_script():
    spec = importlib.util.spec_from_file_location("verify_controller_startup", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


startup = _load_script()


# ---------------------------------------------------------------------------
# Changes 1 + 2: one writer, one reader
# ---------------------------------------------------------------------------


class ControllerInputDocumentContractTest(unittest.TestCase):
    """Every entry point must read the document the production writer emits."""

    def test_document_shapes(self):
        plan = _plan()
        self.assertEqual(
            build_controller_plan_document(plan, ROUTING_POLICY_CONVENTIONAL),
            plan.to_dict(),
        )
        doc = build_controller_plan_document(plan, ROUTING_POLICY_REACTIVE)
        self.assertEqual(set(doc), {"plan", "candidate_routes"})
        self.assertEqual(doc["plan"], plan.to_dict())
        self.assertTrue(doc["candidate_routes"])

    def test_every_reader_accepts_every_written_document(self):
        plan = _plan()
        for policy in POLICIES:
            with self.subTest(policy=policy), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / CONTROLLER_PLAN_FILENAME
                doc = write_controller_plan_document(path, plan, policy)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), doc)
                # The attempt-005 path: app __init__ -> from_env -> load_route_plan.
                self.assertEqual(load_route_plan(path), plan)
                self.assertEqual(BaselineRuleEngine.from_path(path).plan, plan)
                engine = BaselineRuleEngine.from_env({ENV_CONTROLLER_PLAN: str(path)})
                self.assertEqual(engine.plan, plan)
                parsed, candidates = load_controller_configuration(path)
                self.assertEqual(parsed, plan)
                if policy == ROUTING_POLICY_REACTIVE:
                    validate_candidate_rules(topology_from_plan(parsed), candidates)
                else:
                    self.assertIsNone(candidates)


# ---------------------------------------------------------------------------
# Change 3: the consumed document is the archived document
# ---------------------------------------------------------------------------


class _FakeControllerPopen:
    """Stands in for the controller subprocess; writes the ready marker."""

    instances: list["_FakeControllerPopen"] = []
    exit_code: "int | None" = None

    def __init__(self, argv, env=None, **kwargs):
        self.argv, self.env = list(argv), dict(env)
        self.returncode = type(self).exit_code
        type(self).instances.append(self)
        if self.returncode is None:
            Path(env["MAPLELEAF_CONTROLLER_READY"]).write_text(
                json.dumps({"ready": True, "listen_verified": True}), encoding="utf-8"
            )

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


class ControllerInputArtifactTest(unittest.TestCase):
    def setUp(self):
        _FakeControllerPopen.instances = []
        _FakeControllerPopen.exit_code = None
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raw = Path(self.tmp.name) / "raw"
        self.backend = MininetBackend(command_runner=lambda argv, timeout: (0, "", ""))
        self.addCleanup(self._close_log)

    def _close_log(self):
        log = getattr(self.backend, "_controller_log", None)
        if log is not None:
            log.close()

    def _start(self, policy):
        with mock.patch.object(adapter.subprocess, "Popen", _FakeControllerPopen):
            self.backend._start_controller(
                _plan(),
                self.raw / "controller_events.jsonl",
                self.raw / "controller_ready.json",
                "127.0.0.1",
                6653,
                routing_policy=policy,
                decision_log_path=self.raw / "decision_log.jsonl",
            )

    def test_controller_reads_the_archived_document(self):
        for policy in POLICIES:
            with self.subTest(policy=policy):
                self._start(policy)
                archived = self.raw / CONTROLLER_PLAN_FILENAME
                env = _FakeControllerPopen.instances[-1].env
                self.assertEqual(env[ENV_CONTROLLER_PLAN], str(archived))
                self.assertEqual(
                    json.loads(archived.read_text(encoding="utf-8")),
                    build_controller_plan_document(_plan(), policy),
                )
                self._close_log()

    def test_document_survives_teardown(self):
        self._start(ROUTING_POLICY_REACTIVE)
        archived = self.raw / CONTROLLER_PLAN_FILENAME
        before = archived.read_bytes()
        self.backend._active = True
        self.backend.stop()
        self.assertEqual(archived.read_bytes(), before)

    def test_document_survives_failed_startup(self):
        _FakeControllerPopen.exit_code = 1
        with self.assertRaisesRegex(RuntimeError, "exited early"):
            self._start(ROUTING_POLICY_REACTIVE)
        doc = json.loads((self.raw / CONTROLLER_PLAN_FILENAME).read_text(encoding="utf-8"))
        self.assertIn("candidate_routes", doc)


# ---------------------------------------------------------------------------
# Change 4: stub-driven startup of the real app class, both policies
# ---------------------------------------------------------------------------


class _Stop(BaseException):
    """Breaks the otherwise endless poll loop after N iterations."""


class _SwapDatapath(_Datapath):
    ofproto = types.SimpleNamespace(
        OFPIT_APPLY_ACTIONS=4, OFPFC_ADD=0, OFPFC_DELETE_STRICT=4, OFPP_ANY=0xFFFFFFFF
    )


class StubAppStartupTest(unittest.TestCase):
    """__init__ + start() + spawned greenlets, fed by the production writer.

    Uses the in-process os_ken stub from test_controller (not real OS-Ken).
    """

    def _boot(self, policy):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.plan = _plan()
        self.events = d / "controller_events.jsonl"
        self.ready = d / "controller_ready.json"
        self.decisions = d / "decision_log.jsonl"
        plan_path = d / CONTROLLER_PLAN_FILENAME
        write_controller_plan_document(plan_path, self.plan, policy)
        env = build_controller_env(
            {},
            plan_path=plan_path,
            events_path=self.events,
            ready_path=self.ready,
            routing_policy=policy,
            decision_log_path=self.decisions,
        )
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stub = _build_osken_stub()
        self.hub = self.stub["os_ken.lib.hub"]
        self.mod = _load_controller_copy(
            "mapleleaf._controller_startup_probe_" + policy.replace("-", "_"), self.stub
        )
        self.app = self.mod.BaselineOpenFlow13Controller()
        self.app.start()

    def _event_types(self):
        if not self.events.exists():
            return Counter()
        return Counter(
            json.loads(line)["event_type"]
            for line in self.events.read_text(encoding="utf-8").splitlines()
        )

    def _announce_ready(self):
        with mock.patch.object(self.mod, "is_listening", lambda host, port: True):
            self.hub.spawned[0]()

    def _connect_all_switches(self):
        # M6A.1 phase 2b (manager-authorised): the policy loop now starts
        # polling only after every planned switch has connected (controller
        # startup-race fix), so these loop tests connect the switches first.
        for dpid in self.app.engine.dpids():
            self.app.switch_features_handler(
                types.SimpleNamespace(msg=types.SimpleNamespace(datapath=_SwapDatapath(dpid)))
            )

    def _run_poll(self, iterations, counter_for):
        """Run the reactive poll loop for ``iterations`` with fake sysfs."""
        tick = {"i": 0, "t": 0.0}

        def sleep(_seconds):
            tick["i"] += 1
            if tick["i"] > iterations:
                raise _Stop

        def monotonic():
            tick["t"] += self.mod.BaselineOpenFlow13Controller.REACTIVE_POLL_S
            return tick["t"]

        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            text = str(path)
            if text.startswith("/sys/class/net/"):
                value = counter_for(text.split("/")[4], tick["i"])
                if value is None:
                    raise FileNotFoundError(text)
                return io.StringIO(str(value))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(self.mod._hub, "sleep", sleep), mock.patch(
            "builtins.open", fake_open
        ), mock.patch.object(self.mod.time, "monotonic", monotonic):
            self.hub.spawned[1]()

    def test_conventional_startup(self):
        self._boot(ROUTING_POLICY_CONVENTIONAL)
        self.assertEqual([f.__name__ for f in self.hub.spawned], ["_announce_ready"])
        self._announce_ready()
        marker = json.loads(self.ready.read_text(encoding="utf-8"))
        self.assertEqual(marker["schema"], READY_MARKER_SCHEMA)
        self.assertEqual(marker["rule_count"], self.app.engine.rule_count)

    def test_reactive_startup_reaches_poll_loop(self):
        # Attempt-005 regression: this raised KeyError('topology_id') in __init__.
        self._boot(ROUTING_POLICY_REACTIVE)
        self.assertEqual(
            [f.__name__ for f in self.hub.spawned], ["_announce_ready", "_poll"]
        )
        self.assertTrue(self.app._candidate_rules)
        self._announce_ready()
        self.assertEqual(self._event_types()[EVENT_CONTROLLER_READY], 1)
        self._connect_all_switches()
        with self.assertRaises(_Stop):
            self._run_poll(3, lambda name, i: i * 1000)  # idle links
        self.assertNotIn(EVENT_REACTIVE_LOOP_ERROR, self._event_types())
        self.assertFalse(self.decisions.exists() and "switch-route" in self.decisions.read_text())

    def test_reactive_missing_telemetry_is_an_error_event_not_execution(self):
        self._boot(ROUTING_POLICY_REACTIVE)
        self._connect_all_switches()
        with self.assertRaises(self.mod.ControllerPlanError) as ctx:
            self._run_poll(3, lambda name, i: None)  # no switch interfaces
        self.assertTrue(str(ctx.exception).startswith(MISSING_TELEMETRY_PREFIX))
        types_seen = self._event_types()
        self.assertEqual(types_seen[EVENT_REACTIVE_LOOP_ERROR], 1)
        # M6A.1 phase 2b: the switches are connected first (their initial
        # rules are flow_mod_install events); no ROUTE change was installed.
        events = [json.loads(line) for line in self.events.read_text(encoding="utf-8").splitlines()]
        self.assertFalse([e for e in events if e["event_type"] == EVENT_FLOW_MOD_INSTALL
                          and "route" in e["detail"]])
        self.assertFalse(self.decisions.exists())

    def test_reactive_congestion_swaps_rules_on_the_right_switches(self):
        self._boot(ROUTING_POLICY_REACTIVE)
        for dpid in self.app.engine.dpids():
            self.app.switch_features_handler(
                types.SimpleNamespace(msg=types.SimpleNamespace(datapath=_SwapDatapath(dpid)))
            )
        route = self.plan.routes["h1->h2"]
        hot = {frozenset(pair) for pair in zip(route[1:-1], route[2:-1])}
        capacity = {
            b.interface_name: b.capacity_bps if frozenset(b.link_endpoints) in hot else 0
            for b in self.plan.port_bindings
        }
        poll_s = self.mod.BaselineOpenFlow13Controller.REACTIVE_POLL_S
        # 100% utilisation on the default path, idle elsewhere, until the
        # first decision; the loop is stopped right after it.
        with self.assertRaises(_Stop):
            self._run_poll(4, lambda name, i: int(i * capacity[name] / 8 * poll_s))
        lines = self.events.read_text(encoding="utf-8").splitlines()
        swaps = [
            (e["event_type"], e["dpid"], tuple(e["detail"]["route"]))
            for e in map(json.loads, lines)
            if "route" in e["detail"]
        ]
        self.assertTrue(swaps)
        alternate = ("h1", "s1", "s3", "s4", "h2")
        first_install = next(i for i, s in enumerate(swaps) if s[0] == EVENT_FLOW_MOD_INSTALL)
        removed = swaps[:first_install]
        self.assertEqual({s[0] for s in removed}, {EVENT_FLOW_MOD_REMOVE})
        self.assertEqual({s[2] for s in removed}, {tuple(route)})
        self.assertEqual({s[1] for s in removed}, {1, 2, 4})
        installed = [s for s in swaps[first_install:] if s[2] == alternate][:6]
        self.assertEqual({s[1] for s in installed}, {1, 3, 4})
        actions = [
            json.loads(line)["action"]
            for line in self.decisions.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(actions[0], "switch-route")


# ---------------------------------------------------------------------------
# verify_controller_startup.py: verdict logic
# ---------------------------------------------------------------------------


def _marker(plan, port=45000, **overrides):
    engine = BaselineRuleEngine(plan)
    marker = {
        "schema": READY_MARKER_SCHEMA,
        "ready": True,
        "listen_verified": True,
        "controller_host": "127.0.0.1",
        "controller_port": port,
        "topology_id": plan.topology_id,
        "dpids": list(engine.dpids()),
        "rule_count": engine.rule_count,
    }
    marker.update(overrides)
    return marker


def _event(event_type, **detail):
    return {"event_type": event_type, "dpid": 0, "switch_id": None, "detail": detail}


class StartupVerdictTest(unittest.TestCase):
    def _evaluate(self, routing_policy, **overrides):
        plan = _plan()
        kwargs = dict(
            host="127.0.0.1",
            port=45000,
            marker=_marker(plan),
            events=[_event(EVENT_CONTROLLER_READY)],
            exit_code_before_ready=None,
            alive_at_ready=True,
            alive_after_hold=True,
        )
        kwargs.update(overrides)
        return startup.evaluate_startup("p", routing_policy, plan, **kwargs)

    def test_conventional_pass(self):
        result = self._evaluate(ROUTING_POLICY_CONVENTIONAL)
        self.assertTrue(result["startup_verified"])
        self.assertEqual(result["reactive_loop"]["status"], startup.LOOP_NOT_APPLICABLE)
        self.assertEqual(result["scope"], "startup-only")
        self.assertIs(result["reactive_execution_verified"], False)

    def test_missing_telemetry_is_startup_evidence_never_execution(self):
        events = [
            _event(EVENT_CONTROLLER_READY),
            _event(EVENT_REACTIVE_LOOP_ERROR,
                   error=f"{MISSING_TELEMETRY_PREFIX}: cannot read counter for interface 's1-eth2'"),
        ]
        for alive in (True, False):
            with self.subTest(alive_after_hold=alive):
                result = self._evaluate(
                    ROUTING_POLICY_REACTIVE, events=events, alive_after_hold=alive
                )
                self.assertTrue(result["startup_verified"])
                self.assertIs(result["reactive_execution_verified"], False)
                loop = result["reactive_loop"]
                self.assertEqual(loop["status"], startup.LOOP_HALTED_MISSING_TELEMETRY)
                self.assertIn("NOT a successful reactive execution", loop["detail"])

    def test_unexpected_loop_error_fails(self):
        events = [
            _event(EVENT_CONTROLLER_READY),
            _event(EVENT_REACTIVE_LOOP_ERROR, error="KeyError: 'topology_id'"),
        ]
        result = self._evaluate(ROUTING_POLICY_REACTIVE, events=events)
        self.assertFalse(result["startup_verified"])
        self.assertEqual(result["reactive_loop"]["status"], startup.LOOP_FAILED)

    def test_reactive_without_loop_error_is_not_execution_either(self):
        result = self._evaluate(ROUTING_POLICY_REACTIVE)
        self.assertTrue(result["startup_verified"])
        self.assertEqual(result["reactive_loop"]["status"], startup.LOOP_NO_ERROR_OBSERVED)
        self.assertIs(result["reactive_execution_verified"], False)

    def test_failures(self):
        cases = {
            "exited": dict(marker=None, events=[], exit_code_before_ready=1,
                           alive_at_ready=False, alive_after_hold=False),
            "no-marker": dict(marker=None, events=[], alive_at_ready=False,
                              alive_after_hold=False),
            "not-listening": dict(marker=_marker(_plan(), listen_verified=False)),
            "wrong-plan": dict(marker=_marker(_plan(), rule_count=0)),
            "wrong-port": dict(marker=_marker(_plan(), port=6653)),
            "no-ready-event": dict(events=[]),
            "died-in-hold": dict(alive_after_hold=False),
        }
        for name, overrides in cases.items():
            for policy in POLICIES:
                with self.subTest(case=name, policy=policy):
                    result = self._evaluate(policy, **overrides)
                    self.assertFalse(result["startup_verified"])
                    self.assertTrue(result["failures"])
                    self.assertIs(result["reactive_execution_verified"], False)

    def test_report_never_claims_reactive_execution(self):
        results = [self._evaluate(p) for p in POLICIES]
        report = startup.build_report(results)
        self.assertEqual(report["schema"], startup.REPORT_SCHEMA)
        self.assertEqual(report["scope"], "startup-only")
        self.assertTrue(report["startup_verified"])
        self.assertIs(report["reactive_execution_verified"], False)
        self.assertIn("NOT verified", report["reactive_execution_note"])
        self.assertFalse(startup.build_report([])["startup_verified"])
        results[1]["startup_verified"] = False
        self.assertFalse(startup.build_report(results)["startup_verified"])


# ---------------------------------------------------------------------------
# verify_controller_startup.py: real subprocess against the FAKE os_ken
# ---------------------------------------------------------------------------


@unittest.skipUnless(
    Path("/proc/net/tcp").exists(), "listener detection needs Linux /proc/net/tcp"
)
class StartupScriptSubprocessTest(unittest.TestCase):
    """Launcher + command line + env contract + app startup, end to end.

    The os_ken on PYTHONPATH is the fake fixture, so this proves the
    verification script and MapleLeaf's side of the startup path - not
    real OS-Ken behaviour, and not reactive execution.
    """

    def _main(self, *argv):
        out = io.StringIO()
        rc = startup.main(
            list(argv), base_env={**os.environ, "PYTHONPATH": str(FAKE_OSKEN)}, stdout=out
        )
        return rc, out.getvalue()

    def test_both_policies_start_and_artifacts_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "startup-check"
            rc, text = self._main("--output-dir", str(out_dir), "--hold", "2")
            report = json.loads(text)
            self.assertEqual(rc, 0, text)
            self.assertEqual(report, json.loads((out_dir / "startup_check.json").read_text()))
            self.assertTrue(report["startup_verified"])
            self.assertEqual(report["scope"], "startup-only")
            self.assertIs(report["reactive_execution_verified"], False)
            by_policy = {r["policy"]: r for r in report["results"]}
            self.assertEqual(
                by_policy["conventional"]["reactive_loop"]["status"],
                startup.LOOP_NOT_APPLICABLE,
            )
            reactive = by_policy["reactive"]
            # M6A.1 phase 2b (manager-authorised startup-race fix): no switch
            # connects in this startup-only check, so the policy loop waits
            # (bounded, 15 s) for the planned switches instead of polling
            # missing interfaces; within the 2 s hold no loop error occurs.
            self.assertEqual(
                reactive["reactive_loop"]["status"], startup.LOOP_NO_ERROR_OBSERVED
            )
            self.assertIs(reactive["reactive_execution_verified"], False)
            self.assertNotIn(EVENT_FLOW_MOD_INSTALL, reactive["event_types"])
            self.assertFalse((out_dir / "reactive" / "decision_log.jsonl").exists())
            for policy, routing_policy in startup.POLICIES.items():
                kept = out_dir / policy / CONTROLLER_PLAN_FILENAME
                self.assertEqual(
                    json.loads(kept.read_text(encoding="utf-8")),
                    build_controller_plan_document(_plan(), routing_policy),
                )
                self.assertTrue(by_policy[policy]["checks"]["port_released_after_stop"])

    def test_refuses_to_overwrite_existing_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "existing.json"
            keep.write_text("{}", encoding="utf-8")
            with mock.patch("sys.stderr", io.StringIO()):
                rc, text = self._main("--output-dir", tmp)
            self.assertEqual((rc, text), (2, ""))
            self.assertEqual(keep.read_text(encoding="utf-8"), "{}")


if __name__ == "__main__":
    unittest.main()
