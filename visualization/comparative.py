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
import os
import re
import textwrap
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
_COLOR_GREY = "#555555"
_PHASE_SHADE_UNCONG = "#eeeeee"
_PHASE_SHADE_CONG = "#f7f7f7"

# Hatch / marker redundancy for greyscale printing (contract 6.3).

# Okabe-Ito colours for routes in the route-timeline (contract F4).
_ROUTE_COLOR_DEFAULT = "#56B4E9"   # sky blue
_ROUTE_COLOR_ALTERNATE = "#E69F00"  # orange

# Trial-marker shapes cycled by trial index within a policy (F7).
_TRIAL_MARKER_SHAPES = ["o", "^", "D", "s"]

# Thresholds for the route-timeline utilization panel (contract 6.1).
_HIGH_THRESHOLD = 0.8
_LOW_THRESHOLD = 0.5

_FIGSIZE_SINGLE = (7.0, 3.6)
_FIGSIZE_COMBINED = (7.2, 5.6)

# Bottom margin reserved for the wrapped footer (figure fraction).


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
    #: "summary" when read from summary.policy_execution; "controller-counters"
    #: when inferred for a conventional summary that predates that block.
    execution_verified_source: str = "summary"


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


#: A ``ping -D`` measurement line: ``[<epoch seconds>] <text>``.
_PING_TIMESTAMP_RE = re.compile(r"^\s*\[(\d+(?:\.\d+)?)\]")


def _first_ping_epoch(path: Path) -> float:
    """Return the epoch of the first timestamped line in a ``ping -D`` log.

    Real Linux ``ping -D`` output starts with an untimestamped banner
    (``PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.``) and may contain
    other untimestamped lines (blank lines, warnings, the closing statistics
    block).  Those are skipped; the first line of the form
    ``[<epoch>] ...`` defines the estimated trial start.  Timestamped error
    lines (for example ``[...] From 10.10.0.1 icmp_seq=1 Destination Host
    Unreachable``) count too: they are equally close to the trial start.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise ComparativeInputError(
            f"cannot read ping.log {str(path)!r}: {error}"
        ) from error
    for line in text.splitlines():
        match = _PING_TIMESTAMP_RE.match(line)
        if match:
            return float(match.group(1))
    raise ComparativeInputError(
        f"ping.log {str(path)!r} contains no '[epoch] ...' measurement line "
        "(expected `ping -D` output); cannot estimate the trial start"
    )


def _pyplot():
    """Import matplotlib.pyplot lazily and apply shared style."""
    import matplotlib

    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    style.apply_style()
    return plt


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

    pe = summary.get("policy_execution")
    execution_verified_source = "summary"
    if isinstance(pe, Mapping):
        execution_verified = bool(pe.get("execution_verified", False))
    elif policy_id == POLICY_CONVENTIONAL:
        # Summaries written before the policy_execution block existed (the
        # M2B baseline trials) carry no verdict.  Apply the runner's own rule
        # for the conventional control group to the recorded controller
        # counters: rules were installed and none changed mid-trial.
        execution_verified = bool(
            controller_block.get("mid_trial_rule_changes") == 0
            and (controller_block.get("total_rule_changes") or 0) > 0
        )
        execution_verified_source = "controller-counters"
    else:
        execution_verified = False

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
        execution_verified_source=execution_verified_source,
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
        elif trial.execution_verified_source != "summary":
            notes.append(
                f"{trial.run_id}: summary predates the policy_execution block; "
                "conventional execution verified from its controller counters "
                "(rules installed, no mid-trial rule change)"
            )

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
# Captions and footer text (contract sections 5 and 6.2)
# ---------------------------------------------------------------------------


def _policy_trials(dataset: ComparisonDataset, policy_id: str) -> tuple[TrialArtifacts, ...]:
    return tuple(dataset.trials.get(policy_id, ()))


def _all_trials(dataset: ComparisonDataset) -> tuple[TrialArtifacts, ...]:
    return tuple(t for pid in POLICY_ORDER for t in _policy_trials(dataset, pid))


def _n_clause(dataset: ComparisonDataset) -> str:
    """``N = 2 trials per policy (conventional: a, b; reactive: c, d)``."""
    counts = [len(_policy_trials(dataset, pid)) for pid in POLICY_ORDER]
    runs = "; ".join(
        f"{POLICY_LABELS[pid].lower()}: "
        + ", ".join(t.run_id for t in _policy_trials(dataset, pid))
        for pid in POLICY_ORDER
    )
    if len(set(counts)) == 1:
        head = f"N = {counts[0]} trial{'s' if counts[0] != 1 else ''} per policy"
    else:
        head = " and ".join(
            f"{count} {POLICY_LABELS[pid].lower()}"
            for pid, count in zip(POLICY_ORDER, counts)
        )
        head = f"N = {head} trials"
    return f"{head} ({runs})"


def _seed_clause(dataset: ComparisonDataset) -> str:
    seeds = sorted({t.seed for t in _all_trials(dataset)})
    label = "seed" if len(seeds) == 1 else "seeds"
    return f"{label} {', '.join(str(s) for s in seeds)}"


def _teardown_runs(dataset: ComparisonDataset) -> list[str]:
    return [
        t.run_id
        for t in _all_trials(dataset)
        if any(e.classification == "teardown" for e in t.telemetry_errors)
    ]


_READING_CLAUSE = (
    "Bars are means; markers are individual trials; no statistical inference."
)


def _footer_lines(
    dataset: ComparisonDataset, *, time_axis: bool, bars: bool = True
) -> list[str]:
    """Logical footer lines for one figure (wrapped later to the figure width)."""
    lines = [f"{_n_clause(dataset)}; {_seed_clause(dataset)}."]
    lines.append(
        _READING_CLAUSE if bars
        else "Each line and each route row is one trial; no statistical inference."
    )
    teardown = _teardown_runs(dataset)
    if teardown:
        lines.append(
            "Teardown telemetry exception (missing telemetry after workload end) "
            f"recorded in {', '.join(teardown)}; expected, does not affect measurements."
        )
    if time_axis:
        lines.append(
            "Time axis: seconds since trial start, estimated from the first probe "
            "timestamp (error below one second)."
        )
    if dataset.issues:
        lines.append(
            "WARNING: rendered despite data-quality issues: " + "; ".join(dataset.issues)
        )
    if dataset.synthetic:
        lines.append(style.CAVEAT_TEXT + " - not experimental results.")
    return lines


def _phase_of(trial: TrialArtifacts, elapsed_s: float) -> str | None:
    for window in trial.phase_windows:
        if window.start_s <= elapsed_s < window.end_s:
            return window.phase_id
    return None


def _route_change_sentence(dataset: ComparisonDataset) -> str:
    """Describe the reactive route changes strictly from the data."""
    trials = _policy_trials(dataset, POLICY_REACTIVE)
    if not trials:
        return ""
    counts = [len(t.route_changes) for t in trials]
    if not any(counts):
        return "No route change was recorded in the reactive trials."
    per_trial = ", ".join(f"{c} in {t.run_id}" for t, c in zip(trials, counts))
    phases: list[str] = []
    outside = False
    for trial in trials:
        for change in trial.route_changes:
            phase_id = _phase_of(trial, change.elapsed_s)
            if phase_id is None:
                outside = True
            elif phase_id not in phases:
                phases.append(phase_id)
    where = [f"the {PHASE_LABELS.get(p, p).lower()} phase" for p in style.PHASE_ORDER if p in phases]
    where += [f"the {p} phase" for p in phases if p not in style.PHASE_ORDER]
    if outside:
        where.append("the intervals between phases")
    location = " and ".join(where)
    sentence = f"Route changes per reactive trial: {per_trial}, all within {location}."
    if any(c >= 2 for c in counts):
        sentence += (
            " Repeated changes within one trial show the reactive policy "
            "oscillating between routes."
        )
    return sentence


def _teardown_caption_sentence(dataset: ComparisonDataset) -> str:
    runs = _teardown_runs(dataset)
    if not runs:
        return ""
    return (
        f"In {', '.join(runs)} the controller logged one missing-telemetry error "
        "after the workload ended, when the emulated switches were removed during "
        "teardown before the controller stopped; it does not affect the measurements."
    )


def build_captions(dataset: ComparisonDataset) -> dict[str, str]:
    """Return one research-paper caption per figure key.

    Captions describe what is plotted and state N; every number in them is
    computed from ``dataset``.  They never rank the policies.
    """
    trial_count = max((len(_policy_trials(dataset, pid)) for pid in POLICY_ORDER), default=0)
    reading = (
        "Bars are means over trials and markers are the individual trials; "
        f"{_n_clause(dataset)}, {_seed_clause(dataset)}. "
        f"With so few trials (at most {trial_count} per policy) no statistical "
        "inference is drawn."
    )
    time_reading = (
        f"Each line is one trial; {_n_clause(dataset)}, {_seed_clause(dataset)}. "
        "No statistical inference is drawn. Time is seconds since trial start, "
        "estimated from the first probe timestamp."
    )
    changes = _route_change_sentence(dataset)
    teardown = _teardown_caption_sentence(dataset)

    def join(*parts: str) -> str:
        return " ".join(p for p in parts if p)

    return {
        "cmp-goodput": join(
            "Aggregate UDP goodput (Mbit/s) in the uncongested and congested "
            "workload phases under conventional (static shortest-path) and "
            "reactive (congestion-aware) routing. The horizontal marks show the "
            "offered rate of each phase.",
            reading,
        ),
        "cmp-packet-loss": join(
            "Aggregate packet loss (%) in the uncongested and congested workload "
            "phases under conventional and reactive routing.",
            reading,
        ),
        "cmp-rtt": join(
            "Probe round-trip time (ms), mean and 95th percentile (P95), in the "
            "uncongested and congested workload phases under conventional and "
            "reactive routing.",
            reading,
        ),
        "cmp-bottleneck-utilization": join(
            "Utilization of the bottleneck link (ratio of link capacity) in the "
            "uncongested and congested workload phases under conventional and "
            "reactive routing. The dashed line marks capacity (ratio 1.0).",
            reading,
        ),
        "cmp-route-timeline": join(
            "Route-change timeline. Top: bottleneck-link utilization (ratio of "
            "link capacity) over time for every trial, with the reactive "
            f"policy's high ({_HIGH_THRESHOLD:g}) and low ({_LOW_THRESHOLD:g}) "
            "thresholds. Bottom: the active route of each reactive trial; "
            "triangles mark route changes. Shaded bands are the workload phases.",
            changes,
            time_reading,
            teardown,
        ),
        "cmp-rule-overhead": join(
            "Forwarding-rule overhead (flow-mod messages, count): rules installed "
            "at start-up and flow-mod installs and removes issued during the "
            "trial, under conventional and reactive routing.",
            reading,
        ),
        "cmp-combined-four-panel": join(
            "Conventional versus reactive routing. (a) Aggregate goodput (Mbit/s) "
            "with the offered rate of each phase. (b) Aggregate packet loss (%). "
            "(c) Mean and P95 probe round-trip time (ms). (d) Bottleneck-link "
            "utilization (ratio of link capacity) over time for every trial, "
            "with workload phases shaded and reactive route changes marked by "
            "triangles.",
            changes,
            reading,
            "In (d) each line is one trial and time is seconds since trial "
            "start, estimated from the first probe timestamp.",
            teardown,
        ),
    }


# ---------------------------------------------------------------------------
# Figure layer (contract section 6)
# ---------------------------------------------------------------------------

_POLICY_COLORS = {POLICY_CONVENTIONAL: _COLOR_CONVENTIONAL, POLICY_REACTIVE: _COLOR_REACTIVE}
_POLICY_HATCHES = {POLICY_CONVENTIONAL: "", POLICY_REACTIVE: "////"}
_TRIAL_LINESTYLES = ("-", "--", ":", "-.")
_BAR_WIDTH = 0.38
_FOOTER_LINE_IN = style.FOOTER_SIZE * 1.3 / 72.0


def _wrap_footer(lines: Sequence[str], width_in: float) -> str:
    # DejaVu Sans averages roughly 0.52 em per character.
    chars = max(40, int((width_in - 0.3) * 72.0 / (style.FOOTER_SIZE * 0.52)))
    return "\n".join(textwrap.fill(line, width=chars) for line in lines)


def _new_figure(
    dataset: ComparisonDataset, size: tuple[float, float], *,
    time_axis: bool = False, bars: bool = True,
):
    """Create a constrained-layout figure with a reserved, wrapped footer band.

    The figure is made taller by the footer height so the plot area keeps
    ``size``; the layout engine is told to stay out of the footer band.
    """
    plt = _pyplot()
    style.apply_style()
    footer = _wrap_footer(_footer_lines(dataset, time_axis=time_axis, bars=bars), size[0])
    footer_in = (footer.count("\n") + 1) * _FOOTER_LINE_IN + 0.14
    height = size[1] + footer_in
    fig = plt.figure(figsize=(size[0], height), layout="constrained")
    fig.get_layout_engine().set(rect=(0.0, footer_in / height, 1.0, 1.0 - footer_in / height))
    fig.text(
        0.02, 0.06 / height, footer,
        ha="left", va="bottom", fontsize=style.FOOTER_SIZE, color=_COLOR_GREY,
        linespacing=1.3,
    )
    return fig


def _finish_axes(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def _trial_marker(index: int) -> str:
    return _TRIAL_MARKER_SHAPES[index % len(_TRIAL_MARKER_SHAPES)]


def _legend_handles(dataset: ComparisonDataset, *, bars: bool = True, extra: Sequence[Any] = ()):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    handles: list[Any] = []
    if bars:
        for pid in POLICY_ORDER:
            handles.append(
                Patch(facecolor=_POLICY_COLORS[pid], edgecolor="black", linewidth=0.6,
                      hatch=_POLICY_HATCHES[pid], label=POLICY_LABELS[pid])
            )
        most = max((len(_policy_trials(dataset, pid)) for pid in POLICY_ORDER), default=0)
        for index in range(most):
            handles.append(
                Line2D([], [], linestyle="none", marker=_trial_marker(index),
                       markerfacecolor="white", markeredgecolor="black", markersize=5,
                       label=f"Trial {index + 1}")
            )
    handles.extend(extra)
    return handles


def _figure_legend(fig, handles: Sequence[Any], ncol: int | None = None) -> None:
    fig.legend(
        handles=list(handles), loc="outside upper center",
        ncol=ncol or min(len(handles), 5), frameon=False,
        fontsize=style.LEGEND_SIZE, handlelength=1.8, columnspacing=1.4,
    )


def _bar_positions(group_index: int, policy_index: int) -> float:
    return group_index + (policy_index - 0.5) * _BAR_WIDTH


def _draw_policy_bar(ax, x: float, values: Sequence[float | None], policy_id: str,
                     *, value_format: str | None = None) -> None:
    """One mean bar with every individual trial value as its own marker."""
    present = [v for v in values if v is not None]
    if not present:
        ax.annotate("n/a", (x, 0.0), xytext=(0, 3), textcoords="offset points",
                    ha="center", va="bottom", fontsize=style.TICK_SIZE, color=_COLOR_GREY)
        return
    mean = sum(present) / len(present)
    ax.bar(x, mean, width=_BAR_WIDTH, color=_POLICY_COLORS[policy_id],
           edgecolor="black", linewidth=0.6, hatch=_POLICY_HATCHES[policy_id], zorder=2)
    count = len(values)
    for index, value in enumerate(values):
        offset = (index - (count - 1) / 2.0) * _BAR_WIDTH * 0.36
        if value is None:
            continue
        ax.plot([x + offset], [value], linestyle="none", marker=_trial_marker(index),
                markerfacecolor="white", markeredgecolor="black", markeredgewidth=0.8,
                markersize=5, zorder=4, clip_on=False)
    missing = [index + 1 for index, value in enumerate(values) if value is None]
    if missing:
        # A missing trial value is never drawn as zero: say so on the bar.
        ax.annotate("n/a: trial " + ", ".join(str(i) for i in missing), (x, max(present)),
                    xytext=(0, 6), textcoords="offset points", ha="center", va="bottom",
                    fontsize=style.TICK_SIZE - 1, color=_COLOR_GREY)
    if value_format is not None:
        ax.annotate(value_format.format(mean), (x, max(present)), xytext=(0, 5),
                    textcoords="offset points", ha="center", va="bottom",
                    fontsize=style.TICK_SIZE)


def _rows_by_key(dataset: ComparisonDataset) -> dict[tuple[str, str, str], dict]:
    return {(r["metric"], r["phase_id"], r["policy_id"]): r for r in metric_rows(dataset)}


def _phase_bar_panel(ax, dataset: ComparisonDataset, metrics: Sequence[tuple[str, str]],
                     ylabel: str) -> float:
    """Grouped bars: one group per (phase, metric), one bar per policy.

    ``metrics`` is a sequence of ``(metric, short label)``.  With a single
    metric the tick label is the phase name; with several, ticks carry the
    short metric label and the phase names sit on a second label row.
    Returns the y-axis upper limit it set.
    """
    rows = _rows_by_key(dataset)
    labels: list[str] = []
    centres: list[float] = []
    highest = 0.0
    group = 0
    for phase_id in style.PHASE_ORDER:
        first = group
        for metric, short in metrics:
            for policy_index, policy_id in enumerate(POLICY_ORDER):
                row = rows[(metric, phase_id, policy_id)]
                _draw_policy_bar(ax, _bar_positions(group, policy_index), row["values"], policy_id)
                highest = max([highest] + [v for v in row["values"] if v is not None])
            labels.append(short or PHASE_LABELS[phase_id])
            group += 1
        centres.append((first + group - 1) / 2.0)
    ax.set_xticks(range(group))
    ax.set_xticklabels(labels)
    ax.set_xlim(-0.6, group - 0.4)
    if len(metrics) > 1:
        phase_axis = ax.secondary_xaxis(-0.11)
        phase_axis.set_xticks(centres)
        phase_axis.set_xticklabels([PHASE_LABELS[p] for p in style.PHASE_ORDER])
        phase_axis.tick_params(axis="x", length=0)
        phase_axis.spines["bottom"].set_visible(False)
    top = highest * 1.12 if highest > 0 else 1.0
    ax.set_ylabel(ylabel)
    ax.set_ylim(0.0, top)
    ax.tick_params(axis="x", length=0)
    _finish_axes(ax)
    return top


def _draw_offered_rate(ax, dataset: ComparisonDataset) -> Any:
    """Offered rate of each phase as a short horizontal reference mark."""
    rows = _rows_by_key(dataset)
    handle = None
    for group, phase_id in enumerate(style.PHASE_ORDER):
        values = [
            v for pid in POLICY_ORDER
            for v in rows[("offered_rate", phase_id, pid)]["values"] if v is not None
        ]
        for value in sorted(set(values)):
            (handle,) = ax.plot(
                [group - _BAR_WIDTH * 1.15, group + _BAR_WIDTH * 1.15], [value, value],
                color="black", linewidth=1.2, linestyle=(0, (4, 2)), zorder=3,
                label="Offered rate",
            )
            ax.set_ylim(top=max(ax.get_ylim()[1], value * 1.08))
    return handle


def _set_title(fig, title: str | None) -> None:
    if title:
        fig.suptitle(title, fontsize=style.TITLE_SIZE)


def figure_cmp_goodput(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """Aggregate goodput per phase and policy, with the offered rate marked."""
    fig = _new_figure(dataset, _FIGSIZE_SINGLE)
    ax = fig.subplots()
    _phase_bar_panel(ax, dataset, [("goodput", "")], "Aggregate goodput (Mbit/s)")
    offered = _draw_offered_rate(ax, dataset)
    ax.set_xlabel("Workload phase")
    _figure_legend(fig, _legend_handles(dataset, extra=[offered] if offered else []))
    _set_title(fig, title)
    return fig


def figure_cmp_packet_loss(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """Aggregate packet loss per phase and policy."""
    fig = _new_figure(dataset, _FIGSIZE_SINGLE)
    ax = fig.subplots()
    _phase_bar_panel(ax, dataset, [("packet_loss", "")], "Aggregate packet loss (%)")
    ax.set_xlabel("Workload phase")
    _figure_legend(fig, _legend_handles(dataset))
    _set_title(fig, title)
    return fig


def figure_cmp_rtt(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """Mean and P95 probe RTT per phase and policy (shared y axis)."""
    fig = _new_figure(dataset, _FIGSIZE_SINGLE)
    axes = fig.subplots(1, 2, sharey=True)
    tops = []
    for ax, (metric, label) in zip(axes, (("rtt_mean", "Mean RTT"), ("rtt_p95", "P95 RTT"))):
        tops.append(_phase_bar_panel(ax, dataset, [(metric, "")], "Probe RTT (ms)"))
        ax.set_title(label, fontsize=style.LABEL_SIZE, loc="left")
        ax.set_xlabel("Workload phase")
    axes[0].set_ylim(0.0, max(tops))  # shared axis: both panels on one scale
    axes[1].set_ylabel("")
    _figure_legend(fig, _legend_handles(dataset))
    _set_title(fig, title)
    return fig


def figure_cmp_bottleneck_utilization(
    dataset: ComparisonDataset, *, title: str | None = None
) -> "Figure":
    """Bottleneck-link utilization per phase and policy, with the capacity line."""
    fig = _new_figure(dataset, _FIGSIZE_SINGLE)
    ax = fig.subplots()
    link = _all_trials(dataset)[0].bottleneck_link_id
    _phase_bar_panel(
        ax, dataset, [("bottleneck_utilization", "")],
        f"Bottleneck utilization, link {link} (ratio of capacity)",
    )
    capacity = ax.axhline(1.0, color="black", linewidth=1.0, linestyle="--", zorder=3,
                          label="Capacity (1.0)")
    ax.set_ylim(top=max(ax.get_ylim()[1], 1.12))
    ax.set_xlabel("Workload phase")
    _figure_legend(fig, _legend_handles(dataset, extra=[capacity]))
    _set_title(fig, title)
    return fig


# -- time-axis helpers --------------------------------------------------------


def _shade_phases(ax, trial: TrialArtifacts, *, labels: bool, suffix: str = " phase") -> None:
    for index, window in enumerate(trial.phase_windows):
        ax.axvspan(window.start_s, window.end_s,
                   color=_PHASE_SHADE_UNCONG if index % 2 == 0 else _PHASE_SHADE_CONG,
                   zorder=0, linewidth=0)
        if labels:
            ax.text((window.start_s + window.end_s) / 2.0, 1.0,
                    PHASE_LABELS.get(window.phase_id, window.phase_id) + suffix,
                    transform=ax.get_xaxis_transform(), ha="center", va="bottom",
                    fontsize=style.TICK_SIZE, color=_COLOR_GREY)


def _draw_utilization_series(
    ax, dataset: ComparisonDataset, *, change_markers: bool, phase_suffix: str = " phase"
) -> list[Any]:
    """Bottleneck utilization over time for every trial; returns legend handles."""
    from matplotlib.lines import Line2D

    reference = _all_trials(dataset)[0]
    _shade_phases(ax, reference, labels=True, suffix=phase_suffix)
    top = 1.0
    handles: list[Any] = []
    for policy_id in POLICY_ORDER:
        for index, trial in enumerate(_policy_trials(dataset, policy_id)):
            xs = [s.elapsed_s for s in trial.bottleneck_utilization]
            ys = [s.utilization_ratio for s in trial.bottleneck_utilization]
            if ys:
                top = max(top, max(ys))
            style_ = _TRIAL_LINESTYLES[index % len(_TRIAL_LINESTYLES)]
            ax.plot(xs, ys, color=_POLICY_COLORS[policy_id], linestyle=style_,
                    linewidth=1.3, zorder=3)
            handles.append(Line2D([], [], color=_POLICY_COLORS[policy_id], linestyle=style_,
                                  linewidth=1.3,
                                  label=f"{POLICY_LABELS[policy_id]}, trial {index + 1}"))
    ax.axhline(_HIGH_THRESHOLD, color=_COLOR_GREY, linewidth=0.9, linestyle="--", zorder=2)
    ax.axhline(_LOW_THRESHOLD, color=_COLOR_GREY, linewidth=0.9, linestyle=":", zorder=2)
    handles.append(Line2D([], [], color=_COLOR_GREY, linewidth=0.9, linestyle="--",
                          label=f"High threshold ({_HIGH_THRESHOLD:g})"))
    handles.append(Line2D([], [], color=_COLOR_GREY, linewidth=0.9, linestyle=":",
                          label=f"Low threshold ({_LOW_THRESHOLD:g})"))
    ax.set_ylim(0.0, top * 1.08)
    if change_markers:
        drawn = False
        for index, trial in enumerate(_policy_trials(dataset, POLICY_REACTIVE)):
            for change in trial.route_changes:
                ax.plot([change.elapsed_s], [top * 1.03], linestyle="none",
                        marker="v", markersize=5, markeredgecolor="black",
                        markeredgewidth=0.6,
                        markerfacecolor=_COLOR_REACTIVE if index % 2 == 0 else "white",
                        zorder=5, clip_on=False)
                drawn = True
        if drawn:
            handles.append(Line2D([], [], linestyle="none", marker="v", markersize=5,
                                  markerfacecolor=_COLOR_REACTIVE, markeredgecolor="black",
                                  label="Reactive route change"))
    ax.set_xlim(0.0, reference.trial_duration_s)
    ax.set_ylabel("Bottleneck utilization\n(ratio of capacity)")
    _finish_axes(ax)
    return handles


def _route_text(route: Sequence[str]) -> str:
    inner = list(route[1:-1]) if len(route) > 2 else list(route)
    return "–".join(inner)


def figure_cmp_route_timeline(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """Utilization over time for every trial, and the active route of each
    reactive trial (one row per trial), over elapsed time since trial start."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    reactive = _policy_trials(dataset, POLICY_REACTIVE)
    rows = max(len(reactive), 1)
    fig = _new_figure(
        dataset, (_FIGSIZE_SINGLE[0], 3.6 + 0.42 * rows), time_axis=True, bars=False
    )
    ax_util, ax_route = fig.subplots(
        2, 1, sharex=True, height_ratios=[3.0, 0.55 * rows + 0.35]
    )
    handles = _draw_utilization_series(ax_util, dataset, change_markers=False)

    reference = _all_trials(dataset)[0]
    _shade_phases(ax_route, reference, labels=False)
    routes: list[tuple[str, ...]] = []
    for trial in reactive:
        for segment in trial.route_segments:
            if segment.route not in routes:
                routes.append(segment.route)
    palette = (_ROUTE_COLOR_DEFAULT, _ROUTE_COLOR_ALTERNATE, "#009E73", "#CC79A7")
    hatches = ("", "////", "....", "xxxx")
    for row, trial in enumerate(reactive):
        for segment in trial.route_segments:
            which = routes.index(segment.route)
            ax_route.broken_barh(
                [(segment.start_s, segment.end_s - segment.start_s)], (row - 0.32, 0.64),
                facecolors=palette[which % len(palette)], edgecolors="black",
                linewidth=0.5, hatch=hatches[which % len(hatches)], zorder=2,
            )
        for change in trial.route_changes:
            ax_route.plot([change.elapsed_s], [row + 0.32], linestyle="none", marker="v",
                          markersize=5, markerfacecolor="black", markeredgecolor="black",
                          zorder=4, clip_on=False)
    if not reactive:
        ax_route.text(0.5, 0.5, "no reactive trial", transform=ax_route.transAxes,
                      ha="center", va="center", color=_COLOR_GREY)
    ax_route.set_yticks(range(len(reactive)))
    ax_route.set_yticklabels([t.run_id for t in reactive])
    ax_route.set_ylim(rows - 0.35, -0.75)
    ax_route.set_ylabel("Active route")
    ax_route.set_xlabel("Elapsed time since trial start (s)")
    ax_route.grid(False)
    ax_route.tick_params(axis="y", length=0)
    _finish_axes(ax_route)

    default = reactive[0].expected_route if reactive else ()
    for which, route in enumerate(routes):
        role = "default" if tuple(route) == tuple(default) else "alternate"
        handles.append(Patch(facecolor=palette[which % len(palette)], edgecolor="black",
                             linewidth=0.5, hatch=hatches[which % len(hatches)],
                             label=f"Route {_route_text(route)} ({role})"))
    if any(t.route_changes for t in reactive):
        handles.append(Line2D([], [], linestyle="none", marker="v", markersize=5,
                              markerfacecolor="black", markeredgecolor="black",
                              label="Route change"))
    _figure_legend(fig, handles, ncol=3)
    _set_title(fig, title)
    return fig


def figure_cmp_rule_overhead(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """Forwarding-rule overhead: start-up rules and mid-trial flow-mods per policy."""
    from matplotlib.ticker import MaxNLocator

    categories = (
        ("initial_rules_installed", "Initial rules\ninstalled"),
        ("mid_trial_installs", "Mid-trial\ninstalls"),
        ("mid_trial_removes", "Mid-trial\nremoves"),
    )
    fig = _new_figure(dataset, _FIGSIZE_SINGLE)
    ax = fig.subplots()
    for group, (field, _label) in enumerate(categories):
        for policy_index, policy_id in enumerate(POLICY_ORDER):
            values = [float(getattr(t.rule_overhead, field))
                      for t in _policy_trials(dataset, policy_id)]
            x = _bar_positions(group, policy_index)
            if values and not any(values):
                # A zero-height bar is invisible: keep its markers and label.
                ax.bar(x, 0.0, width=_BAR_WIDTH, color=_POLICY_COLORS[policy_id],
                       edgecolor="black", linewidth=0.6, zorder=2)
            _draw_policy_bar(ax, x, values, policy_id, value_format="{:g}")
    ax.set_xticks(range(len(categories)))
    ax.set_xticklabels([label for _field, label in categories])
    ax.set_xlim(-0.6, len(categories) - 0.4)
    ax.set_ylabel("Flow-mod messages (count)")
    highest = max(
        [1.0] + [float(getattr(t.rule_overhead, field))
                 for field, _label in categories for t in _all_trials(dataset)]
    )
    ax.set_ylim(0.0, highest * 1.15)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.tick_params(axis="x", length=0)
    _finish_axes(ax)
    _figure_legend(fig, _legend_handles(dataset))
    _set_title(fig, title)
    return fig


def figure_cmp_combined(dataset: ComparisonDataset, *, title: str | None = None) -> "Figure":
    """2x2 research figure: (a) goodput, (b) loss, (c) RTT, (d) utilization over time."""
    fig = _new_figure(dataset, (_FIGSIZE_COMBINED[0], _FIGSIZE_COMBINED[1] + 0.5), time_axis=True)
    (ax_a, ax_b), (ax_c, ax_d) = fig.subplots(2, 2)

    _phase_bar_panel(ax_a, dataset, [("goodput", "")], "Goodput (Mbit/s)")
    offered = _draw_offered_rate(ax_a, dataset)
    _phase_bar_panel(ax_b, dataset, [("packet_loss", "")], "Packet loss (%)")
    _phase_bar_panel(ax_c, dataset, [("rtt_mean", "Mean"), ("rtt_p95", "P95")], "Probe RTT (ms)")
    series = _draw_utilization_series(ax_d, dataset, change_markers=True, phase_suffix="")
    ax_d.set_xlabel("Elapsed time since trial start (s)")

    for ax, letter, name in (
        (ax_a, "a", "Goodput"), (ax_b, "b", "Packet loss"),
        (ax_c, "c", "Probe RTT"), (ax_d, "d", "Bottleneck utilization over time"),
    ):
        ax.set_title(f"({letter}) {name}", loc="left", fontsize=style.LABEL_SIZE,
                     fontweight="bold", pad=16 if ax is ax_d else 6)

    handles = _legend_handles(dataset, extra=[offered] if offered else [])
    _figure_legend(fig, handles + series, ncol=4)
    _set_title(fig, title)
    return fig


# ---------------------------------------------------------------------------
# Rendering (contract section 6.5)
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
            # Override rcParams "tight" so saved PNG width matches the
            # intended figure size (contract F2): pass bbox_inches=None.
            save_kwargs["bbox_inches"] = None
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
                "execution_verified_source": trial.execution_verified_source,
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
