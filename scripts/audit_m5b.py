#!/usr/bin/env python3
"""Report evidence checks for existing Mininet run directories."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mapleleaf.measurement_audit import audit_trial  # noqa: E402
from mapleleaf.topology import load_topology  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dirs", nargs="+", type=Path, metavar="RUN_DIR")
    parser.add_argument("--topology", type=Path, default=_ROOT / "scenarios" / "diamond-v1.json")
    args = parser.parse_args(argv)
    try:
        topology = load_topology(args.topology)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    trials = [audit_trial(run_dir, topology) for run_dir in args.run_dirs]
    ready = all(report["ready"] for report in trials)
    print(json.dumps({"kind": "measurement-readiness-audit", "ready": ready, "trials": trials},
                     indent=2, sort_keys=True, allow_nan=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
