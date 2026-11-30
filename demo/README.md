# MapleLeaf M-Demo — replay dashboard for the presentation

A local, read-only, browser replay of completed AdaptiveFlow research:
**six scripted scenes, 80 s total** (10 + 15 + 20 + 15 + 15 + 5 — the brief's
per-scene durations sum to 80 s), designed for capture at exactly
**1920×1080**. Plain HTML/CSS/vanilla JS, no frameworks, no CDN, no external
APIs; a stdlib Python launcher serves it. It replays **only exported real
artifacts** — the app never falls back to invented data.

> Replays of recorded trials are compressed in time and labelled as such
> (scene 2: "replayed at 4× speed", scene 3: "replayed at 3× speed").
> Scene 5 shows simulation numbers under a prominent
> "SIMULATED — NOT LIVE MEASUREMENTS" banner. If the bundle was exported
> with `--fixture`, or from runs that were not executed live, every scene
> carries an unmissable "TEST FIXTURE DATA — NOT RESEARCH MEASUREMENTS"
> watermark.

**Four-archive input (no conventional run directories):** with only
`m3.2-run-006.tar.gz`, `m3.2-run-007.tar.gz`, `mapleleaf-m33-figures.tar.gz`
and `mapleleaf-m4b-study.tar.gz`, the reactive scenes replay the recorded
reactive logs and the conventional results come from the M3.3
`comparison_data.json` (scene 2 shows the recorded per-phase values and the
measured `cmp-bottleneck-utilization.png`; no conventional time series is
drawn). The export also checks that the reactive raw logs agree exactly with
the reactive entries of `comparison_data.json`.

**On a Mac (no Ubuntu host): see [MAC.md](MAC.md)** — `import_archive.py`
builds the same bundle from the artifact archives, `run_mac.sh` serves and
opens it. The page bundles its own font (`fonts/`, SIL OFL 1.1), so the
layout is identical on macOS and Linux.

---

## Ubuntu 24.04 — exact operator steps

Run on the machine that holds `artifacts/`
(`m2b-run-001`, `m2b-run-002`, `m3.2-run-006`, `m3.2-run-007`, optionally
`m4b-study-001`, `figures-m3.3`).

### 1. Export the replay bundle (reads artifacts strictly read-only)

```sh
cd ~/mapleleaf                      # the MapleLeaf checkout
python3 demo/export_replay.py --artifacts artifacts --out demo/data/replay.json
```

Read the printed **VERIFICATION table** — every congested-phase cell must
say `PASS` against the published values (goodput 9.59 vs 14.68 Mbit/s,
loss 31.70 % vs 0 %, mean RTT 770.79 vs 57.79 ms, route changes 0 vs 15
per trial, mid-trial flow mods 0 vs 180 per trial, and the reactive totals
over both trials: 30 route changes and 360 mid-trial flow mods). If `artifacts/m4b-study-001/study.json`
exists it is verified too (`--study <dir>` to point elsewhere); otherwise
the script prints `not checked`. A MISMATCH never aborts the export.

### 2. Serve locally

```sh
python3 demo/serve.py               # serves demo/ at http://127.0.0.1:8000
```

### 3. Open at 1920×1080, fullscreen, no browser chrome

Chromium (recommended for recording):

```sh
chromium --kiosk --window-size=1920,1080 --disable-infobars \
         --noerrdialogs http://127.0.0.1:8000/
```

Firefox alternative:

```sh
firefox --kiosk --window-size=1920,1080 http://127.0.0.1:8000/
```

Make sure the display (or the Xvfb screen) is **exactly 1920×1080**; the
stage scales to fit and letterboxes anything else.

### 4. Run the demo

- Press **Play** on the start screen (or add `?autoplay=1`).
- Press **F** for fullscreen (Fullscreen API) — or use kiosk mode above.
- Press **H** (recording mode) to hide all controls **and the cursor**.
  Shortcuts are documented on the start screen and hidden in record mode.
- **Space** pause/resume · **R** restart · progress bar shows scene
  markers and elapsed/total time; click it to seek.

One-shot recording URL (autoplays, controls already hidden):

```
http://127.0.0.1:8000/?autoplay=1&record=1
```

Useful URL parameters: `?data=<path>` (override `data/replay.json`),
`?t=<seconds>` (open paused at an exact frame), `?autoplay=1`, `?record=1`.

### 5. Record at 1920×1080

OBS Studio: add an X11 display capture, set the canvas to 1920×1080 @ 30 fps,
then press Play and record the 80 s sequence; the demo **holds its final
frame** at the end, so stop recording after the hold.

Or with plain `ffmpeg`:

```sh
ffmpeg -f x11grab -video_size 1920x1080 -framerate 30 -i :0.0 \
       -c:v libx264 -preset veryfast -crf 18 -pix_fmt yuv420p \
       mapleleaf-demo.mp4
```

### 6. Verify the recording

- Total duration ≈ 80 s plus your hold at the final frame.
- Scenes 2–4 must show "RECORDED MININET REPLAY — <run ids>"; scene 5 must
  show the amber "SIMULATED — NOT LIVE MEASUREMENTS" banner.
- With real artifacts there is **no** "TEST FIXTURE DATA" watermark; if you
  see it, the bundle came from `--fixture` data — re-export (step 1).
- No controls, no cursor in the capture (recording mode was on).

---

## Files

| File | Purpose |
| --- | --- |
| `export_replay.py` | CLI exporter; reuses the repo loaders (`visualization.comparative`, `visualization.data`, `mapleleaf.metrics`); embeds provenance (absolute paths, SHA-256, timestamp) and prints the VERIFICATION table |
| `index.html`, `app.js`, `style.css` | the 1920×1080 dashboard; one deterministic clock drives all six scenes |
| `serve.py` | stdlib launcher (127.0.0.1:8000) |
| `data/` | export target; `replay.json` is git-ignored |
| `NARRATION.md` | timed narration script matching each scene |
| `tests/` | stdlib unittest: exporter vs fixtures, no-hardcoded-data guard, optional headless-browser checks |

## Testing

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s demo/tests -v
```

The browser tests need playwright + chromium **outside the repo**:

```sh
python3 -m venv /tmp/mdemo-venv
/tmp/mdemo-venv/bin/python -m pip install playwright
/tmp/mdemo-venv/bin/python -m playwright install chromium
PYTHONDONTWRITEBYTECODE=1 /tmp/mdemo-venv/bin/python -m unittest \
    demo.tests.test_browser -v
```

They skip with a clear message when no browser is available.

> On a minimal container without system fonts, text renders zero-width;
> give the browser a fontconfig first:
>
> ```sh
> export FONTCONFIG_FILE=/path/to/fonts.conf   # a <dir> with at least one sans-serif font
> ```
>
> A normal Ubuntu desktop already has fonts — this is only for headless CI.

## Scene timeline (80 s)

| # | Scene | Time | Content |
| --- | --- | --- | --- |
| 1 | Topology | 0–10 s | diamond topology from `scenarios/diamond-v1.json`; default route, alternate route, 10 Mbit/s s2–s4 bottleneck |
| 2 | Conventional | 10–25 s | recorded trial replay at 4×: utilization trace with phase shading, static path, live-ticking phase goodput/loss/RTT. Four-archive input: recorded per-phase goodput/loss/RTT and per-trial counts from comparison_data.json, measured cmp-bottleneck-utilization.png, static path; no time series |
| 3 | Reactive | 25–45 s | both recorded trials at 3×: path switches at the recorded times, per-trial route-change counters (equal to the decision-log counts; published: 15 per trial) and a combined counter (published: 30), 0.8/0.5 thresholds |
| 4 | Comparison | 45–60 s | published measured congested-phase values (counts per trial), reactive totals over both trials (30 route changes, 360 mid-trial flow mods), animated bars/counters, export-time verification chip |
| 5 | Simulation | 60–75 s | SIMULATED banner; modeled reactive vs AdaptiveFlow: loss 15.10 % vs 7.75 %, route changes 58.48 vs 1.87, flow mods 702 vs 22; "96.8 % fewer modeled route changes" |
| 6 | Takeaway | 75–80 s | "Better routing means knowing when to change paths and when to stay." — final frame held |
