"""Check the readiness audit against the real runner's mocked artifacts."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf.measurement_audit import audit_trial
from mapleleaf.runner import OfflineMockBackend, run_experiment
from mapleleaf.topology import load_topology
from test_runner import FakeClock, FakeSleeper

REPO = Path(__file__).resolve().parents[1]
TOPOLOGY = REPO / "scenarios" / "diamond-v1.json"


class AuditM5BRunnerTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.run_dir = Path(temp) / "run"
        clock = FakeClock()
        run_experiment(
            topology_path=str(TOPOLOGY), seed=42, experiment_id="m5b-audit",
            run_id="audit-test", trial_index=1, output_dir=str(self.run_dir),
            backend=OfflineMockBackend(), execution_mode="offline-dry-run",
            git_commit="a" * 40, git_dirty=False, clock=clock, sleeper=FakeSleeper(clock),
        )

    def test_offline_runner_output_has_verified_checks_but_fails_readiness(self):
        command = [sys.executable, "-B", "scripts/audit_m5b.py", str(self.run_dir)]
        result = subprocess.run(command, cwd=REPO, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ready"])
        trial, = report["trials"]
        self.assertEqual(trial["source_execution_mode"], "offline-dry-run")
        self.assertFalse(trial["ready"])
        for key in ("manifest", "trial", "link_counters", "goodput", "packet_loss",
                    "route_changes", "flow_mods"):
            with self.subTest(check=key):
                self.assertEqual(trial["checks"][key]["status"], "verified")
        self.assertEqual(trial["checks"]["rtt"]["status"], "unverified")
        self.assertEqual(trial["checks"]["packet_reordering"]["status"], "unavailable")

    def test_manifest_verification_follows_a_copy_and_detects_tampering(self):
        copy = self.run_dir.with_name("copied-run")
        shutil.copytree(self.run_dir, copy)
        topology = load_topology(TOPOLOGY)
        self.assertEqual(audit_trial(copy, topology)["checks"]["manifest"]["status"], "verified")
        with (copy / "route_plan.json").open("a", encoding="utf-8") as stream:
            stream.write("\n")
        check = audit_trial(copy, topology)["checks"]["manifest"]
        self.assertEqual(check["status"], "invalid")
        self.assertIn("fingerprint mismatch", check["detail"])
