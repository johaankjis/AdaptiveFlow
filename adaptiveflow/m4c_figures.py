"""M4C methodology and model-validation figures (matplotlib imported lazily).

Every figure states whether each value is RECORDED, SIMULATED or an
INFERENCE from evaluation data.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .figures import COLORS, GREY, HATCHES, _clean, _figure, _legend, _plt
from .study import VARIANT_LABELS

__all__ = ["CAPTIONS", "M4C_FIGURE_KEYS", "generate_m4c_figures"]

M4C_FIGURE_KEYS = (
    "m4c-model-validation",
    "m4c-queue-mechanism",
    "m4c-outage-bound",
    "m4c-model-dependence",
    "m4c-r1-vs-original",
    "m4c-forecast-overshoot",
    "m4c-protocol-design",
)

RECORDED_COLOR = "#000000"
MODEL_STYLE = {
    ("fluid", 0.1): ("#E69F00", "////", "Fluid model, 0.1 s outage (M4B assumptions)"),
    ("fluid", 0.0): ("#F0E442", "\\\\\\\\", "Fluid model, no outage"),
    ("queue", 0.1): ("#56B4E9", "xxxx", "Queue model, 0.1 s outage"),
    ("queue", 0.0): ("#009E73", "....", "Queue model, no outage"),
}
TOPOLOGY_LABEL = {"dominant-alternate": "Dominant\nalt.", "balanced": "Balanced",
                  "weaker-alternate": "Weaker\nalt.", "three-balanced": "Three\nequal"}

CAPTIONS = {
    "m4c-model-validation": (
        "Congested-phase loss and route changes of the recorded baseline trials (black) and "
        "of two offline models with two swap-outage assumptions (hatched). Left: "
        "conventional routing, the calibration set (no parameter was fitted to it). Right: "
        "reactive routing, the evaluation set. Recorded values are those reported from the "
        "M4B run; simulated values replay the planned workload (seed 42) converted to frame "
        "bits. The queue model uses the emulator's default 1000-packet netem buffer; the "
        "fluid model has no buffer. The comparison is not blind: the recorded values were "
        "known when the queue model was written."),
    "m4c-queue-mechanism": (
        "Queue-model time series for the planned workload on diamond-v1 (simulated, no swap "
        "outage). Top: offered and delivered rate. Bottom: backlog of the bottleneck buffer "
        "in packets; shaded intervals are on the default route. Conventional routing fills "
        "the 1000-packet buffer and then drops; reactive routing returns to the default route "
        "for single intervals, fills part of the buffer, and lets it drain while traffic is on "
        "the alternate route, so nothing is dropped."),
    "m4c-outage-bound": (
        "Reactive congested-phase loss predicted for the planned workload as a function of the "
        "assumed route-swap outage (simulated). The recorded reactive loss was reported as "
        "0 %; the shaded bands mark predictions consistent with that value if it was rounded "
        "to two decimals or to an integer. This bound is an inference from the evaluation "
        "trials and was not used to set any parameter compared against those trials."),
    "m4c-model-dependence": (
        "The comparison between policies depends on the link model (simulated, M4C "
        "confirmation seeds 2000-2029, synthetic suite). Rows: fluid model with the M4B "
        "assumptions (0.1 s outage) and queue model without outage. Columns: loss, 95th "
        "percentile queueing delay (queue model only) and route changes, per topology. Bars "
        "are means over seeds; whiskers are 95 % bootstrap intervals over seeds."),
    "m4c-r1-vs-original": (
        "Paired difference between the r1 revision and the original AdaptiveFlow per topology "
        "(simulated, confirmation seeds 2000-2029, no swap outage), in the fluid and the queue "
        "model. Markers are means over seeds; bars are 95 % bootstrap intervals over seeds. "
        "Dotted lines are the thresholds of the adoption rule fixed before the study was run."),
    "m4c-forecast-overshoot": (
        "Forecasting defect (simulated). At the start of the uncongested phase the offered "
        "load steps from 0 to 5.41 Mbit/s (5.2 Mbit/s of payload in frame bits) on the "
        "10 Mbit/s bottleneck. The damped-trend forecast overshoots to 8.3 Mbit/s, the "
        "predicted utilization crosses the 0.8 leave threshold, and AdaptiveFlow leaves the "
        "default route although it is 54 % utilized. With 5.2 Mbit/s the overshoot stays "
        "just below the threshold, which is why the M4A test did not catch it."),
    "m4c-protocol-design": (
        "Design of the frozen live protocol. Each block uses one workload seed and runs all "
        "four arms in an order randomised from the block seed. The first three blocks are a "
        "variance pilot that fixes the final number of blocks (10 to 20) by a pre-declared "
        "formula; they are not used to fit anything. Model predictions are registered before "
        "the first trial and compared with the measurements afterwards."),
}


def figure_model_validation(validation: Mapping[str, Any]):
    fig = _figure((7.2, 3.8), [
        "RECORDED: values reported from the M4B recorded-data run. SIMULATED: planned "
        "workload (seed 42) in frame bits; not the recorded trace.",
        "Left panel: CALIBRATION set (conventional). Right panel: EVALUATION set (reactive). "
        "No parameter was fitted; the comparison is not blind.",
    ])
    axes = fig.subplots(1, 2)
    rows = validation["rows"]
    for ax, policy, title in ((axes[0], "conventional", "Conventional - CALIBRATION"),
                              (axes[1], "reactive", "Reactive - EVALUATION")):
        mine = [r for r in rows if r["policy"] == policy]
        recorded = mine[0]["recorded_congested_loss_pct"]
        ax.bar(0, recorded, width=0.7, color=RECORDED_COLOR, zorder=2)
        ax.annotate(f"{recorded:.2f}", (0, recorded), xytext=(0, 2), textcoords="offset points",
                    ha="center", va="bottom", fontsize=7.5)
        for x, key in enumerate(MODEL_STYLE, start=1):
            row = next(r for r in mine if (r["model"], r["switch_outage_s"]) == key)
            value = row["simulated_congested_loss_pct"]
            color, hatch, _label = MODEL_STYLE[key]
            ax.bar(x, value, width=0.7, color=color, hatch=hatch, edgecolor="black",
                   linewidth=0.5, zorder=2)
            ax.annotate(f"{value:.2f}\n({row['simulated_route_changes']} ch.)", (x, value),
                        xytext=(0, 2), textcoords="offset points", ha="center", va="bottom",
                        fontsize=6.5)
        ax.set_xticks(range(5))
        ax.set_xticklabels(["Rec.", "Fluid\n0.1 s", "Fluid\n0 s", "Queue\n0.1 s", "Queue\n0 s"],
                           fontsize=7.5)
        ax.tick_params(axis="x", length=0)
        ax.set_title(title, fontsize=9, loc="left")
        ax.set_ylim(0, 42)
        _clean(ax)
    axes[0].set_ylabel("Congested-phase loss (%)")
    axes[1].annotate(f"Recorded route changes: {mine[0]['recorded_route_changes']}",
                     (0.98, 0.95), xycoords="axes fraction", ha="right", va="top", fontsize=7.5)
    from matplotlib.patches import Patch
    handles = [Patch(facecolor=RECORDED_COLOR, label="Recorded")] + [
        Patch(facecolor=c, hatch=h, edgecolor="black", linewidth=0.5, label=label)
        for c, h, label in MODEL_STYLE.values()]
    _legend(fig, handles, ncol=3)
    return fig


def figure_queue_mechanism(series: Mapping[str, Mapping[str, list]]):
    fig = _figure((7.2, 4.4), [
        "SIMULATED: queue model, planned workload (seed 42) in frame bits on diamond-v1, no "
        "swap outage. Not measurements.",
    ])
    axes = fig.subplots(2, 2, sharex=True, height_ratios=[1.0, 1.0])
    for column, key in enumerate(("conventional", "reactive")):
        data = series[key]
        t = data["time_s"]
        top, bottom = axes[0][column], axes[1][column]
        top.plot(t, data["demand_mbit"], color=GREY, linewidth=1.0, linestyle="--",
                 label="Offered")
        top.plot(t, data["delivered_mbit"], color=COLORS[key], linewidth=1.4, label="Delivered")
        bottom.fill_between(t, data["backlog_packets"], step="post", color=COLORS[key],
                            alpha=0.55, linewidth=0)
        bottom.axhline(1000, color="black", linewidth=0.8, linestyle=":")
        for ax in (top, bottom):
            on = data["on_default"]
            start = None
            for k, flag in enumerate(on + [False]):
                if flag and start is None:
                    start = k
                elif not flag and start is not None:
                    if key == "reactive":
                        ax.axvspan(t[start], t[min(k, len(t) - 1)], color="#DDDDDD", zorder=0,
                                   linewidth=0)
                    start = None
            ax.set_xlim(35, 62)
            _clean(ax)
        top.set_title(VARIANT_LABELS[key], fontsize=9, loc="left")
        top.set_ylim(0, 27)
        bottom.set_ylim(0, 1150)
        bottom.set_xlabel("Elapsed time since trial start (s)")
    axes[0][0].set_ylabel("Rate (Mbit/s)")
    axes[1][0].set_ylabel("Bottleneck backlog\n(packets; dotted: limit)")
    axes[0][0].legend(fontsize=7.5, frameon=False, loc="upper left")
    axes[0][1].text(0.99, 0.03, "grey: on the default route; delivered can exceed\n"
                    "offered while a queue on the old route drains",
                    transform=axes[0][1].transAxes, ha="right", va="bottom", fontsize=6.5,
                    color=GREY)
    return fig


def figure_outage_bound(bounds: Mapping[str, Any], fluid_curve: Sequence[Mapping[str, float]]):
    fig = _figure((7.0, 3.6), [
        "SIMULATED predictions; the bound is an INFERENCE FROM EVALUATION DATA (recorded "
        "reactive loss reported as 0 %). Horizontal axis is logarithmic; 0 s is drawn at the "
        "left edge.",
    ])
    ax = fig.subplots()
    floor = 3e-5
    queue_curve = bounds["curve"]
    for curve, color, marker, label in ((queue_curve, "#009E73", "^", "Queue model"),
                                        (fluid_curve, "#E69F00", "s", "Fluid model")):
        xs = [max(p["outage_s"], floor) for p in curve]
        ax.plot(xs, [p["congested_loss_pct"] for p in curve], color=color, marker=marker,
                markerfacecolor="white", linewidth=1.4, label=label)
    ax.axhspan(0, 0.005, color="#555555", alpha=0.35, linewidth=0,
               label="Consistent with 0.00 % (two decimals)")
    ax.axhspan(0, 0.5, color="#555555", alpha=0.12, linewidth=0,
               label="Consistent with 0 % (integer)")
    ax.set_xscale("log")
    ax.set_xlim(floor * 0.8, 0.4)
    ax.set_ylim(-0.5, 36)
    ax.set_xlabel("Assumed route-swap outage per change (s)")
    ax.set_ylabel("Predicted reactive congested-phase loss (%)")
    ax.legend(fontsize=7.5, frameon=False, loc="upper left")
    _clean(ax)
    return fig


def figure_model_dependence(confirmation: Mapping[str, Any]):
    fig = _figure((7.2, 5.4), [
        "SIMULATED on SYNTHETIC demand (M4B suite), confirmation seeds 2000-2029. Not "
        "measurements. Queueing delay is defined only in the queue model.",
    ])
    keys = ("conventional", "reactive", "adaptiveflow-r1")
    topologies = list(TOPOLOGY_LABEL)
    rows = (("fluid@0.1", "Fluid, 0.1 s outage"), ("queue@0.0", "Queue, no outage"))
    metrics = (("loss_pct", "Loss (%)"), ("p95_queue_delay_ms", "p95 queueing delay (ms)"),
               ("route_changes", "Route changes (symlog)"))
    axes = fig.subplots(2, 3)
    width = 0.26
    for r, (run_key, run_label) in enumerate(rows):
        block = confirmation["runs"][run_key]["by_topology"]
        for c, (metric, ylabel) in enumerate(metrics):
            ax = axes[r][c]
            if r == 0:
                ax.set_title(ylabel, fontsize=9, loc="left")
            if metric not in block[topologies[0]][keys[0]]:
                ax.text(0.5, 0.5, "not defined in\nthe fluid model", ha="center", va="center",
                        transform=ax.transAxes, fontsize=8, color=GREY)
                ax.set_xticks([])
                ax.set_yticks([])
                _clean(ax)
                continue
            for i, topology in enumerate(topologies):
                for j, key in enumerate(keys):
                    stat = block[topology][key][metric]
                    x = i + (j - 1) * width
                    ax.bar(x, stat["mean"], width=width, color=COLORS.get(key, "#009E73"),
                           hatch=HATCHES.get(key, "...."), edgecolor="black", linewidth=0.4,
                           zorder=2)
                    ax.plot([x, x], stat["ci95"], color="black", linewidth=0.7, zorder=3)
                    if stat["mean"] == 0.0:
                        ax.annotate("0", (x, 0), xytext=(0, 1), textcoords="offset points",
                                    ha="center", va="bottom", fontsize=6, color=GREY)
            ax.set_xticks(range(len(topologies)))
            ax.set_xticklabels([TOPOLOGY_LABEL[t] for t in topologies], fontsize=6.5)
            ax.tick_params(axis="x", length=0)
            if metric == "route_changes":
                ax.set_yscale("symlog", linthresh=1.0)
                ax.set_ylim(0, 300)
                ax.set_yticks([0, 1, 10, 100])
                ax.set_yticklabels(["0", "1", "10", "100"])
            else:
                ax.set_ylim(bottom=0)
            _clean(ax)
        axes[r][0].set_ylabel(run_label, fontsize=9)
    from matplotlib.patches import Patch
    labels = {**VARIANT_LABELS, "adaptiveflow-r1": "AdaptiveFlow (r1)"}
    _legend(fig, [Patch(facecolor=COLORS.get(k, "#009E73"), hatch=HATCHES.get(k, "...."),
                        edgecolor="black", linewidth=0.5, label=labels[k]) for k in keys], ncol=3)
    return fig


def figure_r1_vs_original(confirmation: Mapping[str, Any]):
    from .m4c import PRIMARY_OUTAGE_S, R1_RULE

    fig = _figure((7.2, 3.6), [
        "SIMULATED on SYNTHETIC demand, confirmation seeds 2000-2029, no swap outage. "
        "Intervals: 95 % bootstrap over seeds (seed variation only).",
    ])
    axes = fig.subplots(1, 2, sharey=True)
    topologies = list(TOPOLOGY_LABEL)
    for ax, metric, xlabel, threshold in (
        (axes[0], "loss_pct", "r1 - original: loss (pp)", R1_RULE["max_topology_loss_increase_pp"]),
        (axes[1], "route_changes", "r1 - original: route changes", 0.0),
    ):
        for offset, (model, marker, color) in enumerate((("fluid", "s", "#E69F00"),
                                                          ("queue", "^", "#009E73"))):
            block = confirmation["runs"][f"{model}@{PRIMARY_OUTAGE_S}"]
            for i, topology in enumerate(topologies):
                stat = block["r1_minus_original_by_topology"][topology][metric]
                y = i + (offset - 0.5) * 0.3
                ax.plot(stat["ci95"], [y, y], color=color, linewidth=1.2)
                ax.plot([stat["mean"]], [y], marker=marker, color=color, markerfacecolor="white",
                        markersize=6, linestyle="none",
                        label=f"{model.capitalize()} model" if i == 0 else None)
        ax.axvline(0, color=GREY, linewidth=0.8, linestyle="--")
        ax.axvline(threshold, color="black", linewidth=0.8, linestyle=":")
        ax.set_xlabel(xlabel)
        ax.grid(True, axis="x", alpha=0.3, linestyle="--")
        ax.grid(False, axis="y")
        _clean(ax)
    axes[0].set_yticks(range(len(topologies)))
    axes[0].set_yticklabels([TOPOLOGY_LABEL[t].replace("\n", " ") for t in topologies])
    axes[0].invert_yaxis()
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside upper center", ncol=2, frameon=False, fontsize=8.5)
    return fig


def figure_forecast_overshoot(trace: Sequence[Mapping[str, float]], change_time_s: float):
    fig = _figure((7.0, 3.4), [
        "SIMULATED: original AdaptiveFlow, queue model, planned workload (seed 42) in frame bits. "
        "Predicted utilization of the default route = point forecast / 10 Mbit/s.",
    ])
    ax = fig.subplots()
    t = [p["time_s"] for p in trace]
    ax.step(t, [p["demand_bps"] / 1e6 for p in trace], where="post", color=GREY, linewidth=1.3,
            label="Offered load (simulated input)")
    ax.plot(t, [p["demand_point_bps"] / 1e6 for p in trace], color="#009E73", marker="^",
            markersize=4, markerfacecolor="white", linewidth=1.3, label="Point forecast")
    ax.axhline(8.0, color="black", linewidth=0.9, linestyle=":",
               label="Leave threshold (0.8 x 10 Mbit/s)")
    ax.axvline(change_time_s, color=COLORS["reactive"], linewidth=1.0, linestyle="--",
               label="AdaptiveFlow leaves the default route")
    ax.set_xlim(8, 16)
    ax.set_ylim(0, 10)
    ax.set_xlabel("Elapsed time since trial start (s)")
    ax.set_ylabel("Rate (Mbit/s)")
    ax.legend(fontsize=7.5, frameon=False, loc="lower right")
    _clean(ax)
    return fig


def figure_protocol_design():
    fig = _figure((7.2, 3.4), [
        "Schematic of the frozen protocol (docs/m4c-experimental-protocol.md). No data.",
    ])
    ax = fig.subplots()
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 4.2)
    ax.axis("off")

    def box(x, y, w, h, text, color="#FFFFFF"):
        from matplotlib.patches import FancyBboxPatch
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.04", facecolor=color,
                                    edgecolor="black", linewidth=0.8))
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=7.2)

    def arrow(x0, y0, x1, y1):
        ax.annotate("", (x1, y1), (x0, y0), arrowprops=dict(arrowstyle="->", lw=0.9))

    box(0.1, 2.9, 2.2, 1.0, "Pre-registration\nprotocol + model\npredictions frozen", "#F2F2F2")
    box(2.8, 2.9, 2.0, 1.0, "Pilot: blocks\n3001-3003\n(variance only)", "#E8F4FA")
    box(5.3, 2.9, 2.0, 1.0, "Sample size\nN = 10..20 blocks\n(fixed formula)", "#F2F2F2")
    box(7.8, 2.9, 2.1, 1.0, "Confirmatory\nblocks to N\n(evaluation)", "#E8F6EF")
    arrow(2.3, 3.4, 2.8, 3.4)
    arrow(4.8, 3.4, 5.3, 3.4)
    arrow(7.3, 3.4, 7.8, 3.4)
    ax.text(0.1, 2.35, "One block = one workload seed x one topology; arms in randomised order:",
            fontsize=7.5)
    arms = ["Conventional", "Reactive", "AdaptiveFlow r1", "r1, no forecast"]
    for i, arm in enumerate(arms):
        box(0.1 + i * 2.45, 1.3, 2.2, 0.7, arm, "#FFFFFF")
    ax.text(0.1, 0.75, "Per trial: startup check -> trial -> teardown check -> exclusion "
            "rules -> metrics", fontsize=7.5)
    ax.text(0.1, 0.3, "Analysis: paired by block; exact Wilcoxon signed-rank; Holm across "
            "primary hypotheses; model predictions scored separately", fontsize=7.5)
    return fig


def generate_m4c_figures(
    *,
    validation: Mapping[str, Any],
    bounds: Mapping[str, Any],
    fluid_curve: Sequence[Mapping[str, float]],
    mechanism: Mapping[str, Mapping[str, list]],
    confirmation: Mapping[str, Any],
    overshoot_trace: Sequence[Mapping[str, float]],
    overshoot_change_s: float,
    output_dir: "str | os.PathLike[str]",
    formats: Sequence[str] = ("pdf", "svg", "png"),
) -> list[str]:
    plt = _plt()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    figures = {
        "m4c-model-validation": figure_model_validation(validation),
        "m4c-queue-mechanism": figure_queue_mechanism(mechanism),
        "m4c-outage-bound": figure_outage_bound(bounds, fluid_curve),
        "m4c-model-dependence": figure_model_dependence(confirmation),
        "m4c-r1-vs-original": figure_r1_vs_original(confirmation),
        "m4c-forecast-overshoot": figure_forecast_overshoot(overshoot_trace, overshoot_change_s),
        "m4c-protocol-design": figure_protocol_design(),
    }
    written = []
    for key, fig in figures.items():
        for fmt in formats:
            path = out / f"{key}.{fmt}"
            fig.savefig(os.fspath(path), format=fmt, bbox_inches=None,
                        **({"dpi": 300} if fmt == "png" else {}))
            written.append(str(path))
        plt.close(fig)
    captions = ["# M4C figure captions", ""]
    for key in M4C_FIGURE_KEYS:
        captions += [f"## {key}", "", CAPTIONS[key], ""]
    (out / "captions.md").write_text("\n".join(captions), encoding="utf-8")
    written.append(str(out / "captions.md"))
    return written
