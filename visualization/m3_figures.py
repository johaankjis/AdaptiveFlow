"""M3 reactive-routing figures: policy comparison, timeline, flowchart.

This module extends the M2C visualization package with the M3 figures:

* :func:`figure_policy_comparison` — conventional vs reactive goodput/loss/
  RTT side-by-side bars.
* :func:`figure_route_change_timeline` — horizontal timeline of route
  changes recorded in a ``mapleleaf.decision-log-v1`` decision log.
* :func:`figure_decision_flowchart` — deterministic flowchart of the
  reactive decision logic.

Only ``mapleleaf.decision-log-v1`` records are consumed, and every record
is validated (:func:`validate_decision_record`) before it reaches a
figure: invalid records are rejected with a clear
:class:`~visualization.data.VisualizationInputError` — data is never
fabricated.  The validation and view-model code in this module is
standard-library only; matplotlib is imported lazily inside the figure
builders so the package remains importable without it.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from mapleleaf.metrics import PHASE_IDS

from . import style
from .data import TrialViewModel, VisualizationInputError, build_view_models

if TYPE_CHECKING:  # matplotlib is imported lazily at runtime.
    from matplotlib.figure import Figure

__all__ = [
    "DecisionViewModel",
    "validate_decision_record",
    "build_decision_view_models",
    "read_decision_log",
    "figure_policy_comparison",
    "figure_route_change_timeline",
    "figure_decision_flowchart",
    "generate_m3_figures",
    "M3_FIGURE_NAMES",
]

#: Schema id every decision-log record must carry.
DECISION_SCHEMA = "mapleleaf.decision-log-v1"

#: Allowed values of the ``action`` field.
ACTIONS = ("keep-route", "switch-route")

#: Output base names of the new M3 figures.
M3_FIGURE_NAMES = ("policy-comparison", "route-change-timeline", "decision-flowchart")

_LIVE_MODE = "live-mininet"
_BPS_PER_MBIT = 1_000_000.0


# ---------------------------------------------------------------------------
# Validation and view models (standard library only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DecisionViewModel:
    """View model over one ``mapleleaf.decision-log-v1`` record."""

    record_index: int
    policy_id: str
    timestamp_s: float
    monotonic_s: float
    action: str
    route: tuple[str, ...]
    previous_route: tuple[str, ...]
    trigger_link_id: str | None
    trigger_utilization: float | None
    high_threshold: float
    low_threshold: float
    decision_latency_s: float
    reason: str

    @property
    def is_route_change(self) -> bool:
        return self.action == "switch-route"


def _field(record: Mapping[str, Any], key: str, index: int) -> Any:
    if key not in record:
        raise VisualizationInputError(
            f"decision record #{index}: missing required field {key!r}"
        )
    return record[key]


def _string_field(record: Mapping[str, Any], key: str, index: int) -> str:
    value = _field(record, key, index)
    if not isinstance(value, str) or not value:
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be a non-empty "
            f"string, got {value!r}"
        )
    return value


def _number_field(
    record: Mapping[str, Any], key: str, index: int, *, minimum: float | None = None
) -> float:
    value = _field(record, key, index)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be a number, "
            f"got {value!r}"
        )
    value = float(value)
    if not math.isfinite(value):
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be finite, "
            f"got {value!r}"
        )
    if minimum is not None and value < minimum:
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be >= {minimum}, "
            f"got {value!r}"
        )
    return value


def _route_field(record: Mapping[str, Any], key: str, index: int) -> tuple[str, ...]:
    value = _field(record, key, index)
    if not isinstance(value, list) or not value:
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be a non-empty "
            f"list of node ids, got {value!r}"
        )
    for node in value:
        if not isinstance(node, str) or not node:
            raise VisualizationInputError(
                f"decision record #{index}: field {key!r} must contain "
                f"non-empty node id strings, got {node!r}"
            )
    return tuple(value)


def _optional_str(record: Mapping[str, Any], key: str, index: int) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise VisualizationInputError(
            f"decision record #{index}: field {key!r} must be a non-empty "
            f"string or null, got {value!r}"
        )
    return value


def _optional_number(
    record: Mapping[str, Any], key: str, index: int, *, minimum: float | None = None
) -> float | None:
    value = record.get(key)
    if value is None:
        return None
    return _number_field(record, key, index, minimum=minimum)


def validate_decision_record(record: Any, index: int = 1) -> DecisionViewModel:
    """Validate one decision-log record against the M3 contract.

    Raises :class:`VisualizationInputError` with the record index when the
    record does not conform to the ``mapleleaf.decision-log-v1`` structure
    documented in ``docs/m3-interface-contracts.md``.
    """
    if not isinstance(record, Mapping):
        raise VisualizationInputError(
            f"decision record #{index}: expected a JSON object (mapping), "
            f"got {type(record).__name__}"
        )
    schema = record.get("schema")
    if schema != DECISION_SCHEMA:
        raise VisualizationInputError(
            f"decision record #{index}: schema must be {DECISION_SCHEMA!r}, "
            f"got {schema!r}"
        )
    action = _string_field(record, "action", index)
    if action not in ACTIONS:
        raise VisualizationInputError(
            f"decision record #{index}: action must be one of "
            f"{'/'.join(ACTIONS)}, got {action!r}"
        )
    high = _number_field(record, "high_threshold", index)
    low = _number_field(record, "low_threshold", index)
    if not low < high:
        raise VisualizationInputError(
            f"decision record #{index}: low_threshold ({low}) must be "
            f"strictly below high_threshold ({high})"
        )
    trigger_link_id = _optional_str(record, "trigger_link_id", index)
    trigger_utilization = _optional_number(
        record, "trigger_utilization", index, minimum=0.0
    )
    if action == "switch-route" and (trigger_link_id is None or trigger_utilization is None):
        raise VisualizationInputError(
            f"decision record #{index}: a switch-route decision requires "
            f"both trigger_link_id and trigger_utilization"
        )
    return DecisionViewModel(
        record_index=index,
        policy_id=_string_field(record, "policy_id", index),
        timestamp_s=_number_field(record, "timestamp_s", index),
        monotonic_s=_number_field(record, "monotonic_s", index, minimum=0.0),
        action=action,
        route=_route_field(record, "route", index),
        previous_route=_route_field(record, "previous_route", index),
        trigger_link_id=trigger_link_id,
        trigger_utilization=trigger_utilization,
        high_threshold=high,
        low_threshold=low,
        decision_latency_s=_number_field(
            record, "decision_latency_s", index, minimum=0.0
        ),
        reason=_string_field(record, "reason", index),
    )


def build_decision_view_models(
    records: Sequence[Mapping[str, Any]],
) -> list[DecisionViewModel]:
    """Validate every record and return view models sorted by time.

    Raises :class:`VisualizationInputError` naming the offending record
    when any record fails validation.
    """
    view_models = [
        validate_decision_record(record, index)
        for index, record in enumerate(records, start=1)
    ]
    view_models.sort(key=lambda vm: (vm.monotonic_s, vm.record_index))
    return view_models


def read_decision_log(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Read a JSONL decision log into a list of raw record mappings.

    Raises :class:`VisualizationInputError` when the file cannot be read
    or a line is not valid JSON.  Record-level validation happens in
    :func:`build_decision_view_models`.
    """
    path_text = os.fspath(path)
    try:
        text = Path(path_text).read_text(encoding="utf-8")
    except OSError as error:
        raise VisualizationInputError(
            f"cannot read decision log {path_text!r}: {error}"
        ) from error
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise VisualizationInputError(
                f"decision log {path_text!r} line {line_number} is not "
                f"valid JSON: {error}"
            ) from error
        records.append(record)
    return records


# ---------------------------------------------------------------------------
# Figure builders (matplotlib imported lazily)
# ---------------------------------------------------------------------------


def _pyplot():
    """Import matplotlib.pyplot lazily and apply the shared style."""
    from .figures import _pyplot as m2c_pyplot

    return m2c_pyplot()


def _mean(values: Sequence[float | None]) -> float:
    real = [v for v in values if v is not None]
    if not real:
        return float("nan")
    return sum(real) / len(real)


def _require_view_models(
    view_models: Sequence[TrialViewModel], label: str
) -> list[TrialViewModel]:
    models = list(view_models)
    if not models:
        raise VisualizationInputError(
            f"at least one {label} trial view model is required to build "
            f"the policy-comparison figure"
        )
    return models


def _per_phase_series(
    view_models: Sequence[TrialViewModel], attribute: str
) -> dict[str, float]:
    """Per-phase mean of a ``PhaseViewModel`` attribute across trials."""
    return {
        phase_id: _mean(
            [
                getattr(vm.phases[phase_id], attribute)
                for vm in view_models
                if phase_id in vm.phases
            ]
        )
        for phase_id in PHASE_IDS
    }


def _distinct(values: Sequence[str]) -> str:
    return "/".join(sorted(set(values)))


def _comparison_footer(
    baseline: Sequence[TrialViewModel],
    reactive: Sequence[TrialViewModel],
    *,
    synthetic: bool,
) -> str:
    """Shared footer for the policy-comparison figure."""
    policies = (
        f"{_distinct([vm.policy_id for vm in baseline])} vs "
        f"{_distinct([vm.policy_id for vm in reactive])}"
    )
    trials = f"N={len(baseline)} baseline + {len(reactive)} reactive trial"
    trials += "s" if len(baseline) + len(reactive) != 2 else ""
    parts = [
        f"policies: {policies}",
        f"trials: {trials}",
        "no statistical inference",
    ]
    text = " | ".join(parts)
    if synthetic:
        text += f"\n{style.CAVEAT_TEXT}"
    return text


def _timeline_footer(
    view_models: Sequence[DecisionViewModel], *, synthetic: bool
) -> str:
    switches = sum(1 for vm in view_models if vm.is_route_change)
    keeps = len(view_models) - switches
    parts = [
        f"policy: {_distinct([vm.policy_id for vm in view_models])}",
        f"N={len(view_models)} decisions "
        f"({switches} switch-route, {keeps} keep-route)",
        "no statistical inference",
    ]
    text = " | ".join(parts)
    if synthetic:
        text += f"\n{style.CAVEAT_TEXT}"
    return text


def _add_footer(fig, text: str) -> None:
    fig.text(0.5, 0.005, text, ha="center", va="bottom", fontsize=style.FOOTER_SIZE)


def _bar_value_label(ax, x: float, value: float, fmt: str) -> None:
    if not math.isnan(value):
        ax.text(x, value, format(value, fmt), ha="center", va="bottom",
                fontsize=style.TICK_SIZE)


def figure_policy_comparison(
    baseline_vms: Sequence[TrialViewModel],
    reactive_vms: Sequence[TrialViewModel],
    *,
    synthetic: bool = False,
    title: str | None = None,
) -> "Figure":
    """Goodput/loss/RTT side-by-side bars: conventional vs reactive.

    Baseline (conventional) trials are drawn in the M2C blue
    (:data:`style.CONVENTIONAL_COLOR`), reactive trials in orange
    (:data:`style.REACTIVE_COLOR`).
    """
    plt = _pyplot()
    baseline = _require_view_models(baseline_vms, "baseline")
    reactive = _require_view_models(reactive_vms, "reactive")

    series = {
        attribute: (
            _per_phase_series(baseline, attribute),
            _per_phase_series(reactive, attribute),
        )
        for attribute in ("goodput_bps", "loss_pct", "rtt_avg_ms")
    }

    fig, axes = plt.subplots(1, 3, figsize=(12.0, 4.6), sharex=True)
    panels = (
        ("Goodput per phase (Mbit/s)", "goodput_bps", _BPS_PER_MBIT, ".1f", "Rate (Mbit/s)"),
        ("Aggregate packet loss per phase (%)", "loss_pct", 1.0, ".2f", "Packet loss (%)"),
        ("Mean probe RTT per phase (ms)", "rtt_avg_ms", 1.0, ".1f", "RTT (ms)"),
    )
    width = 0.36
    for ax, (panel_title, attribute, scale, fmt, ylabel) in zip(axes, panels):
        baseline_series, reactive_series = series[attribute]
        for i, phase_id in enumerate(PHASE_IDS):
            b_value = baseline_series[phase_id] / scale
            r_value = reactive_series[phase_id] / scale
            if not math.isnan(b_value):
                ax.bar(i - width / 2, b_value, width,
                       color=style.CONVENTIONAL_COLOR,
                       label="conventional" if i == 0 else None)
                _bar_value_label(ax, i - width / 2, b_value, fmt)
            if not math.isnan(r_value):
                ax.bar(i + width / 2, r_value, width,
                       color=style.REACTIVE_COLOR,
                       label="reactive" if i == 0 else None)
                _bar_value_label(ax, i + width / 2, r_value, fmt)
        ax.set_title(panel_title, fontsize=style.LABEL_SIZE)
        ax.set_ylabel(ylabel)
        ax.set_xticks(range(len(PHASE_IDS)))
        ax.set_xticklabels(PHASE_IDS)
        ax.set_xlabel("Phase")
    axes[0].legend(loc="upper left", framealpha=0.9)
    fig.suptitle(title or "Conventional vs reactive routing policy")
    _add_footer(fig, _comparison_footer(baseline, reactive, synthetic=synthetic))
    return fig


def _route_str(route: tuple[str, ...]) -> str:
    return "-".join(route)


def figure_route_change_timeline(
    decision_records: Sequence[Mapping[str, Any]],
    *,
    synthetic: bool = False,
    title: str | None = None,
) -> "Figure":
    """Horizontal timeline of route changes from a validated decision log.

    The x axis is monotonic seconds; every ``switch-route`` decision is a
    marker annotated with the from->to route and the trigger link plus
    utilization.  A decision log with zero route changes still renders
    (with an explanatory note).
    """
    plt = _pyplot()
    view_models = build_decision_view_models(decision_records)
    switches = [vm for vm in view_models if vm.is_route_change]

    fig, ax = plt.subplots(figsize=(8.0, 3.4))
    if view_models:
        x_min = min(0.0, min(vm.monotonic_s for vm in view_models))
        x_max = max(vm.monotonic_s for vm in view_models)
    else:
        x_min, x_max = 0.0, 1.0
    if x_max <= x_min:
        x_max = x_min + 1.0
    pad = (x_max - x_min) * 0.06
    ax.set_xlim(x_min - pad, x_max + pad)

    # Timeline axis.
    ax.axhline(0.0, color="#7f7f7f", linewidth=1.5, zorder=1)

    # Keep-route decisions as small gray ticks for context.
    keeps = [vm for vm in view_models if not vm.is_route_change]
    if keeps:
        ax.scatter(
            [vm.monotonic_s for vm in keeps], [0.0] * len(keeps),
            marker="|", s=90, color="#7f7f7f", zorder=2,
            label="keep-route decision" if not switches else None,
        )
    if switches:
        ax.scatter(
            [vm.monotonic_s for vm in switches], [0.0] * len(switches),
            marker="v", s=110, color=style.REACTIVE_COLOR, zorder=3,
            label="switch-route decision",
        )
    # Annotate every route change with from->to route and trigger.
    for i, vm in enumerate(switches):
        lines = [
            f"{_route_str(vm.previous_route)} -> {_route_str(vm.route)}"
        ]
        if vm.trigger_link_id is None or vm.trigger_utilization is None:
            lines.append("no trigger link")
        else:
            lines.append(f"trigger {vm.trigger_link_id} @ {vm.trigger_utilization:.2f}")
        ax.annotate(
            "\n".join(lines),
            xy=(vm.monotonic_s, 0.0),
            xytext=(vm.monotonic_s, 0.55 if i % 2 == 0 else -0.85),
            ha="center",
            fontsize=style.FOOTER_SIZE,
            arrowprops={"arrowstyle": "->", "color": "#7f7f7f", "linewidth": 0.8},
            zorder=4,
        )
    if not switches:
        note = (
            "no route changes recorded"
            if view_models
            else "no decisions recorded"
        )
        ax.text((x_min + x_max) / 2.0, 0.35, note, ha="center", va="bottom",
                fontsize=style.LABEL_SIZE, color="#7f7f7f")
    if view_models or switches:
        ax.legend(loc="upper left", framealpha=0.9)

    ax.set_ylim(-1.6, 1.6)
    ax.set_yticks([])
    ax.set_xlabel("monotonic time (s)")
    ax.set_title(title or "Reactive policy route-change timeline")
    _add_footer(fig, _timeline_footer(view_models, synthetic=synthetic))
    return fig


def figure_decision_flowchart(title: str | None = None) -> "Figure":
    """Deterministic flowchart of the reactive decision logic.

    Drawn with matplotlib patches only (no networkx): sample -> threshold
    test -> hysteresis -> decision (switch-route | keep-route).
    """
    plt = _pyplot()
    from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Polygon

    fig, ax = plt.subplots(figsize=(8.0, 5.0))
    ax.set_xlim(0, 10)
    ax.set_ylim(-0.4, 10)
    ax.set_axis_off()

    def box(x, y, w, h, text, edge=style.CONVENTIONAL_COLOR):
        ax.add_patch(
            FancyBboxPatch(
                (x - w / 2, y - h / 2), w, h,
                boxstyle="round,pad=0.12",
                facecolor="#ffffff", edgecolor=edge, linewidth=1.6,
            )
        )
        ax.text(x, y, text, ha="center", va="center", fontsize=style.TICK_SIZE)

    def arrow(x1, y1, x2, y2, label=None, label_offset=(0.0, 0.15)):
        ax.add_patch(
            FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="->",
                            mutation_scale=16, linewidth=1.4,
                            color="#333333")
        )
        if label:
            ax.text((x1 + x2) / 2 + label_offset[0],
                    (y1 + y2) / 2 + label_offset[1], label,
                    ha="center", va="bottom", fontsize=style.FOOTER_SIZE)

    box(5, 8.8, 5.6, 1.1, "Sample: latest per-link utilization\n(reactive-congestion-v1)")
    box(5, 6.6, 5.6, 1.1, "Threshold test:\nactive-route utilization > high?")
    box(5, 4.4, 5.6, 1.3, "Hysteresis:\nalternate below low and\nmin dwell elapsed?")
    # Decision diamond.
    diamond = Polygon(
        [(5, 3.0), (7.0, 2.0), (5, 1.0), (3.0, 2.0)],
        closed=True, facecolor="#ffffff",
        edgecolor=style.CONVENTIONAL_COLOR, linewidth=1.6,
    )
    ax.add_patch(diamond)
    ax.text(5, 2.0, "Decision", ha="center", va="center",
            fontsize=style.TICK_SIZE)
    arrow(5, 8.25, 5, 7.15)
    arrow(5, 6.05, 5, 5.05)
    arrow(5, 3.75, 5, 3.0)
    box(1.9, 0.6, 3.0, 0.9, "switch-route", edge=style.REACTIVE_COLOR)
    box(8.1, 0.6, 3.0, 0.9, "keep-route", edge="#7f7f7f")
    arrow(3.2, 1.75, 2.4, 1.05, "utilization high", (-0.9, 0.0))
    arrow(6.8, 1.75, 7.6, 1.05, "otherwise", (0.8, 0.0))
    ax.set_title(title or "Reactive decision logic (deterministic, no prediction)")
    _add_footer(
        fig,
        "Deterministic decision flow of the reactive-congestion-v1 policy: "
        "a pure function of topology, latest samples, and internal state — "
        "no randomness, no forecasting.",
    )
    return fig


# ---------------------------------------------------------------------------
# Rendering pipeline
# ---------------------------------------------------------------------------


def generate_m3_figures(
    baseline_summaries: Sequence[Mapping[str, Any]] | None = None,
    reactive_summaries: Sequence[Mapping[str, Any]] | None = None,
    decision_records: Sequence[Mapping[str, Any]] | None = None,
    output_dir: str | os.PathLike[str] = ".",
    formats: Sequence[str] = ("pdf", "svg", "png"),
    *,
    synthetic: bool | None = None,
) -> list[str]:
    """Render the three M3 figures for the inputs that are available.

    ``policy-comparison`` requires both the baseline and reactive summary
    sets; ``route-change-timeline`` requires decision records; the
    ``decision-flowchart`` is always emitted when any M3 input is given.
    Returns the list of written file paths.  PNG output is written at
    ``visualization.style.SAVE_DPI`` (>= 300 dpi).
    """
    figures: dict[str, "Figure"] = {}
    baseline = list(baseline_summaries) if baseline_summaries else []
    reactive = list(reactive_summaries) if reactive_summaries else []
    derived_synthetic = False
    if baseline and reactive:
        baseline_vms = build_view_models(baseline)
        reactive_vms = build_view_models(reactive)
        if synthetic is None:
            derived_synthetic = any(
                vm.execution_mode != _LIVE_MODE
                for vm in baseline_vms + reactive_vms
            )
        figures["policy-comparison"] = figure_policy_comparison(
            baseline_vms, reactive_vms,
            synthetic=synthetic if synthetic is not None else derived_synthetic,
        )
    if decision_records is not None:
        # Decision records carry no execution mode: the caveat follows the
        # summaries when they are available.
        timeline_synthetic = synthetic if synthetic is not None else derived_synthetic
        figures["route-change-timeline"] = figure_route_change_timeline(
            list(decision_records), synthetic=timeline_synthetic
        )
    if not figures:
        raise VisualizationInputError(
            "generate_m3_figures requires baseline summaries, reactive "
            "summaries, or decision records"
        )
    figures.setdefault("decision-flowchart", figure_decision_flowchart())

    from pathlib import Path

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    import matplotlib.pyplot as plt

    for name, figure in figures.items():
        for fmt in formats:
            path = output_path / f"{name}.{fmt}"
            save_kwargs: dict[str, Any] = {"format": fmt}
            if fmt == "png":
                save_kwargs["dpi"] = max(style.SAVE_DPI, 300)
            figure.savefig(os.fspath(path), **save_kwargs)
            written.append(str(path))
        plt.close(figure)
    return written
