"""Regression tests for the M6A.1 independent-review findings (manager fixes).

1. Amendment section 1.1(2) makes the queue configuration a hard-stop check:
   every planned egress queue must report the HTB rate of its link and a
   netem limit of 1000 packets.  The capture plan now carries the expected
   values (``queue_expectations``) and the collector blocks on any mismatch.
2. ``--authorized-by`` is refused for non-pilot validation runs, so a
   validation manifest can never name an approver.

Offline only: synthetic fixtures, the offline mock backend and temporary
directories.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from adaptiveflow.block_runner import BlockRefusal, check_purpose  # noqa: E402
from mapleleaf import capture_writer  # noqa: E402
from mapleleaf.measurement_collection import collect_capture, parse_capture_plan  # noqa: E402
from mapleleaf.mininet_adapter import build_route_plan  # noqa: E402
from mapleleaf.topology import load_topology  # noqa: E402

FIXTURE = TESTS_DIR / "fixtures" / "m6a1_capture" / "live-run-002"
DIAMOND = REPO / "scenarios" / "diamond-v1.json"
BALANCED = REPO / "protocol" / "m4c" / "diamond-balanced-v1.json"


class QueueExpectationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m6a1-review-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def copy(self) -> Path:
        run = self.tmp / FIXTURE.name
        shutil.copytree(FIXTURE, run)
        return run

    def _collect(self, run):
        return collect_capture(run, source_execution_mode="live-mininet")

    def _rewrite_rate(self, run: Path, queue_id: str, *, rate=None, limit=None):
        path = run / "capture" / f"qdisc_{queue_id}.json"
        text = path.read_text(encoding="utf-8")
        out = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") or stripped.startswith("{"):
                document = json.loads(stripped)
                items = document if isinstance(document, list) else [document]
                for item in items:
                    if rate is not None and item.get("class") == "htb":
                        item["rate"] = rate
                    if limit is not None and item.get("kind") == "netem":
                        item["options"]["limit"] = limit
                line = json.dumps(document)
            out.append(line)
        path.write_text("\n".join(out) + "\n", encoding="utf-8")

    def test_the_committed_fixture_matches_its_expectations(self):
        report = self._collect(self.copy())
        self.assertTrue(report["ready"], report["reasons"])

    def test_wrong_htb_rate_blocks(self):
        run = self.copy()
        self._rewrite_rate(run, "s2-s4-egress", rate=125_000)   # 1 Mbit/s, not 10
        report = self._collect(run)
        self.assertFalse(report["ready"])
        text = "\n".join(report["reasons"])
        self.assertIn("queue configuration does not match the plan", text)
        self.assertIn("1000000", text)
        self.assertIn("1.1(2)", text)

    def test_wrong_netem_limit_blocks(self):
        run = self.copy()
        self._rewrite_rate(run, "s3-s4-egress", limit=500)
        report = self._collect(run)
        self.assertFalse(report["ready"])
        self.assertIn("netem limit [500]", "\n".join(report["reasons"]))

    def test_an_m6a1_plan_without_expectations_blocks(self):
        run = self.copy()
        plan_path = run / "capture" / "capture_plan.json"
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        del plan["queue_expectations"]
        plan_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n",
                             encoding="utf-8")
        report = self._collect(run)
        self.assertFalse(report["ready"])
        self.assertIn("no queue_expectations entry", "\n".join(report["reasons"]))

    def test_malformed_expectations_are_rejected(self):
        base = json.loads((FIXTURE / "capture" / "capture_plan.json").read_text())
        for bad in ({"s2-s4-egress": {"htb_rate_bps": 10_000_000, "netem_limit_packets": 1000}},
                    {q: {"htb_rate_bps": 0, "netem_limit_packets": 1000}
                     for q in base["queue_ids"]},
                    {q: {"htb_rate_bps": 1.5, "netem_limit_packets": 1000}
                     for q in base["queue_ids"]},
                    {q: {"htb_rate_bps": 10} for q in base["queue_ids"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_capture_plan({**base, "queue_expectations": bad})

    def test_planned_expectations_follow_the_topology(self):
        expected = {
            DIAMOND: {"s2-s4-egress": 10_000_000, "s3-s4-egress": 100_000_000},
            BALANCED: {"s2-s4-egress": 10_000_000, "s3-s4-egress": 10_000_000},
        }
        for topology, rates in expected.items():
            with self.subTest(topology=topology.name):
                plan = build_route_plan(load_topology(topology))
                self.assertEqual(
                    capture_writer.planned_queue_expectations(plan),
                    {q: {"htb_rate_bps": r, "netem_limit_packets": 1000}
                     for q, r in rates.items()})

    def test_offline_runner_writes_the_expectations(self):
        sys.path.insert(0, str(REPO / "scripts"))
        import run_m6a_trial

        for topology in (DIAMOND, BALANCED):
            with self.subTest(topology=topology.name):
                run = self.tmp / topology.stem
                code = run_m6a_trial.main([
                    "--arm", "conventional-shortest-path", "--seed", "9005",
                    "--topology", str(topology), "--output-dir", str(run),
                    "--mode", "offline"])
                self.assertEqual(code, 0)
                plan = parse_capture_plan(run / "capture" / "capture_plan.json")
                route_plan = build_route_plan(load_topology(topology))
                self.assertEqual(plan["queue_expectations"],
                                 capture_writer.planned_queue_expectations(route_plan))
                report = collect_capture(run, source_execution_mode="offline-dry-run")
                self.assertTrue(report["ready"], report["reasons"])


class ValidationApproverTest(unittest.TestCase):
    def test_validation_refuses_an_approver(self):
        for mode in ("offline", "live"):
            with self.subTest(mode=mode), self.assertRaises(BlockRefusal):
                check_purpose(purpose="non-pilot-validation", seed=9001, mode=mode, authorized_by="Johaan")

    def test_validation_without_an_approver_is_accepted(self):
        check_purpose(purpose="non-pilot-validation", seed=9001, mode="offline", authorized_by=None)

    def test_pilot_still_requires_an_approver(self):
        with self.assertRaises(BlockRefusal):
            check_purpose(purpose="pilot", seed=3001, mode="live", authorized_by=None)
        check_purpose(purpose="pilot", seed=3001, mode="live", authorized_by="Johaan")


if __name__ == "__main__":
    unittest.main()
