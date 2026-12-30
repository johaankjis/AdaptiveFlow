"""Figure builders for the M2C baseline visualization milestone.

Every builder imports matplotlib lazily inside the function body so the
package remains importable and unit-testable on hosts without matplotlib.
All figures share the visual style defined in :mod:`visualization.style`
and derive their content exclusively from parsed trial summaries (view
models built by :mod:`visualization.data`) — no data is ever fabricated.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from mapleleaf.metrics import PHASE_IDS

from .data import TrialViewModel, VisualizationInputError
from . import style

if TYPE_CHECKING:  # matplotlib is imported lazily at runtime.
    from matplotlib.figure import Figure

__all__ = [
    "figure_topology_diagram",
    "figure_goodput_comparison",
    "figure_loss_comparison",
    "figure_rtt_comparison",
    "figure_bottleneck_utilization",
]

_BPS_PER_MBIT = 1_000_000.0


def _pyplot():
    """Import and return ``matplotlib.pyplot`` on the non-interactive Agg
    backend (first call also configures the backend before pyplot loads)."""
    import matplotlib

    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    style.apply_style()
    return plt


def _require_view_models(trial_view_models) -> list[TrialViewModel]:
    view_models = list(trial_view_models)
    if not view_models:
        raise VisualizationInputError(
            "at least one trial view model is required to build a figure"
        )
    return view_models


def _mean(values: Sequence[float | None]) -> float:
    """Mean of the non-null values; NaN when there are none."""
    real = [v for v in values if v is not None]
    if not real:
        return float("nan")
    return sum(real) / len(real)


def _series_for(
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


def _count_note(view_models: Sequence[TrialViewModel]) -> str:
    n = len(view_models)
    note = f"N={n} trial" + ("s" if n != 1 else "")
    if n <= 2:
        note += "; no statistical inference"
    return note


def _distinct(values: Sequence[str]) -> str:
    ordered = sorted(set(values))
    return "/".join(ordered)


def _seed_note(view_models: Sequence[TrialViewModel]) -> str:
    seeds = sorted({vm.seed for vm in view_models})
    if len(seeds) == 1:
        return f"seed={seeds[0]}"
    return "seeds=" + ",".join(str(s) for s in seeds)


def _footer_text(
    view_models: Sequence[TrialViewModel], *, synthetic: bool
) -> str:
    """Shared annotation: execution mode, policy, N, phases, seed, caveat."""
    parts = [
        f"execution mode: {_distinct([vm.execution_mode for vm in view_models])}",
        f"routing policy: {_distinct([vm.policy_id for vm in view_models])}",
        _count_note(view_models),
        "phases: " + "/".join(PHASE_IDS),
        _seed_note(view_models),
    ]
    text = " | ".join(parts)
    if synthetic:
        text += f"\n{style.CAVEAT_TEXT}"
    return text


def _add_footer(fig, text: str) -> None:
    fig.text(0.5, 0.005, text, ha="center", va="bottom", fontsize=style.FOOTER_SIZE)


def _topology_positions(
    topology: Mapping[str, Any],
) -> dict[str, tuple[float, float]]:
    """Deterministic node positions for a topology mapping.

    BFS layering: the lexicographically smallest host (or the smallest node
    id when the topology has no host) is the root; each node's x coordinate
    is its BFS depth and same-depth nodes are spread evenly around y = 0.
    """
    nodes = list(topology["nodes"])
    node_ids = [node["id"] for node in nodes]
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_ids}
    for link in topology["links"]:
        a, b = link["endpoints"]
        adjacency[a].append(b)
        adjacency[b].append(a)

    hosts = sorted(n["id"] for n in nodes if n.get("kind") == "host")
    root = hosts[0] if hosts else min(node_ids)
    depth = {root: 0}
    frontier = [root]
    while frontier:
        next_frontier: list[str] = []
        for u in frontier:
            for v in sorted(adjacency[u]):
                if v not in depth:
                    depth[v] = depth[u] + 1
                    next_frontier.append(v)
        frontier = next_frontier
    max_reached = max(depth.values())
    for node_id in sorted(set(node_ids) - set(depth)):
        depth[node_id] = max_reached + 1

    levels: dict[int, list[str]] = {}
    for node_id in node_ids:
        levels.setdefault(depth[node_id], []).append(node_id)
    positions: dict[str, tuple[float, float]] = {}
    for level, members in levels.items():
        for index, node_id in enumerate(sorted(members)):
            y = index - (len(members) - 1) / 2.0
            positions[node_id] = (float(level), y)
    return positions


def figure_topology_diagram(
    topology: Mapping[str, Any], *, title: str | None = None
) -> "Figure":
    """Annotated topology diagram with deterministic node positions.

    Node positions come from :func:`_topology_positions` (BFS layering, no
    random layouts).  Each link is labelled with its capacity in Mbit/s and
    its one-way delay; the minimum-capacity link(s) are highlighted as the
    bottleneck.
    """
    plt = _pyplot()
    links = [dict(link) for link in topology["links"]]
    positions = _topology_positions(topology)

    fig, ax = plt.subplots(figsize=style.FIGURE_SIZE)
    # A topology diagram is not a chart: hide ticks, spines and the axes.
    ax.set_axis_off()
    min_capacity = min((link["capacity_bps"] for link in links), default=None)
    for link in links:
        a, b = link["endpoints"]
        x1, y1 = positions[a]
        x2, y2 = positions[b]
        is_bottleneck = link["capacity_bps"] == min_capacity
        ax.plot(
            [x1, x2], [y1, y2],
            color="#7f7f7f" if not is_bottleneck else "#d62728",
            linewidth=3.0 if is_bottleneck else 1.5,
            zorder=1,
        )
        label = f"{link['capacity_bps'] / _BPS_PER_MBIT:g} Mbit/s, {link['delay_ms']:g} ms"
        if is_bottleneck:
            label += " (bottleneck)"
        ax.text(
            (x1 + x2) / 2, (y1 + y2) / 2, " " + label,
            ha="center", va="center", fontsize=style.FOOTER_SIZE,
            bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "none", "pad": 1},
            zorder=3,
        )
    kinds = {node["id"]: node.get("kind", "host") for node in topology["nodes"]}
    for node_id, (x, y) in positions.items():
        is_host = kinds[node_id] == "host"
        ax.scatter(
            [x], [y], s=560 if is_host else 420,
            marker="o" if is_host else "s",
            facecolor="#ffffff", edgecolor="#1f77b4" if is_host else "#d62728",
            linewidth=1.8, zorder=2,
        )
        ax.text(x, y - 0.22, node_id, ha="center", va="top",
                fontsize=style.LABEL_SIZE, fontweight="bold", zorder=4)
    ax.set_title(title or f"Topology {topology.get('topology_id', '')}".rstrip())
    max_x = max((x for x, _ in positions.values()), default=0.0)
    ax.set_xlim(-0.7, max_x + 0.7)
    padding = 0.9
    ys = [y for _, y in positions.values()]
    ax.set_ylim(min(ys) - padding, max(ys) + padding)
    ax.set_axis_off()
    _add_footer(
        fig,
        f"Topology {topology.get('topology_id', '')}: nodes and links as "
        f"declared in the scenario file (capacities in Mbit/s, one-way delay in ms).",
    )
    return fig


def figure_goodput_comparison(
    trial_view_models: Sequence[TrialViewModel], *, synthetic: bool = False
) -> "Figure":
    """Per-phase aggregate goodput vs offered rate (grouped bars, Mbit/s)."""
    plt = _pyplot()
    view_models = _require_view_models(trial_view_models)
    fig, ax = plt.subplots(figsize=style.FIGURE_SIZE)
    offered = _series_for(view_models, "offered_rate_bps")
    goodput = _series_for(view_models, "goodput_bps")
    width = 0.36
    for i, phase_id in enumerate(PHASE_IDS):
        color = style.PHASE_COLORS[phase_id]
        x = i
        offered_mbit = offered[phase_id] / _BPS_PER_MBIT
        goodput_mbit = goodput[phase_id] / _BPS_PER_MBIT
        if not math.isnan(goodput_mbit):
            ax.bar(x - width / 2, goodput_mbit, width, color=color,
                   label="measured goodput" if i == 0 else None)
        if not math.isnan(offered_mbit):
            ax.bar(x + width / 2, offered_mbit, width, facecolor="none",
                   edgecolor=color, hatch=style.OFFERED_HATCH, linewidth=1.2,
                   label="offered rate" if i == 0 else None)
        if not math.isnan(goodput_mbit):
            ax.text(x - width / 2, goodput_mbit, f"{goodput_mbit:.1f}",
                    ha="center", va="bottom", fontsize=style.TICK_SIZE)
        if not math.isnan(offered_mbit):
            ax.text(x + width / 2, offered_mbit, f"{offered_mbit:.1f}",
                    ha="center", va="bottom", fontsize=style.TICK_SIZE)
    ax.set_xticks(range(len(PHASE_IDS)))
    ax.set_xticklabels(PHASE_IDS)
    ax.set_ylabel("Rate (Mbit/s)")
    ax.set_xlabel("Phase")
    ax.set_title("Aggregate goodput vs offered rate per phase")
    ax.legend(loc="upper left", framealpha=0.9)
    _add_footer(fig, _footer_text(view_models, synthetic=synthetic))
    return fig


def figure_loss_comparison(
    trial_view_models: Sequence[TrialViewModel], *, synthetic: bool = False
) -> "Figure":
    """Per-phase aggregate packet loss (bars, percent)."""
    plt = _pyplot()
    view_models = _require_view_models(trial_view_models)
    loss = _series_for(view_models, "loss_pct")
    fig, ax = plt.subplots(figsize=style.FIGURE_SIZE)
    xs = range(len(PHASE_IDS))
    values = [loss[phase_id] for phase_id in PHASE_IDS]
    ax.bar(xs, values, width=0.5, color=[style.PHASE_COLORS[p] for p in PHASE_IDS])
    for x, value in zip(xs, values):
        if not math.isnan(value):
            ax.text(x, value, f"{value:.2f}", ha="center", va="bottom",
                    fontsize=style.TICK_SIZE)
    ax.set_xticks(list(xs))
    ax.set_xticklabels(PHASE_IDS)
    ax.set_ylabel("Packet loss (%)")
    ax.set_xlabel("Phase")
    ax.set_title("Aggregate packet loss per phase")
    finite = [v for v in values if not math.isnan(v)]
    if finite:
        ax.set_ylim(0, max(finite) * 1.15)
    _add_footer(fig, _footer_text(view_models, synthetic=synthetic))
    return fig


def figure_rtt_comparison(
    trial_view_models: Sequence[TrialViewModel], *, synthetic: bool = False
) -> "Figure":
    """Mean and P95 probe RTT per phase (grouped bars, milliseconds)."""
    plt = _pyplot()
    view_models = _require_view_models(trial_view_models)
    mean_rtt = _series_for(view_models, "rtt_avg_ms")
    p95_rtt = _series_for(view_models, "rtt_p95_ms")
    fig, ax = plt.subplots(figsize=style.FIGURE_SIZE)
    width = 0.36
    for i, phase_id in enumerate(PHASE_IDS):
        x = i
        mean_v = mean_rtt[phase_id]
        p95_v = p95_rtt[phase_id]
        if not math.isnan(mean_v):
            ax.bar(x - width / 2, mean_v, width, color=style.RTT_MEAN_COLOR,
                   label="mean RTT" if i == 0 else None)
            ax.text(x - width / 2, mean_v, f"{mean_v:.1f}", ha="center",
                    va="bottom", fontsize=style.TICK_SIZE)
        if not math.isnan(p95_v):
            ax.bar(x + width / 2, p95_v, width, color=style.RTT_P95_COLOR,
                   label="P95 RTT" if i == 0 else None)
            ax.text(x + width / 2, p95_v, f"{p95_v:.1f}", ha="center",
                    va="bottom", fontsize=style.TICK_SIZE)
    ax.set_xticks(range(len(PHASE_IDS)))
    ax.set_xticklabels(PHASE_IDS)
    ax.set_ylabel("RTT (ms)")
    ax.set_xlabel("Phase")
    ax.set_title("Probe RTT per phase (mean and P95)")
    ax.legend(loc="upper left", framealpha=0.9)
    _add_footer(fig, _footer_text(view_models, synthetic=synthetic))
    return fig


def figure_bottleneck_utilization(
    trial_view_models: Sequence[TrialViewModel], *, synthetic: bool = False
) -> "Figure":
    """Bottleneck link utilization ratio per phase (dimensionless)."""
    plt = _pyplot()
    view_models = _require_view_models(trial_view_models)
    utilization = _series_for(view_models, "bottleneck_utilization_ratio")
    fig, ax = plt.subplots(figsize=style.FIGURE_SIZE)
    xs = range(len(PHASE_IDS))
    values = [utilization[phase_id] for phase_id in PHASE_IDS]
    ax.bar(xs, values, width=0.5, color=[style.PHASE_COLORS[p] for p in PHASE_IDS])
    for x, value in zip(xs, values):
        if not math.isnan(value):
            ax.text(x, value, f"{value:.2f}", ha="center", va="bottom",
                    fontsize=style.TICK_SIZE)
    ax.axhline(1.0, color="#7f7f7f", linestyle=":", linewidth=1.2)
    ax.text(len(PHASE_IDS) - 0.45, 1.0, " full capacity", va="bottom", ha="right",
            fontsize=style.FOOTER_SIZE, color="#7f7f7f")
    ax.set_xticks(list(xs))
    ax.set_xticklabels(PHASE_IDS)
    ax.set_ylabel("Bottleneck link utilization (throughput / capacity)")
    ax.set_xlabel("Phase")
    ax.set_title("Bottleneck link utilization per phase")
    _add_footer(fig, _footer_text(view_models, synthetic=synthetic))
    return fig
