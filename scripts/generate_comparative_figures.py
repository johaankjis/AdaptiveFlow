#!/usr/bin/env python3
"""Generate the M3.3 comparative research figures.

Reads one or more conventional-policy and reactive-policy trial run directories
and renders the seven comparative figures (PDF, SVG, PNG) into the requested
output directory, together with ``captions.md`` and ``comparison_data.json``.

Example::

    python3 scripts/generate_comparative_figures.py \
        --conventional artifacts/m2b-run-001 \
        --conventional artifacts/m2b-run-002 \
        --reactive artifacts/m3.2-run-006 \
        --reactive artifacts/m3.2-run-007 \
        --output-dir artifacts/figures-m3.3 \
        --formats pdf,svg,png

Exit status is 0 on success and 2 on invalid input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow ``python3 scripts/generate_comparative_figures.py`` from a fresh checkout.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from visualization import VisualizationInputError  # noqa: E402
from visualization import comparative  # noqa: E402

DEFAULT_FORMATS = "pdf,svg,png"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate M3.3 comparative research figures."
    )
    parser.add_argument(
        "--conventional",
        action="append",
        default=[],
        metavar="DIR",
        help="path to a conventional-policy run directory (repeatable)",
    )
    parser.add_argument(
        "--reactive",
        action="append",
        default=[],
        metavar="DIR",
        help="path to a reactive-policy run directory (repeatable)",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        metavar="DIR",
        help="directory for the rendered figures and sidecar files",
    )
    parser.add_argument(
        "--formats",
        default=DEFAULT_FORMATS,
        metavar="FMTS",
        help=f"comma-separated output formats (default: {DEFAULT_FORMATS})",
    )
    parser.add_argument(
        "--allow-issues",
        action="store_true",
        default=False,
        help="render even when the dataset has data-quality issues",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    formats = [f.strip() for f in args.formats.split(",") if f.strip()]
    if not formats:
        print("error: --formats must name at least one format", file=sys.stderr)
        return 2

    try:
        dataset = comparative.load_comparison(args.conventional, args.reactive)
    except VisualizationInputError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    try:
        written = comparative.generate_comparative_figures(
            dataset, args.output_dir, formats, allow_issues=args.allow_issues
        )
    except VisualizationInputError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    except ImportError as error:
        print(
            f"error: figure rendering needs matplotlib ({error}); install it with "
            "'pip install -r requirements-visualization.txt'",
            file=sys.stderr,
        )
        return 2

    payload = {
        "output_dir": str(args.output_dir),
        "files": written,
        "synthetic": dataset.synthetic,
        "issues": list(dataset.issues),
        "notes": list(dataset.notes),
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
