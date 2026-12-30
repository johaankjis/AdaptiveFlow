#!/usr/bin/env python3
"""M6A.2 measured analysis CLI: run directories or block/session logs to a
measured analysis document.

Offline and read-only: no Mininet, OVS, controller, ``tc``, ``iperf3`` or
``ping`` process is started, and no run directory is modified.

    python3 scripts/run_m6a2_analysis.py <input> [<input> ...] --output-dir DIR

Each input is a trial run directory (contains ``summary.json``), a block
directory (contains ``block_log.json``) or a session directory (contains
``session_log.json``); session logs are expanded to their block
directories, and block logs to their trial run directories.

Historical fallback (operator-reported recorded values, descriptive; no
inputs and nothing read from /tmp):

    python3 scripts/run_m6a2_analysis.py --recorded-summary --output-dir DIR

Exit status: 0 the analysis was written; 2 a refusal (mixed measured and
synthetic/offline inputs, missing or unreadable inputs, an existing
output directory) -- nothing is written on exit 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from adaptiveflow import measured_analysis as ma  # noqa: E402
from adaptiveflow.block_runner import BLOCK_LOG_FILENAME  # noqa: E402
from adaptiveflow.session_runner import SESSION_LOG_FILENAME  # noqa: E402

PROG = "run_m6a2_analysis"
EXIT_OK, EXIT_REFUSED = 0, 2
HISTORICAL_JSON = "historical-recorded-summary.json"
HISTORICAL_MD = "historical-recorded-summary.md"
ANALYSIS_JSON = "analysis.json"
ANALYSIS_MD = "analysis.md"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", nargs="*", type=Path,
                        help="trial run directories, block directories or session directories")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="new directory for the analysis outputs (must not exist)")
    parser.add_argument("--reordering-capability", choices=("ok", "fail"), default="ok",
                        help="the recorded controlled reordering capability decision "
                             "(amendment 1 section 1.2); 'fail' selects the registered "
                             "three-test Holm family. Default ok (full five-test family)")
    parser.add_argument("--recorded-summary", "--historical", action="store_true",
                        help="write the operator-reported recorded M4B summary "
                             "(adaptiveflow.validation.RECORDED_M4B; no inputs needed): "
                             "measured-operator-reported-summary, never confirmatory")
    return parser


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def expand_inputs(
    inputs: "Sequence[Path]",
    *,
    log_reader: Callable[[Path], Any] = _read_json,
) -> list[Path]:
    """Resolve each input to the list of trial run directories it stands for.

    A session log expands to its block directories (each holding a block
    log); a block log expands to its trial run directories; a trial run
    directory stands for itself.
    """
    trial_dirs: list[Path] = []
    seen: set[Path] = set()
    for raw in inputs:
        path = Path(raw)
        if (path / SESSION_LOG_FILENAME).is_file():
            session_log = log_reader(path / SESSION_LOG_FILENAME)
            for block in session_log.get("blocks", []):
                block_dir = path / str(block.get("output_dir"))
                trial_dirs.extend(_expand_block(block_dir, log_reader=log_reader))
        elif (path / BLOCK_LOG_FILENAME).is_file():
            trial_dirs.extend(_expand_block(path, log_reader=log_reader))
        elif (path / "summary.json").is_file():
            trial_dirs.append(path)
        else:
            raise ma.AnalysisRefusal(
                f"input {path} is neither a trial run directory (summary.json), "
                f"a block directory ({BLOCK_LOG_FILENAME}) nor a session directory "
                f"({SESSION_LOG_FILENAME})"
            )
    for trial_dir in trial_dirs:
        resolved = trial_dir.resolve()
        if resolved in seen:
            raise ma.AnalysisRefusal(
                f"trial run directory {trial_dir} appears more than once in the inputs"
            )
        seen.add(resolved)
    return trial_dirs


def _expand_block(
    block_dir: Path,
    *,
    log_reader: Callable[[Path], Any],
) -> list[Path]:
    log = log_reader(block_dir / BLOCK_LOG_FILENAME)
    return [
        block_dir / str(trial["run_dir"])
        for trial in log.get("trials", [])
        if trial.get("run_dir") is not None
    ]


def _dump(document: Mapping[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def render_analysis_markdown(document: Mapping[str, Any]) -> str:
    """Render the analysis document as a short deterministic Markdown report."""
    lines: list[str] = []
    kind = document.get("analysis_kind")
    lines.append("# M6A.2 measured analysis")
    lines.append("")
    lines.append(f"Analysis kind: **{kind}** (schema `{document.get('schema')}`).")
    lines.append(f"Amendment: `{document.get('amendment_id')}` "
                 f"({document.get('amendment_status')}); protocol "
                 f"`{document.get('protocol_id')}`.")
    lines.append("")
    lines.append(f"Confirmatory: **{document.get('confirmatory')}**.")
    lines.append(f"Reordering fallback (three-test Holm family): "
                 f"**{document.get('reordering_fallback')}**.")
    lines.append(f"Active hypotheses: {', '.join(document.get('active_hypotheses') or [])}.")
    lines.append("")
    lines.append(f"Confirmatory rule: {document.get('confirmatory_rule')}")
    if document.get("preliminary_reasons"):
        lines.append("")
        lines.append("Preliminary (descriptive) reasons:")
        for reason in document["preliminary_reasons"]:
            lines.append(f"- {reason}")
    inputs = document.get("inputs") or {}
    lines.append("")
    lines.append(f"Inputs: {inputs.get('trial_count')} trial(s); capture kinds "
                 f"{', '.join(str(k) for k in inputs.get('capture_kinds', []))}.")
    lines.append("")
    lines.append("## Exclusions (per trial)")
    lines.append("")
    excluded = [t for t in inputs.get("trials", []) if not t.get("eligible")]
    if not excluded:
        lines.append("_None: every loaded trial is eligible._")
    else:
        lines.append("| run | seed | topology | arm | capture kind | reason |")
        lines.append("|---|---|---|---|---|---|")
        for trial in excluded:
            reasons = "; ".join(trial.get("exclusion_reasons") or ["ineligible"])
            lines.append(
                f"| `{trial.get('run_dir')}` | {trial.get('seed')} | "
                f"{trial.get('topology')} | {trial.get('arm')} | "
                f"{trial.get('capture_kind')} | {reasons} |"
            )
    lines.append("")
    lines.append("## Eligible four-arm blocks")
    lines.append("")
    eligible = document.get("eligible_blocks_by_topology") or {}
    if not any(eligible.values()):
        lines.append("_None._")
    else:
        lines.append("| topology | eligible block seeds |")
        lines.append("|---|---|")
        for topo, seeds in sorted(eligible.items()):
            lines.append(f"| {topo} | {', '.join(str(seed) for seed in seeds)} |")
    lines.append("")
    lines.append("## Per-block measured values (registered metrics)")
    lines.append("")
    per_block = (document.get("descriptive") or {}).get("per_block_values") or []
    if not per_block:
        lines.append("_None._")
    else:
        header = ["seed", "topology"]
        for arm in ma.ARMS:
            header.append(arm)
        lines.append("| " + " | ".join(header) + " |")
        lines.append("|" + "---|" * len(header))
        for block in per_block:
            row = [str(block.get("seed")), str(block.get("topology"))]
            for arm in ma.ARMS:
                metrics_record = (block.get("metrics") or {}).get(arm) or {}
                row.append(
                    "loss {0:.2f}% / reorder {1:.3f}% / routes {2} / p95 {3:.2f} ms".format(
                        metrics_record.get("congested_loss_pct"),
                        metrics_record.get("reordering_pct"),
                        metrics_record.get("route_changes"),
                        metrics_record.get("congested_p95_rtt_ms"),
                    )
                    if metrics_record
                    else "-"
                )
            lines.append("| " + " | ".join(row) + " |")
    paired = document.get("paired_differences") or {}
    lines.append("")
    lines.append("## Paired differences (adaptiveflow-r1 - comparator)")
    lines.append("")
    if not paired:
        lines.append("_None (descriptive only; no confirmatory family was run)._")
    else:
        lines.append("| hypothesis | metric | comparator | N | differences |")
        lines.append("|---|---|---|---|---|")
        for hyp_id in document.get("active_hypotheses") or []:
            spec = ma.PRIMARY_HYPOTHESES[hyp_id]
            diffs = paired.get(hyp_id) or []
            rendered = ", ".join(f"{value:.4f}" for value in diffs)
            lines.append(
                f"| {hyp_id} | {spec['metric']} | {spec['comparator']} | "
                f"{len(diffs)} | {rendered} |"
            )
    primary = document.get("primary_family")
    lines.append("")
    lines.append("## Confirmatory family (exact signed-rank, Holm, Hodges-Lehmann)")
    lines.append("")
    if primary is None:
        lines.append(
            "_Not run: the input set does not meet the confirmatory rule "
            "(preliminary, descriptive only; no p-values, no significance claims)._"
        )
    else:
        lines.append(f"FWER alpha {primary.get('fwer_alpha')}, CI alpha "
                     f"{primary.get('ci_alpha')}, family "
                     f"{primary.get('family_size', len(primary.get('hypotheses') or {}))}.")
        lines.append("")
        lines.append("| hypothesis | m | z (zeros) | W+ | exact p_left | Holm adj. | rejected | HL estimate | 95% CI |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for hyp_id, entry in sorted((primary.get("hypotheses") or {}).items()):
            test = entry.get("test") or {}
            holm = entry.get("holm") or {}
            hl = entry.get("hodges_lehmann") or {}
            ci = (
                "unbounded (-inf, +inf)"
                if hl.get("unbounded")
                else f"[{hl.get('lower')}, {hl.get('upper')}]"
                + ("" if hl.get("is_contiguous", True) else " (non-contiguous hull)")
            )
            lines.append(
                f"| {hyp_id} | {test.get('n_nonzero')} | {test.get('n_zeros')} | "
                f"{test.get('w_plus')} | {test.get('p_value')} | "
                f"{holm.get('adjusted_p')} | {holm.get('rejected')} | "
                f"{hl.get('estimate')} | {ci} |"
            )
    s5 = document.get("s5") or {}
    lines.append("")
    lines.append("## S5 matched-seed prediction scoring (secondary)")
    lines.append("")
    if not (s5.get("result") or {}):
        lines.append(f"_Not scored: {s5.get('reason', 'no eligible measured blocks')}._")
    else:
        result = s5["result"]
        lines.append(f"Common denominator: {result.get('common_denominator')} of "
                     f"{result.get('total_grid_cells')} grid cells; unscored cells: "
                     f"{len(result.get('unscored_cells') or [])}.")
        lines.append("")
        lines.append("| model | correct | denominator | proportion |")
        lines.append("|---|---|---|---|")
        for model, summary in sorted((result.get("models") or {}).items()):
            lines.append(
                f"| {model} | {summary.get('correct')} | {summary.get('denominator')} | "
                f"{summary.get('proportion')} |"
            )
    lines.append("")
    lines.append("_No p-value in this document is labelled confirmatory unless the "
                 "analysis kind above is measured-confirmatory; evidence labels "
                 "(measured / simulated / synthetic) are never mixed._")
    return "\n".join(lines) + "\n"


def render_historical_markdown(document: Mapping[str, Any]) -> str:
    """Render the recorded operator-reported summary as Markdown."""
    lines: list[str] = []
    lines.append("# M6A.2 recorded summary (operator-reported, descriptive)")
    lines.append("")
    lines.append(f"Analysis kind: **{document.get('analysis_kind')}** "
                 f"(schema `{document.get('schema')}`).")
    lines.append(f"Source: `{document.get('recording_source')}` "
                 f"(sha256 `{document.get('recording_source_sha256')}`), "
                 f"recorded by the {document.get('recorded_by')}.")
    lines.append("Only the operator-reported recorded M4B values frozen in "
                 "`adaptiveflow/validation.py` `RECORDED_M4B` appear here; the raw "
                 "recordings are on the operator's Ubuntu host and are **not** in this "
                 "repository.")
    lines.append("")
    lines.append("| arm | set | runs | recorded congested-phase loss % | recorded route changes |")
    lines.append("|---|---|---|---|---|")
    for arm, values in sorted((document.get("arms") or {}).items()):
        lines.append(
            f"| {arm} | {values.get('set')} | "
            f"{', '.join(values.get('runs', []))} | "
            f"{values.get('recorded_congested_loss_pct')} | "
            f"{values.get('recorded_route_changes')} |"
        )
    lines.append("")
    lines.append("## Interpretation caveats")
    lines.append("")
    for caveat in document.get("interpretation_caveats") or []:
        lines.append(f"- {caveat}")
    lines.append("")
    lines.append("## Confirmatory eligibility: NOT eligible")
    lines.append("")
    for reason in (document.get("confirmatory_eligibility") or {}).get("reasons") or []:
        lines.append(f"- {reason}")
    for note in document.get("notes") or []:
        lines.append(f"- Note: {note}")
    return "\n".join(lines) + "\n"


def main(
    argv: "list[str] | None" = None,
    *,
    loader: "Callable[..., Mapping[str, Any]] | None" = None,
    log_reader: Callable[[Path], Any] = _read_json,
    recorded_summary: Callable = ma.recorded_operator_summary,
) -> int:
    """Run the CLI. ``loader`` and the readers are injectable test seams."""
    args = build_parser().parse_args(argv)
    output_dir = Path(args.output_dir)
    if output_dir.exists():
        print(f"{PROG}: error: output directory {output_dir} already exists; "
              "nothing was written", file=sys.stderr)
        return EXIT_REFUSED
    for path in args.inputs:
        if not Path(path).is_dir():
            print(f"{PROG}: error: input {path} is not a readable directory",
                  file=sys.stderr)
            return EXIT_REFUSED

    load: Callable[..., Mapping[str, Any]] = loader or ma.load_measured_trial
    try:
        if args.recorded_summary:
            if args.inputs:
                raise ma.AnalysisRefusal(
                    "--recorded-summary takes no inputs: it quotes only "
                    "adaptiveflow/validation.py RECORDED_M4B"
                )
            document = recorded_summary()
            json_name, markdown_name = HISTORICAL_JSON, HISTORICAL_MD
            markdown = render_historical_markdown(document)
        else:
            trial_dirs = expand_inputs(args.inputs, log_reader=log_reader)
            if not trial_dirs:
                raise ma.AnalysisRefusal("no trial run directories were resolved")
            records = [load(trial_dir) for trial_dir in trial_dirs]
            document = ma.analyze_measured(
                records,
                reordering_fallback=args.reordering_capability == "fail",
            )
            json_name, markdown_name = ANALYSIS_JSON, ANALYSIS_MD
            markdown = render_analysis_markdown(document)
    except ma.AnalysisRefusal as refusal:
        print(f"{PROG}: refused: {refusal}; nothing was written", file=sys.stderr)
        return EXIT_REFUSED

    output_dir.mkdir(parents=True)
    (output_dir / json_name).write_text(_dump(document), encoding="utf-8")
    (output_dir / markdown_name).write_text(markdown, encoding="utf-8")
    print(json.dumps({
        "output_dir": str(output_dir),
        "analysis_kind": document.get("analysis_kind"),
        "confirmatory": document.get("confirmatory"),
        "wrote": [json_name, markdown_name],
    }))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())