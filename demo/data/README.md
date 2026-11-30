# demo/data/

The replay bundle `replay.json` is generated **on the machine that holds the
recorded artifacts** and is deliberately **not committed**:

```sh
python3 demo/export_replay.py --artifacts artifacts --out demo/data/replay.json
```

or, from artifact archives (e.g. on a Mac, see `demo/MAC.md`):

```sh
python3 demo/import_archive.py ~/Downloads/mapleleaf-artifacts.tar.gz
```

which unpacks into `imported/` and copies a measured (non-CAVEAT)
`cmp-route-timeline.png` into `figures/`; both folders are git-ignored.

`export_replay.py` embeds absolute source paths, SHA-256 hashes of every
source file, and the export timestamp, and prints a VERIFICATION table that
compares the exported values against the published presentation numbers.

Use `--fixture` **only** for synthetic test fixtures; the demo then shows a
persistent "TEST FIXTURE DATA — NOT RESEARCH MEASUREMENTS" watermark.

The page loads `data/replay.json` by default; override with `?data=<path>`
(relative to the demo directory, e.g. `?data=fixture-data/replay.json`).
