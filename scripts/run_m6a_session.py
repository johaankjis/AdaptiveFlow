#!/usr/bin/env python3
"""M6A.1 session entry point: a list of seeds, both topologies each, block by block.

Runs :func:`adaptiveflow.session_runner.run_session`: for every seed both
protocol topologies in the frozen order (odd seeds ``diamond-v1`` first,
even seeds ``diamond-balanced-v1`` first), each as a four-arm block through
:func:`adaptiveflow.block_runner.run_block`, with the 30 s cooldown between
every two consecutive trials (across blocks too).  For ``pilot`` and
``formal`` sessions excluded blocks are replaced FIFO from the reserve
seeds 3021-3040 exactly as
:func:`adaptiveflow.amendment_analysis.plan_block_replacements` schedules
them; the session stops on reserve depletion or any hard stop.

Purpose gating (contract decision 4), refused with exit 2 before anything is
created:

* ``--purpose non-pilot-validation``: seeds outside 3001-3040 only (no
  reserve: exclusions stay unreplaced); ``--mode offline`` or ``--mode live``;
* ``--purpose pilot`` (seeds 3001 3002 3003) / ``--purpose formal``
  (contiguous primary seeds ending at 3000 + N, N in 10-20; a session after
  the pilot passes ``--prior-session`` with the pilot's session log):
  ``--mode live`` and ``--authorized-by NAME`` required.  M6A.1 runs
  neither.

Exit status: 0 complete (every block eligible or replaced); 1 complete with
unreplaced exclusions (validation sessions); 3 hard stop; 4 reserve
depleted; 2 refusal or usage error (nothing created).  The session log is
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

from adaptiveflow.block_runner import PURPOSES  # noqa: E402
from adaptiveflow.session_runner import (  # noqa: E402
    SessionRefusal,
    run_session,
    session_exit_code,
)

PROG = "run_m6a_session"
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_m6a_session.py",
        description="Run (seed, topology) blocks of the four registered arms for a list of seeds.")
    parser.add_argument("--seeds", required=True, type=int, nargs="+", metavar="SEED",
                        help="seeds, in run order")
    parser.add_argument("--mode", required=True, choices=("offline", "live"),
                        help="offline (mock backend) or live (Mininet, root)")
    parser.add_argument("--purpose", required=True, choices=list(PURPOSES),
                        help="declared purpose (gates the allowed seeds and mode)")
    parser.add_argument("--authorized-by", default=None, metavar="NAME",
                        help="approver of a pilot or formal session (required for those)")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="new directory for the session (must not exist)")
    parser.add_argument("--prior-session", type=Path, default=None, metavar="SESSION_LOG",
                        help="session_log.json of the earlier protocol session(s) this "
                             "formal session continues")
    parser.add_argument("--git-commit", default=None,
                        help="override the probed git commit (40 or 64 hex digits)")
    return parser


def _is_root() -> bool:
    return not hasattr(os, "geteuid") or os.geteuid() == 0


def prior_blocks_from(path: Path) -> list[dict[str, Any]]:
    """The executed blocks of an earlier session log, in execution order."""
    log = json.loads(Path(path).read_text(encoding="utf-8"))
    if log.get("schema") != "mapleleaf.m6a1-session-log-v1":
        raise SessionRefusal(f"{path} is not an M6A.1 session log")
    prior = list(log.get("prior_blocks", []))
    prior += [{"seed": b["seed"], "topology": b["topology"],
               "eligible": b["status"] == "eligible"} for b in log.get("blocks", [])]
    return prior


def main(
    argv: "list[str] | None" = None,
    *,
    block_executor: "Callable[..., Any] | None" = None,
    sleeper: "Callable[[float], Any] | None" = None,
    clock: "Callable[[], float] | None" = None,
    block_kwargs: "dict[str, Any] | None" = None,
    is_root: Callable[[], bool] = _is_root,
) -> int:
    """Run one session.  Test hooks: ``block_executor``, ``sleeper``,
    ``clock``, ``block_kwargs`` (see
    :func:`adaptiveflow.session_runner.run_session`) and ``is_root``."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_:          # argparse usage errors exit 2
        return EXIT_USAGE if exit_.code else 0
    if args.mode == "live" and not is_root():
        print(f"{PROG}: error: --mode live needs root on the approved Ubuntu "
              "emulation host; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    kwargs: dict[str, Any] = {}
    if block_executor is not None:
        kwargs["block_executor"] = block_executor
    try:
        prior = prior_blocks_from(args.prior_session) if args.prior_session else []
    except SessionRefusal as refusal:
        print(f"{PROG}: error: {refusal}; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"{PROG}: error: cannot read the prior session log: {error}; "
              "nothing was created", file=sys.stderr)
        return EXIT_USAGE
    try:
        log = run_session(
            seeds=args.seeds, output_dir=args.output_dir, mode=args.mode,
            purpose=args.purpose, authorized_by=args.authorized_by,
            git_commit=args.git_commit, prior_blocks=prior, sleeper=sleeper,
            clock=clock, block_kwargs=block_kwargs, **kwargs)
    except SessionRefusal as refusal:
        print(f"{PROG}: error: {refusal}; nothing was created", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(log, indent=2, sort_keys=True))
    code = session_exit_code(log)
    if code:
        print(f"{PROG}: session {log['status'].upper()}: "
              f"{log['stop_reason'] or 'unreplaced exclusions'}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
