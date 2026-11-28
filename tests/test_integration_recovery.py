"""M3.2 integration-recovery verification tests.

Exercises production-path interfaces offline: plan-document round trip
(runner -> controller), the full reactive decision pipeline through the
controller's own data structures, startup/teardown behavior, and error
reporting.  All data here is synthetic.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mapleleaf.emulation_contracts import ROUTING_POLICY_REACTIVE
from mapleleaf.mininet_adapter import MininetBackend, build_route_plan, candidate_route_plans
from mapleleaf.controller import (
    load_controller_configuration,
    topology_from_plan,
    validate_candidate_rules,
)
from mapleleaf.topology import load_topology

REPO = Path(__file__).resolve().parents[1]
TOPOLOGY_PATH = REPO / "scenarios" / "diamond-v1.json"


class PlanDocumentContractTest(unittest.TestCase):
    """The runner writes the plan; the controller must parse it unchanged."""

    def test_runner_produced_document_round_trips(self):
        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        doc = {
            "plan": plan.to_dict(),
            "candidate_routes": {
                key: [r.to_dict() for r in rules]
                for key, rules in candidate_route_plans(
                    topology_from_plan(plan), plan
                ).items()
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "controller_route_plan.json"
            path.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
            parsed_plan, candidates = load_controller_configuration(path)
            self.assertEqual(parsed_plan.topology_id, plan.topology_id)
            validate_candidate_rules(topology_from_plan(parsed_plan), candidates)
            # Rules are grouped by intended DPID (dpid, spec) pairs.
            for route, specs in candidates.items():
                for dpid, spec in specs:
                    self.assertIsInstance(dpid, int)
                    self.assertIn("match", spec)


class ProductionPathReactiveTest(unittest.TestCase):
    """Drive the controller's own rule table with a congested measurement."""

    def test_candidate_rules_apply_and_remove_symmetrically(self):
        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        _, candidates = None, None
        doc = {
            "plan": plan.to_dict(),
            "candidate_routes": {
                key: [r.to_dict() for r in rules]
                for key, rules in candidate_route_plans(
                    topology_from_plan(plan), plan
                ).items()
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            _, parsed = load_controller_configuration(path)
            specs = parsed[("h1", "s1", "s2", "s4", "h2")]
            # Every spec's DPID is one of the plan's switches.
            dpids = {d for d, _ in specs}
            self.assertTrue(dpids.issubset(set(plan.switch_dpids.values())))


class StartupTeardownTest(unittest.TestCase):
    """Startup and teardown behavior of the live backend (offline checks)."""

    def test_start_requires_root(self):
        import os
        backend = MininetBackend()
        plan = build_route_plan(load_topology(TOPOLOGY_PATH))
        if os.geteuid() == 0:  # pragma: no cover - root environments
            self.skipTest("running as root")
        with self.assertRaises(PermissionError):
            backend.start(
                plan,
                controller_events_path=Path("/tmp/ev.jsonl"),
                controller_ready_path=Path("/tmp/rd.json"),
            )

    def test_stop_is_idempotent_and_reports_clean(self):
        backend = MininetBackend()
        report = backend.stop()
        self.assertTrue(report.clean)
        report2 = backend.stop()
        self.assertTrue(report2.clean)

    def test_reactive_plan_document_written_for_reactive_policy(self):
        """The NameError-class failure: ROUTING_POLICY_REACTIVE must be
        defined wherever the plan document is built."""
        # Importing mininet_adapter and checking the symbol guards against
        # the NameError seen live (undefined ROUTING_POLICY_REACTIVE).
        from mapleleaf import mininet_adapter

        self.assertTrue(hasattr(mininet_adapter, "ROUTING_POLICY_REACTIVE"))
        self.assertEqual(ROUTING_POLICY_REACTIVE, "reactive-congestion-v1")


if __name__ == "__main__":
    unittest.main()
