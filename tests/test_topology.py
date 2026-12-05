"""Tests for mapleleaf.topology and the diamond-v1 scenario.

diamond-v1 (documented fixed values):
  h1-s1, s4-h2          100 Mb/s, 1 ms
  s1-s2, s1-s3, s3-s4   100 Mb/s, 5 ms
  s2-s4                  10 Mb/s, 5 ms  (bottleneck on the upper branch)
"""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from mapleleaf.topology import (
    SCHEMA_VERSION,
    Link,
    TopologyError,
    load_topology,
    parse_topology,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAMOND = REPO_ROOT / "scenarios" / "diamond-v1.json"


def _minimal():
    return {
        "schema_version": 1,
        "topology_id": "t",
        "nodes": [{"id": "a", "kind": "host"}, {"id": "b", "kind": "switch"}],
        "links": [{"endpoints": ["a", "b"], "capacity_bps": 1000, "delay_ms": 0}],
    }


class DiamondScenarioTest(unittest.TestCase):
    def setUp(self):
        self.topo = load_topology(DIAMOND)

    def test_header(self):
        self.assertEqual(self.topo.schema_version, SCHEMA_VERSION)
        self.assertEqual(self.topo.topology_id, "diamond-v1")

    def test_nodes(self):
        kinds = {n.id: n.kind for n in self.topo.nodes}
        self.assertEqual(
            kinds,
            {"h1": "host", "h2": "host", "s1": "switch", "s2": "switch",
             "s3": "switch", "s4": "switch"},
        )

    def test_links(self):
        got = {(l.a, l.b): (l.capacity_bps, l.delay_ms) for l in self.topo.links}
        self.assertEqual(
            got,
            {
                ("h1", "s1"): (100_000_000, 1),
                ("h2", "s4"): (100_000_000, 1),
                ("s1", "s2"): (100_000_000, 5),
                ("s2", "s4"): (10_000_000, 5),
                ("s1", "s3"): (100_000_000, 5),
                ("s3", "s4"): (100_000_000, 5),
            },
        )

    def test_lookup_helpers(self):
        self.assertEqual(self.topo.neighbors("s1"), ("h1", "s2", "s3"))
        self.assertIs(self.topo.link("s4", "s2"), self.topo.link("s2", "s4"))
        self.assertEqual(self.topo.link("s4", "s2").capacity_bps, 10_000_000)
        self.assertIsNone(self.topo.link("s2", "s3"))
        self.assertTrue(self.topo.has_node("h2"))
        self.assertFalse(self.topo.has_node("s9"))

    def test_no_ports_in_model(self):
        raw = json.loads(DIAMOND.read_text())
        self.assertNotIn("port", json.dumps(raw))
        self.assertFalse(hasattr(Link, "port"))


class ValidationTest(unittest.TestCase):
    def assertRejected(self, doc, fragment):
        with self.assertRaises(TopologyError) as ctx:
            parse_topology(doc)
        self.assertIn(fragment, str(ctx.exception))

    def test_minimal_ok_and_endpoints_canonical(self):
        doc = _minimal()
        doc["links"][0]["endpoints"] = ["b", "a"]
        topo = parse_topology(doc)
        self.assertEqual(topo.links[0].endpoints, ("a", "b"))

    def test_bad_schema_version(self):
        for v in (2, "1", True, None):
            doc = _minimal()
            doc["schema_version"] = v
            self.assertRejected(doc, "schema_version")

    def test_missing_and_unknown_fields(self):
        doc = _minimal()
        del doc["topology_id"]
        self.assertRejected(doc, "missing")
        doc = _minimal()
        doc["extra"] = 1
        self.assertRejected(doc, "unknown field")
        doc = _minimal()
        doc["links"][0]["port"] = 1
        self.assertRejected(doc, "unknown field")
        doc = _minimal()
        doc["nodes"][0]["ports"] = []
        self.assertRejected(doc, "unknown field")

    def test_bad_topology_id(self):
        doc = _minimal()
        doc["topology_id"] = ""
        self.assertRejected(doc, "topology_id")

    def test_bad_nodes(self):
        doc = _minimal()
        doc["nodes"] = []
        self.assertRejected(doc, "nodes")
        doc = _minimal()
        doc["nodes"].append({"id": "a", "kind": "switch"})
        self.assertRejected(doc, "duplicate node")
        doc = _minimal()
        doc["nodes"][0]["kind"] = "router"
        self.assertRejected(doc, "kind")
        doc = _minimal()
        doc["nodes"][0]["id"] = 7
        self.assertRejected(doc, ".id")

    def test_bad_links(self):
        cases = [
            ({"endpoints": ["a"]}, "endpoints"),
            ({"endpoints": ["a", "zz"]}, "unknown node"),
            ({"endpoints": ["a", "a"]}, "self-loop"),
            ({"capacity_bps": 0}, "capacity_bps"),
            ({"capacity_bps": 1.5}, "capacity_bps"),
            ({"capacity_bps": True}, "capacity_bps"),
            ({"delay_ms": -1}, "delay_ms"),
            ({"delay_ms": 0.5}, "delay_ms"),
        ]
        for patch, fragment in cases:
            with self.subTest(patch=patch):
                doc = _minimal()
                doc["links"][0].update(patch)
                self.assertRejected(doc, fragment)

    def test_duplicate_undirected_link(self):
        doc = _minimal()
        dup = copy.deepcopy(doc["links"][0])
        dup["endpoints"] = ["b", "a"]
        doc["links"].append(dup)
        self.assertRejected(doc, "duplicate link")

    def test_non_object_document(self):
        self.assertRejected([], "object")

    def test_invalid_json_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.json")
            with open(p, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(TopologyError):
                load_topology(p)


if __name__ == "__main__":
    unittest.main()
