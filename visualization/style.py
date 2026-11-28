"""Single source of visual style for M2C figures.

This module is standard-library only.  :func:`apply_style` lazily imports
matplotlib and applies the shared rcParams; the constants below are the
single source of truth for colours, fonts, and figure sizing used by every
M2C figure.
"""

from __future__ import annotations

__all__ = [
    "PHASE_COLORS",
    "PHASE_ORDER",
    "RTT_MEAN_COLOR",
    "RTT_P95_COLOR",
    "OFFERED_HATCH",
    "CONVENTIONAL_COLOR",
    "REACTIVE_COLOR",
    "FONT_FAMILY",
    "TITLE_SIZE",
    "LABEL_SIZE",
    "TICK_SIZE",
    "FOOTER_SIZE",
    "LEGEND_SIZE",
    "FIGURE_SIZE",
    "SAVE_DPI",
    "GRID_AXIS",
    "CAVEAT_TEXT",
    "apply_style",
]

#: Deterministic colour per phase, shared by every figure.
PHASE_COLORS = {
    "uncongested": "#1f77b4",
    "congested": "#d62728",
}

#: Canonical phase order on every axis.
PHASE_ORDER = ("uncongested", "congested")

#: Colours for the two RTT series (mean and P95).
RTT_MEAN_COLOR = "#2ca02c"
RTT_P95_COLOR = "#9467bd"

#: Hatch pattern that distinguishes the offered-rate bars from measured
#: goodput bars in the goodput comparison figure.
OFFERED_HATCH = "//"

#: Colours for the M3 policy comparison figures (conventional vs reactive
#: routing policy).  The conventional colour matches the M2C baseline blue
#: (:data:`PHASE_COLORS`); the reactive colour is the Matplotlib orange.
CONVENTIONAL_COLOR = "#1f77b4"
REACTIVE_COLOR = "#ff7f0e"

FONT_FAMILY = "DejaVu Sans"
TITLE_SIZE = 12
LABEL_SIZE = 10
TICK_SIZE = 9
LEGEND_SIZE = 9
FOOTER_SIZE = 7.5
FIGURE_SIZE = (8.0, 5.0)
SAVE_DPI = 300
GRID_AXIS = "y"

#: Caveat shown when figures are rendered from non-live (synthetic) data.
CAVEAT_TEXT = "Illustrative rendering from synthetic test data"


def apply_style() -> None:
    """Apply the shared rcParams (fonts, grid, colours) to matplotlib.

    Imports matplotlib lazily so the rest of the package stays importable
    (and unit-testable) without matplotlib installed.
    """
    import matplotlib

    matplotlib.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": [FONT_FAMILY],
            "font.size": TICK_SIZE,
            "axes.titlesize": TITLE_SIZE,
            "axes.labelsize": LABEL_SIZE,
            "xtick.labelsize": TICK_SIZE,
            "ytick.labelsize": TICK_SIZE,
            "legend.fontsize": LEGEND_SIZE,
            "axes.grid": True,
            "axes.grid.axis": GRID_AXIS,
            "grid.alpha": 0.3,
            "grid.linestyle": "--",
            "axes.axisbelow": True,
            "figure.figsize": FIGURE_SIZE,
            "savefig.dpi": SAVE_DPI,
            "savefig.bbox": "tight",
        }
    )
