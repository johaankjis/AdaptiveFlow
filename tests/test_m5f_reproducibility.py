"""M5F: numerical reproducibility and cross-version protocol checks (worker C).

Regression suite pinning the M5F numerical reproducibility contract:

* **Three distinct summation semantics.** Plain left-to-right binary64
  addition (Python <= 3.11 built-in ``sum``), Neumaier compensated summation
  (CPython 3.12+ built-in ``sum``), and Shewchuk's exact-rounded
  :func:`math.fsum` are distinct algorithms that can return three different
  floats on the same input.
* **Order-defined production helper.** :func:`mapleleaf.numeric.sequential_float_sum`
  reproduces Python <= 3.11 plain left-to-right binary64 addition on every
  Python interpreter and keeps ``mapleleaf`` isolated from ``adaptiveflow``.
* **Production serialization sites.** Every production float-summation site
  that feeds a serialized or hashed artifact --
  ``mapleleaf.measurement_collection._phase_probe_summary``,
  ``mapleleaf.measurement_evidence._validate_probe_summary``,
  ``mapleleaf.metrics._rtt_stats``, and
  ``mapleleaf.runner.run_experiment`` / ``_mock_ping_text`` -- returns the
  exact plain left-to-right value regardless of whether ``builtins.sum`` uses
  plain, Neumaier, or ``math.fsum`` semantics, leaving Python 3.11 outputs
  bit-for-bit unchanged while eliminating Python 3.12+ ULP drift.
* **Frozen protocol predictions.** Both ``protocol/m4c/predictions.json`` and
  ``protocol/m4c/predictions-reserve-3021-3040.json`` reproduce byte-for-byte
  with their pinned SHA-256 digests.

All tests are strictly offline (standard library only; no Mininet, OVS,
controller, or network access; temporary directories only).
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import json
import math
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

from adaptiveflow import m4c, reserve_companion  # noqa: E402
from mapleleaf import (  # noqa: E402
    measurement_collection,
    measurement_evidence,
    metrics,
    numeric,
    runner,
)
from mapleleaf.numeric import sequential_float_sum  # noqa: E402
from test_m5e_measurement import (  # noqa: E402
    FIXTURE_MARKER_REL,
    FIXTURE_RUN_DIR,
    neumaier_float_sum,
)

DIAMOND_PATH = REPO / "scenarios" / "diamond-v1.json"
ORIGINAL_PREDICTIONS_PATH = REPO / "protocol" / "m4c" / "predictions.json"
RESERVE_PREDICTIONS_PATH = REPO / "protocol" / "m4c" / "predictions-reserve-3021-3040.json"
ORIGINAL_PREDICTIONS_SHA256 = (
    "34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8"
)
RESERVE_PREDICTIONS_SHA256 = (
    "e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2"
)

#: Three-scale witness that separates all three algorithms:
#: plain left-to-right -> -1e50, Neumaier -> 0.0, math.fsum -> 1.0.
THREE_ALGORITHM_WITNESS = (1e100, 1e50, 1.0, -1e100, -1e50)

#: Four realistic 3-decimal ping RTTs (ms) where plain/4 differs in 1 ULP
#: from both Neumaier/4 and math.fsum/4.
RTT_WITNESS_MS = (1.001, 1.003, 2.003, 2.007)

#: Four realistic UDP flow goodputs (bit/s) where plain differs in 1 ULP from
#: both Neumaier and math.fsum.
GOODPUT_WITNESS_BPS = (2_500_000.4, 2_500_000.2, 2_500_000.3, 2_500_000.4)

#: The committed fixture's four congested flow losses (%) where plain/4
#: differs in 1 ULP from both Neumaier/4 and math.fsum/4.
LOSS_WITNESS_PCT = (12.003641, 12.000443, 12.002601, 12.001638)

SUM_SEMANTICS = ("plain", "neumaier", "fsum")


def _plain_builtin_sum(original_sum):
    def _sum(iterable, start=0):
        items = list(iterable)
        if not (isinstance(start, float) or any(isinstance(x, float) for x in items)):
            return original_sum(items, start)
        total = start
        for item in items:
            total = total + item
        return total

    return _sum


def _neumaier_builtin_sum(original_sum):
    def _sum(iterable, start=0):
        items = list(iterable)
        if not (isinstance(start, float) or any(isinstance(x, float) for x in items)):
            return original_sum(items, start)
        return neumaier_float_sum(items, start=float(start))

    return _sum


def _fsum_builtin_sum(original_sum):
    def _sum(iterable, start=0):
        items = list(iterable)
        if not (isinstance(start, float) or any(isinstance(x, float) for x in items)):
            return original_sum(items, start)
        return math.fsum([start, *items])

    return _sum


@contextlib.contextmanager
def patch_builtin_sum(semantics: str):
    """Patch ``builtins.sum`` with the requested float-summation semantics."""
    original_sum = builtins.sum
    factories = {
        "plain": _plain_builtin_sum,
        "neumaier": _neumaier_builtin_sum,
        "fsum": _fsum_builtin_sum,
    }
    if semantics not in factories:
        raise ValueError(f"unknown semantics {semantics!r}")
    with mock.patch.object(builtins, "sum", factories[semantics](original_sum)):
        yield


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 1. Summation semantics and mapleleaf.numeric helper
# ---------------------------------------------------------------------------


class SummationAlgorithmsTest(unittest.TestCase):
    """Plain, Neumaier (Python 3.12+ sum), and math.fsum are three distinct algorithms."""

    def test_three_algorithms_produce_three_distinct_results(self):
        plain = sequential_float_sum(THREE_ALGORITHM_WITNESS)
        neumaier = neumaier_float_sum(THREE_ALGORITHM_WITNESS)
        exact = math.fsum(THREE_ALGORITHM_WITNESS)
        self.assertEqual(plain, -1e50)
        self.assertEqual(neumaier, 0.0)
        self.assertEqual(exact, 1.0)
        self.assertEqual(len({plain, neumaier, exact}), 3)

    def test_interpreter_builtin_sum_matches_documented_algorithm(self):
        native = sum(THREE_ALGORITHM_WITNESS)
        if sys.version_info >= (3, 12):
            self.assertEqual(
                native,
                neumaier_float_sum(THREE_ALGORITHM_WITNESS),
                "CPython 3.12+ built-in sum must match the Neumaier reference.",
            )
            self.assertNotEqual(
                native,
                math.fsum(THREE_ALGORITHM_WITNESS),
                "CPython 3.12+ built-in sum is Neumaier, not Shewchuk math.fsum.",
            )
        else:
            self.assertEqual(
                native,
                sequential_float_sum(THREE_ALGORITHM_WITNESS),
                "Python <= 3.11 built-in sum must match plain left-to-right summation.",
            )

    def test_sequential_float_sum_properties_and_independence_from_builtin_sum(self):
        self.assertEqual(sequential_float_sum([]), 0.0)
        self.assertIsInstance(sequential_float_sum([]), float)
        self.assertEqual(sequential_float_sum(iter([1, 2, 3])), 6.0)
        self.assertIsInstance(sequential_float_sum([1, 2]), float)
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    self.assertEqual(sequential_float_sum(LOSS_WITNESS_PCT), 48.008323)
                    self.assertEqual(
                        sequential_float_sum(THREE_ALGORITHM_WITNESS), -1e50
                    )

    def test_numeric_module_preserves_mapleleaf_isolation(self):
        source = Path(numeric.__file__).read_text(encoding="utf-8")
        self.assertNotIn("adaptiveflow", source.lower())


# ---------------------------------------------------------------------------
# 2. Collector and validator probe_rtt_by_phase reproducibility
# ---------------------------------------------------------------------------


class CollectorAndValidatorReproducibilityTest(unittest.TestCase):
    """Collector and validator share sequential_float_sum across interpreters."""

    def test_committed_fixture_capture_is_byte_identical_across_sum_semantics(self):
        # Precondition (test-sensitivity guard): on the committed fixture's
        # 40 uncongested probe replies (each 1.0 ms), summing rtt / 40
        # separates plain left-to-right (1.0000000000000004) from both
        # Neumaier (1.0) and math.fsum (1.0).  Before M5F worker C,
        # collect_capture produced different capture JSON bytes on Python
        # 3.11 vs Python 3.14 on this very fixture.
        terms = [1.0 / 40] * 40
        expected_uncongested_mean = sequential_float_sum(terms)
        self.assertNotEqual(
            neumaier_float_sum(terms),
            expected_uncongested_mean,
            "Test-sensitivity precondition failed: 40 copies of 1.0/40 no "
            "longer distinguish Neumaier from plain left-to-right summation.",
        )
        self.assertNotEqual(
            math.fsum(terms),
            expected_uncongested_mean,
            "Test-sensitivity precondition failed: 40 copies of 1.0/40 no "
            "longer distinguish math.fsum from plain left-to-right summation.",
        )
        self.assertEqual(expected_uncongested_mean, 1.0000000000000004)

        payloads: dict[str, str] = {}
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    report = measurement_collection.collect_capture(
                        FIXTURE_RUN_DIR, source_execution_mode="live-mininet"
                    )
                self.assertTrue(report["ready"], report["reasons"])
                capture = report["capture"]
                # Preserve worker B's v2 schema and synthetic fixture provenance.
                self.assertEqual(capture["schema"], "mapleleaf.instrumentation-capture-v2")
                self.assertEqual(capture["capture_kind"], "synthetic")
                self.assertEqual(capture["fixture_marker"], FIXTURE_MARKER_REL)
                self.assertEqual(
                    capture["probe_rtt_by_phase"]["uncongested"]["rtt_mean_ms"],
                    expected_uncongested_mean,
                )
                payloads[semantics] = json.dumps(capture, sort_keys=True)

        self.assertEqual(payloads["neumaier"], payloads["plain"])
        self.assertEqual(payloads["fsum"], payloads["plain"])

    def test_validator_probe_mean_uses_sequential_float_sum_across_semantics(self):
        phases = [{"phase_id": "uncongested", "start_s": 10.0, "end_s": 30.0}]
        rtts = [1.0] * 40
        per_phase = {"uncongested": rtts}
        expected_mean = sequential_float_sum(rtt / len(rtts) for rtt in rtts)
        self.assertEqual(expected_mean, 1.0000000000000004)
        # Precondition: confirm plain differs from Neumaier/fsum on this input.
        self.assertNotEqual(
            neumaier_float_sum(rtt / len(rtts) for rtt in rtts),
            expected_mean,
            "Test-sensitivity precondition failed for validator probe mean.",
        )

        # Accepted when matching exact sequential_float_sum (and within math.isclose).
        for semantics in SUM_SEMANTICS:
            with self.subTest(check="accept", sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    measurement_evidence._validate_probe_summary(
                        phases,
                        per_phase,
                        {
                            "uncongested": {
                                "sample_count": 40,
                                "rtt_mean_ms": expected_mean,
                                "rtt_p95_ms": 1.0,
                            }
                        },
                    )
                    # External document rounded to 1.0 is still accepted by
                    # math.isclose(rel_tol=1e-9, abs_tol=1e-9).
                    measurement_evidence._validate_probe_summary(
                        phases,
                        per_phase,
                        {
                            "uncongested": {
                                "sample_count": 40,
                                "rtt_mean_ms": 1.0,
                                "rtt_p95_ms": 1.0,
                            }
                        },
                    )

        # On mismatch, the validator's recomputed mean in the error message
        # must be identical across all three patched builtin sum semantics.
        messages: dict[str, str] = {}
        for semantics in SUM_SEMANTICS:
            with self.subTest(check="recomputed_value", sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    with self.assertRaises(
                        measurement_evidence.CaptureValidationError
                    ) as caught:
                        measurement_evidence._validate_probe_summary(
                            phases,
                            per_phase,
                            {
                                "uncongested": {
                                    "sample_count": 40,
                                    "rtt_mean_ms": 99.0,
                                    "rtt_p95_ms": 1.0,
                                }
                            },
                        )
                messages[semantics] = str(caught.exception)
                self.assertIn(f"({expected_mean})", messages[semantics])
        self.assertEqual(messages["neumaier"], messages["plain"])
        self.assertEqual(messages["fsum"], messages["plain"])

    def test_collector_probe_summary_matches_python_311_plain_order(self):
        phases = [{"phase_id": "p", "start_s": 0.0, "end_s": 10.0}]
        anchor = {"wall_time_s": 1000.0, "monotonic_s": 50.0}
        observations = [
            {"wall_time_s": 1000.0 + i * 0.5, "rtt_ms": rtt}
            for i, rtt in enumerate(RTT_WITNESS_MS)
        ]
        summary = measurement_collection._phase_probe_summary(
            phases, anchor, observations
        )
        expected = sequential_float_sum(
            rtt / len(RTT_WITNESS_MS) for rtt in RTT_WITNESS_MS
        )
        self.assertEqual(summary["p"]["rtt_mean_ms"], expected)
        if sys.version_info < (3, 12):
            self.assertEqual(
                summary["p"]["rtt_mean_ms"],
                sum(rtt / len(RTT_WITNESS_MS) for rtt in RTT_WITNESS_MS),
            )


# ---------------------------------------------------------------------------
# 3. metrics._rtt_stats / parse_ping_output reproducibility
# ---------------------------------------------------------------------------


class MetricsRttStatsReproducibilityTest(unittest.TestCase):
    """Ping RTT averages are independent of built-in sum semantics."""

    @staticmethod
    def _ping_text_from_rtts(rtts, *, with_duplicate: bool = False) -> str:
        lines = ["PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data."]
        for idx, rtt in enumerate(rtts, start=1):
            lines.append(
                f"64 bytes from 10.10.0.2: icmp_seq={idx} ttl=64 time={rtt:.3f} ms"
            )
            if with_duplicate and idx == 1:
                lines.append(
                    "64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=99.999 ms (DUP!)"
                )
        lines.append("--- 10.10.0.2 ping statistics ---")
        lines.append(
            f"{len(rtts)} packets transmitted, {len(rtts)} received, 0% packet loss"
        )
        return "\n".join(lines) + "\n"

    def test_parse_ping_output_rtt_avg_is_invariant_across_sum_semantics(self):
        expected_avg = sequential_float_sum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS)
        # Precondition (test-sensitivity guard): verify RTT_WITNESS_MS separates
        # plain left-to-right mean from both Neumaier and math.fsum.
        self.assertNotEqual(
            neumaier_float_sum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS),
            expected_avg,
            "Test-sensitivity precondition failed: RTT_WITNESS_MS no longer "
            "distinguishes Neumaier from plain left-to-right summation.",
        )
        self.assertNotEqual(
            math.fsum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS),
            expected_avg,
            "Test-sensitivity precondition failed: RTT_WITNESS_MS no longer "
            "distinguishes math.fsum from plain left-to-right summation.",
        )

        text = self._ping_text_from_rtts(RTT_WITNESS_MS)
        windows = [{"phase_id": "only", "start_s": 0.0, "end_s": 10.0}]
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    parsed = metrics.parse_ping_output(
                        text, phase_windows=windows, probe_interval_s=0.5
                    )
                self.assertEqual(parsed["rtt_avg_ms"], expected_avg)
                self.assertEqual(parsed["phases"]["only"]["rtt_avg_ms"], expected_avg)

        if sys.version_info < (3, 12):
            self.assertEqual(
                expected_avg,
                sum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS),
            )

    def test_duplicate_reply_exclusion_preserved_with_sequential_sum(self):
        plain_text = self._ping_text_from_rtts(RTT_WITNESS_MS, with_duplicate=False)
        dup_text = self._ping_text_from_rtts(RTT_WITNESS_MS, with_duplicate=True)
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    a = metrics.parse_ping_output(plain_text)
                    b = metrics.parse_ping_output(dup_text)
                self.assertEqual(b["duplicate_replies"], 1)
                self.assertEqual(a["rtt_avg_ms"], b["rtt_avg_ms"])
                self.assertEqual(a["received"], b["received"])


# ---------------------------------------------------------------------------
# 4. runner.run_experiment and _mock_ping_text reproducibility
# ---------------------------------------------------------------------------


class _WitnessMockBackend(runner.OfflineMockBackend):
    """OfflineMockBackend emitting float-summation witnesses for loss, goodput, and RTT."""

    def __init__(self) -> None:
        super().__init__()
        self._iperf_call = 0

    def start_host_process(self, host_id: str, command):
        args = list(command)
        if args[:1] == ["ping"]:
            # Plain ping output (no wall timestamps) so parse_ping_output uses
            # deterministic icmp_seq * probe_interval_s timing:
            # - seq 21..24 -> elapsed 10.0..11.5 (uncongested [10, 30))
            # - seq 81..84 -> elapsed 40.0..41.5 (congested [40, 60))
            lines = ["PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data."]
            for seq, rtt in zip(range(21, 25), RTT_WITNESS_MS):
                lines.append(
                    f"64 bytes from 10.10.0.2: icmp_seq={seq} ttl=64 time={rtt:.3f} ms"
                )
            for seq, rtt in zip(range(81, 85), RTT_WITNESS_MS):
                lines.append(
                    f"64 bytes from 10.10.0.2: icmp_seq={seq} ttl=64 time={rtt:.3f} ms"
                )
            lines.append("--- 10.10.0.2 ping statistics ---")
            lines.append("8 packets transmitted, 8 received, 0% packet loss")
            return runner._MockManagedProcess(host_id, tuple(args), "\n".join(lines) + "\n")

        if "-u" in args and "-c" in args:
            idx = self._iperf_call % 4
            self._iperf_call += 1
            duration_s = int(args[args.index("-t") + 1])
            rate_bps = int(float(args[args.index("-b") + 1]))
            pkt_size = int(args[args.index("-l") + 1])
            goodput = GOODPUT_WITNESS_BPS[idx]
            loss_pct = LOSS_WITNESS_PCT[idx]
            received = {
                "bits_per_second": goodput,
                "bytes": int(goodput * duration_s / 8.0),
                "packets": max(1, int(goodput * duration_s / (8.0 * pkt_size))),
                "seconds": float(duration_s),
                "jitter_ms": 0.25,
                "lost_percent": loss_pct,
            }
            sent = {
                "bits_per_second": float(rate_bps),
                "bytes": int(rate_bps * duration_s / 8),
                "packets": max(1, int(rate_bps * duration_s / (8 * pkt_size))),
                "seconds": float(duration_s),
            }
            payload = json.dumps({
                "start": {
                    "test_start": {
                        "protocol": "UDP",
                        "duration": duration_s,
                        "target_bitrate": rate_bps,
                        "blksize": pkt_size,
                    }
                },
                "end": {
                    "sum_sent": sent,
                    "sum_received": received,
                    "sum": dict(received),
                },
            })
            return runner._MockManagedProcess(host_id, tuple(args), payload)

        return super().start_host_process(host_id, command)


class RunnerSummaryReproducibilityTest(unittest.TestCase):
    """runner.run_experiment summary aggregates stay byte-identical across sum semantics."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m5f-repro-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @staticmethod
    def _fake_clock():
        now = [0.0]

        def clock() -> float:
            return now[0]

        def sleeper(dt: float) -> None:
            if dt > 0:
                now[0] += dt

        return clock, sleeper

    def test_runner_summary_aggregates_and_json_bytes_are_invariant(self):
        expected_goodput = sequential_float_sum(GOODPUT_WITNESS_BPS)
        expected_loss = sequential_float_sum(LOSS_WITNESS_PCT) / len(LOSS_WITNESS_PCT)
        expected_rtt = sequential_float_sum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS)

        # Preconditions (test-sensitivity guards): every witness must separate
        # plain left-to-right summation from both Neumaier and math.fsum.
        for label, actual_plain, actual_neumaier, actual_fsum in (
            (
                "goodput_bps",
                expected_goodput,
                neumaier_float_sum(GOODPUT_WITNESS_BPS),
                math.fsum(GOODPUT_WITNESS_BPS),
            ),
            (
                "loss_pct",
                expected_loss,
                neumaier_float_sum(LOSS_WITNESS_PCT) / len(LOSS_WITNESS_PCT),
                math.fsum(LOSS_WITNESS_PCT) / len(LOSS_WITNESS_PCT),
            ),
            (
                "rtt_avg_ms",
                expected_rtt,
                neumaier_float_sum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS),
                math.fsum(RTT_WITNESS_MS) / len(RTT_WITNESS_MS),
            ),
        ):
            self.assertNotEqual(
                actual_neumaier,
                actual_plain,
                f"Test-sensitivity precondition failed: {label} witness no "
                "longer distinguishes Neumaier from plain left-to-right.",
            )
            self.assertNotEqual(
                actual_fsum,
                actual_plain,
                f"Test-sensitivity precondition failed: {label} witness no "
                "longer distinguishes math.fsum from plain left-to-right.",
            )

        summary_bytes: dict[str, bytes] = {}
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                out_dir = self.tmp / f"witness-{semantics}"
                clock, sleeper = self._fake_clock()
                with patch_builtin_sum(semantics):
                    result = runner.run_experiment(
                        topology_path=str(DIAMOND_PATH),
                        output_dir=str(out_dir),
                        seed=7,
                        experiment_id="m5f-repro-witness",
                        run_id="run-001",
                        trial_index=1,
                        execution_mode="offline-dry-run",
                        backend=_WitnessMockBackend(),
                        git_commit="0" * 40,
                        git_dirty=False,
                        tools={},
                        clock=clock,
                        sleeper=sleeper,
                    )
                summary = result["summary"]
                for phase_id in ("uncongested", "congested"):
                    phase = summary["phases"][phase_id]
                    self.assertEqual(phase["aggregate"]["goodput_bps"], expected_goodput)
                    self.assertEqual(phase["aggregate"]["loss_pct"], expected_loss)
                    self.assertEqual(phase["probe_rtt"]["rtt_avg_ms"], expected_rtt)
                summary_bytes[semantics] = (out_dir / "summary.json").read_bytes()

        self.assertEqual(summary_bytes["neumaier"], summary_bytes["plain"])
        self.assertEqual(summary_bytes["fsum"], summary_bytes["plain"])

    def test_default_offline_mock_runner_matches_plain_left_to_right(self):
        summaries: dict[str, dict] = {}
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                out_dir = self.tmp / f"default-{semantics}"
                clock, sleeper = self._fake_clock()
                with patch_builtin_sum(semantics):
                    result = runner.run_experiment(
                        topology_path=str(DIAMOND_PATH),
                        output_dir=str(out_dir),
                        seed=7,
                        experiment_id="m5f-repro-default",
                        run_id="run-001",
                        trial_index=1,
                        execution_mode="offline-dry-run",
                        backend=runner.OfflineMockBackend(),
                        git_commit="0" * 40,
                        git_dirty=False,
                        tools={},
                        clock=clock,
                        sleeper=sleeper,
                    )
                summaries[semantics] = result["summary"]

        self.assertEqual(summaries["neumaier"], summaries["plain"])
        self.assertEqual(summaries["fsum"], summaries["plain"])

        for phase in summaries["plain"]["phases"].values():
            flows = phase["flows"]
            self.assertEqual(
                phase["aggregate"]["goodput_bps"],
                sequential_float_sum(f["measured_goodput_bps"] for f in flows),
            )
            self.assertEqual(
                phase["aggregate"]["loss_pct"],
                sequential_float_sum(f["loss_pct"] for f in flows) / len(flows),
            )

    def test_mock_ping_text_trailer_does_not_depend_on_builtin_sum(self):
        trailers: dict[str, str] = {}
        for semantics in SUM_SEMANTICS:
            with self.subTest(sum_semantics=semantics):
                with patch_builtin_sum(semantics):
                    text = runner._mock_ping_text(["ping", "-D", "-i", "0.5", "10.10.0.2"])
                trailers[semantics] = text.strip().splitlines()[-1]
        self.assertEqual(trailers["neumaier"], trailers["plain"])
        self.assertEqual(trailers["fsum"], trailers["plain"])


# ---------------------------------------------------------------------------
# 5. Frozen pre-registered M4C predictions (original + reserve companion)
# ---------------------------------------------------------------------------


class FrozenPredictionsReproducibilityTest(unittest.TestCase):
    """Both frozen prediction artifacts reproduce byte-for-byte with pinned digests."""

    def test_original_predictions_sha256_and_exact_regeneration(self):
        self.assertEqual(
            _sha256_file(ORIGINAL_PREDICTIONS_PATH), ORIGINAL_PREDICTIONS_SHA256
        )
        frozen = json.loads(ORIGINAL_PREDICTIONS_PATH.read_text(encoding="utf-8"))
        regenerated = m4c.pre_registered_predictions()
        self.assertEqual(
            m4c.compare_predictions(frozen, regenerated),
            m4c.PredictionAgreement.EXACT,
        )

    def test_reserve_companion_sha256_and_verification(self):
        self.assertEqual(
            _sha256_file(RESERVE_PREDICTIONS_PATH), RESERVE_PREDICTIONS_SHA256
        )
        report = reserve_companion.verify_reserve_companion(RESERVE_PREDICTIONS_PATH)
        self.assertEqual(report["status"], "verified")


if __name__ == "__main__":
    unittest.main()
