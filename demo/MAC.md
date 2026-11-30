# M-Demo on macOS (no Ubuntu host)

The demo replays the **recorded** Mininet trials; on a Mac it reads them from
the artifact **archives** copied off the Ubuntu host. Nothing is re-run, and
no number is typed in by hand: the same `export_replay.py` code path builds
`demo/data/replay.json` and prints the same VERIFICATION table.

Requirements: macOS with `python3` 3.9+ (the one from `xcode-select --install`
is enough), Google Chrome or Safari. No pip packages for the demo itself.

## What the archives must contain

Any mix of `.zip`, `.tar.gz`/`.tgz`, `.tar.bz2`, `.tar.xz` (or unpacked
folders) holding these folders from the Ubuntu `artifacts/` directory:

| folder | used for |
|---|---|
| `m2b-run-001`, `m2b-run-002` | conventional trials (scenes 2 and 4) |
| `m3.2-run-006`, `m3.2-run-007` | reactive trials (scenes 3 and 4) |
| `m4b-study-001` | verifies the scene-5 simulation numbers (optional; otherwise "not checked") |
| `figures-m3.3` | `cmp-route-timeline.png` + `captions.md` for slide 3 (optional) |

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

# 2. Import the archives and build demo/data/replay.json
python3 demo/import_archive.py ~/Downloads/mapleleaf-artifacts.tar.gz
#   (several archives are fine: python3 demo/import_archive.py runs.zip m4b-study-001.zip figures-m3.3.zip)
```

Check the printed output before presenting:

* `runs found     m2b-run-001, m2b-run-002, m3.2-run-006, m3.2-run-007`
* **no** `non-live runs detected` line (that line means the data are synthetic
  and the demo will be watermarked TEST FIXTURE)
* `14/14 cells PASS` — goodput 9.59 / 14.68, loss 31.70 / 0, mean RTT
  770.79 / 57.79, route changes **0 / 15 per trial** and **0 / 30 combined**,
  mid-trial flow mods **0 / 180 per trial** and **0 / 360 combined**
* `6/6 study cells PASS` if `m4b-study-001` was included
* `route timeline copied to demo/data/figures/cmp-route-timeline.png` if
  `figures-m3.3` was included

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

Only after step 2 printed `route timeline copied to …`:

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

* Python 3.9.20 (the macOS system version): export, archive import, unit tests.
* WebKit (Safari's engine, Playwright 2388) and Chromium at 1920×1080: all
  browser tests, including full screen, pause/resume/restart, recording mode,
  on-screen values, and screenshots of every scene.
* Not verified here: a physical Mac, Safari.app itself, and the Cmd+Shift+5
  recording; do one full dry run on the Mac before recording.
