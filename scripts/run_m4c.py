#!/usr/bin/env python3
"""M4C: model refinement, validation and the frozen experimental protocol.

Offline only: no controller, no Mininet, no root.

    python3 scripts/run_m4c.py --output-dir artifacts/m4c-001 --jobs 4

With recorded trials (read strictly read-only), labelled by data set::

    .venv/bin/python3 scripts/run_m4c.py \\
        --calibration artifacts/m2b-run-001 --calibration artifacts/m2b-run-002 \\
        --evaluation artifacts/m3.2-run-006 --evaluation artifacts/m3.2-run-007 \\
        --output-dir artifacts/m4c-001 --jobs 4

Writes ``validation.json``, ``confirmation.json``, ``report.md``,
``figures/`` (with ``captions.md``) and, with recorded trials,
``recorded_validation.json`` and ``recorded_validation.md``.  It also
regenerates the pre-registered predictions and exits 1 if they differ from
the frozen ``protocol/m4c/predictions.json``, even for roundoff-only
differences. Exit 2 on invalid input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from adaptiveflow.m4c import (  # noqa: E402
    CONFIRMATION_SEEDS, PredictionAgreement, compare_predictions,
    pre_registered_predictions, run_confirmation)
from adaptiveflow.m4c_report import overshoot_trace, render_m4c_report  # noqa: E402
from adaptiveflow.recorded_validation import (  # noqa: E402
    render_recorded_validation, validate_recorded_trial)
from adaptiveflow.validation import (  # noqa: E402
    outage_bound, queue_timeseries, validate_against_reported)
from mapleleaf.topology import load_topology  # noqa: E402

FROZEN_PREDICTIONS = _REPO_ROOT / "protocol" / "m4c" / "predictions.json"
DEFAULT_TOPOLOGY = str(_REPO_ROOT / "scenarios" / "diamond-v1.json")


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--seeds", type=int, default=len(CONFIRMATION_SEEDS))
    parser.add_argument("--calibration", action="append", default=[], metavar="RUN_DIR")
    parser.add_argument("--evaluation", action="append", default=[], metavar="RUN_DIR")
    parser.add_argument("--topology", default=DEFAULT_TOPOLOGY)
    parser.add_argument("--no-figures", action="store_true")
    parser.add_argument("--allow-offline-fixtures", action="store_true",
                        help="accept offline-dry-run inputs and label them as fixtures")
    args = parser.parse_args(argv)

    output_dir = Path(args.output_dir).resolve()
    labelled = ([(Path(p).resolve(), "calibration") for p in args.calibration]
                + [(Path(p).resolve(), "evaluation") for p in args.evaluation])
    if len({p for p, _ in labelled}) != len(labelled):
        print("error: a run directory may appear in only one data set, once", file=sys.stderr)
        return 2
    for run_dir, _label in labelled:
        if output_dir == run_dir or run_dir in output_dir.parents:
            print(f"error: --output-dir must not be inside the run directory {run_dir}",
                  file=sys.stderr)
            return 2
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        print(f"error: refusing to write into non-empty directory {output_dir}", file=sys.stderr)
        return 2
    if not 1 <= args.seeds <= len(CONFIRMATION_SEEDS) or args.jobs < 1:
        print(f"error: --seeds must be 1..{len(CONFIRMATION_SEEDS)}, --jobs >= 1",
              file=sys.stderr)
        return 2

    recorded = []
    if labelled:
        try:
            topology = load_topology(args.topology)
            recorded = [validate_recorded_trial(p, label, topology,
                                                allow_offline_fixtures=args.allow_offline_fixtures)
                        for p, label in labelled]
            if len({trial["run_id"] for trial in recorded}) != len(recorded):
                raise ValueError("duplicate run ID across trial artifacts")
        except (OSError, ValueError, KeyError) as error:
            print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
            return 2

    validation = validate_against_reported()
    bounds = {res: outage_bound(recorded_loss_pct=0.0, resolution_pct=res)
              for res in (0.005, 0.5)}
    fluid_curve = outage_bound(recorded_loss_pct=0.0, resolution_pct=0.005, model="fluid")["curve"]
    confirmation = run_confirmation(seeds=CONFIRMATION_SEEDS[: args.seeds], jobs=args.jobs)
    predictions = pre_registered_predictions()
    frozen = json.loads(FROZEN_PREDICTIONS.read_text(encoding="utf-8"))
    prediction_agreement = compare_predictions(frozen, predictions)
    predictions_match = prediction_agreement == PredictionAgreement.EXACT

    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"validation_against_reported": validation,
               "outage_bound": {str(k): v for k, v in bounds.items()},
               "fluid_outage_curve": fluid_curve}
    (output_dir / "validation.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "confirmation.json").write_text(
        json.dumps(confirmation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(
        render_m4c_report(validation, bounds, confirmation, prediction_agreement), encoding="utf-8")
    if recorded:
        (output_dir / "recorded_validation.json").write_text(
            json.dumps({"kind": "recorded-versus-models", "trials": recorded}, indent=2,
                       sort_keys=True) + "\n", encoding="utf-8")
        (output_dir / "recorded_validation.md").write_text(
            render_recorded_validation(recorded), encoding="utf-8")

    figure_note = "skipped (--no-figures)"
    if not args.no_figures:
        try:
            from adaptiveflow.m4c_figures import generate_m4c_figures
            trace, change_s = overshoot_trace()
            written = generate_m4c_figures(
                validation=validation, bounds=bounds[0.005], fluid_curve=fluid_curve,
                mechanism={k: queue_timeseries(k) for k in ("conventional", "reactive")},
                confirmation=confirmation, overshoot_trace=trace, overshoot_change_s=change_s,
                output_dir=output_dir / "figures")
            figure_note = f"{len(written)} files"
        except ImportError as error:
            figure_note = f"skipped: matplotlib unavailable ({error})"
    print(json.dumps({"output_dir": str(output_dir), "recorded_trials": len(recorded),
                      "r1_adopted": confirmation["r1_decision"]["adopt_r1"],
                      "predictions_match_frozen": predictions_match,
                      "prediction_agreement": prediction_agreement.value, "figures": figure_note}))
    return 0 if predictions_match else 1


if __name__ == "__main__":
    raise SystemExit(main())
