"""Tests for the M6A.2 measured analysis entry point (Track B).

All "measured-looking" inputs in these tests are synthetic in-memory
structures injected through the loader seams (collector / summary reader /
manifest reader): no fake ``measured`` capture file is ever created inside
the repository. The recorded operator summary quotes only
``adaptiveflow/validation.py`` ``RECORDED_M4B``; the run directories of the
same names under ``/tmp/mdemo-study-artifacts`` are synthetic fixtures
(``execution_mode: offline-dry-run``) and are used here only as READ-ONLY
negative inputs (they must be refused), never as measured evidence.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adaptiveflow import measured_analysis as ma  # noqa: E402
from scripts import run_m6a2_analysis as cli  # noqa: E402

TOPOLOGIES = ("diamond-v1", "diamond-balanced-v1")
ARMS = ma.ARMS


# ---------------------------------------------------------------------------
# Synthetic measured-looking input builders (in memory, injected)
# ---------------------------------------------------------------------------


def capture_document(
    *,
    reordering_pct=0.4,
    congested_p95_rtt_ms=6.0,
    uncongested_mean_rtt_ms=1.1,
    transitions=3,
    censored=(),
):
    return {
        "reordering_by_phase": {
            "congested": {"flows": {}, "out_of_order_pct": reordering_pct},
        },
        "probe_rtt_by_phase": {
            "uncongested": {
                "sample_count": 40,
                "rtt_mean_ms": uncongested_mean_rtt_ms,
                "rtt_p95_ms": 1.25,
            },
            "congested": {
                "sample_count": 40,
                "rtt_mean_ms": 4.2,
                "rtt_p95_ms": congested_p95_rtt_ms,
            },
        },
        "transitions": [
            {"transition_id": f"swap-{index + 1:03d}"} for index in range(transitions)
        ],
        "m6a1_diagnostics": {"censored_transitions": list(censored)},
    }


def readiness(run_dir="run", *, kind="measured", ready=True, reasons=(), capture=None):
    return {
        "schema": "mapleleaf.m5e-collection-readiness-v1",
        "status": "ready" if ready else "blocked",
        "ready": ready,
        "capture_kind": kind,
        "fixture_marker": "capture/FIXTURE" if kind == "synthetic" else None,
        "source_execution_mode": "live-mininet",
        "run_dir": str(run_dir),
        "reasons": list(reasons),
        "capture": capture,
        "validation": None,
    }


def summary_document(
    *,
    seed=3001,
    topology="diamond-v1",
    policy_id="conventional-shortest-path",
    execution_mode="live-mininet",
    execution_verified=True,
    configured_policy=None,
    route_changes=0,
    congested_loss_pct=26.0,
    uncongested_loss_pct=0.4,
):
    return {
        "schema": "mapleleaf.summary-v1",
        "execution_mode": execution_mode,
        "seed": seed,
        "topology_id": topology,
        "policy_id": policy_id,
        "workload_id": "workload-seed",
        "policy_execution": {
            "configured_policy": configured_policy or policy_id,
            "execution_verified": execution_verified,
            "route_change_count": route_changes,
            "decision_record_count": 0,
        },
        "phases": {
            "congested": {
                "aggregate": {"loss_pct": congested_loss_pct, "goodput_bps": 9_600_000}
            },
            "uncongested": {
                "aggregate": {"loss_pct": uncongested_loss_pct, "goodput_bps": 5_096_000}
            },
        },
    }


def manifest_document(
    *,
    policy_id="conventional-shortest-path",
    notes="m6a1 purpose: pilot; authorized by: Johaan",
):
    return {"policy": {"policy_id": policy_id}, "provenance": {"notes": notes}}


_DEFAULT_SUMMARY = summary_document
_DEFAULT_MANIFEST = manifest_document


def collector_returning(readiness_document):
    def collector(run_dir, *, source_execution_mode):
        assert source_execution_mode == "live-mininet"
        return readiness_document
    return collector


def eligible_record(seed, topology, arm):
    """A loaded, eligible measured trial record (the loader's output shape)."""
    return {
        "schema": ma.TRIAL_RECORD_SCHEMA,
        "run_dir": f"/tmp/trials/{topology}-{seed}-{arm}",
        "source_execution_mode": "live-mininet",
        "capture_kind": "measured",
        "evidence_kind": "measured",
        "ready": True,
        "fixture_marker": None,
        "eligible": True,
        "exclusion_reasons": [],
        "seed": seed,
        "topology": topology,
        "arm": arm,
        "policy_id": ma.PROTOCOL_ARM_POLICY[arm],
        "purpose": "pilot",
        "authorized_by": "Johaan",
        "execution_verified": True,
        "metrics": {
            "congested_loss_pct": 10.0,
            "uncongested_loss_pct": 0.4,
            "congested_goodput_bps": 9_600_000,
            "uncongested_goodput_bps": 5_096_000,
            "route_changes": 3,
            "reordering_pct": 0.5,
            "congested_p95_rtt_ms": 6.0,
            "uncongested_mean_rtt_ms": 1.0,
        },
    }


def ineligible_record(seed, topology, arm, reason="capture not ready: broken"):
    record = eligible_record(seed, topology, arm)
    record["eligible"] = False
    record["ready"] = False
    record["exclusion_reasons"] = [reason]
    record["metrics"] = None
    return record


def synthetic_record(seed=3001, topology="diamond-v1", arm="conventional"):
    record = eligible_record(seed, topology, arm)
    record["capture_kind"] = "synthetic"
    record["evidence_kind"] = "synthetic"
    record["ready"] = False
    record["fixture_marker"] = "capture/FIXTURE"
    record["eligible"] = False
    record["exclusion_reasons"] = [
        "capture is a synthetic fixture (marker capture/FIXTURE): a synthetic "
        "capture is never eligible for measured analysis"
    ]
    record["metrics"] = None
    return record


def block_records(seed, topology, *, mutate=None):
    records = {arm: eligible_record(seed, topology, arm) for arm in ARMS}
    if mutate is not None:
        mutate(records)
    return list(records.values())


def full_dataset(block_seeds, *, loss_for=None):
    """Every four-arm block, both topologies, for each seed (all eligible)."""
    records = []
    for topology in TOPOLOGIES:
        for seed in block_seeds:
            for arm in ARMS:
                record = eligible_record(seed, topology, arm)
                if loss_for is not None:
                    record["metrics"]["congested_loss_pct"] = loss_for(seed, arm)
                records.append(record)
    return records


def trial_dir_names():
    """The block runner's per-trial directory names, in frozen arm order."""
    return [
        f"{index + 1}-{ma.PROTOCOL_ARM_POLICY[arm]}" for index, arm in enumerate(ARMS)
    ]


class TempDirs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="m6a2-analysis-test-")
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)


# ---------------------------------------------------------------------------
# 1. Loader: eligibility gates (each failure recorded, never imputed)
# ---------------------------------------------------------------------------


class LoadMeasuredTrialTestCase(TempDirs):
    def load(self, *, readiness_document=None, summary_document=None,
             manifest_document=None):
        run_dir = self.root / "trial-a"
        run_dir.mkdir(exist_ok=True)
        return ma.load_measured_trial(
            run_dir,
            collector=collector_returning(
                readiness_document
                if readiness_document is not None
                else readiness(run_dir, capture=capture_document())
            ),
            summary_reader=lambda path: (
                summary_document if summary_document is not None
                else _DEFAULT_SUMMARY()
            ),
            manifest_reader=lambda path: (
                manifest_document if manifest_document is not None
                else _DEFAULT_MANIFEST()
            ),
        )

    def test_happy_path_is_eligible_with_metrics(self):
        record = self.load(
            summary_document=summary_document(
                policy_id="reactive-congestion-v1", route_changes=3
            ),
            manifest_document=manifest_document(policy_id="reactive-congestion-v1"),
        )
        self.assertTrue(record["eligible"], record["exclusion_reasons"])
        self.assertEqual(record["capture_kind"], "measured")
        self.assertEqual(record["evidence_kind"], "measured")
        self.assertEqual(record["arm"], "reactive")
        self.assertEqual(record["topology"], "diamond-v1")
        self.assertEqual(record["seed"], 3001)
        self.assertEqual(record["purpose"], "pilot")
        self.assertEqual(record["authorized_by"], "Johaan")
        metrics = record["metrics"]
        self.assertEqual(metrics["congested_loss_pct"], 26.0)
        self.assertEqual(metrics["uncongested_loss_pct"], 0.4)
        self.assertEqual(metrics["route_changes"], 3)
        self.assertEqual(metrics["reordering_pct"], 0.4)
        self.assertEqual(metrics["congested_p95_rtt_ms"], 6.0)
        self.assertEqual(metrics["uncongested_mean_rtt_ms"], 1.1)

    def test_conventional_route_changes_must_be_zero(self):
        record = self.load(summary_document=summary_document(route_changes=2))
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("conventional arm reports route changes" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_execution_not_verified_excludes(self):
        record = self.load(
            summary_document=summary_document(execution_verified=False)
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("execution_verified is false" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_capture_not_ready_excludes_with_collector_reasons(self):
        run_dir = self.root / "trial-a"
        run_dir.mkdir(exist_ok=True)
        record = ma.load_measured_trial(
            run_dir,
            collector=collector_returning(readiness(
                run_dir, ready=False,
                reasons=["missing: capture/clock_anchor.json - no anchor"],
            )),
            summary_reader=lambda path: summary_document(),
            manifest_reader=lambda path: manifest_document(),
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("capture not ready: missing: capture/clock_anchor.json" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_synthetic_capture_is_never_eligible(self):
        run_dir = self.root / "trial-a"
        run_dir.mkdir(exist_ok=True)
        record = ma.load_measured_trial(
            run_dir,
            collector=collector_returning(readiness(
                run_dir, kind="synthetic", ready=True, capture=capture_document(),
            )),
            summary_reader=lambda path: summary_document(),
            manifest_reader=lambda path: manifest_document(),
        )
        self.assertEqual(record["capture_kind"], "synthetic")
        self.assertEqual(record["evidence_kind"], "synthetic")
        self.assertFalse(record["eligible"])
        self.assertIsNone(record["metrics"])
        self.assertTrue(
            any("synthetic fixture" in r and "never eligible" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_unknown_capture_kind_excludes(self):
        record = self.load(
            readiness_document=readiness(self.root / "trial-a", kind="mystery")
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("is not 'measured'" in r for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_offline_execution_mode_excludes(self):
        record = self.load(
            summary_document=summary_document(execution_mode="offline-dry-run")
        )
        self.assertFalse(record["eligible"])
        # An offline-dry-run source is synthetic/offline evidence, never
        # measured evidence, even though the unmarked directory collects
        # with capture_kind "measured".
        self.assertEqual(record["evidence_kind"], "synthetic")
        self.assertEqual(record["capture_kind"], "measured")
        self.assertTrue(
            any("offline-dry-run" in r and "never eligible for measured analysis" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_non_protocol_seed_excludes(self):
        record = self.load(summary_document=summary_document(seed=42))
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("seed 42 is outside the protocol seeds 3001-3040" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_non_pilot_validation_purpose_excludes(self):
        record = self.load(
            manifest_document=manifest_document(
                notes="m6a1 purpose: non-pilot-validation"
            )
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("'non-pilot-validation'" in r and "NEVER eligible" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_missing_purpose_note_excludes(self):
        record = self.load(
            manifest_document=manifest_document(notes="nothing here")
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("no m6a1 purpose is recorded" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_pilot_without_approver_excludes(self):
        record = self.load(
            manifest_document=manifest_document(notes="m6a1 purpose: pilot")
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("no recorded approver" in r for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_missing_manifest_excludes(self):
        def missing(path):
            raise FileNotFoundError(path)
        run_dir = self.root / "trial-a"
        run_dir.mkdir(exist_ok=True)
        record = ma.load_measured_trial(
            run_dir,
            collector=collector_returning(readiness(run_dir, capture=capture_document())),
            summary_reader=lambda path: summary_document(),
            manifest_reader=missing,
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("missing: manifest.json" in r for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_identity_mismatch_excludes(self):
        record = self.load(
            summary_document=summary_document(
                policy_id="reactive-congestion-v1",
                configured_policy="conventional-shortest-path",
                route_changes=3,
            )
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("policy identity inconsistent" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_manifest_policy_mismatch_excludes(self):
        record = self.load(
            manifest_document=manifest_document(policy_id="reactive-congestion-v1")
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("manifest policy_id" in r and "differs from summary policy_id" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_unknown_topology_excludes(self):
        record = self.load(summary_document=summary_document(topology="diamond-v2"))
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("not a frozen M4C topology" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_route_corroboration_mismatch_excludes(self):
        record = self.load(
            summary_document=summary_document(
                policy_id="reactive-congestion-v1", route_changes=5
            ),
            manifest_document=manifest_document(policy_id="reactive-congestion-v1"),
        )
        self.assertFalse(record["eligible"])
        self.assertTrue(
            any("route-change corroboration failed" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_collector_refusal_is_recorded(self):
        def refusing(run_dir, *, source_execution_mode):
            raise ValueError("run directory does not exist")
        record = ma.load_measured_trial(
            self.root / "not-there",
            collector=refusing,
            summary_reader=lambda path: summary_document(),
            manifest_reader=lambda path: manifest_document(),
        )
        self.assertFalse(record["eligible"])
        self.assertEqual(record["capture_kind"], "unknown")
        self.assertTrue(
            any("collector refused the run directory" in r
                for r in record["exclusion_reasons"]),
            record["exclusion_reasons"],
        )

    def test_formal_purpose_with_approver_is_confirmatory_eligible(self):
        record = self.load(
            manifest_document=manifest_document(
                notes="m6a1 purpose: formal; authorized by: Johaan"
            )
        )
        self.assertTrue(record["eligible"], record["exclusion_reasons"])


# ---------------------------------------------------------------------------
# 2. Block assembly and the whole-block exclusion rule
# ---------------------------------------------------------------------------


class AssembleBlocksTestCase(unittest.TestCase):
    def test_whole_block_excluded_other_topology_retained(self):
        records = []
        for topology in TOPOLOGIES:
            for seed in (3001, 3002):
                for arm in ARMS:
                    record = eligible_record(seed, topology, arm)
                    if seed == 3002 and topology == "diamond-v1" and arm == "reactive":
                        record["eligible"] = False
                        record["exclusion_reasons"] = [
                            "policy_execution.execution_verified is false"
                        ]
                        record["metrics"] = None
                    records.append(record)
        blocks = ma.assemble_blocks(records)
        by_key = {(b["seed"], b["topology"]): b for b in blocks}
        self.assertTrue(by_key[(3001, "diamond-v1")]["eligible"])
        self.assertTrue(by_key[(3001, "diamond-balanced-v1")]["eligible"])
        self.assertFalse(by_key[(3002, "diamond-v1")]["eligible"])
        self.assertEqual(by_key[(3002, "diamond-v1")]["ineligible_arms"], ["reactive"])
        # The unaffected topology on the same seed stays eligible.
        self.assertTrue(by_key[(3002, "diamond-balanced-v1")]["eligible"])

    def test_missing_arm_excludes_whole_block(self):
        records = [
            eligible_record(3001, "diamond-v1", arm)
            for arm in ARMS if arm != "adaptiveflow-r1"
        ]
        blocks = ma.assemble_blocks(records)
        self.assertEqual(len(blocks), 1)
        self.assertFalse(blocks[0]["eligible"])
        self.assertEqual(blocks[0]["ineligible_arms"], ["adaptiveflow-r1"])


# ---------------------------------------------------------------------------
# 3. Provenance labels and confirmatory versus descriptive output
# ---------------------------------------------------------------------------


class AnalyzeMeasuredTestCase(unittest.TestCase):
    def test_descriptive_when_confirmatory_rule_not_met(self):
        records = full_dataset([3001, 3002, 3003])
        document = ma.analyze_measured(records)
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_DESCRIPTIVE)
        self.assertFalse(document["confirmatory"])
        self.assertTrue(document["preliminary_reasons"])
        # No p-values, no confirmatory family, in a descriptive document.
        self.assertIsNone(document["primary_family"])
        self.assertEqual(document["paired_differences"], {})
        self.assertNotIn("p_value", json.dumps(document))
        self.assertEqual(
            document["eligible_blocks_by_topology"],
            {"diamond-v1": [3001, 3002, 3003],
             "diamond-balanced-v1": [3001, 3002, 3003]},
        )

    def test_pilot_sample_size_computed_from_frozen_rule(self):
        records = full_dataset([3001, 3002, 3003])
        document = ma.analyze_measured(records)
        pilot = document["pilot_sample_size"]
        self.assertIsNotNone(pilot)
        self.assertEqual(pilot["pilot_blocks_per_topology"], 3)
        self.assertIn(pilot["common_n"], range(10, 21))
        # The frozen pilot section's own synthetic-offline label is stripped.
        self.assertNotIn("analysis_kind", pilot)

    def test_confirmatory_label_and_paired_differences(self):
        seeds = list(range(3001, 3011))
        records = full_dataset(
            seeds,
            loss_for=lambda seed, arm: (
                12.0 + (seed % 3) + (1.0 if arm == "conventional" else 0.0)
            ),
        )
        document = ma.analyze_measured(records, common_n=10)
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_CONFIRMATORY)
        self.assertTrue(document["confirmatory"])
        self.assertFalse(document["preliminary_reasons"])
        family = document["primary_family"]
        self.assertEqual(sorted(family["hypotheses"]),
                         ["H1a", "H1b", "H2", "H3a", "H3b"])
        self.assertEqual(len(document["paired_differences"]["H2"]), 10)
        # H2 pairs adaptiveflow-r1 with conventional on diamond-v1.
        self.assertEqual(document["paired_differences"]["H2"], [-1.0] * 10)
        self.assertEqual(
            document["confirmatory_section"]["blocks_by_topology"]["diamond-v1"],
            seeds,
        )
        self.assertEqual(
            document["confirmatory_section"]["blocks_by_topology"][
                "diamond-balanced-v1"],
            seeds,
        )
        # The confirmatory document reports the exact family output.
        h2 = family["hypotheses"]["H2"]
        self.assertEqual(h2["holm"]["raw_p_exact"], "1/1024")
        self.assertTrue(h2["holm"]["rejected"])
        # ... and never the frozen primitives' own label.
        self.assertNotIn("synthetic-offline", json.dumps(document))

    def test_confirmatory_requires_enough_blocks_per_topology(self):
        seeds = list(range(3001, 3011))
        records = full_dataset(seeds)
        # The whole seed-3005 diamond-balanced-v1 block is ineligible.
        records = [
            r for r in records
            if not (r["seed"] == 3005 and r["topology"] == "diamond-balanced-v1")
        ] + [
            ineligible_record(3005, "diamond-balanced-v1", arm) for arm in ARMS
        ]
        document = ma.analyze_measured(records, common_n=10)
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_DESCRIPTIVE)
        self.assertFalse(document["confirmatory"])
        self.assertEqual(
            document["eligible_blocks_by_topology"]["diamond-balanced-v1"],
            [s for s in seeds if s != 3005],
        )

    def test_refuses_to_mix_measured_and_synthetic(self):
        measured = eligible_record(3001, "diamond-v1", "conventional")
        synthetic = synthetic_record(3002, "diamond-v1", "conventional")
        with self.assertRaises(ma.AnalysisRefusal) as caught:
            ma.analyze_measured([measured, synthetic])
        self.assertIn("never mixed", str(caught.exception))

    def test_all_synthetic_inputs_labelled_synthetic_offline(self):
        document = ma.analyze_measured(
            [synthetic_record(3001, "diamond-v1", arm) for arm in ARMS]
        )
        self.assertEqual(document["analysis_kind"], ma.KIND_SYNTHETIC_OFFLINE)
        self.assertFalse(document["confirmatory"])
        self.assertIsNone(document["primary_family"])
        self.assertNotIn("p_value", json.dumps(document))
        self.assertNotEqual(document["analysis_kind"], ma.KIND_MEASURED_CONFIRMATORY)
        self.assertIn("synthetic/offline fixture", json.dumps(document))

    def test_inputs_without_any_measured_trial_are_never_labelled_measured(self):
        # Final review: synthetic + unclassified (e.g. an unreadable fixture
        # summary), or only unclassified inputs, must stay synthetic-offline.
        unclassified = dict(synthetic_record(3002, "diamond-v1", "conventional"))
        unclassified["evidence_kind"] = "unclassified"
        for records in ([synthetic_record(3001, "diamond-v1", "conventional"), unclassified],
                        [unclassified]):
            with self.subTest(kinds=[r["evidence_kind"] for r in records]):
                document = ma.analyze_measured(records)
                self.assertEqual(document["analysis_kind"], ma.KIND_SYNTHETIC_OFFLINE)
                self.assertNotEqual(document.get("source_execution_mode"), "live-mininet")
                self.assertFalse(document["confirmatory"])

    def test_refuses_empty_input(self):
        with self.assertRaises(ma.AnalysisRefusal):
            ma.analyze_measured([])

    def test_three_test_fallback_selects_registered_family(self):
        seeds = list(range(3001, 3011))
        records = full_dataset(seeds, loss_for=lambda seed, arm: 12.0 + (seed % 3))
        document = ma.analyze_measured(records, common_n=10, reordering_fallback=True)
        self.assertTrue(document["reordering_fallback"])
        self.assertEqual(document["active_hypotheses"], ["H1a", "H1b", "H2"])
        self.assertEqual(sorted(document["primary_family"]["hypotheses"]),
                         ["H1a", "H1b", "H2"])
        self.assertEqual(document["confirmatory_section"]["common_n"], 10)

    def test_three_test_fallback_family_in_descriptive_documents(self):
        records = full_dataset([3001, 3002, 3003])
        document = ma.analyze_measured(records, reordering_fallback=True)
        self.assertEqual(document["active_hypotheses"], ["H1a", "H1b", "H2"])
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_DESCRIPTIVE)
        self.assertIsNone(document["primary_family"])

    def test_invalid_common_n_refused(self):
        with self.assertRaises(ValueError):
            ma.analyze_measured(full_dataset([3001]), common_n=3)

    def test_determinism(self):
        seeds = list(range(3001, 3011))
        loss_for = lambda seed, arm: 12.0 + (seed % 3)  # noqa: E731
        first = ma.analyze_measured(full_dataset(seeds, loss_for=loss_for), common_n=10)
        second = ma.analyze_measured(full_dataset(seeds, loss_for=loss_for), common_n=10)
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))

    def test_excluded_blocks_are_reported_with_reasons(self):
        records = full_dataset([3001])
        records.append(ineligible_record(3002, "diamond-v1", "reactive"))
        records += [
            eligible_record(3002, "diamond-v1", arm)
            for arm in ARMS if arm != "reactive"
        ]
        document = ma.analyze_measured(records)
        self.assertEqual(len(document["exclusions"]), 1)
        exclusion = document["exclusions"][0]
        self.assertEqual(
            (exclusion["seed"], exclusion["topology"]), (3002, "diamond-v1")
        )
        self.assertEqual(exclusion["ineligible_arms"], ["reactive"])

    def test_descriptive_stats(self):
        document = ma.analyze_measured(full_dataset([3001, 3002]))
        arms = document["descriptive"]["arms"]
        stats = arms["diamond-v1|conventional"]["metrics"]["congested_loss_pct"]
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["median"], 10.0)
        self.assertEqual(stats["mean"], 10.0)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["max"], 10.0)
        self.assertEqual(
            arms["diamond-v1|adaptiveflow-r1"]["eligible_trial_count"], 2
        )

    def test_s5_scored_on_matched_seeds_from_frozen_predictions(self):
        document = ma.analyze_measured(full_dataset([3001]))
        s5 = document["s5"]
        self.assertIsNotNone(s5["result"])
        self.assertEqual(s5["scored_seed_cells"], 8)
        result = s5["result"]
        self.assertEqual(result["total_grid_cells"], 24)
        for model in ("queue", "fluid"):
            self.assertEqual(result["models"][model]["denominator"], 24)
        self.assertIn("score_s5_matched_seeds", s5["method"])
        # Both models are scored on the exact same common denominator.
        queue_correct = result["models"]["queue"]["correct"]
        fluid_correct = result["models"]["fluid"]["correct"]
        self.assertIsInstance(queue_correct, int)
        self.assertIsInstance(fluid_correct, int)

    def test_s5_absent_without_eligible_blocks(self):
        records = [ineligible_record(3001, topo, arm)
                   for topo in TOPOLOGIES for arm in ARMS]
        document = ma.analyze_measured(records)
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_DESCRIPTIVE)
        self.assertIsNone(document["s5"]["result"])
        self.assertIn("no eligible measured blocks", document["s5"]["reason"])


# ---------------------------------------------------------------------------
# 4. Purpose note parsing
# ---------------------------------------------------------------------------


class ParsePurposeNoteTestCase(unittest.TestCase):
    def test_pilot_with_approver(self):
        self.assertEqual(
            ma.parse_purpose_note(manifest_document()), ("pilot", "Johaan")
        )

    def test_formal_with_approver(self):
        manifest = manifest_document(
            notes="m6a1 purpose: formal; authorized by: Johaan"
        )
        self.assertEqual(ma.parse_purpose_note(manifest), ("formal", "Johaan"))

    def test_non_pilot_validation(self):
        manifest = manifest_document(notes="m6a1 purpose: non-pilot-validation")
        self.assertEqual(
            ma.parse_purpose_note(manifest), ("non-pilot-validation", None)
        )

    def test_no_note(self):
        self.assertEqual(
            ma.parse_purpose_note({"provenance": {"notes": "unrelated"}}), (None, None)
        )
        self.assertEqual(ma.parse_purpose_note({}), (None, None))


# ---------------------------------------------------------------------------
# 5. Recorded operator-reported summary (deadline fallback)
# ---------------------------------------------------------------------------


class RecordedOperatorSummaryTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = ma.recorded_operator_summary()

    def test_label_is_operator_reported_never_confirmatory(self):
        self.assertEqual(self.document["analysis_kind"], ma.KIND_OPERATOR_REPORTED)
        self.assertEqual(self.document["label"], "measured-operator-reported-summary")
        eligibility = self.document["confirmatory_eligibility"]
        self.assertFalse(eligibility["eligible"])
        reasons = " ".join(eligibility["reasons"]).lower()
        self.assertIn("raw per-trial recordings exist in this repository", reasons)
        self.assertIn("not protocol seeds 3001-3040", reasons)
        self.assertIn("no p-values", reasons)
        # Never a p-value, never a confirmatory claim.
        self.assertNotIn("p_value", json.dumps(self.document))

    def test_quotes_only_validation_py_recorded_m4b(self):
        self.assertEqual(self.document["recording_source"], "adaptiveflow/validation.py")
        self.assertIsNotNone(self.document["recording_source_sha256"])
        arms = self.document["arms"]
        self.assertEqual(sorted(arms), ["conventional", "reactive"])
        self.assertEqual(arms["conventional"]["runs"], ["m2b-run-001", "m2b-run-002"])
        self.assertEqual(arms["conventional"]["set"], "calibration")
        self.assertEqual(
            arms["conventional"]["recorded_congested_loss_pct"],
            ma.RECORDED_M4B["conventional"]["recorded_congested_loss_pct"],
        )
        self.assertEqual(
            arms["conventional"]["recorded_route_changes"],
            ma.RECORDED_M4B["conventional"]["recorded_route_changes"],
        )
        self.assertEqual(arms["reactive"]["runs"], ["m3.2-run-006", "m3.2-run-007"])
        self.assertEqual(arms["reactive"]["set"], "evaluation")
        self.assertEqual(
            arms["reactive"]["recorded_congested_loss_pct"],
            ma.RECORDED_M4B["reactive"]["recorded_congested_loss_pct"],
        )
        self.assertEqual(
            arms["reactive"]["recorded_route_changes"],
            ma.RECORDED_M4B["reactive"]["recorded_route_changes"],
        )
        # The frozen operator-reported values (adaptiveflow/validation.py).
        self.assertEqual(arms["conventional"]["recorded_congested_loss_pct"], 31.70)
        self.assertEqual(arms["conventional"]["recorded_route_changes"], 0)
        self.assertEqual(arms["reactive"]["recorded_congested_loss_pct"], 0.0)
        self.assertEqual(arms["reactive"]["recorded_route_changes"], 15)

    def test_cites_interpretation_caveats_and_missing_raw_recordings(self):
        caveats = " ".join(self.document["interpretation_caveats"]).lower()
        self.assertIn("congested-phase loss", caveats)
        self.assertIn("not in this repository", caveats)
        self.assertIn("synthetic fixtures", caveats)
        self.assertIn("offline-dry-run", caveats)
        self.assertIn(
            "raw recordings are on the operator's ubuntu host",
            caveats,
        )

    def test_sha256_of_cited_source_by_default(self):
        import hashlib as hashlib_module

        validation_py = Path(ma.__file__).resolve().parent / "validation.py"
        document = ma.recorded_operator_summary()
        self.assertEqual(
            document["recording_source_sha256"],
            hashlib_module.sha256(validation_py.read_bytes()).hexdigest(),
        )

    def test_sha256_of_cited_source_injected(self):
        import hashlib as hashlib_module

        def sha256_of(path):
            return hashlib_module.sha256(Path(path).read_bytes()).hexdigest()

        document = ma.recorded_operator_summary(sha256_of=sha256_of)
        validation_py = Path(ma.__file__).resolve().parent / "validation.py"
        self.assertEqual(
            document["recording_source_sha256"],
            hashlib_module.sha256(validation_py.read_bytes()).hexdigest(),
        )

    def test_determinism(self):
        first = ma.recorded_operator_summary()
        second = ma.recorded_operator_summary()
        self.assertEqual(
            json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True)
        )


# ---------------------------------------------------------------------------
# 5b. The /tmp fixtures are synthetic, and the measured path refuses them
# ---------------------------------------------------------------------------

FIXTURE_ROOT = Path("/tmp/mdemo-study-artifacts")
FIXTURE_RUN_DIRS = [
    FIXTURE_ROOT / "m2b-run-001",
    FIXTURE_ROOT / "m2b-run-002",
    FIXTURE_ROOT / "m3.2-run-006",
    FIXTURE_ROOT / "m3.2-run-007",
]
FIXTURES_AVAILABLE = all(
    path.is_dir() and (path / "summary.json").is_file() for path in FIXTURE_RUN_DIRS
)


@unittest.skipUnless(
    FIXTURES_AVAILABLE,
    "the synthetic fixtures under /tmp/mdemo-study-artifacts are unavailable",
)
class FixturesAreRefusedAsMeasuredTestCase(unittest.TestCase):
    """The /tmp run directories are offline-dry-run synthetic fixtures.

    Their summaries carry ``execution_mode: offline-dry-run`` and
    ``experiment_id: m3.3-synthetic-fixture``; the measured loader must
    refuse each of them (recorded reason, never eligible, never labelled
    measured evidence).
    """

    def test_fixture_summaries_are_offline_dry_run(self):
        for run_dir in FIXTURE_RUN_DIRS:
            summary = json.loads(
                (run_dir / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary["execution_mode"], "offline-dry-run")
            self.assertEqual(summary["experiment_id"], "m3.3-synthetic-fixture")

    def test_loader_refuses_each_fixture(self):
        for run_dir in FIXTURE_RUN_DIRS:
            record = ma.load_measured_trial(run_dir)
            self.assertFalse(record["eligible"], run_dir)
            self.assertEqual(record["evidence_kind"], "synthetic", run_dir)
            reasons = " ".join(record["exclusion_reasons"])
            self.assertIn("offline-dry-run", reasons, run_dir)
            self.assertIn("never eligible for measured analysis", reasons, run_dir)

    def test_analysis_labels_all_fixture_inputs_synthetic_offline(self):
        records = [ma.load_measured_trial(d) for d in FIXTURE_RUN_DIRS]
        document = ma.analyze_measured(records)
        self.assertEqual(document["analysis_kind"], ma.KIND_SYNTHETIC_OFFLINE)
        self.assertFalse(document["confirmatory"])
        self.assertNotIn("p_value", json.dumps(document))
        self.assertNotEqual(
            document["analysis_kind"], ma.KIND_MEASURED_CONFIRMATORY
        )

    def test_analysis_refuses_fixture_mixed_with_measured(self):
        measured = eligible_record(3001, "diamond-v1", "conventional")
        fixture = ma.load_measured_trial(FIXTURE_RUN_DIRS[0])
        with self.assertRaises(ma.AnalysisRefusal):
            ma.analyze_measured([measured, fixture])


# ---------------------------------------------------------------------------
# 6. The CLI
# ---------------------------------------------------------------------------


class CliTestCase(TempDirs):
    def loader_for(self, records_by_name):
        def loader(trial_dir):
            return records_by_name[Path(trial_dir).name]
        return loader

    def write_block_input(self, name="block", *, seed=3001, topology="diamond-v1"):
        block_dir = self.root / name
        block_dir.mkdir(parents=True)
        (block_dir / "block_log.json").write_text(
            json.dumps({
                "schema": "mapleleaf.m6a1-block-log-v1",
                "seed": seed,
                "topology": topology,
                "trials": [{"run_dir": dir_name}
                           for dir_name in trial_dir_names()],
            }),
            encoding="utf-8",
        )
        return block_dir

    def block_loader(self, *, seed=3001, topology="diamond-v1", factory=eligible_record):
        return self.loader_for({
            dir_name: factory(seed, topology, arm)
            for dir_name, arm in zip(trial_dir_names(), ARMS)
        })

    def test_exit_2_when_output_directory_exists(self):
        out = self.root / "out"
        out.mkdir()
        trial = write_trial_input(self.root, "trial-a")
        code = cli.main(
            [str(trial), "--output-dir", str(out)],
            loader=lambda d: eligible_record(3001, "diamond-v1", "conventional"),
        )
        self.assertEqual(code, 2)

    def test_exit_2_when_input_missing(self):
        out = self.root / "out"
        code = cli.main(
            [str(self.root / "nope"), "--output-dir", str(out)],
            loader=lambda d: eligible_record(3001, "diamond-v1", "conventional"),
        )
        self.assertEqual(code, 2)
        self.assertFalse(out.exists())

    def test_exit_2_refuses_mixed_measured_and_synthetic(self):
        measured_dir = write_trial_input(self.root, "a-measured")
        synthetic_dir = write_trial_input(self.root, "b-synthetic")
        out = self.root / "out"
        records = {
            "a-measured": eligible_record(3001, "diamond-v1", "conventional"),
            "b-synthetic": synthetic_record(3002, "diamond-v1", "conventional"),
        }
        code = cli.main(
            [str(measured_dir), str(synthetic_dir), "--output-dir", str(out)],
            loader=self.loader_for(records),
        )
        self.assertEqual(code, 2)
        self.assertFalse(out.exists())

    def test_exit_0_writes_analysis_json_and_markdown(self):
        block_dir = self.write_block_input()
        out = self.root / "out"
        code = cli.main(
            [str(block_dir), "--output-dir", str(out)], loader=self.block_loader()
        )
        self.assertEqual(code, 0)
        self.assertTrue((out / "analysis.json").is_file())
        self.assertTrue((out / "analysis.md").is_file())
        document = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
        self.assertEqual(document["analysis_kind"], ma.KIND_MEASURED_DESCRIPTIVE)
        self.assertEqual(document["inputs"]["trial_count"], 4)
        markdown = (out / "analysis.md").read_text(encoding="utf-8")
        self.assertIn("**measured-descriptive**", markdown)
        self.assertIn("preliminary", markdown.lower())

    def test_session_log_expands_to_block_logs(self):
        session_dir = self.root / "session"
        session_dir.mkdir()
        block_dir = self.write_block_input("01-seed3001-diamond-v1")
        block_dir.rename(session_dir / "01-seed3001-diamond-v1")
        (session_dir / "session_log.json").write_text(
            json.dumps({
                "schema": "mapleleaf.m6a1-session-log-v1",
                "blocks": [{"output_dir": "01-seed3001-diamond-v1",
                            "seed": 3001, "topology": "diamond-v1"}],
            }),
            encoding="utf-8",
        )
        out = self.root / "out"
        code = cli.main(
            [str(session_dir), "--output-dir", str(out)], loader=self.block_loader()
        )
        self.assertEqual(code, 0)
        document = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
        self.assertEqual(document["inputs"]["trial_count"], 4)

    def test_exit_2_on_duplicate_trial_inputs(self):
        trial = write_trial_input(self.root, "trial-a")
        out = self.root / "out"
        code = cli.main(
            [str(trial), str(trial), "--output-dir", str(out)],
            loader=lambda d: eligible_record(3001, "diamond-v1", "conventional"),
        )
        self.assertEqual(code, 2)
        self.assertFalse(out.exists())

    def test_cli_determinism(self):
        block_dir = self.write_block_input()
        first_out = self.root / "out-1"
        second_out = self.root / "out-2"
        loader = self.block_loader()
        self.assertEqual(
            cli.main([str(block_dir), "--output-dir", str(first_out)], loader=loader),
            0,
        )
        self.assertEqual(
            cli.main([str(block_dir), "--output-dir", str(second_out)], loader=loader),
            0,
        )
        self.assertEqual(
            (first_out / "analysis.json").read_bytes(),
            (second_out / "analysis.json").read_bytes(),
        )
        self.assertEqual(
            (first_out / "analysis.md").read_bytes(),
            (second_out / "analysis.md").read_bytes(),
        )

    def test_reordering_capability_fail_selects_three_test_family(self):
        trial = write_trial_input(self.root, "trial-a")
        out = self.root / "out"
        code = cli.main(
            [str(trial), "--output-dir", str(out), "--reordering-capability", "fail"],
            loader=lambda d: eligible_record(3001, "diamond-v1", "conventional"),
        )
        self.assertEqual(code, 0)
        document = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
        self.assertTrue(document["reordering_fallback"])
        self.assertEqual(document["active_hypotheses"], ["H1a", "H1b", "H2"])

    def test_recorded_summary_mode_writes_summary(self):
        out = self.root / "out"
        code = cli.main(["--recorded-summary", "--output-dir", str(out)])
        self.assertEqual(code, 0)
        document = json.loads(
            (out / "historical-recorded-summary.json").read_text(encoding="utf-8")
        )
        self.assertEqual(document["analysis_kind"], ma.KIND_OPERATOR_REPORTED)
        self.assertEqual(
            document["recording_source"], "adaptiveflow/validation.py"
        )
        markdown = (out / "historical-recorded-summary.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("NOT eligible", markdown)
        self.assertIn("m3.2-run-006", markdown)
        self.assertIn("31.7", markdown)
        self.assertIn("0.0", markdown)

    def test_recorded_summary_mode_refuses_inputs(self):
        fixture = write_trial_input(self.root, "fixture-a")
        out = self.root / "out"
        code = cli.main(
            [str(fixture), "--recorded-summary", "--output-dir", str(out)]
        )
        self.assertEqual(code, 2)
        self.assertFalse(out.exists())


def write_trial_input(root: Path, name: str) -> Path:
    """A minimal trial run directory (only the detection marker file)."""
    trial_dir = root / name
    trial_dir.mkdir(parents=True)
    (trial_dir / "summary.json").write_text("{}", encoding="utf-8")
    return trial_dir


if __name__ == "__main__":
    unittest.main()