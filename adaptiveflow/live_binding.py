"""Controller binding for the registered AdaptiveFlow arms (M6A.1).

The MapleLeaf controller never imports AdaptiveFlow.  It loads an external
policy engine from the ``MAPLELEAF_POLICY_ENGINE`` module path, and for the
two registered AdaptiveFlow arms that path is :data:`ENGINE_SPEC`::

    MAPLELEAF_ROUTING_POLICY=adaptiveflow-r1
    MAPLELEAF_POLICY_ENGINE=adaptiveflow.live_binding:build_engine

:func:`build_engine` follows the factory signature of the integration
contract (section 3.1) and wraps
:class:`adaptiveflow.live_engine.AdaptiveFlowExecutionEngine` unchanged: the
registered policies, parameters and decision rule are not touched.  The
topology is reconstructed from the route plan with
:func:`mapleleaf.controller.topology_from_plan`, the same reconstruction the
reactive controller path uses.
"""

from __future__ import annotations

from typing import Any

from mapleleaf.controller import topology_from_plan
from mapleleaf.emulation_contracts import RoutePlan
from mapleleaf.reactive_execution import ForwardingInterface

from .live_engine import ARMS, AdaptiveFlowExecutionEngine

__all__ = ["ARMS", "ENGINE_SPEC", "build_engine"]

#: The ``MAPLELEAF_POLICY_ENGINE`` value for both registered arms.
ENGINE_SPEC = "adaptiveflow.live_binding:build_engine"


def build_engine(
    plan: RoutePlan,
    policy_id: str,
    forwarding: ForwardingInterface,
    *,
    dt_s: float,
) -> AdaptiveFlowExecutionEngine:
    """Build the execution engine of one registered AdaptiveFlow arm.

    Raises :class:`ValueError` for any policy ID other than
    ``"adaptiveflow-r1"`` or ``"adaptiveflow-r1-no-forecast"``, a plan that is
    not a :class:`~mapleleaf.emulation_contracts.RoutePlan`, or a non-positive
    ``dt_s``.  The engine's ``policy_id`` is ``policy_id``.
    """
    if not isinstance(policy_id, str) or policy_id not in ARMS:
        raise ValueError(
            f"adaptiveflow.live_binding builds only the registered arms {list(ARMS)}; "
            f"refusing {policy_id!r}"
        )
    if not isinstance(plan, RoutePlan):
        raise ValueError(f"plan must be a RoutePlan, got {type(plan).__name__}")
    engine = AdaptiveFlowExecutionEngine(
        topology_from_plan(plan), plan, policy_id, forwarding, dt_s=dt_s
    )
    _check_identity(engine, policy_id)
    return engine


def _check_identity(engine: Any, policy_id: str) -> None:
    if engine.policy_id != policy_id:  # pragma: no cover - engine invariant
        raise RuntimeError(f"engine policy_id {engine.policy_id!r} != {policy_id!r}")
