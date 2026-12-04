"""Offline synthetic analysis helpers for draft M4C Protocol Amendment 1 (M5D).

Scope and non-activation boundary
=================================

* **SYNTHETIC / OFFLINE ONLY.** Every helper in this module operates purely on
  in-memory synthetic inputs. It performs no file I/O, opens no sockets, spawns
  no subprocesses, touches no live artifacts or interfaces, and mutates none of
  its arguments.
* **PROPOSAL NOT ACTIVATED.** These helpers implement the statistical and
  procedural rules drafted in ``docs/m4c-protocol-amendment-1.md`` (grounded in
  ``docs/m5c-protocol-decisions.md`` and frozen M4C) solely for pre-pilot
  offline verification. Nothing here activates Amendment 1 or alters the frozen
  M4C protocol (``adaptiveflow.m4c``), hypotheses, scoring tolerances, or
  pre-registered predictions (``protocol/m4c/predictions.json``).
* Standard library only, reusing ``adaptiveflow.m4c.PROTOCOL`` and
  ``adaptiveflow.m4c.arm_order``.
"""

from __future__ import annotations

from collections import deque
from decimal import Decimal
from fractions import Fraction
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .m4c import PROTOCOL, arm_order

__all__ = [
    "ACTIVE_FAMILY_FULL",
    "ACTIVE_FAMILY_REORDERING_FALLBACK",
    "AMENDMENT_ID",
    "AMENDMENT_STATUS",
    "ANALYSIS_KIND",
    "CI_ALPHA",
    "FAMILY_ALPHA",
    "MAX_BLOCKS",
    "MIN_BLOCKS",
    "PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY",
    "PLANNING_Z_ALPHA",
    "PLANNING_Z_POWER",
    "PRIMARY_HYPOTHESES",
    "PRIMARY_SEEDS",
    "PROTOCOL_ID",
    "RESERVE_SEEDS",
    "S5_SCORED_METRICS",
    "S5_TOLERANCES",
    "TOPOLOGIES",
    "analyze_primary_family",
    "compute_pilot_sample_size",
    "evaluate_pilot_readiness",
    "exact_wilcoxon_signed_rank",
    "extract_per_seed_predictions",
    "find_incomplete_blocks",
    "hodges_lehmann_estimate_and_ci",
    "holm_adjust",
    "plan_block_replacements",
    "score_s5_matched_seeds",
    "score_s5_predictions",
]

ANALYSIS_KIND = "synthetic-offline-draft"
AMENDMENT_ID = "mapleleaf-m4c-protocol-v1-amendment-1"
AMENDMENT_STATUS = "draft-pending-approval-not-activated"
PROTOCOL_ID: str = PROTOCOL["protocol_id"]

TOPOLOGIES: tuple[str, ...] = tuple(PROTOCOL["topologies"])
ARMS: tuple[str, ...] = tuple(PROTOCOL["arms"])
PRIMARY_SEEDS: tuple[int, ...] = tuple(PROTOCOL["block_seeds"])
RESERVE_SEEDS: tuple[int, ...] = tuple(range(3021, 3041))

PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY: int = int(PROTOCOL["pilot_blocks"])
MIN_BLOCKS: int = int(PROTOCOL["minimum_blocks"])
MAX_BLOCKS: int = int(PROTOCOL["maximum_blocks"])

# Frozen M4C Section 7 planning quantiles (retained even under 3-test fallback).
PLANNING_Z_ALPHA: float = 2.326
PLANNING_Z_POWER: float = 0.842
FAMILY_ALPHA: float = 0.05
CI_ALPHA: float = 0.05

# Frozen M4C Section 8.1 primary hypotheses and Section 7 smallest effects.
PRIMARY_HYPOTHESES: dict[str, dict[str, Any]] = {
    "H1a": {
        "topology": "diamond-v1",
        "metric": "route_changes",
        "comparator": "reactive",
        "delta": 5.0,
        "direction": "adaptiveflow-r1 - reactive",
        "alternative": "less",
    },
    "H1b": {
        "topology": "diamond-balanced-v1",
        "metric": "route_changes",
        "comparator": "reactive",
        "delta": 5.0,
        "direction": "adaptiveflow-r1 - reactive",
        "alternative": "less",
    },
    "H2": {
        "topology": "diamond-v1",
        "metric": "congested_loss_pct",
        "comparator": "conventional",
        "delta": 5.0,
        "direction": "adaptiveflow-r1 - conventional",
        "alternative": "less",
    },
    "H3a": {
        "topology": "diamond-v1",
        "metric": "reordering_pct",
        "comparator": "reactive",
        "delta": 1.0,
        "direction": "adaptiveflow-r1 - reactive",
        "alternative": "less",
    },
    "H3b": {
        "topology": "diamond-balanced-v1",
        "metric": "reordering_pct",
        "comparator": "reactive",
        "delta": 1.0,
        "direction": "adaptiveflow-r1 - reactive",
        "alternative": "less",
    },
}

ACTIVE_FAMILY_FULL: tuple[str, ...] = ("H1a", "H1b", "H2", "H3a", "H3b")
ACTIVE_FAMILY_REORDERING_FALLBACK: tuple[str, ...] = ("H1a", "H1b", "H2")

# Frozen M4C Section 9 scoring metrics and tolerances (reordering excluded).
S5_SCORED_METRICS: tuple[str, ...] = (
    "congested_loss_pct",
    "route_changes",
    "congested_p95_rtt_ms",
)
S5_TOLERANCES: dict[str, float] = {
    "congested_loss_abs_pp": 3.0,
    "route_changes_rel": 0.30,
    "route_changes_small_abs": 1.0,
    "congested_p95_rtt_rel": 0.25,
}

RealInput = int | float | Fraction | Decimal


def _metadata() -> dict[str, str]:
    return {
        "analysis_kind": ANALYSIS_KIND,
        "amendment_id": AMENDMENT_ID,
        "amendment_status": AMENDMENT_STATUS,
        "protocol_id": PROTOCOL_ID,
    }


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    return value


def _to_fraction(value: Any, label: str = "value") -> Fraction:
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a real number, not bool")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite, got {value!r}")
        return Fraction(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{label} must be finite, got {value!r}")
        return Fraction(value)
    raise TypeError(f"{label} must be a real number, got {type(value).__name__}")


def _to_exact_decimal_fraction(value: Any, label: str = "value") -> Fraction:
    """Convert a real number to an exact Fraction using decimal parsing for floats."""
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a real number, not bool")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{label} must be finite, got {value!r}")
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite, got {value!r}")
        return Fraction(str(value))
    raise TypeError(f"{label} must be a real number, got {type(value).__name__}")


def _to_alpha_fraction(alpha: RealInput, label: str = "alpha") -> Fraction:
    if isinstance(alpha, bool):
        raise TypeError(f"{label} must be a real number in (0, 1), not bool")
    if isinstance(alpha, Fraction):
        frac = alpha
    elif isinstance(alpha, float):
        if not math.isfinite(alpha):
            raise ValueError(f"{label} must be finite, got {alpha!r}")
        # Use decimal string conversion so 0.05 maps to exact 1/20 rather than
        # IEEE-754 binary approximation slightly above 1/20.
        frac = Fraction(str(alpha))
    elif isinstance(alpha, (int, Decimal)):
        frac = _to_fraction(alpha, label)
    else:
        raise TypeError(f"{label} must be a real number in (0, 1), got {type(alpha).__name__}")
    if not (Fraction(0, 1) < frac < Fraction(1, 1)):
        raise ValueError(f"{label} must lie strictly in (0, 1), got {alpha!r}")
    return frac


def _to_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction, Decimal)):
        raise TypeError(f"{label} must be a real number, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return out


def _fraction_str(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


# ---------------------------------------------------------------------------
# 1. Pilot hard-stop checks versus registered three-test reordering fallback
# ---------------------------------------------------------------------------


def evaluate_pilot_readiness(
    *,
    topology_ok: bool,
    queue_ok: bool,
    startup_teardown_ok: bool,
    telemetry_ok: bool,
    reordering_capability_ok: bool,
    reordering_capture_ok: bool,
) -> dict[str, Any]:
    """Classify pilot qualification checks as hard-stop, fallback, or full proceed.

    Hard-stop failures (topology, queue, startup/teardown, required telemetry,
    or incomplete reordering capture) always halt the protocol. Only when all
    hard-stop checks and capture integrity pass, while the controlled receiver
    test confirms a reordering *capability* failure, is the registered M4C
    three-test Holm fallback selected.
    """
    hard_stop_checks = {
        "topology_ok": _require_bool(topology_ok, "topology_ok"),
        "queue_ok": _require_bool(queue_ok, "queue_ok"),
        "startup_teardown_ok": _require_bool(startup_teardown_ok, "startup_teardown_ok"),
        "telemetry_ok": _require_bool(telemetry_ok, "telemetry_ok"),
        "reordering_capture_ok": _require_bool(reordering_capture_ok, "reordering_capture_ok"),
    }
    capability_ok = _require_bool(reordering_capability_ok, "reordering_capability_ok")
    failed_hard_stops = [name for name, passed in hard_stop_checks.items() if not passed]

    if failed_hard_stops:
        decision = "hard-stop"
        active: tuple[str, ...] = ()
        fallback = False
        reason = (
            "Hard-stop pilot check failure; resolve and re-verify before continuing. "
            "Incomplete capture never triggers the reordering fallback."
        )
    elif not capability_ok:
        decision = "proceed-reordering-fallback"
        active = ACTIVE_FAMILY_REORDERING_FALLBACK
        fallback = True
        reason = (
            "Hard-stop checks and capture integrity passed; controlled receiver test "
            "confirmed reordering capability failure. Drop H3a/H3b and run Holm over "
            "{H1a, H1b, H2} per registered M4C Section 8.1 fallback."
        )
    else:
        decision = "proceed-full"
        active = ACTIVE_FAMILY_FULL
        fallback = False
        reason = "All hard-stop checks and reordering capability checks passed."

    return {
        **_metadata(),
        "decision": decision,
        "fallback_triggered": fallback,
        "active_hypotheses": list(active),
        "failed_hard_stops": failed_hard_stops,
        "reordering_capability_ok": capability_ok,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# 2. Internal pilot sample-size rule (one common N in 10..20, ddof=1)
# ---------------------------------------------------------------------------


def compute_pilot_sample_size(
    pilot_differences: Mapping[str, Sequence[RealInput]],
    *,
    reordering_fallback: bool = False,
) -> dict[str, Any]:
    """Compute one common capped N in [10, 20] from 3 eligible pilot blocks/topology.

    Uses sample SD with ``ddof=1`` over the active primary hypothesis family and
    retains the frozen M4C Section 7 planning quantiles ``2.326`` and ``0.842``
    unconditionally (including under the 3-test reordering fallback).
    """
    fallback = _require_bool(reordering_fallback, "reordering_fallback")
    active = ACTIVE_FAMILY_REORDERING_FALLBACK if fallback else ACTIVE_FAMILY_FULL
    expected_keys = set(active)
    provided_keys = set(pilot_differences.keys())
    if provided_keys != expected_keys:
        missing = sorted(expected_keys - provided_keys)
        extra = sorted(provided_keys - expected_keys)
        raise ValueError(
            f"pilot_differences keys must match active family {list(active)} "
            f"(missing={missing}, unexpected={extra})"
        )

    z_sum_exact = _to_exact_decimal_fraction(
        PLANNING_Z_ALPHA, "z_alpha"
    ) + _to_exact_decimal_fraction(PLANNING_Z_POWER, "z_power")
    z_sum_sq = z_sum_exact * z_sum_exact
    per_hypothesis: dict[str, dict[str, Any]] = {}
    ceil_values: list[int] = []

    for hyp_id in active:
        raw_seq = pilot_differences[hyp_id]
        if len(raw_seq) != PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY:
            raise ValueError(
                f"{hyp_id} requires exactly {PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY} "
                f"eligible pilot differences, got {len(raw_seq)}"
            )
        vals_exact = [
            _to_exact_decimal_fraction(v, f"{hyp_id}[{idx}]")
            for idx, v in enumerate(raw_seq)
        ]
        n_pilot = len(vals_exact)
        mean_exact = sum(vals_exact, Fraction(0, 1)) / n_pilot
        variance_ddof1_exact = (
            sum((v - mean_exact) ** 2 for v in vals_exact) / (n_pilot - 1)
        )
        delta_exact = _to_exact_decimal_fraction(
            PRIMARY_HYPOTHESES[hyp_id]["delta"], f"{hyp_id}.delta"
        )
        raw_n_exact = (z_sum_sq * variance_ddof1_exact) / (delta_exact * delta_exact)
        ceil_n = math.ceil(raw_n_exact)
        sd = math.sqrt(float(variance_ddof1_exact))
        ceil_values.append(ceil_n)
        per_hypothesis[hyp_id] = {
            "n_pilot": n_pilot,
            "mean": float(mean_exact),
            "sd_ddof1": sd,
            "delta": float(delta_exact),
            "raw_n": float(raw_n_exact),
            "raw_n_exact": _fraction_str(raw_n_exact),
            "ceil_n": ceil_n,
        }

    uncapped_n = max(ceil_values)
    common_n = min(MAX_BLOCKS, max(MIN_BLOCKS, uncapped_n))

    return {
        **_metadata(),
        "reordering_fallback": fallback,
        "active_hypotheses": list(active),
        "pilot_blocks_per_topology": PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY,
        "ddof": 1,
        "z_alpha": PLANNING_Z_ALPHA,
        "z_power": PLANNING_Z_POWER,
        "min_blocks": MIN_BLOCKS,
        "max_blocks": MAX_BLOCKS,
        "per_hypothesis": per_hypothesis,
        "uncapped_n": uncapped_n,
        "common_n": common_n,
        "capped_at_floor": uncapped_n < MIN_BLOCKS,
        "capped_at_ceiling": uncapped_n > MAX_BLOCKS,
        "caveats": [
            "Normal-approximation formula with 3-block internal pilot (df=2) "
            "does not establish a formal 80% power guarantee.",
            "Internal pilot blocks are reused without blinding; report as a limitation.",
        ],
    }


# ---------------------------------------------------------------------------
# 3. Exact conditional Wilcoxon signed-rank test, HL estimate & inversion CI, Holm
# ---------------------------------------------------------------------------


def _exact_signed_rank_fractions(
    diffs: Sequence[Fraction],
) -> tuple[int, int, int, int, int, Fraction, Fraction, Fraction]:
    """Return exact signed-rank counts and exact (p_left, p_right, p_two_sided).

    Drops exact zero differences and assigns exact integer doubled midranks
    ``R_j = 2 * r_j`` to tied magnitudes so dynamic programming is exact.
    """
    nonzero: list[tuple[Fraction, int]] = [
        (abs(d), 1 if d > 0 else -1) for d in diffs if d != 0
    ]
    m = len(nonzero)
    if m == 0:
        one = Fraction(1, 1)
        return (0, 0, 0, 0, 0, one, one, one)

    indexed = sorted(enumerate(nonzero), key=lambda item: item[1][0])
    doubled_ranks = [0] * m
    tied_nonzero = 0
    i = 0
    while i < m:
        j = i + 1
        while j < m and indexed[j][1][0] == indexed[i][1][0]:
            j += 1
        # 1-based positions (i + 1) .. j have midrank ((i + 1) + j) / 2,
        # so exact doubled midrank is (i + 1) + j.
        doubled_mid = (i + 1) + j
        if j - i > 1:
            tied_nonzero += j - i
        for k in range(i, j):
            doubled_ranks[indexed[k][0]] = doubled_mid
        i = j

    total_r2 = sum(doubled_ranks)
    w_plus2 = sum(r2 for r2, (_, sign) in zip(doubled_ranks, nonzero) if sign > 0)
    w_minus2 = total_r2 - w_plus2
    denom = 1 << m

    # Exact subset-sum DP up to max(w_plus2, w_minus2) is unnecessary because
    # the distribution of sum(s_j * r2_j) is symmetric about total_r2 / 2:
    # P(W+ <= w_plus2) and P(W+ >= w_plus2) = P(W+ <= w_minus2).
    # If we compute DP up to min_target, we get the smaller tail directly; if
    # we need both tails (e.g. w_plus2 > total_r2 // 2), we only need DP up to
    # total_r2 - w_plus2 = w_minus2 for p_right, and P(W+ <= w_plus2) =
    # 1 - P(W+ <= w_minus2 - 1)!
    # Wait: verify that!
    # P(W+ <= w_plus2) = 1 - P(W+ >= w_plus2 + 1) = 1 - P(W- <= w_minus2 - 1)
    #                  = 1 - P(W+ <= w_minus2 - 1) by symmetry!
    half_cap = min(w_plus2, w_minus2)
    dp = [0] * (half_cap + 1)
    dp[0] = 1
    for r2 in doubled_ranks:
        if r2 <= half_cap:
            for s in range(half_cap, r2 - 1, -1):
                dp[s] += dp[s - r2]

    # Prefix sums of dp up to half_cap
    prefix_count = sum(dp)
    strict_less_count = prefix_count - dp[half_cap]

    if w_plus2 <= w_minus2:
        p_left = Fraction(prefix_count, denom)
        p_right = Fraction(denom - strict_less_count, denom)
    else:
        p_right = Fraction(prefix_count, denom)
        p_left = Fraction(denom - strict_less_count, denom)

    p_two = min(Fraction(1, 1), 2 * min(p_left, p_right))
    return (m, tied_nonzero, w_plus2, w_minus2, total_r2, p_left, p_right, p_two)


def exact_wilcoxon_signed_rank(
    differences: Sequence[RealInput],
    *,
    alternative: str = "less",
) -> dict[str, Any]:
    """Exact conditional sign-permutation Wilcoxon signed-rank test.

    Differences are expected in the direction ``adaptiveflow-r1 - comparator``.
    Exact zero differences are dropped; tied nonzero magnitudes receive
    midranks. Conditional on the observed midranks, all ``2**m`` sign
    assignments are equally likely under H0. Exact numerical equality is used
    for zeros and ties (no ad-hoc rounding tolerance).
    """
    if not differences:
        raise ValueError("differences must be non-empty")
    if alternative not in ("less", "two-sided", "greater"):
        raise ValueError("alternative must be 'less', 'two-sided', or 'greater'")

    exact_diffs = [_to_fraction(v, f"differences[{idx}]") for idx, v in enumerate(differences)]
    n_total = len(exact_diffs)
    m, tied_nonzero, w_plus2, w_minus2, _total_r2, p_left, p_right, p_two = (
        _exact_signed_rank_fractions(exact_diffs)
    )

    if alternative == "less":
        p_exact = p_left
        min_p_exact = Fraction(1, 1) if m == 0 else Fraction(1, 1 << m)
    elif alternative == "greater":
        p_exact = p_right
        min_p_exact = Fraction(1, 1) if m == 0 else Fraction(1, 1 << m)
    else:
        p_exact = p_two
        min_p_exact = Fraction(1, 1) if m == 0 else min(Fraction(1, 1), Fraction(1, 1 << (m - 1)))

    return {
        **_metadata(),
        "alternative": alternative,
        "n_total": n_total,
        "n_nonzero": m,
        "n_zeros": n_total - m,
        "has_ties": tied_nonzero > 0,
        "n_tied_nonzero": tied_nonzero,
        "w_plus": w_plus2 / 2.0,
        "w_minus": w_minus2 / 2.0,
        "p_value": float(p_exact),
        "p_value_exact": _fraction_str(p_exact),
        "min_attainable_p": float(min_p_exact),
        "min_attainable_p_exact": _fraction_str(min_p_exact),
    }


def hodges_lehmann_estimate_and_ci(
    differences: Sequence[RealInput],
    *,
    alpha: RealInput = CI_ALPHA,
) -> dict[str, Any]:
    """Hodges-Lehmann Walsh-average estimate and exact two-sided test-inversion CI.

    * The point estimate is the median of all ``n * (n + 1) / 2`` paired Walsh
      averages ``(d_i + d_j) / 2`` (``i <= j``), retaining zero differences.
    * The two-sided ``(1 - alpha)`` confidence interval is obtained by inverting
      the exact two-sided conditional signed-rank test (zero-dropping on
      ``d_i - theta``, midranks for ties) across the complete real-line
      partition induced by the distinct sorted Walsh averages.
    * Unbounded intervals (which occur whenever ``2**(-(n - 1)) > alpha``,
      including all-zero inputs with ``n <= 5`` at ``alpha = 0.05``) are
      reported explicitly with ``unbounded=True`` and ``None`` endpoints.
    * When zero-dropping and ties make the exact acceptance set non-contiguous,
      the conservative convex hull ``[inf A, sup A]`` is reported with
      ``is_contiguous=False``.
    """
    if not differences:
        raise ValueError("differences must be non-empty")
    alpha_frac = _to_alpha_fraction(alpha, "alpha")
    exact_diffs = [_to_fraction(v, f"differences[{idx}]") for idx, v in enumerate(differences)]
    n = len(exact_diffs)

    # All n*(n+1)/2 paired Walsh averages (including zeros and duplicates).
    walsh_all = sorted(
        (exact_diffs[i] + exact_diffs[j]) / 2
        for i in range(n)
        for j in range(i, n)
    )
    mid_idx = len(walsh_all) // 2
    if len(walsh_all) % 2 == 1:
        hl_exact = walsh_all[mid_idx]
    else:
        hl_exact = (walsh_all[mid_idx - 1] + walsh_all[mid_idx]) / 2

    distinct_walsh = sorted(set(walsh_all))

    # On both outer rays (-inf, w_0) and (w_K, +inf), all n shifted values have
    # identical sign and none are zero, so exact two-sided p = min(1, 2^-(n-1)).
    outer_p = min(Fraction(1, 1), Fraction(1, 1 << (n - 1)))
    outer_accepted = outer_p > alpha_frac

    # Partition of R:
    # piece 0: (-inf, w_0)
    # piece 2k + 1: {w_k}
    # piece 2k + 2: (w_k, w_{k+1})
    # piece 2K: (w_{K-1}, +inf)
    # Each piece stores (lo_bound, hi_bound, accepted) where None means +/-inf.
    pieces: list[tuple[Fraction | None, Fraction | None, bool]] = [
        (None, distinct_walsh[0], outer_accepted)
    ]
    for k, w in enumerate(distinct_walsh):
        p_point = _exact_signed_rank_fractions([d - w for d in exact_diffs])[7]
        pieces.append((w, w, p_point > alpha_frac))
        if k + 1 < len(distinct_walsh):
            w_next = distinct_walsh[k + 1]
            mid_shift = (w + w_next) / 2
            p_open = _exact_signed_rank_fractions([d - mid_shift for d in exact_diffs])[7]
            pieces.append((w, w_next, p_open > alpha_frac))
    pieces.append((distinct_walsh[-1], None, outer_accepted))

    accepted_indices = [idx for idx, (_, _, ok) in enumerate(pieces) if ok]
    if not accepted_indices:
        raise ValueError(
            f"exact test-inversion acceptance set is empty at alpha={float(alpha_frac)}"
        )

    is_contiguous = accepted_indices == list(
        range(accepted_indices[0], accepted_indices[-1] + 1)
    )
    lo_bound = pieces[accepted_indices[0]][0]
    hi_bound = pieces[accepted_indices[-1]][1]
    lower_unbounded = lo_bound is None
    upper_unbounded = hi_bound is None

    return {
        **_metadata(),
        "n_total": n,
        "n_walsh_averages": len(walsh_all),
        "n_distinct_walsh_averages": len(distinct_walsh),
        "estimate": float(hl_exact),
        "confidence_level": float(Fraction(1, 1) - alpha_frac),
        "alpha": float(alpha_frac),
        "lower": None if lo_bound is None else float(lo_bound),
        "upper": None if hi_bound is None else float(hi_bound),
        "lower_unbounded": lower_unbounded,
        "upper_unbounded": upper_unbounded,
        "unbounded": lower_unbounded or upper_unbounded,
        "is_contiguous": is_contiguous,
        "outer_ray_two_sided_p": float(outer_p),
        "outer_ray_two_sided_p_exact": _fraction_str(outer_p),
    }


def holm_adjust(
    p_values: Mapping[str, RealInput],
    *,
    alpha: RealInput = FAMILY_ALPHA,
) -> dict[str, Any]:
    """Holm step-down family-wise error adjustment at level ``alpha``."""
    if not p_values:
        raise ValueError("p_values must be non-empty")
    alpha_frac = _to_alpha_fraction(alpha, "alpha")

    exact_ps: dict[str, Fraction] = {}
    for hyp_id, raw_p in p_values.items():
        if not isinstance(hyp_id, str) or not hyp_id:
            raise TypeError("hypothesis ids must be non-empty strings")
        # Accept Fraction directly or exact decimal float via str for clean
        # boundary comparisons (e.g. 0.01 * 5 == 0.05).
        if isinstance(raw_p, Fraction):
            p_frac = raw_p
        elif isinstance(raw_p, float):
            if not math.isfinite(raw_p):
                raise ValueError(f"p-value for {hyp_id!r} must be finite")
            p_frac = Fraction(str(raw_p))
        else:
            p_frac = _to_fraction(raw_p, f"p_values[{hyp_id!r}]")
        if not (Fraction(0, 1) <= p_frac <= Fraction(1, 1)):
            raise ValueError(f"p-value for {hyp_id!r} must lie in [0, 1], got {raw_p!r}")
        exact_ps[hyp_id] = p_frac

    ordered_ids = sorted(exact_ps, key=lambda key: (exact_ps[key], key))
    m = len(ordered_ids)
    results: dict[str, dict[str, Any]] = {}
    running_max = Fraction(0, 1)
    still_rejecting = True

    for idx, hyp_id in enumerate(ordered_ids):
        multiplier = m - idx
        raw_p = exact_ps[hyp_id]
        step_threshold = alpha_frac / multiplier
        candidate_adj = min(Fraction(1, 1), raw_p * multiplier)
        if candidate_adj > running_max:
            running_max = candidate_adj
        adjusted_p = running_max
        if still_rejecting and raw_p <= step_threshold:
            rejected = True
        else:
            still_rejecting = False
            rejected = False
        results[hyp_id] = {
            "raw_p": float(raw_p),
            "raw_p_exact": _fraction_str(raw_p),
            "adjusted_p": float(adjusted_p),
            "adjusted_p_exact": _fraction_str(adjusted_p),
            "step_rank": idx + 1,
            "step_multiplier": multiplier,
            "step_threshold": float(step_threshold),
            "rejected": rejected,
        }

    return {
        **_metadata(),
        "family_size": m,
        "alpha": float(alpha_frac),
        "ordered_ids": ordered_ids,
        "results": results,
    }


def analyze_primary_family(
    paired_differences: Mapping[str, Sequence[RealInput]],
    *,
    reordering_fallback: bool = False,
    fwer_alpha: RealInput = FAMILY_ALPHA,
    ci_alpha: RealInput = CI_ALPHA,
) -> dict[str, Any]:
    """Run exact left-tailed signed-rank tests, HL CIs, and Holm on synthetic pairs."""
    fallback = _require_bool(reordering_fallback, "reordering_fallback")
    active = ACTIVE_FAMILY_REORDERING_FALLBACK if fallback else ACTIVE_FAMILY_FULL
    expected_keys = set(active)
    provided_keys = set(paired_differences.keys())
    if provided_keys != expected_keys:
        missing = sorted(expected_keys - provided_keys)
        extra = sorted(provided_keys - expected_keys)
        raise ValueError(
            f"paired_differences keys must match active family {list(active)} "
            f"(missing={missing}, unexpected={extra})"
        )

    tests: dict[str, dict[str, Any]] = {}
    intervals: dict[str, dict[str, Any]] = {}
    exact_raw_ps: dict[str, Fraction] = {}

    for hyp_id in active:
        diffs = paired_differences[hyp_id]
        test_res = exact_wilcoxon_signed_rank(diffs, alternative="less")
        ci_res = hodges_lehmann_estimate_and_ci(diffs, alpha=ci_alpha)
        tests[hyp_id] = test_res
        intervals[hyp_id] = ci_res
        num, den = test_res["p_value_exact"].split("/")
        exact_raw_ps[hyp_id] = Fraction(int(num), int(den))

    holm_res = holm_adjust(exact_raw_ps, alpha=fwer_alpha)

    hypotheses: dict[str, dict[str, Any]] = {}
    for hyp_id in active:
        hypotheses[hyp_id] = {
            "spec": dict(PRIMARY_HYPOTHESES[hyp_id]),
            "test": tests[hyp_id],
            "hodges_lehmann": intervals[hyp_id],
            "holm": holm_res["results"][hyp_id],
        }

    return {
        **_metadata(),
        "reordering_fallback": fallback,
        "active_hypotheses": list(active),
        "fwer_alpha": holm_res["alpha"],
        "ci_alpha": float(_to_alpha_fraction(ci_alpha, "ci_alpha")),
        "holm_ordered_ids": holm_res["ordered_ids"],
        "hypotheses": hypotheses,
    }


# ---------------------------------------------------------------------------
# 4. Ordered full topology-specific block replacements (3021-3040) & depletion
# ---------------------------------------------------------------------------


def _primary_topology_order(seed: int) -> tuple[str, str]:
    """Frozen M4C Section 5 alternation: odd seeds diamond-v1 first, even balanced first."""
    if seed % 2 == 1:
        return ("diamond-v1", "diamond-balanced-v1")
    return ("diamond-balanced-v1", "diamond-v1")


def _validate_block_key(item: Any, label: str = "block") -> tuple[int, str]:
    if not (isinstance(item, tuple) and len(item) == 2):
        raise TypeError(f"each {label} entry must be a (seed, topology) 2-tuple")
    seed, topo = item
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError(f"{label} seed must be int, got {type(seed).__name__}")
    if topo not in TOPOLOGIES:
        raise ValueError(f"unknown topology {topo!r}; expected one of {TOPOLOGIES}")
    return (seed, topo)


def _validate_completed_arms_by_block(
    completed_arms_by_block: Mapping[tuple[int, str], Iterable[str]],
) -> dict[tuple[int, str], frozenset[str]]:
    normalized: dict[tuple[int, str], frozenset[str]] = {}
    for raw_key, arms in completed_arms_by_block.items():
        key = _validate_block_key(raw_key, "completed_arms_by_block")
        if isinstance(arms, (str, bytes)):
            raise TypeError(f"completed arms for {key!r} must be an iterable of arm names, not str")
        arm_set: set[str] = set()
        for arm in arms:
            if not isinstance(arm, str):
                raise TypeError(f"arm name in {key!r} must be str, got {type(arm).__name__}")
            if arm not in ARMS:
                raise ValueError(f"unknown arm {arm!r} in {key!r}; expected one of {ARMS}")
            arm_set.add(arm)
        normalized[key] = frozenset(arm_set)
    return normalized


def find_incomplete_blocks(
    scheduled_blocks: Iterable[tuple[int, str]],
    completed_arms_by_block: Mapping[tuple[int, str], Iterable[str]],
) -> dict[str, Any]:
    """Classify scheduled ``(seed, topology)`` blocks as complete or incomplete.

    Under Amendment 1 Section 4, a ``(seed, topology)`` block is complete only
    when all four registered arms completed eligibly; any block missing one or
    more arms or missing its topology record altogether is incomplete and must
    be excluded and replaced as a full four-arm block without discarding an
    eligible block for the other topology on the same seed.
    """
    completed_map = _validate_completed_arms_by_block(completed_arms_by_block)
    required_arms = frozenset(ARMS)
    seen: set[tuple[int, str]] = set()
    complete_blocks: list[tuple[int, str]] = []
    incomplete_blocks: list[dict[str, Any]] = []
    excluded_blocks: list[tuple[int, str]] = []

    for raw_key in scheduled_blocks:
        key = _validate_block_key(raw_key, "scheduled_blocks")
        if key in seen:
            raise ValueError(f"duplicate scheduled block {key!r}")
        seen.add(key)
        seed, topo = key
        if key not in completed_map:
            incomplete_blocks.append(
                {
                    "seed": seed,
                    "topology": topo,
                    "present_arms": [],
                    "missing_arms": list(ARMS),
                    "reason": "missing-topology-block",
                }
            )
            excluded_blocks.append(key)
            continue
        present = completed_map[key]
        if present != required_arms:
            incomplete_blocks.append(
                {
                    "seed": seed,
                    "topology": topo,
                    "present_arms": [a for a in ARMS if a in present],
                    "missing_arms": [a for a in ARMS if a not in present],
                    "reason": "missing-arms",
                }
            )
            excluded_blocks.append(key)
        else:
            complete_blocks.append(key)

    return {
        **_metadata(),
        "complete_blocks": complete_blocks,
        "incomplete_blocks": incomplete_blocks,
        "excluded_blocks": excluded_blocks,
    }


def plan_block_replacements(
    target_n: int,
    *,
    excluded_blocks: Iterable[tuple[int, str]] = (),
    completed_arms_by_block: Mapping[tuple[int, str], Iterable[str]] | None = None,
    reserve_seeds: Sequence[int] = RESERVE_SEEDS,
) -> dict[str, Any]:
    """Simulate ordered full four-arm ``(seed, topology)`` block replacement scheduling.

    * Accepts ``target_n`` in ``[10, 20]`` (confirmatory) or ``3`` (pilot-only).
    * Primary seeds ``3001 .. 3000 + target_n`` run in ascending order with M4C's
      alternating topology order.
    * An excluded or incomplete ``(seed, topology)`` discards that full four-arm
      block while keeping the eligible block on the other topology.
    * When ``completed_arms_by_block`` is supplied, any scheduled ``(seed, topology)``
      block missing from that mapping or missing any of the four registered arms
      is automatically classified as incomplete, excluded, and replaced.
    * The current primary seed's topology pair completes before queued
      replacements run in FIFO exclusion order from ``reserve_seeds``
      (default ``3021..3040``), each using frozen ``adaptiveflow.m4c.arm_order``.
      Synthetic exhaustion cases may supply an ordered prefix of that pool.
    * Exhausting ``reserve_seeds`` when a replacement is still required stops
      execution immediately (``status="reserve-depleted"``, ``halted=True``).
    """
    if isinstance(target_n, bool) or not isinstance(target_n, int):
        raise TypeError("target_n must be an int")
    if target_n != PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY and not (MIN_BLOCKS <= target_n <= MAX_BLOCKS):
        raise ValueError(
            f"target_n must be {PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY} (pilot) "
            f"or in [{MIN_BLOCKS}, {MAX_BLOCKS}], got {target_n}"
        )

    reserve_list = list(reserve_seeds)
    if any(isinstance(s, bool) or not isinstance(s, int) for s in reserve_list):
        raise TypeError("reserve_seeds must contain ints")
    if reserve_list != list(RESERVE_SEEDS[:len(reserve_list)]):
        raise ValueError("reserve_seeds must be an ordered prefix of the registered reserve")

    primary_list = list(range(PRIMARY_SEEDS[0], PRIMARY_SEEDS[0] + target_n))

    excluded_set: set[tuple[int, str]] = set()
    for item in excluded_blocks:
        key = _validate_block_key(item, "excluded_blocks")
        if key in excluded_set:
            raise ValueError(f"duplicate excluded block {key!r}")
        excluded_set.add(key)

    completed_map = (
        _validate_completed_arms_by_block(completed_arms_by_block)
        if completed_arms_by_block is not None
        else None
    )
    required_arms = frozenset(ARMS)

    reserve_queue = deque(reserve_list)
    pending_replacements: deque[dict[str, Any]] = deque()
    execution_log: list[dict[str, Any]] = []
    excluded_log: list[dict[str, Any]] = []
    incomplete_blocks: list[dict[str, Any]] = []
    eligible_by_topology: dict[str, list[int]] = {topo: [] for topo in TOPOLOGIES}
    encountered_exclusions: set[tuple[int, str]] = set()
    scheduled_keys: set[tuple[int, str]] = set()
    reserve_used: list[int] = []
    halted = False

    def _run_block(seed: int, topo: str, role: str, replaces_seed: int | None) -> None:
        key = (seed, topo)
        scheduled_keys.add(key)
        exclusion_reason: str | None = None
        missing_arms: list[str] = []

        if key in excluded_set:
            eligible = False
            exclusion_reason = "explicit-exclusion"
            encountered_exclusions.add(key)
            if completed_map is not None:
                present = completed_map.get(key, frozenset())
                missing_arms = [a for a in ARMS if a not in present]
        elif completed_map is not None:
            if key not in completed_map:
                eligible = False
                exclusion_reason = "missing-topology-block"
                missing_arms = list(ARMS)
            else:
                present = completed_map[key]
                if present != required_arms:
                    eligible = False
                    exclusion_reason = "missing-arms"
                    missing_arms = [a for a in ARMS if a not in present]
                else:
                    eligible = True
        else:
            eligible = True

        entry: dict[str, Any] = {
            "step": len(execution_log) + 1,
            "seed": seed,
            "topology": topo,
            "role": role,
            "arm_order": arm_order(seed),
            "eligible": eligible,
            "replaces_seed": replaces_seed,
        }
        if completed_map is not None:
            entry["exclusion_reason"] = exclusion_reason
            entry["missing_arms"] = missing_arms
        execution_log.append(entry)
        if eligible:
            eligible_by_topology[topo].append(seed)
        else:
            if exclusion_reason in ("missing-topology-block", "missing-arms"):
                incomplete_blocks.append(
                    {
                        "seed": seed,
                        "topology": topo,
                        "role": role,
                        "reason": exclusion_reason,
                        "missing_arms": missing_arms,
                    }
                )
            excluded_log.append(entry)
            pending_replacements.append({"topology": topo, "replaces_seed": seed})

    for primary_seed in primary_list:
        # Finish the current primary seed's topology pair first.
        for topo in _primary_topology_order(primary_seed):
            _run_block(primary_seed, topo, "primary", None)

        # Drain queued replacements in FIFO exclusion order.
        while pending_replacements:
            if not reserve_queue:
                halted = True
                break
            req = pending_replacements.popleft()
            rep_seed = reserve_queue.popleft()
            reserve_used.append(rep_seed)
            _run_block(rep_seed, req["topology"], "replacement", req["replaces_seed"])

        if halted:
            break

    unreached_exclusions = sorted(excluded_set - encountered_exclusions)
    if unreached_exclusions and not halted:
        raise ValueError(
            f"excluded_blocks contains blocks that were never scheduled: {unreached_exclusions}"
        )

    if completed_map is not None and not halted:
        unscheduled_completed = sorted(set(completed_map) - scheduled_keys)
        if unscheduled_completed:
            raise ValueError(
                "completed_arms_by_block contains blocks that were never scheduled: "
                f"{unscheduled_completed}"
            )

    return {
        **_metadata(),
        "target_n": target_n,
        "status": "reserve-depleted" if halted else "complete",
        "halted": halted,
        "execution_log": execution_log,
        "eligible_blocks_by_topology": eligible_by_topology,
        "excluded_log": excluded_log,
        "incomplete_blocks": incomplete_blocks,
        "reserve_used": reserve_used,
        "reserve_remaining": list(reserve_queue),
        "unreplaced_exclusions": list(pending_replacements),
    }


# ---------------------------------------------------------------------------
# 5. Secondary prediction scoring (S5) on a common denominator
# ---------------------------------------------------------------------------


def _within_bound(diff: float, bound: float) -> bool:
    return diff <= bound or math.isclose(diff, bound, rel_tol=1e-12, abs_tol=1e-12)


def _score_s5_cell(metric: str, predicted: float, measured: float) -> bool:
    diff = abs(predicted - measured)
    if metric == "congested_loss_pct":
        return _within_bound(diff, S5_TOLERANCES["congested_loss_abs_pp"])
    if metric == "route_changes":
        if math.isclose(predicted, 0.0, abs_tol=1e-12) or math.isclose(
            predicted, 1.0, abs_tol=1e-12
        ):
            return _within_bound(diff, S5_TOLERANCES["route_changes_small_abs"])
        return _within_bound(diff, S5_TOLERANCES["route_changes_rel"] * abs(measured))
    if metric == "congested_p95_rtt_ms":
        return measured > 0.0 and _within_bound(
            diff, S5_TOLERANCES["congested_p95_rtt_rel"] * measured
        )
    raise ValueError(f"unsupported S5 metric {metric!r}")


def score_s5_predictions(
    measured_cells: Mapping[tuple[str, str], Mapping[str, RealInput | None]],
    predicted_cells: Mapping[str, Mapping[tuple[str, str], Mapping[str, RealInput | None]]],
    *,
    models: Sequence[str] = ("queue", "fluid"),
) -> dict[str, Any]:
    """Score model predictions on a common eligible (topology, arm, metric) denominator.

    * Uses the frozen M4C Section 9 grid (2 topologies x 4 arms x 3 metrics =
      24 cells) and frozen tolerances.
    * Uses ``measured uncongested_mean_rtt_ms + predicted p95_queue_delay_ms``
      for the queue model RTT proxy and ``+ 0.0`` for the fluid model.
    * Any cell missing required measured or predicted values in any model is
      reported in ``unscored_cells`` and excluded from every model's denominator.
    * Measured reordering and modeled ``reorder_exposed_pct`` never enter S5.
    """
    model_list = list(models)
    if len(model_list) != 2 or set(model_list) != {"queue", "fluid"}:
        raise ValueError("S5 requires exactly one queue model and one fluid model")
    for model in model_list:
        if model not in predicted_cells:
            raise ValueError(f"predicted_cells is missing model {model!r}")

    scored_cells: list[dict[str, Any]] = []
    unscored_cells: list[dict[str, Any]] = []
    per_model_correct: dict[str, int] = {m: 0 for m in model_list}
    per_model_metric_correct: dict[str, dict[str, int]] = {
        m: {metric: 0 for metric in S5_SCORED_METRICS} for m in model_list
    }
    metric_denominators: dict[str, int] = {metric: 0 for metric in S5_SCORED_METRICS}

    for topo in TOPOLOGIES:
        for arm in ARMS:
            cell_key = (topo, arm)
            meas_row = measured_cells.get(cell_key)
            for metric in S5_SCORED_METRICS:
                reasons: list[str] = []
                meas_val: float | None = None
                base_rtt: float | None = None

                if meas_row is None or meas_row.get(metric) is None:
                    reasons.append("missing measured value")
                else:
                    meas_val = _to_finite_float(
                        meas_row[metric], f"measured[{cell_key}][{metric}]"
                    )
                    if metric == "congested_p95_rtt_ms":
                        if meas_val <= 0.0:
                            reasons.append("non-positive measured congested p95 RTT")
                        if meas_row.get("uncongested_mean_rtt_ms") is None:
                            reasons.append("missing measured uncongested_mean_rtt_ms baseline")
                        else:
                            base_rtt = _to_finite_float(
                                meas_row["uncongested_mean_rtt_ms"],
                                f"measured[{cell_key}][uncongested_mean_rtt_ms]",
                            )
                            if base_rtt <= 0.0:
                                reasons.append("non-positive measured uncongested RTT baseline")

                model_preds: dict[str, float] = {}
                for model in model_list:
                    pred_row = predicted_cells[model].get(cell_key)
                    if pred_row is None:
                        reasons.append(f"missing {model} prediction cell")
                        continue
                    if metric == "congested_p95_rtt_ms":
                        raw_delay = pred_row.get("p95_queue_delay_ms")
                        if raw_delay is None:
                            if model == "fluid":
                                delay_ms = 0.0
                            else:
                                reasons.append(f"missing {model} p95_queue_delay_ms")
                                continue
                        else:
                            delay_ms = _to_finite_float(
                                raw_delay, f"predicted[{model}][{cell_key}][p95_queue_delay_ms]"
                            )
                            if delay_ms < 0.0 or (model == "fluid" and delay_ms != 0.0):
                                raise ValueError(f"{model} queue delay is invalid for {cell_key}: {delay_ms}")
                        if base_rtt is not None:
                            model_preds[model] = base_rtt + delay_ms
                    else:
                        raw_pred = pred_row.get(metric)
                        if raw_pred is None:
                            reasons.append(f"missing {model} {metric}")
                            continue
                        model_preds[model] = _to_finite_float(
                            raw_pred, f"predicted[{model}][{cell_key}][{metric}]"
                        )

                if reasons or meas_val is None or len(model_preds) != len(model_list):
                    unscored_cells.append(
                        {
                            "topology": topo,
                            "arm": arm,
                            "metric": metric,
                            "reasons": reasons,
                        }
                    )
                    continue

                metric_denominators[metric] += 1
                cell_outcomes: dict[str, dict[str, Any]] = {}
                for model in model_list:
                    pred_val = model_preds[model]
                    ok = _score_s5_cell(metric, pred_val, meas_val)
                    if ok:
                        per_model_correct[model] += 1
                        per_model_metric_correct[model][metric] += 1
                    cell_outcomes[model] = {
                        "predicted": pred_val,
                        "correct": ok,
                    }

                scored_cells.append(
                    {
                        "topology": topo,
                        "arm": arm,
                        "metric": metric,
                        "measured": meas_val,
                        "models": cell_outcomes,
                    }
                )

    common_denom = len(scored_cells)
    total_grid = len(TOPOLOGIES) * len(ARMS) * len(S5_SCORED_METRICS)

    model_summary: dict[str, dict[str, Any]] = {}
    for model in model_list:
        by_metric: dict[str, dict[str, Any]] = {}
        for metric in S5_SCORED_METRICS:
            m_den = metric_denominators[metric]
            m_ok = per_model_metric_correct[model][metric]
            by_metric[metric] = {
                "correct": m_ok,
                "denominator": m_den,
                "proportion": (m_ok / m_den) if m_den else None,
            }
        model_summary[model] = {
            "correct": per_model_correct[model],
            "denominator": common_denom,
            "proportion": (per_model_correct[model] / common_denom) if common_denom else None,
            "by_metric": by_metric,
        }

    return {
        **_metadata(),
        "total_grid_cells": total_grid,
        "common_denominator": common_denom,
        "grid_complete": common_denom == total_grid,
        "excluded_metrics": ["reordering_pct", "reorder_exposed_pct"],
        "models": model_summary,
        "scored_cells": scored_cells,
        "unscored_cells": unscored_cells,
    }


_REPO = Path(__file__).resolve().parents[1]
_DEFAULT_PRIMARY_PREDICTIONS_PATH = _REPO / "protocol" / "m4c" / "predictions.json"
_DEFAULT_RESERVE_COMPANION_PATH = (
    _REPO / "protocol" / "m4c" / "predictions-reserve-3021-3040.json"
)


def _extract_cells_mapping(document: Mapping[str, Any], label: str) -> Mapping[str, Any]:
    if not isinstance(document, Mapping):
        raise TypeError(f"{label} must be a mapping, got {type(document).__name__}")
    nested = document.get("predictions")
    if isinstance(nested, Mapping) and isinstance(nested.get("cells"), Mapping):
        return nested["cells"]
    cells = document.get("cells")
    if isinstance(cells, Mapping):
        return cells
    raise ValueError(f"{label} does not contain a valid 'cells' mapping")


def _index_predictions_with_sources(
    primary_predictions: Mapping[str, Any],
    reserve_companion: Mapping[str, Any] | None = None,
) -> tuple[
    dict[str, dict[tuple[str, str, int], dict[str, float]]],
    dict[tuple[str, str, int], str],
]:
    per_seed: dict[str, dict[tuple[str, str, int], dict[str, float]]] = {
        "queue": {},
        "fluid": {},
    }
    sources: dict[tuple[str, str, int], str] = {}

    docs: list[tuple[str, Mapping[str, Any]]] = [("primary", primary_predictions)]
    if reserve_companion is not None:
        docs.append(("reserve-companion", reserve_companion))

    for source_label, doc in docs:
        cells = _extract_cells_mapping(doc, source_label)
        for cell_key, cell in cells.items():
            if not isinstance(cell, Mapping):
                raise ValueError(f"{source_label} cell {cell_key!r} must be a mapping")
            model = cell.get("model")
            topo = cell.get("topology")
            arm = cell.get("arm")
            if model not in per_seed:
                raise ValueError(f"{source_label} cell {cell_key!r} has unsupported model {model!r}")
            if topo not in TOPOLOGIES:
                raise ValueError(f"{source_label} cell {cell_key!r} has unknown topology {topo!r}")
            if arm not in ARMS:
                raise ValueError(f"{source_label} cell {cell_key!r} has unknown arm {arm!r}")
            per_block = cell.get("per_block")
            if not isinstance(per_block, Sequence) or isinstance(per_block, (str, bytes)):
                raise ValueError(f"{source_label} cell {cell_key!r} is missing 'per_block' list")
            for block in per_block:
                if not isinstance(block, Mapping):
                    raise ValueError(f"{source_label} cell {cell_key!r} contains non-mapping block")
                seed = block.get("block_seed")
                if isinstance(seed, bool) or not isinstance(seed, int):
                    raise ValueError(
                        f"{source_label} cell {cell_key!r} has invalid block_seed {seed!r}"
                    )
                key = (topo, arm, seed)
                if key in per_seed[model]:
                    raise ValueError(
                        f"duplicate {model} prediction for ({topo!r}, {arm!r}, {seed})"
                    )
                metrics_row: dict[str, float] = {}
                for field in ("congested_loss_pct", "route_changes", "p95_queue_delay_ms"):
                    if field in block and block[field] is not None:
                        metrics_row[field] = _to_finite_float(
                            block[field], f"{source_label}[{model}][{key}][{field}]"
                        )
                per_seed[model][key] = metrics_row
                prev_source = sources.get(key)
                if prev_source is not None and prev_source != source_label:
                    raise ValueError(
                        f"conflicting prediction sources for {key!r}: {prev_source!r} vs {source_label!r}"
                    )
                sources[key] = source_label

    return per_seed, sources


def extract_per_seed_predictions(
    primary_predictions: Mapping[str, Any],
    reserve_companion: Mapping[str, Any] | None = None,
) -> dict[str, dict[tuple[str, str, int], dict[str, float]]]:
    """Index per-block predictions by ``(topology, arm, seed)`` for queue and fluid models."""
    per_seed, _ = _index_predictions_with_sources(primary_predictions, reserve_companion)
    return per_seed


def score_s5_matched_seeds(
    measured_by_seed: Mapping[tuple[str, str, int], Mapping[str, RealInput | None]],
    *,
    primary_predictions: Mapping[str, Any] | None = None,
    reserve_companion: Mapping[str, Any] | None = None,
    per_seed_predictions: Mapping[
        str, Mapping[tuple[str, str, int], Mapping[str, RealInput | None]]
    ]
    | None = None,
    models: Sequence[str] = ("queue", "fluid"),
) -> dict[str, Any]:
    """Score S5 predictions on exact matched ``(topology_id, arm, seed)`` entries.

    * Each measured ``(topology_id, arm, seed)`` is matched against the frozen
      prediction for that exact same seed from ``protocol/m4c/predictions.json``
      (seeds ``3001..3020``) or the reserve companion
      ``protocol/m4c/predictions-reserve-3021-3040.json`` (seeds ``3021..3040``).
    * Any measured seed without a frozen prediction in every model raises
      ``ValueError`` (never averaged in, never silently skipped).
    * Per-seed comparisons are reported in ``per_seed_scored`` and
      ``per_seed_summary``, and cell-level S5 scoring aggregates each
      ``(topology, arm, metric)`` cell over its matched executed seeds using the
      frozen M4C Section 9 rules and tolerances via :func:`score_s5_predictions`.
    """
    model_list = list(models)
    if len(model_list) != 2 or set(model_list) != {"queue", "fluid"}:
        raise ValueError("S5 requires exactly one queue model and one fluid model")

    if per_seed_predictions is not None:
        if primary_predictions is not None or reserve_companion is not None:
            raise ValueError(
                "pass either per_seed_predictions or primary_predictions/reserve_companion, not both"
            )
        for model in model_list:
            if model not in per_seed_predictions:
                raise ValueError(f"per_seed_predictions is missing model {model!r}")
        pred_index = per_seed_predictions
        seed_sources: dict[tuple[str, str, int], str] = {}
    else:
        if primary_predictions is None:
            primary_doc = json.loads(
                _DEFAULT_PRIMARY_PREDICTIONS_PATH.read_text(encoding="utf-8")
            )
            if reserve_companion is None and _DEFAULT_RESERVE_COMPANION_PATH.is_file():
                companion_doc: Mapping[str, Any] | None = json.loads(
                    _DEFAULT_RESERVE_COMPANION_PATH.read_text(encoding="utf-8")
                )
            else:
                companion_doc = reserve_companion
        else:
            primary_doc = primary_predictions
            companion_doc = reserve_companion
        pred_index, seed_sources = _index_predictions_with_sources(
            primary_doc, companion_doc
        )

    grouped_seeds: dict[tuple[str, str], list[int]] = {}
    used_seed_sources: dict[int, str] = {}

    for raw_key, meas_row in measured_by_seed.items():
        if not (isinstance(raw_key, tuple) and len(raw_key) == 3):
            raise TypeError(
                "measured_by_seed keys must be (topology_id, arm, seed) 3-tuples"
            )
        topo, arm, seed = raw_key
        if topo not in TOPOLOGIES:
            raise ValueError(f"unknown topology {topo!r}; expected one of {TOPOLOGIES}")
        if arm not in ARMS:
            raise ValueError(f"unknown arm {arm!r}; expected one of {ARMS}")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError(f"seed must be int, got {type(seed).__name__}")
        if not isinstance(meas_row, Mapping):
            raise TypeError(
                f"measured row for {raw_key!r} must be a mapping, got {type(meas_row).__name__}"
            )
        for model in model_list:
            if raw_key not in pred_index[model]:
                raise ValueError(
                    f"unmatched seed {seed} for ({topo!r}, {arm!r}): "
                    f"no frozen {model} prediction available"
                )
        grouped_seeds.setdefault((topo, arm), []).append(seed)
        used_seed_sources[seed] = seed_sources.get(raw_key, "custom")

    for seeds in grouped_seeds.values():
        seeds.sort()

    matched_measured_cells: dict[tuple[str, str], dict[str, float | None]] = {}
    matched_predicted_cells: dict[str, dict[tuple[str, str], dict[str, float | None]]] = {
        m: {} for m in model_list
    }
    per_seed_scored: list[dict[str, Any]] = []
    per_seed_unscored: list[dict[str, Any]] = []
    per_seed_model_correct: dict[str, int] = {m: 0 for m in model_list}
    per_seed_model_metric_correct: dict[str, dict[str, int]] = {
        m: {metric: 0 for metric in S5_SCORED_METRICS} for m in model_list
    }
    per_seed_metric_denoms: dict[str, int] = {metric: 0 for metric in S5_SCORED_METRICS}

    for topo in TOPOLOGIES:
        for arm in ARMS:
            cell_key = (topo, arm)
            seeds = grouped_seeds.get(cell_key)
            if not seeds:
                continue
            cell_meas: dict[str, float | None] = {}
            cell_pred: dict[str, dict[str, float | None]] = {m: {} for m in model_list}

            for metric in S5_SCORED_METRICS:
                metric_meas_vals: list[float] = []
                metric_base_rtts: list[float] = []
                metric_pred_raw: dict[str, list[float]] = {m: [] for m in model_list}
                cell_metric_complete = True

                for seed in seeds:
                    seed_key = (topo, arm, seed)
                    meas_row = measured_by_seed[seed_key]
                    reasons: list[str] = []
                    meas_val: float | None = None
                    base_rtt: float | None = None

                    if meas_row.get(metric) is None:
                        reasons.append("missing measured value")
                    else:
                        meas_val = _to_finite_float(
                            meas_row[metric], f"measured[{seed_key}][{metric}]"
                        )
                        if metric == "congested_p95_rtt_ms":
                            if meas_val <= 0.0:
                                reasons.append("non-positive measured congested p95 RTT")
                            if meas_row.get("uncongested_mean_rtt_ms") is None:
                                reasons.append(
                                    "missing measured uncongested_mean_rtt_ms baseline"
                                )
                            else:
                                base_rtt = _to_finite_float(
                                    meas_row["uncongested_mean_rtt_ms"],
                                    f"measured[{seed_key}][uncongested_mean_rtt_ms]",
                                )
                                if base_rtt <= 0.0:
                                    reasons.append(
                                        "non-positive measured uncongested RTT baseline"
                                    )

                    seed_model_preds: dict[str, float] = {}
                    seed_model_raw: dict[str, float] = {}
                    for model in model_list:
                        pred_row = pred_index[model][seed_key]
                        if metric == "congested_p95_rtt_ms":
                            raw_delay = pred_row.get("p95_queue_delay_ms")
                            if raw_delay is None:
                                if model == "fluid":
                                    delay_ms = 0.0
                                else:
                                    reasons.append(f"missing {model} p95_queue_delay_ms")
                                    continue
                            else:
                                delay_ms = _to_finite_float(
                                    raw_delay,
                                    f"predicted[{model}][{seed_key}][p95_queue_delay_ms]",
                                )
                                if delay_ms < 0.0 or (model == "fluid" and delay_ms != 0.0):
                                    raise ValueError(
                                        f"{model} queue delay is invalid for {seed_key}: {delay_ms}"
                                    )
                            seed_model_raw[model] = delay_ms
                            if base_rtt is not None:
                                seed_model_preds[model] = base_rtt + delay_ms
                        else:
                            raw_pred = pred_row.get(metric)
                            if raw_pred is None:
                                reasons.append(f"missing {model} {metric}")
                                continue
                            pred_val = _to_finite_float(
                                raw_pred, f"predicted[{model}][{seed_key}][{metric}]"
                            )
                            seed_model_raw[model] = pred_val
                            seed_model_preds[model] = pred_val

                    if reasons or meas_val is None or len(seed_model_preds) != len(model_list):
                        cell_metric_complete = False
                        per_seed_unscored.append(
                            {
                                "topology": topo,
                                "arm": arm,
                                "seed": seed,
                                "metric": metric,
                                "reasons": reasons,
                            }
                        )
                        continue

                    per_seed_metric_denoms[metric] += 1
                    seed_outcomes: dict[str, dict[str, Any]] = {}
                    for model in model_list:
                        pred_val = seed_model_preds[model]
                        ok = _score_s5_cell(metric, pred_val, meas_val)
                        if ok:
                            per_seed_model_correct[model] += 1
                            per_seed_model_metric_correct[model][metric] += 1
                        seed_outcomes[model] = {
                            "predicted": pred_val,
                            "correct": ok,
                        }
                        metric_pred_raw[model].append(seed_model_raw[model])

                    metric_meas_vals.append(meas_val)
                    if base_rtt is not None:
                        metric_base_rtts.append(base_rtt)

                    per_seed_scored.append(
                        {
                            "topology": topo,
                            "arm": arm,
                            "seed": seed,
                            "prediction_source": seed_sources.get(seed_key, "custom"),
                            "metric": metric,
                            "measured": meas_val,
                            "models": seed_outcomes,
                        }
                    )

                if cell_metric_complete and metric_meas_vals:
                    n_seeds = len(seeds)
                    cell_meas[metric] = sum(metric_meas_vals) / n_seeds
                    if metric == "congested_p95_rtt_ms":
                        cell_meas["uncongested_mean_rtt_ms"] = (
                            sum(metric_base_rtts) / n_seeds
                        )
                        for model in model_list:
                            cell_pred[model]["p95_queue_delay_ms"] = (
                                sum(metric_pred_raw[model]) / n_seeds
                            )
                    else:
                        for model in model_list:
                            cell_pred[model][metric] = (
                                sum(metric_pred_raw[model]) / n_seeds
                            )
                else:
                    cell_meas[metric] = None
                    for model in model_list:
                        if metric == "congested_p95_rtt_ms":
                            cell_pred[model]["p95_queue_delay_ms"] = (
                                0.0 if model == "fluid" else None
                            )
                        else:
                            cell_pred[model][metric] = None

            matched_measured_cells[cell_key] = cell_meas
            for model in model_list:
                matched_predicted_cells[model][cell_key] = cell_pred[model]

    cell_result = score_s5_predictions(
        matched_measured_cells,
        matched_predicted_cells,
        models=model_list,
    )
    for entry in cell_result["scored_cells"]:
        entry["matched_seeds"] = list(
            grouped_seeds.get((entry["topology"], entry["arm"]), ())
        )
    for entry in cell_result["unscored_cells"]:
        entry["matched_seeds"] = list(
            grouped_seeds.get((entry["topology"], entry["arm"]), ())
        )

    per_seed_denom = len(per_seed_scored)
    per_seed_summary: dict[str, dict[str, Any]] = {}
    for model in model_list:
        by_metric: dict[str, dict[str, Any]] = {}
        for metric in S5_SCORED_METRICS:
            m_den = per_seed_metric_denoms[metric]
            m_ok = per_seed_model_metric_correct[model][metric]
            by_metric[metric] = {
                "correct": m_ok,
                "denominator": m_den,
                "proportion": (m_ok / m_den) if m_den else None,
            }
        per_seed_summary[model] = {
            "correct": per_seed_model_correct[model],
            "denominator": per_seed_denom,
            "proportion": (per_seed_model_correct[model] / per_seed_denom)
            if per_seed_denom
            else None,
            "by_metric": by_metric,
        }

    return {
        **cell_result,
        "matched_seeds_by_cell": {
            f"{topo}|{arm}": list(grouped_seeds[(topo, arm)])
            for topo in TOPOLOGIES
            for arm in ARMS
            if (topo, arm) in grouped_seeds
        },
        "prediction_sources_by_seed": {
            seed: source for seed, source in sorted(used_seed_sources.items())
        },
        "per_seed_scored": per_seed_scored,
        "per_seed_unscored": per_seed_unscored,
        "per_seed_summary": per_seed_summary,
    }
