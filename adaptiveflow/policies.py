"""Routing decision rules behind one offline interface (design section 4).

Every policy sees the same :class:`Observation` once per control interval
and answers with the route to use during the next interval:

* :class:`ConventionalPolicy` - the static shortest path (M2B baseline);
* :class:`ReactiveBaselinePolicy` - the unmodified M3
  ``mapleleaf.reactive.ReactiveRoutingPolicy``, fed exactly what the live
  controller feeds it (utilization of switch-to-switch links);
* :class:`AdaptiveFlowPolicy` - the proposed predictive, stability-aware rule.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping

from mapleleaf.reactive import LinkUtilizationSample, ReactiveRoutingPolicy
from mapleleaf.topology import Topology

from .network import FluidNetwork
from .predictor import HoltPredictor

__all__ = [
    "AdaptiveFlowParams",
    "AdaptiveFlowPolicy",
    "ConventionalPolicy",
    "Observation",
    "ReactiveBaselinePolicy",
]


@dataclass(frozen=True)
class Observation:
    """Telemetry for one finished control interval.

    ``link_rates_bps`` is what transmit counters report per link (managed
    traffic carried plus background).  ``ingress_rate_bps`` is the rate
    entering the network on the source access link: the offered demand.
    """

    now_s: float
    link_rates_bps: Mapping[str, float]
    ingress_rate_bps: float
    #: Rate leaving the network on the destination access link (delivered).
    #: ``None`` means "not measured": the policy then assumes no loss.
    egress_rate_bps: float | None = None


class ConventionalPolicy:
    """Static shortest path; never changes route."""

    name = "conventional"

    def __init__(self, network: FluidNetwork) -> None:
        self.current_route = network.default_route
        self.decisions: list[dict[str, Any]] = []

    def decide(self, observation: Observation) -> tuple[str, ...]:
        return self.current_route


class ReactiveBaselinePolicy:
    """The M3 reactive policy, unmodified, driven as the live controller drives it."""

    name = "reactive"

    def __init__(self, network: FluidNetwork, topology: Topology, **thresholds: float) -> None:
        self._network = network
        self._policy = ReactiveRoutingPolicy(topology, **thresholds)
        self.current_route = tuple(self._policy.current_route)
        self.decisions: list[dict[str, Any]] = []

    def decide(self, observation: Observation) -> tuple[str, ...]:
        samples = [
            LinkUtilizationSample(
                link_id=lid,
                utilization_ratio=observation.link_rates_bps.get(lid, 0.0)
                / self._network.capacity_bps[lid],
                monotonic_s=observation.now_s,
            )
            for lid in sorted(self._network.core_links)
        ]
        decision = self._policy.decide(samples, observation.now_s)
        if decision.action == "switch-route":
            self.decisions.append(
                {
                    "time_s": observation.now_s,
                    "action": decision.action,
                    "route": tuple(decision.route),
                    "previous_route": tuple(decision.previous_route),
                    "reason": decision.reason,
                }
            )
        self.current_route = tuple(decision.route)
        return self.current_route


@dataclass(frozen=True)
class AdaptiveFlowParams:
    """Tunable parameters of AdaptiveFlow (design table 4.1)."""

    high: float = 0.8              # theta_high: predicted-utilization ceiling
    low: float = 0.5               # theta_low: return threshold for the default route
    gain_margin: float = 0.10      # delta: minimum predicted improvement to move
    leave_hold_s: float = 0.5      # T_leave: overload must be predicted this long
    return_hold_s: float = 15.0    # T_ret: default must be predicted safe this long
    loss_tolerance: float = 0.10   # eps: smoothed delivery shortfall treated as loss
    min_dwell_s: float = 2.0       # tau_d: minimum time between route changes
    horizon: int = 4               # H: look-ahead in control intervals
    switch_budget: int = 4         # N_max: route changes allowed per window
    budget_window_s: float = 30.0  # W
    background_alpha: float = 0.3  # smoothing of the background-rate estimate
    # Ablation switches (M4B).  The defaults are the M4A design.
    counterfactual_return: bool = True  # False: return when the ACTIVE route looks idle
    use_loss_evidence: bool = True      # False: ignore the delivered/offered ratio
    # Post-hoc revision r1 (M4B finding "stale loss evidence"): also require
    # the newest raw delivery ratio to show loss, so an overload that has
    # already ended cannot trigger a move.  False reproduces M4A exactly.
    fresh_loss_evidence: bool = False

    def __post_init__(self) -> None:
        if not 0.0 <= self.low <= self.high:
            raise ValueError("require 0 <= low <= high")
        if self.high <= 0.0:
            raise ValueError("high must be positive")
        if self.gain_margin < 0.0 or self.min_dwell_s < 0.0 or self.budget_window_s <= 0.0:
            raise ValueError("gain_margin and min_dwell_s must be >= 0, budget_window_s > 0")
        if self.leave_hold_s < 0.0 or self.return_hold_s < 0.0:
            raise ValueError("leave_hold_s and return_hold_s must be >= 0")
        if not 0.0 <= self.loss_tolerance < 1.0:
            raise ValueError("loss_tolerance must be in [0, 1)")
        if min(self.horizon, self.switch_budget) < 1:
            raise ValueError("horizon and switch_budget must be >= 1")
        if not 0.0 < self.background_alpha <= 1.0:
            raise ValueError("background_alpha must be in (0, 1]")


@dataclass
class _State:
    over_since: float | None = None   # first observation of the current overload run
    safe_since: float | None = None   # first observation of the current safe run
    last_change_s: float | None = None
    recent_changes: deque = field(default_factory=deque)
    delivery_ratio: float = 1.0       # smoothed delivered / offered
    raw_delivery_ratio: float = 1.0   # newest unsmoothed delivered / offered


class AdaptiveFlowPolicy:
    """Predictive, stability-aware route selection (design algorithm 1).

    Each interval it (1) updates a demand forecast from the ingress rate,
    (2) estimates per-link background traffic, (3) predicts, for *every*
    candidate route, the utilization that route would have if the forecast
    demand were placed on it, and (4) changes route only when the predicted
    gain is sustained and large enough and the stability constraints
    (minimum dwell, switch budget) allow it.
    """

    name = "adaptiveflow"

    def __init__(
        self,
        network: FluidNetwork,
        params: AdaptiveFlowParams | None = None,
        predictor: Any = None,
    ) -> None:
        self._network = network
        self.params = params or AdaptiveFlowParams()
        self.predictor = predictor if predictor is not None else HoltPredictor()
        self.current_route = network.default_route
        self._background: dict[str, float] = {lid: 0.0 for lid in network.capacity_bps}
        self._state = _State()
        self.decisions: list[dict[str, Any]] = []
        #: One entry per interval: forecasts and predicted utilizations.
        self.trace: list[dict[str, Any]] = []

    # -- prediction ---------------------------------------------------------

    def _update_delivery(self, observation: Observation) -> None:
        """Equation 4.1: smoothed delivered/offered ratio of the aggregate.

        Ingress and egress counters are read at slightly different instants
        and are noisy, so the raw ratio is smoothed before it is trusted.
        """
        offered = max(0.0, float(observation.ingress_rate_bps))
        if observation.egress_rate_bps is None or offered <= 0.0:
            return
        raw = min(1.0, max(0.0, float(observation.egress_rate_bps)) / offered)
        alpha = self.params.background_alpha
        self._state.raw_delivery_ratio = raw
        self._state.delivery_ratio = alpha * raw + (1.0 - alpha) * self._state.delivery_ratio

    def _delivery(self, observation: Observation) -> tuple[float, bool]:
        """Delivered rate of the managed aggregate and whether it is lossy."""
        offered = max(0.0, float(observation.ingress_rate_bps))
        if not self.params.use_loss_evidence:
            return offered, False
        ratio = self._state.delivery_ratio
        lossy = ratio < 1.0 - self.params.loss_tolerance
        if self.params.fresh_loss_evidence:
            lossy = lossy and self._state.raw_delivery_ratio < 1.0 - self.params.loss_tolerance
        return offered * ratio, lossy

    def _update_background(self, observation: Observation) -> None:
        """Equation 4.2: background = measured rate minus the managed share.

        The managed share of an active-route link lies between the delivered
        rate and the offered rate.  When the route is losing traffic the
        delivered rate is used, so a saturated link's background is not
        under-estimated.
        """
        active = set(self._network.route_links(self.current_route))
        alpha = self.params.background_alpha
        delivered, lossy = self._delivery(observation)
        share = delivered if lossy else observation.ingress_rate_bps
        for lid in self._network.capacity_bps:
            measured = max(0.0, float(observation.link_rates_bps.get(lid, 0.0)))
            managed = min(share, measured) if lid in active else 0.0
            raw = max(0.0, measured - managed)
            self._background[lid] = alpha * raw + (1.0 - alpha) * self._background[lid]

    def predicted_utilization(self, route: tuple[str, ...], demand_bps: float) -> float:
        """Equation 4.3: worst link of ``route`` carrying ``demand_bps``."""
        return max(
            (self._background[lid] + demand_bps) / self._network.capacity_bps[lid]
            for lid in self._network.route_links(route)
        )

    # -- stability constraints ----------------------------------------------

    def _blocked(self, now_s: float) -> str | None:
        state, params = self._state, self.params
        if state.last_change_s is not None and now_s - state.last_change_s < params.min_dwell_s:
            return "minimum dwell not elapsed"
        while state.recent_changes and now_s - state.recent_changes[0] >= params.budget_window_s:
            state.recent_changes.popleft()
        if len(state.recent_changes) >= params.switch_budget:
            return "switch budget exhausted"
        return None

    # -- decision -----------------------------------------------------------

    def decide(self, observation: Observation) -> tuple[str, ...]:
        params, state, network = self.params, self._state, self._network
        self.predictor.update(observation.ingress_rate_bps)
        self._update_delivery(observation)
        self._update_background(observation)
        horizons = range(1, params.horizon + 1)
        # Point forecast drives leaving; the upper bound drives returning.
        # Forecast uncertainty therefore only ever makes a change less likely.
        demand_point = max(self.predictor.forecast(h) for h in horizons)
        demand_upper = max(self.predictor.upper(h) for h in horizons)

        rho = {route: self.predicted_utilization(route, demand_point) for route in network.routes}
        active = self.current_route
        default = network.default_route
        delivered, lossy = self._delivery(observation)
        if lossy and delivered > 0.0:
            # Equation 4.4: measured loss is direct evidence of overload, so
            # the active route is at least offered / delivered utilized.
            rho[active] = max(rho[active], observation.ingress_rate_bps / delivered)
        elif lossy:
            rho[active] = max(rho[active], float("inf"))
        rho_active = rho[active]
        rho_default_upper = self.predicted_utilization(default, demand_upper)
        if active == default:
            rho_default_upper = max(rho_default_upper, rho_active)

        now = observation.now_s
        if rho_active >= params.high:
            state.over_since = now if state.over_since is None else state.over_since
        else:
            state.over_since = None
        if params.counterfactual_return:
            return_signal = rho_default_upper
        else:
            # Ablation: the reactive baseline's return test - the measured
            # utilization of the route the traffic is on now.
            return_signal = max(
                (
                    float(observation.link_rates_bps.get(lid, 0.0)) / network.capacity_bps[lid]
                    for lid in network.route_links(active)
                    if lid in network.core_links
                ),
                default=0.0,
            )
        if active != default and return_signal <= params.low:
            state.safe_since = now if state.safe_since is None else state.safe_since
        else:
            state.safe_since = None
        held = 1e-9  # tolerance for accumulated floating-point time

        target: tuple[str, ...] | None = None
        reason = "predicted utilization within the hysteresis band"
        if state.over_since is not None and now - state.over_since >= params.leave_hold_s - held:
            best = min(
                (r for r in network.routes if r != active),
                key=lambda r: (rho[r], r != default, r),
                default=None,
            )
            if best is None:
                reason = "no alternate route"
            elif rho_active - rho[best] >= params.gain_margin:
                target, reason = best, "predicted overload on the active route"
            else:
                reason = "no alternate with sufficient predicted gain"
        elif state.safe_since is not None and now - state.safe_since >= params.return_hold_s - held:
            target, reason = default, "default route predicted safe"

        blocked = self._blocked(observation.now_s) if target is not None else None
        self.trace.append(
            {
                "time_s": observation.now_s,
                "demand_bps": observation.ingress_rate_bps,
                "forecast_bps": self.predictor.forecast(1),
                "demand_point_bps": demand_point,
                "demand_upper_bps": demand_upper,
                "rho_active": rho_active,
                "rho_default_upper": rho_default_upper,
                "reason": reason if blocked is None else f"{reason}; held: {blocked}",
            }
        )
        if target is None or blocked is not None:
            return active

        self.decisions.append(
            {
                "time_s": observation.now_s,
                "action": "switch-route",
                "route": target,
                "previous_route": active,
                "reason": reason,
                "rho_previous": rho_active,
                "rho_target": rho[target],
                "demand_point_bps": demand_point,
                "demand_upper_bps": demand_upper,
            }
        )
        self.current_route = target
        state.last_change_s = observation.now_s
        state.recent_changes.append(observation.now_s)
        state.over_since = None
        state.safe_since = None
        state.delivery_ratio = 1.0  # the new route starts with a clean record
        state.raw_delivery_ratio = 1.0
        return target
