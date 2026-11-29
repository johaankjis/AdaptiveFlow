"""Comparative research figures: conventional static shortest-path vs reactive
congestion-aware routing.

Data layer (section 5 of ``docs/m3.3-figure-contract.md``): loading, classification,
dataset assembly, metric rows, captions.  Figure functions and rendering are also
in this module (sections 6-7).

Standard-library-only at import time; matplotlib is imported lazily inside the
figure functions so the package remains importable without it.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from mapleleaf import controller as ml_controller
from mapleleaf import decision_log as ml_decision_log
from mapleleaf import metrics as ml_metrics
from mapleleaf import workload as ml_workload

from . import style
from .data import VisualizationInputError, load_trial_summary, build_view_models

if TYPE_CHECKING:
    from matplotlib.figure import Figure

__all__ = [
    "POLICY_CONVENTIONAL",
    "POLICY_REACTIVE",
    "POLICY_ORDER",
    "POLICY_LABELS",
    "PHASE_LABELS",
    "LIVE_MODE",
    "ComparativeInputError",
    "PhaseWindow",
    "RouteChange",
    "RouteSegment",
    "UtilizationSample",
    "TelemetryError",
    "RuleOverhead",
    "TrialArtifacts",
    "ComparisonDataset",
    "FIGURE_KEYS",
    "load_trial_artifacts",
    "load_comparison",
    "metric_rows",
    "build_captions",
    "figure_cmp_goodput",
    "figure_cmp_packet_loss",
    "figure_cmp_rtt",
    "figure_cmp_bottleneck_utilization",
    "figure_cmp_route_timeline",
    "figure_cmp_rule_overhead",
    "figure_cmp_combined",
    "generate_comparative_figures",
]

# ---------------------------------------------------------------------------
# Public constants (contract section 5)
# ---------------------------------------------------------------------------

POLICY_CONVENTIONAL = "conventional-shortest-path"
POLICY_REACTIVE = "reactive-congestion-v1"
POLICY_ORDER = (POLICY_CONVENTIONAL, POLICY_REACTIVE)
POLICY_LABELS = {
    POLICY_CONVENTIONAL: "Conventional",
    POLICY_REACTIVE: "Reactive",
}
PHASE_LABELS = {"uncongested": "Uncongested", "congested": "Congested"}
LIVE_MODE = "live-mininet"

# Okabe-Ito colourblind-safe palette (contract 6.3).
_COLOR_CONVENTIONAL = "#0072B2"   # blue
_COLOR_REACTIVE = "#D55E00"       # vermillion
_COLOR_NEUTRAL = "#000000"
_COLOR_GREY = "#555555"
_PHASE_SHADE_UNCONG = "#eeeeee"
_PHASE_SHADE_CONG = "#f7f7f7"

# Hatch / marker redundancy for greyscale printing (contract 6.3).
_HATCH_CONVENTIONAL = "//"
_HATCH_REACTIVE = "\\\\"
_MARKER_CONVENTIONAL = "o"
_MARKER_REACTIVE = "s"

# Thresholds for the route-timeline utilization panel (contract 6.1).
_HIGH_THRESHOLD = 0.8
_LOW_THRESHOLD = 0.5

_FIGSIZE_WIDE = (7.0, 4.2)
_FIGSIZE_COMBINED = (7.2, 5.6)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ComparativeInputError(VisualizationInputError):
    """Raised for missing / malformed comparative-figure inputs."""


# ---------------------------------------------------------------------------
# Dataclasses (frozen; contract section 5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PhaseWindow:
    phase_id: str
    start_s: float
    end_s: float
    offered_rate_bps: int


@dataclass(frozen=True)
class RouteChange:
    elapsed_s: float
    previous_route: tuple[str, ...]
    route: tuple[str, ...]
    trigger_link_id: str | None
    trigger_utilization: float | None


@dataclass(frozen=True)
class RouteSegment:
    start_s: float
    end_s: float
    route: tuple[str, ...]


@dataclass(frozen=True)
class UtilizationSample:
    elapsed_s: float
    utilization_ratio: float


@dataclass(frozen=True)
class TelemetryError:
    elapsed_s: float | None
    message: str
    classification: str  # "teardown" | "mid-trial"


@dataclass(frozen=True)
class RuleOverhead:
    initial_rules_installed: int
    mid_trial_installs: int
    mid_trial_removes: int
    mid_trial_rule_changes: int
    total_rule_changes: int


@dataclass(frozen=True)
class TrialArtifacts:
    run_dir: Path
    run_id: str
    policy_id: str
    execution_mode: str
    seed: int
    git_commit: str | None
    view: Any  # TrialViewModel
    phase_windows: tuple[PhaseWindow, ...]
    trial_duration_s: float
    run_start_epoch_s: float | None
    bottleneck_link_id: str
    expected_route: tuple[str, ...]
    decision_count: int
    route_changes: tuple[RouteChange, ...]
    route_segments: tuple[RouteSegment, ...]
    bottleneck_utilization: tuple[UtilizationSample, ...]
    rule_overhead: RuleOverhead
    telemetry_errors: tuple[TelemetryError, ...]
    execution_verified: bool


@dataclass(frozen=True)
class ComparisonDataset:
    trials: Mapping[str, tuple[TrialArtifacts, ...]]
    synthetic: bool
    issues: tuple[str, ...]
    notes: tuple[str, ...]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path, label: str) -> list[dict[str, Any]]:
    """Read a JSONL file; raise ComparativeInputError on any problem."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ComparativeInputError(
            f"cannot read {label} {path!r}: {error}"
        ) from error
    records: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as error:
            raise ComparativeInputError(
                f"{label} {path!r} line {line_no} is not valid JSON: {error}"
            ) from error
    return records


def _elapsed(run_start_epoch_s: float | None, timestamp_s: float) -> float:
    if run_start_epoch_s is None:
        return 0.0
    return timestamp_s - run_start_epoch_s


def _first_ping_epoch(path: Path) -> float:
    """Return the epoch of the first [epoch] line in a ping.log."""
    try:
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
    except OSError as error:
        raise ComparativeInputError(
            f"cannot read ping.log {path!r}: {error}"
        ) from error
    if not first_line.startswith("["):
        raise ComparativeInputError(
            f"ping.log {path!r} does not start with an [epoch] line"
        )
    try:
        return float(first_line.split("]", 1)[0][1:])
    except (ValueError, IndexError) as error:
        raise ComparativeInputError(
            f"ping.log {path!r} first line has no parseable epoch: {error}"
        ) from error


# ---------------------------------------------------------------------------
# load_trial_artifacts (contract section 5)
# ---------------------------------------------------------------------------


def load_trial_artifacts(run_dir: str | os.PathLike[str]) -> TrialArtifacts:
    """Load and validate one trial's artifacts into a frozen TrialArtifacts.

    Raises ComparativeInputError naming the offending file for every required
    file that is missing or malformed.
    """
    run_dir = Path(run_dir)
    raw_dir = run_dir / "raw"

    # --- summary.json (always required) ---
    try:
        summary = load_trial_summary(run_dir / "summary.json")
    except ComparativeInputError:
        raise
    except Exception as error:
        raise ComparativeInputError(
            f"summary.json in {run_dir!r}: {error}"
        ) from error

    policy_id = summary["policy_id"]
    run_id = summary["run_id"]
    execution_mode = summary["execution_mode"]
    seed = summary["seed"]
    bottleneck_link_id = summary["bottleneck_link_id"]
    expected_route = tuple(summary["expected_route"])
    git_commit: str | None = None

    # --- workload.json (always required) ---
    try:
        workload = ml_workload.read_workload(run_dir / "workload.json")
    except ComparativeInputError:
        raise
    except Exception as error:
        raise ComparativeInputError(
            f"workload.json in {run_dir!r}: {error}"
        ) from error

    trial_duration_s = float(workload["trial_duration_s"])

    phase_windows: list[PhaseWindow] = []
    for phase in workload["phases"]:
        phase_windows.append(
            PhaseWindow(
                phase_id=phase["phase_id"],
                start_s=float(phase["start_s"]),
                end_s=float(phase["end_s"]),
                offered_rate_bps=int(phase["total_offered_rate_bps"]),
            )
        )

    # --- ping.log: run_start_epoch_s ---
    ping_path = raw_dir / "ping.log"
    run_start_epoch_s: float | None = None
    if policy_id == POLICY_REACTIVE:
        if not ping_path.is_file():
            raise ComparativeInputError(
                f"reactive trial {run_dir!r} is missing raw/ping.log"
            )
        try:
            run_start_epoch_s = _first_ping_epoch(ping_path)
        except ComparativeInputError:
            raise
        except Exception as error:
            raise ComparativeInputError(
                f"ping.log in {run_dir!r}: {error}"
            ) from error
    else:
        # Conventional trials without ping.log are tolerated.
        if ping_path.is_file():
            try:
                run_start_epoch_s = _first_ping_epoch(ping_path)
            except ComparativeInputError:
                raise
            except Exception:
                pass  # tolerate unreadable ping for conventional

    # --- link_counters.jsonl (always required) ---
    counters_path = raw_dir / "link_counters.jsonl"
    if not counters_path.is_file():
        raise ComparativeInputError(
            f"{run_dir!r} is missing raw/link_counters.jsonl"
        )
    try:
        samples = ml_metrics.parse_link_counters_jsonl(counters_path)
    except ComparativeInputError:
        raise
    except Exception as error:
        raise ComparativeInputError(
            f"raw/link_counters.jsonl in {run_dir!r}: {error}"
        ) from error
    if not samples:
        raise ComparativeInputError(
            f"raw/link_counters.jsonl in {run_dir!r} is empty"
        )

    # --- controller_events.jsonl (always required) ---
    events_path = raw_dir / "controller_events.jsonl"
    if not events_path.is_file():
        raise ComparativeInputError(
            f"{run_dir!r} is missing raw/controller_events.jsonl"
        )
    try:
        _ = _read_jsonl(events_path, "controller_events.jsonl")
        events, _offset = ml_controller.read_controller_events(events_path)
    except ComparativeInputError:
        raise
    except Exception as error:
        raise ComparativeInputError(
            f"raw/controller_events.jsonl in {run_dir!r}: {error}"
        ) from error

    # --- decision_log.jsonl (reactive only) ---
    decision_count = 0
    if policy_id == POLICY_REACTIVE:
        dl_path = raw_dir / "decision_log.jsonl"
        if not dl_path.is_file():
            raise ComparativeInputError(
                f"reactive trial {run_dir!r} is missing raw/decision_log.jsonl"
            )
        try:
            _ = _read_jsonl(dl_path, "decision_log.jsonl")
            records = ml_decision_log.read_decision_log(dl_path)
            decision_count = len(records)
            # Validate each record using mapleleaf's validator.
            for record in records:
                ml_decision_log.validate_decision_record(record)
        except ComparativeInputError:
            raise
        except Exception as error:
            raise ComparativeInputError(
                f"raw/decision_log.jsonl in {run_dir!r}: {error}"
            ) from error

        # --- route changes (switch-route decisions) ---
        route_changes: list[RouteChange] = []
        for record in records:
            if record.get("action") != "switch-route":
                continue
            elapsed = _elapsed(run_start_epoch_s, record["timestamp_s"])
            elapsed = max(0.0, min(elapsed, trial_duration_s))
            route_changes.append(
                RouteChange(
                    elapsed_s=elapsed,
                    previous_route=tuple(record["previous_route"]),
                    route=tuple(record["route"]),
                    trigger_link_id=record.get("trigger_link_id"),
                    trigger_utilization=record.get("trigger_utilization"),
                )
            )
        route_changes.sort(key=lambda rc: rc.elapsed_s)
    else:
        route_changes = []

    # --- route segments ---
    route_segments: list[RouteSegment] = []
    current_route = expected_route
    current_start = 0.0
    for rc in route_changes:
        route_segments.append(
            RouteSegment(start_s=current_start, end_s=rc.elapsed_s, route=current_route)
        )
        current_route = rc.route
        current_start = rc.elapsed_s
    route_segments.append(
        RouteSegment(start_s=current_start, end_s=trial_duration_s, route=current_route)
    )

    # --- bottleneck utilization series ---
    bottleneck_utilization: list[UtilizationSample] = []
    by_time: dict[float, dict[str, int]] = {}
    for sample in samples:
        if sample.link_id != bottleneck_link_id:
            continue
        by_time.setdefault(sample.elapsed_s, {})[sample.interface_name] = sample.tx_bytes

    sorted_times = sorted(by_time.keys())
    capacity_bps: float | None = None
    for sample in samples:
        if sample.link_id == bottleneck_link_id and sample.interface_name in by_time.get(sorted_times[0] if sorted_times else {}, {}):
            capacity_bps = float(sample.capacity_bps)
            break
    if capacity_bps is None and sorted_times:
        # Fallback: read from any sample of the bottleneck link.
        for sample in samples:
            if sample.link_id == bottleneck_link_id:
                capacity_bps = float(sample.capacity_bps)
                break
    if capacity_bps is None:
        capacity_bps = 10_000_000.0  # safe fallback

    for i in range(1, len(sorted_times)):
        t_prev = sorted_times[i - 1]
        t_now = sorted_times[i]
        delta_s = t_now - t_prev
        if delta_s <= 0:
            continue
        tx_prev = max(by_time[t_prev].values())
        tx_now = max(by_time[t_now].values())
        tx_delta = tx_now - tx_prev
        if tx_delta < 0:
            continue
        utilization = (tx_delta * 8.0) / (delta_s * capacity_bps)
        bottleneck_utilization.append(
            UtilizationSample(elapsed_s=t_now, utilization_ratio=utilization)
        )

    # --- rule overhead ---
    controller_block = summary.get("controller") or {}
    initial_rules_installed = int(controller_block.get("initial_rules_installed", 0))
    mid_trial_rule_changes = int(controller_block.get("mid_trial_rule_changes", 0))
    total_rule_changes = int(controller_block.get("total_rule_changes", 0))

    mid_trial_installs = 0
    mid_trial_removes = 0
    for event in events:
        if event.event_type not in (
            ml_controller.EVENT_FLOW_MOD_INSTALL,
            ml_controller.EVENT_FLOW_MOD_REMOVE,
        ):
            continue
        detail = event.detail or {}
        if "route" not in detail:
            continue
        if event.event_type == ml_controller.EVENT_FLOW_MOD_INSTALL:
            mid_trial_installs += 1
        else:
            mid_trial_removes += 1

    rule_overhead = RuleOverhead(
        initial_rules_installed=initial_rules_installed,
        mid_trial_installs=mid_trial_installs,
        mid_trial_removes=mid_trial_removes,
        mid_trial_rule_changes=mid_trial_rule_changes,
        total_rule_changes=total_rule_changes,
    )

    # --- telemetry errors ---
    telemetry_errors: list[TelemetryError] = []
    missing_prefix = ml_controller.MISSING_TELEMETRY_PREFIX
    for event in events:
        if event.event_type != ml_controller.EVENT_REACTIVE_LOOP_ERROR:
            continue
        detail = event.detail or {}
        message = detail.get("error", "")
        elapsed = _elapsed(run_start_epoch_s, event.timestamp_s)
        is_teardown = (
            message.startswith(missing_prefix)
            and run_start_epoch_s is not None
            and elapsed >= trial_duration_s
        )
        classification = "teardown" if is_teardown else "mid-trial"
        telemetry_errors.append(
            TelemetryError(
                elapsed_s=elapsed if run_start_epoch_s is not None else None,
                message=message,
                classification=classification,
            )
        )

    pe = summary.get("policy_execution") or {}
    execution_verified = bool(pe.get("execution_verified", False))

    # --- manifest.json (optional, best-effort) ---
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            gc = manifest.get("git_commit")
            if isinstance(gc, str) and gc:
                git_commit = gc
        except (json.JSONDecodeError, OSError):
            pass

    return TrialArtifacts(
        run_dir=run_dir,
        run_id=run_id,
        policy_id=policy_id,
        execution_mode=execution_mode,
        seed=seed,
        git_commit=git_commit,
        view=build_view_models([summary])[0],
        phase_windows=tuple(phase_windows),
        trial_duration_s=trial_duration_s,
        run_start_epoch_s=run_start_epoch_s,
        bottleneck_link_id=bottleneck_link_id,
        expected_route=expected_route,
        decision_count=decision_count,
        route_changes=tuple(route_changes),
        route_segments=tuple(route_segments),
        bottleneck_utilization=tuple(bottleneck_utilization),
        rule_overhead=rule_overhead,
        telemetry_errors=tuple(telemetry_errors),
        execution_verified=execution_verified,
    )


# ---------------------------------------------------------------------------
# load_comparison (contract section 5)
# ---------------------------------------------------------------------------


def load_comparison(
    conventional_dirs: Sequence[str | os.PathLike[str]],
    reactive_dirs: Sequence[str | os.PathLike[str]],
) -> ComparisonDataset:
    """Assemble a ComparisonDataset from two lists of run directories.

    Raises ComparativeInputError when either policy has no trials, when a
    directory's policy_id disagrees with the policy it was passed under, when
    a run directory or run_id is duplicated, or when trials differ on
    topology_id / workload_id / bottleneck_link_id.
    """
    conv_dirs = [Path(d) for d in conventional_dirs]
    react_dirs = [Path(d) for d in reactive_dirs]

    if not conv_dirs:
        raise ComparativeInputError(
            "no conventional trial directories provided"
        )
    if not react_dirs:
        raise ComparativeInputError(
            "no reactive trial directories provided"
        )

    conv_trials = tuple(load_trial_artifacts(d) for d in conv_dirs)
    react_trials = tuple(load_trial_artifacts(d) for d in react_dirs)

    # Policy-id agreement.
    for trial in conv_trials:
        if trial.policy_id != POLICY_CONVENTIONAL:
            raise ComparativeInputError(
                f"{trial.run_dir!r} has policy_id {trial.policy_id!r}, "
                f"expected {POLICY_CONVENTIONAL!r}"
            )
    for trial in react_trials:
        if trial.policy_id != POLICY_REACTIVE:
            raise ComparativeInputError(
                f"{trial.run_dir!r} has policy_id {trial.policy_id!r}, "
                f"expected {POLICY_REACTIVE!r}"
            )

    # Duplicate run directories (by resolved path).
    all_dirs = conv_dirs + react_dirs
    seen_dir_paths: set[tuple] = set()
    for d in all_dirs:
        key = tuple(d.resolve().parts)
        if key in seen_dir_paths:
            raise ComparativeInputError(
                f"duplicate run directory: {d!r}"
            )
        seen_dir_paths.add(key)

    # Duplicate run_ids.
    seen_ids: set[str] = set()
    for trial in conv_trials + react_trials:
        if trial.run_id in seen_ids:
            raise ComparativeInputError(
                f"duplicate run_id {trial.run_id!r} in {trial.run_dir!r}"
            )
        seen_ids.add(trial.run_id)

    # topology_id / workload_id / bottleneck_link_id agreement.
    if conv_trials:
        ref = conv_trials[0]

        def _summary_dict(trial: TrialArtifacts) -> dict:
            return json.loads(
                (trial.run_dir / "summary.json").read_text(encoding="utf-8")
            )

        ref_summary = _summary_dict(ref)
        ref_topology = ref.view.topology_id
        ref_workload = ref_summary["workload_id"]
        ref_bottleneck = ref.view.bottleneck_link_id

        for trial in conv_trials + react_trials:
            if trial.view.topology_id != ref_topology:
                raise ComparativeInputError(
                    f"{trial.run_dir!r} topology_id "
                    f"{trial.view.topology_id!r} differs from "
                    f"{ref.run_dir!r} ({ref_topology!r})"
                )
            s = _summary_dict(trial)
            if s["workload_id"] != ref_workload:
                raise ComparativeInputError(
                    f"{trial.run_dir!r} workload_id {s['workload_id']!r} "
                    f"differs from {ref.run_dir!r} ({ref_workload!r})"
                )
            if trial.view.bottleneck_link_id != ref_bottleneck:
                raise ComparativeInputError(
                    f"{trial.run_dir!r} bottleneck_link_id "
                    f"{trial.view.bottleneck_link_id!r} differs from "
                    f"{ref.run_dir!r} ({ref_bottleneck!r})"
                )

    # --- issues and notes ---
    issues: list[str] = []
    notes: list[str] = []

    for trial in conv_trials + react_trials:
        for error in trial.telemetry_errors:
            if error.classification == "teardown":
                notes.append(
                    f"teardown telemetry error in {trial.run_id} at "
                    f"elapsed {error.elapsed_s:.2f} s: {error.message}"
                )
            elif error.classification == "mid-trial":
                issues.append(
                    f"mid-trial reactive_loop_error in {trial.run_id} at "
                    f"elapsed {error.elapsed_s:.2f} s: {error.message}"
                )

    for trial in conv_trials + react_trials:
        if not trial.execution_verified:
            issues.append(f"{trial.run_id}: execution not verified")

    all_seeds = {t.seed for t in conv_trials + react_trials}
    if len(all_seeds) > 1:
        issues.append(
            f"differing seeds across trials: {sorted(all_seeds)}"
        )

    for trial in react_trials:
        if not trial.route_changes:
            issues.append(f"{trial.run_id}: reactive trial with zero route changes")

    has_missing_epoch = any(
        t.run_start_epoch_s is None for t in conv_trials + react_trials
    )
    if has_missing_epoch:
        notes.append(
            "run-start epoch estimated from first ping.log [epoch] line; "
            "error is a fraction of a second.  Conventional trials without "
            "ping.log use elapsed_s = 0 for controller/decision timestamps."
        )
    else:
        notes.append(
            "run-start epoch estimated from first ping.log [epoch] line; "
            "error is a fraction of a second."
        )

    synthetic = any(
        t.execution_mode != LIVE_MODE for t in conv_trials + react_trials
    )

    return ComparisonDataset(
        trials={
            POLICY_CONVENTIONAL: conv_trials,
            POLICY_REACTIVE: react_trials,
        },
        synthetic=synthetic,
        issues=tuple(issues),
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# metric_rows (contract section 5)
# ---------------------------------------------------------------------------

_METRIC_TABLE = (
    ("goodput", "Mbit/s", "goodput_bps", lambda v: v / 1e6 if v is not None else None),
    ("offered_rate", "Mbit/s", "offered_rate_bps", lambda v: v / 1e6 if v is not None else None),
    ("packet_loss", "%", "loss_pct", lambda v: v),
    ("rtt_mean", "ms", "rtt_avg_ms", lambda v: v),
    ("rtt_p95", "ms", "rtt_p95_ms", lambda v: v),
    ("bottleneck_utilization", "ratio", "utilization_ratio", lambda v: v),
)


def metric_rows(dataset: ComparisonDataset) -> list[dict]:
    """One dict per (metric, phase, policy), ordered metrics x PHASE_ORDER x POLICY_ORDER.

    Each dict has keys: metric, unit, phase_id, policy_id, run_ids, values,
    mean, n.
    """
    from mapleleaf.metrics import PHASE_IDS

    rows: list[dict] = []
    for metric_name, unit, field_name, scale in _METRIC_TABLE:
        for phase_id in PHASE_IDS:
            for policy_id in POLICY_ORDER:
                trials = dataset.trials[policy_id]
                run_ids = [t.run_id for t in trials]
                values: list[float | None] = []
                for trial in trials:
                    pvm = trial.view.phases.get(phase_id)
                    if pvm is None:
                        values.append(None)
                        continue
                    if metric_name == "bottleneck_utilization":
                        ur = getattr(pvm, "bottleneck_utilization_ratio", None)
                        values.append(scale(ur) if ur is not None else None)
                    else:
                        raw = getattr(pvm, field_name, None)
                        values.append(scale(raw) if raw is not None else None)

                non_none = [v for v in values if v is not None]
                mean = sum(non_none) / len(non_none) if non_none else None
                rows.append(
                    {
                        "metric": metric_name,
                        "unit": unit,
                        "phase_id": phase_id,
                        "policy_id": policy_id,
                        "run_ids": run_ids,
                        "values": values,
                        "mean": mean,
                        "n": len(non_none),
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# build_captions (contract section 5)
# ---------------------------------------------------------------------------


def build_captions(dataset: ComparisonDataset) -> dict[str, str]:
    """Return one research-paper caption per figure key."""
    n_conv = len(dataset.trials.get(POLICY_CONVENTIONAL, ()))
    n_react = len(dataset.trials.get(POLICY_REACTIVE, ()))

    conv_ids = [t.run_id for t in dataset.trials.get(POLICY_CONVENTIONAL, ())]
    react_ids = [t.run_id for t in dataset.trials.get(POLICY_REACTIVE, ())]
    all_ids = conv_ids + react_ids

    seeds = sorted({
        t.seed for t in dataset.trials.get(POLICY_CONVENTIONAL, ())
        for t in dataset.trials.get(POLICY_REACTIVE, ())
    })

    footer = (
        f"N = {n_conv} conventional + {n_react} reactive trials per policy "
        f"({', '.join(all_ids)}); "
        f"seeds: {', '.join(str(s) for s in seeds)}; "
        "individual trials shown as markers; bars are means; "
        "no statistical inference"
    )

    any_teardown = any(
        "teardown" in note.lower() for note in dataset.notes
    )
    any_oscillation = any(
        len(t.route_changes) > 0
        for t in dataset.trials.get(POLICY_REACTIVE, ())
    )
    oscillation_clause = (
        "The reactive policy oscillates between the two routes in the "
        "congested phase." if any_oscillation else ""
    )
    teardown_clause = (
        "A teardown telemetry exception (missing telemetry after workload "
        "end) was recorded and is expected (contract section 4.2). "
        if any_teardown else ""
    )

    captions: dict[str, str] = {}

    captions["cmp-goodput"] = (
        f"Aggregate goodput (Mbit/s) per workload phase for the conventional "
        f"(static shortest-path) and reactive (congestion-aware) routing "
        f"policies. Offered rate is shown as a reference marker per phase. "
        f"{footer}."
    )

    captions["cmp-packet-loss"] = (
        f"Aggregate packet loss (%) per workload phase for the conventional "
        f"and reactive routing policies. "
        f"{footer}."
    )

    captions["cmp-rtt"] = (
        f"Probe round-trip time (ms): mean and 95th percentile, per workload "
        f"phase, for the conventional and reactive routing policies. "
        f"{footer}."
    )

    captions["cmp-bottleneck-utilization"] = (
        f"Bottleneck-link utilization (ratio of capacity) per workload phase "
        f"for the conventional and reactive routing policies; the dashed line "
        f"marks full capacity (ratio = 1.0). "
        f"{footer}."
    )

    captions["cmp-route-timeline"] = (
        f"Reactive-policy route timeline: the active route over elapsed time "
        f"for each reactive trial, with route-change markers and workload-phase "
        f"shading. Bottleneck-link utilization over time is shown for every "
        f"trial with the policy's high ({_HIGH_THRESHOLD}) and low "
        f"({_LOW_THRESHOLD}) thresholds. "
        f"{oscillation_clause} "
        f"{footer}. "
        f"{teardown_clause}"
    )

    captions["cmp-rule-overhead"] = (
        f"Forwarding-rule overhead: initial rules installed and mid-trial "
        f"flow-mod installs and removes per policy. "
        f"{footer}."
    )

    captions["cmp-combined-four-panel"] = (
        f"Four-panel comparison: (a) aggregate goodput, (b) aggregate packet "
        f"loss, (c) mean and P95 probe RTT, and (d) bottleneck-link utilization "
        f"over time with workload-phase shading and route-change markers, for "
        f"the conventional and reactive routing policies. "
        f"{oscillation_clause} "
        f"{footer}. "
        f"{teardown_clause}"
    )

    return captions


# ---------------------------------------------------------------------------
# Figure functions (contract section 6)
# ---------------------------------------------------------------------------


def _pyplot():
    """Import matplotlib.pyplot lazily and apply shared style."""
    import matplotlib

    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    style.apply_style()
    return plt


def _footer(dataset: ComparisonDataset, extra: str = "") -> str:
    """Shared footer text for every figure."""
    n_conv = len(dataset.trials.get(POLICY_CONVENTIONAL, ()))
    n_react = len(dataset.trials.get(POLICY_REACTIVE, ()))
    conv_ids = [t.run_id for t in dataset.trials.get(POLICY_CONVENTIONAL, ())]
    react_ids = [t.run_id for t in dataset.trials.get(POLICY_REACTIVE, ())]
    all_ids = conv_ids + react_ids
    seeds = sorted({
        t.seed for t in dataset.trials.get(POLICY_CONVENTIONAL, ())
        for t in dataset.trials.get(POLICY_REACTIVE, ())
    })
    parts = [
        f"N = {n_conv} conventional + {n_react} reactive trials per policy "
        f"({', '.join(all_ids)})",
        f"seeds: {', '.join(str(s) for s in seeds)}",
        "individual trials shown as markers; bars are means; no statistical inference",
    ]
    if any("mid-trial" in issue for issue in dataset.issues):
        parts.append("WARNING: mid-trial data-quality issues present")
    text = "  |  ".join(parts)
    if extra:
        text += "\n" + extra
    if dataset.synthetic:
        text += f"\n{style.CAVEAT_TEXT}"
    for note in dataset.notes:
        text += f"\n{note}"
    return text


def _add_footer(fig, text: str) -> None:
    fig.text(0.5, 0.002, text, ha="center", va="bottom", fontsize=style.FOOTER_SIZE)


def _draw_bar_with_markers(
    ax,
    x_center: float,
    width: float,
    mean_val: float | None,
    values: list[float | None],
    color: str,
    hatch: str,
    marker: str,
    scale: float = 1.0,
    label_policy: str | None = None,
) -> None:
    """Draw a mean bar (with hatch) and one marker per non-None trial value."""
    if mean_val is not None and not math.isnan(mean_val):
        ax.bar(
            x_center, mean_val * scale, width,
            color=color, hatch=hatch, edgecolor=color,
            linewidth=0.8, zorder=2, label=label_policy,
        )
    for v in values:
        if v is None:
            continue
        ax.scatter(
            x_center, v * scale,
            marker=marker, s=55, color=color, edgecolors="black",
            linewidths=0.5, zorder=4,
        )


def _draw_n_a(
    ax, x_positions: list[float], values: list[float | None],
    y_hint: float | None = None,
) -> None:
    """Annotate missing values as italic 'n/a'."""
    y_min, y_max = ax.get_ylim()
    y_pos = y_hint if y_hint is not None else max(y_min * 0.03, 0.02)
    for x, v in zip(x_positions, values):
        if v is None:
            ax.text(x, y_pos, "n/a", ha="center", va="bottom",
                    fontsize=style.FOOTER_SIZE, color=_COLOR_GREY,
                    style="italic", zorder=5)


# --- cmp-goodput ---------------------------------------------------------


def figure_cmp_goodput(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=_FIGSIZE_WIDE)

    rows = {
        (r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
        if r["metric"] == "goodput"
    }
    offered = {
        (r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
        if r["metric"] == "offered_rate"
    }

    phases = ["uncongested", "congested"]
    x = {p: i for i, p in enumerate(phases)}
    width = 0.32

    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            if policy_id == POLICY_CONVENTIONAL:
                bx = ox - width / 2
                color = _COLOR_CONVENTIONAL
                hatch = _HATCH_CONVENTIONAL
                marker = _MARKER_CONVENTIONAL
            else:
                bx = ox + width / 2
                color = _COLOR_REACTIVE
                hatch = _HATCH_REACTIVE
                marker = _MARKER_REACTIVE

            _draw_bar_with_markers(
                ax, bx, width, row["mean"], row["values"],
                color, hatch, marker,
                label_policy=POLICY_LABELS[policy_id]
                if phase_id == "uncongested" and policy_id == POLICY_CONVENTIONAL
                else None,
            )

            # Offered-rate reference line.
            orow = offered.get((phase_id, policy_id))
            if orow and orow["mean"] is not None:
                ax.hlines(
                    orow["mean"], bx - width / 4, bx + width / 4,
                    colors=_COLOR_GREY, linestyles="--", linewidth=1.2,
                    zorder=3,
                    label="Offered rate (ref)"
                    if phase_id == "uncongested"
                    and policy_id == POLICY_CONVENTIONAL
                    else "_nolegend_",
                )
                ax.scatter(
                    [bx], [orow["mean"]],
                    marker="D", s=32, color=_COLOR_GREY,
                    edgecolors="black", linewidths=0.4, zorder=4,
                    label="__nolegend__",
                )

    # Annotate missing individual trial values as "n/a".
    na_x: list[float] = []
    na_vals: list[float | None] = []
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            bx = ox - width / 2 if policy_id == POLICY_CONVENTIONAL else ox + width / 2
            for v in row["values"]:
                na_x.append(bx)
                na_vals.append(v)
    _draw_n_a(ax, na_x, na_vals)

    ax.set_xticks(range(len(phases)))
    ax.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax.set_xlabel("Workload phase")
    ax.set_ylabel("Goodput (Mbit/s)")
    ax.set_title(title or "Aggregate goodput per phase")

    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    legend_handles = [
        Patch(facecolor=_COLOR_CONVENTIONAL, hatch=_HATCH_CONVENTIONAL,
              edgecolor=_COLOR_CONVENTIONAL, label="Conventional"),
        Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
              edgecolor=_COLOR_REACTIVE, label="Reactive"),
        Line2D([0], [0], marker="D", color=_COLOR_GREY, markerfacecolor=_COLOR_GREY,
               markersize=6, linestyle="None", label="Offered rate (ref)"),
    ]
    ax.legend(handles=legend_handles, loc="upper left", framealpha=0.9,
              fontsize=style.LEGEND_SIZE)

    _add_footer(fig, _footer(dataset))
    return fig


# --- cmp-packet-loss ------------------------------------------------------


def figure_cmp_packet_loss(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=_FIGSIZE_WIDE)

    rows = {
        (r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
        if r["metric"] == "packet_loss"
    }

    phases = ["uncongested", "congested"]
    x = {p: i for i, p in enumerate(phases)}
    width = 0.32

    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            if policy_id == POLICY_CONVENTIONAL:
                bx = ox - width / 2
                color = _COLOR_CONVENTIONAL
                hatch = _HATCH_CONVENTIONAL
                marker = _MARKER_CONVENTIONAL
            else:
                bx = ox + width / 2
                color = _COLOR_REACTIVE
                hatch = _HATCH_REACTIVE
                marker = _MARKER_REACTIVE

            _draw_bar_with_markers(
                ax, bx, width, row["mean"], row["values"],
                color, hatch, marker,
                label_policy=POLICY_LABELS[policy_id]
                if phase_id == "uncongested" else None,
            )

    # Annotate missing individual trial values as "n/a".
    na_x: list[float] = []
    na_vals: list[float | None] = []
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            bx = ox - width / 2 if policy_id == POLICY_CONVENTIONAL else ox + width / 2
            for v in row["values"]:
                na_x.append(bx)
                na_vals.append(v)
    _draw_n_a(ax, na_x, na_vals)

    ax.set_xticks(range(len(phases)))
    ax.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax.set_xlabel("Workload phase")
    ax.set_ylabel("Packet loss (%)")
    ax.set_title(title or "Aggregate packet loss per phase")

    from matplotlib.patches import Patch
    ax.legend(
        handles=[
            Patch(facecolor=_COLOR_CONVENTIONAL, hatch=_HATCH_CONVENTIONAL,
                  edgecolor=_COLOR_CONVENTIONAL, label="Conventional"),
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, label="Reactive"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE,
    )

    _add_footer(fig, _footer(dataset))
    return fig


# --- cmp-rtt --------------------------------------------------------------


def figure_cmp_rtt(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, axes = plt.subplots(1, 2, figsize=(7.5, 4.2))

    rows = {
        (r["metric"], r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
    }

    phases = ["uncongested", "congested"]
    x = {p: i for i, p in enumerate(phases)}
    width = 0.32

    for ax_i, metric in enumerate(("rtt_mean", "rtt_p95")):
        ax = axes[ax_i]
        for phase_id in phases:
            for policy_id in POLICY_ORDER:
                row = rows[(metric, phase_id, policy_id)]
                ox = x[phase_id]
                if policy_id == POLICY_CONVENTIONAL:
                    bx = ox - width / 2
                    color = _COLOR_CONVENTIONAL
                    hatch = _HATCH_CONVENTIONAL
                    marker = _MARKER_CONVENTIONAL
                    label_p = (
                        POLICY_LABELS[policy_id]
                        if phase_id == "uncongested" and metric == "rtt_mean"
                        else None
                    )
                else:
                    bx = ox + width / 2
                    color = _COLOR_REACTIVE
                    hatch = _HATCH_REACTIVE
                    marker = _MARKER_REACTIVE
                    label_p = None

                _draw_bar_with_markers(
                    ax, bx, width, row["mean"], row["values"],
                    color, hatch, marker, label_policy=label_p,
                )

        ax.set_xticks(range(len(phases)))
        ax.set_xticklabels([PHASE_LABELS[p] for p in phases])
        ax.set_xlabel("Workload phase")
        ax.set_ylabel("RTT (ms)")
        ax.set_title("Mean RTT" if metric == "rtt_mean" else "P95 RTT")

    from matplotlib.patches import Patch
    axes[0].legend(
        handles=[
            Patch(facecolor=_COLOR_CONVENTIONAL, hatch=_HATCH_CONVENTIONAL,
                  edgecolor=_COLOR_CONVENTIONAL, label="Conventional"),
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, label="Reactive"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE,
    )

    fig.suptitle(title or "Probe RTT per phase (mean and P95)")
    _add_footer(fig, _footer(dataset))
    return fig


# --- cmp-bottleneck-utilization ------------------------------------------


def figure_cmp_bottleneck_utilization(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=_FIGSIZE_WIDE)

    rows = {
        (r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
        if r["metric"] == "bottleneck_utilization"
    }

    phases = ["uncongested", "congested"]
    x = {p: i for i, p in enumerate(phases)}
    width = 0.32

    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            if policy_id == POLICY_CONVENTIONAL:
                bx = ox - width / 2
                color = _COLOR_CONVENTIONAL
                hatch = _HATCH_CONVENTIONAL
                marker = _MARKER_CONVENTIONAL
                label_p = (
                    POLICY_LABELS[policy_id]
                    if phase_id == "uncongested" else None
                )
            else:
                bx = ox + width / 2
                color = _COLOR_REACTIVE
                hatch = _HATCH_REACTIVE
                marker = _MARKER_REACTIVE
                label_p = None

            _draw_bar_with_markers(
                ax, bx, width, row["mean"], row["values"],
                color, hatch, marker, label_policy=label_p,
            )

    # Capacity line.
    ax.axhline(1.0, color=_COLOR_GREY, linestyle=":", linewidth=1.4, zorder=3)
    ax.text(
        len(phases) - 0.42, 1.0, " full capacity (1.0)", va="bottom",
        ha="right", fontsize=style.FOOTER_SIZE, color=_COLOR_GREY,
    )

    # Annotate missing individual trial values as "n/a".
    na_x: list[float] = []
    na_vals: list[float | None] = []
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            row = rows[(phase_id, policy_id)]
            ox = x[phase_id]
            bx = ox - width / 2 if policy_id == POLICY_CONVENTIONAL else ox + width / 2
            for v in row["values"]:
                na_x.append(bx)
                na_vals.append(v)
    _draw_n_a(ax, na_x, na_vals)

    ax.set_xticks(range(len(phases)))
    ax.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax.set_xlabel("Workload phase")
    ax.set_ylabel("Bottleneck utilization (ratio)")
    ax.set_title(title or "Bottleneck-link utilization per phase")

    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    ax.legend(
        handles=[
            Patch(facecolor=_COLOR_CONVENTIONAL, hatch=_HATCH_CONVENTIONAL,
                  edgecolor=_COLOR_CONVENTIONAL, label="Conventional"),
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, label="Reactive"),
            Line2D([0], [0], color=_COLOR_GREY, linestyle=":",
                   linewidth=1.4, label="Full capacity (1.0)"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE,
    )

    _add_footer(fig, _footer(dataset))
    return fig


# --- cmp-route-timeline --------------------------------------------------


def figure_cmp_route_timeline(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, (ax_util, ax_route) = plt.subplots(
        2, 1, figsize=(7.5, 5.6), sharex=True,
        gridspec_kw={"height_ratios": [2, 1]},
    )

    react_trials = dataset.trials.get(POLICY_REACTIVE, ())
    conv_trials = dataset.trials.get(POLICY_CONVENTIONAL, ())

    trial_duration = 60.0
    for t in conv_trials + react_trials:
        if t.trial_duration_s > trial_duration:
            trial_duration = t.trial_duration_s

    # Phase windows from first reactive trial, else conventional.
    phase_windows = list(react_trials[0].phase_windows) if react_trials else []
    if not phase_windows and conv_trials:
        phase_windows = list(conv_trials[0].phase_windows)

    for a in (ax_util, ax_route):
        a.set_xlim(0, trial_duration)

    # Phase shading + labels.
    for pw in phase_windows:
        shade = _PHASE_SHADE_UNCONG if pw.phase_id == "uncongested" else _PHASE_SHADE_CONG
        for a in (ax_util, ax_route):
            a.axvspan(pw.start_s, pw.end_s, color=shade, alpha=0.65, zorder=0)
        mid = (pw.start_s + pw.end_s) / 2.0
        ax_util.text(
            mid, 1.0, PHASE_LABELS[pw.phase_id],
            ha="center", va="bottom", fontsize=style.FOOTER_SIZE,
            color=_COLOR_GREY, zorder=5,
        )
        ax_route.text(
            mid, 0.85, PHASE_LABELS[pw.phase_id],
            ha="center", va="bottom", fontsize=style.FOOTER_SIZE,
            color=_COLOR_GREY, zorder=5,
        )

    # --- Utilization panel ---
    for trial in react_trials:
        samples = trial.bottleneck_utilization
        if not samples:
            continue
        xs = [s.elapsed_s for s in samples]
        ys = [s.utilization_ratio for s in samples]
        ax_util.plot(xs, ys, color=_COLOR_REACTIVE, linewidth=1.0,
                     alpha=0.75, zorder=3,
                     label=f"{trial.run_id}" if trial is react_trials[0] else None)
        for s in samples:
            ax_util.scatter([s.elapsed_s], [s.utilization_ratio],
                            marker=".", color=_COLOR_REACTIVE, s=8,
                            alpha=0.5, zorder=4)

    ax_util.axhline(
        _HIGH_THRESHOLD, color=_COLOR_GREY, linestyle="--", linewidth=1.1,
        zorder=2,
        label=f"High threshold ({_HIGH_THRESHOLD})",
    )
    ax_util.axhline(
        _LOW_THRESHOLD, color=_COLOR_GREY, linestyle=":", linewidth=1.1,
        zorder=2,
        label=f"Low threshold ({_LOW_THRESHOLD})",
    )
    ax_util.set_ylabel("Bottleneck utilization (ratio)")
    ax_util.set_ylim(0, 1.15)

    # --- Route timeline panel ---
    for trial_idx, trial in enumerate(react_trials):
        row_y = 0.0
        ax_route.axhline(row_y, color=_COLOR_GREY, linewidth=0.7, zorder=1)

        # Route segments as broken bars.
        for seg in trial.route_segments:
            ax_route.barh(
                row_y, seg.end_s - seg.start_s,
                left=seg.start_s, height=0.26,
                color=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                edgecolor=_COLOR_REACTIVE, alpha=0.55, zorder=2,
                label=trial.run_id if trial_idx == 0 else None,
            )

        # Route-change markers (visible to _marker_points).
        for rc in trial.route_changes:
            ax_route.scatter(
                [rc.elapsed_s], [row_y],
                marker="v", s=85, color=_COLOR_REACTIVE,
                edgecolors="black", linewidths=0.5, zorder=5,
                label="Route change" if (
                    trial_idx == 0 and rc is trial.route_changes[0]
                ) else None,
            )

    ax_route.set_xlabel("Elapsed time (s)")
    ax_route.set_ylabel("")
    ax_route.set_yticks([])
    ax_route.set_ylim(-0.7, 0.7)

    # Combined legend (util panel).
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    ax_util.legend(
        handles=[
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, alpha=0.55, label="Reactive route"),
            Line2D([0], [0], color=_COLOR_GREY, linestyle="--", linewidth=1.1,
                   label=f"High threshold ({_HIGH_THRESHOLD})"),
            Line2D([0], [0], color=_COLOR_GREY, linestyle=":", linewidth=1.1,
                   label=f"Low threshold ({_LOW_THRESHOLD})"),
            Line2D([0], [0], marker="v", color=_COLOR_REACTIVE,
                   markerfacecolor=_COLOR_REACTIVE, markersize=8,
                   markeredgecolor="black", linewidth=0, label="Route change"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE, ncol=2,
    )

    fig.suptitle(title or "Reactive policy route timeline and bottleneck utilization")
    _add_footer(fig, _footer(dataset, extra="Phase shading: uncongested / congested."))
    return fig


# --- cmp-rule-overhead ---------------------------------------------------.


def figure_cmp_rule_overhead(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=_FIGSIZE_WIDE)

    xc_map = {POLICY_CONVENTIONAL: 0.0, POLICY_REACTIVE: 1.0}

    for policy_id in POLICY_ORDER:
        trials = dataset.trials.get(policy_id, ())
        if not trials:
            continue
        color = _COLOR_CONVENTIONAL if policy_id == POLICY_CONVENTIONAL else _COLOR_REACTIVE
        hatch = _HATCH_CONVENTIONAL if policy_id == POLICY_CONVENTIONAL else _HATCH_REACTIVE
        marker = _MARKER_CONVENTIONAL if policy_id == POLICY_CONVENTIONAL else _MARKER_REACTIVE
        xc = xc_map[policy_id]

        # Aggregate across trials for the bars.
        initial = sum(t.rule_overhead.initial_rules_installed for t in trials)
        installs = sum(t.rule_overhead.mid_trial_installs for t in trials)
        removes = sum(t.rule_overhead.mid_trial_removes for t in trials)
        mid_changes = sum(t.rule_overhead.mid_trial_rule_changes for t in trials)

        # Individual trial markers for initial_rules_installed.
        for i, t in enumerate(trials):
            ax.scatter(
                xc, float(t.rule_overhead.initial_rules_installed),
                marker=marker, s=55, color=color,
                edgecolors="black", linewidths=0.5, zorder=4,
                label=f"{POLICY_LABELS[policy_id]} trial {i + 1}"
                if i == 0 else None,
            )
            # Individual trial markers for mid-trial installs and removes.
            for field_name, y_val in [
                ("mid_trial_installs", float(t.rule_overhead.mid_trial_installs)),
                ("mid_trial_removes", float(t.rule_overhead.mid_trial_removes)),
            ]:
                if y_val > 0:
                    ax.scatter(
                        xc, y_val,
                        marker=marker, s=45, color=color,
                        edgecolors="black", linewidths=0.4, zorder=4,
                        label=None,
                    )

        groups = [
            ("Initial rules installed", initial, -2 * 0.10),
            ("Mid-trial installs", installs, -0.10),
            ("Mid-trial removes", removes, 0.10),
            ("Mid-trial rule changes", mid_changes, 2 * 0.10),
        ]
        for label, val, offset in groups:
            if val > 0 or (label == "Initial rules installed" and val == 0):
                ax.bar(
                    xc + offset, val, 0.18,
                    color=color, hatch=hatch, edgecolor=color,
                    linewidth=0.7, zorder=2,
                    label=label if (policy_id == POLICY_CONVENTIONAL and val > 0) else None,
                )

    ax.set_xticks([xc_map[POLICY_CONVENTIONAL], xc_map[POLICY_REACTIVE]])
    ax.set_xticklabels([
        POLICY_LABELS[POLICY_CONVENTIONAL],
        POLICY_LABELS[POLICY_REACTIVE],
    ])
    ax.set_xlabel("Routing policy")
    ax.set_ylabel("Number of forwarding rules / flow-mods")
    ax.set_title(title or "Forwarding-rule overhead per policy")

    from matplotlib.patches import Patch
    ax.legend(
        handles=[
            Patch(facecolor=_COLOR_CONVENTIONAL, hatch=_HATCH_CONVENTIONAL,
                  edgecolor=_COLOR_CONVENTIONAL, label="Conventional"),
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, label="Reactive"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE,
    )

    _add_footer(fig, _footer(dataset))
    return fig


# --- cmp-combined-four-panel ---------------------------------------------.


def figure_cmp_combined(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    plt = _pyplot()
    fig, axes = plt.subplots(2, 2, figsize=_FIGSIZE_COMBINED)
    ax_goodput, ax_loss, ax_rtt, ax_util = axes.ravel()

    rows = {
        (r["metric"], r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset)
    }

    phases = ["uncongested", "congested"]
    x = {p: i for i, p in enumerate(phases)}
    width = 0.32

    def _draw_bar(ax, metric, phase_id, policy_id, label_p=None):
        row = rows[(metric, phase_id, policy_id)]
        ox = x[phase_id]
        if policy_id == POLICY_CONVENTIONAL:
            bx = ox - width / 2
            color = _COLOR_CONVENTIONAL
            hatch = _HATCH_CONVENTIONAL
            marker = _MARKER_CONVENTIONAL
        else:
            bx = ox + width / 2
            color = _COLOR_REACTIVE
            hatch = _HATCH_REACTIVE
            marker = _MARKER_REACTIVE
        _draw_bar_with_markers(
            ax, bx, width, row["mean"], row["values"],
            color, hatch, marker, label_policy=label_p,
        )

    # Panel (a): goodput.
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            _draw_bar(
                ax_goodput, "goodput", phase_id, policy_id,
                label_p=(
                    POLICY_LABELS[policy_id]
                    if phase_id == "uncongested" and policy_id == POLICY_CONVENTIONAL
                    else None
                ),
            )
    # Offered-rate reference.
    offered = {
        (r["phase_id"], r["policy_id"]): r
        for r in metric_rows(dataset) if r["metric"] == "offered_rate"
    }
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            orow = offered.get((phase_id, policy_id))
            if orow and orow["mean"] is not None:
                ox = x[phase_id]
                bx = ox - width / 2 if policy_id == POLICY_CONVENTIONAL else ox + width / 2
                ax_goodput.hlines(
                    orow["mean"], bx - width / 4, bx + width / 4,
                    colors=_COLOR_GREY, linestyles="--", linewidth=1.0,
                    zorder=3, label="__nolegend__",
                )

    ax_goodput.set_xticks(range(len(phases)))
    ax_goodput.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax_goodput.set_xlabel("Workload phase")
    ax_goodput.set_ylabel("Goodput (Mbit/s)")
    ax_goodput.set_title("(a) Aggregate goodput per phase")

    # Panel (b): packet loss.
    for phase_id in phases:
        for policy_id in POLICY_ORDER:
            _draw_bar(
                ax_loss, "packet_loss", phase_id, policy_id,
                label_p=(
                    POLICY_LABELS[policy_id]
                    if phase_id == "uncongested" else None
                ),
            )
    ax_loss.set_xticks(range(len(phases)))
    ax_loss.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax_loss.set_xlabel("Workload phase")
    ax_loss.set_ylabel("Packet loss (%)")
    ax_loss.set_title("(b) Aggregate packet loss per phase")

    # Panel (c): RTT mean and P95.
    for ax_c, metric, title_c in [
        (ax_rtt, "rtt_mean", "Mean RTT"),
        (None, "rtt_p95", "P95 RTT"),
    ]:
        pass
    for metric in ("rtt_mean", "rtt_p95"):
        for phase_id in phases:
            for policy_id in POLICY_ORDER:
                _draw_bar(
                    ax_rtt, metric, phase_id, policy_id,
                    label_p=(
                        POLICY_LABELS[policy_id]
                        if phase_id == "uncongested" and metric == "rtt_mean"
                        else None
                    ),
                )
    ax_rtt.set_xticks(range(len(phases)))
    ax_rtt.set_xticklabels([PHASE_LABELS[p] for p in phases])
    ax_rtt.set_xlabel("Workload phase")
    ax_rtt.set_ylabel("RTT (ms)")
    ax_rtt.set_title("(c) Probe RTT per phase (mean and P95)")

    # Panel (d): bottleneck utilization over time + route changes.
    react_trials = dataset.trials.get(POLICY_REACTIVE, ())
    conv_trials = dataset.trials.get(POLICY_CONVENTIONAL, ())

    trial_duration = 60.0
    for t in conv_trials + react_trials:
        if t.trial_duration_s > trial_duration:
            trial_duration = t.trial_duration_s

    phase_windows = list(react_trials[0].phase_windows) if react_trials else []
    if not phase_windows and conv_trials:
        phase_windows = list(conv_trials[0].phase_windows)

    for pw in phase_windows:
        shade = _PHASE_SHADE_UNCONG if pw.phase_id == "uncongested" else _PHASE_SHADE_CONG
        ax_util.axvspan(pw.start_s, pw.end_s, color=shade, alpha=0.65, zorder=0)
        mid = (pw.start_s + pw.end_s) / 2.0
        ax_util.text(
            mid, 1.0, PHASE_LABELS[pw.phase_id],
            ha="center", va="bottom", fontsize=style.FOOTER_SIZE,
            color=_COLOR_GREY, zorder=5,
        )

    for trial in react_trials:
        samples = trial.bottleneck_utilization
        if samples:
            xs = [s.elapsed_s for s in samples]
            ys = [s.utilization_ratio for s in samples]
            ax_util.plot(xs, ys, color=_COLOR_REACTIVE, linewidth=1.0,
                         alpha=0.75, zorder=3,
                         label=f"{trial.run_id}" if trial is react_trials[0] else None)
            for s in samples:
                ax_util.scatter([s.elapsed_s], [s.utilization_ratio],
                                marker=".", color=_COLOR_REACTIVE, s=8,
                                alpha=0.5, zorder=4)

    for trial in react_trials:
        for rc in trial.route_changes:
            ax_util.scatter(
                [rc.elapsed_s], [0.04],
                marker="v", s=75, color=_COLOR_REACTIVE,
                edgecolors="black", linewidths=0.5, zorder=5,
                label="Route change" if rc is trial.route_changes[0] else None,
            )

    ax_util.axhline(
        _HIGH_THRESHOLD, color=_COLOR_GREY, linestyle="--", linewidth=1.0,
        zorder=2, label=f"High ({_HIGH_THRESHOLD})",
    )
    ax_util.axhline(
        _LOW_THRESHOLD, color=_COLOR_GREY, linestyle=":", linewidth=1.0,
        zorder=2, label=f"Low ({_LOW_THRESHOLD})",
    )
    ax_util.set_xlabel("Elapsed time (s)")
    ax_util.set_ylabel("Bottleneck utilization (ratio)")
    ax_util.set_xlim(0, trial_duration)
    ax_util.set_ylim(0, 1.15)
    ax_util.set_title("(d) Bottleneck utilization over time")

    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    ax_util.legend(
        handles=[
            Patch(facecolor=_COLOR_REACTIVE, hatch=_HATCH_REACTIVE,
                  edgecolor=_COLOR_REACTIVE, alpha=0.55, label="Reactive trial"),
            Line2D([0], [0], color=_COLOR_GREY, linestyle="--", linewidth=1.0,
                   label=f"High ({_HIGH_THRESHOLD})"),
            Line2D([0], [0], color=_COLOR_GREY, linestyle=":", linewidth=1.0,
                   label=f"Low ({_LOW_THRESHOLD})"),
            Line2D([0], [0], marker="v", color=_COLOR_REACTIVE,
                   markerfacecolor=_COLOR_REACTIVE, markersize=8,
                   markeredgecolor="black", linewidth=0, label="Route change"),
        ],
        loc="upper left", framealpha=0.9, fontsize=style.LEGEND_SIZE, ncol=2,
    )

    fig.suptitle(title or "Comparative four-panel: conventional vs reactive routing")
    _add_footer(fig, _footer(dataset, extra="Phase shading: uncongested / congested."))
    return fig


# ---------------------------------------------------------------------------
# FIGURE_KEYS and generate_comparative_figures (contract 6.1 / 6.5)
# ---------------------------------------------------------------------------

FIGURE_KEYS = (
    "cmp-goodput",
    "cmp-packet-loss",
    "cmp-rtt",
    "cmp-bottleneck-utilization",
    "cmp-route-timeline",
    "cmp-rule-overhead",
    "cmp-combined-four-panel",
)

_FIGURE_BUILDERS = {
    "cmp-goodput": figure_cmp_goodput,
    "cmp-packet-loss": figure_cmp_packet_loss,
    "cmp-rtt": figure_cmp_rtt,
    "cmp-bottleneck-utilization": figure_cmp_bottleneck_utilization,
    "cmp-route-timeline": figure_cmp_route_timeline,
    "cmp-rule-overhead": figure_cmp_rule_overhead,
    "cmp-combined-four-panel": figure_cmp_combined,
}


def generate_comparative_figures(
    dataset: ComparisonDataset,
    output_dir: str | os.PathLike[str],
    formats: Sequence[str] = ("pdf", "svg", "png"),
    *,
    allow_issues: bool = False,
) -> list[str]:
    """Render all seven comparative figures plus captions.md and comparison_data.json.

    Raises ComparativeInputError when dataset.issues is non-empty and
    allow_issues is false, or when output_dir is inside any input run directory.
    """
    output_path = Path(output_dir).resolve()

    if dataset.issues and not allow_issues:
        raise ComparativeInputError(
            f"dataset has {len(dataset.issues)} issue(s); "
            f"use allow_issues=True to render anyway: "
            + "; ".join(dataset.issues)
        )

    # Reject output inside any input run directory.
    for policy_id in POLICY_ORDER:
        for trial in dataset.trials.get(policy_id, ()):
            run_resolved = trial.run_dir.resolve()
            contained = False
            try:
                output_path.relative_to(run_resolved)
                contained = True
            except ValueError:
                pass
            if contained or output_path == run_resolved:
                raise ComparativeInputError(
                    f"output directory {output_dir!r} is inside input run "
                    f"directory {trial.run_dir!r}"
                )

    output_path.mkdir(parents=True, exist_ok=True)

    import matplotlib.pyplot as plt

    figures: dict[str, Any] = {}
    for key in FIGURE_KEYS:
        figures[key] = _FIGURE_BUILDERS[key](dataset)

    written: list[str] = []

    for key in FIGURE_KEYS:
        fig = figures[key]
        for fmt in formats:
            path = output_path / f"{key}.{fmt}"
            save_kwargs: dict[str, Any] = {"format": fmt}
            if fmt == "png":
                save_kwargs["dpi"] = max(style.SAVE_DPI, 300)
            fig.savefig(os.fspath(path), **save_kwargs)
            written.append(str(path))
        plt.close(fig)

    # captions.md.
    captions = build_captions(dataset)
    lines: list[str] = []
    if dataset.synthetic:
        lines.append(
            "# CAVEAT: these figures are rendered from synthetic test data "
            "and are NOT experimental results.\n"
        )
    for key in FIGURE_KEYS:
        lines.append(f"## {key}\n{captions[key]}\n")
    (output_path / "captions.md").write_text(
        "\n".join(lines), encoding="utf-8"
    )
    written.append(str(output_path / "captions.md"))

    # comparison_data.json.
    trials_json: list[dict] = []
    for policy_id in POLICY_ORDER:
        for trial in dataset.trials.get(policy_id, ()):
            trials_json.append({
                "run_id": trial.run_id,
                "policy_id": trial.policy_id,
                "seed": trial.seed,
                "git_commit": trial.git_commit,
                "execution_mode": trial.execution_mode,
                "execution_verified": trial.execution_verified,
                "route_change_count": len(trial.route_changes),
                "decision_count": trial.decision_count,
                "rule_overhead": dataclasses.asdict(trial.rule_overhead),
                "telemetry_errors": [
                    dataclasses.asdict(e) for e in trial.telemetry_errors
                ],
            })

    data = {
        "schema": "mapleleaf.comparison-data-v1",
        "synthetic": dataset.synthetic,
        "trials": trials_json,
        "metrics": metric_rows(dataset),
        "issues": list(dataset.issues),
        "notes": list(dataset.notes),
    }
    (output_path / "comparison_data.json").write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    written.append(str(output_path / "comparison_data.json"))

    return written
