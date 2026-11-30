# M-Demo on macOS (no Ubuntu host)

The demo replays the **recorded** Mininet trials; on a Mac it reads them from
the artifact **archives** copied off the Ubuntu host. Nothing is re-run, and
no number is typed in by hand: the same `export_replay.py` code path builds
`demo/data/replay.json` and prints the same VERIFICATION table.

Requirements: macOS with `python3` 3.9+ (the one from `xcode-select --install`
is enough), Google Chrome or Safari. No pip packages for the demo itself.

## The four archives

The supported input is exactly what the operator has:

| archive | contains | used for |
|---|---|---|
| `m3.2-run-006.tar.gz` | reactive trial 1 run directory (`summary.json`, `raw/…`) | scene 3 animated replay, scene 4 reactive values |
| `m3.2-run-007.tar.gz` | reactive trial 2 run directory | scene 3 animated replay, scene 4 reactive values |
| `mapleleaf-m33-figures.tar.gz` | M3.3 `comparison_data.json`, `captions.md`, `cmp-*.png` | **conventional** results (scene 2, scene 4), scene-2 figure, slide-3 route timeline |
| `mapleleaf-m4b-study.tar.gz` | `m4b-study-001/study.json` | verifies the scene-5 simulation numbers |

The conventional run directories (`m2b-run-001`, `m2b-run-002`) are **not
required**. Without them the conventional results come from
`comparison_data.json`, which the M3.3 figure layer computed on the Ubuntu
host from those runs: per-phase goodput / loss / RTT / utilization for each
trial, and per-trial route changes, decisions and flow-mod counts. It holds
no conventional time series, so scene 2 shows the recorded per-phase values
and the measured `cmp-bottleneck-utilization.png` instead of a replay —
nothing is interpolated or invented. (If the conventional run directories
ever turn up, add their archives and scene 2 becomes a replay again.)

The export additionally checks that the reactive raw logs agree **exactly**
with the reactive entries of `comparison_data.json` (per-phase means, route
changes, decisions, mid-trial rule changes per trial). A mismatch means the
logs are not the ones the figures were made from; the scene-4 chip then
says so.

Folder nesting inside the archives does not matter; Finder's `__MACOSX/` and
`._*` entries are ignored; unsafe entries (absolute paths, `..`, links) are
refused.

## Exact commands

```sh
# 1. Get the reviewed branch
git clone https://github.com/johaankjis/mapleleaf.git ~/mapleleaf   # or: cd ~/mapleleaf && git fetch origin
cd ~/mapleleaf
git checkout m-demo-integration
git pull --ff-only

# 2. Import the four archives and build demo/data/replay.json
cd ~/mapleleaf
python3 demo/import_archive.py \
  ~/Downloads/m3.2-run-006.tar.gz \
  ~/Downloads/m3.2-run-007.tar.gz \
  ~/Downloads/mapleleaf-m33-figures.tar.gz \
  ~/Downloads/mapleleaf-m4b-study.tar.gz
```

Check the printed output before presenting:

* `runs found     m3.2-run-006, m3.2-run-007`
* `conventional   from comparison_data.json (run directories not supplied; …)`
* `figures        copied to …/demo/data/figures (measured)`
* **no** `non-live runs detected` line (that line means synthetic data; the
  demo would be watermarked TEST FIXTURE)
* `14/14 cells PASS` — conventional (from comparison_data.json): goodput
  9.59, loss 31.70, mean RTT 770.79, route changes 0 per trial / 0 combined,
  mid-trial flow mods 0 per trial / 0 combined; reactive (from the raw logs):
  14.68, 0, 57.79, route changes **15 per trial / 30 combined**, mid-trial
  flow mods **180 per trial / 360 combined**
* `18/18 consistency cells PASS`
* `6/6 study cells PASS`
* `slide 3 next:  python3 presentation/assets/insert_route_timeline.py …`

```sh
# 3. Serve and open (Chrome full screen; Safari: MDEMO_BROWSER=safari)
bash demo/run_mac.sh
```

`run_mac.sh` starts `python3 demo/serve.py 8000` on 127.0.0.1 only, opens
`http://127.0.0.1:8000/?record=1` and waits on the title card. Ctrl+C in the
terminal stops the server. Manual equivalent:

```sh
python3 demo/serve.py            # terminal 1
open -a Safari 'http://127.0.0.1:8000/?record=1'                 # or
open -na "Google Chrome" --args --start-fullscreen --app='http://127.0.0.1:8000/?record=1'
```

Keys: **Space** start / pause / resume · **R** restart · **F** full screen ·
**H** show / hide controls and cursor. The run is 80 s.

## Recording on the Mac

1. Full screen the page (Chrome opens full screen; in Safari press **F**).
2. Press **Cmd+Shift+5** and choose **Record Entire Screen** (or **Record
   Selected Portion** drawn tightly around the 16:9 picture: MacBook screens
   are 16:10, so the demo letterboxes with thin bars above and below).
3. Click **Record**, then press **Space** in the page. Stop recording
   (menu-bar stop button) after the takeaway frame has held ~3 s.

To get an exact 1920×1080 file from a full-screen Retina recording
(e.g. 3024×1964 on a 14" MacBook Pro), crop the bars and scale:

```sh
ffmpeg -i ~/Desktop/Screen\ Recording*.mov \
  -vf "crop=iw:iw*9/16,scale=1920:1080:flags=lanczos" \
  -c:v libx264 -preset slow -crf 18 -pix_fmt yuv420p -an mapleleaf-demo.mp4
```

(`brew install ffmpeg` if needed; QuickTime's File › Export As › 1080p also
works on a Selected Portion recording.)

## Slide 3: insert the measured route timeline (PowerPoint)

Only after step 2 printed `slide 3 next: …` (the figure's captions carry no synthetic-data CAVEAT):

```sh
python3 -m venv ~/mapleleaf-venv
~/mapleleaf-venv/bin/pip install python-pptx
~/mapleleaf-venv/bin/python presentation/assets/insert_route_timeline.py demo/data/figures/cmp-route-timeline.png
~/mapleleaf-venv/bin/python presentation/assets/qa_check.py      # must end: ALL CHECKS PASSED
```

This replaces only the dashed placeholder on slide 3 with the figure (scaled
to the same frame) and updates the one speaker-note sentence about that
frame; every other slide, value and note is untouched. The script refuses a
figure whose `captions.md` carries the synthetic-data CAVEAT. Then open
`presentation/AdaptiveFlow.pptx` in PowerPoint or Keynote, check slide 3, and
export **File › Export › PDF** over `presentation/AdaptiveFlow.pdf` (or add
`--pdf` to the insert command if LibreOffice is installed).

## Verified here (Linux container standing in for the Mac)

* Python 3.9.20 (the macOS system version): export, archive import, unit tests,
  including the four-archive input built from the synthetic fixtures (named
  exactly like the operator's archives). The real archives were not
  available here, so the 14/14, 18/18 and 6/6 PASS lines above are what the
  real data must print, not results observed on it.
* Four-archive mode gives the same 14 check values as an export from all
  four raw run directories (tested), and the identical reactive replay data.
* WebKit (Safari's engine, Playwright 2388) and Chromium at 1920×1080: all
  browser tests, including full screen, pause/resume/restart, recording mode,
  on-screen values, and screenshots of every scene.
* Not verified here: a physical Mac, Safari.app itself, and the Cmd+Shift+5
  recording; do one full dry run on the Mac before recording.
