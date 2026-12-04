#!/usr/bin/env python3
"""M6A.1 block entry point: one (seed, topology) block of all four arms.

Runs :func:`adaptiveflow.block_runner.run_block`: the four registered arms in
the frozen ``adaptiveflow.m4c.arm_order(seed)`` order, each through the
runner call of ``scripts/run_m6a_trial.py``; clean teardown and identity
checks after every trial (hard stop otherwise), capture readiness through
the M6A.1 collector, the 30 s cooldown after every trial, environment
snapshots around the block, and the block log ``block_log.json`` with every
exclusion (protocol amendment 1, sections 1.1, 4 and 6).

Purpose gating (contract decision 4), refused with exit 2 before anything is
created:

* ``--purpose non-pilot-validation``: seeds outside 3001-3040 only;
  ``--mode offline`` or ``--mode live``;
* ``--purpose pilot`` / ``--purpose formal``: protocol seeds 3001-3040 only,
  ``--mode live`` and ``--authorized-by NAME`` required.  M6A.1 runs
  neither.

``--mode offline`` uses the offline mock backend (synthetic, never measured;
the cooldown is virtual and only recorded).  ``--mode live`` needs root on
the approved Ubuntu emulation host and is never started by M6A.1 itself.

Exit status: 0 the block is eligible; 1 the block is excluded (an
unverified trial or a blocked/incomplete capture); 3 hard stop (startup or
execution failure, unclean teardown, identity mismatch, evidence-label
defect); 2 refusal or usage error (nothing created).  The block log is
printed to stdout.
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
    PURPOSES,
    TOPOLOGIES,
    BlockRefusal,
    block_exit_code,
    run_block,
)

PROG = "run_m6a_block"
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_m6a_block.py",
        description="Run one (seed, topology) block of the four registered arms.")
    parser.add_argument("--seed", required=True, type=int, help="block seed")
    parser.add_argument("--topology", required=True, choices=sorted(TOPOLOGIES),
                        help="protocol topology ID")
    parser.add_argument("--mode", required=True, choices=("offline", "live"),
                        help="offline (mock backend) or live (Mininet, root)")
    parser.add_argument("--purpose", required=True, choices=list(PURPOSES),
                        help="declared purpose (gates the allowed seeds and mode)")
    parser.add_argument("--authorized-by", default=None, metavar="NAME",
                        help="approver of a pilot or formal block (required for those)")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="new directory for the block (must not exist)")
    parser.add_argument("--git-commit", default=None,
                        help="override the probed git commit (40 or 64 hex digits)")
    return parser


def _is_root() -> bool:
    return not hasattr(os, "geteuid") or os.geteuid() == 0


def main(
    argv: "list[str] | None" = None,
    *,
    trial_runner: "Callable[..., Any] | None" = None,
    environment: Any = None,
    sleeper: "Callable[[float], Any] | None" = None,
    is_root: Callable[[], bool] = _is_root,
) -> int:
    """Run one block.  Test hooks: ``trial_runner``, ``environment``,
    ``sleeper`` (see :func:`adaptiveflow.block_runner.run_block`) and
    ``is_root``."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_:          # argparse usage errors exit 2
        return EXIT_USAGE if exit_.code else 0
    if args.mode == "live" and not is_root():
        print(f"{PROG}: error: --mode live needs root on the approved Ubuntu "
              "emulation host; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    try:
        log = run_block(
            seed=args.seed, topology=args.topology, output_dir=args.output_dir,
            mode=args.mode, purpose=args.purpose, authorized_by=args.authorized_by,
            git_commit=args.git_commit, trial_runner=trial_runner,
            environment=environment, sleeper=sleeper)
    except BlockRefusal as refusal:
        print(f"{PROG}: error: {refusal}; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(log, indent=2, sort_keys=True))
    code = block_exit_code(log)
    if code:
        detail = (log["hard_stop"] or {}).get("reason") or "; ".join(
            sorted({e["reason"] for e in log["exclusions"]}))
        print(f"{PROG}: block {log['status'].upper()}: {detail}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
