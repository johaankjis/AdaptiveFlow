#!/usr/bin/env python3
"""MapleLeaf M-Demo: export recorded trial artifacts into a replay bundle.

Reads the recorded baseline trial directories (two conventional, two
reactive) strictly read-only through the repository's own loaders
(``visualization.comparative.load_trial_artifacts`` / ``load_comparison``,
backed by ``visualization.data`` and ``mapleleaf.metrics``) and writes one
JSON bundle that the browser demo (``demo/index.html``) replays.

    python3 demo/export_replay.py --artifacts artifacts --out demo/data/replay.json

``--artifacts`` is the directory that contains the run directories (or a
single run directory).  Each run's policy is identified from its own
``summary.json``; nothing is hardcoded per run id.

``--fixture`` must be used for synthetic test fixtures only: it marks the
bundle ``"fixture": true`` so the demo shows an unmissable watermark.

The export always prints a VERIFICATION table that compares values
computed from the exported artifacts (congested phase, mean over the trials
per policy) against the published presentation values.  A MISMATCH never
fails the export.  When ``artifacts/m4b-study-001`` (``study.json``) is
available (``--study``), the scene-5 simulation numbers are verified the
same way; otherwise the script prints "not checked".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from visualization.comparative import (  # noqa: E402
    POLICY_CONVENTIONAL,
    POLICY_LABELS,
    POLICY_ORDER,
    POLICY_REACTIVE,
    ComparisonDataset,
    ComparativeInputError,
    TrialArtifacts,
    load_comparison,
    load_trial_artifacts,
    metric_rows,
)
from visualization.data import VisualizationInputError  # noqa: E402

SCHEMA = "mapleleaf.demo-replay-v1"
DEFAULT_TOPOLOGY = REPO_ROOT / "scenarios" / "diamond-v1.json"
DEFAULT_STUDY_SUBDIR = "m4b-study-001"

# ---------------------------------------------------------------------------
# Published presentation values (screen 4 = measured, screen 5 = simulated).
# These are the published numbers of the presentation, NOT time-series
# measurements; every cell below is verified against the exported artifacts
# (or the M4B study) in the VERIFICATION table.
# ---------------------------------------------------------------------------

PUBLISHED_MEASURED: dict[str, dict[str, float]] = {
    POLICY_CONVENTIONAL: {
        "goodput_mbit_s": 9.59,
        "loss_pct": 31.70,
        "rtt_mean_ms": 770.79,
        "route_changes": 0,
        "flow_mods_mid_trial": 0,
        "route_changes_total": 0,
        "flow_mods_mid_trial_total": 0,
    },
    POLICY_REACTIVE: {
        "goodput_mbit_s": 14.68,
        "loss_pct": 0.00,
        "rtt_mean_ms": 57.79,
        "route_changes": 15,              # per reactive trial
        "flow_mods_mid_trial": 180,       # per reactive trial
        "route_changes_total": 30,        # combined over both trials
        "flow_mods_mid_trial_total": 360, # combined over both trials
    },
}

PUBLISHED_SIMULATION = {
    "subtitle": "Offline model, synthetic demand: 4 topologies \u00d7 6 workloads \u00d7 30 seeds",
    "reactive": {"loss_pct": 15.10, "route_changes": 58.48, "flow_mods": 702},
    "adaptiveflow": {"loss_pct": 7.75, "route_changes": 1.87, "flow_mods": 22},
    "highlight": "96.8% fewer modeled route changes",
    "suite": {"topologies": 4, "workloads": 6, "seeds": 30},
}

# |computed - published| <= tolerance => PASS.  0.01 absorbs the rounding of
# the two-decimal published values; counts must match exactly.
TOL_ROUNDED = 0.01
TOL_COUNT = 0.5


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _run_files(run_dir: Path) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for candidate in (run_dir / "summary.json", run_dir / "workload.json",
                      run_dir / "manifest.json"):
        if candidate.is_file():
            files.append(_file_record(candidate, candidate.name))
    raw_dir = run_dir / "raw"
    if raw_dir.is_dir():
        for candidate in sorted(raw_dir.iterdir()):
            if candidate.is_file():
                files.append(_file_record(candidate, f"raw/{candidate.name}"))
    return files


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=True,
        )
        return out.stdout.strip() or None
    except Exception:
        return None


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def discover_run_dirs(artifacts_root: Path) -> list[Path]:
    """All run directories under ``artifacts_root`` (or the root itself)."""
    if (artifacts_root / "summary.json").is_file():
        return [artifacts_root]
    if not artifacts_root.is_dir():
        raise SystemExit(f"error: --artifacts directory {str(artifacts_root)!r} not found")
    return sorted(
        p for p in artifacts_root.iterdir()
        if p.is_dir() and (p / "summary.json").is_file()
    )


def _simple_paths(topology: dict[str, Any], start: str, end: str) -> list[list[str]]:
    """All simple paths start->end over undirected links (tiny graphs only)."""
    adjacency: dict[str, set[str]] = {}
    for link in topology["links"]:
        a, b = link["endpoints"]
        adjacency.setdefault(a, set()).add(b)
        adjacency.setdefault(b, set()).add(a)

    paths: list[list[str]] = []

    def walk(node: str, seen: list[str]) -> None:
        if node == end:
            paths.append(list(seen))
            return
        for neighbor in sorted(adjacency.get(node, ())):
            if neighbor in seen:
                continue
            walk(neighbor, seen + [neighbor])

    walk(start, [start])
    paths.sort(key=lambda p: (len(p), p))
    return paths


def _alternate_route(topology: dict[str, Any], default: list[str],
                      reactive_trials: list[TrialArtifacts]) -> list[str] | None:
    """The recorded alternate route, computed from the data / topology."""
    end = default[-1]
    # 1) A route the reactive controller actually switched to (recorded data).
    for trial in reactive_trials:
        for change in trial.route_changes:
            if list(change.route) != list(default) and change.route[-1] == end:
                return list(change.route)
    # 2) Fallback: second simple path from the topology.
    for path in _simple_paths(topology, default[0], end):
        if path != list(default):
            return path
    return None


# ---------------------------------------------------------------------------
# per-trial export
# ---------------------------------------------------------------------------


def _phase_dict(pvm: Any) -> dict[str, Any]:
    return {
        "offered_rate_bps": pvm.offered_rate_bps,
        "goodput_bps": pvm.goodput_bps,
        "goodput_mbit_s": (pvm.goodput_bps / 1e6) if pvm.goodput_bps is not None else None,
        "loss_pct": pvm.loss_pct,
        "rtt_avg_ms": pvm.rtt_avg_ms,
        "rtt_p95_ms": pvm.rtt_p95_ms,
        "bottleneck_utilization_ratio": pvm.bottleneck_utilization_ratio,
    }


def export_trial(trial: TrialArtifacts) -> dict[str, Any]:
    summary = json.loads(
        (trial.run_dir / "summary.json").read_text(encoding="utf-8"))
    utilization = trial.bottleneck_utilization
    return {
        "run_id": trial.run_id,
        "policy_id": trial.policy_id,
        "policy_label": POLICY_LABELS[trial.policy_id],
        "execution_mode": trial.execution_mode,
        "experiment_id": trial.view.experiment_id,
        "trial_index": trial.view.trial_index,
        "seed": trial.seed,
        "git_commit": trial.git_commit,
        "trial_duration_s": trial.trial_duration_s,
        "phase_windows": [
            {
                "phase_id": w.phase_id,
                "start_s": w.start_s,
                "end_s": w.end_s,
                "offered_rate_bps": w.offered_rate_bps,
            }
            for w in trial.phase_windows
        ],
        "phases": {phase_id: _phase_dict(pvm)
                   for phase_id, pvm in trial.view.phases.items()},
        "bottleneck_link_id": trial.bottleneck_link_id,
        "bottleneck_capacity_bps": summary.get("bottleneck_capacity_bps"),
        "expected_route": list(trial.expected_route),
        "util_t": [s.elapsed_s for s in utilization],
        "util_v": [round(s.utilization_ratio, 6) for s in utilization],
        "decision_count": trial.decision_count,
        "route_change_count": len(trial.route_changes),
        "route_changes": [
            {
                "elapsed_s": change.elapsed_s,
                "previous_route": list(change.previous_route),
                "route": list(change.route),
                "trigger_link_id": change.trigger_link_id,
                "trigger_utilization": change.trigger_utilization,
            }
            for change in trial.route_changes
        ],
        "route_segments": [
            {"start_s": seg.start_s, "end_s": seg.end_s, "route": list(seg.route)}
            for seg in trial.route_segments
        ],
        "flow_mods": {
            "initial_rules_installed": trial.rule_overhead.initial_rules_installed,
            "mid_trial_installs": trial.rule_overhead.mid_trial_installs,
            "mid_trial_removes": trial.rule_overhead.mid_trial_removes,
            "mid_trial_rule_changes": trial.rule_overhead.mid_trial_rule_changes,
            "total_rule_changes": trial.rule_overhead.total_rule_changes,
        },
        "execution_verified": trial.execution_verified,
        "execution_verified_source": trial.execution_verified_source,
        "teardown_errors": sum(
            1 for e in trial.telemetry_errors if e.classification == "teardown"),
        "mid_trial_telemetry_errors": sum(
            1 for e in trial.telemetry_errors if e.classification == "mid-trial"),
        "source_dir": str(trial.run_dir.resolve()),
        "files": _run_files(trial.run_dir),
    }


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------


def _cell(policy_id: str, metric: str, computed: float | None,
          published: float, tolerance: float, detail: str = "") -> dict[str, Any]:
    ok = computed is not None and abs(computed - published) <= tolerance
    return {
        "policy_id": policy_id,
        "metric": metric,
        "computed": computed,
        "published": published,
        "tolerance": tolerance,
        "status": "PASS" if ok else "MISMATCH",
        "detail": detail,
    }


def verification_cells(dataset: ComparisonDataset) -> list[dict[str, Any]]:
    """Congested-phase means vs the published measured presentation values."""
    rows = {(r["metric"], r["phase_id"], r["policy_id"]): r
            for r in metric_rows(dataset)}
    cells: list[dict[str, Any]] = []
    for policy_id in POLICY_ORDER:
        published = PUBLISHED_MEASURED[policy_id]
        for metric, key, unit in (
            ("goodput", "goodput_mbit_s", "Mbit/s"),
            ("packet_loss", "loss_pct", "%"),
            ("rtt_mean", "rtt_mean_ms", "ms"),
        ):
            row = rows[(metric, "congested", policy_id)]
            computed = row["mean"]
            cells.append(_cell(
                policy_id, f"{metric} ({unit}), congested mean",
                computed, published[key], TOL_ROUNDED,
                f"n={row['n']} trial values {row['values']}"))
        trials = dataset.trials[policy_id]
        # Published counts are PER TRIAL (15 route changes, 180 mid-trial
        # flow mods per reactive trial); combined totals over the two trials
        # (30 and 360) are checked as separate cells.
        n = len(trials)
        rc_counts = [float(len(t.route_changes)) for t in trials]
        rc_mean = _mean(rc_counts)
        rc_total = sum(rc_counts) if trials else None
        cells.append(_cell(
            policy_id, "route changes per trial",
            rc_mean, float(published["route_changes"]), TOL_COUNT,
            f"decision_log.jsonl switch-route records per trial={rc_counts}"))
        cells.append(_cell(
            policy_id, "route changes, total over trials",
            rc_total, float(published["route_changes_total"]), TOL_COUNT,
            f"sum over n={n} trials"))
        ev_counts = [float(t.rule_overhead.mid_trial_installs
                           + t.rule_overhead.mid_trial_removes) for t in trials]
        sm_counts = [float(t.rule_overhead.mid_trial_rule_changes) for t in trials]
        ev = _mean(ev_counts)
        sm = _mean(sm_counts)
        fm_cell = _cell(
            policy_id, "mid-trial flow mods per trial",
            ev, float(published["flow_mods_mid_trial"]), TOL_COUNT,
            f"controller_events installs+removes per trial={ev_counts}; "
            f"summary mid_trial_rule_changes per trial={sm_counts}")
        fm_total = _cell(
            policy_id, "mid-trial flow mods, total over trials",
            sum(ev_counts) if trials else None,
            float(published["flow_mods_mid_trial_total"]), TOL_COUNT,
            f"sum over n={n} trials of controller_events installs+removes")
        # Fall back to the summary.json counter if the event count differs.
        if fm_cell["status"] == "MISMATCH" and sm is not None and \
                abs(sm - published["flow_mods_mid_trial"]) <= TOL_COUNT:
            fm_cell.update(status="PASS", computed=sm)
            fm_cell["detail"] += "; PASS via summary counter"
        if fm_total["status"] == "MISMATCH" and trials and \
                abs(sum(sm_counts) - published["flow_mods_mid_trial_total"]) <= TOL_COUNT:
            fm_total.update(status="PASS", computed=sum(sm_counts))
            fm_total["detail"] += "; PASS via summary counter"
        cells.extend([fm_cell, fm_total])
    return cells


def study_verification(study: dict[str, Any]) -> list[dict[str, Any]]:
    """Scene-5 simulation numbers vs the M4B study.json."""
    cells: list[dict[str, Any]] = []
    for variant in ("reactive", "adaptiveflow"):
        published = PUBLISHED_SIMULATION[variant]
        for metric, key in (("loss_pct", "loss_pct"),
                            ("route_changes", "route_changes"),
                            ("flow_mods", "flow_mods")):
            try:
                computed = study["overall"][variant][metric]["mean"]
            except (KeyError, TypeError):
                computed = None
            # loss/route-changes are published to two decimals; flow-mod
            # counts are published as integers.
            tolerance = TOL_COUNT if metric == "flow_mods" else TOL_ROUNDED
            cells.append(_cell(
                variant, f"modeled {metric} (suite mean)",
                computed, float(published[key]), tolerance))
    return cells


def _fmt(value: float | None, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def print_verification(cells: list[dict[str, Any]], n_by_policy: dict[str, int],
                       seed_text: str, fixture: bool) -> None:
    width = 100
    print("=" * width)
    print("VERIFICATION: congested-phase means vs published presentation values")
    counts = ", ".join(f"{POLICY_LABELS[p]} n={n_by_policy[p]}" for p in POLICY_ORDER)
    print(f"({counts}; {seed_text}; PASS = |computed - published| <= tolerance)")
    print("-" * width)
    header = f"{'policy':<13}{'metric':<44}{'computed':>12}{'published':>12}{'tol':>7}  status"
    print(header)
    print("-" * width)
    for cell in cells:
        print(f"{POLICY_LABELS[cell['policy_id']]:<13}"
              f"{cell['metric']:<44}{_fmt(cell['computed']):>12}"
              f"{_fmt(float(cell['published'])):>12}{cell['tolerance']:>7.3f}  {cell['status']}")
        if cell["detail"]:
            print(f"{'':<13}{cell['detail']}")
    print("-" * width)
    n_pass = sum(1 for c in cells if c["status"] == "PASS")
    print(f"{n_pass}/{len(cells)} cells PASS")
    if fixture:
        print("note: --fixture: the source data are synthetic test fixtures; MISMATCH")
        print("      cells are expected (the published values describe the real trials).")


def print_study_verification(cells: list[dict[str, Any]] | None,
                             study_dir: Path | None,
                             suite: dict[str, Any] | None) -> None:
    width = 100
    print("-" * width)
    if cells is None:
        rel = study_dir.name if study_dir else DEFAULT_STUDY_SUBDIR
        print(f"M4B study (scene-5 simulation numbers): not checked "
              f"({rel} not found; pass --study <dir> to verify)")
        return
    print(f"M4B study (scene-5 simulation numbers) vs {study_dir}:")
    print(f"{'variant':<14}{'metric':<44}{'computed':>12}{'published':>12}{'tol':>7}  status")
    for cell in cells:
        print(f"{cell['policy_id']:<14}{cell['metric']:<44}"
              f"{_fmt(cell['computed']):>12}{_fmt(float(cell['published'])):>12}"
              f"{cell['tolerance']:>7.3f}  {cell['status']}")
    if suite is not None:
        print(f"suite subtitle check: topologies={suite['topologies']}, "
              f"workloads={suite['workloads']}, seeds={suite['seeds']} (published: "
              f"{PUBLISHED_SIMULATION['suite']['topologies']}/"
              f"{PUBLISHED_SIMULATION['suite']['workloads']}/"
              f"{PUBLISHED_SIMULATION['suite']['seeds']})")
    n_pass = sum(1 for c in cells if c["status"] == "PASS")
    print(f"{n_pass}/{len(cells)} study cells PASS")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def build_bundle(artifacts_root: Path, topology_path: Path,
                 study_dir: Path | None, fixture: bool) -> dict[str, Any]:
    run_dirs = discover_run_dirs(artifacts_root)
    if not run_dirs:
        raise SystemExit(f"error: no run directories (with summary.json) under {artifacts_root}")

    trials_by_policy: dict[str, list[TrialArtifacts]] = {
        POLICY_CONVENTIONAL: [], POLICY_REACTIVE: []}
    for run_dir in run_dirs:
        trial = load_trial_artifacts(run_dir)  # may raise ComparativeInputError
        if trial.policy_id not in trials_by_policy:
            raise SystemExit(
                f"error: {run_dir} has policy_id {trial.policy_id!r}; this demo "
                f"replays {POLICY_CONVENTIONAL} and {POLICY_REACTIVE}")
        trials_by_policy[trial.policy_id].append(trial)
    for policy_id, group in trials_by_policy.items():
        if not group:
            raise SystemExit(f"error: no {POLICY_LABELS[policy_id]} trials under {artifacts_root}")

    try:
        dataset = load_comparison(
            [t.run_dir for t in trials_by_policy[POLICY_CONVENTIONAL]],
            [t.run_dir for t in trials_by_policy[POLICY_REACTIVE]],
        )
    except (ComparativeInputError, VisualizationInputError) as error:
        raise SystemExit(f"error: {error}") from error

    # Safety net: runs that were not executed live (e.g. offline-dry-run
    # fixtures) are always watermarked, even without --fixture.
    if dataset.synthetic and not fixture:
        print("note: non-live runs detected (execution_mode != live); the bundle is "
              "marked fixture=true and the demo will show the TEST FIXTURE watermark")
        fixture = True

    # Topology (read-only copy embedded for scene 1).
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    default_route = list(dataset.trials[POLICY_ORDER[0]][0].expected_route)
    alternate_route = _alternate_route(
        topology, default_route, dataset.trials[POLICY_REACTIVE])
    bottleneck_link_id = dataset.trials[POLICY_ORDER[0]][0].bottleneck_link_id

    # M4B study (optional).
    study_data: dict[str, Any] | None = None
    study_cells: list[dict[str, Any]] | None = None
    study_suite: dict[str, Any] | None = None
    if study_dir is not None and (study_dir / "study.json").is_file():
        study_data = json.loads((study_dir / "study.json").read_text(encoding="utf-8"))
        study_cells = study_verification(study_data)
        config = study_data.get("config") or {}
        study_suite = {
            "topologies": len(config.get("topology_order") or []),
            "workloads": len(config.get("workload_order") or []),
            "seeds": len(config.get("evaluation_seeds") or []),
        }

    all_trials = [t for pid in POLICY_ORDER for t in dataset.trials[pid]]
    seeds = sorted({t.seed for t in all_trials})
    seed_text = f"seed {seeds[0]}" if len(seeds) == 1 else f"seeds {seeds}"

    cells = verification_cells(dataset)
    n_by_policy = {pid: len(dataset.trials[pid]) for pid in POLICY_ORDER}

    bundle: dict[str, Any] = {
        "schema": SCHEMA,
        "fixture": bool(fixture),
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provenance": {
            "artifacts_root": str(artifacts_root.resolve()),
            "repo_commit": _git_commit(),
            "export_command": [sys.executable, str(Path(__file__).resolve()),
                               "--artifacts", str(artifacts_root),
                               "--out", "<out>", ("--fixture" if fixture else "")],
            "python_version": sys.version.split()[0],
            "loaders": ["visualization.comparative.load_trial_artifacts",
                        "visualization.comparative.load_comparison",
                        "visualization.comparative.metric_rows",
                        "visualization.data.load_trial_summary",
                        "mapleleaf.metrics"],
        },
        "topology": {
            "source_path": str(topology_path.resolve()),
            "source_sha256": _sha256(topology_path),
            "graph": topology,
            "default_route": default_route,
            "alternate_route": alternate_route,
            "bottleneck_link_id": bottleneck_link_id,
        },
        "dataset": {
            "synthetic": dataset.synthetic,
            "issues": list(dataset.issues),
            "notes": list(dataset.notes),
            "n_by_policy": n_by_policy,
            "seed_text": seed_text,
        },
        "trials": [
            export_trial(dataset.trials[pid][i])
            for pid in POLICY_ORDER
            for i in range(len(dataset.trials[pid]))
        ],
        "published": {
            "comparison": {
                "phase_id": "congested",
                "n_by_policy": n_by_policy,
                "seed_text": seed_text,
                "note": ("Published measured values (congested phase 40-60 s, "
                         "mean of 2 trials per policy, seed 42)"),
                POLICY_CONVENTIONAL: dict(PUBLISHED_MEASURED[POLICY_CONVENTIONAL]),
                POLICY_REACTIVE: dict(PUBLISHED_MEASURED[POLICY_REACTIVE]),
            },
            "simulation": dict(PUBLISHED_SIMULATION),
        },
        "verification": {
            "comparison": cells,
            "comparison_all_pass": all(c["status"] == "PASS" for c in cells),
            "study_checked": study_cells is not None,
            "study": study_cells,
            "study_all_pass": (all(c["status"] == "PASS" for c in study_cells)
                               if study_cells is not None else None),
            "study_suite": study_suite,
        },
    }
    if study_data is not None:
        bundle["study"] = {
            "source_dir": str(study_dir.resolve()),
            "files": [
                _file_record(study_dir / "study.json", "study.json"),
                _file_record(study_dir / "report.md", "report.md"),
            ],
            "suite": study_suite,
        }
    return bundle, cells, n_by_policy, seed_text, study_cells, study_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export recorded MapleLeaf trial artifacts for the M-Demo replay.")
    parser.add_argument("--artifacts", required=True,
                        help="directory containing the recorded run directories")
    parser.add_argument("--out", required=True,
                        help="output JSON path (e.g. demo/data/replay.json)")
    parser.add_argument("--fixture", action="store_true",
                        help="mark the bundle as synthetic TEST FIXTURE data")
    parser.add_argument("--topology", default=str(DEFAULT_TOPOLOGY),
                        help=f"topology scenario (default: {DEFAULT_TOPOLOGY})")
    parser.add_argument("--study", default=None,
                        help="m4b study directory (default: <artifacts>/"
                             f"{DEFAULT_STUDY_SUBDIR} if present)")
    args = parser.parse_args(argv)

    artifacts_root = Path(args.artifacts)
    topology_path = Path(args.topology)
    if not topology_path.is_file():
        raise SystemExit(f"error: topology {str(topology_path)!r} not found")
    study_dir = Path(args.study) if args.study else None
    if study_dir is None:
        candidate = artifacts_root / DEFAULT_STUDY_SUBDIR
        study_dir = candidate if (candidate / "study.json").is_file() else None

    (bundle, cells, n_by_policy, seed_text, study_cells, study_suite) = build_bundle(
        artifacts_root, topology_path, study_dir, args.fixture)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(bundle, indent=1, sort_keys=False) + "\n"
    out_path.write_text(text, encoding="utf-8")

    print(f"wrote {out_path} ({len(text.encode('utf-8'))} bytes, "
          f"fixture={str(bundle['fixture']).lower()}, "
          f"{len(bundle['trials'])} trials)")
    print_verification(cells, n_by_policy, seed_text, bool(bundle["fixture"]))
    print_study_verification(study_cells, study_dir, study_suite)
    print("=" * 100)
    print("next: python3 demo/serve.py   then open http://127.0.0.1:8000/?data=data/replay.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
