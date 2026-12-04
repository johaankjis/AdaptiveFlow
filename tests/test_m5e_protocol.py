"""M5E protocol finalisation tests (Amendment 1 approval, companion, Findings 1 & 2).

All inputs are synthetic or read-only checks on frozen protocol files; nothing
here starts Mininet, OVS, a controller, or writes outside temporary directories.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from adaptiveflow import amendment_analysis as aa
from adaptiveflow import m4c
from adaptiveflow import reserve_companion as rc

REPO = Path(__file__).resolve().parents[1]
AMENDMENT_DOC = REPO / "docs" / "m4c-protocol-amendment-1.md"
FROZEN_PREDICTIONS = REPO / "protocol" / "m4c" / "predictions.json"
COMPANION_PREDICTIONS = REPO / "protocol" / "m4c" / "predictions-reserve-3021-3040.json"
EXPECTED_ORIGINAL_GIT_BLOB_SHA1 = "123d44f16664b779d0d11c09f38f1c142b6758a1"


def _git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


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


class ApprovalRecordAndFrozenArtifactsTest(unittest.TestCase):
    def test_original_predictions_unchanged_sha256_and_git_blob(self):
        raw = FROZEN_PREDICTIONS.read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            rc.ORIGINAL_PREDICTIONS_SHA256,
        )
        self.assertEqual(
            _git_blob_sha1(raw),
            EXPECTED_ORIGINAL_GIT_BLOB_SHA1,
        )

    def test_amendment_document_records_approvals_and_companion_fingerprint(self):
        text = AMENDMENT_DOC.read_text(encoding="utf-8")
        companion_sha256 = rc.sha256_file(COMPANION_PREDICTIONS)
        self.assertNotIn("DRAFT — PENDING JOHAAN APPROVAL; NOT ACTIVATED", text)
        self.assertIn("APPROVED (Johaan, 2026-12-04)", text)
        self.assertIn("mapleleaf-m4c-protocol-v1-amendment-1", text)
        self.assertIn("30 s", text)
        self.assertIn("2026-12-04", text)
        self.assertIn("Johaan", text)
        self.assertIn("protocol/m4c/predictions-reserve-3021-3040.json", text)
        self.assertIn(companion_sha256, text)
        self.assertIn(rc.ORIGINAL_PREDICTIONS_SHA256, text)


class ReserveCompanionTest(unittest.TestCase):
    def test_companion_builds_are_byte_identical_and_wrap_frozen_generator(self):
        first = rc.build_reserve_companion()
        second = rc.build_reserve_companion()
        first_bytes = rc.serialize_reserve_companion(first).encode("utf-8")
        second_bytes = rc.serialize_reserve_companion(second).encode("utf-8")
        self.assertEqual(first_bytes, second_bytes)
        self.assertEqual(first["amendment_id"], rc.AMENDMENT_ID)
        self.assertEqual(first["protocol_id"], m4c.PROTOCOL["protocol_id"])
        self.assertEqual(first["seed_range"], {"start": 3021, "end": 3040})
        self.assertEqual(first["seeds"], list(range(3021, 3041)))
        self.assertEqual(first["original_predictions_sha256"], rc.ORIGINAL_PREDICTIONS_SHA256)
        self.assertEqual(first["generator"], rc.GENERATOR_REF)
        self.assertEqual(
            first["predictions"],
            m4c.pre_registered_predictions(blocks=range(3021, 3041)),
        )

    def test_committed_companion_verifies_and_matches_canonical_serialization(self):
        self.assertTrue(COMPANION_PREDICTIONS.is_file())
        report = rc.verify_reserve_companion(COMPANION_PREDICTIONS)
        self.assertTrue(report["verified"])
        self.assertEqual(report["status"], "verified")
        self.assertTrue(report["exact_bytes_match"])
        self.assertTrue(report["original_predictions_match"])
        self.assertEqual(report["reasons"], [])
        raw = COMPANION_PREDICTIONS.read_text(encoding="utf-8")
        self.assertEqual(
            raw,
            json.dumps(json.loads(raw), indent=2, sort_keys=True) + "\n",
        )

    def test_write_refuses_existing_path_and_verify_detects_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "predictions-reserve-3021-3040.json"
            written = rc.write_reserve_companion(target)
            self.assertEqual(written["sha256"], rc.sha256_file(COMPANION_PREDICTIONS))

            ok_report = rc.verify_reserve_companion(target)
            self.assertTrue(ok_report["verified"])

            with self.assertRaises(FileExistsError):
                rc.write_reserve_companion(target)

            # Tamper a single byte in the companion file -> verify must fail.
            tampered = target.read_text(encoding="utf-8").replace(
                '"block_seed": 3021', '"block_seed": 3022', 1
            )
            target.write_text(tampered, encoding="utf-8")
            bad_report = rc.verify_reserve_companion(target)
            self.assertFalse(bad_report["verified"])
            self.assertEqual(bad_report["status"], "invalid")
            self.assertFalse(bad_report["exact_bytes_match"])
            self.assertTrue(bad_report["reasons"])

            # Tampered original predictions file -> verify must fail on original sha256.
            fake_orig = Path(tmp) / "fake-predictions.json"
            fake_orig.write_text('{"tampered": true}\n', encoding="utf-8")
            orig_mismatch = rc.verify_reserve_companion(
                COMPANION_PREDICTIONS,
                original_predictions_path=fake_orig,
            )
            self.assertFalse(orig_mismatch["verified"])
            self.assertFalse(orig_mismatch["original_predictions_match"])

            # Missing companion file -> status missing, verified False.
            missing_report = rc.verify_reserve_companion(Path(tmp) / "does-not-exist.json")
            self.assertFalse(missing_report["verified"])
            self.assertEqual(missing_report["status"], "missing")


class ExactPilotSampleSizeBoundaryTest(unittest.TestCase):
    def _zero_pilot(self, fallback: bool = False) -> dict[str, list[aa.RealInput]]:
        keys = aa.ACTIVE_FAMILY_REORDERING_FALLBACK if fallback else aa.ACTIVE_FAMILY_FULL
        return {k: [0, 0, 0] for k in keys}

    def test_exact_integer_boundary_12_does_not_round_up_unlike_float_path(self):
        # For [0, 6c, 6c], mean = 4c, variance(ddof=1) = ((16 + 4 + 4)/2) c^2 = 12 c^2.
        # Choosing c = (125 * delta) / 396 yields exact raw_n = (396/125)^2 * 12 c^2 / delta^2 = 12.
        delta = 5
        c = Fraction(125 * delta, 396)
        exact_vals = [Fraction(0), 6 * c, 6 * c]

        # Confirm the old IEEE-754 float path rounded up to 13 on the same input.
        float_vals = [float(v) for v in exact_vals]
        mean_f = sum(float_vals) / 3.0
        var_f = sum((v - mean_f) ** 2 for v in float_vals) / 2.0
        old_raw_n = ((2.326 + 0.842) * math.sqrt(var_f) / float(delta)) ** 2
        self.assertGreater(old_raw_n, 12.0)
        self.assertEqual(math.ceil(old_raw_n), 13)

        # Exact rational implementation keeps raw_n == 12 -> ceil_n == 12, common_n == 12.
        data = self._zero_pilot()
        data["H1a"] = exact_vals
        res = aa.compute_pilot_sample_size(data)
        h1a = res["per_hypothesis"]["H1a"]
        self.assertEqual(h1a["raw_n_exact"], "12/1")
        self.assertEqual(h1a["raw_n"], 12.0)
        self.assertEqual(h1a["ceil_n"], 12)
        self.assertIsInstance(h1a["sd_ddof1"], float)
        self.assertAlmostEqual(h1a["sd_ddof1"], math.sqrt(12.0) * float(c), places=12)
        self.assertEqual(res["uncapped_n"], 12)
        self.assertEqual(res["common_n"], 12)
        self.assertFalse(res["capped_at_floor"])
        self.assertFalse(res["capped_at_ceiling"])

    def test_exact_integer_boundary_9_on_h3a_does_not_round_up_to_10(self):
        # For [-a, 0, a] with a = 125 * 1 * 3 / 396 = 125/132 and delta = 1:
        # exact raw_n = 9 -> ceil_n = 9 -> floored to 10 (capped_at_floor=True).
        a = Fraction(125, 132)
        exact_vals = [-a, Fraction(0), a]

        # Old float path yielded 9.000000000000004 -> ceil_n = 10 (capped_at_floor=False).
        float_vals = [float(v) for v in exact_vals]
        mean_f = sum(float_vals) / 3.0
        var_f = sum((v - mean_f) ** 2 for v in float_vals) / 2.0
        old_raw_n = ((2.326 + 0.842) * math.sqrt(var_f) / 1.0) ** 2
        self.assertGreater(old_raw_n, 9.0)
        self.assertEqual(math.ceil(old_raw_n), 10)

        data = self._zero_pilot()
        data["H3a"] = exact_vals
        res = aa.compute_pilot_sample_size(data)
        h3a = res["per_hypothesis"]["H3a"]
        self.assertEqual(h3a["raw_n_exact"], "9/1")
        self.assertEqual(h3a["ceil_n"], 9)
        self.assertEqual(res["uncapped_n"], 9)
        self.assertEqual(res["common_n"], 10)
        self.assertTrue(res["capped_at_floor"])

    def test_exact_integer_boundary_16_and_decimal_inputs(self):
        a = Fraction(125 * 5 * 4, 396)
        data = self._zero_pilot()
        data["H2"] = [-a, Fraction(0), a]
        data["H1b"] = [Decimal("-10.0"), Decimal("-15.0"), Decimal("-20.0")]
        res = aa.compute_pilot_sample_size(data)
        self.assertEqual(res["per_hypothesis"]["H2"]["raw_n_exact"], "16/1")
        self.assertEqual(res["per_hypothesis"]["H2"]["ceil_n"], 16)
        self.assertEqual(res["per_hypothesis"]["H1b"]["raw_n_exact"], "156816/15625")
        self.assertEqual(res["per_hypothesis"]["H1b"]["ceil_n"], 11)
        self.assertEqual(res["common_n"], 16)


class TiesZerosAndAllZeroTest(unittest.TestCase):
    def test_ties_and_dropped_zeros_match_bruteforce_oracle(self):
        cases = [
            [-4, -4, 0, 0, -4, 4, -2, -2, 0, -2],
            [0, -1, 1, -1, 0, -3, -3, -3, 0, 0],
            [-5, -5, -5, -5, -5, -5, -5, 0, 0, 0],
            [Fraction(-3, 4), Fraction(3, 4), Fraction(0), Fraction(-3, 4), Fraction(-3, 2)],
        ]
        for diffs in cases:
            exact_in = [Fraction(x) for x in diffs]
            exp_m, exp_left, exp_right, exp_two = _brute_force_wilcoxon(exact_in)
            for alt, exp_p in (("less", exp_left), ("greater", exp_right), ("two-sided", exp_two)):
                with self.subTest(diffs=diffs, alt=alt):
                    res = aa.exact_wilcoxon_signed_rank(diffs, alternative=alt)
                    self.assertEqual(res["n_nonzero"], exp_m)
                    self.assertEqual(res["n_zeros"], len(diffs) - exp_m)
                    self.assertEqual(
                        res["p_value_exact"], f"{exp_p.numerator}/{exp_p.denominator}"
                    )

    def test_all_zero_inputs_test_and_inversion_ci(self):
        for n in (3, 5, 6, 10, 20):
            with self.subTest(n=n):
                w = aa.exact_wilcoxon_signed_rank([0.0] * n, alternative="less")
                self.assertEqual(w["n_nonzero"], 0)
                self.assertEqual(w["n_zeros"], n)
                self.assertEqual(w["p_value_exact"], "1/1")
                self.assertEqual(w["min_attainable_p_exact"], "1/1")

                ci = aa.hodges_lehmann_estimate_and_ci([0.0] * n, alpha=0.05)
                self.assertEqual(ci["estimate"], 0.0)
                if n <= 5:
                    self.assertTrue(ci["unbounded"])
                    self.assertIsNone(ci["lower"])
                    self.assertIsNone(ci["upper"])
                else:
                    self.assertFalse(ci["unbounded"])
                    self.assertEqual(ci["lower"], 0.0)
                    self.assertEqual(ci["upper"], 0.0)


class ReplacementAndIncompleteBlocksTest(unittest.TestCase):
    def _full_arms(self) -> list[str]:
        return list(aa.ARMS)

    def test_missing_arm_excludes_and_replaces_full_block_while_keeping_other_topology(self):
        completed: dict[tuple[int, str], list[str]] = {}
        for seed in range(3001, 3011):
            for topo in aa.TOPOLOGIES:
                completed[(seed, topo)] = self._full_arms()
        # Drop one arm from (3001, "diamond-v1") -> block is incomplete and must be replaced.
        completed[(3001, "diamond-v1")] = ["conventional", "reactive", "adaptiveflow-r1"]
        # Supply the complete replacement block on reserve seed 3021.
        completed[(3021, "diamond-v1")] = self._full_arms()

        plan = aa.plan_block_replacements(10, completed_arms_by_block=completed)
        self.assertEqual(plan["status"], "complete")
        self.assertFalse(plan["halted"])
        self.assertEqual(plan["reserve_used"], [3021])
        self.assertEqual(len(plan["incomplete_blocks"]), 1)
        inc = plan["incomplete_blocks"][0]
        self.assertEqual((inc["seed"], inc["topology"]), (3001, "diamond-v1"))
        self.assertEqual(inc["reason"], "missing-arms")
        self.assertEqual(inc["missing_arms"], ["adaptiveflow-r1-no-forecast"])
        # Eligible (3001, "diamond-balanced-v1") was retained; (3001, "diamond-v1") was replaced by 3021.
        self.assertIn(3001, plan["eligible_blocks_by_topology"]["diamond-balanced-v1"])
        self.assertNotIn(3001, plan["eligible_blocks_by_topology"]["diamond-v1"])
        self.assertIn(3021, plan["eligible_blocks_by_topology"]["diamond-v1"])
        self.assertEqual(len(plan["eligible_blocks_by_topology"]["diamond-v1"]), 10)
        self.assertEqual(len(plan["eligible_blocks_by_topology"]["diamond-balanced-v1"]), 10)

    def test_missing_topology_block_is_incomplete_and_replaced_fifo(self):
        completed: dict[tuple[int, str], list[str]] = {}
        for seed in range(3001, 3004):
            for topo in aa.TOPOLOGIES:
                completed[(seed, topo)] = self._full_arms()
        # Omit (3002, "diamond-balanced-v1") entirely (missing topology block).
        del completed[(3002, "diamond-balanced-v1")]
        # Make replacement 3021 also incomplete (missing reactive), so 3022 is drawn next.
        completed[(3021, "diamond-balanced-v1")] = [
            "conventional",
            "adaptiveflow-r1",
            "adaptiveflow-r1-no-forecast",
        ]
        completed[(3022, "diamond-balanced-v1")] = self._full_arms()

        plan = aa.plan_block_replacements(3, completed_arms_by_block=completed)
        self.assertEqual(plan["status"], "complete")
        self.assertEqual(plan["reserve_used"], [3021, 3022])
        self.assertEqual(
            [(b["seed"], b["topology"], b["reason"]) for b in plan["incomplete_blocks"]],
            [
                (3002, "diamond-balanced-v1", "missing-topology-block"),
                (3021, "diamond-balanced-v1", "missing-arms"),
            ],
        )
        # (3002, "diamond-v1") remained intact and eligible.
        self.assertEqual(plan["eligible_blocks_by_topology"]["diamond-v1"], [3001, 3002, 3003])
        self.assertEqual(
            plan["eligible_blocks_by_topology"]["diamond-balanced-v1"], [3001, 3022, 3003]
        )

    def test_find_incomplete_blocks_and_validation_guards(self):
        scheduled = [(3001, "diamond-v1"), (3001, "diamond-balanced-v1")]
        completed = {
            (3001, "diamond-v1"): ["conventional", "reactive"],
        }
        report = aa.find_incomplete_blocks(scheduled, completed)
        self.assertEqual(report["complete_blocks"], [])
        self.assertEqual(
            report["excluded_blocks"],
            [(3001, "diamond-v1"), (3001, "diamond-balanced-v1")],
        )
        self.assertEqual(report["incomplete_blocks"][0]["reason"], "missing-arms")
        self.assertEqual(report["incomplete_blocks"][1]["reason"], "missing-topology-block")

        with self.assertRaisesRegex(ValueError, "unknown arm"):
            aa.find_incomplete_blocks(scheduled, {(3001, "diamond-v1"): ["unknown-arm"]})
        with self.assertRaisesRegex(ValueError, "never scheduled"):
            aa.plan_block_replacements(
                3,
                completed_arms_by_block={
                    **{(s, t): self._full_arms() for s in range(3001, 3004) for t in aa.TOPOLOGIES},
                    (3015, "diamond-v1"): self._full_arms(),
                },
            )


class MatchedSeedS5ScoringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.primary_doc = json.loads(FROZEN_PREDICTIONS.read_text(encoding="utf-8"))
        cls.companion_doc = json.loads(COMPANION_PREDICTIONS.read_text(encoding="utf-8"))
        cls.index = aa.extract_per_seed_predictions(cls.primary_doc, cls.companion_doc)

    def _perfect_queue_measurement(self, topo: str, arm: str, seed: int) -> dict[str, float]:
        q = self.index["queue"][(topo, arm, seed)]
        return {
            "congested_loss_pct": q["congested_loss_pct"],
            "route_changes": q["route_changes"],
            "uncongested_mean_rtt_ms": 10.0,
            "congested_p95_rtt_ms": 10.0 + q["p95_queue_delay_ms"],
            "reordering_pct": 1.25,  # must never enter S5
        }

    def test_matched_seed_uses_primary_and_companion_predictions_across_24_cells(self):
        # Mix primary seeds (3001, 3002) with reserve replacement seeds (3021, 3040).
        seeds_by_topo = {
            "diamond-v1": [3001, 3021],
            "diamond-balanced-v1": [3002, 3040],
        }
        measured = {}
        for topo, seeds in seeds_by_topo.items():
            for arm in aa.ARMS:
                for seed in seeds:
                    measured[(topo, arm, seed)] = self._perfect_queue_measurement(topo, arm, seed)

        res = aa.score_s5_matched_seeds(measured)
        self.assertEqual(res["total_grid_cells"], 24)
        self.assertEqual(res["common_denominator"], 24)
        self.assertTrue(res["grid_complete"])
        self.assertEqual(res["excluded_metrics"], ["reordering_pct", "reorder_exposed_pct"])
        self.assertEqual(res["models"]["queue"]["correct"], 24)
        self.assertEqual(res["models"]["queue"]["proportion"], 1.0)
        # Fluid predicts 0 queue delay -> matches only the 2 diamond-v1 adaptiveflow RTT cells.
        self.assertEqual(res["models"]["fluid"]["denominator"], 24)
        self.assertEqual(
            res["models"]["fluid"]["by_metric"]["congested_p95_rtt_ms"]["correct"], 2
        )
        self.assertEqual(
            res["prediction_sources_by_seed"],
            {
                3001: "primary",
                3002: "primary",
                3021: "reserve-companion",
                3040: "reserve-companion",
            },
        )
        # 8 cells * 2 seeds * 3 metrics = 48 per-seed matched comparisons.
        self.assertEqual(res["per_seed_summary"]["queue"]["denominator"], 48)
        self.assertEqual(res["per_seed_summary"]["queue"]["correct"], 48)
        self.assertEqual(res["per_seed_summary"]["fluid"]["denominator"], 48)

    def test_matched_seed_scoring_differs_from_unmatched_primary_mean_on_reserve_seed(self):
        # Pick the reserve seed in 3021..3040 whose queue congested_loss_pct on
        # (diamond-v1, conventional) is farthest from the 3001..3020 primary mean (~28.13%).
        primary_mean_loss = self.primary_doc["cells"]["diamond-v1|conventional|queue"]["mean"][
            "congested_loss_pct"
        ]
        extreme_seed = max(
            range(3021, 3041),
            key=lambda s: abs(
                self.index["queue"][("diamond-v1", "conventional", s)]["congested_loss_pct"]
                - primary_mean_loss
            ),
        )
        seed_loss = self.index["queue"][("diamond-v1", "conventional", extreme_seed)][
            "congested_loss_pct"
        ]
        # Verify the spread exceeds the +/-3 pp S5 loss tolerance.
        self.assertGreater(abs(seed_loss - primary_mean_loss), 3.0)

        measured = {
            ("diamond-v1", "conventional", extreme_seed): self._perfect_queue_measurement(
                "diamond-v1", "conventional", extreme_seed
            )
        }
        res = aa.score_s5_matched_seeds(measured)
        self.assertEqual(res["common_denominator"], 3)
        self.assertEqual(res["models"]["queue"]["correct"], 3)
        self.assertEqual(res["prediction_sources_by_seed"], {extreme_seed: "reserve-companion"})
        by_metric = {c["metric"]: c for c in res["scored_cells"]}
        self.assertTrue(by_metric["congested_loss_pct"]["models"]["queue"]["correct"])
        self.assertAlmostEqual(
            by_metric["congested_loss_pct"]["models"]["queue"]["predicted"],
            seed_loss,
            places=12,
        )

    def test_rejects_unmatched_seeds_and_missing_companion_with_error(self):
        valid_row = {
            "congested_loss_pct": 28.0,
            "route_changes": 0.0,
            "uncongested_mean_rtt_ms": 10.0,
            "congested_p95_rtt_ms": 860.0,
        }
        for bad_seed in (3000, 3041, 9999):
            with self.subTest(bad_seed=bad_seed):
                with self.assertRaisesRegex(ValueError, "unmatched seed"):
                    aa.score_s5_matched_seeds(
                        {
                            ("diamond-v1", "conventional", 3001): self._perfect_queue_measurement(
                                "diamond-v1", "conventional", 3001
                            ),
                            ("diamond-v1", "conventional", bad_seed): valid_row,
                        }
                    )

        # Passing primary_predictions alone (without reserve_companion) must reject seed 3021.
        with self.assertRaisesRegex(ValueError, "unmatched seed 3021"):
            aa.score_s5_matched_seeds(
                {("diamond-v1", "conventional", 3021): valid_row},
                primary_predictions=self.primary_doc,
            )

    def test_incomplete_seed_metric_marks_cell_unscored_without_silent_dropping(self):
        measured = {
            ("diamond-v1", "conventional", 3001): self._perfect_queue_measurement(
                "diamond-v1", "conventional", 3001
            ),
            ("diamond-v1", "conventional", 3021): {
                **self._perfect_queue_measurement("diamond-v1", "conventional", 3021),
                "congested_loss_pct": None,
            },
        }
        res = aa.score_s5_matched_seeds(measured)
        # Only route_changes and congested_p95_rtt_ms are scored for (diamond-v1, conventional);
        # congested_loss_pct must be unscored in both models (never silently drops seed 3021).
        scored_metrics = [
            c["metric"]
            for c in res["scored_cells"]
            if (c["topology"], c["arm"]) == ("diamond-v1", "conventional")
        ]
        self.assertEqual(sorted(scored_metrics), ["congested_p95_rtt_ms", "route_changes"])
        self.assertEqual(len(res["per_seed_unscored"]), 1)
        self.assertEqual(res["per_seed_unscored"][0]["seed"], 3021)
        self.assertEqual(res["per_seed_unscored"][0]["metric"], "congested_loss_pct")


if __name__ == "__main__":
    unittest.main()
