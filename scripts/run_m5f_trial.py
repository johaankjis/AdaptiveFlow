#!/usr/bin/env python3
"""M5F trial entry point for the four registered arms (offline only).

``--mode offline-mock`` runs one SIMULATED trial through
:func:`adaptiveflow.mock_experiment.run_mock_experiment`:

* the two AdaptiveFlow arms (``adaptiveflow-r1``,
  ``adaptiveflow-r1-no-forecast``) use the ``forwarding-engine`` execution
  path: :class:`adaptiveflow.live_engine.AdaptiveFlowExecutionEngine` decides
  from deterministic interface-counter telemetry and changes routes through
  a recording fake of ``mapleleaf.reactive_execution.ForwardingInterface``,
  with the route plan from ``mapleleaf.mininet_adapter.build_route_plan``;
* the two baselines use the unchanged ``policy`` path, so their documents
  are byte-identical to the M5E trial for the same inputs.

With ``--output-dir`` the written run is checked by
:func:`~adaptiveflow.mock_experiment.verify_mock_run`.  The report is printed
as JSON.

``--mode live`` is refused with exit status 2 as soon as the arguments are
parsed: before the topology is read, before any output directory, engine or
backend exists, and without importing a backend.  The AdaptiveFlow arms are
not connected to the controller; that connection, live telemetry and
capture production, and Ubuntu verification are operator work outside this
script.  This script never starts Mininet, Open vSwitch, a controller or a
host process.

Exit status: 0 verified run, 1 the simulated execution failed or its written
run did not verify as expected (documents are still printed and, with
``--output-dir``, written), 2 refused or invalid input (unknown arm or mode,
live mode, bad topology, existing output path).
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
    EXECUTION_PATH_FORWARDING,
    EXECUTION_PATH_POLICY,
    MockExperimentError,
    run_mock_experiment,
    verify_mock_run,
)

PROG = "run_m5f_trial"
MODES = ("offline-mock", "live")
EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2
#: Baseline arm policy ID -> ``mapleleaf.runner --policy`` value.
_RUNNER_POLICY_FLAG = {"conventional-shortest-path": "conventional",
                       "reactive-congestion-v1": "reactive"}


def execution_path(arm: str) -> str:
    """The offline execution path this script uses for ``arm``."""
    return EXECUTION_PATH_FORWARDING if arm in ADAPTIVE_ARMS else EXECUTION_PATH_POLICY


def live_refusal(arm: str) -> str:
    """The explicit reason ``--mode live`` is refused for ``arm``."""
    if arm in ADAPTIVE_ARMS:
        return (f"--mode live is refused for {arm!r}: M5F verifies the AdaptiveFlow engine "
                "offline only; it is not connected to the controller, and the controller "
                "connection, live telemetry, capture production and Ubuntu verification are "
                "operator work; nothing was created; use --mode offline-mock")
    return (f"--mode live is refused for baseline arm {arm!r}: this script runs offline "
            f"only; nothing was created; live baseline trials use 'python3 -m "
            f"mapleleaf.runner --mode live --policy {_RUNNER_POLICY_FLAG[arm]}' on the "
            "operator's Ubuntu host")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_m5f_trial.py",
        description="Run one simulated trial of a registered arm (offline mock only).")
    parser.add_argument("--arm", required=True, choices=list(ARMS),
                        help="registered arm policy ID")
    parser.add_argument("--seed", required=True, type=int, help="workload seed")
    parser.add_argument("--topology", type=Path, default=DEFAULT_TOPOLOGY,
                        help="topology JSON (default: scenarios/diamond-v1.json)")
    parser.add_argument("--output-dir", type=Path, default=None,
                        help="new directory for the run documents (must not exist)")
    parser.add_argument("--mode", required=True, choices=MODES,
                        help="offline-mock (simulated) or live (refused)")
    return parser


def _report(args: argparse.Namespace, path: str, result: dict, verification) -> dict:
    return {
        "kind": "m5f-trial",
        "mode": args.mode,
        "arm": args.arm,
        "seed": args.seed,
        "execution_path": path,
        "evidence_kind": result["configuration"]["evidence_kind"],
        "measured": False,
        "plan_provenance": result["configuration"].get("plan_provenance"),
        "execution": result["execution"],
        "summary": result["summary"],
        "manifest": result["manifest"],
        "output_dir": result["output_dir"],
        "verification": verification,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)   # unknown arm or mode: argparse exits 2
    if args.mode == "live":                  # refused before anything is read or created
        print(f"{PROG}: error: {live_refusal(args.arm)}", file=sys.stderr)
        return EXIT_REFUSED
    path = execution_path(args.arm)
    status = EXIT_OK
    try:
        result = run_mock_experiment(args.arm, seed=args.seed, topology_path=args.topology,
                                     output_dir=args.output_dir, execution_path=path)
    except MockExperimentError as error:
        result, status = error.result, EXIT_FAILED
    except (OSError, ValueError) as error:
        print(f"{PROG}: error: {error}", file=sys.stderr)
        return EXIT_REFUSED
    verification = verify_mock_run(args.output_dir) if args.output_dir is not None else None
    expected = "verified" if status == EXIT_OK else "failed"
    if verification is not None and verification["status"] != expected:
        status = EXIT_FAILED
    print(json.dumps(_report(args, path, result, verification), indent=2, sort_keys=True,
                     allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
