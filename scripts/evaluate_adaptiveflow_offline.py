#!/usr/bin/env python3
"""Offline evaluation of the AdaptiveFlow design (M4A).

Runs the offline fluid model only: no controller, no Mininet, no root.

Synthetic scenarios always run.  Recorded trials are replayed when their
run directories are given; they are read strictly read-only::

    python3 scripts/evaluate_adaptiveflow_offline.py \\
        --recorded artifacts/m2b-run-001 --recorded artifacts/m2b-run-002 \\
        --recorded artifacts/m3.2-run-006 --recorded artifacts/m3.2-run-007 \\
        --output-dir artifacts/m4a-offline-eval-001

Writes ``results.json`` and ``report.md`` into ``--output-dir`` (which must
be new or empty, and outside every input run directory).  Exit status: 0 on
success, 2 on invalid input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from adaptiveflow.evaluate import evaluate_recorded, evaluate_synthetic, render_report  # noqa: E402
from adaptiveflow.network import FluidNetwork  # noqa: E402
from adaptiveflow.recorded import load_recorded_trace  # noqa: E402
from mapleleaf.topology import load_topology  # noqa: E402

DEFAULT_TOPOLOGY = str(_REPO_ROOT / "scenarios" / "diamond-v1.json")


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recorded", action="append", default=[], metavar="RUN_DIR",
                        help="recorded trial run directory (repeatable, read-only)")
    parser.add_argument("--topology", default=DEFAULT_TOPOLOGY,
                        help="topology of the recorded trials")
    parser.add_argument("--seeds", type=int, default=20,
                        help="number of seeds for the stochastic scenario (default 20)")
    parser.add_argument("--output-dir", required=True)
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
    if args.seeds < 1:
        print("error: --seeds must be at least 1", file=sys.stderr)
        return 2

    recorded = None
    if run_dirs:
        try:
            topology = load_topology(args.topology)
            network = FluidNetwork(topology)
            traces = [load_recorded_trace(run_dir, network) for run_dir in run_dirs]
        except (OSError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        recorded = evaluate_recorded(traces, network, topology)

    synthetic = evaluate_synthetic(tuple(range(args.seeds)))
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "results.json").write_text(
        json.dumps({"schema": "mapleleaf.adaptiveflow-offline-eval-v1",
                    "synthetic": synthetic, "recorded": recorded},
                   indent=2, sort_keys=True, default=list) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(render_report(synthetic, recorded) + "\n",
                                          encoding="utf-8")
    print(json.dumps({"output_dir": str(output_dir),
                      "synthetic_scenarios": len(synthetic["scenarios"]),
                      "recorded_trials": len(recorded["trials"]) if recorded else 0}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
