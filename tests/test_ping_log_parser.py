"""Regression tests: trial-start estimation from real Linux ``ping -D`` logs.

Figure generation at 5462cd8 failed on the first real Ubuntu artifact
(``artifacts/m2b-run-001/raw/ping.log``) because the parser required the
file's first line to be timestamped, while real ``ping`` output starts with
an untimestamped ``PING ...`` banner.  The log lines below are copied from
that artifact.  Data-layer only: no matplotlib needed.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import comparative_fixtures as fixtures
from visualization import comparative
from visualization.comparative import ComparativeInputError, _first_ping_epoch

#: Head of artifacts/m2b-run-001/raw/ping.log from the Ubuntu experimental PC.
REAL_PING_HEAD = """\
PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.
[1795841364.434773] 64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=25.1 ms
[1795841364.934973] 64 bytes from 10.10.0.2: icmp_seq=2 ttl=64 time=24.6 ms
[1795841365.435779] 64 bytes from 10.10.0.2: icmp_seq=3 ttl=64 time=24.2 ms
[1795841365.936781] 64 bytes from 10.10.0.2: icmp_seq=4 ttl=64 time=24.5 ms
[1795841366.437739] 64 bytes from 10.10.0.2: icmp_seq=5 ttl=64 time=24.4 ms
"""

#: The statistics block Linux ping prints when it is stopped.
PING_TAIL = """\

--- 10.10.0.2 ping statistics ---
120 packets transmitted, 120 received, 0% packet loss, time 59563ms
rtt min/avg/max/mdev = 0.071/12.3/25.1/11.9 ms
"""

REAL_FIRST_EPOCH = 1795841364.434773


class FirstPingEpochTest(unittest.TestCase):
    def _epoch(self, text: str) -> float:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ping.log"
            path.write_text(text, encoding="utf-8")
            return _first_ping_epoch(path)

    def test_real_log_with_banner(self):
        self.assertEqual(self._epoch(REAL_PING_HEAD), REAL_FIRST_EPOCH)

    def test_real_log_with_banner_and_statistics_block(self):
        self.assertEqual(self._epoch(REAL_PING_HEAD + PING_TAIL), REAL_FIRST_EPOCH)

    def test_log_without_banner_still_supported(self):
        body = REAL_PING_HEAD.split("\n", 1)[1]
        self.assertEqual(self._epoch(body), REAL_FIRST_EPOCH)

    def test_blank_and_warning_lines_before_first_measurement(self):
        text = (
            "\nping: Warning: source address might be selected on device other than: h1-eth0\n"
            + REAL_PING_HEAD
        )
        self.assertEqual(self._epoch(text), REAL_FIRST_EPOCH)

    def test_windows_line_endings_and_leading_spaces(self):
        text = REAL_PING_HEAD.replace("\n", "\r\n").replace("[1795841364.434773]", "  [1795841364.434773]", 1)
        self.assertEqual(self._epoch(text), REAL_FIRST_EPOCH)

    def test_timestamped_error_line_counts_as_first_measurement(self):
        text = (
            "PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.\n"
            "[1795841364.100000] From 10.10.0.1 icmp_seq=1 Destination Host Unreachable\n"
            "[1795841364.934973] 64 bytes from 10.10.0.2: icmp_seq=2 ttl=64 time=24.6 ms\n"
        )
        self.assertEqual(self._epoch(text), 1795841364.1)

    def test_integer_epoch(self):
        text = "PING x\n[1795841364] 64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=1.0 ms\n"
        self.assertEqual(self._epoch(text), 1795841364.0)

    def test_log_without_any_timestamp_is_a_clear_error(self):
        for text in ("", "PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.\n",
                     "64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=25.1 ms\n" + PING_TAIL):
            with self.subTest(text=text[:30]):
                with self.assertRaisesRegex(ComparativeInputError, r"ping\.log.*\[epoch\]"):
                    self._epoch(text)

    def test_missing_file_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ComparativeInputError, "cannot read ping.log"):
                _first_ping_epoch(Path(tmp) / "ping.log")


class RealFormatAlignmentTest(unittest.TestCase):
    """A banner must not shift the time base: alignment is preserved."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m33-ping-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.conv, self.react = fixtures.build_standard_inputs(self.root)

    def _add_real_framing(self, run_dir) -> None:
        path = Path(run_dir) / "raw" / "ping.log"
        body = path.read_text(encoding="utf-8")
        path.write_text(
            "PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.\n" + body + PING_TAIL,
            encoding="utf-8",
        )

    def test_banner_does_not_change_any_derived_time(self):
        before = {
            str(run): comparative.load_trial_artifacts(run)
            for run in (*self.conv, *self.react)
        }
        for run in (*self.conv, *self.react):
            self._add_real_framing(run)
        for run in (*self.conv, *self.react):
            after = comparative.load_trial_artifacts(run)
            reference = before[str(run)]
            self.assertEqual(after.run_start_epoch_s, reference.run_start_epoch_s)
            self.assertEqual(after.route_changes, reference.route_changes)
            self.assertEqual(after.route_segments, reference.route_segments)
            self.assertEqual(after.telemetry_errors, reference.telemetry_errors)

    def test_comparison_loads_with_real_framing_on_every_trial(self):
        for run in (*self.conv, *self.react):
            self._add_real_framing(run)
        dataset = comparative.load_comparison(self.conv, self.react)
        self.assertEqual(dataset.issues, ())
        first = dataset.trials[comparative.POLICY_REACTIVE][0]
        self.assertTrue(first.route_changes)
        self.assertEqual(first.route_changes[0].elapsed_s, 45.0)
        self.assertTrue(all(e.classification == "teardown" for e in first.telemetry_errors))


class LegacyConventionalSummaryTest(unittest.TestCase):
    """The M2B trials were recorded before summary.policy_execution existed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="m33-legacy-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.conv, self.react = fixtures.build_standard_inputs(self.root)

    def _edit_summary(self, run_dir, mutate) -> None:
        path = Path(run_dir) / "summary.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        mutate(document)
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def test_conventional_summary_without_block_is_verified_from_counters(self):
        for run in self.conv:
            self._edit_summary(run, lambda d: d.pop("policy_execution"))
        dataset = comparative.load_comparison(self.conv, self.react)
        self.assertEqual(dataset.issues, ())
        for trial in dataset.trials[comparative.POLICY_CONVENTIONAL]:
            self.assertTrue(trial.execution_verified)
            self.assertEqual(trial.execution_verified_source, "controller-counters")
            self.assertTrue(
                any(trial.run_id in note and "policy_execution" in note for note in dataset.notes)
            )
        for trial in dataset.trials[comparative.POLICY_REACTIVE]:
            self.assertEqual(trial.execution_verified_source, "summary")

    def test_legacy_conventional_with_mid_trial_rule_change_is_an_issue(self):
        def mutate(document):
            document.pop("policy_execution")
            document["controller"]["mid_trial_rule_changes"] = 2
            document["controller"]["total_rule_changes"] += 2

        self._edit_summary(self.conv[0], mutate)
        dataset = comparative.load_comparison(self.conv, self.react)
        self.assertTrue(any("execution not verified" in issue for issue in dataset.issues))

    def test_reactive_summary_without_block_stays_unverified(self):
        self._edit_summary(self.react[0], lambda d: d.pop("policy_execution"))
        dataset = comparative.load_comparison(self.conv, self.react)
        self.assertTrue(any("execution not verified" in issue for issue in dataset.issues))


if __name__ == "__main__":
    unittest.main()
