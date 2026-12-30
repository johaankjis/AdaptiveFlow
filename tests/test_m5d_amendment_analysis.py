"""Offline synthetic unit tests for draft M4C Protocol Amendment 1 (M5D).

All inputs in this test module are synthetic. Nothing here executes live
emulation, writes outside temporary memory, alters frozen M4C artifacts, or
activates Amendment 1.
"""

from __future__ import annotations

from fractions import Fraction
import json
import math
from pathlib import Path
import unittest

from adaptiveflow import amendment_analysis as aa
from adaptiveflow import m4c
from mapleleaf.workload import generate_workload

REPO = Path(__file__).resolve().parents[1]
AMENDMENT_DOC = REPO / "docs" / "m4c-protocol-amendment-1.md"
FROZEN_PREDICTIONS = REPO / "protocol" / "m4c" / "predictions.json"


def _brute_force_wilcoxon(
    differences: list[Fraction],
) -> tuple[int, Fraction, Fraction, Fraction]:
    """Independent 2^m brute-force sign-permutation oracle (zero-drop, midranks)."""
    nonzero = [(abs(d), 1 if d > 0 else -1) for d in differences if d != 0]
    m = len(nonzero)
    if m == 0:
        one = Fraction(1, 1)
        return 0, one, one, one

    ordered = sorted(enumerate(nonzero), key=lambda item: item[1][0])
    ranks = [Fraction(0, 1)] * m
    i = 0
    while i < m:
        j = i + 1
        while j < m and ordered[j][1][0] == ordered[i][1][0]:
            j += 1
        mid = Fraction((i + 1) + j, 2)
        for k in range(i, j):
            ranks[ordered[k][0]] = mid
        i = j

    obs_w_plus = sum(r for r, (_, s) in zip(ranks, nonzero) if s > 0)
    le_count = 0
    ge_count = 0
    total_assign = 1 << m
    for mask in range(total_assign):
        w_plus = sum(ranks[bit] for bit in range(m) if (mask >> bit) & 1)
        if w_plus <= obs_w_plus:
            le_count += 1
        if w_plus >= obs_w_plus:
            ge_count += 1
    p_left = Fraction(le_count, total_assign)
    p_right = Fraction(ge_count, total_assign)
    p_two = min(Fraction(1, 1), 2 * min(p_left, p_right))
    return m, p_left, p_right, p_two


class GovernanceAndMetadataTest(unittest.TestCase):
    def test_constants_preserve_frozen_m4c_and_label_draft_non_activated(self):
        # M5E: Johaan approved Amendment 1 on 2026-12-04; the analysis
        # helpers still operate on synthetic offline inputs only.
        self.assertEqual(aa.ANALYSIS_KIND, "synthetic-offline")
        self.assertEqual(aa.AMENDMENT_STATUS, "approved-2026-12-04")
        self.assertEqual(aa.PROTOCOL_ID, m4c.PROTOCOL["protocol_id"])
        self.assertEqual(aa.TOPOLOGIES, tuple(m4c.PROTOCOL["topologies"]))
        self.assertEqual(aa.PRIMARY_SEEDS, tuple(range(3001, 3021)))
        self.assertEqual(aa.RESERVE_SEEDS, tuple(range(3021, 3041)))
        self.assertEqual(aa.PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY, 3)
        self.assertEqual(aa.MIN_BLOCKS, 10)
        self.assertEqual(aa.MAX_BLOCKS, 20)
        self.assertEqual(aa.PLANNING_Z_ALPHA, 2.326)
        self.assertEqual(aa.PLANNING_Z_POWER, 0.842)
        self.assertEqual(aa.ACTIVE_FAMILY_FULL, ("H1a", "H1b", "H2", "H3a", "H3b"))
        self.assertEqual(aa.ACTIVE_FAMILY_REORDERING_FALLBACK, ("H1a", "H1b", "H2"))
        self.assertEqual(aa.PRIMARY_HYPOTHESES["H1a"]["delta"], 5.0)
        self.assertEqual(aa.PRIMARY_HYPOTHESES["H1b"]["delta"], 5.0)
        self.assertEqual(aa.PRIMARY_HYPOTHESES["H2"]["delta"], 5.0)
        self.assertEqual(aa.PRIMARY_HYPOTHESES["H3a"]["delta"], 1.0)
        self.assertEqual(aa.PRIMARY_HYPOTHESES["H3b"]["delta"], 1.0)
        self.assertEqual(
            aa.S5_TOLERANCES,
            {
                "congested_loss_abs_pp": 3.0,
                "route_changes_rel": 0.30,
                "route_changes_small_abs": 1.0,
                "congested_p95_rtt_rel": 0.25,
            },
        )

    def test_amendment_doc_records_approval_and_frozen_reserve_companion(self):
        # M5D asserted the pre-approval state; M5E records the approval and
        # freezes the reserve-seed companion beside the unchanged original.
        text = AMENDMENT_DOC.read_text(encoding="utf-8")
        self.assertIn("APPROVED (Johaan, 2026-12-04)", text)
        self.assertNotIn("PENDING JOHAAN APPROVAL; NOT ACTIVATED", text)
        self.assertIn("mapleleaf-m4c-protocol-v1-amendment-1", text)
        self.assertIn("docs/m5c-protocol-decisions.md", text)
        self.assertIn("ddof=1", text)
        self.assertIn("2.326", text)
        self.assertIn("0.842", text)
        self.assertIn("3021", text)
        self.assertIn("3040", text)
        protocol_files = sorted(p.name for p in (REPO / "protocol" / "m4c").iterdir())
        self.assertEqual(protocol_files, ["diamond-balanced-v1.json",
                                          "predictions-reserve-3021-3040.json",
                                          "predictions.json"])

    def test_workload_rate_prose_correction_matches_generator(self):
        pilot = [
            generate_workload(s, bottleneck_bps=10_000_000)["phases"][1][
                "total_offered_rate_bps"
            ]
            / 1e6
            for s in range(3001, 3004)
        ]
        primary = [
            generate_workload(s, bottleneck_bps=10_000_000)["phases"][1][
                "total_offered_rate_bps"
            ]
            / 1e6
            for s in range(3001, 3021)
        ]
        reserve = [
            generate_workload(s, bottleneck_bps=10_000_000)["phases"][1][
                "total_offered_rate_bps"
            ]
            / 1e6
            for s in range(3021, 3041)
        ]
        self.assertAlmostEqual(min(pilot), 13.20, places=6)
        self.assertAlmostEqual(max(pilot), 14.70, places=6)
        self.assertAlmostEqual(min(primary), 12.75, places=6)
        self.assertAlmostEqual(max(primary), 14.90, places=6)
        self.assertAlmostEqual(min(reserve), 13.45, places=6)
        self.assertAlmostEqual(max(reserve), 15.05, places=6)
        text = AMENDMENT_DOC.read_text(encoding="utf-8")
        for needle in ("12.75–14.90 Mbit/s", "13.45–15.05 Mbit/s", "12.75–15.05 Mbit/s"):
            self.assertIn(needle, text)


class PilotReadinessDecisionTest(unittest.TestCase):
    def _base_ok(self) -> dict[str, bool]:
        return {
            "topology_ok": True,
            "queue_ok": True,
            "startup_teardown_ok": True,
            "telemetry_ok": True,
            "reordering_capability_ok": True,
            "reordering_capture_ok": True,
        }

    def test_all_pass_proceeds_with_full_five_test_family(self):
        res = aa.evaluate_pilot_readiness(**self._base_ok())
        self.assertEqual(res["analysis_kind"], aa.ANALYSIS_KIND)
        self.assertEqual(res["amendment_status"], aa.AMENDMENT_STATUS)
        self.assertEqual(res["decision"], "proceed-full")
        self.assertFalse(res["fallback_triggered"])
        self.assertEqual(res["active_hypotheses"], list(aa.ACTIVE_FAMILY_FULL))
        self.assertEqual(res["failed_hard_stops"], [])

    def test_verified_capability_failure_triggers_registered_three_test_fallback(self):
        kwargs = self._base_ok()
        kwargs["reordering_capability_ok"] = False
        res = aa.evaluate_pilot_readiness(**kwargs)
        self.assertEqual(res["decision"], "proceed-reordering-fallback")
        self.assertTrue(res["fallback_triggered"])
        self.assertEqual(res["active_hypotheses"], list(aa.ACTIVE_FAMILY_REORDERING_FALLBACK))
        self.assertEqual(res["failed_hard_stops"], [])

    def test_incomplete_capture_is_hard_stop_and_never_triggers_fallback(self):
        for cap_ok in (True, False):
            with self.subTest(reordering_capability_ok=cap_ok):
                kwargs = self._base_ok()
                kwargs["reordering_capture_ok"] = False
                kwargs["reordering_capability_ok"] = cap_ok
                res = aa.evaluate_pilot_readiness(**kwargs)
                self.assertEqual(res["decision"], "hard-stop")
                self.assertFalse(res["fallback_triggered"])
                self.assertEqual(res["active_hypotheses"], [])
                self.assertIn("reordering_capture_ok", res["failed_hard_stops"])

    def test_each_hard_stop_check_halts_protocol(self):
        for key in ("topology_ok", "queue_ok", "startup_teardown_ok", "telemetry_ok"):
            with self.subTest(failed=key):
                kwargs = self._base_ok()
                kwargs[key] = False
                res = aa.evaluate_pilot_readiness(**kwargs)
                self.assertEqual(res["decision"], "hard-stop")
                self.assertEqual(res["failed_hard_stops"], [key])
                self.assertEqual(res["active_hypotheses"], [])

    def test_rejects_non_bool_inputs(self):
        kwargs = self._base_ok()
        kwargs["queue_ok"] = 1  # type: ignore[assignment]
        with self.assertRaises(TypeError):
            aa.evaluate_pilot_readiness(**kwargs)


class PilotSampleSizeTest(unittest.TestCase):
    def _zero_pilot(self, fallback: bool = False) -> dict[str, list[float]]:
        keys = aa.ACTIVE_FAMILY_REORDERING_FALLBACK if fallback else aa.ACTIVE_FAMILY_FULL
        return {k: [0.0, 0.0, 0.0] for k in keys}

    def test_floor_zero_variance_gives_ten(self):
        res = aa.compute_pilot_sample_size(self._zero_pilot())
        self.assertEqual(res["ddof"], 1)
        self.assertEqual(res["z_alpha"], 2.326)
        self.assertEqual(res["z_power"], 0.842)
        self.assertEqual(res["uncapped_n"], 0)
        self.assertEqual(res["common_n"], 10)
        self.assertTrue(res["capped_at_floor"])
        self.assertFalse(res["capped_at_ceiling"])

    def test_ddof1_distinguished_from_ddof0_and_interior_size(self):
        # [-10, -15, -20] has sd(ddof=1) = 5.0 -> ((3.168 * 5 / 5)**2) = 10.036224 -> ceil = 11.
        # Under ddof=0, sd would be sqrt(50/3) = 4.0825 -> ceil = 7 -> floored to 10.
        data = self._zero_pilot()
        data["H1a"] = [-10.0, -15.0, -20.0]
        res = aa.compute_pilot_sample_size(data)
        self.assertAlmostEqual(res["per_hypothesis"]["H1a"]["sd_ddof1"], 5.0, places=12)
        self.assertEqual(res["per_hypothesis"]["H1a"]["ceil_n"], 11)
        self.assertEqual(res["uncapped_n"], 11)
        self.assertEqual(res["common_n"], 11)
        self.assertFalse(res["capped_at_floor"])
        self.assertFalse(res["capped_at_ceiling"])

    def test_exact_floor_and_ceiling_boundaries(self):
        z_sum = 2.326 + 0.842
        for target_ceil, expected_n, at_floor, at_ceil in (
            (9, 10, True, False),
            (10, 10, False, False),
            (15, 15, False, False),
            (20, 20, False, False),
            (21, 20, False, True),
        ):
            with self.subTest(target_ceil=target_ceil):
                # Choose sd so raw_n = target_ceil - 0.25 -> ceil(raw_n) == target_ceil.
                sd = math.sqrt(target_ceil - 0.25) * 5.0 / z_sum
                data = self._zero_pilot()
                # Values [-sd, 0, +sd] have exact sample SD (ddof=1) == sd.
                data["H2"] = [-sd, 0.0, sd]
                res = aa.compute_pilot_sample_size(data)
                self.assertEqual(res["per_hypothesis"]["H2"]["ceil_n"], target_ceil)
                self.assertEqual(res["common_n"], expected_n)
                self.assertEqual(res["capped_at_floor"], at_floor)
                self.assertEqual(res["capped_at_ceiling"], at_ceil)

    def test_reordering_fallback_uses_three_active_hypotheses_and_frozen_quantiles(self):
        data = self._zero_pilot(fallback=True)
        data["H1b"] = [-10.0, -15.0, -20.0]  # sd = 5 -> ceil = 11
        res = aa.compute_pilot_sample_size(data, reordering_fallback=True)
        self.assertTrue(res["reordering_fallback"])
        self.assertEqual(res["active_hypotheses"], ["H1a", "H1b", "H2"])
        self.assertEqual(res["z_alpha"], 2.326)
        self.assertEqual(res["z_power"], 0.842)
        self.assertEqual(res["common_n"], 11)

        # Supplying H3a/H3b under fallback must fail closed.
        with self.assertRaises(ValueError):
            aa.compute_pilot_sample_size(self._zero_pilot(fallback=False), reordering_fallback=True)

    def test_validation_guards(self):
        bad_len = self._zero_pilot()
        bad_len["H1a"] = [-1.0, -2.0]
        with self.assertRaises(ValueError):
            aa.compute_pilot_sample_size(bad_len)

        bad_nan = self._zero_pilot()
        bad_nan["H2"] = [0.0, math.nan, 0.0]
        with self.assertRaises(ValueError):
            aa.compute_pilot_sample_size(bad_nan)


class ExactWilcoxonSignedRankTest(unittest.TestCase):
    def test_matches_bruteforce_oracle_with_ties_zeros_and_signs(self):
        cases = [
            [-1, -2, -3, -4, -5, -6, -7],
            [1, 2, 3, 4, 5, 6],
            [-2, -2, 2, -5, -5, 0],
            [-3, -3, -3, 0, 0, 3, -1, 1],
            [-4, -4, -4, -4, -4, -4, 0, 0, 0, 0],
            [0, 0, 0, 0, 0, 0],
            [-1, 2, -2, 2, -3, 4, -5, 5, -5],
            [Fraction(-1, 2), Fraction(1, 2), Fraction(-3, 2), Fraction(0, 1), Fraction(-3, 2)],
        ]
        for diffs in cases:
            exact_input = [Fraction(x) for x in diffs]
            exp_m, exp_left, exp_right, exp_two = _brute_force_wilcoxon(exact_input)
            for alt, exp_p in (
                ("less", exp_left),
                ("greater", exp_right),
                ("two-sided", exp_two),
            ):
                with self.subTest(diffs=diffs, alternative=alt):
                    res = aa.exact_wilcoxon_signed_rank(diffs, alternative=alt)
                    self.assertEqual(res["n_total"], len(diffs))
                    self.assertEqual(res["n_nonzero"], exp_m)
                    self.assertEqual(res["n_zeros"], len(diffs) - exp_m)
                    self.assertEqual(
                        res["p_value_exact"], f"{exp_p.numerator}/{exp_p.denominator}"
                    )
                    self.assertAlmostEqual(res["p_value"], float(exp_p), places=15)

    def test_all_zero_differences_give_p_one_and_min_attainable_one(self):
        res = aa.exact_wilcoxon_signed_rank([0.0] * 10)
        self.assertEqual(res["n_nonzero"], 0)
        self.assertEqual(res["n_zeros"], 10)
        self.assertFalse(res["has_ties"])
        self.assertEqual(res["w_plus"], 0.0)
        self.assertEqual(res["w_minus"], 0.0)
        self.assertEqual(res["p_value"], 1.0)
        self.assertEqual(res["p_value_exact"], "1/1")
        self.assertEqual(res["min_attainable_p"], 1.0)
        self.assertEqual(res["min_attainable_p_exact"], "1/1")

    def test_discrete_attainability_boundaries_with_ties_and_zeros(self):
        # 6 tied negatives + 4 zeros -> min attainable p = 1/64 > 0.01 (5-test) but <= 0.05/3 (3-test).
        r6 = aa.exact_wilcoxon_signed_rank([-5] * 6 + [0] * 4, alternative="less")
        self.assertEqual(r6["n_nonzero"], 6)
        self.assertTrue(r6["has_ties"])
        self.assertEqual(r6["n_tied_nonzero"], 6)
        self.assertEqual(r6["p_value_exact"], "1/64")
        self.assertEqual(r6["min_attainable_p_exact"], "1/64")

        # 7 tied negatives + 3 zeros -> min attainable p = 1/128 <= 0.01 (5-test strictest Holm).
        r7 = aa.exact_wilcoxon_signed_rank([-5] * 7 + [0] * 3, alternative="less")
        self.assertEqual(r7["n_nonzero"], 7)
        self.assertEqual(r7["p_value_exact"], "1/128")
        self.assertEqual(r7["min_attainable_p_exact"], "1/128")

    def test_n20_exact_dp_all_negative(self):
        res = aa.exact_wilcoxon_signed_rank([-(k + 1) for k in range(20)], alternative="less")
        self.assertEqual(res["n_nonzero"], 20)
        self.assertEqual(res["w_plus"], 0.0)
        self.assertEqual(res["w_minus"], 210.0)
        self.assertEqual(res["p_value_exact"], f"1/{1 << 20}")

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            aa.exact_wilcoxon_signed_rank([])
        with self.assertRaises(ValueError):
            aa.exact_wilcoxon_signed_rank([-1.0], alternative="invalid")
        with self.assertRaises(TypeError):
            aa.exact_wilcoxon_signed_rank([True, False])  # type: ignore[list-item]
        with self.assertRaises(ValueError):
            aa.exact_wilcoxon_signed_rank([-1.0, math.inf])


class HodgesLehmannAndInversionCITest(unittest.TestCase):
    def test_untied_matches_exact_bauer_walsh_interval(self):
        # Powers of 3 guarantee all 55 Walsh averages are distinct.
        vals = [3**k for k in range(10)]
        walsh = sorted((vals[i] + vals[j]) / 2 for i in range(10) for j in range(i, 10))
        res = aa.hodges_lehmann_estimate_and_ci(vals, alpha=0.05)
        self.assertEqual(res["n_walsh_averages"], 55)
        self.assertEqual(res["estimate"], walsh[27])
        self.assertFalse(res["unbounded"])
        self.assertTrue(res["is_contiguous"])
        # For n=10 at two-sided alpha=0.05: P(W+<=8)=25/1024<=0.025, P(W+<=9)=33/1024>0.025.
        # Exact Bauer interval is [W_(9), W_(47)] (0-indexed: walsh[8], walsh[46]).
        self.assertEqual(res["lower"], walsh[8])
        self.assertEqual(res["upper"], walsh[46])

    def test_all_zero_inversion_unbounded_for_n_le_5_and_zero_point_for_n_ge_6(self):
        # Avoid naive all-zero degenerate claim without inversion:
        # for n <= 5 at alpha = 0.05, 2^-(n-1) >= 1/16 = 0.0625 > 0.05 -> unbounded!
        for n in range(1, 6):
            with self.subTest(n=n):
                res = aa.hodges_lehmann_estimate_and_ci([0.0] * n, alpha=0.05)
                self.assertEqual(res["estimate"], 0.0)
                self.assertTrue(res["unbounded"])
                self.assertTrue(res["lower_unbounded"])
                self.assertTrue(res["upper_unbounded"])
                self.assertIsNone(res["lower"])
                self.assertIsNone(res["upper"])
                self.assertGreater(res["outer_ray_two_sided_p"], 0.05)
                # Verify strict JSON serialization (no NaN/Infinity).
                json.dumps(res, allow_nan=False)

        # For n >= 6 at alpha = 0.05, 2^-(n-1) <= 1/32 = 0.03125 <= 0.05 -> [0.0, 0.0]!
        for n in (6, 10, 20):
            with self.subTest(n=n):
                res = aa.hodges_lehmann_estimate_and_ci([0.0] * n, alpha=0.05)
                self.assertEqual(res["estimate"], 0.0)
                self.assertFalse(res["unbounded"])
                self.assertEqual(res["lower"], 0.0)
                self.assertEqual(res["upper"], 0.0)
                self.assertTrue(res["is_contiguous"])
                self.assertLessEqual(res["outer_ray_two_sided_p"], 0.05)

    def test_constant_nonzero_follows_same_inversion_threshold(self):
        r5 = aa.hodges_lehmann_estimate_and_ci([-5] * 5, alpha=0.05)
        self.assertEqual(r5["estimate"], -5.0)
        self.assertTrue(r5["unbounded"])

        r6 = aa.hodges_lehmann_estimate_and_ci([-5] * 6, alpha=0.05)
        self.assertEqual(r6["estimate"], -5.0)
        self.assertFalse(r6["unbounded"])
        self.assertEqual(r6["lower"], -5.0)
        self.assertEqual(r6["upper"], -5.0)

    def test_hl_estimate_retains_zeros_in_walsh_averages(self):
        # Differences [0, 0, -4] -> 6 Walsh averages: [-4, -2, -2, 0, 0, 0] -> median = -1.0.
        res = aa.hodges_lehmann_estimate_and_ci([0, 0, -4], alpha=0.05)
        self.assertEqual(res["n_walsh_averages"], 6)
        self.assertEqual(res["estimate"], -1.0)
        self.assertTrue(res["unbounded"])

    def test_non_contiguous_tied_zero_inversion_hull_is_flagged_and_sound(self):
        # Known tied/zero case where zero-dropping causes p(theta) to dip below 0.05 on (1.5, 2.0)
        # and rise back above 0.05 at theta = 2.0.
        diffs = [0, 0, 2, 1, 1, 0, 0, -3, 0, 5, 0]
        res = aa.hodges_lehmann_estimate_and_ci(diffs, alpha=0.05)
        self.assertFalse(res["unbounded"])
        self.assertFalse(res["is_contiguous"])
        self.assertEqual(res["lower"], 0.0)
        self.assertEqual(res["upper"], 2.0)
        self.assertLessEqual(res["lower"], res["estimate"])
        self.assertLessEqual(res["estimate"], res["upper"])

        # Points strictly outside [0.0, 2.0] must be rejected by the two-sided exact test.
        for outside in (-0.25, -1.0, 2.25, 3.0):
            p_out = aa.exact_wilcoxon_signed_rank(
                [d - outside for d in diffs], alternative="two-sided"
            )["p_value"]
            self.assertLessEqual(p_out, 0.05)

        # Boundary point theta = 2.0 is accepted (p > 0.05), confirming why hull extends to 2.0.
        p_at_2 = aa.exact_wilcoxon_signed_rank(
            [d - 2.0 for d in diffs], alternative="two-sided"
        )["p_value"]
        self.assertGreater(p_at_2, 0.05)

    def test_smaller_alpha_produces_wider_or_equal_interval(self):
        diffs = [-12, -10, -10, -8, -7, -5, -5, -3, 0, 1]
        ci95 = aa.hodges_lehmann_estimate_and_ci(diffs, alpha=0.05)
        ci99 = aa.hodges_lehmann_estimate_and_ci(diffs, alpha=0.01)
        self.assertFalse(ci95["unbounded"])
        self.assertFalse(ci99["unbounded"])
        self.assertLessEqual(ci99["lower"], ci95["lower"])
        self.assertGreaterEqual(ci99["upper"], ci95["upper"])


class HolmAndPrimaryFamilyTest(unittest.TestCase):
    def test_holm_step_down_stopping_and_monotonization(self):
        # Rank 1: 0.005 <= 0.01 (reject, adj=0.025)
        # Rank 2: 0.015 > 0.0125 (fail, adj=0.060) -> step-down stops!
        # Rank 3: 0.016 <= 0.01667 raw, but MUST NOT reject; monotonized adj=0.060.
        res = aa.holm_adjust(
            {"H1a": 0.005, "H1b": 0.015, "H2": 0.016, "H3a": 0.02, "H3b": 0.04},
            alpha=0.05,
        )
        self.assertTrue(res["results"]["H1a"]["rejected"])
        self.assertAlmostEqual(res["results"]["H1a"]["adjusted_p"], 0.025, places=12)
        self.assertFalse(res["results"]["H1b"]["rejected"])
        self.assertAlmostEqual(res["results"]["H1b"]["adjusted_p"], 0.060, places=12)
        self.assertFalse(res["results"]["H2"]["rejected"])
        self.assertAlmostEqual(res["results"]["H2"]["adjusted_p"], 0.060, places=12)
        self.assertFalse(res["results"]["H3a"]["rejected"])
        self.assertFalse(res["results"]["H3b"]["rejected"])

    def test_holm_exact_boundary_and_ties(self):
        exact_edge = aa.holm_adjust(
            {"H1a": 0.01, "H1b": 0.0125, "H2": 0.5, "H3a": 0.6, "H3b": 0.7},
            alpha=0.05,
        )
        self.assertTrue(exact_edge["results"]["H1a"]["rejected"])
        self.assertTrue(exact_edge["results"]["H1b"]["rejected"])
        self.assertFalse(exact_edge["results"]["H2"]["rejected"])

        # Tied p-values at rank 1 and 2 must receive identical adjusted p and decision.
        tied = aa.holm_adjust(
            {"H1a": 0.011, "H1b": 0.011, "H2": 0.5, "H3a": 0.5, "H3b": 0.5},
            alpha=0.05,
        )
        self.assertEqual(
            tied["results"]["H1a"]["adjusted_p_exact"],
            tied["results"]["H1b"]["adjusted_p_exact"],
        )
        self.assertFalse(tied["results"]["H1a"]["rejected"])
        self.assertFalse(tied["results"]["H1b"]["rejected"])

    def test_primary_family_full_vs_three_test_fallback(self):
        # 6 negative pairs + 4 zeros gives exact p = 1/64 = 0.015625:
        # - fails 5-test strictest Holm threshold (5/64 = 0.078125 > 0.05)
        # - passes 3-test fallback threshold (3/64 = 0.046875 <= 0.05)
        six_neg = [-5, -5, -5, -5, -5, -5, 0, 0, 0, 0]
        all_zero = [0] * 10
        full_res = aa.analyze_primary_family(
            {
                "H1a": six_neg,
                "H1b": all_zero,
                "H2": all_zero,
                "H3a": all_zero,
                "H3b": all_zero,
            },
            reordering_fallback=False,
        )
        self.assertFalse(full_res["hypotheses"]["H1a"]["holm"]["rejected"])
        self.assertEqual(full_res["hypotheses"]["H1b"]["test"]["p_value_exact"], "1/1")
        self.assertEqual(full_res["hypotheses"]["H1b"]["hodges_lehmann"]["lower"], 0.0)
        self.assertEqual(full_res["hypotheses"]["H1b"]["hodges_lehmann"]["upper"], 0.0)
        json.dumps(full_res, allow_nan=False)

        fb_res = aa.analyze_primary_family(
            {"H1a": six_neg, "H1b": all_zero, "H2": all_zero},
            reordering_fallback=True,
        )
        self.assertTrue(fb_res["reordering_fallback"])
        self.assertEqual(fb_res["active_hypotheses"], ["H1a", "H1b", "H2"])
        self.assertTrue(fb_res["hypotheses"]["H1a"]["holm"]["rejected"])
        self.assertEqual(fb_res["hypotheses"]["H1a"]["holm"]["adjusted_p_exact"], "3/64")


class BlockReplacementSchedulingTest(unittest.TestCase):
    def test_clean_run_alternates_topology_and_uses_frozen_arm_order(self):
        plan = aa.plan_block_replacements(10)
        self.assertEqual(plan["status"], "complete")
        self.assertFalse(plan["halted"])
        self.assertEqual(plan["reserve_used"], [])
        self.assertEqual(len(plan["execution_log"]), 20)
        self.assertEqual(plan["eligible_blocks_by_topology"]["diamond-v1"], list(range(3001, 3011)))
        self.assertEqual(
            plan["eligible_blocks_by_topology"]["diamond-balanced-v1"], list(range(3001, 3011))
        )
        # Odd seed 3001: diamond-v1 then diamond-balanced-v1; even seed 3002: reversed.
        self.assertEqual(
            [(e["seed"], e["topology"]) for e in plan["execution_log"][:4]],
            [
                (3001, "diamond-v1"),
                (3001, "diamond-balanced-v1"),
                (3002, "diamond-balanced-v1"),
                (3002, "diamond-v1"),
            ],
        )
        for entry in plan["execution_log"]:
            self.assertEqual(entry["arm_order"], m4c.arm_order(entry["seed"]))

    def test_topology_specific_replacement_keeps_other_topology_and_finishes_pair(self):
        # Seed 3001 (odd): diamond-v1 excluded -> still runs (3001, diamond-balanced-v1)
        # before replacing diamond-v1 with reserve seed 3021.
        # Seed 3002 (even): BOTH topologies excluded -> diamond-balanced-v1 encountered first
        # gets 3022, diamond-v1 encountered second gets 3023.
        plan = aa.plan_block_replacements(
            10,
            excluded_blocks=[
                (3001, "diamond-v1"),
                (3002, "diamond-v1"),
                (3002, "diamond-balanced-v1"),
            ],
        )
        self.assertEqual(plan["status"], "complete")
        self.assertEqual(plan["reserve_used"], [3021, 3022, 3023])
        self.assertEqual(
            [(e["seed"], e["topology"], e["role"], e["eligible"]) for e in plan["execution_log"][:7]],
            [
                (3001, "diamond-v1", "primary", False),
                (3001, "diamond-balanced-v1", "primary", True),
                (3021, "diamond-v1", "replacement", True),
                (3002, "diamond-balanced-v1", "primary", False),
                (3002, "diamond-v1", "primary", False),
                (3022, "diamond-balanced-v1", "replacement", True),
                (3023, "diamond-v1", "replacement", True),
            ],
        )
        # Eligible (3001, diamond-balanced-v1) was retained.
        self.assertIn(3001, plan["eligible_blocks_by_topology"]["diamond-balanced-v1"])
        self.assertNotIn(3001, plan["eligible_blocks_by_topology"]["diamond-v1"])
        self.assertEqual(len(plan["eligible_blocks_by_topology"]["diamond-v1"]), 10)
        self.assertEqual(len(plan["eligible_blocks_by_topology"]["diamond-balanced-v1"]), 10)

    def test_chained_replacement_failure_preserves_fifo_order(self):
        # Pilot (target_n=3): seed 3003 has both topologies fail; 3021 (for diamond-v1) also fails.
        # Queue order: diamond-v1 -> 3021 (fails, re-enqueued behind diamond-balanced-v1),
        # diamond-balanced-v1 -> 3022 (ok), then diamond-v1 -> 3023 (ok).
        plan = aa.plan_block_replacements(
            3,
            excluded_blocks=[
                (3003, "diamond-v1"),
                (3003, "diamond-balanced-v1"),
                (3021, "diamond-v1"),
            ],
        )
        self.assertEqual(plan["status"], "complete")
        self.assertEqual(plan["reserve_used"], [3021, 3022, 3023])
        self.assertEqual(
            [(e["seed"], e["topology"], e["eligible"]) for e in plan["execution_log"][4:]],
            [
                (3003, "diamond-v1", False),
                (3003, "diamond-balanced-v1", False),
                (3021, "diamond-v1", False),
                (3022, "diamond-balanced-v1", True),
                (3023, "diamond-v1", True),
            ],
        )
        self.assertEqual(plan["eligible_blocks_by_topology"]["diamond-v1"], [3001, 3002, 3023])
        self.assertEqual(
            plan["eligible_blocks_by_topology"]["diamond-balanced-v1"], [3001, 3002, 3022]
        )

    def test_reserve_depletion_is_hard_stop(self):
        # 21 exclusions across 20-seed reserve 3021..3040 must halt immediately upon depletion.
        exclusions = [(seed, "diamond-v1") for seed in range(3001, 3011)] + [
            (seed, "diamond-balanced-v1") for seed in range(3001, 3011)
        ] + [(3021, "diamond-v1")]
        plan = aa.plan_block_replacements(10, excluded_blocks=exclusions)
        self.assertEqual(plan["status"], "reserve-depleted")
        self.assertTrue(plan["halted"])
        self.assertEqual(plan["reserve_used"], list(range(3021, 3041)))
        self.assertEqual(plan["reserve_remaining"], [])
        self.assertEqual(len(plan["unreplaced_exclusions"]), 1)
        # Never fabricates a seed outside 3001..3040.
        self.assertTrue(all(3001 <= e["seed"] <= 3040 for e in plan["execution_log"]))

    def test_validation_guards(self):
        for bad_n in (0, 2, 9, 21):
            with self.assertRaises(ValueError):
                aa.plan_block_replacements(bad_n)
        with self.assertRaises(ValueError):
            aa.plan_block_replacements(10, excluded_blocks=[(3001, "unknown-topo")])
        with self.assertRaises(ValueError):
            aa.plan_block_replacements(
                10, excluded_blocks=[(3001, "diamond-v1"), (3001, "diamond-v1")]
            )
        with self.assertRaises(ValueError):
            aa.plan_block_replacements(10, excluded_blocks=[(3015, "diamond-v1")])
        for reserve in ((3041,), (3022, 3021), (3021, 3021)):
            with self.subTest(reserve=reserve), self.assertRaisesRegex(ValueError, "registered reserve"):
                aa.plan_block_replacements(10, reserve_seeds=reserve)


class S5PredictionScoringTest(unittest.TestCase):
    def _load_frozen_predicted_means(self) -> dict[str, dict[tuple[str, str], dict[str, float]]]:
        frozen = json.loads(FROZEN_PREDICTIONS.read_text(encoding="utf-8"))
        out: dict[str, dict[tuple[str, str], dict[str, float]]] = {"queue": {}, "fluid": {}}
        for cell in frozen["cells"].values():
            out[cell["model"]][(cell["topology"], cell["arm"])] = dict(cell["mean"])
        return out

    def test_common_24_cell_grid_scores_both_models_on_same_denominator(self):
        predicted = self._load_frozen_predicted_means()
        # Construct synthetic measured means matching the queue model's predictions
        # with an uncongested RTT baseline of 10.0 ms.
        measured = {}
        for key, qmean in predicted["queue"].items():
            measured[key] = {
                "congested_loss_pct": qmean["congested_loss_pct"],
                "route_changes": qmean["route_changes"],
                "uncongested_mean_rtt_ms": 10.0,
                "congested_p95_rtt_ms": 10.0 + qmean["p95_queue_delay_ms"],
                "reordering_pct": 0.0,  # must never enter S5
            }
        res = aa.score_s5_predictions(measured, predicted)
        self.assertEqual(res["total_grid_cells"], 24)
        self.assertEqual(res["common_denominator"], 24)
        self.assertTrue(res["grid_complete"])
        self.assertEqual(res["unscored_cells"], [])
        self.assertEqual(res["excluded_metrics"], ["reordering_pct", "reorder_exposed_pct"])
        self.assertEqual(res["models"]["queue"]["correct"], 24)
        self.assertEqual(res["models"]["queue"]["proportion"], 1.0)
        # Fluid predicts 0 queue delay -> misses the 6 cells with high queue delay (>200 ms),
        # matches the 2 cells with 0 queue delay (adaptiveflow-r1 & ablation on diamond-v1).
        self.assertEqual(res["models"]["fluid"]["denominator"], 24)
        self.assertEqual(res["models"]["fluid"]["by_metric"]["congested_p95_rtt_ms"]["correct"], 2)
        self.assertEqual(res["models"]["fluid"]["by_metric"]["congested_p95_rtt_ms"]["denominator"], 8)

    def test_frozen_tolerance_boundaries(self):
        pred = {
            "queue": {
                ("diamond-v1", "conventional"): {
                    "congested_loss_pct": 28.0,
                    "route_changes": 0.0,
                    "p95_queue_delay_ms": 90.0,
                },
                ("diamond-v1", "reactive"): {
                    "congested_loss_pct": 0.0,
                    "route_changes": 20.8,  # exactly +30% of 16.0
                    "p95_queue_delay_ms": 115.0,  # 10 + 115 = 125, exactly +25% of 100
                },
                ("diamond-v1", "adaptiveflow-r1"): {
                    "congested_loss_pct": 3.01,  # just outside +/-3 pp vs 0.0
                    "route_changes": 1.0,  # pred=1 uses +/-1 -> vs 2.0 passes
                    "p95_queue_delay_ms": 115.1,  # 10 + 115.1 = 125.1 > 125 -> fails
                },
            },
            "fluid": {
                ("diamond-v1", "conventional"): {
                    "congested_loss_pct": 31.0,  # exactly +3 pp vs 28.0 -> passes
                    "route_changes": 0.0,
                },
                ("diamond-v1", "reactive"): {
                    "congested_loss_pct": 0.0,
                    "route_changes": 20.81,  # > +30% of 16.0 -> fails
                },
                ("diamond-v1", "adaptiveflow-r1"): {
                    "congested_loss_pct": 0.0,
                    "route_changes": 1.0,
                },
            },
        }
        meas = {
            ("diamond-v1", "conventional"): {
                "congested_loss_pct": 28.0,
                "route_changes": 1.0,  # pred=0 -> +/-1 passes
                "uncongested_mean_rtt_ms": 10.0,
                "congested_p95_rtt_ms": 100.0,
            },
            ("diamond-v1", "reactive"): {
                "congested_loss_pct": 0.0,
                "route_changes": 16.0,
                "uncongested_mean_rtt_ms": 10.0,
                "congested_p95_rtt_ms": 100.0,
            },
            ("diamond-v1", "adaptiveflow-r1"): {
                "congested_loss_pct": 0.0,
                "route_changes": 2.0,
                "uncongested_mean_rtt_ms": 10.0,
                "congested_p95_rtt_ms": 100.0,
            },
        }
        res = aa.score_s5_predictions(meas, pred)
        self.assertEqual(res["common_denominator"], 9)
        self.assertFalse(res["grid_complete"])
        self.assertEqual(len(res["unscored_cells"]), 15)
        by_cell = {(c["topology"], c["arm"], c["metric"]): c for c in res["scored_cells"]}
        self.assertTrue(by_cell[("diamond-v1", "conventional", "route_changes")]["models"]["queue"]["correct"])
        self.assertTrue(by_cell[("diamond-v1", "reactive", "route_changes")]["models"]["queue"]["correct"])
        self.assertFalse(by_cell[("diamond-v1", "reactive", "route_changes")]["models"]["fluid"]["correct"])
        self.assertTrue(by_cell[("diamond-v1", "reactive", "congested_p95_rtt_ms")]["models"]["queue"]["correct"])
        self.assertFalse(by_cell[("diamond-v1", "adaptiveflow-r1", "congested_loss_pct")]["models"]["queue"]["correct"])
        self.assertTrue(by_cell[("diamond-v1", "adaptiveflow-r1", "route_changes")]["models"]["queue"]["correct"])
        self.assertFalse(by_cell[("diamond-v1", "adaptiveflow-r1", "congested_p95_rtt_ms")]["models"]["queue"]["correct"])

    def test_missing_prediction_excludes_cell_from_both_models_common_denominator(self):
        predicted = self._load_frozen_predicted_means()
        # Drop queue p95 delay on one cell -> both queue and fluid must exclude that RTT cell.
        del predicted["queue"][("diamond-v1", "reactive")]["p95_queue_delay_ms"]
        measured = {
            key: {
                "congested_loss_pct": 0.0,
                "route_changes": 0.0,
                "uncongested_mean_rtt_ms": 10.0,
                "congested_p95_rtt_ms": 10.0,
            }
            for key in predicted["fluid"]
        }
        res = aa.score_s5_predictions(measured, predicted)
        self.assertEqual(res["common_denominator"], 23)
        self.assertEqual(res["models"]["queue"]["denominator"], 23)
        self.assertEqual(res["models"]["fluid"]["denominator"], 23)
        self.assertEqual(len(res["unscored_cells"]), 1)
        self.assertEqual(res["unscored_cells"][0]["topology"], "diamond-v1")
        self.assertEqual(res["unscored_cells"][0]["arm"], "reactive")
        self.assertEqual(res["unscored_cells"][0]["metric"], "congested_p95_rtt_ms")

    def test_requires_both_models_and_zero_fluid_delay(self):
        predicted = self._load_frozen_predicted_means()
        with self.assertRaisesRegex(ValueError, "one queue model and one fluid model"):
            aa.score_s5_predictions({}, predicted, models=("queue", "queue"))
        predicted["fluid"][("diamond-v1", "conventional")]["p95_queue_delay_ms"] = 1.0
        with self.assertRaisesRegex(ValueError, "fluid queue delay is invalid"):
            aa.score_s5_predictions({}, predicted)


if __name__ == "__main__":
    unittest.main()
