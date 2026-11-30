"""Tests for demo/export_replay.py against the synthetic test fixtures.

The fixtures at /tmp/m33-impl/in are synthetic (their figures are captioned
as synthetic); the tests therefore EXPECT the published-value verification
cells to MISMATCH for most metrics — what is tested is that the export
runs, that every exported number really comes from the artifacts, and that
the verification table executes instead of failing the export.

If the fixture directory is missing, these tests skip.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))            # repo modules (read-only)
sys.path.insert(0, str(REPO_ROOT / "demo"))   # demo modules

import export_replay  # noqa: E402

FIXTURES = Path(os.environ.get("MDEMO_FIXTURES", "/tmp/m33-impl/in"))
POLICY_CONV = "conventional-shortest-path"
POLICY_REACTIVE = "reactive-congestion-v1"


def run_export(out_path: Path, fixture: bool = True) -> tuple[dict, str]:
    argv = ["--artifacts", str(FIXTURES), "--out", str(out_path)]
    if fixture:
        argv.append("--fixture")
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        export_replay.main(argv)
    return json.loads(out_path.read_text(encoding="utf-8")), stdout.getvalue()


@unittest.skipUnless(FIXTURES.is_dir(), f"synthetic fixtures not found: {FIXTURES}")
class TestExportReplay(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="mdemo-export-")
        cls.out = Path(cls.tmp.name) / "replay.json"
        cls.bundle, cls.stdout = run_export(cls.out, fixture=True)
        cls.bundle_plain, _ = run_export(Path(cls.tmp.name) / "plain.json", fixture=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    # ------------------------------------------------------------ structure

    def test_schema_and_fixture_flag(self) -> None:
        self.assertEqual(self.bundle["schema"], "mapleleaf.demo-replay-v1")
        self.assertIs(self.bundle["fixture"], True)
        # non-live (offline-dry-run) fixtures are watermarked even without --fixture
        self.assertIs(self.bundle_plain["fixture"], True)
        self.assertIn("exported_at", self.bundle)
        self.assertIn("provenance", self.bundle)

    def test_policies_identified_from_summaries(self) -> None:
        by_policy = {}
        for trial in self.bundle["trials"]:
            by_policy.setdefault(trial["policy_id"], []).append(trial["run_id"])
        self.assertEqual(set(by_policy), {POLICY_CONV, POLICY_REACTIVE})
        # each run's policy comes from its own summary.json: the conventional
        # trials are the m2b dirs, the reactive ones the m3.2 dirs.
        self.assertEqual(sorted(by_policy[POLICY_CONV]),
                         ["m2b-run-001", "m2b-run-002"])
        self.assertEqual(sorted(by_policy[POLICY_REACTIVE]),
                         ["m3.2-run-006", "m3.2-run-007"])
        # nothing was hardcoded per run id: cross-check the summaries directly
        for trial in self.bundle["trials"]:
            summary = json.loads(
                (FIXTURES / trial["run_id"] / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(trial["policy_id"], summary["policy_id"])
            self.assertEqual(trial["seed"], summary["seed"])

    def test_trial_fields(self) -> None:
        for trial in self.bundle["trials"]:
            for key in ("run_id", "policy_id", "seed", "trial_duration_s",
                        "phase_windows", "phases", "util_t", "util_v",
                        "route_changes", "route_segments", "flow_mods", "files"):
                self.assertIn(key, trial, f"{trial['run_id']} missing {key}")
            self.assertEqual(len(trial["util_t"]), len(trial["util_v"]))
            self.assertGreater(len(trial["util_t"]), 0)
            self.assertEqual(trial["util_t"], sorted(trial["util_t"]))
            for window in trial["phase_windows"]:
                self.assertIn(window["phase_id"], ("uncongested", "congested"))

    def test_phase_windows_match_workload(self) -> None:
        for trial in self.bundle["trials"]:
            workload = json.loads(
                (FIXTURES / trial["run_id"] / "workload.json").read_text(encoding="utf-8"))
            self.assertEqual(trial["trial_duration_s"], workload["trial_duration_s"])
            exported = [(w["phase_id"], w["start_s"], w["end_s"]) for w in trial["phase_windows"]]
            recorded = [(p["phase_id"], p["start_s"], p["end_s"]) for p in workload["phases"]]
            self.assertEqual(exported, recorded)

    # ---------------------------------------------------- counts from data

    def test_route_change_counts_equal_decision_log(self) -> None:
        """Exported route-change counts must equal the switch-route records."""
        for trial in self.bundle["trials"]:
            log = FIXTURES / trial["run_id"] / "raw" / "decision_log.jsonl"
            if trial["policy_id"] == POLICY_REACTIVE:
                self.assertTrue(log.is_file())
                switches = 0
                for line in log.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    if json.loads(line).get("action") == "switch-route":
                        switches += 1
                self.assertEqual(trial["route_change_count"], switches)
                self.assertEqual(len(trial["route_changes"]), switches)
            else:
                self.assertFalse(log.exists())
                self.assertEqual(trial["route_change_count"], 0)
                self.assertEqual(trial["route_changes"], [])

    def test_reactive_flow_mods_from_events(self) -> None:
        """Mid-trial flow mods must equal the route-carrying flow-mod events.

        The repo loader counts only flow-mod events that carry a "route"
        detail — start-up rule installs (no route detail) are reported
        separately as initial_rules_installed.
        """
        for trial in self.bundle["trials"]:
            events_path = FIXTURES / trial["run_id"] / "raw" / "controller_events.jsonl"
            installs = removes = 0
            for line in events_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("event_type") not in ("flow_mod_install", "flow_mod_remove"):
                    continue
                if "route" not in (event.get("detail") or {}):
                    continue
                if event["event_type"] == "flow_mod_install":
                    installs += 1
                else:
                    removes += 1
            fm = trial["flow_mods"]
            self.assertEqual(fm["mid_trial_installs"], installs)
            self.assertEqual(fm["mid_trial_removes"], removes)
            self.assertEqual(fm["mid_trial_rule_changes"], installs + removes)

    def test_published_block_matches_spec(self) -> None:
        pub = self.bundle["published"]["comparison"]
        self.assertEqual(pub[POLICY_CONV]["goodput_mbit_s"], 9.59)
        self.assertEqual(pub[POLICY_CONV]["loss_pct"], 31.70)
        self.assertEqual(pub[POLICY_CONV]["rtt_mean_ms"], 770.79)
        self.assertEqual(pub[POLICY_CONV]["route_changes"], 0)
        self.assertEqual(pub[POLICY_CONV]["flow_mods_mid_trial"], 0)
        self.assertEqual(pub[POLICY_REACTIVE]["goodput_mbit_s"], 14.68)
        self.assertEqual(pub[POLICY_REACTIVE]["loss_pct"], 0.00)
        self.assertEqual(pub[POLICY_REACTIVE]["rtt_mean_ms"], 57.79)
        self.assertEqual(pub[POLICY_REACTIVE]["route_changes"], 15)
        self.assertEqual(pub[POLICY_REACTIVE]["flow_mods_mid_trial"], 180)
        sim = self.bundle["published"]["simulation"]
        self.assertEqual(sim["reactive"]["loss_pct"], 15.10)
        self.assertEqual(sim["adaptiveflow"]["loss_pct"], 7.75)
        self.assertEqual(sim["reactive"]["route_changes"], 58.48)
        self.assertEqual(sim["adaptiveflow"]["route_changes"], 1.87)
        self.assertEqual(sim["reactive"]["flow_mods"], 702)
        self.assertEqual(sim["adaptiveflow"]["flow_mods"], 22)
        self.assertIn("96.8%", sim["highlight"])

    # ---------------------------------------------------------- verification

    def test_verification_table_runs_and_prints(self) -> None:
        cells = self.bundle["verification"]["comparison"]
        self.assertEqual(len(cells), 14)  # 7 checks x 2 policies (counts per trial + totals)
        for cell in cells:
            self.assertIn(cell["status"], ("PASS", "MISMATCH"))
            self.assertIsInstance(cell["computed"], float)
            self.assertIsInstance(cell["published"], float)
        self.assertIn("VERIFICATION", self.stdout)
        self.assertIn("PASS", self.stdout)
        self.assertIn("MISMATCH", self.stdout)
        # the export must not fail on mismatch (it completed to get here)
        self.assertTrue(self.out.is_file())

    def test_fixtures_mismatch_as_expected(self) -> None:
        """Synthetic fixtures cannot reproduce the published real values."""
        cells = self.bundle["verification"]["comparison"]
        by = {(c["policy_id"], c["metric"]): c for c in cells}
        conv_rc = by[(POLICY_CONV, "route changes per trial")]
        self.assertEqual(conv_rc["status"], "PASS")          # 0 == 0
        self.assertEqual(by[(POLICY_CONV, "route changes, total over trials")]["status"], "PASS")
        react_rc = by[(POLICY_REACTIVE, "route changes per trial")]
        self.assertEqual(react_rc["computed"], 3.0)           # 3 per fixture trial
        self.assertEqual(react_rc["status"], "MISMATCH")      # 3 != published 15 per trial
        react_tot = by[(POLICY_REACTIVE, "route changes, total over trials")]
        self.assertEqual(react_tot["computed"], 6.0)          # 2 trials x 3
        self.assertEqual(react_tot["published"], 30.0)
        self.assertEqual(react_tot["status"], "MISMATCH")
        self.assertEqual(by[(POLICY_REACTIVE, "mid-trial flow mods per trial")]["published"], 180.0)
        self.assertEqual(by[(POLICY_REACTIVE, "mid-trial flow mods, total over trials")]["published"], 360.0)
        conv_goodput = by[(POLICY_CONV, "goodput (Mbit/s), congested mean")]
        self.assertEqual(conv_goodput["computed"], 9.625)     # (9.6 + 9.65) / 2
        self.assertEqual(conv_goodput["status"], "MISMATCH")
        self.assertFalse(self.bundle["verification"]["comparison_all_pass"])

    def test_m4b_study_not_checked(self) -> None:
        self.assertIsNone(self.bundle["verification"]["study"])
        self.assertFalse(self.bundle["verification"]["study_checked"])
        self.assertIn("not checked", self.stdout)

    def test_m4b_study_verified_when_present(self) -> None:
        """With a study.json next to the runs, scene-5 numbers are verified."""
        import shutil
        study_dir = Path(tempfile.mkdtemp(prefix="mdemo-study-")) / "m4b-study-001"
        study_dir.mkdir()
        study = {
            "kind": "simulated-synthetic",
            "config": {
                "evaluation_seeds": list(range(1000, 1030)),
                "topology_order": ["t1", "t2", "t3", "t4"],
                "workload_order": ["w1", "w2", "w3", "w4", "w5", "w6"],
            },
            "overall": {
                "reactive": {"loss_pct": {"mean": 15.104},
                            "route_changes": {"mean": 58.483},
                            "flow_mods": {"mean": 702.4}},
                "adaptiveflow": {"loss_pct": {"mean": 7.7521},
                                 "route_changes": {"mean": 1.8719},
                                 "flow_mods": {"mean": 22.13}},
            },
        }
        (study_dir / "study.json").write_text(json.dumps(study), encoding="utf-8")
        (study_dir / "report.md").write_text("# M4B (synthetic)\n", encoding="utf-8")
        artifacts = Path(tempfile.mkdtemp(prefix="mdemo-art-"))
        for run in FIXTURES.iterdir():
            shutil.copytree(run, artifacts / run.name)
        shutil.copytree(study_dir, artifacts / "m4b-study-001")

        out = Path(tempfile.mkdtemp(prefix="mdemo-out-")) / "replay.json"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            export_replay.main(["--artifacts", str(artifacts), "--out",
                                str(out), "--fixture"])
        bundle = json.loads(out.read_text(encoding="utf-8"))
        verif = bundle["verification"]
        self.assertTrue(verif["study_checked"])
        self.assertEqual(len(verif["study"]), 6)
        self.assertTrue(verif["study_all_pass"], stdout.getvalue())
        self.assertEqual(bundle["study"]["suite"],
                         {"topologies": 4, "workloads": 6, "seeds": 30})
        self.assertIn("6/6 study cells PASS", stdout.getvalue())
        # a wrong study value must MISMATCH without failing the export
        study["overall"]["reactive"]["loss_pct"]["mean"] = 44.0
        (study_dir / "study.json").write_text(json.dumps(study), encoding="utf-8")
        shutil.copytree(study_dir, artifacts / "m4b-study-001", dirs_exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            export_replay.main(["--artifacts", str(artifacts), "--out",
                                str(out), "--fixture"])
        bundle = json.loads(out.read_text(encoding="utf-8"))
        cells = {(c["policy_id"], c["metric"]): c for c in bundle["verification"]["study"]}
        self.assertEqual(cells[("reactive", "modeled loss_pct (suite mean)")]["status"],
                         "MISMATCH")
        self.assertFalse(bundle["verification"]["study_all_pass"])
        self.assertTrue(out.is_file())  # export still succeeded

    # ------------------------------------------------------------ provenance

    def test_provenance_sha256(self) -> None:
        trial = self.bundle["trials"][0]
        for record in trial["files"]:
            path = Path(record["path"])
            self.assertTrue(path.is_file(), record["path"])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(record["sha256"], digest)
            self.assertEqual(record["bytes"], path.stat().st_size)
            self.assertTrue(record["path"].startswith(str(FIXTURES.resolve())))
        topo = self.bundle["topology"]
        self.assertEqual(
            hashlib.sha256(Path(topo["source_path"]).read_bytes()).hexdigest(),
            topo["source_sha256"])

    def test_topology_embedded_with_routes(self) -> None:
        topo = self.bundle["topology"]
        self.assertEqual(topo["default_route"], ["h1", "s1", "s2", "s4", "h2"])
        self.assertEqual(topo["alternate_route"], ["h1", "s1", "s3", "s4", "h2"])
        self.assertEqual(topo["bottleneck_link_id"], "s2-s4")
        self.assertEqual(len(topo["graph"]["nodes"]), 6)
        self.assertEqual(len(topo["graph"]["links"]), 6)

    def test_data_dir_has_no_committed_bundle(self) -> None:
        """demo/data/ must not ship a fixture-derived replay.json."""
        data_dir = REPO_ROOT / "demo" / "data"
        ignore = (data_dir / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("replay.json", ignore)


if __name__ == "__main__":
    unittest.main()
