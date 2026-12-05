"""Trial-summary loading and pure-Python view models for M2C figures.

This module is standard-library only (like ``mapleleaf.metrics``): it never
imports matplotlib or networkx.  It turns ``mapleleaf.summary-v1`` documents
into small immutable view models that the figure builders consume, and
provides :func:`load_trial_summary` for validated JSON loading with clear
:class:`VisualizationInputError` failures.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, Union

from mapleleaf.metrics import (
    PHASE_IDS,
    SummaryValidationError,
    validate_summary,
)

__all__ = [
    "VisualizationInputError",
    "PhaseViewModel",
    "TrialViewModel",
    "ViewModel",
    "load_trial_summary",
    "build_view_models",
    "validation_issues",
]


class VisualizationInputError(ValueError):
    """A visualization input (summary/topology) is missing, malformed, or
    fails ``mapleleaf.summary-v1`` validation."""


@dataclass(frozen=True)
class PhaseViewModel:
    """Per-phase aggregate measurements extracted from one trial summary."""

    phase_id: str
    offered_rate_bps: int
    goodput_bps: float | None
    loss_pct: float | None
    rtt_avg_ms: float | None
    rtt_p95_ms: float | None
    bottleneck_utilization_ratio: float | None


@dataclass(frozen=True)
class TrialViewModel:
    """View model over one ``mapleleaf.summary-v1`` document.

    ``phases`` maps each phase id in ``mapleleaf.metrics.PHASE_IDS`` to a
    :class:`PhaseViewModel` with the phase aggregates needed by the M2C
    baseline figures.
    """

    run_id: str
    experiment_id: str
    trial_index: int
    seed: int
    policy_id: str
    execution_mode: str
    topology_id: str
    bottleneck_link_id: str
    phases: Mapping[str, PhaseViewModel]


#: Short alias used in the M2C shared API contract.
ViewModel = TrialViewModel


def load_trial_summary(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load and validate a trial summary JSON file.

    Raises :class:`VisualizationInputError` with a clear message when the
    file cannot be read, is not valid JSON, or fails
    ``mapleleaf.summary-v1`` validation.
    """
    path_text = os.fspath(path)
    try:
        text = Path(path_text).read_text(encoding="utf-8")
    except OSError as error:
        raise VisualizationInputError(f"cannot read summary file {path_text!r}: {error}") from error
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise VisualizationInputError(
            f"summary file {path_text!r} is not valid JSON: {error}"
        ) from error
    try:
        validate_summary(document)
    except SummaryValidationError as error:
        raise VisualizationInputError(
            f"summary file {path_text!r} failed mapleleaf.summary-v1 "
            f"validation: {error}"
        ) from error
    return document


def _phase_view_model(summary: Mapping[str, Any], phase_id: str) -> PhaseViewModel:
    """Extract the per-phase aggregates for ``phase_id`` from ``summary``."""
    phase = summary["phases"][phase_id]
    aggregate = phase["aggregate"]
    probe = phase.get("probe_rtt") or {}
    bottleneck_link_id = summary["bottleneck_link_id"]
    links = phase.get("links") or {}
    bottleneck_stats = links.get(bottleneck_link_id) or {}
    return PhaseViewModel(
        phase_id=phase_id,
        offered_rate_bps=aggregate["offered_rate_bps"],
        goodput_bps=aggregate["goodput_bps"],
        loss_pct=aggregate["loss_pct"],
        rtt_avg_ms=probe.get("rtt_avg_ms"),
        rtt_p95_ms=probe.get("rtt_p95_ms"),
        bottleneck_utilization_ratio=bottleneck_stats.get("utilization_ratio"),
    )


def build_view_models(
    summaries: Union[Mapping[str, Any], Sequence[Mapping[str, Any]]],
) -> list[TrialViewModel]:
    """Build one :class:`TrialViewModel` per input summary document.

    Accepts a single summary mapping or a sequence of summary mappings.
    Each document is re-validated against ``mapleleaf.summary-v1``; any
    failure raises :class:`VisualizationInputError`.
    """
    if isinstance(summaries, Mapping):
        summaries = [summaries]
    view_models: list[TrialViewModel] = []
    for position, summary in enumerate(summaries):
        if not isinstance(summary, Mapping):
            raise VisualizationInputError(
                f"summary #{position + 1} is not a JSON object (mapping)"
            )
        try:
            validate_summary(summary)
        except SummaryValidationError as error:
            raise VisualizationInputError(
                f"summary #{position + 1} (run {summary.get('run_id', '?')!r}) "
                f"failed mapleleaf.summary-v1 validation: {error}"
            ) from error
        view_models.append(
            TrialViewModel(
                run_id=summary["run_id"],
                experiment_id=summary["experiment_id"],
                trial_index=summary["trial_index"],
                seed=summary["seed"],
                policy_id=summary["policy_id"],
                execution_mode=summary["execution_mode"],
                topology_id=summary["topology_id"],
                bottleneck_link_id=summary["bottleneck_link_id"],
                phases={
                    phase_id: _phase_view_model(summary, phase_id)
                    for phase_id in PHASE_IDS
                },
            )
        )
    return view_models


def validation_issues(summary: Mapping[str, Any]) -> list[str]:
    """Return human-readable data-quality problems in a summary document.

    A summary can be schema-valid yet still leave figure inputs missing
    (null goodput, absent RTT probe data, or the bottleneck link missing
    from a phase's link table).  Each such gap becomes one message.
    """
    issues: list[str] = []
    for phase_id in PHASE_IDS:
        phase = summary["phases"][phase_id]
        prefix = f"phases.{phase_id}"
        aggregate = phase["aggregate"]
        if aggregate["goodput_bps"] is None:
            issues.append(f"{prefix}.aggregate.goodput_bps is null")
        if aggregate["loss_pct"] is None:
            issues.append(f"{prefix}.aggregate.loss_pct is null")
        probe = phase["probe_rtt"]
        if probe is None:
            issues.append(f"{prefix}.probe_rtt is null (no RTT measurements)")
        else:
            if probe["rtt_avg_ms"] is None:
                issues.append(f"{prefix}.probe_rtt.rtt_avg_ms is null")
            if probe["rtt_p95_ms"] is None:
                issues.append(f"{prefix}.probe_rtt.rtt_p95_ms is null")
        bottleneck_link_id = summary["bottleneck_link_id"]
        stats = (phase["links"] or {}).get(bottleneck_link_id)
        if stats is None:
            issues.append(
                f"{prefix}.links has no entry for bottleneck link "
                f"{bottleneck_link_id!r}"
            )
        elif stats["utilization_ratio"] is None:
            issues.append(
                f"{prefix}.links[{bottleneck_link_id!r}].utilization_ratio is null"
            )
    return issues
