#!/usr/bin/env python3
"""M4B: offline model validation and ablation study.

Offline only: no controller, no Mininet, no root.  Reproducible: the same
command at the same commit writes byte-identical ``study.json``.

    python3 scripts/run_m4b_study.py --output-dir artifacts/m4b-study-001 --jobs 4

With recorded baseline trials (read strictly read-only) it also writes the
simulated-versus-recorded discrepancy analysis::

    .venv/bin/python3 scripts/run_m4b_study.py \\
        --recorded artifacts/m2b-run-001 --recorded artifacts/m2b-run-002 \\
        --recorded artifacts/m3.2-run-006 --recorded artifacts/m3.2-run-007 \\
        --output-dir artifacts/m4b-study-001 --jobs 4

Outputs in ``--output-dir`` (must be new or empty and outside every run
directory): ``study.json``, ``report.md``, ``figures/`` (unless
``--no-figures`` or matplotlib is missing) and, with ``--recorded``,
``discrepancy.json`` and ``discrepancy.md``.  Exit 0 on success, 2 on
invalid input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from adaptiveflow.discrepancy import analyze_recorded_trial, render_discrepancy_report  # noqa: E402
from adaptiveflow.network import FluidNetwork  # noqa: E402
from adaptiveflow.study import EVALUATION_SEEDS, run_study  # noqa: E402
from adaptiveflow.study_report import render_study_report  # noqa: E402
from mapleleaf.topology import load_topology  # noqa: E402

DEFAULT_TOPOLOGY = str(_REPO_ROOT / "scenarios" / "diamond-v1.json")


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--seeds", type=int, default=len(EVALUATION_SEEDS),
                        help="number of held-out evaluation seeds to use (default: all 30)")
    parser.add_argument("--sweep-seeds", type=int, default=10,
                        help="seeds used for the sensitivity and robustness sweeps (default 10)")
    parser.add_argument("--jobs", type=int, default=1, help="worker processes (default 1)")
    parser.add_argument("--recorded", action="append", default=[], metavar="RUN_DIR",
                        help="recorded baseline trial directory (repeatable, read-only)")
    parser.add_argument("--topology", default=DEFAULT_TOPOLOGY,
                        help="topology of the recorded trials")
    parser.add_argument("--no-figures", action="store_true")
    args = parser.parse_args(argv)

    output_dir = Path(args.output_dir).resolve()
    run_dirs = [Path(p).resolve() for p in args.recorded]
    for run_dir in run_dirs:
        if output_dir == run_dir or run_dir in output_dir.parents:
            print(f"error: --output-dir must not be inside the run directory {run_dir}",
                  file=sys.stderr)
            return 2
    if output_dir.exists() and any(output_dir.iterdir()):
        print(f"error: refusing to write into non-empty directory {output_dir}", file=sys.stderr)
        return 2
    if not 1 <= args.seeds <= len(EVALUATION_SEEDS) or args.sweep_seeds < 1 or args.jobs < 1:
        print(f"error: --seeds must be 1..{len(EVALUATION_SEEDS)}; --sweep-seeds and --jobs >= 1",
              file=sys.stderr)
        return 2

    analyses = []
    if run_dirs:
        try:
            topology = load_topology(args.topology)
            network = FluidNetwork(topology)
            analyses = [analyze_recorded_trial(run_dir, network, topology) for run_dir in run_dirs]
        except (OSError, ValueError, KeyError) as error:
            print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
            return 2

    seeds = EVALUATION_SEEDS[: args.seeds]
    study = run_study(seeds=seeds, sweep_seeds=seeds[: args.sweep_seeds], jobs=args.jobs)

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "study.json").write_text(
        json.dumps(study, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(render_study_report(study), encoding="utf-8")
    if run_dirs:
        (output_dir / "discrepancy.json").write_text(
            json.dumps({"kind": "recorded-versus-simulated", "trials": analyses},
                       indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (output_dir / "discrepancy.md").write_text(
            render_discrepancy_report(analyses) + "\n", encoding="utf-8")

    figures: list[str] = []
    figure_note = "skipped (--no-figures)"
    if not args.no_figures:
        try:
            from adaptiveflow.figures import generate_study_figures
            figures = generate_study_figures(study, output_dir / "figures",
                                             discrepancy=analyses or None)
            figure_note = f"{len(figures)} files"
        except ImportError as error:
            figure_note = (f"skipped: matplotlib unavailable ({error}); install with "
                           "'pip install -r requirements-visualization.txt'")
    print(json.dumps({"output_dir": str(output_dir), "evaluation_seeds": len(seeds),
                      "recorded_trials": len(analyses), "figures": figure_note}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
