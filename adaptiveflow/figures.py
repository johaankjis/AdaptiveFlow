"""Research figures for the M4B study (matplotlib imported lazily).

Every figure carries a footer stating that the data are SIMULATED on
SYNTHETIC demand, or, for the recorded-comparison figure, which values are
RECORDED and which are simulated.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path
from typing import Any, Mapping, Sequence

from .study import VARIANT_LABELS

__all__ = ["FIGURE_KEYS", "generate_study_figures", "SIMULATED_LABEL"]

SIMULATED_LABEL = (
    "SIMULATED: offline fluid model on synthetic, seeded demand. Not measurements."
)
POLICY_ORDER = ("conventional", "reactive", "adaptiveflow", "adaptiveflow-no-forecast")
# Okabe-Ito colours; marker and hatch repeat the distinction for greyscale.
COLORS = {"conventional": "#0072B2", "reactive": "#D55E00", "adaptiveflow": "#009E73",
          "adaptiveflow-no-forecast": "#CC79A7"}
MARKERS = {"conventional": "o", "reactive": "s", "adaptiveflow": "^",
           "adaptiveflow-no-forecast": "D"}
HATCHES = {"conventional": "", "reactive": "////", "adaptiveflow": "....",
           "adaptiveflow-no-forecast": "xxxx"}
GREY = "#555555"
TOPOLOGY_SHORT = {"dominant-alternate": "Dominant\nalt.", "balanced": "Balanced",
                  "weaker-alternate": "Weaker\nalt.", "three-balanced": "Three\nequal"}
PARAMETER_LABELS = {
    "high": "Leave\nthreshold", "gain_margin": "Gain\nmargin",
    "leave_hold_s": "Leave\nhold (s)", "return_hold_s": "Return\nhold (s)",
    "min_dwell_s": "Minimum\ndwell (s)", "loss_tolerance": "Loss\ntolerance",
}
DEFAULTS = {"high": 0.8, "gain_margin": 0.1, "leave_hold_s": 0.5, "return_hold_s": 15.0,
            "min_dwell_s": 2.0, "loss_tolerance": 0.1}
FOOTER_PT = 7.5

FIGURE_KEYS = (
    "m4b-performance",
    "m4b-stability",
    "m4b-tradeoff",
    "m4b-ablation",
    "m4b-sensitivity",
    "m4b-robustness",
    "m4b-negative-results",
)


def _plt():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from visualization import style

    style.apply_style()
    return plt


def _figure(size: tuple[float, float], footer_lines: Sequence[str]):
    """Constrained-layout figure with a reserved, wrapped footer band."""
    plt = _plt()
    chars = max(40, int((size[0] - 0.3) * 72.0 / (FOOTER_PT * 0.52)))
    footer = "\n".join(textwrap.fill(line, width=chars) for line in footer_lines)
    band = (footer.count("\n") + 1) * FOOTER_PT * 1.3 / 72.0 + 0.14
    height = size[1] + band
    fig = plt.figure(figsize=(size[0], height), layout="constrained")
    fig.get_layout_engine().set(rect=(0.0, band / height, 1.0, 1.0 - band / height))
    fig.text(0.02, 0.06 / height, footer, ha="left", va="bottom", fontsize=FOOTER_PT,
             color=GREY, linespacing=1.3)
    return fig


def _clean(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def _policy_handles(keys: Sequence[str] = POLICY_ORDER, *, lines: bool = False):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    if lines:
        return [Line2D([], [], color=COLORS[k], marker=MARKERS[k], markersize=5, linewidth=1.4,
                       markerfacecolor="white", label=VARIANT_LABELS[k]) for k in keys]
    return [Patch(facecolor=COLORS[k], edgecolor="black", linewidth=0.5, hatch=HATCHES[k],
                  label=VARIANT_LABELS[k]) for k in keys]


def _legend(fig, handles, ncol: int | None = None) -> None:
    fig.legend(handles=handles, loc="outside upper center", ncol=ncol or min(len(handles), 4),
               frameon=False, fontsize=8.5, handlelength=1.8, columnspacing=1.3)


def _seed_note(study: Mapping[str, Any], sweep: bool = False) -> str:
    seeds = study["config"]["sweep_seeds" if sweep else "evaluation_seeds"]
    return (f"{len(seeds)} held-out seeds per case ({seeds[0]}-{seeds[-1]}); "
            f"assumed route-swap outage {study['config']['switch_outage_s']} s.")


def _grouped_cases(study: Mapping[str, Any], metric: str, ylabel: str, *, log: bool,
                   oracle: bool, whisker_note: str):
    workloads = list(study["config"]["workload_order"])
    topologies = list(study["config"]["topology_order"])
    fig = _figure((7.2, 5.4), [
        SIMULATED_LABEL,
        f"Bars: mean over seeds; whiskers: 5th-95th percentile of seeds. {whisker_note}",
        "Each panel is one workload and has its own vertical scale." if not log else
        "All panels share one vertical scale.",
        _seed_note(study),
    ])
    axes = fig.subplots(2, 3, sharey=log)
    by_case = {(c["topology"], c["workload"]): c["variants"] for c in study["cases"]}
    width = 0.2
    for ax, workload in zip(axes.flat, workloads):
        top = 0.0
        for t_index, topology in enumerate(topologies):
            variants = by_case[(topology, workload)]
            top = max([top] + [variants[p][metric]["p95"] for p in POLICY_ORDER])
            for p_index, policy in enumerate(POLICY_ORDER):
                stat = variants[policy][metric]
                x = t_index + (p_index - 1.5) * width
                ax.bar(x, stat["mean"], width=width, color=COLORS[policy], edgecolor="black",
                       linewidth=0.4, hatch=HATCHES[policy], zorder=2)
                ax.plot([x, x], [stat["p05"], stat["p95"]], color="black", linewidth=0.8,
                        zorder=3)
            if oracle:
                best = variants["oracle-static"][metric]["mean"]
                ax.plot([t_index - 2.2 * width, t_index + 2.2 * width], [best, best],
                        color="black", linewidth=1.1, linestyle=(0, (3, 2)), zorder=4)
        ax.set_title(workload, fontsize=9, loc="left")
        ax.set_xticks(range(len(topologies)))
        ax.set_xticklabels([TOPOLOGY_SHORT[t] for t in topologies], fontsize=7)
        ax.tick_params(axis="x", length=0)
        if log:
            ax.set_yscale("symlog", linthresh=1.0)
            ax.set_ylim(0, 300)
            ax.set_yticks([0, 1, 10, 100])
            ax.set_yticklabels(["0", "1", "10", "100"])
        else:
            # Each workload has its own loss scale (0.1% to 50%).
            ax.set_ylim(0.0, top * 1.1 if top > 0 else 1.0)
        if top <= 0:
            ax.text(0.5, 0.5, "zero for every policy", transform=ax.transAxes, ha="center",
                    va="center", fontsize=8, color=GREY)
        _clean(ax)
    fig.supylabel(ylabel, fontsize=10)
    handles = _policy_handles()
    if oracle:
        from matplotlib.lines import Line2D
        handles.append(Line2D([], [], color="black", linewidth=1.1, linestyle=(0, (3, 2)),
                              label=VARIANT_LABELS["oracle-static"]))
    _legend(fig, handles, ncol=3)
    return fig


def figure_performance(study: Mapping[str, Any]):
    return _grouped_cases(
        study, "loss_pct", "Loss (%)", log=False, oracle=True,
        whisker_note="Dashed mark: best single route chosen in hindsight (not deployable).")


def figure_stability(study: Mapping[str, Any]):
    return _grouped_cases(
        study, "route_changes", "Route changes per 120 s trial (symlog)", log=True,
        oracle=False, whisker_note="Vertical axis is linear below 1 and logarithmic above.")


def figure_tradeoff(study: Mapping[str, Any]):
    fig = _figure((7.0, 4.0), [
        SIMULATED_LABEL,
        "Small markers: one topology-workload case (mean over seeds). Large markers: mean "
        "over all 24 cases. Lower-left is better on both axes.",
        _seed_note(study),
    ])
    ax = fig.subplots()
    for policy in POLICY_ORDER:
        xs = [c["variants"][policy]["route_changes"]["mean"] for c in study["cases"]]
        ys = [c["variants"][policy]["loss_pct"]["mean"] for c in study["cases"]]
        ax.scatter(xs, ys, s=16, marker=MARKERS[policy], facecolors="none",
                   edgecolors=COLORS[policy], linewidths=0.9, zorder=2)
        overall = study["overall"][policy]
        ax.scatter([overall["route_changes"]["mean"]], [overall["loss_pct"]["mean"]], s=110,
                   marker=MARKERS[policy], color=COLORS[policy], edgecolors="black",
                   linewidths=0.8, zorder=3)
    ax.set_xscale("symlog", linthresh=1.0)
    ax.set_xlim(-0.15, 300)
    ax.set_xticks([0, 1, 10, 100])
    ax.set_xticklabels(["0", "1", "10", "100"])
    ax.set_xlabel("Route changes per 120 s trial (symlog)")
    ax.set_ylabel("Loss (%)")
    ax.set_ylim(bottom=-1.0)
    ax.grid(True, axis="both", alpha=0.3, linestyle="--")
    _clean(ax)
    _legend(fig, _policy_handles(lines=True), ncol=4)
    return fig


def _interval_rows(ax, labels, stats, xlabel, *, symlog: bool = False) -> None:
    for row, (label, stat) in enumerate(zip(labels, stats)):
        low, high = stat["ci95"]
        worse = low > 0
        ax.plot([low, high], [row, row], color="black", linewidth=1.0, zorder=2)
        ax.plot([stat["mean"]], [row], marker="o", markersize=5, color="black",
                markerfacecolor="black" if worse else "white", zorder=3, linestyle="none")
    ax.axvline(0.0, color=GREY, linewidth=0.8, linestyle="--", zorder=1)
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels, fontsize=7.5)
    ax.invert_yaxis()
    ax.set_xlabel(xlabel)
    if symlog:
        ax.set_xscale("symlog", linthresh=1.0)
        ax.set_xlim(-60, 6)
        ax.set_xticks([-10, -1, 0, 1])
        ax.set_xticklabels(["-10", "-1", "0", "+1"])
    ax.grid(True, axis="x", alpha=0.3, linestyle="--")
    ax.grid(False, axis="y")
    _clean(ax)


def figure_ablation(study: Mapping[str, Any]):
    ablation = study["ablation"]
    fig = _figure((7.2, 5.6), [
        SIMULATED_LABEL,
        "(a, b) 2x2 factorial over the whole suite. (c, d) Each component removed alone, "
        "difference from full AdaptiveFlow, mean over seeds with 95% bootstrap interval; "
        "filled marker: interval above zero (removal makes it worse).",
        "Intervals reflect seed-to-seed variation in the simulation only. "
        "'r1' is a post-hoc revision made after seeing development-seed results.",
        _seed_note(study),
    ])
    (ax_a, ax_b), (ax_c, ax_d) = fig.subplots(2, 2)
    for ax, metric, ylabel in ((ax_a, "loss_pct", "Loss (%)"),
                               (ax_b, "route_changes", "Route changes (symlog)")):
        cells = ablation["factorial"][metric]["cells"]
        for s_index, stability in enumerate((1, 0)):
            for f_index, forecast in enumerate((1, 0)):
                value = cells[f"forecast={forecast},stability={stability}"]
                x = s_index + (f_index - 0.5) * 0.36
                ax.bar(x, value, width=0.36, color="#009E73" if forecast else "#CC79A7",
                       edgecolor="black", linewidth=0.5, hatch="...." if forecast else "xxxx",
                       zorder=2)
                ax.annotate(f"{value:.1f}", (x, value), xytext=(0, 2),
                            textcoords="offset points", ha="center", va="bottom", fontsize=7.5)
        ax.set_xticks([0, 1])
        ax.set_xticklabels(["Stability rules on", "Stability rules off"], fontsize=8)
        ax.tick_params(axis="x", length=0)
        ax.set_ylabel(ylabel)
        if metric == "route_changes":
            ax.set_yscale("symlog", linthresh=1.0)
            ax.set_ylim(0, 400)
            ax.set_yticks([0, 1, 10, 100])
            ax.set_yticklabels(["0", "1", "10", "100"])
        else:
            ax.set_ylim(0, max(cells.values()) * 1.18)
        _clean(ax)
    ax_a.set_title("(a) Factorial: loss", loc="left", fontsize=9, fontweight="bold")
    ax_b.set_title("(b) Factorial: route changes", loc="left", fontsize=9, fontweight="bold")
    keys = ["adaptiveflow-no-forecast", "no-counterfactual-return", "no-gain-margin",
            "no-return-hold", "no-dwell-no-budget", "no-loss-evidence", "adaptiveflow-r1"]
    labels = [VARIANT_LABELS[k].replace("AdaptiveFlow, no forecast", "No forecast") for k in keys]
    _interval_rows(ax_c, labels, [ablation["versus_full"][k]["loss_pct"] for k in keys],
                   "Δ loss vs full (percentage points)")
    _interval_rows(ax_d, labels, [ablation["versus_full"][k]["route_changes"] for k in keys],
                   "Δ route changes vs full")
    ax_d.set_yticklabels([])
    ax_c.set_title("(c) Single components: loss", loc="left", fontsize=9, fontweight="bold")
    ax_d.set_title("(d) Single components: route changes", loc="left", fontsize=9,
                   fontweight="bold")
    from matplotlib.patches import Patch
    _legend(fig, [
        Patch(facecolor="#009E73", edgecolor="black", linewidth=0.5, hatch="....",
              label="Forecasting on"),
        Patch(facecolor="#CC79A7", edgecolor="black", linewidth=0.5, hatch="xxxx",
              label="Forecasting off"),
    ])
    return fig


def figure_sensitivity(study: Mapping[str, Any]):
    parameters = list(study["sensitivity"])
    fig = _figure((7.2, 4.6), [
        SIMULATED_LABEL,
        "One AdaptiveFlow parameter varied at a time, mean over all 24 cases; band: 95% "
        "bootstrap interval over seeds; vertical line: the value frozen in M4A. The loss "
        "axis is zoomed and does not start at zero.",
        _seed_note(study, sweep=True),
    ])
    axes = fig.subplots(2, len(parameters), sharey="row")
    for column, parameter in enumerate(parameters):
        points = study["sensitivity"][parameter]
        xs = [p["value"] for p in points]
        for row, (metric, ylabel) in enumerate((("loss_pct", "Loss (%)"),
                                                ("route_changes", "Route changes"))):
            ax = axes[row][column]
            ax.fill_between(xs, [p[metric]["ci95"][0] for p in points],
                            [p[metric]["ci95"][1] for p in points], color="#009E73", alpha=0.25,
                            linewidth=0)
            ax.plot(xs, [p[metric]["mean"] for p in points], color="#009E73", marker="^",
                    markersize=4, markerfacecolor="white", linewidth=1.3)
            ax.axvline(DEFAULTS[parameter], color=GREY, linewidth=0.8, linestyle=":")
            ax.tick_params(labelsize=7)
            _clean(ax)
            if column == 0:
                ax.set_ylabel(ylabel)
            if row == 1:
                ax.set_xlabel(PARAMETER_LABELS[parameter], fontsize=7.5)
                ax.set_ylim(bottom=0.0)
            else:
                ax.set_xticklabels([])
    return fig


def figure_robustness(study: Mapping[str, Any]):
    fig = _figure((7.2, 5.0), [
        SIMULATED_LABEL,
        "Two model assumptions that have not been measured, varied for all four policies; "
        "mean over all 24 cases. Vertical line: value assumed elsewhere in the study.",
        _seed_note(study, sweep=True),
    ])
    axes = fig.subplots(2, 2, sharey="row")
    sweeps = (("switch_outage_s", "Assumed route-swap outage (s)", 0.1),
              ("measurement_noise", "Telemetry noise (relative s.d.)", 0.0))
    for column, (key, xlabel, assumed) in enumerate(sweeps):
        points = study["robustness"][key]
        xs = [p["value"] for p in points]
        for row, (metric, ylabel) in enumerate((("loss_pct", "Loss (%)"),
                                                ("route_changes", "Route changes (symlog)"))):
            ax = axes[row][column]
            for policy in POLICY_ORDER:
                ax.plot(xs, [p["variants"][policy][metric]["mean"] for p in points],
                        color=COLORS[policy], marker=MARKERS[policy], markersize=5,
                        markerfacecolor="white", linewidth=1.4)
            ax.axvline(assumed, color=GREY, linewidth=0.8, linestyle=":")
            if metric == "route_changes":
                ax.set_yscale("symlog", linthresh=1.0)
                ax.set_ylim(0, 300)
                ax.set_yticks([0, 1, 10, 100])
                ax.set_yticklabels(["0", "1", "10", "100"])
                ax.set_xlabel(xlabel)
            else:
                ax.set_ylim(bottom=0.0)
                ax.set_xticklabels([])
            if column == 0:
                ax.set_ylabel(ylabel)
            _clean(ax)
    _legend(fig, _policy_handles(lines=True), ncol=4)
    return fig


def figure_negative_results(study: Mapping[str, Any]):
    cases = study["paired_by_case"]
    labels = [f"{c['topology']} / {c['workload']}" for c in cases]
    fig = _figure((7.2, 6.2), [
        SIMULATED_LABEL,
        "Paired loss difference per case, AdaptiveFlow minus baseline, mean over seeds with "
        "95% bootstrap interval. Right of zero (filled marker): AdaptiveFlow loses MORE than "
        "the baseline.",
        _seed_note(study),
    ])
    left, right = fig.subplots(1, 2, sharey=True)
    _interval_rows(left, labels, [c["adaptiveflow - conventional [loss_pct]"] for c in cases],
                   "Δ loss vs conventional (pp, symlog)", symlog=True)
    _interval_rows(right, labels, [c["adaptiveflow - reactive [loss_pct]"] for c in cases],
                   "Δ loss vs reactive (pp, symlog)", symlog=True)
    for ax in (left, right):
        ax.tick_params(axis="y", labelsize=6.5)
    return fig


def figure_recorded_comparison(discrepancy: Sequence[Mapping[str, Any]]):
    """RECORDED versus simulated, per recorded trial (only with recorded input)."""
    fig = _figure((7.2, 3.6), [
        "RECORDED values come from the trial artifacts (summary.json, decision log). "
        "SIMULATED values replay the trial's own policy on its measured demand in the "
        "offline fluid model.",
        "A gap between the two is a model discrepancy, not an experimental result.",
    ])
    left, right = fig.subplots(1, 2)
    names = [d["run_id"] for d in discrepancy]
    xs = range(len(names))
    for ax, key, ylabel in (
        (left, "route_changes", "Route changes"),
        (right, "congested_loss_pct", "Loss in the congested phase (%)"),
    ):
        recorded = [d["recorded"].get(key) or 0.0 for d in discrepancy]
        simulated = [d["simulated"].get(key) or 0.0 for d in discrepancy]
        ax.bar([x - 0.2 for x in xs], recorded, width=0.4, color="#000000", label="Recorded")
        ax.bar([x + 0.2 for x in xs], simulated, width=0.4, color="#FFFFFF", edgecolor="black",
               hatch="////", label="Simulated")
        ax.set_xticks(list(xs))
        ax.set_xticklabels(names, fontsize=7, rotation=20, ha="right")
        ax.set_ylabel(ylabel)
        ax.set_ylim(bottom=0.0)
        _clean(ax)
    handles, labels = left.get_legend_handles_labels()
    _legend(fig, handles, ncol=2)
    return fig


_BUILDERS = {
    "m4b-performance": figure_performance,
    "m4b-stability": figure_stability,
    "m4b-tradeoff": figure_tradeoff,
    "m4b-ablation": figure_ablation,
    "m4b-sensitivity": figure_sensitivity,
    "m4b-robustness": figure_robustness,
    "m4b-negative-results": figure_negative_results,
}


def generate_study_figures(
    study: Mapping[str, Any],
    output_dir: "str | os.PathLike[str]",
    formats: Sequence[str] = ("pdf", "svg", "png"),
    *,
    discrepancy: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Write every figure in every format; returns the written paths."""
    plt = _plt()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    figures = {key: builder(study) for key, builder in _BUILDERS.items()}
    if discrepancy:
        figures["m4b-recorded-vs-simulated"] = figure_recorded_comparison(discrepancy)
    written = []
    for key, fig in figures.items():
        for fmt in formats:
            path = out / f"{key}.{fmt}"
            fig.savefig(os.fspath(path), format=fmt, bbox_inches=None,
                        **({"dpi": 300} if fmt == "png" else {}))
            written.append(str(path))
        plt.close(fig)
    return written
