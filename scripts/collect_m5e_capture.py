#!/usr/bin/env python3
"""Collect one live run's raw capture files into an instrumentation capture document.

Reads the run directory READ-ONLY (never writes into it), assembles a
capture document from the raw capture files, validates it, and writes a
fresh output directory with the capture document (``capture.json``) and
a readiness report (``readiness.json``).  Exit status 0 means ready, 2
means blocked or invalid input.  Nothing is imputed or inferred from the
evidence; a blocked result lists explicit reasons.

The assembled document's schema depends on the run's capture plan: a
legacy plan (no ``layout_version``) produces a
``mapleleaf.instrumentation-capture-v2`` document, and an M6A.1-layout
plan (``layout_version`` ``m6a1``) produces the additive
``mapleleaf.instrumentation-capture-v3`` document, which carries the
``m6a1_diagnostics`` block on top of v2 (first-switch phase, controller
poll summary with post-end teardown notes, per-phase probe coverage and
lost replies, duplicate-reply accounting, receiver flow metrics,
trial-end-censored transition ids, reverse-path asymmetry and the
optional controller CPU summary).

Provenance is decided by the synthetic fixture marker, not by the label
argument: a run directory carrying ``capture/FIXTURE`` is a synthetic
live-format fixture, so its capture is labelled ``synthetic`` and the
marker is exposed in the readiness report (``fixture_marker``) and in
the capture document itself; ``measured`` is reserved for unmarked
captures of a live-mininet source run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mapleleaf import metrics  # noqa: E402
from mapleleaf.measurement_collection import collect_capture  # noqa: E402

_CAPTURE_FILE_NAME = "capture.json"
_READINESS_FILE_NAME = "readiness.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir",
        type=Path,
        required=True,
        help="run directory to read (read-only; nothing is written into it)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="fresh output directory (must not exist) for capture.json and readiness.json",
    )
    parser.add_argument(
        "--source-execution-mode",
        choices=metrics.EXECUTION_MODES,
        required=True,
        help="execution mode of the source run; only 'live-mininet' may carry "
             "the measured capture kind of an UNMARKED run (a run directory "
             "marked with capture/FIXTURE collects as synthetic regardless)",
    )
    args = parser.parse_args(argv)

    try:
        run_dir = args.run_dir.resolve()
        output = args.output.resolve()
        if not run_dir.is_dir():
            raise ValueError(f"run directory {args.run_dir} does not exist")
        if output.exists():
            raise ValueError(f"output path {args.output} already exists; refusing to write")
        if output == run_dir or run_dir in output.parents:
            raise ValueError(
                f"output path {args.output} lies inside the run directory; "
                "the run directory is read-only"
            )
        report = collect_capture(
            run_dir, source_execution_mode=args.source_execution_mode
        )
        readiness = dict(report)
        readiness["capture"] = None
        readiness["capture_document"] = (
            _CAPTURE_FILE_NAME if report["ready"] else None
        )
        output.mkdir(parents=True)
        (output / _READINESS_FILE_NAME).write_text(
            json.dumps(readiness, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        if report["ready"]:
            (output / _CAPTURE_FILE_NAME).write_text(
                json.dumps(report["capture"], indent=2, sort_keys=True, allow_nan=False)
                + "\n",
                encoding="utf-8",
            )
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(json.dumps(readiness, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
