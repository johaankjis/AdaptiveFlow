"""AdaptiveFlow offline research model (M4A design milestone).

This package is a mathematical, offline model of the proposed predictive,
stability-aware routing method.  It is deliberately separate from the live
system:

* no live module (controller, Mininet adapter, runner) imports it;
* the model itself (predictor, network, policies, simulator, scenarios)
  imports only the pure topology, routing, workload and reactive-policy
  modules, and needs no OS-Ken, Mininet or matplotlib; only the
  recorded-trace loader reuses the artifact parsers;
* it never opens a socket, touches a switch, or writes into an experiment
  run directory;
* it is standard-library only and fully deterministic for a given seed.

Modules: :mod:`predictor` (demand forecasting), :mod:`network` (fluid link
model), :mod:`policies` (conventional, reactive and AdaptiveFlow decision
rules behind one interface), :mod:`simulator` (time-stepped simulation and
metrics), :mod:`scenarios` (synthetic demand traces) and :mod:`recorded`
(demand traces extracted from recorded experiment artifacts).

See ``docs/m4a-adaptiveflow-design.md`` for the specification.
"""

from .network import FluidNetwork, LinkLoad
from .policies import (
    AdaptiveFlowParams,
    AdaptiveFlowPolicy,
    ConventionalPolicy,
    Observation,
    ReactiveBaselinePolicy,
)
from .predictor import HoltPredictor, LastValuePredictor
from .simulator import SimulationResult, simulate, summarize

__all__ = [
    "AdaptiveFlowParams",
    "AdaptiveFlowPolicy",
    "ConventionalPolicy",
    "FluidNetwork",
    "HoltPredictor",
    "LastValuePredictor",
    "LinkLoad",
    "Observation",
    "ReactiveBaselinePolicy",
    "SimulationResult",
    "simulate",
    "summarize",
]
