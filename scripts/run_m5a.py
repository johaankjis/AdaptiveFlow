#!/usr/bin/env python3
"""Replay both registered AdaptiveFlow arms offline on historical demand."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from adaptiveflow.integration import (  # noqa: E402
    EVIDENCE_KIND, EXECUTION_MODE, POLICY_IDS, evaluate_artifact,
)
from mapleleaf.topology import load_topology  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dirs", nargs="+", type=Path, metavar="RUN_DIR")
    parser.add_argument("--topology", type=Path, default=_REPO_ROOT / "scenarios" / "diamond-v1.json")
    args = parser.parse_args(argv)

    try:
        topology = load_topology(args.topology)
        evaluations = []
        for run_dir in args.run_dirs:
            for policy_id in POLICY_IDS:
                try:
                    evaluations.append(evaluate_artifact(policy_id, topology, run_dir))
                except ValueError as error:
                    raise ValueError(f"{run_dir} ({policy_id}): {error}") from error
        document = {
            "execution_mode": EXECUTION_MODE,
            "evidence_kind": EVIDENCE_KIND,
            "evaluations": evaluations,
        }
        output = json.dumps(document, indent=2, sort_keys=True, allow_nan=False)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
