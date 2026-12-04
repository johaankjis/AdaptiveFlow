#!/usr/bin/env python3
"""One entry point for a trial of any of the four registered arms (M5E).

``--mode offline-mock`` runs the shared deterministic mock path
(:func:`adaptiveflow.mock_experiment.run_mock_experiment`) for the arm and,
when ``--output-dir`` is given, checks the written run with
:func:`~adaptiveflow.mock_experiment.verify_mock_run`.  The result is printed
as JSON.  Everything it produces is SIMULATED; no backend is started.

``--mode live`` is refused with exit status 2: the AdaptiveFlow arms are not
wired into the controller yet (M6A), and the baseline arms run live only
through ``python3 -m mapleleaf.runner``.  This script never starts Mininet,
a controller or a host process.

Exit status: 0 verified run, 1 the simulated execution failed (its documents
are still printed and, with ``--output-dir``, written), 2 refused or invalid
input (unknown arm or mode, live mode, bad topology, existing output path).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from adaptiveflow.live_engine import ARMS as ADAPTIVE_ARMS  # noqa: E402
from adaptiveflow.mock_experiment import (  # noqa: E402
    ARMS,
    DEFAULT_TOPOLOGY,
    MockExperimentError,
    run_mock_experiment,
    verify_mock_run,
)

MODES = ("offline-mock", "live")
EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2
#: Baseline arm policy ID -> ``mapleleaf.runner --policy`` value.
_RUNNER_POLICY_FLAG = {"conventional-shortest-path": "conventional",
                       "reactive-congestion-v1": "reactive"}


def live_refusal(arm: str) -> str:
    """The explicit reason ``--mode live`` is refused for ``arm``."""
    if arm in ADAPTIVE_ARMS:
        return (f"--mode live is not available for {arm!r}: the AdaptiveFlow arms are not "
                "wired into the controller (planned for M6A); use --mode offline-mock")
    return (f"--mode live is not run by this script for baseline arm {arm!r}: run live "
            f"baseline trials with 'python3 -m mapleleaf.runner --mode live "
            f"--policy {_RUNNER_POLICY_FLAG[arm]}'")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_m5e_trial.py",
        description="Run one trial of a registered arm (offline mock only).")
    parser.add_argument("--arm", required=True, choices=list(ARMS),
                        help="registered arm policy ID")
    parser.add_argument("--seed", required=True, type=int, help="workload seed")
    parser.add_argument("--topology", type=Path, default=DEFAULT_TOPOLOGY,
                        help="topology JSON (default: scenarios/diamond-v1.json)")
    parser.add_argument("--output-dir", type=Path, default=None,
                        help="new directory for the run documents (must not exist)")
    parser.add_argument("--mode", required=True, choices=MODES,
                        help="offline-mock (simulated) or live (refused, see above)")
    return parser


def _report(arm: str, args: argparse.Namespace, result: dict, verification) -> dict:
    return {
        "kind": "m5e-trial",
        "mode": args.mode,
        "arm": arm,
        "seed": args.seed,
        "evidence_kind": result["configuration"]["evidence_kind"],
        "measured": False,
        "execution": result["execution"],
        "summary": result["summary"],
        "manifest": result["manifest"],
        "output_dir": result["output_dir"],
        "verification": verification,
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)   # unknown arm or mode: argparse exits 2
    if args.mode == "live":
        print(f"run_m5e_trial: error: {live_refusal(args.arm)}", file=sys.stderr)
        return EXIT_REFUSED
    status = EXIT_OK
    try:
        result = run_mock_experiment(args.arm, seed=args.seed, topology_path=args.topology,
                                     output_dir=args.output_dir)
    except MockExperimentError as error:
        result, status = error.result, EXIT_FAILED
    except (OSError, ValueError) as error:
        print(f"run_m5e_trial: error: {error}", file=sys.stderr)
        return EXIT_REFUSED
    verification = verify_mock_run(args.output_dir) if args.output_dir is not None else None
    expected = "verified" if status == EXIT_OK else "failed"
    if verification is not None and verification["status"] != expected:
        status = EXIT_FAILED
    print(json.dumps(_report(args.arm, args, result, verification), indent=2, sort_keys=True,
                     allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
