"""Exercise the M5A offline command at its public entry point."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import comparative_fixtures as fixtures

REPO = Path(__file__).resolve().parents[1]


class RunM5ATest(unittest.TestCase):
    def _run(self, *paths: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "scripts/run_m5a.py", *map(str, paths)],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_historical_fixture_outputs_both_arms_reproducibly(self):
        with tempfile.TemporaryDirectory() as tmp:
            trial = fixtures.build_run_dir(tmp, policy_id="conventional-shortest-path", run_id="a")
            first = self._run(trial)
            second = self._run(trial)

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        result = json.loads(first.stdout)
        self.assertEqual(result["execution_mode"], "offline-replay")
        self.assertEqual(result["evidence_kind"], "simulated")
        self.assertEqual([row["policy_id"] for row in result["evaluations"]],
                         ["adaptiveflow-r1", "adaptiveflow-r1-no-forecast"])

    def test_invalid_trial_reports_error_without_partial_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trial = fixtures.build_run_dir(root, policy_id="conventional-shortest-path", run_id="a")
            missing = root / "missing"
            result = self._run(trial, missing)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(str(missing), result.stderr)
