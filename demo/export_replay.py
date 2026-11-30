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
from types import SimpleNamespace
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
DEMO_DIR = Path(__file__).resolve().parent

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


def _counts_from_trials(trials: Any) -> dict[str, list[float]]:
    """Per-trial counts from recorded raw run directories."""
    return {
        "route_changes": [float(len(t.route_changes)) for t in trials],
        "decisions": [float(t.decision_count) for t in trials],
        "flow_mods_events": [float(t.rule_overhead.mid_trial_installs
                                   + t.rule_overhead.mid_trial_removes) for t in trials],
        "flow_mods_counter": [float(t.rule_overhead.mid_trial_rule_changes) for t in trials],
    }


def _counts_from_comparison_data(trials_json: list[dict[str, Any]]) -> dict[str, list[float]]:
    """Per-trial counts from comparison_data.json (M3.3 figure layer output)."""
    return {
        "route_changes": [float(t["route_change_count"]) for t in trials_json],
        "decisions": [float(t["decision_count"]) for t in trials_json],
        "flow_mods_events": [float(t["rule_overhead"]["mid_trial_installs"]
                                   + t["rule_overhead"]["mid_trial_removes"])
                             for t in trials_json],
        "flow_mods_counter": [float(t["rule_overhead"]["mid_trial_rule_changes"])
                              for t in trials_json],
    }


def verification_cells(rows_list: list[dict[str, Any]],
                       counts_by_policy: dict[str, dict[str, list[float]]],
                       source_by_policy: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Congested-phase means and per-trial/combined counts vs published values.

    ``rows_list`` uses the metric_rows() format; ``counts_by_policy`` holds the
    per-trial counts of each policy (from raw runs or comparison_data.json).
    """
    rows = {(r["metric"], r["phase_id"], r["policy_id"]): r for r in rows_list}
    source_by_policy = source_by_policy or {}
    cells: list[dict[str, Any]] = []
    for policy_id in POLICY_ORDER:
        published = PUBLISHED_MEASURED[policy_id]
        source = source_by_policy.get(policy_id, "raw run directories")
        for metric, key, unit in (
            ("goodput", "goodput_mbit_s", "Mbit/s"),
            ("packet_loss", "loss_pct", "%"),
            ("rtt_mean", "rtt_mean_ms", "ms"),
        ):
            row = rows[(metric, "congested", policy_id)]
            cells.append(_cell(
                policy_id, f"{metric} ({unit}), congested mean",
                row["mean"], published[key], TOL_ROUNDED,
                f"n={row['n']} trial values {row['values']} [{source}]"))
        # Published counts are PER TRIAL (15 route changes, 180 mid-trial
        # flow mods per reactive trial); combined totals over the two trials
        # (30 and 360) are checked as separate cells.
        counts = counts_by_policy[policy_id]
        rc = counts["route_changes"]
        n = len(rc)
        cells.append(_cell(
            policy_id, "route changes per trial",
            _mean(rc), float(published["route_changes"]), TOL_COUNT,
            f"switch-route records per trial={rc} [{source}]"))
        cells.append(_cell(
            policy_id, "route changes, total over trials",
            sum(rc) if n else None, float(published["route_changes_total"]), TOL_COUNT,
            f"sum over n={n} trials"))
        ev, sm = counts["flow_mods_events"], counts["flow_mods_counter"]
        fm_cell = _cell(
            policy_id, "mid-trial flow mods per trial",
            _mean(ev), float(published["flow_mods_mid_trial"]), TOL_COUNT,
            f"installs+removes per trial={ev}; mid_trial_rule_changes per trial={sm} [{source}]")
        fm_total = _cell(
            policy_id, "mid-trial flow mods, total over trials",
            sum(ev) if n else None,
            float(published["flow_mods_mid_trial_total"]), TOL_COUNT,
            f"sum over n={n} trials of installs+removes")
        # Fall back to the rule-change counter if the event count differs.
        if fm_cell["status"] == "MISMATCH" and sm and \
                abs(_mean(sm) - published["flow_mods_mid_trial"]) <= TOL_COUNT:
            fm_cell.update(status="PASS", computed=_mean(sm))
            fm_cell["detail"] += "; PASS via mid_trial_rule_changes counter"
        if fm_total["status"] == "MISMATCH" and sm and \
                abs(sum(sm) - published["flow_mods_mid_trial_total"]) <= TOL_COUNT:
            fm_total.update(status="PASS", computed=sum(sm))
            fm_total["detail"] += "; PASS via mid_trial_rule_changes counter"
        cells.extend([fm_cell, fm_total])
    return cells


TOL_CONSISTENCY = 1e-6


def consistency_cells(cdata: dict[str, Any], raw_rows: list[dict[str, Any]],
                      react_trials: Any) -> list[dict[str, Any]]:
    """Reactive raw logs vs the reactive entries of comparison_data.json.

    Both come from the same loaders, so they must agree exactly; a mismatch
    means the raw logs are not the ones the measured figures were made from.
    """
    cells: list[dict[str, Any]] = []
    raw = {(r["metric"], r["phase_id"]): r for r in raw_rows
           if r["policy_id"] == POLICY_REACTIVE}
    for row in cdata.get("metrics", []):
        if row.get("policy_id") != POLICY_REACTIVE:
            continue
        mine = raw.get((row["metric"], row["phase_id"]))
        published = row.get("mean")
        if published is None:
            continue
        computed = mine["mean"] if mine else None
        cells.append(_cell(POLICY_REACTIVE, f"{row['metric']} ({row['unit']}), {row['phase_id']} mean",
                           computed, float(published), TOL_CONSISTENCY,
                           "raw logs vs comparison_data.json"))
    by_run = {t["run_id"]: t for t in cdata.get("trials", [])
              if t.get("policy_id") == POLICY_REACTIVE}
    for trial in react_trials:
        ref = by_run.get(trial.run_id)
        if ref is None:
            cells.append(_cell(POLICY_REACTIVE, f"{trial.run_id} present in comparison_data.json",
                               None, 1.0, 0.0, "run id missing from comparison_data.json"))
            continue
        for label, mine, theirs in (
            ("route changes", len(trial.route_changes), ref["route_change_count"]),
            ("decisions", trial.decision_count, ref["decision_count"]),
            ("mid-trial rule changes", trial.rule_overhead.mid_trial_rule_changes,
             ref["rule_overhead"]["mid_trial_rule_changes"]),
        ):
            cells.append(_cell(POLICY_REACTIVE, f"{trial.run_id} {label}",
                               float(mine), float(theirs), TOL_CONSISTENCY,
                               "raw logs vs comparison_data.json"))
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


def print_consistency(cells: list[dict[str, Any]] | None) -> None:
    if cells is None:
        return
    print("-" * 100)
    print("CONSISTENCY: reactive raw logs vs comparison_data.json (must agree exactly)")
    for cell in cells:
        if cell["status"] != "PASS":
            print(f"  MISMATCH  {cell['metric']}: raw={_fmt(cell['computed'])} "
                  f"comparison_data={_fmt(float(cell['published']))}")
    n_pass = sum(1 for c in cells if c["status"] == "PASS")
    print(f"{n_pass}/{len(cells)} consistency cells PASS")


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


CONV_FIGURE_NAME = "cmp-bottleneck-utilization.png"


def _caption_for(captions: Path, figure_stem: str) -> str | None:
    """The paragraph under '## <figure_stem>' in an M3.3 captions.md."""
    if not captions.is_file():
        return None
    lines = captions.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = line[3:].strip() == figure_stem
            continue
        if inside and line.strip():
            out.append(line.strip())
    return " ".join(out) or None


def _figure_is_measured(figure: Path) -> bool:
    captions = figure.parent / "captions.md"
    if not captions.is_file():
        return False
    head = captions.read_text(encoding="utf-8", errors="replace").splitlines()[:5]
    return not any("CAVEAT" in line for line in head)


def _conventional_summary(cdata: dict[str, Any], cdata_path: Path,
                          figure: Path | None) -> dict[str, Any]:
    """Conventional results exactly as recorded in comparison_data.json."""
    trials_json = [t for t in cdata["trials"] if t["policy_id"] == POLICY_CONVENTIONAL]
    phases: dict[str, dict[str, Any]] = {}
    key_by_metric = {
        "goodput": "goodput_mbit_s", "offered_rate": "offered_rate_mbit_s",
        "packet_loss": "loss_pct", "rtt_mean": "rtt_mean_ms",
        "rtt_p95": "rtt_p95_ms", "bottleneck_utilization": "bottleneck_utilization_ratio",
    }
    for row in cdata["metrics"]:
        if row["policy_id"] != POLICY_CONVENTIONAL or row["metric"] not in key_by_metric:
            continue
        phases.setdefault(row["phase_id"], {})[key_by_metric[row["metric"]]] = {
            "mean": row["mean"], "values": row["values"], "run_ids": row["run_ids"],
            "n": row["n"], "unit": row["unit"],
        }
    summary: dict[str, Any] = {
        "source": "comparison_data.json (M3.3 figure layer, computed on the Ubuntu host "
                  "from the recorded conventional run directories)",
        "file": _file_record(cdata_path, "comparison_data.json"),
        "run_ids": [t["run_id"] for t in trials_json],
        "trials": [
            {k: t.get(k) for k in ("run_id", "seed", "execution_mode", "execution_verified",
                                   "route_change_count", "decision_count", "rule_overhead")}
            for t in trials_json
        ],
        "phases": phases,
        "time_series": None,  # not contained in comparison_data.json; never synthesised
        "figure": None,
    }
    if figure is not None and figure.is_file():
        try:
            src = Path(figure.resolve()).relative_to(DEMO_DIR).as_posix()
        except ValueError:
            src = None
            print(f"note: {figure} is outside demo/; scene 2 draws the phase bars "
                  "from comparison_data.json instead of showing the figure")
        if src is not None:
            summary["figure"] = {
                "src": src,
                "name": figure.name,
                "sha256": _sha256(figure),
                "measured": _figure_is_measured(figure),
                "caption": _caption_for(figure.parent / "captions.md", figure.stem),
            }
    return summary


def build_bundle(artifacts_root: Path, topology_path: Path,
                 study_dir: Path | None, fixture: bool,
                 comparison_data: Path | None = None,
                 conventional_figure: Path | None = None) -> tuple:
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
    if not trials_by_policy[POLICY_REACTIVE]:
        raise SystemExit(f"error: no {POLICY_LABELS[POLICY_REACTIVE]} trials under {artifacts_root}")

    cdata: dict[str, Any] | None = None
    if comparison_data is not None:
        cdata = json.loads(comparison_data.read_text(encoding="utf-8"))
        if cdata.get("schema") != "mapleleaf.comparison-data-v1":
            raise SystemExit(f"error: {comparison_data} is not a mapleleaf.comparison-data-v1 file")

    summary_mode = not trials_by_policy[POLICY_CONVENTIONAL]
    if summary_mode and cdata is None:
        raise SystemExit(
            f"error: no {POLICY_LABELS[POLICY_CONVENTIONAL]} run directories under "
            f"{artifacts_root}; pass --comparison-data <figures-m3.3>/comparison_data.json "
            "to use the recorded conventional results")

    if summary_mode:
        react_trials = tuple(trials_by_policy[POLICY_REACTIVE])
        ids = [t.run_id for t in react_trials]
        if len(set(ids)) != len(ids):
            raise SystemExit(f"error: duplicate reactive run ids {ids}")
        conv_json = [t for t in cdata["trials"] if t["policy_id"] == POLICY_CONVENTIONAL]
        if not conv_json:
            raise SystemExit(f"error: {comparison_data} has no conventional trials")
        # metric_rows() over the reactive raw runs only; conventional rows
        # are taken verbatim from comparison_data.json.
        raw_rows = metric_rows(SimpleNamespace(trials={
            POLICY_CONVENTIONAL: (), POLICY_REACTIVE: react_trials}))
        rows_list = ([r for r in cdata["metrics"] if r["policy_id"] == POLICY_CONVENTIONAL]
                     + [r for r in raw_rows if r["policy_id"] == POLICY_REACTIVE])
        counts = {POLICY_CONVENTIONAL: _counts_from_comparison_data(conv_json),
                  POLICY_REACTIVE: _counts_from_trials(react_trials)}
        sources = {POLICY_CONVENTIONAL: "comparison_data.json",
                   POLICY_REACTIVE: "recorded reactive raw logs"}
        synthetic = bool(cdata.get("synthetic")) or any(
            t.execution_mode != "live-mininet" for t in react_trials) or any(
            t.get("execution_mode") != "live-mininet" for t in conv_json)
        replay_trials = list(react_trials)
        n_by_policy = {POLICY_CONVENTIONAL: len(conv_json), POLICY_REACTIVE: len(react_trials)}
        seeds = sorted({t.seed for t in react_trials} | {t.get("seed") for t in conv_json})
        issues = list(cdata.get("issues", []))
        notes = list(cdata.get("notes", []))
        first = react_trials[0]
    else:
        try:
            dataset = load_comparison(
                [t.run_dir for t in trials_by_policy[POLICY_CONVENTIONAL]],
                [t.run_dir for t in trials_by_policy[POLICY_REACTIVE]],
            )
        except (ComparativeInputError, VisualizationInputError) as error:
            raise SystemExit(f"error: {error}") from error
        react_trials = dataset.trials[POLICY_REACTIVE]
        raw_rows = metric_rows(dataset)
        rows_list = raw_rows
        counts = {pid: _counts_from_trials(dataset.trials[pid]) for pid in POLICY_ORDER}
        sources = {}
        synthetic = dataset.synthetic or bool(cdata and cdata.get("synthetic"))
        replay_trials = [t for pid in POLICY_ORDER for t in dataset.trials[pid]]
        n_by_policy = {pid: len(dataset.trials[pid]) for pid in POLICY_ORDER}
        seeds = sorted({t.seed for t in replay_trials})
        issues, notes = list(dataset.issues), list(dataset.notes)
        first = dataset.trials[POLICY_ORDER[0]][0]

    # Safety net: runs that were not executed live (e.g. offline-dry-run
    # fixtures) are always watermarked, even without --fixture.
    if synthetic and not fixture:
        print("note: non-live runs detected (execution_mode != live); the bundle is "
              "marked fixture=true and the demo will show the TEST FIXTURE watermark")
        fixture = True

    # Topology (read-only copy embedded for scene 1).
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    default_route = list(first.expected_route)
    alternate_route = _alternate_route(topology, default_route, list(react_trials))
    bottleneck_link_id = first.bottleneck_link_id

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

    seed_text = f"seed {seeds[0]}" if len(seeds) == 1 else f"seeds {seeds}"
    cells = verification_cells(rows_list, counts, sources)
    consistency = consistency_cells(cdata, raw_rows, react_trials) if cdata is not None else None
    consistency_ok = consistency is None or all(c["status"] == "PASS" for c in consistency)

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
            "mode": "reactive-raw+conventional-summary" if summary_mode else "all-raw",
            "synthetic": synthetic,
            "issues": issues,
            "notes": notes,
            "n_by_policy": n_by_policy,
            "seed_text": seed_text,
        },
        "trials": [export_trial(t) for t in replay_trials],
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
            "comparison_all_pass": all(c["status"] == "PASS" for c in cells) and consistency_ok,
            "consistency": consistency,
            "consistency_all_pass": None if consistency is None else consistency_ok,
            "study_checked": study_cells is not None,
            "study": study_cells,
            "study_all_pass": (all(c["status"] == "PASS" for c in study_cells)
                               if study_cells is not None else None),
            "study_suite": study_suite,
        },
    }
    if summary_mode:
        bundle["conventional_summary"] = _conventional_summary(
            cdata, comparison_data, conventional_figure)
    if study_data is not None:
        bundle["study"] = {
            "source_dir": str(study_dir.resolve()),
            "files": [
                _file_record(study_dir / name, name)
                for name in ("study.json", "report.md") if (study_dir / name).is_file()
            ],
            "suite": study_suite,
        }
    return bundle, cells, n_by_policy, seed_text, study_cells, study_suite, consistency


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
    parser.add_argument("--comparison-data", default=None,
                        help="figures-m3.3/comparison_data.json: source of the conventional "
                             "results when the conventional run directories are not available "
                             "(also cross-checks the reactive raw logs)")
    parser.add_argument("--conventional-figure", default=None,
                        help="measured M3.3 figure shown in scene 2 when only the conventional "
                             "summary is available (must be inside demo/, e.g. "
                             "demo/data/figures/cmp-bottleneck-utilization.png)")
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

    comparison_data = Path(args.comparison_data) if args.comparison_data else None
    if comparison_data is not None and not comparison_data.is_file():
        raise SystemExit(f"error: --comparison-data {str(comparison_data)!r} not found")
    figure = Path(args.conventional_figure) if args.conventional_figure else None
    (bundle, cells, n_by_policy, seed_text, study_cells, study_suite,
     consistency) = build_bundle(artifacts_root, topology_path, study_dir, args.fixture,
                                 comparison_data, figure)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(bundle, indent=1, sort_keys=False) + "\n"
    out_path.write_text(text, encoding="utf-8")

    print(f"wrote {out_path} ({len(text.encode('utf-8'))} bytes, "
          f"fixture={str(bundle['fixture']).lower()}, "
          f"{len(bundle['trials'])} trials)")
    if bundle["dataset"]["mode"] != "all-raw":
        conv = bundle["conventional_summary"]
        fig = conv["figure"]
        print(f"mode: reactive replay from raw logs ({', '.join(t['run_id'] for t in bundle['trials'])}); "
              f"conventional results from comparison_data.json ({', '.join(conv['run_ids'])}), "
              "no conventional time series")
        print(f"scene-2 figure: {fig['src'] + (' (measured)' if fig['measured'] else ' (CAVEAT: synthetic)') if fig else 'none (phase bars drawn from comparison_data.json)'}")
    print_verification(cells, n_by_policy, seed_text, bool(bundle["fixture"]))
    print_consistency(consistency)
    print_study_verification(study_cells, study_dir, study_suite)
    print("=" * 100)
    print("next: python3 demo/serve.py   then open http://127.0.0.1:8000/?data=data/replay.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
