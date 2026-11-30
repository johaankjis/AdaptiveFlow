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
    def test_synthetic_figure_is_not_copied(self) -> None:
        figs = self.tmp / "figures.zip"
        with zipfile.ZipFile(figs, "w") as zf:
            for name in ("cmp-route-timeline.png", "captions.md"):
                zf.write(SYNTH_FIGS / name, "figures-m3.3/" + name)
        _, _, text = self._import(self._zip_runs("runs.zip"), figs, fixture=True)
        self.assertIn("route timeline NOT used", text)
        self.assertIn("CAVEAT", text)
        self.assertFalse((self.tmp / "figs" / "cmp-route-timeline.png").exists())


if __name__ == "__main__":
    unittest.main()
