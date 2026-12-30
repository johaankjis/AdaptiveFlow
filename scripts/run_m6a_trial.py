#!/usr/bin/env python3
"""M6A.1 trial entry point: one trial of any registered arm through the real runner.

Both modes build the SAME :func:`mapleleaf.runner.run_experiment` call
(:func:`build_trial_call`); only the backend, the execution mode and the
clock differ:

* ``--mode offline`` runs :class:`mapleleaf.runner.OfflineMockBackend` on a
  virtual clock (no real waiting).  The mock runs the real engine of the arm
  (the reactive engine, or the AdaptiveFlow engine loaded from
  :data:`adaptiveflow.live_binding.ENGINE_SPEC`) through the shared
  :mod:`mapleleaf.policy_loop`.  The output is ``offline-dry-run`` with
  synthetic telemetry; nothing is measured.
* ``--mode live`` runs :class:`mapleleaf.mininet_adapter.MininetBackend`
  (Mininet, Open vSwitch, the OS-Ken controller) and needs root on the
  approved Ubuntu emulation host.  It is not executed in M6A.1; its command
  construction is tested with an injected backend.

The AdaptiveFlow arms are passed to the runner as ``routing_policy=<arm>``
with ``policy_engine=ENGINE_SPEC``; the baselines use the runner's built-in
policies.  The JSON report is printed to stdout.

Purpose gating (contract decision 4, the SAME guard as the block runner,
:func:`adaptiveflow.block_runner.check_purpose`), refused with exit 2 before
anything is created:

* ``--purpose non-pilot-validation`` (the default): seeds outside 3001-3040
  only, ``--mode offline`` or ``--mode live``;
* ``--purpose pilot`` / ``--purpose formal``: protocol seeds 3001-3040 only,
  ``--mode live`` and ``--authorized-by NAME`` required.  M6A.1 runs
  neither.

The purpose (and the approver) is stamped into the trial's manifest notes
and into the JSON report.

Exit status: 0 the trial ran and ``execution_verified`` is true; 1 the trial
failed or is unverified (any documents written are kept); 2 usage error,
refused purpose or seed, existing output directory, or live mode without
root (nothing created).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from adaptiveflow.block_runner import (  # noqa: E402
    PURPOSE_NON_PILOT,
    PURPOSES,
    BlockRefusal,
    check_purpose,
    purpose_note,
)
from adaptiveflow.live_binding import ENGINE_SPEC  # noqa: E402
from adaptiveflow.live_engine import ARMS as ADAPTIVE_ARMS  # noqa: E402
from mapleleaf.emulation_contracts import (  # noqa: E402
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.runner import OfflineMockBackend, run_experiment  # noqa: E402

PROG = "run_m6a_trial"
ARMS = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, *ADAPTIVE_ARMS)
MODES = ("offline", "live")
EXECUTION_MODES = {"offline": "offline-dry-run", "live": "live-mininet"}
DEFAULT_TOPOLOGY = _ROOT / "scenarios" / "diamond-v1.json"
EXPERIMENT_ID = "m6a1-trial"
EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
#: Start of the offline virtual monotonic clock (seconds).
VIRTUAL_CLOCK_START_S = 1000.0
#: The offline virtual WALL clock at the virtual monotonic start (unix epoch
#: seconds, 2027-01-15T08:00:00Z).  Synthetic: an offline run's wall
#: timestamps are virtual, so its outputs are reproducible byte for byte.
VIRTUAL_WALL_START_S = 1_800_000_000.0


class VirtualClock:
    """Monotonic clock advanced only by its sleeper (offline mode).

    :meth:`wall` is the paired virtual wall clock (a fixed offset from the
    monotonic reading, like a real host's clocks over one trial); the runner
    and the offline mock read it, so the clock anchor, probe stamps, events
    and poll records share one wall/monotonic offset.
    """

    def __init__(self, start_s: float = VIRTUAL_CLOCK_START_S,
                 wall_start_s: float = VIRTUAL_WALL_START_S) -> None:
        self.now = float(start_s)
        self._wall_offset = float(wall_start_s) - float(start_s)

    def __call__(self) -> float:
        return self.now

    def wall(self) -> float:
        return self.now + self._wall_offset

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


def policy_engine_for(arm: str) -> "str | None":
    """The engine spec of an arm: AdaptiveFlow arms load the binding."""
    return ENGINE_SPEC if arm in ADAPTIVE_ARMS else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_m6a_trial.py",
        description="Run one trial of a registered arm through mapleleaf.runner.")
    parser.add_argument("--arm", required=True, choices=list(ARMS),
                        help="registered arm policy ID")
    parser.add_argument("--seed", required=True, type=int, help="workload seed")
    parser.add_argument("--topology", type=Path, default=DEFAULT_TOPOLOGY,
                        help="topology JSON (default: scenarios/diamond-v1.json)")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="new directory for the trial (must not exist)")
    parser.add_argument("--mode", required=True, choices=MODES,
                        help="offline (mock backend, virtual clock) or live (Mininet, root)")
    parser.add_argument("--git-commit", default=None,
                        help="override the probed git commit (40 or 64 hex digits)")
    parser.add_argument("--purpose", choices=list(PURPOSES), default=PURPOSE_NON_PILOT,
                        help="declared purpose (gates the allowed seeds and mode; "
                             "default non-pilot-validation)")
    parser.add_argument("--authorized-by", default=None, metavar="NAME",
                        help="approver of a pilot or formal trial (required for those)")
    return parser


def run_id_for(args: argparse.Namespace) -> str:
    return f"{args.arm}-{Path(args.topology).stem}-seed{args.seed}"


def build_trial_call(
    args: argparse.Namespace,
    *,
    backend: Any,
    clock: "Callable[[], float] | None" = None,
    sleeper: "Callable[[float], None] | None" = None,
) -> dict[str, Any]:
    """The keyword arguments of :func:`mapleleaf.runner.run_experiment`.

    Identical for both modes except the backend, the execution mode and the
    clock/sleeper (``None`` in live mode: the runner's real clock).
    """
    return {
        "topology_path": str(args.topology),
        "seed": args.seed,
        "experiment_id": EXPERIMENT_ID,
        "run_id": run_id_for(args),
        "trial_index": 1,
        "output_dir": str(args.output_dir),
        "backend": backend,
        "execution_mode": EXECUTION_MODES[args.mode],
        "routing_policy": args.arm,
        "policy_engine": policy_engine_for(args.arm),
        "git_commit": args.git_commit,
        "clock": clock,
        "sleeper": sleeper,
        "manifest_notes": purpose_note(args.purpose, args.authorized_by),
    }


def _is_root() -> bool:
    return not hasattr(os, "geteuid") or os.geteuid() == 0


def _live_backend() -> Any:
    from mapleleaf.mininet_adapter import MininetBackend

    return MininetBackend()


def _report(args, call, result=None, error=None) -> dict[str, Any]:
    execution = None if result is None else result["policy_execution"]
    verified = bool(execution and execution["execution_verified"])
    return {
        "kind": "m6a1-trial",
        "purpose": args.purpose,
        "authorized_by": args.authorized_by,
        "arm": args.arm,
        "seed": args.seed,
        "mode": args.mode,
        "topology": str(args.topology),
        "execution_mode": call["execution_mode"],
        "evidence_kind": "synthetic" if args.mode == "offline" else "live-unvalidated",
        "measured": False,
        "policy_engine": call["policy_engine"],
        "output_dir": str(args.output_dir),
        "execution_verified": verified,
        "policy_execution": execution,
        "policy_verification": None if result is None else result["policy_verification"],
        "teardown": None if result is None else result["teardown"],
        "capture_errors": None if result is None else result.get("capture_errors", []),
        "error": error,
    }


def main(
    argv: "list[str] | None" = None,
    *,
    backend_factory: "Callable[[str, Any], Any] | None" = None,
    is_root: Callable[[], bool] = _is_root,
) -> int:
    """Run one trial.

    Test hooks: ``backend_factory(mode, clock)`` replaces the backend (the
    clock is the offline virtual clock, ``None`` in live mode) and
    ``is_root`` the privilege check.
    """
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_:          # argparse usage errors exit 2
        return EXIT_USAGE if exit_.code else EXIT_OK
    try:
        check_purpose(seed=args.seed, mode=args.mode, purpose=args.purpose,
                      authorized_by=args.authorized_by)
    except BlockRefusal as refusal:
        print(f"{PROG}: error: {refusal}; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    if args.output_dir.exists():
        print(f"{PROG}: error: output directory {args.output_dir} already exists; "
              "nothing was written", file=sys.stderr)
        return EXIT_USAGE
    if not Path(args.topology).is_file():
        print(f"{PROG}: error: topology {args.topology} does not exist", file=sys.stderr)
        return EXIT_USAGE
    if args.mode == "live":
        if not is_root():
            print(f"{PROG}: error: --mode live needs root on the approved Ubuntu "
                  "emulation host; nothing was created", file=sys.stderr)
            return EXIT_USAGE
        backend = backend_factory("live", None) if backend_factory else _live_backend()
        call = build_trial_call(args, backend=backend)
    else:
        clock = VirtualClock()
        backend = (backend_factory("offline", clock) if backend_factory
                   else OfflineMockBackend(monotonic_clock=clock, wall_clock=clock.wall))
        call = build_trial_call(args, backend=backend, clock=clock, sleeper=clock.sleep)
    try:
        result = run_experiment(**call)
    except Exception as error:  # noqa: BLE001 - a failed trial never verifies
        report = _report(args, call, error=f"{type(error).__name__}: {error}")
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
        print(f"{PROG}: error: trial failed: {report['error']}", file=sys.stderr)
        return EXIT_FAILED
    report = _report(args, call, result)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    if not report["execution_verified"]:
        reasons = (result["policy_verification"] or {}).get("reasons", [])
        print(f"{PROG}: error: trial UNVERIFIED: {'; '.join(reasons) or 'see summary'}",
              file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
