"""Rendering pipeline: turn trial summaries into the five M2C figures.

``generate_all_figures`` drives every figure builder and writes each figure
in every requested format.  The only supported input is parsed trial
summaries (``mapleleaf.summary-v1`` documents); no measurement values are
ever fabricated here.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import style
from .data import build_view_models
from .figures import (
    figure_bottleneck_utilization,
    figure_goodput_comparison,
    figure_loss_comparison,
    figure_rtt_comparison,
    figure_topology_diagram,
)

__all__ = ["generate_all_figures", "FIGURE_NAMES"]

#: Output base name of each generated figure.
FIGURE_NAMES = (
    "topology-diagram",
    "goodput-comparison",
    "loss-comparison",
    "rtt-comparison",
    "bottleneck-utilization",
)

_LIVE_MODE = "live-mininet"


def generate_all_figures(
    summaries: Sequence[Mapping[str, Any]],
    topology: Mapping[str, Any],
    output_dir: str | os.PathLike[str],
    formats: Sequence[str] = ("pdf", "svg", "png"),
) -> list[str]:
    """Render all five M2C figures and write ``<name>.<fmt>`` for each format.

    Returns the list of written file paths.  PNG output is written at
    ``visualization.style.SAVE_DPI`` (>= 300 dpi).  A caveat note is added
    whenever any input trial was not produced by live Mininet emulation.
    """
    if not summaries:
        raise ValueError("generate_all_figures requires at least one trial summary")

    style.apply_style()
    view_models = build_view_models(summaries)
    synthetic = any(vm.execution_mode != _LIVE_MODE for vm in view_models)

    figures = {
        "topology-diagram": figure_topology_diagram(topology),
        "goodput-comparison": figure_goodput_comparison(view_models, synthetic=synthetic),
        "loss-comparison": figure_loss_comparison(view_models, synthetic=synthetic),
        "rtt-comparison": figure_rtt_comparison(view_models, synthetic=synthetic),
        "bottleneck-utilization": figure_bottleneck_utilization(view_models, synthetic=synthetic),
    }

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
