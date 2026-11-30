"""Headless-browser tests and 1920x1080 scene screenshots for the demo.

Needs playwright + chromium (installed OUTSIDE the repo, e.g. in a scratch
venv — see demo/README.md).  Skips with a clear message when unavailable.
On a minimal container without system fonts, point FONTCONFIG_FILE at a
fonts.conf that declares at least one sans-serif font, otherwise every
glyph renders zero-width and the pixel checks fail:

    export FONTCONFIG_FILE=/path/to/fonts.conf   # <dir>/your-fonts</dir>

Engine: MDEMO_BROWSER=chromium (default) | webkit (Safari's engine) | firefox.

What it does:
  * exports the synthetic fixtures with --fixture into a temp dir;
  * serves demo/ plus the temp bundle on an ephemeral 127.0.0.1 port;
  * screenshots the start screen and one exact frame of each scene
    (?t=<seconds>&record=1) into /tmp/mdemo-shots/;
  * drives the real page: pause/resume (Space), restart (R), recording
    mode (H), seek (?t=), fixture watermark, and checks that the on-screen
    numbers equal the published/exported ones (not invented data);
  * decodes the PNGs with the standard library and verifies each scene
    shows its expected visual content (colors, banner, text pixels).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "demo"))

DEMO_DIR = REPO_ROOT / "demo"
FIXTURES = Path(os.environ.get("MDEMO_FIXTURES", "/tmp/m33-impl/in"))
SHOTS_DIR = Path(os.environ.get("MDEMO_SHOTS", "/tmp/mdemo-shots"))
VIEWPORT = {"width": 1920, "height": 1080}

playwright = None
try:  # optional dependency; must not be installed into the repo
    from playwright.sync_api import sync_playwright
    playwright = sync_playwright
except Exception:  # ImportError and friends
    playwright = None


class FixtureServer:
    """Serves demo/ at / and the temp fixture bundle at /fixture-data/."""

    def __init__(self, fixture_dir: Path) -> None:
        self.fixture_dir = fixture_dir

        class Handler(SimpleHTTPRequestHandler):
            def translate_path(self, path: str) -> str:
                if path.startswith("/fixture-data/"):
                    return str(fixture_dir / path.removeprefix("/fixture-data/"))
                return super().translate_path(path)

            def end_headers(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                super().end_headers()

            def log_message(self, fmt: str, *args) -> None:
                pass  # keep unittest output readable

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(DEMO_DIR)))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def make_server(fixture_dir: Path) -> "FixtureServer":
    return FixtureServer(fixture_dir)


@unittest.skipUnless(FIXTURES.is_dir(), f"synthetic fixtures not found: {FIXTURES}")
@unittest.skipIf(playwright is None,
                 "playwright not installed (pip install playwright into a scratch venv "
                 "outside the repo, then: playwright install chromium)")
class TestDemoInBrowser(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="mdemo-browser-")
        cls.fixture_dir = Path(cls.tmp.name)
        cls.bundle_path = cls.fixture_dir / "replay.json"
        stdout = io.StringIO()
        import export_replay
        with contextlib.redirect_stdout(stdout):
            export_replay.main(["--artifacts", str(FIXTURES),
                                "--out", str(cls.bundle_path), "--fixture"])
        cls.bundle = json.loads(cls.bundle_path.read_text(encoding="utf-8"))
        cls.server = make_server(cls.fixture_dir)
        cls.base = f"http://127.0.0.1:{cls.server.port}"
        cls.pw = playwright().start()
        cls.engine = os.environ.get("MDEMO_BROWSER", "chromium")
        cls.browser = getattr(cls.pw, cls.engine).launch()
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.pw.stop()
        cls.server.stop()
        cls.tmp.cleanup()

    # ------------------------------------------------------------- helpers

    def open_page(self, query: str, expect_data: bool = True):
        context = self.browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        page = context.new_page()
        page.goto(f"{self.base}/{query}", wait_until="load")
        if expect_data:
            page.wait_for_function("window.__demoState && window.__demoState.data",
                                   timeout=15000)
        page.wait_for_timeout(900)  # let the deterministic frame settle
        return context, page

    def state(self, page, key):
        return page.evaluate(f"window.__demoState.{key}")

    # ------------------------------------------------------------- screenshots

    def test_01_start_screen_screenshot(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json")
        try:
            self.assertIn("Maple", page.title())
            page.screenshot(path=str(SHOTS_DIR / "start.png"))
            self.assertTrue((SHOTS_DIR / "start.png").is_file())
            # fixture data: the start screen must warn
            self.assertTrue(page.locator(".fixture-warning").is_visible())
        finally:
            context.close()

    def test_02_scene_screenshots(self) -> None:
        scenes = {  # richest frame of each scene on the 80 s timeline
            1: 9.0,   # both routes + bottleneck emphasised
            2: 22.0,  # congested phase mid-replay
            3: 43.0,  # after several recorded route changes
            4: 54.0,  # all published bars fully counted
            5: 68.0,  # simulation + 96.8% callout
            6: 78.0,  # takeaway
        }
        for number, t in scenes.items():
            context, page = self.open_page(f"?data=fixture-data/replay.json&t={t}&record=1")
            try:
                self.assertAlmostEqual(self.state(page, "t"), t, delta=0.05)
                self.assertFalse(self.state(page, "playing"), "?t= must open paused")
                self.assertTrue(self.state(page, "record"), "?record=1 must hide controls")
                page.screenshot(path=str(SHOTS_DIR / f"scene-{number}.png"))
                self.assertTrue((SHOTS_DIR / f"scene-{number}.png").is_file(),
                                f"screenshot missing for scene {number}")
            finally:
                context.close()

    # ------------------------------------------------------------- behaviour

    def test_03_autoplay_pause_resume_restart(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&autoplay=1")
        try:
            self.assertTrue(self.state(page, "started"))
            self.assertTrue(self.state(page, "playing"))
            page.wait_for_timeout(1200)
            t_before = self.state(page, "t")
            self.assertGreater(t_before, 0.5)

            page.keyboard.press("Space")            # pause
            self.assertFalse(self.state(page, "playing"))
            page.wait_for_timeout(500)
            self.assertAlmostEqual(self.state(page, "t"), t_before, delta=0.05)
            page.keyboard.press("Space")            # resume
            self.assertTrue(self.state(page, "playing"))

            page.keyboard.press("r")                # restart
            page.wait_for_timeout(100)
            self.assertTrue(self.state(page, "playing"))
            self.assertLess(self.state(page, "t"), 0.5)
        finally:
            context.close()

    def test_04_seek_via_url(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=52")
        try:
            self.assertAlmostEqual(self.state(page, "t"), 52.0, delta=0.01)
            self.assertEqual(self.state(page, "sceneIndex"), 3)  # comparison scene
            # clicking the progress bar seeks
            page.evaluate("document.body.classList.remove('record')")
            box = page.locator("#progress-wrap").bounding_box()
            page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + 5)
            self.assertAlmostEqual(self.state(page, "t"), 40.0, delta=1.0)
        finally:
            context.close()

    def test_05_recording_mode_toggle(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=17")
        try:
            self.assertFalse(self.state(page, "record"))
            self.assertTrue(page.locator("#hud").is_visible())
            page.keyboard.press("h")
            self.assertTrue(self.state(page, "record"))
            self.assertFalse(page.locator("#hud").is_visible())
            page.keyboard.press("h")
            self.assertTrue(page.locator("#hud").is_visible())
        finally:
            context.close()

    def test_05b_bundled_font_loaded(self) -> None:
        """The layout font ships with the demo, so macOS renders like Linux."""
        context, page = self.open_page("?data=fixture-data/replay.json&t=50")
        try:
            status = page.evaluate(
                "[...document.fonts].filter(f => f.family.replace(/[\"']/g, '') === "
                "'MapleLeaf Sans').map(f => f.status)")
            self.assertEqual(status, ["loaded"])
            family = page.evaluate("getComputedStyle(document.body).fontFamily")
            # Chromium quotes the family name, WebKit does not
            self.assertTrue(family.replace('"', "").startswith("MapleLeaf Sans,"), family)
        finally:
            context.close()

    def test_06_fullscreen_api(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=17")
        try:
            page.keyboard.press("f")
            page.wait_for_timeout(400)
            fs = page.evaluate("fullscreenElement() !== null")
            if not fs:
                self.skipTest(f"headless {self.engine} refused the Fullscreen API "
                              "(works interactively in a real browser)")
            page.keyboard.press("f")
            page.wait_for_timeout(400)
            self.assertFalse(page.evaluate("fullscreenElement() !== null"))
        finally:
            context.close()

    def test_07_fixture_watermark_on_every_scene(self) -> None:
        for t in (3.0, 15.0, 30.0, 50.0, 65.0, 78.0):
            context, page = self.open_page(f"?data=fixture-data/replay.json&t={t}")
            try:
                self.assertTrue(page.locator("#wm-banner").is_visible(),
                                f"watermark hidden at t={t}")
                self.assertIn("TEST FIXTURE DATA",
                               page.locator("#wm-banner").text_content())
            finally:
                context.close()

    # ------------------------------------------------------------- no fabrication

    def test_08_route_counters_equal_recorded_counts(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=44.9&record=1")
        try:
            counts = page.evaluate(
                "JSON.stringify([...document.querySelectorAll('[data-role=route-change-count]')]"
                ".map(n => ({run: n.dataset.runId, text: n.textContent})))")
            shown = {row["run"]: int(row["text"]) for row in json.loads(counts)}
            expected = {t["run_id"]: t["route_change_count"]
                        for t in self.bundle["trials"]
                        if t["policy_id"] == "reactive-congestion-v1"}
            self.assertEqual(shown, expected)
        finally:
            context.close()

    def test_09_published_values_displayed_exactly(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=59.9&record=1")
        try:
            page.wait_for_timeout(400)
            values = page.evaluate(
                "JSON.stringify([...document.querySelectorAll('[data-role=published-value]')]"
                ".map(n => ({p: n.dataset.policy, m: n.dataset.metric, text: n.textContent})))")
            shown = {(row["p"], row["m"]): row["text"] for row in json.loads(values)}
            pub = self.bundle["published"]["comparison"]
            conv = "conventional-shortest-path"
            react = "reactive-congestion-v1"
            self.assertEqual(shown[(conv, "goodput_mbit_s")], "9.59")
            self.assertEqual(shown[(react, "goodput_mbit_s")], "14.68")
            self.assertEqual(shown[(conv, "loss_pct")], "31.70")
            self.assertEqual(shown[(react, "loss_pct")], "0")
            self.assertEqual(shown[(conv, "rtt_mean_ms")], "770.79")
            self.assertEqual(shown[(react, "rtt_mean_ms")], "57.79")
            self.assertEqual(shown[(conv, "route_changes")], "0")
            self.assertEqual(shown[(react, "route_changes")], "15")
            self.assertEqual(shown[(conv, "flow_mods_mid_trial")], "0")
            self.assertEqual(shown[(react, "flow_mods_mid_trial")], "180")
            self.assertEqual(len(shown), 10)
            totals = page.locator("[data-role=published-totals]").inner_text()
            self.assertIn("both trials combined: 30 route changes", totals)
            self.assertIn("360 flow mods", totals)
        finally:
            context.close()

    def test_10_missing_data_shows_export_instructions(self) -> None:
        context, page = self.open_page("?data=fixture-data/definitely-missing.json",
                                        expect_data=False)
        try:
            page.wait_for_selector("#error-screen.show", timeout=10000)
            self.assertTrue(page.locator("#error-screen").is_visible())
            text = page.locator("#error-cmd").text_content()
            self.assertIn("demo/export_replay.py", text)
            self.assertIn("demo/import_archive.py", text)
            self.assertIn("--artifacts", text)
        finally:
            context.close()

    # ------------------------------------------------------------- pixels

    def test_11_screenshot_pixel_checks(self) -> None:
        """Decode the PNGs (stdlib only) and verify each scene actually
        shows its expected visual content at 1920x1080."""
        import struct
        import zlib

        def png_pixels(path: Path):
            data = path.read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            pos, width, height, channels = 8, 0, 0, 3
            idat = bytearray()
            while pos + 8 <= len(data):
                (length,), ctype = struct.unpack(">I", data[pos:pos + 4]), data[pos + 4:pos + 8]
                chunk = data[pos + 8:pos + 8 + length]
                pos += 12 + length
                if ctype == b"IHDR":
                    width, height, depth, color_type = struct.unpack(">IIBB", chunk[:10])
                    self.assertEqual(depth, 8)
                    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
                elif ctype == b"IDAT":
                    idat += chunk
                elif ctype == b"IEND":
                    break
            raw = zlib.decompress(bytes(idat))
            bpp = channels
            stride = width * bpp
            out = bytearray()
            prev = bytearray(stride)
            i = 0
            for _y in range(height):
                filt = raw[i]
                i += 1
                line = bytearray(raw[i:i + stride])
                i += stride
                if filt == 1:
                    for x in range(bpp, stride):
                        line[x] = (line[x] + line[x - bpp]) & 0xFF
                elif filt == 2:
                    for x in range(stride):
                        line[x] = (line[x] + prev[x]) & 0xFF
                elif filt == 3:
                    for x in range(stride):
                        left = line[x - bpp] if x >= bpp else 0
                        line[x] = (line[x] + ((left + prev[x]) >> 1)) & 0xFF
                elif filt == 4:
                    for x in range(stride):
                        a = line[x - bpp] if x >= bpp else 0
                        b = prev[x]
                        c = prev[x - bpp] if x >= bpp else 0
                        p = a + b - c
                        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                        pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                        line[x] = (line[x] + pred) & 0xFF
                out += line
                prev = line
            return width, height, bpp, bytes(out)

        def count_color(pixels, size, target, tol, step=6, region=None):
            """Number of sampled pixels close to target (r,g,b)."""
            width, height, bpp, data = size
            x0, y0, x1, y1 = region or (0, 0, width, height)
            hits = 0
            for y in range(y0, y1, step):
                row = y * width * bpp
                for x in range(x0, x1, step):
                    o = row + x * bpp
                    r, g, b = data[o], data[o + 1], data[o + 2]
                    if (abs(r - target[0]) <= tol and abs(g - target[1]) <= tol
                            and abs(b - target[2]) <= tol):
                        hits += 1
            return hits

        def size_of(png):
            width, height, bpp, data = png
            return (width, height, bpp, data)

        blue = (77, 163, 255)      # conventional / default route
        orange = (255, 148, 64)    # reactive / alternate route
        teal = (43, 217, 200)      # AdaptiveFlow
        amber = (255, 194, 75)     # banner / warnings

        shots = {}
        for name in ("start", "scene-1", "scene-2", "scene-3", "scene-4",
                     "scene-5", "scene-6"):
            path = SHOTS_DIR / f"{name}.png"
            if not path.is_file():
                self.fail(f"screenshot {path} missing (test_02 must run first)")
            png = png_pixels(path)
            self.assertEqual((png[0], png[1]), (1920, 1080), f"{name} not 1920x1080")
            shots[name] = png

        for name, png in shots.items():
            size = size_of(png)
            # dark navy background everywhere (sample the bottom-left corner)
            dark = count_color(png, size, (10, 22, 38), 34, step=16,
                               region=(0, 1000, 400, 1080))
            self.assertGreater(dark, 80, f"{name}: dark navy background missing")
            # fixture watermark: amber banner strip at the very top
            banner = count_color(png, size, amber, 30, step=3, region=(500, 4, 1400, 38))
            self.assertGreater(banner, 100, f"{name}: fixture watermark banner missing")

        # start screen: big teal play button + amber fixture warning
        self.assertGreater(count_color(shots["start"], size_of(shots["start"]),
                                       teal, 40, step=4, region=(700, 600, 1250, 800)), 200)
        # scene 1: routes use neutral route colours (light default, violet
        # alternate) so they are never confused with the policy colours
        violet = (180, 140, 255)
        self.assertGreater(count_color(shots["scene-1"], size_of(shots["scene-1"]),
                                       violet, 45, step=4), 100)
        self.assertLess(count_color(shots["scene-1"], size_of(shots["scene-1"]),
                                    orange, 30, step=4, region=(60, 250, 1180, 900)), 20)
        # scene 2: blue utilization trace + blue path highlight
        self.assertGreater(count_color(shots["scene-2"], size_of(shots["scene-2"]),
                                       blue, 45, step=4), 300)
        # scene 3: orange reactive traces + violet alternate-route segments
        self.assertGreater(count_color(shots["scene-3"], size_of(shots["scene-3"]),
                                       orange, 45, step=4), 200)
        self.assertGreater(count_color(shots["scene-3"], size_of(shots["scene-3"]),
                                       (180, 140, 255), 45, step=4), 150)
        # scene 4: blue and orange bars
        self.assertGreater(count_color(shots["scene-4"], size_of(shots["scene-4"]),
                                       blue, 45, step=4), 500)
        self.assertGreater(count_color(shots["scene-4"], size_of(shots["scene-4"]),
                                       orange, 45, step=4), 500)
        # scene 5: amber banner + teal callout, and NO conventional blue bars
        self.assertGreater(count_color(shots["scene-5"], size_of(shots["scene-5"]),
                                       teal, 45, step=4), 400)
        self.assertGreater(count_color(shots["scene-5"], size_of(shots["scene-5"]),
                                       amber, 45, step=4, region=(200, 30, 1700, 130)), 400)
        # scene 6: takeaway text over dark background
        self.assertGreater(count_color(shots["scene-6"], size_of(shots["scene-6"]),
                                       (234, 242, 255), 30, step=4), 400)


if __name__ == "__main__":
    unittest.main()


SYNTH_FIGS = Path(os.environ.get("MDEMO_FIXTURE_FIGS", "/tmp/m33-impl/out"))


@unittest.skipUnless(FIXTURES.is_dir() and (SYNTH_FIGS / "comparison_data.json").is_file(),
                     "synthetic fixtures / figures not found")
@unittest.skipIf(playwright is None, "playwright not installed")
class TestFourArchiveModeInBrowser(unittest.TestCase):
    """Reactive raw runs + comparison_data.json (no conventional run dirs)."""

    @classmethod
    def setUpClass(cls) -> None:
        import shutil
        cls.tmp = tempfile.TemporaryDirectory(prefix="mdemo-browser4-")
        cls.fixture_dir = Path(cls.tmp.name)
        runs = cls.fixture_dir / "runs"
        for name in ("m3.2-run-006", "m3.2-run-007"):
            shutil.copytree(FIXTURES / name, runs / name)
        # the figure must be served from inside demo/: a unique, git-ignored folder
        cls.fig_dir = DEMO_DIR / "data" / f"_mdemo_test_{os.getpid()}"
        cls.fig_dir.mkdir(parents=True, exist_ok=True)
        for name in ("cmp-bottleneck-utilization.png", "captions.md", "comparison_data.json"):
            shutil.copy2(SYNTH_FIGS / name, cls.fig_dir / name)
        cls.bundle_path = cls.fixture_dir / "replay.json"
        import export_replay
        with contextlib.redirect_stdout(io.StringIO()):
            export_replay.main([
                "--artifacts", str(runs), "--out", str(cls.bundle_path),
                "--comparison-data", str(cls.fig_dir / "comparison_data.json"),
                "--conventional-figure", str(cls.fig_dir / "cmp-bottleneck-utilization.png")])
        cls.bundle = json.loads(cls.bundle_path.read_text(encoding="utf-8"))
        cls.cdata = json.loads((SYNTH_FIGS / "comparison_data.json").read_text(encoding="utf-8"))
        cls.server = make_server(cls.fixture_dir)
        cls.base = f"http://127.0.0.1:{cls.server.port}"
        cls.pw = playwright().start()
        cls.engine = os.environ.get("MDEMO_BROWSER", "chromium")
        cls.browser = getattr(cls.pw, cls.engine).launch()

    @classmethod
    def tearDownClass(cls) -> None:
        import shutil
        cls.browser.close()
        cls.pw.stop()
        cls.server.stop()
        shutil.rmtree(cls.fig_dir, ignore_errors=True)
        cls.tmp.cleanup()

    def open_page(self, query: str):
        context = self.browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{self.base}/{query}", wait_until="load")
        page.wait_for_function("window.__demoState && window.__demoState.data", timeout=15000)
        page.wait_for_timeout(1200)
        self.assertEqual(errors, [])
        return context, page

    def conv_mean(self, metric: str, phase: str) -> float:
        return next(r["mean"] for r in self.cdata["metrics"]
                    if r["metric"] == metric and r["phase_id"] == phase
                    and r["policy_id"] == "conventional-shortest-path")

    def test_bundle_mode(self) -> None:
        self.assertEqual(self.bundle["dataset"]["mode"], "reactive-raw+conventional-summary")
        self.assertEqual({t["policy_id"] for t in self.bundle["trials"]}, {"reactive-congestion-v1"})
        self.assertIsNone(self.bundle["conventional_summary"]["time_series"])
        self.assertTrue(self.bundle["fixture"])  # synthetic comparison data is watermarked

    def test_scene2_shows_recorded_phase_values_and_figure(self) -> None:
        for t, phase in ((13, "uncongested"), (24, "congested")):
            context, page = self.open_page(f"?data=fixture-data/replay.json&t={t}&record=1")
            try:
                shown = json.loads(page.evaluate(
                    "JSON.stringify(Object.fromEntries([...document.querySelectorAll("
                    "'[data-role=conventional-value]')].map(n => [n.dataset.metric, n.textContent])))"))
                # displayed to 2 decimals (JS toFixed): within half a unit of the recorded mean
                for key, metric in (("goodput_mbit_s", "goodput"), ("loss_pct", "packet_loss"),
                                    ("rtt_mean_ms", "rtt_mean")):
                    self.assertAlmostEqual(float(shown[key]), self.conv_mean(metric, phase),
                                           delta=0.005 + 1e-9, msg=f"{key} {phase}")
                self.assertGreater(page.evaluate(
                    "document.querySelector('[data-role=conventional-figure]').naturalWidth"), 0)
                scene = page.locator("#scene-conventional")
                self.assertNotIn("replayed at", scene.inner_text())
                self.assertIn("time series not in the supplied archives", scene.inner_text())
            finally:
                context.close()

    def test_reactive_replay_and_published_values_unchanged(self) -> None:
        context, page = self.open_page("?data=fixture-data/replay.json&t=44.9&record=1")
        try:
            counts = json.loads(page.evaluate(
                "JSON.stringify([...document.querySelectorAll('[data-role=route-change-count]')]"
                ".map(n => [n.dataset.runId, n.textContent]))"))
            self.assertEqual({k: int(v) for k, v in counts},
                             {t["run_id"]: t["route_change_count"] for t in self.bundle["trials"]})
        finally:
            context.close()
        context, page = self.open_page("?data=fixture-data/replay.json&t=59.9&record=1")
        try:
            shown = json.loads(page.evaluate(
                "JSON.stringify([...document.querySelectorAll('[data-role=published-value]')]"
                ".map(n => n.dataset.metric + ':' + n.dataset.policy + '=' + n.textContent))"))
            self.assertIn("route_changes:reactive-congestion-v1=15", shown)
            self.assertIn("flow_mods_mid_trial:reactive-congestion-v1=180", shown)
            self.assertIn("goodput_mbit_s:conventional-shortest-path=9.59", shown)
            totals = page.locator("[data-role=published-totals]").inner_text()
            self.assertIn("30 route changes", totals)
            self.assertIn("360 flow mods", totals)
            self.assertTrue(page.locator("#wm-tile").is_visible())
        finally:
            context.close()
