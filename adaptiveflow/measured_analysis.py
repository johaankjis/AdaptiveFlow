"""M6A.2 measured-results analysis over the frozen M4C/Amendment-1 primitives.

Scope and provenance
====================

This module is the **measured-data** analysis entry point demanded by the
M6A.1 runbook's readiness verdict ("a measured-analysis entry point with
measured provenance is needed before pilot sample sizing").  It contains
**no statistics of its own**: every confirmatory computation (exact
left-tailed conditional Wilcoxon signed-rank test, Holm step-down,
Hodges-Lehmann estimate and exact two-sided 95% test-inversion CI, the
internal-pilot sample-size rule and the S5 matched-seed scoring) is
delegated to the frozen primitives in :mod:`adaptiveflow.amendment_analysis`,
which are imported READ-ONLY and never modified.

Input gate (per trial run directory)
------------------------------------

Every trial is loaded through :func:`mapleleaf.measurement_collection.collect_capture`
with ``source_execution_mode="live-mininet"`` (injectable for tests).  A
trial is **eligible for confirmatory analysis** only when *all* of the
following hold; every failure is recorded with an objective reason and
nothing is ever imputed:

* the capture collects ``ready`` with ``capture_kind == "measured"``
  (a fixture-marked capture is ``synthetic`` and is never eligible here);
* ``summary.json`` has ``execution_mode == "live-mininet"``;
* ``summary.policy_execution.execution_verified`` is true;
* policy identity is consistent (summary ``policy_id`` ==
  ``policy_execution.configured_policy`` == the manifest's policy id, and
  the policy maps to one of the four frozen M4C arms);
* the manifest notes record a confirmatory purpose (``pilot`` or
  ``formal``; a ``non-pilot-validation`` run is NEVER eligible) and,
* the seed is one of the protocol seeds ``3001..3040``.

Whole-block exclusion
----------------------

Following amendment 1 section 4, a whole four-arm ``(seed, topology)``
block is excluded when *any* of its arms is missing or ineligible; the
eligible block for the *other* topology on the same seed is retained.

Analysis kinds (never mixed)
----------------------------

* ``measured-confirmatory`` -- only when **all** active hypotheses'
  required blocks are eligible **and** the number of eligible complete
  blocks per topology meets the amendment's rule (the frozen pilot
  sample-size rule, or an explicitly injected committed ``N`` in
  ``[10, 20]``).  Carries the frozen confirmatory family output.
* ``measured-descriptive`` -- a measured (or partially measured) input
  set that does not meet the confirmatory rule: counts, medians and
  per-block values only, **preliminary**, with **no p-values** and no
  significance claim.
* ``synthetic-offline`` -- an input set whose captures are all synthetic
  fixtures.  Mixing measured and synthetic/offline inputs in one
  analysis is **refused** (:class:`AnalysisRefusal`, CLI exit 2).
* ``measured-operator-reported-summary`` -- the deadline fallback
  (:func:`recorded_operator_summary`): the operator-reported recorded
  M4B values frozen in :data:`adaptiveflow.validation.RECORDED_M4B` and
  nothing else.  The raw recordings live on the operator's Ubuntu host
  and are **not** in this repository; the summary values are explicitly
  **not eligible for confirmatory analysis**.  The run directories of the
  same names under ``/tmp/mdemo-study-artifacts`` are synthetic fixtures
  (``execution_mode: offline-dry-run``) and are **never** labelled
  measured.

Float sums that reach any output document go through
:func:`mapleleaf.numeric.sequential_float_sum`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from mapleleaf import metrics
from mapleleaf.manifest import read_manifest
from mapleleaf.measurement_collection import collect_capture
from mapleleaf.numeric import sequential_float_sum

from .amendment_analysis import (
    ACTIVE_FAMILY_FULL,
    ACTIVE_FAMILY_REORDERING_FALLBACK,
    AMENDMENT_ID,
    AMENDMENT_STATUS,
    MAX_BLOCKS,
    MIN_BLOCKS,
    PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY,
    PRIMARY_HYPOTHESES,
    PROTOCOL_ID,
    TOPOLOGIES,
    analyze_primary_family,
    compute_pilot_sample_size,
    score_s5_matched_seeds,
)
from .block_runner import (
    PURPOSE_FORMAL,
    PURPOSE_PILOT,
    PROTOCOL_ARM_POLICY,
    PROTOCOL_SEEDS,
)
from .m4c import PROTOCOL
from .validation import RECORDED_M4B

__all__ = [
    "ACTIVE_FAMILY_FULL",
    "ACTIVE_FAMILY_REORDERING_FALLBACK",
    "AMENDMENT_ID",
    "AMENDMENT_STATUS",
    "ANALYSIS_SCHEMA",
    "AnalysisRefusal",
    "ARMS",
    "CONFIRMATORY_PURPOSES",
    "HISTORICAL_SUMMARY_SCHEMA",
    "KIND_MEASURED_CONFIRMATORY",
    "KIND_MEASURED_DESCRIPTIVE",
    "KIND_OPERATOR_REPORTED",
    "KIND_SYNTHETIC_OFFLINE",
    "MAX_BLOCKS",
    "METRIC_KEYS",
    "MIN_BLOCKS",
    "PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY",
    "PROTOCOL_ID",
    "RECORDED_M4B",
    "SOURCE_EXECUTION_MODE",
    "TOPOLOGIES",
    "TRIAL_RECORD_SCHEMA",
    "analyze_measured",
    "load_measured_trial",
    "recorded_operator_summary",
]

#: The analysis document schema (new M6A.2, Track B).
ANALYSIS_SCHEMA = "mapleleaf.m6a2-measured-analysis-v1"
#: The per-trial record schema embedded in the analysis document.
TRIAL_RECORD_SCHEMA = "mapleleaf.m6a2-measured-trial-record-v1"
#: The recorded (operator-reported) summary schema.
HISTORICAL_SUMMARY_SCHEMA = "mapleleaf.m6a2-historical-recorded-summary-v1"

KIND_MEASURED_CONFIRMATORY = "measured-confirmatory"
KIND_MEASURED_DESCRIPTIVE = "measured-descriptive"
KIND_SYNTHETIC_OFFLINE = "synthetic-offline"
#: The operator-reported recorded M4B values (adaptiveflow.validation.
#: RECORDED_M4B): measured in the sense of recorded by the operator, but
#: summary values only -- never eligible for confirmatory analysis.
KIND_OPERATOR_REPORTED = "measured-operator-reported-summary"

SOURCE_EXECUTION_MODE = "live-mininet"
CONFIRMATORY_PURPOSES = (PURPOSE_PILOT, PURPOSE_FORMAL)
#: The frozen M4C arm names (protocol-level).
ARMS: tuple[str, ...] = tuple(PROTOCOL["arms"])

#: Per-trial metric keys extracted from the capture document and summary
#: (registered definitions, amendment section 5.1).
METRIC_KEYS: tuple[str, ...] = (
    "congested_loss_pct",
    "uncongested_loss_pct",
    "congested_goodput_bps",
    "uncongested_goodput_bps",
    "route_changes",
    "reordering_pct",
    "congested_p95_rtt_ms",
    "uncongested_mean_rtt_ms",
)

#: The dynamic arms whose route changes are corroborated against the
#: capture's decision/rule-application evidence (amendment 5.1.3).
_DYNAMIC_ARMS = frozenset(
    {"reactive", "adaptiveflow-r1", "adaptiveflow-r1-no-forecast"}
)

#: Frozen runner policy id -> protocol arm name.
POLICY_TO_ARM: dict[str, str] = {
    policy: arm for arm, policy in PROTOCOL_ARM_POLICY.items()
}

# The frozen amendment-analysis helpers stamp their own (synthetic-offline)
# provenance metadata into every return document.  Embedding those labels
# inside a measured document would mix evidence labels, so the three
# amendment-provenance keys are stripped from any frozen result before it
# is embedded; the embedding document states its own provenance.
_FROZEN_METADATA_KEYS = ("analysis_kind", "amendment_id", "amendment_status")

_PURPOSE_NOTE = re.compile(r"m6a1 purpose:\s*(?P<purpose>[a-z][a-z-]*)")
_AUTHORIZED_BY_NOTE = re.compile(r"authorized by:\s*(?P<name>.+?)\s*$")


class AnalysisRefusal(ValueError):
    """A refused analysis request (CLI exit 2): nothing is written."""


def _strip_frozen_metadata(value: Any) -> Any:
    """Return a deep copy of a frozen-primitive result without its own
    synthetic-offline provenance keys (the embedding document labels it)."""
    if isinstance(value, dict):
        return {
            key: _strip_frozen_metadata(item)
            for key, item in value.items()
            if key not in _FROZEN_METADATA_KEYS
        }
    if isinstance(value, list):
        return [_strip_frozen_metadata(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_strip_frozen_metadata(item) for item in value)
    return value


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    count = len(ordered)
    if count == 0:
        raise ValueError("median of an empty sequence")
    middle = count // 2
    if count % 2 == 1:
        return float(ordered[middle])
    return sequential_float_sum((ordered[middle - 1], ordered[middle])) / 2.0


def _summary_stats(values: Sequence[float]) -> dict[str, Any]:
    """Deterministic descriptive stats (count/median/mean/min/max)."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return {"count": 0, "median": None, "mean": None, "min": None, "max": None}
    return {
        "count": len(ordered),
        "median": _median(ordered),
        "mean": sequential_float_sum(ordered) / len(ordered),
        "min": ordered[0],
        "max": ordered[-1],
    }


def parse_purpose_note(manifest: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Read the purpose and approver from a trial manifest's provenance notes.

    The runner stamps ``"m6a1 purpose: <purpose>[; authorized by: NAME]"``
    into ``manifest.provenance.notes`` (:func:`adaptiveflow.block_runner.purpose_note`).
    """
    notes = ""
    provenance = manifest.get("provenance")
    if isinstance(provenance, Mapping):
        raw_notes = provenance.get("notes")
        if isinstance(raw_notes, str):
            notes = raw_notes
    purpose = None
    authorized_by = None
    match = _PURPOSE_NOTE.search(notes)
    if match is not None:
        purpose = match.group("purpose")
    approver = _AUTHORIZED_BY_NOTE.search(notes)
    if approver is not None:
        authorized_by = approver.group("name").strip()
    return purpose, authorized_by


# ---------------------------------------------------------------------------
# 1. Loading one trial run directory
# ---------------------------------------------------------------------------

TrialLoader = Callable[..., Mapping[str, Any]]


def load_measured_trial(
    run_dir: "str | Path",
    *,
    collector: Callable[..., Mapping[str, Any]] = collect_capture,
    summary_reader: Callable[..., Mapping[str, Any]] = metrics.read_summary,
    manifest_reader: Callable[..., Mapping[str, Any]] = read_manifest,
) -> dict[str, Any]:
    """Load one trial run directory into a normalized trial record.

    The collector is called with ``source_execution_mode="live-mininet"``
    exactly as the M6A.2 acceptance criteria require.  Every gate failure
    below appends an objective reason to ``exclusion_reasons``; a record
    is ``eligible`` only when no reason was recorded.  Nothing is imputed.
    """
    root = Path(run_dir)
    record: dict[str, Any] = {
        "schema": TRIAL_RECORD_SCHEMA,
        "run_dir": str(root),
        "source_execution_mode": SOURCE_EXECUTION_MODE,
        "capture_kind": None,
        # The effective evidence kind of this input for analysis labelling:
        # "measured" only when the capture is not a fixture AND the summary
        # states live-mininet; "synthetic" for a fixture marker or any
        # offline source (an offline-dry-run fixture directory collects with
        # capture_kind "measured" but is NOT measured evidence); otherwise
        # "unclassified" (blocked, never eligible, never confirmatory).
        "evidence_kind": "unclassified",
        "ready": None,
        "fixture_marker": None,
        "eligible": False,
        "exclusion_reasons": [],
        "seed": None,
        "topology": None,
        "arm": None,
        "policy_id": None,
        "purpose": None,
        "authorized_by": None,
        "execution_verified": None,
        "metrics": None,
    }
    reasons: list[str] = record["exclusion_reasons"]

    try:
        readiness = collector(root, source_execution_mode=SOURCE_EXECUTION_MODE)
    except (OSError, ValueError, TypeError) as error:
        reasons.append(
            f"collector refused the run directory: {type(error).__name__}: {error}"
        )
        record["capture_kind"] = "unknown"
        return record

    record["capture_kind"] = readiness.get("capture_kind")
    record["ready"] = bool(readiness.get("ready"))
    record["fixture_marker"] = readiness.get("fixture_marker")

    if record["capture_kind"] == "synthetic":
        # A fixture-marked capture can never be labelled measured (M5F):
        # never eligible for the measured analysis, never silently mixed.
        record["evidence_kind"] = "synthetic"
        reasons.append(
            "capture is a synthetic fixture ("
            f"marker {readiness.get('fixture_marker') or 'capture/FIXTURE'}): "
            "a synthetic capture is never eligible for measured analysis"
        )
        return record

    if record["capture_kind"] != "measured":
        reasons.append(
            f"capture kind {record['capture_kind']!r} is not 'measured'; "
            "only a measured capture can enter the measured analysis"
        )
        return record

    if not record["ready"]:
        for reason in readiness.get("reasons", []):
            reasons.append(f"capture not ready: {reason}")

    summary: Mapping[str, Any] | None = None
    try:
        summary = summary_reader(root / "summary.json")
    except FileNotFoundError:
        reasons.append("missing: summary.json - no validated trial summary")
    except (OSError, ValueError, TypeError, KeyError) as error:
        reasons.append(f"summary unreadable: {type(error).__name__}: {error}")

    execution: Mapping[str, Any] | None = None
    if summary is not None:
        seed = summary.get("seed")
        if isinstance(seed, int) and not isinstance(seed, bool):
            record["seed"] = seed
        topology_id = summary.get("topology_id")
        if topology_id in TOPOLOGIES:
            record["topology"] = topology_id
        else:
            reasons.append(
                f"summary topology_id {topology_id!r} is not a frozen M4C topology "
                f"({list(TOPOLOGIES)})"
            )
        policy_id = summary.get("policy_id")
        record["policy_id"] = policy_id
        arm = POLICY_TO_ARM.get(str(policy_id))
        if arm is None:
            reasons.append(
                f"summary policy_id {policy_id!r} is not one of the registered "
                f"arm policies {sorted(PROTOCOL_ARM_POLICY.values())}"
            )
        else:
            record["arm"] = arm

        if summary.get("execution_mode") != SOURCE_EXECUTION_MODE:
            reasons.append(
                "summary execution_mode "
                f"{summary.get('execution_mode')!r} is not {SOURCE_EXECUTION_MODE!r}: "
                "an offline run is never eligible for measured analysis"
            )
            # An offline-dry-run source (e.g. a synthetic fixture directory)
            # is synthetic/offline evidence, never measured evidence, even
            # though an unmarked directory collects with capture_kind
            # "measured".
            record["evidence_kind"] = "synthetic"
        else:
            record["evidence_kind"] = "measured"

        execution = summary.get("policy_execution")
        if not isinstance(execution, Mapping):
            reasons.append("summary has no policy_execution block")
            execution = None
        else:
            record["execution_verified"] = bool(execution.get("execution_verified"))
            if not record["execution_verified"]:
                reasons.append("policy_execution.execution_verified is false")
            if execution.get("configured_policy") != policy_id:
                reasons.append(
                    "policy identity inconsistent: policy_execution.configured_policy "
                    f"{execution.get('configured_policy')!r} differs from summary "
                    f"policy_id {policy_id!r}"
                )

    manifest: Mapping[str, Any] | None = None
    try:
        manifest = manifest_reader(root / "manifest.json")
    except FileNotFoundError:
        reasons.append(
            "missing: manifest.json - no purpose is recorded; only pilot/formal "
            "protocol runs are eligible for confirmatory analysis"
        )
    except (OSError, ValueError, TypeError, KeyError) as error:
        reasons.append(f"manifest unreadable: {type(error).__name__}: {error}")

    if manifest is not None:
        manifest_policy = (manifest.get("policy") or {}).get("policy_id")
        if manifest_policy is not None and manifest_policy != record["policy_id"]:
            reasons.append(
                "policy identity inconsistent: manifest policy_id "
                f"{manifest_policy!r} differs from summary policy_id "
                f"{record['policy_id']!r}"
            )
        purpose, authorized_by = parse_purpose_note(manifest)
        record["purpose"] = purpose
        record["authorized_by"] = authorized_by
        if purpose is None:
            reasons.append(
                "no m6a1 purpose is recorded in the manifest notes; only "
                "pilot/formal protocol runs are eligible for confirmatory analysis"
            )
        elif purpose not in CONFIRMATORY_PURPOSES:
            reasons.append(
                f"purpose {purpose!r} is not a confirmatory purpose "
                f"{list(CONFIRMATORY_PURPOSES)}: a {purpose} run is NEVER eligible "
                "for confirmatory analysis"
            )
        elif authorized_by is None:
            reasons.append(
                f"purpose {purpose!r} has no recorded approver "
                "(authorized by): pilot/formal runs name their approver"
            )

    seed = record["seed"]
    if seed is not None and seed not in PROTOCOL_SEEDS:
        reasons.append(
            f"seed {seed} is outside the protocol seeds 3001-3040: never "
            "eligible for confirmatory analysis"
        )

    # Metric extraction: only from a ready, measured capture document, and
    # only under the registered definitions (amendment 5.1).
    capture = readiness.get("capture")
    if record["ready"] and isinstance(capture, Mapping) and summary is not None:
        metrics_out: dict[str, Any] = {}
        try:
            phases = summary["phases"]
            metrics_out["congested_loss_pct"] = float(
                phases["congested"]["aggregate"]["loss_pct"]
            )
            metrics_out["uncongested_loss_pct"] = float(
                phases["uncongested"]["aggregate"]["loss_pct"]
            )
            metrics_out["congested_goodput_bps"] = float(
                phases["congested"]["aggregate"]["goodput_bps"]
            )
            metrics_out["uncongested_goodput_bps"] = float(
                phases["uncongested"]["aggregate"]["goodput_bps"]
            )
            route_change_count = int(execution["route_change_count"])
            metrics_out["route_changes"] = route_change_count
            transitions = list(capture.get("transitions") or [])
            diagnostics = capture.get("m6a1_diagnostics") or {}
            censored = list(diagnostics.get("censored_transitions") or [])
            corroborated = len(transitions) + len(censored)
            if record["arm"] in _DYNAMIC_ARMS and corroborated != route_change_count:
                reasons.append(
                    "route-change corroboration failed: summary route_change_count "
                    f"{route_change_count} vs {corroborated} corroborated capture "
                    "route transitions"
                )
            if record["arm"] == "conventional" and route_change_count != 0:
                reasons.append(
                    "conventional arm reports route changes "
                    f"({route_change_count}); a static conventional trial has none"
                )
            reordering = capture["reordering_by_phase"]["congested"]["out_of_order_pct"]
            metrics_out["reordering_pct"] = float(reordering)
            probe = capture["probe_rtt_by_phase"]
            metrics_out["congested_p95_rtt_ms"] = float(
                probe["congested"]["rtt_p95_ms"]
            )
            metrics_out["uncongested_mean_rtt_ms"] = float(
                probe["uncongested"]["rtt_mean_ms"]
            )
        except (KeyError, TypeError, ValueError) as error:
            reasons.append(f"metric extraction failed: {type(error).__name__}: {error}")
        else:
            if not reasons:
                record["metrics"] = metrics_out

    record["eligible"] = not reasons
    return record


# ---------------------------------------------------------------------------
# 2. Whole-block assembly (amendment 1 section 4)
# ---------------------------------------------------------------------------


def _block_record(
    seed: int, topology: str, records_by_arm: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    missing: list[str] = []
    reasons: list[dict[str, Any]] = []
    for arm in ARMS:
        record = records_by_arm.get(arm)
        if record is None or not record.get("eligible"):
            why = (
                "arm trial missing from the inputs"
                if record is None
                else "; ".join(record.get("exclusion_reasons") or ["ineligible"])
            )
            missing.append(arm)
            reasons.append(
                {
                    "seed": seed,
                    "topology": topology,
                    "arm": arm,
                    "run_dir": None if record is None else record.get("run_dir"),
                    "reason": why,
                }
            )
    return {
        "seed": seed,
        "topology": topology,
        "eligible": not missing,
        "ineligible_arms": missing,
        "exclusion_reasons": reasons,
        "arms": {
            arm: records_by_arm.get(arm) for arm in ARMS
        },
    }


def assemble_blocks(
    trial_records: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Group loaded trial records into ``(seed, topology)`` four-arm blocks.

    A block is eligible only when all four registered arms are present and
    each loaded trial record is eligible (amendment 1 section 4: whole-block
    exclusion, other topology on the same seed retained).
    """
    grouped: dict[tuple[int, str], dict[str, Mapping[str, Any]]] = {}
    for record in trial_records:
        seed, topology = record.get("seed"), record.get("topology")
        arm = record.get("arm")
        if seed is None or topology is None or arm is None:
            continue  # unclassifiable trials are logged per-trial, not per-block
        grouped.setdefault((seed, topology), {})[arm] = record
    return [
        _block_record(seed, topology, grouped[(seed, topology)])
        for seed, topology in sorted(grouped)
    ]


# ---------------------------------------------------------------------------
# 3. The measured analysis document
# ---------------------------------------------------------------------------


def _paired_differences(
    hypothesis_id: str, blocks: Sequence[Mapping[str, Any]]
) -> list[float]:
    """Paired differences ``adaptiveflow-r1 - comparator`` per eligible block
    (amendment 1 section 3: exactly the registered metric and comparator)."""
    spec = PRIMARY_HYPOTHESES[hypothesis_id]
    diffs: list[float] = []
    for block in blocks:
        arms = block["arms"]
        treatment = arms["adaptiveflow-r1"]["metrics"]
        comparator = arms[spec["comparator"]]["metrics"]
        diffs.append(
            float(treatment[spec["metric"]]) - float(comparator[spec["metric"]])
        )
    return diffs


def analyze_measured(
    trial_records: Iterable[Mapping[str, Any]],
    *,
    reordering_fallback: bool = False,
    common_n: int | None = None,
) -> dict[str, Any]:
    """Analyze loaded trial records into the M6A.2 measured analysis document.

    Args:
        trial_records: records from :func:`load_measured_trial`.
        reordering_fallback: the registered three-test family (H3a/H3b
            dropped) -- only legitimate when the controlled reordering
            capability test has failed (amendment 1 section 1.2); the
            caller states and records that decision.
        common_n: the committed common sample size.  When omitted it is
            computed from the first three eligible blocks per topology
            via the frozen internal-pilot rule (which requires three
            eligible pilot blocks per topology).

    Raises:
        AnalysisRefusal: when measured and synthetic/offline inputs are
            mixed, or when no trial records are given.
    """
    records = [dict(record) for record in trial_records]
    if not records:
        raise AnalysisRefusal("no trial inputs were loaded; nothing to analyze")

    # Effective evidence kinds: "measured" (live-mininet summary, not a
    # fixture), "synthetic" (a fixture marker or any offline-dry-run source)
    # or "unclassified" (no readable summary: blocked, never eligible).
    evidence_kinds = sorted(
        {str(record.get("evidence_kind") or "unclassified") for record in records}
    )
    if "measured" in evidence_kinds and "synthetic" in evidence_kinds:
        raise AnalysisRefusal(
            "refusing to mix measured and synthetic/offline inputs in one "
            "analysis; evidence labels are never mixed (separate analyses "
            "per evidence kind)"
        )
    # Without any measured input the analysis can never be measured: a mix
    # of synthetic and unclassified (unreadable) inputs, or only
    # unclassified inputs, is labelled synthetic-offline (final review fix).
    all_synthetic = "measured" not in evidence_kinds

    inputs = {
        "trial_count": len(records),
        "capture_kinds": sorted(
            {str(record.get("capture_kind")) for record in records} - {"None"}
        ),
        "trials": [
            {
                "run_dir": r.get("run_dir"),
                "capture_kind": r.get("capture_kind"),
                "evidence_kind": r.get("evidence_kind") or "unclassified",
                "ready": r.get("ready"),
                "eligible": r.get("eligible"),
                "seed": r.get("seed"),
                "topology": r.get("topology"),
                "arm": r.get("arm"),
                "policy_id": r.get("policy_id"),
                "purpose": r.get("purpose"),
                "exclusion_reasons": list(r.get("exclusion_reasons") or []),
            }
            for r in sorted(
                records,
                key=lambda r: (
                    str(r.get("topology")),
                    str(r.get("seed")),
                    str(r.get("arm")),
                    str(r.get("run_dir")),
                ),
            )
        ],
    }

    active = (
        list(ACTIVE_FAMILY_REORDERING_FALLBACK)
        if reordering_fallback
        else list(ACTIVE_FAMILY_FULL)
    )

    if all_synthetic:
        return {
            "schema": ANALYSIS_SCHEMA,
            "analysis_kind": KIND_SYNTHETIC_OFFLINE,
            "amendment_id": AMENDMENT_ID,
            "amendment_status": AMENDMENT_STATUS,
            "protocol_id": PROTOCOL_ID,
            "source_execution_mode": None,
            "reordering_fallback": bool(reordering_fallback),
            "active_hypotheses": active,
            "confirmatory": False,
            "confirmatory_rule": _confirmatory_rule_text(),
            "preliminary_reasons": [
                "every input capture is a synthetic/offline fixture; no "
                "measured evidence exists in this analysis",
                "synthetic-offline outputs are descriptive only: no p-values, "
                "no significance claims",
            ],
            "inputs": inputs,
            "blocks": [],
            "eligible_blocks_by_topology": {topo: [] for topo in TOPOLOGIES},
            "paired_differences": {},
            "primary_family": None,
            "s5": None,
        }

    blocks = assemble_blocks(records)
    eligible_by_topology: dict[str, list[Mapping[str, Any]]] = {
        topo: [
            block
            for block in blocks
            if block["topology"] == topo and block["eligible"]
        ]
        for topo in TOPOLOGIES
    }
    # Ascending seed order (primary seeds first, then reserve replacements).
    for topo in TOPOLOGIES:
        eligible_by_topology[topo] = sorted(
            eligible_by_topology[topo], key=lambda block: block["seed"]
        )

    # --- The confirmatory rule (amendment 1 sections 2 and 3) ------------
    preliminary_reasons: list[str] = []
    pilot_section: dict[str, Any] | None = None
    n_committed: int | None = None
    if common_n is not None:
        if isinstance(common_n, bool) or not isinstance(common_n, int):
            raise ValueError("common_n must be an int in [10, 20]")
        if not MIN_BLOCKS <= common_n <= MAX_BLOCKS:
            raise ValueError(
                f"common_n must lie in [{MIN_BLOCKS}, {MAX_BLOCKS}], got {common_n}"
            )
        n_committed = common_n
    else:
        pilot_counts = {
            topo: len(eligible_by_topology[topo])
            for topo in TOPOLOGIES
        }
        if any(count < PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY for count in pilot_counts.values()):
            preliminary_reasons.append(
                "the internal-pilot sample size cannot be computed: fewer than "
                f"{PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY} eligible four-arm blocks on a "
                "topology ("
                + ", ".join(f"{topo}: {count}" for topo, count in sorted(pilot_counts.items()))
                + ")"
            )
        else:
            pilot_blocks = {
                topo: eligible_by_topology[topo][
                    :PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY
                ]
                for topo in TOPOLOGIES
            }
            pilot_diffs = {
                hyp_id: _paired_differences(
                    hyp_id,
                    pilot_blocks[PRIMARY_HYPOTHESES[hyp_id]["topology"]],
                )
                for hyp_id in active
            }
            pilot_section = _strip_frozen_metadata(
                compute_pilot_sample_size(
                    pilot_diffs, reordering_fallback=reordering_fallback
                )
            )
            n_committed = int(pilot_section["common_n"])

    confirmatory = (
        n_committed is not None
        and all(
            len(eligible_by_topology[topo]) >= n_committed for topo in TOPOLOGIES
        )
    )
    if confirmatory:
        assert n_committed is not None
        confirmatory_blocks = {
            topo: eligible_by_topology[topo][:n_committed] for topo in TOPOLOGIES
        }
        paired = {
            hyp_id: _paired_differences(
                hyp_id,
                confirmatory_blocks[PRIMARY_HYPOTHESES[hyp_id]["topology"]],
            )
            for hyp_id in active
        }
        primary_family = _strip_frozen_metadata(
            analyze_primary_family(
                paired, reordering_fallback=reordering_fallback
            )
        )
        confirmatory_section = {
            "common_n": n_committed,
            "blocks_by_topology": {
                topo: [block["seed"] for block in confirmatory_blocks[topo]]
                for topo in TOPOLOGIES
            },
            "primary_family": primary_family,
        }
    else:
        paired = {}
        primary_family = None
        if n_committed is not None:
            for topo in TOPOLOGIES:
                shortfall = n_committed - len(eligible_by_topology[topo])
                if shortfall > 0:
                    preliminary_reasons.append(
                        f"topology {topo}: {len(eligible_by_topology[topo])} eligible "
                        f"four-arm blocks < required N={n_committed} "
                        f"({shortfall} short)"
                    )
        preliminary_reasons.append(
            "the input set does not meet the confirmatory rule; this document is "
            "preliminary and descriptive only: no p-values, no significance claims"
        )
        confirmatory_section = None

    # --- Descriptive statistics (always, on eligible measured trials) ----
    descriptive_arms: dict[str, dict[str, Any]] = {}
    for topo in TOPOLOGIES:
        for arm in ARMS:
            values: dict[str, list[float]] = {key: [] for key in METRIC_KEYS}
            run_dirs: list[str] = []
            for block in eligible_by_topology[topo]:
                record = block["arms"].get(arm)
                if record is None or not record.get("eligible"):
                    continue
                run_dirs.append(str(record.get("run_dir")))
                metrics_record = record.get("metrics") or {}
                for key in METRIC_KEYS:
                    if metrics_record.get(key) is not None:
                        values[key].append(float(metrics_record[key]))
            descriptive_arms[f"{topo}|{arm}"] = {
                "eligible_trial_count": len(run_dirs),
                "run_dirs": run_dirs,
                "metrics": {key: _summary_stats(vals) for key, vals in values.items()},
            }
    descriptive = {
        "eligible_blocks_by_topology": {
            topo: [block["seed"] for block in eligible_by_topology[topo]]
            for topo in TOPOLOGIES
        },
        "arms": descriptive_arms,
        "per_block_values": [
            {
                "seed": block["seed"],
                "topology": block["topology"],
                "metrics": {
                    arm: (
                        block["arms"][arm].get("metrics")
                        if block["arms"].get(arm) is not None
                        else None
                    )
                    for arm in ARMS
                },
            }
            for block in sorted(
                (b for b in blocks if b["eligible"]), key=lambda b: (b["topology"], b["seed"])
            )
        ],
    }

    # --- S5 matched-seed prediction scoring (frozen, common denominator) --
    measured_by_seed: dict[tuple[str, str, int], dict[str, float]] = {}
    for topo in TOPOLOGIES:
        for block in eligible_by_topology[topo]:
            for arm in ARMS:
                record = block["arms"].get(arm)
                if record is None or not record.get("eligible"):
                    continue
                metrics_record = record.get("metrics") or {}
                measured_by_seed[(topo, arm, block["seed"])] = {
                    "congested_loss_pct": float(metrics_record["congested_loss_pct"]),
                    "route_changes": float(metrics_record["route_changes"]),
                    "congested_p95_rtt_ms": float(
                        metrics_record["congested_p95_rtt_ms"]
                    ),
                    "uncongested_mean_rtt_ms": float(
                        metrics_record["uncongested_mean_rtt_ms"]
                    ),
                }
    if measured_by_seed:
        s5_result = _strip_frozen_metadata(
            score_s5_matched_seeds(measured_by_seed)
        )
        s5_section = {
            "method": (
                "adaptiveflow.amendment_analysis.score_s5_matched_seeds (frozen); "
                "scored on matched executed seeds against the frozen "
                "protocol/m4c/predictions.json and the reserve companion "
                "protocol/m4c/predictions-reserve-3021-3040.json"
            ),
            "scored_seed_cells": len(measured_by_seed),
            "result": s5_result,
        }
    else:
        s5_section = {
            "method": (
                "adaptiveflow.amendment_analysis.score_s5_matched_seeds (frozen)"
            ),
            "scored_seed_cells": 0,
            "result": None,
            "reason": "no eligible measured blocks: no S5 cells were scoreable",
        }

    exclusions = [
        {
            "seed": block["seed"],
            "topology": block["topology"],
            "eligible": block["eligible"],
            "ineligible_arms": block["ineligible_arms"],
            "reasons": block["exclusion_reasons"],
        }
        for block in blocks
        if not block["eligible"]
    ]

    return {
        "schema": ANALYSIS_SCHEMA,
        "analysis_kind": (
            KIND_MEASURED_CONFIRMATORY if confirmatory else KIND_MEASURED_DESCRIPTIVE
        ),
        "amendment_id": AMENDMENT_ID,
        "amendment_status": AMENDMENT_STATUS,
        "protocol_id": PROTOCOL_ID,
        "source_execution_mode": SOURCE_EXECUTION_MODE,
        "reordering_fallback": bool(reordering_fallback),
        "active_hypotheses": active,
        "confirmatory": confirmatory,
        "confirmatory_rule": _confirmatory_rule_text(),
        "confirmatory_section": confirmatory_section,
        "preliminary_reasons": [] if confirmatory else preliminary_reasons,
        "pilot_sample_size": pilot_section,
        "inputs": inputs,
        "blocks": [
            {
                "seed": block["seed"],
                "topology": block["topology"],
                "eligible": block["eligible"],
                "arms": {
                    arm: (
                        None
                        if block["arms"].get(arm) is None
                        else {
                            "run_dir": block["arms"][arm].get("run_dir"),
                            "eligible": block["arms"][arm].get("eligible"),
                        }
                    )
                    for arm in ARMS
                },
            }
            for block in blocks
        ],
        "exclusions": exclusions,
        "eligible_blocks_by_topology": {
            topo: [block["seed"] for block in eligible_by_topology[topo]]
            for topo in TOPOLOGIES
        },
        "paired_differences": paired,
        "primary_family": primary_family,
        "descriptive": descriptive,
        "s5": s5_section,
    }


def _confirmatory_rule_text() -> str:
    return (
        "measured-confirmatory only when all active hypotheses' required "
        "four-arm blocks are eligible and the eligible block count per "
        "topology meets the amendment's common N (frozen internal-pilot "
        f"rule, N in [{MIN_BLOCKS}, {MAX_BLOCKS}]); otherwise "
        "measured-descriptive (preliminary)"
    )


# ---------------------------------------------------------------------------
# 4. Recorded operator-reported summary (the deadline fallback)
# ---------------------------------------------------------------------------
#: The recorded M4B values are quoted from this frozen module (never
#: regenerated, never mixed with any /tmp fixture).
_RECORDING_SOURCE = "adaptiveflow/validation.py"


def recorded_operator_summary(
    *,
    sha256_of: Callable[[Path], str] | None = None,
) -> dict[str, Any]:
    """Summarize the operator-reported recorded M4B values.

    Contains **only** the values reported by the operator on 2026-11-30 and
    frozen in :data:`adaptiveflow.validation.RECORDED_M4B` (conventional
    congested-phase loss 31.70% for ``m2b-run-001``/``m2b-run-002``;
    reactive 0.0% with 15 route changes for ``m3.2-run-006``/
    ``m3.2-run-007``), cited to :mod:`adaptiveflow.validation` (with its
    SHA-256, read read-only) and its interpretation caveats. The raw
    recordings live on the operator's Ubuntu host and are **not** in this
    repository; nothing under ``/tmp/mdemo-study-artifacts`` (synthetic
    fixtures, ``execution_mode: offline-dry-run``) enters this summary, and
    nothing here is eligible for confirmatory analysis.
    """
    source = RECORDED_M4B
    validation_py = Path(__file__).resolve().parent / "validation.py"
    source_sha256 = None
    if sha256_of is not None:
        try:
            source_sha256 = sha256_of(validation_py)
        except OSError:  # pragma: no cover - defensive
            source_sha256 = None
    else:
        import hashlib

        source_sha256 = hashlib.sha256(validation_py.read_bytes()).hexdigest()
    return {
        "schema": HISTORICAL_SUMMARY_SCHEMA,
        "analysis_kind": KIND_OPERATOR_REPORTED,
        "label": KIND_OPERATOR_REPORTED,
        "amendment_id": AMENDMENT_ID,
        "amendment_status": AMENDMENT_STATUS,
        "protocol_id": PROTOCOL_ID,
        "recording_source": _RECORDING_SOURCE,
        "recording_source_sha256": source_sha256,
        "recorded_by": "operator, 2026-11-30 (as frozen in RECORDED_M4B)",
        "arms": {
            arm: {
                "set": values["set"],
                "runs": list(values["runs"]),
                "recorded_congested_loss_pct": values["recorded_congested_loss_pct"],
                "recorded_route_changes": values["recorded_route_changes"],
            }
            for arm, values in sorted(source.items())
        },
        "interpretation_caveats": [
            "loss is the congested-phase loss (the quantity the M4B "
            "discrepancy table reports); each value describes the policy's "
            "trials as a whole (a single trial or the mean of two is not "
            "stated)",
            "these are operator-reported summary values, not raw traces: "
            "the raw recordings are on the operator's Ubuntu host and are "
            "not in this repository",
            "run directories of the same names under "
            "/tmp/mdemo-study-artifacts are synthetic fixtures "
            "(execution_mode offline-dry-run, experiment_id "
 "m3.3-synthetic-fixture) and are NOT the source of these values",
        ],
        "confirmatory_eligibility": {
            "eligible": False,
            "reasons": [
                "operator-reported summary values only: no raw per-trial "
                "recordings exist in this repository, so no M4C capture "
                "metric can be recomputed and no capture can be collected",
                "these are separate single-policy recordings (conventional "
                "and reactive), not complete four-arm (seed, topology) M4C "
                "blocks",
                "the recorded trials are historical (M4B) and are not "
                "protocol seeds 3001-3040",
                "descriptive summary only (preliminary): no p-values, no "
                "significance claims",
            ],
        },
        "notes": [
            "every value is quoted verbatim from "
            f"{_RECORDING_SOURCE} RECORDED_M4B; the frozen module is the "
            "single source and it is never modified",
            "the M4B fluid-model replay values in the same constant are "
            "simulated, are not repeated here, and never enter any "
            "measured summary",
        ],
    }