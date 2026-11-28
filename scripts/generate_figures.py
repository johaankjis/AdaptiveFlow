#!/usr/bin/env python3
"""Generate the MapleLeaf baseline and M3 comparison figures.

Reads one or more ``mapleleaf.summary-v1`` trial-summary JSON files plus the
scenario topology file, and renders the five M2C figures (topology diagram,
goodput, loss, RTT, bottleneck utilization) into the requested formats.
With ``--decision-log`` and/or ``--compare-baseline``/``--compare-reactive``
it additionally renders the three M3 figures (policy comparison,
route-change timeline, decision flowchart).

Example::

    python3 scripts/generate_figures.py \
        --summary artifacts/m2b-run-001/summary.json \
        --summary artifacts/m2b-run-002/summary.json \
        --topology scenarios/diamond-v1.json \
        --output-dir artifacts/figures \
        --formats pdf,svg,png \
        --decision-log artifacts/m3-run-001/decisions.jsonl \
        --compare-baseline artifacts/m2b-run-001/summary.json \
        --compare-reactive artifacts/m3-run-001/summary.json

Exit status is 0 on success and 2 on invalid input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow ``python3 scripts/generate_figures.py`` from a fresh checkout.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from visualization import (  # noqa: E402
    VisualizationInputError,
    generate_all_figures,
    generate_m3_figures,
    load_trial_summary,
    read_decision_log,
)

DEFAULT_TOPOLOGY = str(_REPO_ROOT / "scenarios" / "diamond-v1.json")
DEFAULT_OUTPUT_DIR = "artifacts/figures"
DEFAULT_FORMATS = "pdf,svg,png"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate M2C baseline figures from trial summaries."
    )
    parser.add_argument(
        "--summary",
        action="append",
        default=[],
        metavar="PATH",
        help="path to a mapleleaf.summary-v1 trial summary (repeatable)",
    )
    parser.add_argument(
        "--topology",
        default=DEFAULT_TOPOLOGY,
        metavar="PATH",
        help=f"path to the topology JSON (default: {DEFAULT_TOPOLOGY})",
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        metavar="DIR",
        help=f"directory for the rendered figures (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--formats",
        default=DEFAULT_FORMATS,
        metavar="FMTS",
        help=f"comma-separated output formats (default: {DEFAULT_FORMATS})",
    )
    parser.add_argument(
        "--decision-log",
        default=None,
        metavar="PATH",
        help="path to a mapleleaf.decision-log-v1 JSONL decision log",
    )
    parser.add_argument(
        "--compare-baseline",
        action="append",
        default=[],
        metavar="PATH",
        help="conventional-policy trial summary for the comparison figure (repeatable)",
    )
    parser.add_argument(
        "--compare-reactive",
        action="append",
        default=[],
        metavar="PATH",
        help="reactive-policy trial summary for the comparison figure (repeatable)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.summary:
        print(
            "error: at least one --summary PATH is required", file=sys.stderr
        )
        return 2
    formats = [f.strip() for f in args.formats.split(",") if f.strip()]
    if not formats:
        print("error: --formats must name at least one format", file=sys.stderr)
        return 2

    try:
        summaries = [load_trial_summary(path) for path in args.summary]
        with open(args.topology, "r", encoding="utf-8") as handle:
            topology = json.load(handle)
    except (VisualizationInputError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    try:
        written = generate_all_figures(summaries, topology, args.output_dir, formats)
    except VisualizationInputError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for path in written:
        print(path)

    if args.decision_log or args.compare_baseline or args.compare_reactive:
        try:
            baseline_summaries = [
                load_trial_summary(path) for path in args.compare_baseline
            ]
            reactive_summaries = [
                load_trial_summary(path) for path in args.compare_reactive
            ]
            decision_records = (
                read_decision_log(args.decision_log) if args.decision_log else None
            )
            m3_written = generate_m3_figures(
                baseline_summaries,
                reactive_summaries,
                decision_records,
                args.output_dir,
                formats,
            )
        except VisualizationInputError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        written.extend(m3_written)
        for path in m3_written:
            print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
