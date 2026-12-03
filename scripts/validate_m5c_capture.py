#!/usr/bin/env python3
"""Validate a synthetic instrumentation fixture against its capture plan."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mapleleaf.measurement_evidence import validate_capture  # noqa: E402
from mapleleaf.workload import read_workload  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--queue-id", action="append", required=True,
                        help="planned queue ID, repeat for each queue")
    parser.add_argument("--transition-id", action="append", default=[],
                        help="expected transition ID, repeat for each switch in the decision ledger")
    args = parser.parse_args(argv)
    try:
        report = validate_capture(
            json.loads(args.capture.read_text(encoding="utf-8")),
            workload=read_workload(args.workload),
            required_queue_ids=args.queue_id,
            expected_transition_ids=args.transition_id,
        )
        output = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
