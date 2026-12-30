"""Tests for mapleleaf.reactive (M3 reactive congestion-aware policy).

Utilization numbers in these tests are synthetic: they were chosen to
sit at known positions relative to the policy thresholds, not taken
from a real measurement.
"""

import unittest
from pathlib import Path

from mapleleaf.reactive import (
    LinkUtilizationSample,
    ReactiveRoutingPolicy,
    RoutingDecision,
    candidate_routes,
)
from mapleleaf.routing import UnknownNodeError, shortest_path
from mapleleaf.topology import load_topology, parse_topology

DIAMOND = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"

CONVENTIONAL = ("h1", "s1", "s2", "s4", "h2")  # via s2 (the 10 Mbps bottleneck)
ALTERNATE = ("h1", "s1", "s3", "s4", "h2")  # via s3


def _doc(nodes, links, hosts=()):
    return {
        "schema_version": 1,
        "topology_id": "t",
        "nodes": [
            {"id": n, "kind": "host" if n in hosts else "switch"} for n in nodes
        ],
        "links": [
            {"endpoints": list(e), "capacity_bps": 1, "delay_ms": 0} for e in links
        ],
    }


def _sample(link_id, utilization_ratio, monotonic_s=0.0):
    return LinkUtilizationSample(
        link_id=link_id,
        utilization_ratio=utilization_ratio,
        monotonic_s=monotonic_s,
    )


def _policy(**kwargs):
    return ReactiveRoutingPolicy(load_topology(DIAMOND), **kwargs)


# Three parallel 4-hop routes a-?-?-b, used for tie-break tests.
TRIPLE_LINKS = [
    ("a", "m1"), ("m1", "m2"), ("m2", "b"),
    ("a", "n1"), ("n1", "n2"), ("n2", "b"),
    ("a", "p1"), ("p1", "p2"), ("p2", "b"),
]


def _triple_topology():
    return parse_topology(
        _doc(["b", "a", "p2", "p1", "n2", "n1", "m2", "m1"], TRIPLE_LINKS,
             hosts=("a", "b"))
    )


class CandidateRoutesTest(unittest.TestCase):
    def setUp(self):
        self.topo = load_topology(DIAMOND)

    def test_diamond_yields_two_sorted_routes(self):
        self.assertEqual(
            candidate_routes(self.topo, "h1", "h2"),
            (CONVENTIONAL, ALTERNATE),
        )

    def test_same_node(self):
        self.assertEqual(candidate_routes(self.topo, "s3", "s3"), (("s3",),))

    def test_unreachable_returns_empty(self):
        topo = parse_topology(_doc(["a", "b", "c", "d"], [("a", "b"), ("c", "d")]))
        self.assertEqual(candidate_routes(topo, "a", "d"), ())

    def test_unknown_nodes_raise(self):
        with self.assertRaises(UnknownNodeError):
            candidate_routes(self.topo, "nope", "h2")
        with self.assertRaises(KeyError):  # documented base class
            candidate_routes(self.topo, "h1", "nope")

    def test_result_independent_of_input_order(self):
        # Reversing node/link order must not change the route set.
        expected = (CONVENTIONAL, ALTERNATE)
        nodes = ["h2", "h1", "s1", "s2", "s3", "s4"]
        links = [
            ("s4", "h2"), ("s1", "s2"), ("h1", "s1"),
            ("s2", "s4"), ("s3", "s4"), ("s1", "s3"),
        ]
        self.assertEqual(candidate_routes(parse_topology(_doc(nodes, links)), "h1", "h2"),
                         expected)


class InitialRouteTest(unittest.TestCase):
    def test_starts_on_conventional_shortest_path(self):
        policy = _policy()
        self.assertEqual(policy.current_route, CONVENTIONAL)
        self.assertEqual(policy.current_route,
                         shortest_path(load_topology(DIAMOND), "h1", "h2"))
        self.assertEqual(policy.route_change_count, 0)
        self.assertEqual(policy.decisions, [])

    def test_policy_id(self):
        self.assertEqual(ReactiveRoutingPolicy.POLICY_ID, "reactive-congestion-v1")


class HighThresholdSwitchTest(unittest.TestCase):
    def test_switch_on_high_threshold_crossing(self):
        # Synthetic: bottleneck link s2-s4 at 0.86 (high threshold 0.8).
        policy = _policy()
        decision = policy.decide(
            [_sample("s2-s4", 0.86, 10.0), _sample("s3-s4", 0.10, 10.0)], 10.0
        )
        self.assertEqual(decision.action, "switch-route")
        self.assertEqual(decision.route, ALTERNATE)
        self.assertEqual(decision.previous_route, CONVENTIONAL)
        self.assertEqual(decision.trigger_link_id, "s2-s4")
        self.assertEqual(decision.trigger_utilization, 0.86)
        self.assertEqual(policy.current_route, ALTERNATE)
        self.assertEqual(policy.route_change_count, 1)
        self.assertEqual(policy.decisions, [decision])

    def test_no_switch_at_or_below_high_threshold(self):
        # Synthetic: exactly at the high threshold must NOT trip (> is strict).
        policy = _policy()
        decision = policy.decide([_sample("s2-s4", 0.8, 1.0)], 1.0)
        self.assertEqual(decision.action, "keep-route")
        self.assertEqual(policy.route_change_count, 0)
        self.assertEqual(policy.current_route, CONVENTIONAL)

    def test_no_switch_without_samples(self):
        policy = _policy()
        decision = policy.decide([], 5.0)
        self.assertEqual(decision.action, "keep-route")
        self.assertEqual(decision.reason, "utilization within thresholds")

    def test_no_switch_when_alternate_equally_congested(self):
        # Synthetic: both branches at 0.9; switching would not help.
        policy = _policy()
        decision = policy.decide(
            [_sample("s2-s4", 0.9, 1.0), _sample("s3-s4", 0.9, 1.0)], 1.0
        )
        self.assertEqual(decision.action, "keep-route")
        self.assertEqual(decision.reason, "alternate route not less congested")
        self.assertEqual(policy.current_route, CONVENTIONAL)
        self.assertEqual(policy.route_change_count, 0)

    def test_no_switch_when_alternate_more_congested(self):
        # Synthetic: active at 0.85, alternate at 0.95.
        policy = _policy()
        decision = policy.decide(
            [_sample("s2-s4", 0.85, 1.0), _sample("s3-s4", 0.95, 1.0)], 1.0
        )
        self.assertEqual(decision.action, "keep-route")
        self.assertEqual(policy.current_route, CONVENTIONAL)

    def test_uses_latest_sample_per_link(self):
        # Synthetic: a stale high reading must be superseded by a newer one.
        policy = _policy()
        decision = policy.decide(
            [_sample("s2-s4", 0.95, 1.0), _sample("s2-s4", 0.2, 2.0)], 2.0
        )
        self.assertEqual(decision.action, "keep-route")


class HysteresisDwellTest(unittest.TestCase):
    def test_no_flapping_switch_back_only_after_dwell(self):
        policy = _policy()  # high 0.8, low 0.5, dwell 2.0 s
        routes = []

        # t=10: conventional bottleneck congested -> switch to alternate.
        d = policy.decide(
            [_sample("s2-s4", 0.86, 10.0), _sample("s3-s4", 0.10, 10.0)], 10.0
        )
        self.assertEqual(d.action, "switch-route")
        routes.append(policy.current_route)
        self.assertEqual(policy.route_change_count, 1)

        # t=11: alternate at 0.62 (between low and high): NO switch back.
        d = policy.decide([_sample("s3-s4", 0.62, 11.0)], 11.0)
        self.assertEqual(d.action, "keep-route")
        self.assertEqual(policy.current_route, ALTERNATE)

        # t=11.5: alternate below low (0.30) but only 1.5 s of dwell.
        d = policy.decide([_sample("s3-s4", 0.30, 11.5)], 11.5)
        self.assertEqual(d.action, "keep-route")
        self.assertEqual(d.reason, "minimum dwell time not yet elapsed")
        self.assertEqual(policy.current_route, ALTERNATE)

        # t=12.0: exactly min_dwell_s (2.0) since the change, below low.
        d = policy.decide([_sample("s3-s4", 0.30, 12.0)], 12.0)
        self.assertEqual(d.action, "switch-route")
        self.assertEqual(d.route, CONVENTIONAL)
        self.assertEqual(d.previous_route, ALTERNATE)
        self.assertEqual(d.trigger_link_id, "s3-s4")
        self.assertEqual(d.trigger_utilization, 0.30)

        self.assertEqual(policy.route_change_count, 2)
        self.assertEqual(len(policy.decisions), 4)
        self.assertEqual(routes, [ALTERNATE])
        self.assertTrue(
            all(isinstance(d, RoutingDecision) for d in policy.decisions)
        )

    def test_stays_on_quiet_default(self):
        policy = _policy()
        for t in range(1, 6):  # synthetic: healthy 0.2 utilization
            policy.decide([_sample("s2-s4", 0.2, float(t))], float(t))
        self.assertEqual(policy.route_change_count, 0)
        self.assertEqual(policy.current_route, CONVENTIONAL)


class DeterministicTieBreakTest(unittest.TestCase):
    def test_alternate_choice_is_deterministic(self):
        # Congest the active route of the 3-route topology twice; the
        # replacement must be the lexically smallest equally-good route.
        policy = ReactiveRoutingPolicy(_triple_topology())
        m_route = ("a", "m1", "m2", "b")
        n_route = ("a", "n1", "n2", "b")

        # t=1: m-route congested -> tie between n- and p-routes at 0 -> n.
        d1 = policy.decide([_sample("a-m1", 0.9, 1.0)], 1.0)
        self.assertEqual(d1.action, "switch-route")
        self.assertEqual(d1.route, n_route)

        # t=2: n-route congested -> tie between m- and p-routes at 0 -> m.
        d2 = policy.decide([_sample("a-n1", 0.9, 2.0)], 2.0)
        self.assertEqual(d2.action, "switch-route")
        self.assertEqual(d2.route, m_route)

        # t=3: m-route congested again -> back to n (lexically first tie).
        d3 = policy.decide([_sample("a-m1", 0.9, 3.0)], 3.0)
        self.assertEqual(d3.route, n_route)
        self.assertEqual(policy.route_change_count, 3)

    def test_identical_input_yields_identical_decisions(self):
        def run():
            policy = ReactiveRoutingPolicy(_triple_topology())
            for t, link in ((1, "a-m1"), (2, "a-n1"), (3, "a-m1")):
                policy.decide([_sample(link, 0.9, float(t))], float(t))
            return policy.decisions

        self.assertEqual(run(), run())


class DecisionRecordTest(unittest.TestCase):
    def test_keep_decision_fields(self):
        policy = _policy()
        decision = policy.decide([_sample("s2-s4", 0.4, 1.0)], 1.0)
        self.assertEqual(
            decision,
            RoutingDecision(
                action="keep-route",
                route=CONVENTIONAL,
                previous_route=CONVENTIONAL,
                trigger_link_id=None,
                trigger_utilization=None,
                reason="utilization within thresholds",
            ),
        )

    def test_decisions_list_appends_only_routing_decisions(self):
        policy = _policy()
        policy.decide([_sample("s2-s4", 0.86, 1.0)], 1.0)
        policy.decide([_sample("s3-s4", 0.1, 2.0)], 2.0)
        self.assertEqual(len(policy.decisions), 2)
        self.assertTrue(
            all(isinstance(d, RoutingDecision) for d in policy.decisions)
        )

    def test_invalid_decide_arguments_raise(self):
        policy = _policy()
        with self.assertRaises(TypeError):
            policy.decide([object()], 1.0)
        with self.assertRaises(ValueError):
            policy.decide([], "not-a-time")


class InvalidArgumentsTest(unittest.TestCase):
    def test_invalid_constructor_arguments_raise_value_error(self):
        bad_kwargs = [
            {"high_threshold": 0.0},
            {"high_threshold": 1.01},
            {"high_threshold": -0.5},
            {"high_threshold": "0.8"},
            {"high_threshold": True},
            {"high_threshold": float("nan")},
            {"low_threshold": -0.1},
            {"high_threshold": 0.5, "low_threshold": 0.6},
            {"min_dwell_s": -1.0},
            {"min_dwell_s": float("nan")},
        ]
        for kwargs in bad_kwargs:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    _policy(**kwargs)

    def test_invalid_topology_raises_value_error(self):
        with self.assertRaises(ValueError):
            ReactiveRoutingPolicy("diamond-v1")

    def test_single_host_topology_raises(self):
        topo = parse_topology(_doc(["a", "s1"], [("a", "s1")], hosts=("a",)))
        with self.assertRaises(ValueError):
            ReactiveRoutingPolicy(topo)

    def test_disconnected_hosts_raise(self):
        topo = parse_topology(_doc(["a", "b", "s1", "s2"],
                                   [("a", "s1"), ("b", "s2")],
                                   hosts=("a", "b")))
        with self.assertRaises(ValueError):
            ReactiveRoutingPolicy(topo)


if __name__ == "__main__":
    unittest.main()
