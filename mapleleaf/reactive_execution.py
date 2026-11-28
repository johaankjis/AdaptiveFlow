"""Reactive routing execution engine (M3.1).

This module turns the pure :mod:`mapleleaf.reactive` policy into an
executable decision loop without touching a real network.  The
:class:`ReactiveExecutionEngine` converts raw link-counter deltas into
:class:`~mapleleaf.reactive.LinkUtilizationSample` entries, asks the
:class:`~mapleleaf.reactive.ReactiveRoutingPolicy` for a decision and,
when the route changes, drives a :class:`ForwardingInterface` (remove
the old route, then install the new one).

The engine itself performs no I/O and reads no clocks: monotonic time
and wall-clock timestamps are always explicit arguments, so every
decision is deterministic and unit-testable.  :func:`write_decision_log`
is the only function with side effects (JSONL append) and lives at the
edge, for the controller to call.
"""

from __future__ import annotations

import dataclasses
import json
import math
from dataclasses import dataclass
from typing import Mapping, Protocol, Sequence, runtime_checkable

from mapleleaf.decision_log import record_from_decision, validate_decision_record
from mapleleaf.reactive import LinkUtilizationSample, ReactiveRoutingPolicy
from mapleleaf.topology import Topology

__all__ = [
    "LinkCounterDelta",
    "compute_utilization",
    "ForwardingInterface",
    "ReactiveExecutionEngine",
    "write_decision_log",
]


@dataclass(frozen=True)
class LinkCounterDelta:
    """Bytes transmitted on one link over one polling interval."""

    link_id: str  # canonical "a-b" with a < b (lexicographic)
    tx_bytes_delta: int
    interval_s: float


def compute_utilization(
    deltas: Sequence[LinkCounterDelta],
    capacities: Mapping[str, int],
    monotonic_s: float = 0.0,
) -> list[LinkUtilizationSample]:
    """Convert link-counter deltas into utilization samples.

    ``utilization = tx_bytes_delta * 8 / interval_s / capacity``.  Raises
    :class:`ValueError` for a non-positive interval, a missing or
    non-positive capacity, or a negative byte delta.  All deltas are
    validated before any sample is built, so the function either
    returns a complete list or raises.
    """
    checked: list[tuple[LinkCounterDelta, int]] = []
    for delta in deltas:
        if not isinstance(delta, LinkCounterDelta):
            raise TypeError(
                f"deltas entries must be LinkCounterDelta, got {delta!r}"
            )
        if isinstance(delta.interval_s, bool) or not isinstance(
            delta.interval_s, (int, float)
        ):
            raise ValueError(
                f"interval_s must be a real number, got {delta.interval_s!r}"
            )
        if not math.isfinite(delta.interval_s) or delta.interval_s <= 0:
            raise ValueError(
                f"interval_s for link {delta.link_id!r} must be positive, "
                f"got {delta.interval_s!r}"
            )
        if isinstance(delta.tx_bytes_delta, bool) or not isinstance(
            delta.tx_bytes_delta, int
        ):
            raise ValueError(
                f"tx_bytes_delta must be an integer, got {delta.tx_bytes_delta!r}"
            )
        if delta.tx_bytes_delta < 0:
            raise ValueError(
                f"tx_bytes_delta for link {delta.link_id!r} must be "
                f"non-negative, got {delta.tx_bytes_delta!r}"
            )
        capacity = capacities.get(delta.link_id, _MISSING)
        if capacity is _MISSING:
            raise ValueError(f"missing capacity for link {delta.link_id!r}")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
            raise ValueError(
                f"capacity for link {delta.link_id!r} must be a positive "
                f"integer, got {capacity!r}"
            )
        checked.append((delta, capacity))

    now = _as_finite_float(monotonic_s, "monotonic_s")
    return [
        LinkUtilizationSample(
            link_id=delta.link_id,
            utilization_ratio=(delta.tx_bytes_delta * 8 / delta.interval_s) / capacity,
            monotonic_s=now,
        )
        for delta, capacity in checked
    ]


_MISSING = object()


@runtime_checkable
class ForwardingInterface(Protocol):
    """The two operations the engine needs from the forwarding plane."""

    def install_route(self, route: Sequence[str]) -> None:
        """Install ``route`` (node-ID sequence) in the forwarding plane."""

    def remove_route(self, route: Sequence[str]) -> None:
        """Remove ``route`` from the forwarding plane."""


class ReactiveExecutionEngine:
    """Pure execution loop binding the reactive policy to a forwarding plane.

    :meth:`observe` is the single entry point: it converts counter
    deltas into samples, asks the embedded
    :class:`~mapleleaf.reactive.ReactiveRoutingPolicy` for a decision,
    applies it to the forwarding plane (remove the previous route, then
    install the new one) and appends a validated
    ``mapleleaf.decision-log-v1`` record.  All observations must be
    offered in non-decreasing monotonic time; violations raise
    :class:`ValueError` and leave the engine state untouched.
    """

    def __init__(
        self,
        topology: Topology,
        forwarding: ForwardingInterface,
        *,
        high_threshold: float = 0.8,
        low_threshold: float = 0.5,
        min_dwell_s: float = 2.0,
        decision_latency_s: float = 0.01,
    ) -> None:
        if not isinstance(forwarding, ForwardingInterface):
            raise ValueError(
                f"forwarding must provide install_route/remove_route, "
                f"got {type(forwarding).__name__}"
            )
        latency = _as_finite_float(decision_latency_s, "decision_latency_s")
        if latency < 0:
            raise ValueError(
                f"decision_latency_s must be non-negative, got {decision_latency_s!r}"
            )
        self._policy = ReactiveRoutingPolicy(
            topology,
            high_threshold=high_threshold,
            low_threshold=low_threshold,
            min_dwell_s=min_dwell_s,
        )
        self._forwarding = forwarding
        self._decision_latency_s = latency
        self._records: list[dict] = []
        self._last_monotonic_s: float | None = None

    # -- public API ------------------------------------------------------

    def observe(
        self,
        deltas: Sequence[LinkCounterDelta],
        capacities: Mapping[str, int],
        monotonic_s: float,
        *,
        timestamp_s: float | None = None,
    ) -> list[dict]:
        """Process one polling interval and return the decision record(s).

        ``timestamp_s`` (wall-clock epoch seconds) defaults to
        ``monotonic_s`` so the engine never reads a clock itself; the
        controller should pass ``time.time()`` when wall-clock
        timestamps matter.  Raises :class:`ValueError` on non-monotonic
        or negative time, or when a delta references a link without a
        capacity; in that case no state changes.

        Known limitation: on a ``switch-route`` decision the previous
        route's rules are removed *before* the new route's rules are
        installed (the safe ordering — installing first would create
        conflicting exact-match rules on shared switches).  There is a
        brief forwarding interruption while both rule sets are in
        flux; matching traffic hits the table-miss drop during it.
        """
        now = _as_finite_float(monotonic_s, "monotonic_s")
        if now < 0:
            raise ValueError(f"monotonic_s must be non-negative, got {monotonic_s!r}")
        if self._last_monotonic_s is not None and now < self._last_monotonic_s:
            raise ValueError(
                f"monotonic time must not go backwards: {now!r} < "
                f"last observation {self._last_monotonic_s!r}"
            )

        samples = compute_utilization(deltas, capacities, monotonic_s=now)
        decision = self._policy.decide(samples, now)
        if decision.action == "switch-route":
            self._forwarding.remove_route(decision.previous_route)
            self._forwarding.install_route(decision.route)
        record_decision = decision
        if decision.action == "switch-route" and decision.trigger_link_id is None:
            # Switch-back decisions carry no trigger link when the
            # vacated route is idle; the schema requires one, so derive
            # it from the observation (max-utilization link of the
            # previous route, lexically first on ties, 0.0 when idle).
            link_id, util = self._switch_trigger(decision, samples)
            record_decision = dataclasses.replace(
                decision, trigger_link_id=link_id, trigger_utilization=util
            )
        record = record_from_decision(
            record_decision,
            monotonic_s=now,
            timestamp_s=now if timestamp_s is None else timestamp_s,
            decision_latency_s=self._decision_latency_s,
            high_threshold=self._policy.high_threshold,
            low_threshold=self._policy.low_threshold,
        )
        validate_decision_record(record)
        self._records.append(record)
        self._last_monotonic_s = now
        return [record]

    # -- internals -------------------------------------------------------

    @staticmethod
    def _switch_trigger(decision, samples):
        """Max-utilization link of ``decision.previous_route`` from samples."""
        latest: dict[str, float] = {}
        for sample in samples:
            previous = latest.get(sample.link_id)
            if previous is None or sample.utilization_ratio > previous:
                latest[sample.link_id] = sample.utilization_ratio
        best_link: str | None = None
        best_util = 0.0
        for u, v in zip(decision.previous_route, decision.previous_route[1:]):
            link_id = "-".join(sorted((u, v)))
            util = latest.get(link_id, 0.0)
            if (
                best_link is None
                or util > best_util
                or (util == best_util and link_id < best_link)
            ):
                best_link, best_util = link_id, util
        return best_link, best_util

    @property
    def decision_records(self) -> tuple[dict, ...]:
        """Every decision record produced so far, oldest first."""
        return tuple(self._records)

    @property
    def switch_count(self) -> int:
        """Number of route changes decided so far."""
        return self._policy.route_change_count

    @property
    def current_route(self) -> tuple[str, ...]:
        """The active route after the most recent decision."""
        return self._policy.current_route


def write_decision_log(path, records) -> None:
    """Append decision records to ``path`` as validated JSONL.

    Every record is validated before anything is written, so the file
    is either left untouched or extended with complete valid lines.
    """
    entries = list(records)
    for record in entries:
        validate_decision_record(record)
    if not entries:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for record in entries:
            fh.write(json.dumps(record, sort_keys=True) + "\n")


def _as_finite_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return result
