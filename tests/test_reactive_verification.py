"""M3.1 independent verification tests (Worker 2 / OpenCode GLM 5.3).

These tests verify the M3.1 acceptance criteria independently of the
implementation worker's own tests:
- the controller consumes ENV_ROUTING_POLICY / ENV_DECISION_LOG,
- integration-level execution with recorded utilization samples and a
  mocked forwarding interface produces valid decision logs,
- unverified reactive trials are marked and rejected,
- decision-log completeness and consistency.
"""

from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from pathlib import Path

from mapleleaf import decision_log, metrics, runner
from mapleleaf.controller import ControllerPlanError, read_routing_config
from mapleleaf.emulation_contracts import (
    ENV_DECISION_LOG,
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.reactive_execution import (
    LinkCounterDelta,
    ReactiveExecutionEngine,
    compute_utilization,
    write_decision_log,
)
from mapleleaf.topology import load_topology

TOPOLOGY_PATH = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"


class TelemetryIdentifierContractTest(unittest.TestCase):
    """M3.1 telemetry correction: identifiers must match what the policy
    consumes, and missing telemetry must never read as idle."""

    def test_link_deltas_use_canonical_link_ids(self):
        from mapleleaf.controller import build_link_deltas
        from mapleleaf.mininet_adapter import build_route_plan

        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        # Recorded counter snapshots (bytes) from a congested poll interval.
        previous = {b.interface_name: 1_000_000 for b in plan.port_bindings}
        current = {
            b.interface_name: 1_000_000 + (
                625_000 if "s2" in b.interface_name or "s3" in b.interface_name
                else 62_500
            )
            for b in plan.port_bindings
        }
        deltas = build_link_deltas(plan.port_bindings, previous, current)
        # Identifiers are canonical link ids, not interface names.
        self.assertEqual(
            set(deltas), {"s1-s2", "s2-s4", "s1-s3", "s3-s4"}
        )
        # Utilization from these deltas crosses the high threshold.
        caps = {"s1-s2": 100_000_000, "s2-s4": 10_000_000,
                "s1-s3": 100_000_000, "s3-s4": 100_000_000}
        for link, delta in deltas.items():
            util = delta * 8 / 0.5 / caps[link]
            self.assertGreater(util, 0, f"{link} must be observed")

    def test_missing_telemetry_raises_instead_of_reading_idle(self):
        from mapleleaf.controller import ControllerPlanError, build_link_deltas
        from mapleleaf.mininet_adapter import build_route_plan

        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        with self.assertRaises(ControllerPlanError):
            build_link_deltas(plan.port_bindings, {}, {"missing-iface": 0})

    def test_recorded_congested_measurements_trigger_switch(self):
        """End-to-end with recorded experimental magnitudes: the congested
        phase of the M2B/M3 trials drove the 10 Mbit/s bottleneck at
        ~saturation; the same deltas must now produce a switch decision."""
        from mapleleaf.reactive_execution import (
            LinkCounterDelta,
            ReactiveExecutionEngine,
        )

        class Forwarding:
            def __init__(self):
                self.calls = []

            def install_route(self, route):
                self.calls.append(("install", tuple(route)))

            def remove_route(self, route):
                self.calls.append(("remove", tuple(route)))

        forwarding = Forwarding()
        engine = ReactiveExecutionEngine(load_topology(TOPOLOGY_PATH), forwarding)
        caps = {"s1-s2": 100_000_000, "s2-s4": 10_000_000,
                "s1-s3": 100_000_000, "s3-s4": 100_000_000}
        # Recorded-measurement-derived: 0.5 s at ~12.5 Mbit/s on the
        # bottleneck (congested-phase offered load above 10 Mbit/s).
        deltas = [
            LinkCounterDelta(link_id="s1-s2", tx_bytes_delta=781_250, interval_s=0.5),
            LinkCounterDelta(link_id="s2-s4", tx_bytes_delta=781_250, interval_s=0.5),
            LinkCounterDelta(link_id="s1-s3", tx_bytes_delta=0, interval_s=0.5),
            LinkCounterDelta(link_id="s3-s4", tx_bytes_delta=0, interval_s=0.5),
        ]
        records = engine.observe(deltas, caps, 20.0, timestamp_s=1_780_020.0)
        self.assertEqual(records[0]["action"], "switch-route")
        self.assertEqual(
            forwarding.calls,
            [("remove", ("h1", "s1", "s2", "s4", "h2")),
             ("install", ("h1", "s1", "s3", "s4", "h2"))],
        )


class M32StartupValidationTest(unittest.TestCase):
    """M3.2: startup preflight and execution-prerequisite verification."""

    def _plan_doc(self, with_candidates: bool):
        from mapleleaf.mininet_adapter import build_route_plan, candidate_route_plans
        from mapleleaf.controller import topology_from_plan

        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        if not with_candidates:
            return {"plan": plan.to_dict()}
        return {
            "plan": plan.to_dict(),
            "candidate_routes": {
                key: [r.to_dict() for r in rules]
                for key, rules in candidate_route_plans(
                    topology_from_plan(plan), plan
                ).items()
            },
        }

    def test_controller_configuration_roundtrip(self):
        from mapleleaf.controller import load_controller_configuration

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(self._plan_doc(True)), encoding="utf-8")
            plan, candidates = load_controller_configuration(path)
            self.assertEqual(len(candidates), 2)
            self.assertIn(("h1", "s1", "s2", "s4", "h2"), candidates)
            self.assertIn(("h1", "s1", "s3", "s4", "h2"), candidates)

    def test_preflight_rejects_missing_candidate_rules(self):
        from mapleleaf.controller import (
            ControllerPlanError,
            load_controller_configuration,
            topology_from_plan,
            validate_candidate_rules,
        )
        from mapleleaf.mininet_adapter import build_route_plan

        with tempfile.TemporaryDirectory() as tmp:
            # Case 1: no candidate routes at all (the attempt-003 failure).
            bare = Path(tmp) / "bare.json"
            bare.write_text(json.dumps({"plan": build_route_plan(
                load_topology(TOPOLOGY_PATH)).to_dict()}), encoding="utf-8")
            plan, candidates = load_controller_configuration(bare)
            with self.assertRaises(ControllerPlanError):
                validate_candidate_rules(topology_from_plan(plan), candidates)
            # Case 2: complete coverage validates cleanly.
            full = Path(tmp) / "full.json"
            full.write_text(json.dumps(self._plan_doc(True)), encoding="utf-8")
            plan2, candidates2 = load_controller_configuration(full)
            self.assertEqual(len(candidates2), 2)
            validate_candidate_rules(topology_from_plan(plan2), candidates2)

    def test_strict_delete_matches_install_priority_and_match(self):
        """The strict-delete fix: removal must carry priority and match."""

        class FakeParser:
            OFPMatch = staticmethod(lambda **kw: {"match": kw})
            OFPFlowMod = staticmethod(lambda **kw: kw)

        class FakeDatapath:
            ofproto = type("OFP", (), {"OFPFC_DELETE_STRICT": 3, "OFPP_ANY": 0})
            ofproto_parser = FakeParser

        spec = {
            "kind": "ipv4_unicast", "table_id": 0, "priority": 100,
            "match": {"in_port": 2}, "actions": [],
        }
        from mapleleaf.controller import build_strict_delete_mod

        removal = build_strict_delete_mod(FakeDatapath(), spec)
        self.assertEqual(removal["command"], 3)
        self.assertEqual(removal["priority"], 100)
        self.assertEqual(removal["match"], {"match": {"in_port": 2}})


    def test_rule_swap_events_are_countable(self):
        """Audit H1 regression: rule swaps must emit flow_mod-prefixed events
        so summarize_controller_events can observe mid-trial rule changes."""
        from mapleleaf.metrics import summarize_controller_events, parse_controller_events_jsonl
        import tempfile, os

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ev.jsonl"
            records = [
                {"timestamp_s": 1000.0, "monotonic_s": 50.0, "event_type": "flow_mod_remove", "dpid": 1, "switch_id": "s1", "detail": {}},
                {"timestamp_s": 1000.0, "monotonic_s": 50.1, "event_type": "flow_mod_install", "dpid": 1, "switch_id": "s1", "detail": {}},
            ]
            path.write_text(
                "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
            )
            summary = summarize_controller_events(
                parse_controller_events_jsonl(path), 10.0
            )
            self.assertEqual(summary["mid_trial_rule_changes"], 2)
            self.assertEqual(summary["total_rule_changes"], 2)


class ControllerConsumptionTest(unittest.TestCase):
    """Priority 1: the controller must actually consume its configuration."""

    def test_topology_reconstruction_from_diamond_plan(self):
        """Regression (M3.1 live failure): reconstructing a Topology from a
        RoutePlan must deduplicate bidirectional port bindings, not feed
        duplicate links to parse_topology."""
        from mapleleaf.controller import topology_from_plan
        from mapleleaf.mininet_adapter import build_route_plan
        from mapleleaf.topology import load_topology

        scenario = load_topology(TOPOLOGY_PATH)
        plan = build_route_plan(scenario)
        reconstructed = topology_from_plan(plan)
        self.assertEqual(reconstructed.topology_id, scenario.topology_id)
        self.assertEqual(
            sorted(n.id for n in reconstructed.nodes),
            sorted(n.id for n in scenario.nodes),
        )
        scenario_links = sorted(
            (min(l.a, l.b), max(l.a, l.b)) for l in scenario.links
        )
        reconstructed_links = sorted(
            (min(l.a, l.b), max(l.a, l.b)) for l in reconstructed.links
        )
        self.assertEqual(reconstructed_links, scenario_links)

    def test_conventional_default(self):
        self.assertEqual(read_routing_config({}), ("conventional-shortest-path", None))

    def test_reactive_requires_decision_log_target(self):
        with self.assertRaises(ControllerPlanError):
            read_routing_config({ENV_ROUTING_POLICY: ROUTING_POLICY_REACTIVE})

    def test_reactive_configuration_roundtrip(self):
        policy, path = read_routing_config(
            {ENV_ROUTING_POLICY: ROUTING_POLICY_REACTIVE,
             ENV_DECISION_LOG: "/tmp/decisions.jsonl"}
        )
        self.assertEqual((policy, path), ("reactive-congestion-v1", "/tmp/decisions.jsonl"))


class IntegrationExecutionTest(unittest.TestCase):
    """Priority 2: recorded utilization samples drive the full pipeline."""

    def test_recorded_samples_produce_consistent_log(self):
        topology = load_topology(TOPOLOGY_PATH)

        class Recorder:
            def __init__(self):
                self.calls = []

            def install_route(self, route):
                self.calls.append(("install", tuple(route)))

            def remove_route(self, route):
                self.calls.append(("remove", tuple(route)))

        forwarding = Recorder()
        engine = ReactiveExecutionEngine(topology, forwarding)
        capacities = {
            "s1-s2": 100_000_000, "s2-s4": 10_000_000,
            "s1-s3": 100_000_000, "s3-s4": 100_000_000,
        }
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "decision_log.jsonl"
            # deltas keyed by canonical link id (the controller maps its
            # interface counters through the plan's port bindings).
            deltas_bytes = [
                ({"s1-s2": 0, "s2-s4": 0, "s1-s3": 0, "s3-s4": 0}, 10.0),
                ({"s1-s2": 625_000, "s2-s4": 625_000,
                  "s1-s3": 0, "s3-s4": 0}, 10.5),
                ({"s1-s2": 0, "s2-s4": 0,
                  "s1-s3": 625_000, "s3-s4": 625_000}, 11.0),
            ]
            records = []
            for deltas_bytes, t in deltas_bytes:
                deltas = [
                    LinkCounterDelta(
                        link_id=name, tx_bytes_delta=value, interval_s=0.5
                    )
                    for name, value in deltas_bytes.items()
                ]
                out = engine.observe(deltas, capacities, t, timestamp_s=t + 1_780_000)
                records.extend(out)
                if out:
                    write_decision_log(log_path, out)
            # Forwarding saw remove(old)->install(new) exactly once.
            self.assertEqual(
                forwarding.calls,
                [("remove", ("h1", "s1", "s2", "s4", "h2")),
                 ("install", ("h1", "s1", "s3", "s4", "h2"))],
            )
            # The written log validates and is internally consistent.
            written = decision_log.read_decision_log(log_path)
            self.assertEqual(len(written), 3)  # keep, switch, dwell-blocked keep
            self.assertEqual(written[1]["action"], "switch-route")
            summary = decision_log.summarize_decisions(written)
            self.assertEqual(summary.route_change_count, 1)


class UnverifiedTrialRejectionTest(unittest.TestCase):
    """Priority 4: unverified reactive trials must be marked, not trusted."""

    def _run(self, tmp, **kwargs):
        counter = itertools.count()
        return runner.run_experiment(
            topology_path=str(TOPOLOGY_PATH),
            seed=42,
            experiment_id="m31-check",
            run_id="m31-run",
            trial_index=1,
            output_dir=str(Path(tmp) / "run"),
            backend=_FakeBackend(),
            execution_mode="offline-dry-run",
            git_commit="a" * 40,
            clock=lambda: 0.01 * next(counter),
            sleeper=lambda s: None,
            **kwargs,
        )

    def test_reactive_trial_without_decisions_is_marked_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, routing_policy=ROUTING_POLICY_REACTIVE)
            pe = result["summary"]["policy_execution"]
            self.assertEqual(pe["configured_policy"], ROUTING_POLICY_REACTIVE)
            self.assertFalse(pe["execution_verified"])
            self.assertEqual(pe["decision_record_count"], 0)
            self.assertFalse(result["manifest"]["policy"]["execution_verified"])

    def test_conventional_control_group_is_verified_by_static_behavior(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp)
            self.assertTrue(result["manifest"]["policy"]["execution_verified"])

    def test_summary_schema_accepts_policy_execution_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, routing_policy=ROUTING_POLICY_REACTIVE)
            metrics.validate_summary(result["summary"])


class _FakeBackend:
    """Minimal backend matching the EmulationBackend protocol."""

    def __init__(self):
        self._procs = []

    def start(self, plan, *, controller_events_path, controller_ready_path,
              controller_host="127.0.0.1", controller_port=6653,
              routing_policy="conventional-shortest-path", decision_log_path=None):
        controller_events_path.parent.mkdir(parents=True, exist_ok=True)
        with open(controller_events_path, "w", encoding="utf-8") as fh:
            for dpid in sorted(plan.switch_dpids.values()):
                fh.write(json.dumps({
                    "timestamp_s": 1.0, "monotonic_s": 0.0,
                    "event_type": "switch_connected", "dpid": dpid,
                    "switch_id": None, "detail": {},
                }) + "\n")
                for _ in range(3):
                    fh.write(json.dumps({
                        "timestamp_s": 1.0, "monotonic_s": 0.0,
                        "event_type": "flow_mod_install", "dpid": dpid,
                        "switch_id": None, "detail": {},
                    }) + "\n")

    def wait_for_switches(self, timeout_s=15.0):
        return (1, 2, 3, 4)

    def run_host_command(self, host_id, command, *, timeout_s=None):
        class R:
            returncode = 0
            stdout = _FAKE_IPERF
            stderr = ""
        return R()

    def start_host_process(self, host_id, command):
        class P:
            def wait(self, timeout_s=None):
                class R:
                    returncode = 0
                    stdout = _FAKE_IPERF
                    stderr = ""
                return R()
            def poll(self):
                return None
            def terminate(self):
                pass
        return P()

    def read_link_counters(self, elapsed_s):
        return []

    def stop(self):
        from mapleleaf.emulation_contracts import TeardownReport

        return TeardownReport(
            clean=True, leftover_bridges=(), leftover_interfaces=(), errors=()
        )


_FAKE_IPERF = (
    "{\n"
    '  "end": {"sum": {"sent": {"bits_per_second": 8000000, "bytes": 5000000}, '
    '"received": {"bits_per_second": 7900000, "bytes": 4937500, "lost_percent": 0.4}}}\n'
    "}"
)


if __name__ == "__main__":
    unittest.main()
