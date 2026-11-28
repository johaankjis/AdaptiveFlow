"""M2C baseline visualization package for MapleLeaf.

Public API (shared contract with the M2C report/analysis worker):

* :func:`load_trial_summary` — validated JSON summary loading
  (:class:`VisualizationInputError` on any problem).
* :func:`build_view_models` — pure-Python extraction of
  :class:`TrialViewModel` objects from summary documents.
* :func:`validation_issues` — human-readable data-quality problems.
* :func:`apply_style` — single source of visual style (rcParams).
* Figure builders: :func:`figure_topology_diagram`,
  :func:`figure_goodput_comparison`, :func:`figure_loss_comparison`,
  :func:`figure_rtt_comparison`, :func:`figure_bottleneck_utilization`.
* :func:`generate_all_figures` — render and write every figure.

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
from .render import generate_all_figures
from .style import apply_style

__all__ = [
    "apply_style",
    "build_view_models",
    "load_trial_summary",
    "validation_issues",
    "generate_all_figures",
    "figure_topology_diagram",
    "figure_goodput_comparison",
    "figure_loss_comparison",
    "figure_rtt_comparison",
    "figure_bottleneck_utilization",
    "VisualizationInputError",
    "TrialViewModel",
    "PhaseViewModel",
    "ViewModel",
]
