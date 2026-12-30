"""Lightweight demand predictors (design section 3).

A predictor consumes one demand measurement per control interval and
returns a point forecast and a conservative upper bound ``h`` intervals
ahead.  All predictors are O(1) per update, need no training phase and
hold a constant amount of state, which is what "lightweight" means here.
"""

from __future__ import annotations

import math

__all__ = ["HoltPredictor", "LastValuePredictor"]


def _check_unit(value: float, name: str, *, allow_zero: bool = False) -> float:
    value = float(value)
    low_ok = value >= 0.0 if allow_zero else value > 0.0
    if not (math.isfinite(value) and low_ok and value <= 1.0):
        raise ValueError(f"{name} must be in {'[' if allow_zero else '('}0, 1], got {value!r}")
    return value


class LastValuePredictor:
    """Persistence forecast: the next value equals the last one.

    This is the ablation predictor.  With it AdaptiveFlow keeps its
    counterfactual and stability logic but has no forecasting, which
    separates the contribution of the two ideas.
    """

    name = "last-value"

    def __init__(self) -> None:
        self._last: float | None = None

    @property
    def ready(self) -> bool:
        return self._last is not None

    def update(self, value: float) -> None:
        self._last = max(0.0, float(value))

    def forecast(self, horizon: int = 1) -> float:
        return 0.0 if self._last is None else self._last

    def upper(self, horizon: int = 1) -> float:
        return self.forecast(horizon)


class HoltPredictor:
    """Damped-trend double exponential smoothing with a residual-based bound.

    State: level ``l``, trend ``t`` and mean absolute one-step error ``s``.
    For a measurement ``x`` (equations 3.1-3.4 of the design)::

        e  = x - (l + phi * t)                 one-step forecast error
        l' = alpha * x + (1 - alpha) * (l + phi * t)
        t' = beta * (l' - l) + (1 - beta) * phi * t
        s' = gamma * |e| + (1 - gamma) * s

    Forecast ``h`` steps ahead: ``l + (phi + phi^2 + ... + phi^h) * t``,
    clipped at zero.  Upper bound: forecast ``+ z * s``.
    """

    name = "holt-damped"

    def __init__(
        self,
        *,
        alpha: float = 0.5,
        beta: float = 0.3,
        phi: float = 0.9,
        gamma: float = 0.2,
        z: float = 1.0,
    ) -> None:
        self.alpha = _check_unit(alpha, "alpha")
        self.beta = _check_unit(beta, "beta", allow_zero=True)
        self.phi = _check_unit(phi, "phi", allow_zero=True)
        self.gamma = _check_unit(gamma, "gamma")
        if not (math.isfinite(z) and z >= 0.0):
            raise ValueError(f"z must be a non-negative finite number, got {z!r}")
        self.z = float(z)
        self._level: float | None = None
        self._trend = 0.0
        self._abs_error = 0.0
        self.last_error: float | None = None

    @property
    def ready(self) -> bool:
        return self._level is not None

    @property
    def level(self) -> float:
        return 0.0 if self._level is None else self._level

    @property
    def trend(self) -> float:
        return self._trend

    @property
    def abs_error(self) -> float:
        return self._abs_error

    def update(self, value: float) -> None:
        x = max(0.0, float(value))
        if self._level is None:
            self._level = x
            return
        prior = self._level + self.phi * self._trend
        error = x - prior
        level = self.alpha * x + (1.0 - self.alpha) * prior
        self._trend = self.beta * (level - self._level) + (1.0 - self.beta) * self.phi * self._trend
        self._level = level
        self._abs_error = self.gamma * abs(error) + (1.0 - self.gamma) * self._abs_error
        self.last_error = error

    def _damping_sum(self, horizon: int) -> float:
        if horizon < 1:
            raise ValueError(f"horizon must be >= 1, got {horizon!r}")
        if self.phi == 1.0:
            return float(horizon)
        return self.phi * (1.0 - self.phi ** horizon) / (1.0 - self.phi)

    def forecast(self, horizon: int = 1) -> float:
        damping = self._damping_sum(horizon)
        if self._level is None:
            return 0.0
        return max(0.0, self._level + damping * self._trend)

    def upper(self, horizon: int = 1) -> float:
        return self.forecast(horizon) + self.z * self._abs_error
