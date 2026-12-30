"""Tests for mapleleaf.routing.shortest_path."""

import itertools
import random
import unittest
from pathlib import Path

from mapleleaf.routing import UnknownNodeError, shortest_path
from mapleleaf.topology import load_topology, parse_topology

DIAMOND = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"


def _doc(nodes, links, kind="switch"):
    return {
        "schema_version": 1,
        "topology_id": "t",
        "nodes": [{"id": n, "kind": kind} for n in nodes],
        "links": [
            {"endpoints": list(e), "capacity_bps": 1, "delay_ms": 0} for e in links
        ],
    }


class DiamondRoutingTest(unittest.TestCase):
    def setUp(self):
        self.topo = load_topology(DIAMOND)

    def test_tie_break_picks_lexically_smallest(self):
        # Both s2 and s3 branches are 4 hops; s2 sorts first.
        self.assertEqual(
            shortest_path(self.topo, "h1", "h2"), ("h1", "s1", "s2", "s4", "h2")
        )

    def test_reverse_direction(self):
        self.assertEqual(
            shortest_path(self.topo, "h2", "h1"), ("h2", "s4", "s2", "s1", "h1")
        )

    def test_same_node(self):
        self.assertEqual(shortest_path(self.topo, "s3", "s3"), ("s3",))

    def test_unknown_nodes_raise(self):
        with self.assertRaises(UnknownNodeError):
            shortest_path(self.topo, "nope", "h2")
        with self.assertRaises(UnknownNodeError):
            shortest_path(self.topo, "h1", "nope")
        with self.assertRaises(KeyError):  # documented base class
            shortest_path(self.topo, "nope", "nope")


class TieStabilityTest(unittest.TestCase):
    def test_input_order_does_not_matter(self):
        nodes = ["h1", "h2", "s1", "s2", "s3", "s4"]
        links = [("h1", "s1"), ("s4", "h2"), ("s1", "s2"),
                 ("s2", "s4"), ("s1", "s3"), ("s3", "s4")]
        expected = ("h1", "s1", "s2", "s4", "h2")
        rng = random.Random(1234)
        for _ in range(50):
            n = nodes[:]
            l = [tuple(rng.sample(e, 2)) for e in links]
            rng.shuffle(n)
            rng.shuffle(l)
            topo = parse_topology(_doc(n, l))
            self.assertEqual(shortest_path(topo, "h1", "h2"), expected)

    def test_hops_before_lexical_then_full_path_order(self):
        topo = parse_topology(_doc(
            ["a", "b", "c", "y", "z", "t"],
            [("a", "c"), ("a", "b"), ("b", "z"), ("b", "y"),
             ("z", "t"), ("y", "t"), ("c", "t")],
        ))
        # a-c-t is 2 hops and therefore wins over any 3-hop path.
        self.assertEqual(shortest_path(topo, "a", "t"), ("a", "c", "t"))
        topo = parse_topology(_doc(
            ["a", "b", "c", "d", "y", "z", "t"],
            [("a", "c"), ("c", "d"), ("d", "t"), ("a", "b"),
             ("b", "z"), ("b", "y"), ("z", "t"), ("y", "t")],
        ))
        # Three 3-hop paths: a-b-y-t < a-b-z-t < a-c-d-t.
        self.assertEqual(shortest_path(topo, "a", "t"), ("a", "b", "y", "t"))

    def test_exhaustive_link_permutations(self):
        links = [("x", "m1"), ("x", "m2"), ("m1", "y"), ("m2", "y")]
        for perm in itertools.permutations(links):
            topo = parse_topology(_doc(["y", "m2", "m1", "x"], perm))
            self.assertEqual(shortest_path(topo, "x", "y"), ("x", "m1", "y"))
            self.assertEqual(shortest_path(topo, "y", "x"), ("y", "m1", "x"))


class UnreachableTest(unittest.TestCase):
    def test_disconnected_destination_returns_none(self):
        topo = parse_topology(_doc(["a", "b", "c", "d"], [("a", "b"), ("c", "d")]))
        self.assertIsNone(shortest_path(topo, "a", "d"))
        self.assertEqual(shortest_path(topo, "c", "d"), ("c", "d"))

    def test_isolated_node_returns_none(self):
        topo = parse_topology(_doc(["a", "b", "lonely"], [("a", "b")]))
        self.assertIsNone(shortest_path(topo, "lonely", "a"))
        self.assertIsNone(shortest_path(topo, "a", "lonely"))


if __name__ == "__main__":
    unittest.main()
