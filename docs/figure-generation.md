# MapleLeaf M2C — Figure Generation Guide

This document explains how to generate publication-quality figures from M2B
trial summaries, on the Ubuntu experiment host, using
`scripts/generate_figures.py`.

> **Scientific integrity reminder:** MapleLeaf never fabricates results.
> Figures are rendered **only** from recorded trial summary JSON files
> (`mapleleaf.summary-v1`). Synthetic test fixtures are always labeled
> **synthetic**; measured trial summaries (`execution_mode:
> "live-mininet"`) are labeled as measured. With two trials, no statistical
> significance is claimed anywhere.

## Prerequisites

The offline test suite and all existing MapleLeaf code run on the standard
library alone. Figure generation additionally needs:

```jsonc
// requirements-visualization.txt (installed on the Ubuntu host only)
matplotlib==3.9.2
networkx==3.4.2
```

Install on the Ubuntu host (inside the existing `.venv`):

```sh
.venv/bin/pip install -r requirements-visualization.txt
```

**Do not** install these on the ZimaOS development container; the
`visualization` package imports without them and `tests/test_visualization.py`
skips rendering tests when matplotlib is absent.

## Inputs

Each `--summary` argument must be a `mapleleaf.summary-v1` JSON file written
by `mapleleaf.runner` (e.g. `artifacts/m2b-run-001/summary.json`). Invalid
or missing keys produce a clear error and a nonzero exit; nothing is
substituted or interpolated. The topology diagram is rendered from the
scenario file (`scenarios/diamond-v1.json` by default).

## Generating figures from the two M2B trials

On the Ubuntu host, from the repository root, after
[checkout of the integration commit](#checkout):

```sh
# 1. Offline regression suite must still pass
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

# 2. Generate all figures from both M2B trial summaries
.venv/bin/python3 scripts/generate_figures.py \
  --summary artifacts/m2b-run-001/summary.json \
  --summary artifacts/m2b-run-002/summary.json \
  --topology scenarios/diamond-v1.json \
  --output-dir artifacts/figures \
  --formats pdf,svg,png

# 3. Figure inputs and provenance check (read-only)
python3 - <<'EOF'
import json
for run in ("m2b-run-001", "m2b-run-002"):
    with open(f"artifacts/{run}/summary.json") as fh:
        s = json.load(fh)
    assert s["execution_mode"] == "live-mininet", run
    print(run, "seed", s["seed"], "policy", s["policy_id"])
EOF
```

## <a name="checkout"></a>Checkout of the integration commit

```sh
git fetch origin
git checkout <M2C integration SHA reported by the manager>
```

## Output files

`artifacts/figures/` receives five figures, each in PDF, SVG, and
high-resolution PNG (≥300 dpi):

| File | Content |
| --- | --- |
| `topology.*` | Annotated diamond topology (capacities, delays, bottleneck highlighted) |
| `goodput-comparison.*` | Per-phase aggregate goodput vs offered rate (Mbit/s) |
| `loss-comparison.*` | Per-phase aggregate packet loss (%) |
| `rtt-comparison.*` | Mean and P95 probe RTT (ms) per phase |
| `bottleneck-utilization.*` | Bottleneck link utilization ratio per phase |

Every figure annotates: routing method (`policy_id`), phases
(uncongested/congested), trial count, seed, and either *"measured"* or
*"Illustrative rendering from synthetic test data"*.

## Reproducibility

- Figures depend only on the summary JSON files and the topology file —
  never on the live network runtime.
- Regeneration is deterministic: identical inputs and package versions
  produce identical figures. Record `matplotlib`/`networkx` versions
  (pip freeze output) with your artifacts.
- Preserve the original `artifacts/m2b-run-*/` directories untouched;
  figures are written to a separate output directory.

## Known limitations

- **N = 2 trials**: M2B produced exactly two trials per configuration.
  Figures show per-trial values, never error bars implying significance.
  No statistical inference is drawn.
- **HTB warnings**: `tc` HTB may emit kernel warnings during link
  shaping (recorded in the Ubuntu live-validation logs). Figure data
  reflect link counters as sampled; HTB rate enforcement is approximate
  at 10 Mbit/s scale.
- Synthetic fixtures (used by `tests/test_visualization.py`) use
  `execution_mode: "offline-dry-run"` and are auto-labeled synthetic.

## M3.3 comparative figures

The figures above render one policy's trial summaries. The **M3.3
comparative figures** render *both* routing policies (conventional M2B
trials vs reactive M3.2 trials) from four whole run directories, with
`scripts/generate_comparative_figures.py`. Use the same `.venv` and
`requirements-visualization.txt` setup as above; the input run directories
are never modified. Inputs, exact commands, the output file list, and a
reading guide for the seven figures are documented in
[docs/m3.3-comparative-figures.md](m3.3-comparative-figures.md).
