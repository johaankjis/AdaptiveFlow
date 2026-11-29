"""M2C baseline visualization package for MapleLeaf.

Public API (shared contract with the M2C report/analysis worker):

* :func:`load_trial_summary` — validated JSON summary loading
  (:class:`VisualizationInputError` on any problem).
* :func:`build_view_models` — pure-Python extraction of
  :class:`TrialViewModel` objects from summary documents.
* :func:`validation_issues` — human-readable data-quality problems.
* :func:`apply_style` — single source of visual style (rcParams).
* :func:`figure_topology_diagram`, :func:`figure_goodput_comparison`,
  :func:`figure_loss_comparison`, :func:`figure_rtt_comparison`,
  :func:`figure_bottleneck_utilization`.
* :func:`generate_all_figures` — render and write every figure.
* M3 additions: :func:`figure_policy_comparison`,
  :func:`figure_route_change_timeline`, :func:`figure_decision_flowchart`,
  :func:`generate_m3_figures`, and decision-record validation
  (:func:`validate_decision_record`, :func:`build_decision_view_models`,
  :func:`read_decision_log`).

The package imports without matplotlib/networkx: matplotlib is imported
lazily inside the figure-building functions only.
"""

from __future__ import annotations

from .data import (
    PhaseViewModel,
    TrialViewModel,
    ViewModel,
    VisualizationInputError,
    build_view_models,
    load_trial_summary,
    validation_issues,
)
from .figures import (
    figure_bottleneck_utilization,
    figure_goodput_comparison,
    figure_loss_comparison,
    figure_rtt_comparison,
    figure_topology_diagram,
)
from .m3_figures import (
    DecisionViewModel,
    build_decision_view_models,
    figure_decision_flowchart,
    figure_policy_comparison,
    figure_route_change_timeline,
    generate_m3_figures,
    read_decision_log,
    validate_decision_record,
)
from .comparative import (  # noqa: E402
    POLICY_CONVENTIONAL,
    POLICY_REACTIVE,
    POLICY_ORDER,
    POLICY_LABELS,
    PHASE_LABELS,
    LIVE_MODE,
    ComparativeInputError,
    PhaseWindow,
    RouteChange,
    RouteSegment,
    UtilizationSample,
    TelemetryError,
    RuleOverhead,
    TrialArtifacts,
    ComparisonDataset,
    FIGURE_KEYS,
    load_trial_artifacts,
    load_comparison,
    metric_rows,
    build_captions,
    figure_cmp_goodput,
    figure_cmp_packet_loss,
    figure_cmp_rtt,
    figure_cmp_bottleneck_utilization,
    figure_cmp_route_timeline,
    figure_cmp_rule_overhead,
    figure_cmp_combined,
    generate_comparative_figures,
)
from .render import generate_all_figures
from .style import apply_style

__all__ = [
    "apply_style",
    "build_view_models",
    "load_trial_summary",
    "validation_issues",
    "generate_all_figures",
    "generate_m3_figures",
    "figure_topology_diagram",
    "figure_goodput_comparison",
    "figure_loss_comparison",
    "figure_rtt_comparison",
    "figure_bottleneck_utilization",
    "figure_policy_comparison",
    "figure_route_change_timeline",
    "figure_decision_flowchart",
    "validate_decision_record",
    "build_decision_view_models",
    "read_decision_log",
    "DecisionViewModel",
    "VisualizationInputError",
    "TrialViewModel",
    "PhaseViewModel",
    "ViewModel",
    # M3.3 comparative figures (section 5-7 of docs/m3.3-figure-contract.md)
    "POLICY_CONVENTIONAL",
    "POLICY_REACTIVE",
    "POLICY_ORDER",
    "POLICY_LABELS",
    "PHASE_LABELS",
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
    "LIVE_MODE",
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
