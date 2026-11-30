"""Tests for demo/import_archive.py (the macOS archive path).

Uses the same synthetic fixtures as test_export_replay.py (skips if absent).
Checks that importing archives yields exactly the bundle a direct export
yields (same numbers, timelines, per-trial and combined checks), that
non-live data is always watermarked, that unsafe archives are refused, and
that a synthetic route-timeline figure is never copied for the deck.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "demo"))

import export_replay  # noqa: E402
import import_archive  # noqa: E402

FIXTURES = Path(os.environ.get("MDEMO_FIXTURES", "/tmp/m33-impl/in"))
SYNTH_FIGS = Path(os.environ.get("MDEMO_FIXTURE_FIGS", "/tmp/m33-impl/out"))

# Keys that legitimately differ between two exports (time, paths).
VOLATILE = {"exported_at", "provenance"}


def _quiet(fn, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = fn(*args)
    return status, out.getvalue()


def _strip(bundle: dict, root: Path) -> dict:
    """Drop time/provenance and replace the run root path; SHA-256 hashes stay."""
    text = json.dumps({k: v for k, v in bundle.items() if k not in VOLATILE})
    return json.loads(text.replace(str(root.resolve()), "<RUNS>"))


@unittest.skipUnless(FIXTURES.is_dir(), f"synthetic fixtures not found: {FIXTURES}")
class TestImportArchive(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mdemo-import-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _direct_export(self) -> dict:
        out = self.tmp / "direct.json"
        _quiet(export_replay.main, ["--artifacts", str(FIXTURES), "--out", str(out), "--fixture"])
        return json.loads(out.read_text(encoding="utf-8"))

    def _import(self, *archives: Path, fixture: bool = False) -> tuple:
        out = self.tmp / "imported.json"
        argv = [str(a) for a in archives] + [
            "--out", str(out), "--work", str(self.tmp / "work"),
            "--figures-out", str(self.tmp / "figs")]
        if fixture:
            argv.append("--fixture")
        status, text = _quiet(import_archive.main, argv)
        return status, json.loads(out.read_text(encoding="utf-8")), text

    def _zip_runs(self, name: str, mac_junk: bool = True) -> Path:
        """A Finder-style zip: artifacts/<run>/..., plus __MACOSX and ._ entries."""
        path = self.tmp / name
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(FIXTURES.rglob("*")):
                if f.is_file():
                    arc = "artifacts/" + f.relative_to(FIXTURES).as_posix()
                    zf.write(f, arc)
                    if mac_junk:
                        zf.writestr("__MACOSX/" + arc.rsplit("/", 1)[0] + "/._" + f.name, b"junk")
            if mac_junk:
                zf.writestr("artifacts/.DS_Store", b"junk")
        return path

    def test_zip_import_matches_direct_export(self) -> None:
        direct = self._direct_export()
        status, bundle, text = self._import(self._zip_runs("runs.zip"), fixture=True)
        self.assertEqual(status, 0)
        self.assertEqual(_strip(bundle, self.tmp / 'work' / '_runs'), _strip(direct, FIXTURES))
        self.assertIn("runs found     m2b-run-001, m2b-run-002, m3.2-run-006, m3.2-run-007", text)
        # per-trial and combined published values are carried unchanged
        react = bundle["published"]["comparison"]["reactive-congestion-v1"]
        self.assertEqual((react["route_changes"], react["flow_mods_mid_trial"]), (15, 180))
        self.assertEqual((react["route_changes_total"], react["flow_mods_mid_trial_total"]), (30, 360))
        self.assertEqual(len(bundle["verification"]["comparison"]), 14)

    def test_targz_import_matches_direct_export(self) -> None:
        direct = self._direct_export()
        path = self.tmp / "mapleleaf-artifacts.tar.gz"
        with tarfile.open(path, "w:gz") as tf:
            tf.add(FIXTURES, arcname="artifacts")
        status, bundle, _ = self._import(path, fixture=True)
        self.assertEqual(_strip(bundle, self.tmp / 'work' / '_runs'), _strip(direct, FIXTURES))

    def test_non_live_runs_are_watermarked_without_flag(self) -> None:
        _, bundle, text = self._import(self._zip_runs("runs.zip"), fixture=False)
        self.assertTrue(bundle["fixture"])
        self.assertIn("non-live runs detected", text)

    def test_unsafe_archives_refused(self) -> None:
        bad = self.tmp / "evil.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../escape.txt", b"x")
        with self.assertRaises(SystemExit) as ctx:
            _quiet(import_archive.main, [str(bad), "--out", str(self.tmp / "o.json"),
                                         "--work", str(self.tmp / "work")])
        self.assertIn("'..'", str(ctx.exception))
        self.assertFalse((self.tmp / "escape.txt").exists())

        link = self.tmp / "link.tar"
        with tarfile.open(link, "w") as tf:
            info = tarfile.TarInfo("artifacts/x")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with self.assertRaises(SystemExit) as ctx:
            _quiet(import_archive.main, [str(link), "--out", str(self.tmp / "o.json"),
                                         "--work", str(self.tmp / "work")])
        self.assertIn("link", str(ctx.exception))

    def test_duplicate_runs_refused(self) -> None:
        z = self._zip_runs("runs.zip", mac_junk=False)
        z2 = self.tmp / "runs-copy.zip"
        shutil.copy(z, z2)
        with self.assertRaises(SystemExit) as ctx:
            self._import(z, z2, fixture=True)
        self.assertIn("more than once", str(ctx.exception))

    @unittest.skipUnless((SYNTH_FIGS / "cmp-route-timeline.png").is_file(), "no synthetic figures")
    def test_synthetic_figure_flagged_for_the_deck(self) -> None:
        figs = self.tmp / "figures.zip"
        with zipfile.ZipFile(figs, "w") as zf:
            for name in ("cmp-route-timeline.png", "captions.md"):
                zf.write(SYNTH_FIGS / name, "figures-m3.3/" + name)
        _, _, text = self._import(self._zip_runs("runs.zip"), figs, fixture=True)
        self.assertIn("NOT usable for the deck", text)
        self.assertIn("CAVEAT", text)


def _targz(path: Path, src: Path, arcname: str) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        tf.add(src, arcname=arcname)
    return path


@unittest.skipUnless(FIXTURES.is_dir() and (SYNTH_FIGS / "comparison_data.json").is_file(),
                     "synthetic fixtures / figures not found")
class TestFourArchiveInput(unittest.TestCase):
    """The operator's exact input: two reactive runs, M3.3 figures, M4B study."""

    STUDY = {
        "kind": "simulated-synthetic",
        "config": {"evaluation_seeds": list(range(1000, 1030)),
                   "topology_order": ["t1", "t2", "t3", "t4"],
                   "workload_order": ["w1", "w2", "w3", "w4", "w5", "w6"]},
        "overall": {
            "reactive": {"loss_pct": {"mean": 15.104}, "route_changes": {"mean": 58.483},
                         "flow_mods": {"mean": 702.4}},
            "adaptiveflow": {"loss_pct": {"mean": 7.7521}, "route_changes": {"mean": 1.8719},
                             "flow_mods": {"mean": 22.13}},
        },
    }

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mdemo-four-"))
        study = self.tmp / "src" / "m4b-study-001"
        study.mkdir(parents=True)
        (study / "study.json").write_text(json.dumps(self.STUDY), encoding="utf-8")
        figs = self.tmp / "src" / "figures-m3.3"
        shutil.copytree(SYNTH_FIGS, figs)
        self.figs_src = figs
        arch = self.tmp / "arch"
        arch.mkdir()
        self.archives = [
            _targz(arch / "m3.2-run-006.tar.gz", FIXTURES / "m3.2-run-006", "artifacts/m3.2-run-006"),
            _targz(arch / "m3.2-run-007.tar.gz", FIXTURES / "m3.2-run-007", "m3.2-run-007"),
            _targz(arch / "mapleleaf-m33-figures.tar.gz", figs, "artifacts/figures-m3.3"),
            _targz(arch / "mapleleaf-m4b-study.tar.gz", study, "artifacts/m4b-study-001"),
        ]

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, archives, fixture: bool = False):
        out = self.tmp / "replay.json"
        argv = [str(a) for a in archives] + [
            "--out", str(out), "--work", str(self.tmp / "work"),
            "--figures-out", str(self.tmp / "figs")]
        if fixture:
            argv.append("--fixture")
        status, text = _quiet(import_archive.main, argv)
        return status, json.loads(out.read_text(encoding="utf-8")), text

    def test_four_archives_build_the_bundle(self) -> None:
        status, bundle, text = self._run(self.archives)
        self.assertEqual(status, 0)
        self.assertIn("runs found     m3.2-run-006, m3.2-run-007", text)
        self.assertIn("conventional   from comparison_data.json", text)
        self.assertEqual(bundle["dataset"]["mode"], "reactive-raw+conventional-summary")
        # the animated replay comes only from the recorded reactive logs
        self.assertEqual([t["run_id"] for t in bundle["trials"]], ["m3.2-run-006", "m3.2-run-007"])
        self.assertTrue(all(t["util_t"] and t["files"] for t in bundle["trials"]))
        conv = bundle["conventional_summary"]
        self.assertEqual(conv["run_ids"], ["m2b-run-001", "m2b-run-002"])
        self.assertIsNone(conv["time_series"])
        # synthetic comparison_data / offline runs are always watermarked
        self.assertTrue(bundle["fixture"])
        self.assertEqual(len(bundle["verification"]["comparison"]), 14)
        self.assertEqual(len(bundle["verification"]["consistency"]), 18)
        self.assertTrue(bundle["verification"]["consistency_all_pass"])
        self.assertTrue(bundle["verification"]["study_all_pass"])
        self.assertIn("6/6 study cells PASS", text)
        for name in ("comparison_data.json", "captions.md",
                     "cmp-bottleneck-utilization.png", "cmp-route-timeline.png"):
            self.assertTrue((self.tmp / "figs" / name).is_file(), name)

    def test_numbers_equal_the_all_raw_export(self) -> None:
        """Conventional from comparison_data.json == conventional from the raw runs."""
        _, four, _ = self._run(self.archives, fixture=True)
        direct = self.tmp / "direct.json"
        _quiet(export_replay.main, ["--artifacts", str(FIXTURES), "--out", str(direct), "--fixture"])
        full = json.loads(direct.read_text(encoding="utf-8"))
        key = lambda c: (c["policy_id"], c["metric"])  # noqa: E731
        got = {key(c): (c["computed"], c["status"]) for c in four["verification"]["comparison"]}
        want = {key(c): (c["computed"], c["status"]) for c in full["verification"]["comparison"]}
        self.assertEqual(got, want)
        self.assertEqual(four["published"], full["published"])
        react_full = [t for t in full["trials"] if t["policy_id"] == "reactive-congestion-v1"]
        strip = lambda t: {k: v for k, v in t.items() if k not in ("source_dir", "files")}  # noqa: E731
        self.assertEqual([strip(t) for t in four["trials"]], [strip(t) for t in react_full])
        # conventional per-phase values are exactly the conventional rows of comparison_data
        cdata = json.loads((SYNTH_FIGS / "comparison_data.json").read_text(encoding="utf-8"))
        row = next(r for r in cdata["metrics"] if r["metric"] == "goodput"
                   and r["phase_id"] == "congested" and r["policy_id"] == "conventional-shortest-path")
        mine = four["conventional_summary"]["phases"]["congested"]["goodput_mbit_s"]
        self.assertEqual((mine["mean"], mine["values"]), (row["mean"], row["values"]))

    def test_tampered_comparison_data_fails_consistency(self) -> None:
        cdata = json.loads((self.figs_src / "comparison_data.json").read_text(encoding="utf-8"))
        for t in cdata["trials"]:
            if t["run_id"] == "m3.2-run-006":
                t["route_change_count"] += 1
        (self.figs_src / "comparison_data.json").write_text(json.dumps(cdata), encoding="utf-8")
        self.archives[2] = _targz(self.tmp / "arch" / "mapleleaf-m33-figures.tar.gz",
                                  self.figs_src, "artifacts/figures-m3.3")
        _, bundle, text = self._run(self.archives)
        self.assertFalse(bundle["verification"]["consistency_all_pass"])
        self.assertFalse(bundle["verification"]["comparison_all_pass"])
        self.assertIn("MISMATCH  m3.2-run-006 route changes", text)

    def test_without_comparison_data_refuses(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            self._run(self.archives[:2] + self.archives[3:])
        self.assertIn("no conventional run directories", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
