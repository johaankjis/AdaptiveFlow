"""Guard against hardcoded measurement data inside demo/ source files.

The demo must replay only what export_replay.py computed from the real
artifacts.  Published presentation scalars (scene 4/5 tables) are allowed;
embedded time-series measurements are not.  This test fails if any demo
source file contains a bare numeric sequence long enough to be a
measurement series, and checks that demo/data/ ships no committed bundle.
"""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = DEMO_DIR.parent

SOURCE_FILES = [
    DEMO_DIR / "app.js",
    DEMO_DIR / "index.html",
    DEMO_DIR / "style.css",
    DEMO_DIR / "export_replay.py",
    DEMO_DIR / "serve.py",
]

# a bracketed/parenthesised run of >= MIN_SERIES bare numbers (ints/floats)
MIN_SERIES = 10
_NUMBER = r"-?\d+(?:\.\d+)?(?:e-?\d+)?"
_SERIES_RE = re.compile(
    _NUMBER + r"(?:\s*,\s*" + _NUMBER + r"){" + str(MIN_SERIES - 1) + r",}"
)
_BRACKET_RE = re.compile(r"[\[(](.*?)[\])]", re.DOTALL)


class TestNoHardcodedMeasurements(unittest.TestCase):

    def test_source_files_exist(self) -> None:
        for path in SOURCE_FILES:
            self.assertTrue(path.is_file(), f"missing demo source file: {path}")

    def test_no_numeric_measurement_series_in_sources(self) -> None:
        problems = []
        for path in SOURCE_FILES:
            text = path.read_text(encoding="utf-8")
            for match in _BRACKET_RE.finditer(text):
                inner = match.group(1)
                if ";" in inner or ":" in inner or "=" in inner:
                    # objects/dicts with keys are data structure literals
                    # (scene timing tables, css pairs), not number series
                    continue
                if _SERIES_RE.search(inner):
                    problems.append(f"{path.name}: numeric series '{inner[:60]}...'")
        self.assertEqual(problems, [],
                         "hardcoded time-series-like data found: " + "; ".join(problems))

    def test_published_scalars_are_labeled(self) -> None:
        """The published presentation scalars must live in one clearly
        named block, not be scattered through rendering code."""
        text = (DEMO_DIR / "export_replay.py").read_text(encoding="utf-8")
        self.assertIn("PUBLISHED_MEASURED", text)
        self.assertIn("Published presentation values", text)
        app = (DEMO_DIR / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("9.59", app)
        self.assertNotIn("770.79", app)
        self.assertNotIn("15.10", app)
        self.assertNotIn("58.48", app)

    def test_data_dir_ships_no_bundle(self) -> None:
        data_dir = DEMO_DIR / "data"
        gitignore = (data_dir / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("replay.json", gitignore)
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "demo/data"],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            self.skipTest("git not available to list tracked files")
        tracked = [line for line in result.stdout.splitlines() if line.strip()]
        allowed = {"demo/data/README.md", "demo/data/.gitignore"}
        self.assertTrue(set(tracked) <= allowed,
                        f"unexpected tracked files in demo/data: {tracked}")
        self.assertNotIn("demo/data/replay.json", tracked)

    def test_nothing_tracked_outside_demo(self) -> None:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain"],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            self.skipTest("git not available")
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            path = line[3:].strip().strip('"')
            if not path:
                continue
            self.assertTrue(
                path == "demo" or path.startswith("demo/"),
                f"file outside demo/ modified/untracked by this work: {path}")


if __name__ == "__main__":
    unittest.main()
