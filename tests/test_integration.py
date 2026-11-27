"""End-to-end M2A integration tests connecting topology, routing, workload, and manifest."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

import mapleleaf
from mapleleaf.manifest import (
    build_manifest,
    manifest_json_text,
    read_manifest,
    sha256_file,
    validate_manifest,
    write_manifest,
)
from mapleleaf.routing import shortest_path
from mapleleaf.topology import load_topology
from mapleleaf.workload import (
    DEFAULT_BOTTLENECK_BPS,
    generate_workload,
    read_workload,
    validate_workload,
    write_workload,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAMOND_PATH = REPO_ROOT / "scenarios" / "diamond-v1.json"
SAMPLE_COMMIT = "12f51b3f470dc9922700b71bc9261291c3dd4b34"
FIXED_TIMESTAMP = datetime(2026, 11, 27, 5, 30, 0, tzinfo=timezone.utc)


def _path_bottleneck_bps(topology, path):
    capacities = []
    for u, v in zip(path, path[1:]):
        link = topology.link(u, v)
        if link is None:
            raise AssertionError(f"missing link along path: {u!r} -> {v!r}")
        capacities.append(link.capacity_bps)
    return min(capacities)


class M2AIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.topo = load_topology(DIAMOND_PATH)

    def test_package_top_level_exports(self):
        for symbol in (
            "load_topology",
            "parse_topology",
            "shortest_path",
            "generate_workload",
            "validate_workload",
            "build_manifest",
            "validate_manifest",
        ):
            self.assertTrue(hasattr(mapleleaf, symbol), f"missing export: {symbol}")

    def test_diamond_baseline_route_and_bottleneck_alignment(self):
        forward = shortest_path(self.topo, "h1", "h2")
        reverse = shortest_path(self.topo, "h2", "h1")
        self.assertEqual(forward, ("h1", "s1", "s2", "s4", "h2"))
        self.assertEqual(reverse, ("h2", "s4", "s2", "s1", "h1"))

        # Selected route bottleneck is s2-s4 (10 Mbps), matching the workload default.
        selected_bottleneck = _path_bottleneck_bps(self.topo, forward)
        self.assertEqual(selected_bottleneck, 10_000_000)
        self.assertEqual(selected_bottleneck, DEFAULT_BOTTLENECK_BPS)

        # Alternate equal-hop route avoids the 10 Mbps bottleneck.
        alternate = ("h1", "s1", "s3", "s4", "h2")
        self.assertEqual(len(alternate), len(forward))
        self.assertEqual(_path_bottleneck_bps(self.topo, alternate), 100_000_000)

    def test_workload_endpoints_and_phase_rates_match_diamond_route(self):
        route = shortest_path(self.topo, "h1", "h2")
        route_bottleneck = _path_bottleneck_bps(self.topo, route)
        non_bottleneck_min = min(
            link.capacity_bps
            for link in self.topo.links
            if link.endpoints != ("s2", "s4")
        )

        for seed in (0, 1, 42, 2026, 2**63 - 1):
            doc = generate_workload(seed, bottleneck_bps=route_bottleneck)
            validate_workload(doc)
            phases = {phase["phase_id"]: phase for phase in doc["phases"]}

            for phase in phases.values():
                for flow in phase["flows"]:
                    self.assertTrue(self.topo.has_node(flow["src"]))
                    self.assertTrue(self.topo.has_node(flow["dst"]))
                    self.assertEqual(self.topo.node(flow["src"]).kind, "host")
                    self.assertEqual(self.topo.node(flow["dst"]).kind, "host")
                    self.assertEqual(
                        shortest_path(self.topo, flow["src"], flow["dst"]),
                        route,
                    )

            uncongested_total = phases["uncongested"]["total_offered_rate_bps"]
            congested_total = phases["congested"]["total_offered_rate_bps"]
            self.assertLess(uncongested_total, route_bottleneck)
            self.assertGreater(congested_total, route_bottleneck)
            self.assertLess(congested_total, non_bottleneck_min)

    def test_end_to_end_manifest_round_trip_and_reproducibility(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            workload_file = tmp / "workload-seed42.json"
            manifest_file = tmp / "manifest-run1.json"
            summary_file = tmp / "summary.json"
            summary_file.write_text('{"status": "offline-dry-run"}\n', encoding="utf-8")

            doc = generate_workload(42)
            write_workload(workload_file, doc)
            self.assertEqual(read_workload(workload_file), doc)

            manifest_a = build_manifest(
                experiment_id="m2a-offline-baseline",
                run_id="m2a-dryrun-001",
                trial_index=1,
                git_commit=SAMPLE_COMMIT,
                topology_id=self.topo.topology_id,
                topology_version=self.topo.schema_version,
                topology_path=DIAMOND_PATH,
                workload=doc,
                workload_path=workload_file,
                policy_id="conventional-shortest-path",
                policy_version=1,
                runner="mapleleaf-offline-test",
                config_paths=(DIAMOND_PATH, workload_file),
                artifact_paths=(summary_file,),
                created_at=FIXED_TIMESTAMP,
                notes="M2A offline integration check",
            )
            validate_manifest(manifest_a)
            write_manifest(manifest_file, manifest_a)

            loaded = read_manifest(manifest_file)
            self.assertEqual(loaded, manifest_a)
            self.assertEqual(loaded["topology"]["topology_id"], "diamond-v1")
            self.assertEqual(
                loaded["topology"]["definition_sha256"],
                sha256_file(DIAMOND_PATH),
            )
            self.assertEqual(loaded["workload"]["seed"], 42)
            self.assertEqual(
                loaded["workload"]["document_sha256"],
                sha256_file(workload_file),
            )
            self.assertEqual(len(loaded["artifacts"]), 1)
            self.assertEqual(loaded["artifacts"][0]["media_type"], "application/json")

            # Identical inputs reproduce byte-identical manifest JSON.
            manifest_b = build_manifest(
                experiment_id="m2a-offline-baseline",
                run_id="m2a-dryrun-001",
                trial_index=1,
                git_commit=SAMPLE_COMMIT,
                topology_id=self.topo.topology_id,
                topology_version=self.topo.schema_version,
                topology_path=DIAMOND_PATH,
                workload=generate_workload(42),
                workload_path=workload_file,
                policy_id="conventional-shortest-path",
                policy_version=1,
                runner="mapleleaf-offline-test",
                config_paths=(DIAMOND_PATH, workload_file),
                artifact_paths=(summary_file,),
                created_at=FIXED_TIMESTAMP,
                notes="M2A offline integration check",
            )
            self.assertEqual(
                manifest_json_text(manifest_a),
                manifest_json_text(manifest_b),
            )


if __name__ == "__main__":
    unittest.main()
