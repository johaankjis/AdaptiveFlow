"""Regression tests for the M5F independent-review findings.

1. Offline mock summaries must not depend on how the interpreter's
   built-in ``sum`` adds floats.  Python 3.12+ uses compensated (Neumaier)
   summation; Python <= 3.11 adds left to right.  Before the fix,
   ``adaptiveflow.simulator`` used the built-in ``sum`` for its float
   totals, so 32 of 480 mock ``summary.json`` files (seeds 3001-3040, all
   arms, both topologies, both execution paths) differed between Python
   3.11 and 3.14, for example conventional-shortest-path, seed 3006,
   diamond-v1.
2. The HTB class rate in ``tc -j class show`` JSON is the class object's
   top-level ``rate`` in BYTES per second (iproute2 ``tc/tc_class.c`` prints
   the HTB class options directly into the class object, and
   ``lib/json_print.c`` ``print_color_rate`` emits the kernel rate unchanged
   in JSON mode; only the text form converts to bits).  The collector must
   convert it to bit/s and must not accept a non-iproute2 ``options.rate``.

Everything here is offline: temporary directories and synthetic JSON.
"""

from __future__ import annotations

import builtins
import copy
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from adaptiveflow import simulator  # noqa: E402
from adaptiveflow.mock_experiment import run_mock_experiment  # noqa: E402
from mapleleaf import measurement_collection  # noqa: E402
from test_m5e_measurement import (  # noqa: E402
    ANCHOR_MONOTONIC_S,
    neumaier_float_sum,
)
from test_m5f_measurement import _tc_qdisc_json_array  # noqa: E402

DIAMOND = REPO / "scenarios" / "diamond-v1.json"
BALANCED = REPO / "protocol" / "m4c" / "diamond-balanced-v1.json"

_ORIGINAL_SUM = builtins.sum


def _has_float(items, start) -> bool:
    return isinstance(start, float) or any(isinstance(item, float) for item in items)


def _plain_builtin(iterable, start=0):
    """The built-in ``sum`` of Python <= 3.11 (left to right)."""
    items = list(iterable)
    if not _has_float(items, start):
        return _ORIGINAL_SUM(items, start)
    total = start
    for item in items:
        total = total + item
    return total


def _neumaier_builtin(iterable, start=0):
    """The built-in ``sum`` of Python >= 3.12 for floats (Neumaier)."""
    items = list(iterable)
    if not _has_float(items, start):
        return _ORIGINAL_SUM(items, start)
    return neumaier_float_sum(items, start=float(start))


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


class MockSummaryCrossVersionTest(unittest.TestCase):
    """Mock run documents are identical under both float-summation semantics."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m5f-review-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _run(self, semantics, replacement, arm, seed, topology, path):
        out = self.tmp / semantics / f"{arm}-{seed}-{topology.stem}-{path}"
        with mock.patch.object(builtins, "sum", replacement):
            run_mock_experiment(arm, seed=seed, topology_path=topology,
                                output_dir=out, execution_path=path)
        return _tree_digest(out)

    def test_precondition_seed_3006_separates_the_two_summation_semantics(self):
        """Test-sensitivity guard: this case's totals differ in the last bit.

        If plain and Neumaier summation ever agreed on these rates, the
        byte-identity test below could not detect a regression.
        """
        from adaptiveflow.queueing import QueueingNetwork
        from adaptiveflow.policies import ConventionalPolicy
        from mapleleaf.topology import load_topology
        from mapleleaf.workload import generate_workload
        import adaptiveflow.mock_experiment as mock_experiment

        topology = load_topology(DIAMOND)
        workload = generate_workload(3006)
        demand, phases = mock_experiment._demand(workload, 0.5)
        network = QueueingNetwork(topology)
        result = simulator.simulate(network, ConventionalPolicy(network), demand, dt_s=0.5,
                                    switch_outage_s=0.0, measurement_noise=0.0, seed=0)
        plain = simulator.summarize(result, network, phases=phases,
                                    sum_rates=simulator.plain_sum)
        compensated = simulator.summarize(result, network, phases=phases,
                                          sum_rates=neumaier_float_sum)
        self.assertNotEqual(
            json.dumps(plain, sort_keys=True), json.dumps(compensated, sort_keys=True),
            "Test-sensitivity precondition failed: seed 3006 no longer separates "
            "plain from Neumaier summation, so pick another witness seed.",
        )

    def test_mock_documents_do_not_depend_on_builtin_sum(self):
        cases = (
            ("conventional-shortest-path", 3006, DIAMOND, "policy"),
            ("reactive-congestion-v1", 3006, DIAMOND, "policy"),
            # Exercises the summary means (mean_dwell_s, demand-weighted
            # queue delay): with those on the built-in sum, this run's
            # summary differs between Python 3.11 and 3.14.
            ("reactive-congestion-v1", 3003, DIAMOND, "policy"),
            ("adaptiveflow-r1", 3006, BALANCED, "forwarding-engine"),
            ("adaptiveflow-r1-no-forecast", 3001, DIAMOND, "forwarding-engine"),
        )
        for arm, seed, topology, path in cases:
            with self.subTest(arm=arm, seed=seed, topology=topology.stem, path=path):
                plain = self._run("plain", _plain_builtin, arm, seed, topology, path)
                compensated = self._run("neumaier", _neumaier_builtin, arm, seed,
                                        topology, path)
                self.assertEqual(plain, compensated)

    def test_plain_sum_reproduces_the_python_311_builtin(self):
        self.assertEqual(simulator.plain_sum([]), 0)
        self.assertIsInstance(simulator.plain_sum([]), int)
        self.assertIsInstance(simulator.plain_sum([1, 2, 3]), int)
        self.assertEqual(simulator.plain_sum([1e16, 1.0, -1e16]), 0.0)
        losses = [12.003641, 12.000443, 12.002601, 12.001638]
        self.assertEqual(simulator.plain_sum(losses), _plain_builtin(losses))
        self.assertEqual(simulator.plain_sum(losses), 48.008323)

    def test_summarize_defaults_to_the_order_defined_sum(self):
        import inspect

        default = inspect.signature(simulator.summarize).parameters["sum_rates"].default
        self.assertIs(default, simulator.plain_sum)


class HtbClassRateUnitTest(unittest.TestCase):
    """iproute2 JSON: HTB class ``rate`` is top-level and in bytes per second."""

    @staticmethod
    def _parse(entries):
        return measurement_collection.parse_qdisc_json_snapshots(
            f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries))

    def test_top_level_rate_in_bytes_per_second_becomes_bit_per_second(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        self.assertEqual(entries[2]["rate"], 1_250_000)
        self.assertNotIn("options", entries[2])
        (snapshot,) = self._parse(entries)
        self.assertEqual(snapshot["htb_rate_bps"], 10_000_000)

    def test_rate_is_converted_exactly(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        entries[2]["rate"] = 1_234_567
        (snapshot,) = self._parse(entries)
        self.assertEqual(snapshot["htb_rate_bps"], 9_876_536)
        self.assertIsInstance(snapshot["htb_rate_bps"], int)

    def test_non_iproute2_options_rate_is_rejected_not_guessed(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        rate = entries[2].pop("rate")
        entries[2]["options"] = {"rate": rate * 8}
        with self.assertRaises(ValueError) as caught:
            self._parse(entries)
        message = str(caught.exception)
        self.assertIn("no top-level 'rate'", message)
        self.assertIn("options.rate instead", message)

    def test_fractional_or_negative_rate_is_rejected(self):
        for bad in (1.5, -1, 0, "1250000"):
            entries = copy.deepcopy(_tc_qdisc_json_array("s2-s4-egress", 10))
            entries[2]["rate"] = bad
            with self.subTest(rate=bad), self.assertRaises(ValueError):
                self._parse(entries)


if __name__ == "__main__":
    unittest.main()
