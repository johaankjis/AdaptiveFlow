"""Check M5C arm identity and the mocked runner boundary."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adaptiveflow.integration import POLICY_IDS, evaluate_artifact
from adaptiveflow.m4c import PROTOCOL
from mapleleaf import runner
from mapleleaf.emulation_contracts import ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE
from mapleleaf.measurement_audit import audit_trial
from mapleleaf.topology import load_topology
from test_m5c_measurement_evidence import (
    EXPECTED_TRANSITION_IDS, REQUIRED_QUEUE_IDS, WORKLOAD, _synthetic_capture,
)
from test_runner import DIAMOND_PATH, FakeBackend, FakeClock, FakeSleeper, SAMPLE_COMMIT

BASELINE_IDS = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)


class M5CIntegrationTest(unittest.TestCase):
    def _run(self, directory: Path, backend: FakeBackend, policy_id: str):
        clock = FakeClock()
        return runner.run_experiment(
            topology_path=str(DIAMOND_PATH), seed=42, experiment_id="m5c-mock",
            run_id=directory.name, trial_index=1, output_dir=directory, backend=backend,
            execution_mode="offline-dry-run", routing_policy=policy_id,
            git_commit=SAMPLE_COMMIT, git_dirty=False, clock=clock, sleeper=FakeSleeper(clock),
        )

    def test_baselines_and_replay_keep_four_registered_identities(self):
        topology = load_topology(DIAMOND_PATH)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for policy_id, arm in zip(BASELINE_IDS, PROTOCOL["arms"][:2], strict=True):
                with self.subTest(arm=arm):
                    backend = FakeBackend()
                    path = root / arm
                    result = self._run(path, backend, policy_id)
                    audit = audit_trial(path, topology)
                    self.assertEqual(backend.routing_policy, policy_id)
                    self.assertEqual(result["summary"]["policy_id"], policy_id)
                    self.assertEqual(audit["policy_id"], policy_id)
                    self.assertEqual(audit["registered_arm"], arm)
                    self.assertFalse(audit["ready"])
                    self.assertEqual(backend.stop_calls, 1)
                    self.assertEqual(result["teardown"]["leftover_bridges"], [])
                    self.assertEqual(result["teardown"]["leftover_interfaces"], [])

            arms = list(PROTOCOL["arms"][:2])
            for policy_id in POLICY_IDS:
                evaluation = evaluate_artifact(policy_id, topology, root / "conventional")
                self.assertEqual(evaluation["source"]["policy_id"], ROUTING_POLICY_CONVENTIONAL)
                self.assertEqual(evaluation["policy_id"], policy_id)
                self.assertEqual(evaluation["evidence_kind"], "simulated")
                arms.append(evaluation["policy_id"])
            self.assertEqual(arms, PROTOCOL["arms"])

    def test_failed_mocked_trial_tears_down_and_has_no_verified_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "counter-failure"
            backend = FakeBackend(fail_at=("read_link_counters",))
            with self.assertRaisesRegex(RuntimeError, "injected counter failure"):
                self._run(path, backend, ROUTING_POLICY_CONVENTIONAL)
            self.assertEqual(backend.stop_calls, 1)
            self.assertTrue((path / "raw" / "controller_events.jsonl").is_file())
            self.assertFalse((path / "summary.json").exists())
            report = audit_trial(path, load_topology(DIAMOND_PATH))
            self.assertEqual(report["checks"]["trial"]["status"], "missing")
            self.assertFalse(report["ready"])

    def test_unregistered_summary_policy_cannot_pass_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "unknown-arm"
            self._run(path, FakeBackend(), ROUTING_POLICY_CONVENTIONAL)
            summary_path = path / "summary.json"
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            summary["policy_id"] = "unregistered"
            summary_path.write_text(json.dumps(summary), encoding="utf-8")
            report = audit_trial(path, load_topology(DIAMOND_PATH))
            self.assertIsNone(report["registered_arm"])
            self.assertEqual(report["checks"]["trial"]["status"], "invalid")
            self.assertFalse(report["ready"])

    def test_synthetic_capture_cli_validates_without_creating_measurement_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture = root / "capture.json"
            workload = root / "workload.json"
            workload.write_text(json.dumps(WORKLOAD), encoding="utf-8")
            payload = _synthetic_capture()
            capture.write_text(json.dumps(payload), encoding="utf-8")
            command = [sys.executable, "-B", "scripts/validate_m5c_capture.py", str(capture),
                       "--workload", str(workload)]
            for queue_id in REQUIRED_QUEUE_IDS:
                command.extend(("--queue-id", queue_id))
            for transition_id in EXPECTED_TRANSITION_IDS:
                command.extend(("--transition-id", transition_id))
            result = subprocess.run(command, cwd=DIAMOND_PATH.parents[1], capture_output=True,
                                    text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["metrics_label"], "synthetic")
            payload["capture_kind"] = "live-mininet"
            capture.write_text(json.dumps(payload), encoding="utf-8")
            invalid = subprocess.run(command, cwd=DIAMOND_PATH.parents[1], capture_output=True,
                                     text=True, check=False)
            self.assertEqual(invalid.returncode, 2, invalid.stderr)
            self.assertEqual(invalid.stdout, "")
            self.assertIn("synthetic", invalid.stderr)
