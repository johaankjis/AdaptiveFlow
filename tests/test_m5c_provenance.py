"""Contract tests for ``mapleleaf.measurement_provenance.audit_manifest``.

Every run directory here is synthetic (``comparative_fixtures`` plus a manifest
built the way the runner builds one). The tests do not examine the original
Ubuntu ``m3.2-run-006``/``-007`` artifacts. The "original-format" fixtures
reproduce the runner's manifest code path from commit ``cb78fce`` onward: the
policy block comes from the static route plan (``conventional-shortest-path``)
and the summary carries the configured reactive policy. Fixtures also use
absolute artifact paths from another checkout.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf import manifest as ml_manifest
from mapleleaf.measurement_provenance import KNOWN_PRODUCER_MISMATCH, audit_manifest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
import comparative_fixtures as fixtures  # noqa: E402

CONVENTIONAL = fixtures.POLICY_CONVENTIONAL
REACTIVE = fixtures.POLICY_REACTIVE
FIXTURE_COMMIT = "cb78fce574eb0a58b59e0f74fa8dcc6c26dda7a7"
#: Where the runner recorded artifact paths on the (unavailable) Ubuntu host.
UBUNTU_ROOT = "/home/ubuntu/mapleleaf/artifacts"
CHANGES = (45.0, 50.0, 55.0)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, document) -> None:
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build_run(root: Path, *, policy_id: str = REACTIVE, run_id: str = "m3.2-run-006",
              manifest_policy: str | None = CONVENTIONAL, route_change_times=CHANGES,
              mutate_summary=None, mutate_files=None, observed_route_changes="auto",
              execution_verified="auto", git_dirty: bool = False,
              runner: str = "mapleleaf-runner:live-mininet",
              relocate: bool = True) -> Path:
    """Write a run directory and a manifest in the runner's format.

    ``manifest_policy`` defaults to the static route-plan policy, which
    reproduces the historical defect for a reactive run. ``mutate_summary``
    and ``mutate_files`` run before the manifest is built, so the manifest
    digests match the resulting files.
    """
    if policy_id == CONVENTIONAL:
        route_change_times = ()
    run = fixtures.build_run_dir(root, policy_id=policy_id, run_id=run_id,
                                 route_change_times=route_change_times)
    _write_json(run / "route_plan.json", {"policy_id": CONVENTIONAL, "policy_version": 1})
    summary = _read_json(run / "summary.json")
    if mutate_summary:
        mutate_summary(summary)
        _write_json(run / "summary.json", summary)
    if mutate_files:
        mutate_files(run)
    execution = summary.get("policy_execution") or {}
    if observed_route_changes == "auto":
        observed_route_changes = execution.get("route_change_count")
    if execution_verified == "auto":
        execution_verified = execution.get("execution_verified")
    artifacts = [run / "workload.json", run / "route_plan.json", run / "summary.json"]
    artifacts += sorted(path for path in (run / "raw").iterdir() if path.is_file())
    document = ml_manifest.build_manifest(
        experiment_id=summary["experiment_id"], run_id=summary["run_id"],
        trial_index=summary["trial_index"], git_commit=FIXTURE_COMMIT, git_dirty=git_dirty,
        topology_id=summary["topology_id"], workload=_read_json(run / "workload.json"),
        workload_path=run / "workload.json",
        policy_id=manifest_policy if manifest_policy is not None else policy_id,
        policy_version=1, observed_route_changes=observed_route_changes,
        execution_verified=execution_verified, runner=runner,
        tools={"python": "3.10.12"}, config_paths=(run / "route_plan.json",),
        artifact_paths=artifacts,
    )
    if relocate:
        for artifact in document["artifacts"]:
            relative = Path(artifact["path"]).relative_to(run)
            artifact["path"] = f"{UBUNTU_ROOT}/{run_id}/{relative.as_posix()}"
    ml_manifest.validate_manifest(document)
    _write_json(run / "manifest.json", document)
    return run


def edit_manifest(run: Path, mutate) -> None:
    document = _read_json(run / "manifest.json")
    mutate(document)
    _write_json(run / "manifest.json", document)


def snapshot(root: Path) -> dict:
    return {str(path): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
            for path in sorted(root.rglob("*")) if path.is_file()}


class ProvenanceCase(unittest.TestCase):
    def setUp(self) -> None:
        handle = tempfile.TemporaryDirectory(prefix="m5c-provenance-")
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)

    def audit(self, run: Path, summary: dict | None = None) -> dict:
        if summary is None:
            summary = _read_json(run / "summary.json")
        result = audit_manifest(run, summary)
        self.assertEqual(set(result), {"status", "detail"})
        self.assertIsInstance(result["detail"], str)
        self.assertTrue(result["detail"])
        return result

    def assertStatus(self, run: Path, status: str, *fragments: str,
                     summary: dict | None = None) -> dict:
        result = self.audit(run, summary)
        self.assertEqual(result["status"], status, result["detail"])
        for fragment in fragments:
            self.assertIn(fragment, result["detail"])
        return result


class KnownProducerDefectTests(ProvenanceCase):
    def test_constant_names_the_one_tolerated_pattern(self):
        self.assertEqual(KNOWN_PRODUCER_MISMATCH, (CONVENTIONAL, REACTIVE))

    def test_original_format_reactive_runs_are_unverified_not_verified(self):
        for run_id in ("m3.2-run-006", "m3.2-run-007"):
            with self.subTest(run_id=run_id):
                run = build_run(self.tmp, run_id=run_id)
                result = self.assertStatus(run, "unverified", CONVENTIONAL, REACTIVE,
                                           "inferred", "not verified", "left as recorded")
                self.assertIn("28 valid fingerprinted", result["detail"])
                self.assertIn("3 route changes", result["detail"])

    def test_audit_is_read_only_and_does_not_rewrite_identity(self):
        run = build_run(self.tmp)
        before = snapshot(run)
        self.audit(run)
        self.assertEqual(snapshot(run), before)
        self.assertEqual(_read_json(run / "manifest.json")["policy"]["policy_id"], CONVENTIONAL)

    def test_manifest_without_execution_counts_relies_on_summary(self):
        run = build_run(self.tmp, observed_route_changes=None, execution_verified=None)
        self.assertStatus(run, "unverified", "manifest records no execution counts")

    def test_dirty_checkout_is_reported_with_the_pattern(self):
        run = build_run(self.tmp, git_dirty=True)
        self.assertStatus(run, "unverified", "inferred", "dirty source checkout")

    def test_unrelocated_paths_also_resolve(self):
        run = build_run(self.tmp, relocate=False)
        self.assertStatus(run, "unverified", "inferred")


class LegitimateIdentityTests(ProvenanceCase):
    def test_fixed_producer_reactive_manifest_verifies(self):
        run = build_run(self.tmp, manifest_policy=REACTIVE)
        self.assertStatus(run, "verified", "fingerprints for 7 files")

    def test_conventional_run_verifies(self):
        run = build_run(self.tmp, policy_id=CONVENTIONAL, run_id="m2b-run-001")
        self.assertStatus(run, "verified")

    def test_dirty_matching_manifest_is_unverified(self):
        run = build_run(self.tmp, manifest_policy=REACTIVE, git_dirty=True)
        self.assertStatus(run, "unverified", "dirty source checkout")


class LegitimateMismatchTests(ProvenanceCase):
    def test_other_policy_pairs_are_invalid(self):
        cases = {
            "unregistered-manifest-policy": dict(manifest_policy="adaptiveflow-r1"),
            "reversed-pattern": dict(policy_id=CONVENTIONAL, run_id="m2b-run-001",
                                     manifest_policy=REACTIVE),
        }
        for name, options in cases.items():
            with self.subTest(name):
                run = build_run(self.tmp / name, **options)
                self.assertStatus(run, "invalid", "policy_id")

    def test_additional_identity_mismatch_is_invalid(self):
        for field, value in (("run_id", "m3.2-run-099"), ("trial_index", 9),
                             ("experiment_id", "other"), ("topology_id", "diamond-x"),
                             ("seed", 7), ("workload_id", "other-workload")):
            with self.subTest(field):
                run = build_run(self.tmp / field)
                summary = _read_json(run / "summary.json")
                summary[field] = value
                self.assertStatus(run, "invalid", "identity does not match", summary=summary)

    def test_policy_version_mismatch_is_invalid(self):
        run = build_run(self.tmp)
        edit_manifest(run, lambda doc: doc["policy"].update(policy_version=2))
        self.assertStatus(run, "invalid", "policy_version")

    def test_non_runner_provenance_is_invalid(self):
        run = build_run(self.tmp, runner="hand-written")
        self.assertStatus(run, "invalid", "not written by the runner")

    def test_legacy_summary_without_policy_execution_is_flagged_invalid(self):
        run = build_run(self.tmp, mutate_summary=lambda s: s.pop("policy_execution"))
        self.assertStatus(run, "invalid", "legacy run", "policy_execution")

    def test_configured_conventional_policy_is_invalid(self):
        run = build_run(self.tmp, mutate_summary=lambda s: s["policy_execution"].update(
            configured_policy=CONVENTIONAL))
        self.assertStatus(run, "invalid", "configured policy")

    def test_unverified_execution_is_invalid(self):
        run = build_run(self.tmp, mutate_summary=lambda s: s["policy_execution"].update(
            execution_verified=False), execution_verified=True)
        self.assertStatus(run, "invalid", "verified reactive execution")

    def test_manifest_execution_flag_contradiction_is_invalid(self):
        run = build_run(self.tmp, execution_verified=False)
        self.assertStatus(run, "invalid", "does not record verified execution")

    def test_manifest_route_change_contradiction_is_invalid(self):
        run = build_run(self.tmp, observed_route_changes=5)
        self.assertStatus(run, "invalid", "observed_route_changes")

    def test_summary_count_contradiction_is_invalid(self):
        for key in ("route_change_count", "decision_record_count"):
            with self.subTest(key):
                run = build_run(self.tmp / key, mutate_summary=lambda s: s[
                    "policy_execution"].update({key: s["policy_execution"][key] + 1}),
                    observed_route_changes=3)
                self.assertStatus(run, "invalid", "disagrees with the summary")

    def test_absent_decision_log_is_invalid_not_trusted(self):
        run = build_run(self.tmp,
                        mutate_files=lambda r: (r / "raw" / "decision_log.jsonl").unlink())
        self.assertStatus(run, "invalid", "is not fingerprinted")

    def test_empty_decision_log_is_invalid(self):
        run = build_run(self.tmp, mutate_files=lambda r: (
            r / "raw" / "decision_log.jsonl").write_text("", encoding="utf-8"))
        self.assertStatus(run, "invalid", "decision log is empty")

    def test_foreign_policy_decision_record_is_invalid(self):
        def relabel(run):
            path = run / "raw" / "decision_log.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines()
            record = json.loads(lines[0])
            record["policy_id"] = CONVENTIONAL
            lines[0] = json.dumps(record)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        run = build_run(self.tmp, mutate_files=relabel)
        self.assertStatus(run, "invalid", "decision record 1 names policy")

    def test_non_increasing_decision_times_are_invalid(self):
        def swap(run):
            path = run / "raw" / "decision_log.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines()
            lines[0], lines[1] = lines[1], lines[0]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        run = build_run(self.tmp, mutate_files=swap)
        self.assertStatus(run, "invalid", "monotonic time")

    def test_malformed_decision_log_is_invalid(self):
        run = build_run(self.tmp, mutate_files=lambda r: (
            r / "raw" / "decision_log.jsonl").write_text("{ broken\n", encoding="utf-8"))
        self.assertStatus(run, "invalid", "malformed")


class FingerprintTests(ProvenanceCase):
    def test_tampered_decision_log_digest_is_invalid(self):
        run = build_run(self.tmp)
        path = run / "raw" / "decision_log.jsonl"
        data = bytearray(path.read_bytes())
        data[10] = ord("X") if data[10] != ord("X") else ord("Y")
        path.write_bytes(bytes(data))
        self.assertStatus(run, "invalid", "fingerprint mismatch (sha256)", "decision_log.jsonl")

    def test_length_mismatch_is_invalid(self):
        run = build_run(self.tmp)
        with (run / "raw" / "ping.log").open("a", encoding="utf-8") as handle:
            handle.write("extra\n")
        self.assertStatus(run, "invalid", "fingerprint mismatch (length)")

    def test_uncovered_raw_file_is_invalid(self):
        run = build_run(self.tmp)
        (run / "raw" / "extra.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertStatus(run, "invalid", "does not cover")

    def test_uncovered_required_file_is_invalid(self):
        run = build_run(self.tmp)
        edit_manifest(run, lambda doc: doc.__setitem__("artifacts", [
            a for a in doc["artifacts"] if not a["path"].endswith("route_plan.json")]))
        self.assertStatus(run, "invalid", "route_plan.json")

    def test_duplicate_artifact_is_invalid(self):
        run = build_run(self.tmp)
        edit_manifest(run, lambda doc: doc["artifacts"].append(dict(doc["artifacts"][0])))
        self.assertStatus(run, "invalid", "duplicate or external")

    def test_parent_traversal_path_is_invalid(self):
        run = build_run(self.tmp)
        edit_manifest(run, lambda doc: doc["artifacts"][0].update(path="../outside.json"))
        self.assertStatus(run, "invalid", "invalid manifest artifact path")

    def test_symlink_outside_run_is_invalid(self):
        run = build_run(self.tmp)
        outside = self.tmp / "outside.log"
        target = run / "raw" / "ping.log"
        outside.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(outside)
        self.assertStatus(run, "invalid", "duplicate or external")


class ReadOutcomeTests(ProvenanceCase):
    def test_missing_manifest_is_missing(self):
        run = build_run(self.tmp)
        (run / "manifest.json").unlink()
        self.assertStatus(run, "missing", "manifest.json is absent")

    def test_missing_listed_artifact_is_missing(self):
        run = build_run(self.tmp)
        (run / "raw" / "ping.log").unlink()
        self.assertStatus(run, "missing", "ping.log")

    def test_malformed_and_non_schema_manifests_are_invalid(self):
        run = build_run(self.tmp)
        (run / "manifest.json").write_text("{ broken", encoding="utf-8")
        self.assertStatus(run, "invalid", "malformed")
        _write_json(run / "manifest.json", {"run_id": "m3.2-run-006", "git_commit": FIXTURE_COMMIT})
        self.assertStatus(run, "invalid", "malformed")

    def test_malformed_summary_is_invalid(self):
        run = build_run(self.tmp)
        self.assertStatus(run, "invalid", "summary identity is malformed", summary={})

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root ignores file permissions")
    def test_unreadable_files_are_invalid_not_missing(self):
        run = build_run(self.tmp)
        for path, fragment in ((run / "manifest.json", "manifest.json exists but"),
                               (run / "raw" / "decision_log.jsonl", "decision_log.jsonl exists but")):
            with self.subTest(path.name):
                mode = path.stat().st_mode
                path.chmod(0)
                self.addCleanup(path.chmod, mode)
                try:
                    self.assertStatus(run, "invalid", fragment, "permission denied")
                finally:
                    path.chmod(mode)


if __name__ == "__main__":
    unittest.main()
