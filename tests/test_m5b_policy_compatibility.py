"""M5B: registered AdaptiveFlow arms against the existing live interfaces.

Offline compatibility review of the two registered M5A arms
(``adaptiveflow-r1`` and ``adaptiveflow-r1-no-forecast``) against the
interface contracts the live system already has:

* ``adaptiveflow.policies.Observation`` (what the policy consumes);
* the route plan, candidate-rule document and topology reconstruction the
  controller uses (``mapleleaf.mininet_adapter`` / ``mapleleaf.controller``);
* the controller's counter-delta helper and the forwarding interface
  (``mapleleaf.reactive_execution.ForwardingInterface``);
* the runner's routing-policy selection.

Both diamond topologies of the frozen M4C protocol are covered:
``scenarios/diamond-v1.json`` and ``protocol/m4c/diamond-balanced-v1.json``.

Everything here is SYNTHETIC and OFFLINE.  Policies come from the actual
M5A entry points (``integration.build_policy`` / ``replay_observations``,
which use the registered ``study.ABLATIONS`` factories).  Telemetry is
generated in memory with the production fluid link model
(``FluidNetwork.propagate``); the "forwarding plane" is a recording mock
that only captures the route changes a controller would be asked to make.
Nothing here starts a controller, Mininet, or any host process, and no
result is evidence that AdaptiveFlow runs live.  The ``LiveWiringGapTest``
class pins the CURRENT state of the live path (what is missing), so a
future live integration is expected to update those tests deliberately.

The only files written are a controller plan document in a per-test
temporary directory.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import math
import tempfile
import types
import unittest
from pathlib import Path
from typing import Callable, Sequence

from adaptiveflow import integration, study
from adaptiveflow.network import FluidNetwork
from adaptiveflow.policies import AdaptiveFlowParams, AdaptiveFlowPolicy, Observation
from adaptiveflow.predictor import HoltPredictor, LastValuePredictor
from mapleleaf.controller import (
    MISSING_TELEMETRY_PREFIX,
    ControllerPlanError,
    build_link_deltas,
    load_controller_configuration,
    read_routing_config,
    topology_from_plan,
    validate_candidate_rules,
)
from mapleleaf.decision_log import DecisionLogError, validate_decision_record
from mapleleaf.emulation_contracts import (
    ENV_DECISION_LOG,
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.mininet_adapter import build_route_plan, write_controller_plan_document
from mapleleaf.reactive_execution import ForwardingInterface
from mapleleaf.runner import build_arg_parser, run_experiment
from mapleleaf.topology import load_topology

REPO = Path(__file__).resolve().parents[1]

#: The two diamonds of the frozen M4C protocol, loaded by the production loader.
TOPOLOGY_PATHS = {
    "diamond-v1": REPO / "scenarios" / "diamond-v1.json",
    "diamond-balanced-v1": REPO / "protocol" / "m4c" / "diamond-balanced-v1.json",
}
TOPOLOGIES = {name: load_topology(path) for name, path in TOPOLOGY_PATHS.items()}
ARMS = ("adaptiveflow-r1", "adaptiveflow-r1-no-forecast")
ARM_PREDICTORS = {"adaptiveflow-r1": HoltPredictor,
                  "adaptiveflow-r1-no-forecast": LastValuePredictor}

DEFAULT_ROUTE = ("h1", "s1", "s2", "s4", "h2")
ALTERNATE_ROUTE = ("h1", "s1", "s3", "s4", "h2")
ACCESS_LINKS = frozenset({"h1-s1", "h2-s4"})
CORE_LINKS = frozenset({"s1-s2", "s1-s3", "s2-s4", "s3-s4"})

#: Control interval of the mocked loop (the reactive controller's REACTIVE_POLL_S).
STEP_S = 0.5
STEPS = 160  # 80 s
MBIT = 1e6


def overload_then_recover(now_s: float) -> float:
    """Synthetic offered demand: 3 Mbit/s, 14 Mbit/s overload 10-40 s,
    9 Mbit/s (inside the hysteresis band) 40-45 s, then 3 Mbit/s."""
    if 10.0 <= now_s < 40.0:
        return 14 * MBIT
    if 40.0 <= now_s < 45.0:
        return 9 * MBIT
    return 3 * MBIT


#: Route changes the mocked closed loop produces (fluid telemetry, no noise,
#: no swap outage).  diamond-v1: leave the 10 Mbit/s default for the
#: 100 Mbit/s alternate one interval after the overload appears, return after
#: the 15 s return hold (the no-forecast arm's upper bound clears sooner).
#: diamond-balanced-v1: both paths are 10 Mbit/s, so no alternate offers the
#: required predicted gain and neither arm moves (as the M4C predictions).
EXPECTED_CHANGES = {
    ("diamond-v1", "adaptiveflow-r1"): [(10.5, ALTERNATE_ROUTE), (60.5, DEFAULT_ROUTE)],
    ("diamond-v1", "adaptiveflow-r1-no-forecast"): [(10.5, ALTERNATE_ROUTE),
                                                    (60.0, DEFAULT_ROUTE)],
    ("diamond-balanced-v1", "adaptiveflow-r1"): [],
    ("diamond-balanced-v1", "adaptiveflow-r1-no-forecast"): [],
}


# ---------------------------------------------------------------------------
# Mocks: capture decisions; claim nothing about live execution
# ---------------------------------------------------------------------------


class RecordingForwarding:
    """A ``ForwardingInterface`` that records calls and touches nothing.

    It stands in for the controller's datapath-backed forwarding object only
    to capture which route changes a controller would be asked to apply.
    It installs no rule and confirms no application.
    """

    def __init__(self, initial_route: Sequence[str]) -> None:
        self.installed: tuple[str, ...] = tuple(initial_route)
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def install_route(self, route: Sequence[str]) -> None:
        self.calls.append(("install", tuple(route)))
        self.installed = tuple(route)

    def remove_route(self, route: Sequence[str]) -> None:
        self.calls.append(("remove", tuple(route)))


def run_mocked_loop(
    policy_id: str,
    topology,
    demand: Callable[[float], float] = overload_then_recover,
    steps: int = STEPS,
) -> tuple[AdaptiveFlowPolicy, RecordingForwarding, list[Observation]]:
    """Drive a fresh registered policy in a mocked closed loop.

    Each interval the telemetry is what the production fluid model says the
    route currently held by the mock forwarding plane would carry; the
    policy's answer is applied to the mock in the existing engine's order
    (remove the previous route, then install the new one).  Returns the
    policy, the mock and the exact observations the policy saw.
    """
    policy = integration.build_policy(policy_id, topology)
    network = FluidNetwork(topology)
    forwarding = RecordingForwarding(policy.current_route)
    observations: list[Observation] = []
    for k in range(1, steps + 1):
        now_s = STEP_S * k
        offered = demand(now_s)
        loads, delivered = network.propagate(forwarding.installed, offered)
        observation = Observation(
            now_s=now_s,
            link_rates_bps={lid: load.measured_bps for lid, load in sorted(loads.items())},
            ingress_rate_bps=offered,
            egress_rate_bps=delivered,
        )
        observations.append(observation)
        previous = tuple(policy.current_route)
        chosen = tuple(policy.decide(observation))
        if chosen != previous:
            forwarding.remove_route(previous)
            forwarding.install_route(chosen)
    return policy, forwarding, observations


def change_list(decisions) -> list[tuple[float, tuple[str, ...]]]:
    return [(float(d["time_s"]), tuple(d["route"])) for d in decisions]


def each_case():
    for topology_id, topology in TOPOLOGIES.items():
        for policy_id in ARMS:
            yield topology_id, topology, policy_id


# ---------------------------------------------------------------------------
# Registered arms vs. the controller's plan contract
# ---------------------------------------------------------------------------


class RegisteredArmsContractTest(unittest.TestCase):
    def test_topologies_are_the_two_protocol_diamonds(self):
        self.assertEqual({t.topology_id for t in TOPOLOGIES.values()}, set(TOPOLOGY_PATHS))
        v1 = FluidNetwork(TOPOLOGIES["diamond-v1"]).capacity_bps
        balanced = FluidNetwork(TOPOLOGIES["diamond-balanced-v1"]).capacity_bps
        self.assertEqual((v1["s2-s4"], v1["s3-s4"]), (10e6, 100e6))
        self.assertEqual((balanced["s2-s4"], balanced["s3-s4"]), (10e6, 10e6))

    def test_build_policy_uses_registered_factories(self):
        self.assertEqual(tuple(integration.POLICY_IDS), ARMS)
        expected_params = AdaptiveFlowParams(fresh_loss_evidence=True)
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                self.assertIn(policy_id, study.ABLATIONS)
                policy = integration.build_policy(policy_id, topology)
                self.assertIsInstance(policy, AdaptiveFlowPolicy)
                self.assertIs(type(policy.predictor), ARM_PREDICTORS[policy_id])
                self.assertEqual(policy.params, expected_params)
                registry = study.ABLATIONS[policy_id](FluidNetwork(topology), topology)
                self.assertEqual(dataclasses.asdict(policy.params),
                                 dataclasses.asdict(registry.params))
                self.assertEqual(policy.current_route, DEFAULT_ROUTE)
                self.assertEqual(policy.decisions, [])
                self.assertIsNot(policy, integration.build_policy(policy_id, topology))

    def test_policy_network_matches_controller_topology_reconstruction(self):
        """The controller rebuilds its topology from the route plan; the
        policy's view of links, routes and endpoints must be identical."""
        for topology_id, topology in TOPOLOGIES.items():
            with self.subTest(topology=topology_id):
                original = FluidNetwork(topology)
                rebuilt_topology = topology_from_plan(build_route_plan(topology))
                rebuilt = FluidNetwork(rebuilt_topology)
                self.assertEqual(rebuilt_topology.topology_id, topology_id)
                self.assertEqual(rebuilt.capacity_bps, original.capacity_bps)
                self.assertEqual(rebuilt.routes, original.routes)
                self.assertEqual(rebuilt.default_route, original.default_route)
                self.assertEqual(rebuilt.core_links, original.core_links)
                self.assertEqual((rebuilt.ingress_link, rebuilt.egress_link),
                                 ("h1-s1", "h2-s4"))
                self.assertEqual((original.ingress_link, original.egress_link),
                                 ("h1-s1", "h2-s4"))

    def test_every_policy_route_has_precompiled_controller_rules(self):
        """Any route the arms can choose must be in the candidate-rule
        document the controller preflight validates."""
        for topology_id, topology in TOPOLOGIES.items():
            with self.subTest(topology=topology_id), tempfile.TemporaryDirectory() as tmp:
                plan = build_route_plan(topology)
                path = Path(tmp) / "controller_route_plan.json"
                write_controller_plan_document(path, plan, ROUTING_POLICY_REACTIVE)
                loaded_plan, candidate_rules = load_controller_configuration(path)
                self.assertEqual(loaded_plan.topology_id, topology_id)
                validate_candidate_rules(topology_from_plan(loaded_plan), candidate_rules)
                network = FluidNetwork(topology)
                self.assertEqual(set(network.routes), set(candidate_rules))
                for route in network.routes:
                    self.assertTrue(candidate_rules[route], route)

    def test_observation_link_ids_are_plan_link_ids(self):
        """Observation keys use the same canonical ids as the plan's port
        bindings; access links are host-facing bindings."""
        for topology_id, topology in TOPOLOGIES.items():
            with self.subTest(topology=topology_id):
                plan = build_route_plan(topology)
                network = FluidNetwork(topology)
                plan_links = {b.link_id for b in plan.port_bindings}
                self.assertEqual(plan_links, set(network.capacity_bps))
                host_facing = {b.link_id for b in plan.port_bindings if b.peer_kind == "host"}
                self.assertEqual(host_facing, ACCESS_LINKS)
                self.assertEqual(network.core_links, CORE_LINKS)
                for binding in plan.port_bindings:
                    self.assertEqual(float(binding.capacity_bps),
                                     network.capacity_bps[binding.link_id])


# ---------------------------------------------------------------------------
# Offline / mocked parity
# ---------------------------------------------------------------------------


class MockedLoopParityTest(unittest.TestCase):
    def test_expected_route_changes_on_both_diamonds(self):
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                policy, forwarding, _ = run_mocked_loop(policy_id, topology)
                self.assertEqual(change_list(policy.decisions),
                                 EXPECTED_CHANGES[(topology_id, policy_id)])
                self.assertEqual(forwarding.installed, DEFAULT_ROUTE)

    def test_forwarding_calls_mirror_decisions_in_engine_order(self):
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                policy, forwarding, _ = run_mocked_loop(policy_id, topology)
                expected_calls = []
                for decision in policy.decisions:
                    expected_calls.append(("remove", tuple(decision["previous_route"])))
                    expected_calls.append(("install", tuple(decision["route"])))
                self.assertEqual(forwarding.calls, expected_calls)
                routes = set(FluidNetwork(topology).routes)
                for _, route in forwarding.calls:
                    self.assertIn(route, routes)
                self.assertIsInstance(forwarding, ForwardingInterface)

    def test_replay_matches_direct_policy_on_same_telemetry(self):
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                policy, _, observations = run_mocked_loop(policy_id, topology)
                result = integration.replay_observations(policy_id, topology, observations)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["topology_id"], topology_id)
                self.assertEqual(result["observation_count"], STEPS)
                self.assertEqual(result["initial_route"], list(DEFAULT_ROUTE))
                self.assertEqual(result["final_route"], list(policy.current_route))
                self.assertEqual(result["route_changes"], len(policy.decisions))
                self.assertEqual(change_list(result["decisions"]),
                                 change_list(policy.decisions))
                self.assertEqual(
                    [tuple(d["previous_route"]) for d in result["decisions"]],
                    [tuple(d["previous_route"]) for d in policy.decisions])
                json.dumps(result, allow_nan=False)

    def test_plan_reconstructed_topology_gives_identical_decisions(self):
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                _, _, observations = run_mocked_loop(policy_id, topology)
                rebuilt = topology_from_plan(build_route_plan(topology))
                from_file = integration.replay_observations(policy_id, topology, observations)
                from_plan = integration.replay_observations(policy_id, rebuilt, observations)
                self.assertEqual(from_plan, from_file)

    def test_replay_is_deterministic_and_leaves_input_untouched(self):
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                _, _, observations = run_mocked_loop(policy_id, topology)
                before = copy.deepcopy(observations)
                first = integration.replay_observations(policy_id, topology, observations)
                second = integration.replay_observations(policy_id, topology,
                                                         (o for o in observations))
                self.assertEqual(first, second)
                self.assertEqual(observations, before)

    def test_equivalent_numeric_and_mapping_types_give_same_decisions(self):
        """Integer counters-derived rates and read-only mappings are accepted
        and normalized; they must not change any decision."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                _, _, observations = run_mocked_loop(policy_id, topology)
                as_ints = [
                    Observation(
                        now_s=o.now_s,
                        link_rates_bps=types.MappingProxyType(
                            {lid: int(rate) for lid, rate in o.link_rates_bps.items()}),
                        ingress_rate_bps=int(o.ingress_rate_bps),
                        egress_rate_bps=int(o.egress_rate_bps),
                    )
                    for o in observations
                ]
                self.assertEqual(
                    integration.replay_observations(policy_id, topology, as_ints),
                    integration.replay_observations(policy_id, topology, observations))

    def test_arms_differ_only_where_the_predictor_differs(self):
        """Same telemetry, same parameters: the arms agree on the leave and
        differ only in the forecast-dependent return time on diamond-v1."""
        topology = TOPOLOGIES["diamond-v1"]
        _, _, observations = run_mocked_loop("adaptiveflow-r1", topology)
        r1 = integration.replay_observations("adaptiveflow-r1", topology, observations)
        nf = integration.replay_observations("adaptiveflow-r1-no-forecast", topology,
                                             observations)
        self.assertEqual(r1["decisions"][0], nf["decisions"][0])
        self.assertNotEqual(r1["decisions"][1]["time_s"], nf["decisions"][1]["time_s"])


# ---------------------------------------------------------------------------
# Malformed telemetry regressions
# ---------------------------------------------------------------------------


def _replace_rate(observation: Observation, link: str, value) -> Observation:
    rates = dict(observation.link_rates_bps)
    rates[link] = value
    return dataclasses.replace(observation, link_rates_bps=rates)


def _drop_rate(observation: Observation, link: str) -> Observation:
    rates = dict(observation.link_rates_bps)
    del rates[link]
    return dataclasses.replace(observation, link_rates_bps=rates)


#: label -> mutation of one otherwise valid observation.
MALFORMED_OBSERVATIONS: dict[str, Callable[[Observation], object]] = {
    "nan core rate": lambda o: _replace_rate(o, "s2-s4", float("nan")),
    "inf core rate": lambda o: _replace_rate(o, "s1-s3", float("inf")),
    "negative core rate (counter reset)": lambda o: _replace_rate(o, "s2-s4", -8000.0),
    "bool rate": lambda o: _replace_rate(o, "s3-s4", True),
    "string rate": lambda o: _replace_rate(o, "s1-s2", "1000"),
    "None rate": lambda o: _replace_rate(o, "s1-s2", None),
    "overflowing int rate": lambda o: _replace_rate(o, "s1-s2", 10 ** 400),
    "missing ingress access link": lambda o: _drop_rate(o, "h1-s1"),
    "missing egress access link": lambda o: _drop_rate(o, "h2-s4"),
    "missing core link": lambda o: _drop_rate(o, "s3-s4"),
    "unknown link id": lambda o: _replace_rate(o, "s1-s4", 0.0),
    "interface name instead of link id": lambda o: _replace_rate(
        _drop_rate(o, "s1-s2"), "s1-eth2", 0.0),
    "non-string link id": lambda o: _replace_rate(o, 7, 0.0),
    "rates not a mapping": lambda o: dataclasses.replace(
        o, link_rates_bps=list(o.link_rates_bps.items())),
    "nan ingress": lambda o: dataclasses.replace(o, ingress_rate_bps=float("nan")),
    "negative ingress": lambda o: dataclasses.replace(o, ingress_rate_bps=-1.0),
    "string ingress": lambda o: dataclasses.replace(o, ingress_rate_bps="9e6"),
    "egress not measured (None)": lambda o: dataclasses.replace(o, egress_rate_bps=None),
    "inf egress": lambda o: dataclasses.replace(o, egress_rate_bps=float("inf")),
    "negative egress": lambda o: dataclasses.replace(o, egress_rate_bps=-1.0),
    "nan timestamp": lambda o: dataclasses.replace(o, now_s=float("nan")),
    "string timestamp": lambda o: dataclasses.replace(o, now_s="1.0"),
    "plain dict instead of Observation": lambda o: dataclasses.asdict(o),
    "None instead of Observation": lambda o: None,
}


class MalformedTelemetryTest(unittest.TestCase):
    def setUp(self):
        self.traces = {
            (topology_id, policy_id): run_mocked_loop(policy_id, topology)[2]
            for topology_id, topology, policy_id in each_case()
        }

    def _assert_rejected(self, policy_id, topology, observations, index):
        with self.assertRaises(ValueError) as caught:
            integration.replay_observations(policy_id, topology, observations)
        self.assertIn(f"observation {index}", str(caught.exception))

    def test_malformed_values_are_rejected_at_any_position(self):
        for topology_id, topology, policy_id in each_case():
            trace = self.traces[(topology_id, policy_id)]
            # First interval, the interval of the first expected change (or
            # the overload onset), and the very last one: rejecting late must
            # not leak decisions made on the valid prefix.
            positions = (0, 20, len(trace) - 1)
            for label, mutate in MALFORMED_OBSERVATIONS.items():
                for index in positions:
                    with self.subTest(topology=topology_id, arm=policy_id, case=label,
                                      index=index):
                        bad = list(trace)
                        bad[index] = mutate(trace[index])
                        self._assert_rejected(policy_id, topology, bad, index)

    def test_bad_time_ordering_is_rejected(self):
        for topology_id, topology, policy_id in each_case():
            trace = self.traces[(topology_id, policy_id)]
            cases = {
                "zero first timestamp": (0, dataclasses.replace(trace[0], now_s=0.0)),
                "negative first timestamp": (0, dataclasses.replace(trace[0], now_s=-0.5)),
                "duplicate timestamp": (30, dataclasses.replace(trace[30],
                                                                now_s=trace[29].now_s)),
                "time goes backwards": (30, dataclasses.replace(trace[30],
                                                                now_s=trace[28].now_s)),
            }
            for label, (index, replacement) in cases.items():
                with self.subTest(topology=topology_id, arm=policy_id, case=label):
                    bad = list(trace)
                    bad[index] = replacement
                    self._assert_rejected(policy_id, topology, bad, index)
            with self.subTest(topology=topology_id, arm=policy_id, case="reordered pair"):
                bad = list(trace)
                bad[40], bad[41] = bad[41], bad[40]
                self._assert_rejected(policy_id, topology, bad, 41)

    def test_bad_containers_are_rejected(self):
        for topology_id, topology, policy_id in each_case():
            for label, value in {"empty list": [], "empty generator": iter(()),
                                 "None": None, "int": 5}.items():
                with self.subTest(topology=topology_id, arm=policy_id, case=label):
                    with self.assertRaises(ValueError):
                        integration.replay_observations(policy_id, topology, value)

    def test_wrong_topology_telemetry_is_rejected(self):
        """Telemetry keyed for a different topology (e.g. M4B parallel paths)
        must not be silently projected onto a diamond."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                foreign = Observation(
                    now_s=0.5,
                    link_rates_bps={"h1-sa": 1e6, "h2-sz": 1e6, "m1-sa": 1e6,
                                    "m1-sz": 1e6, "m2-sa": 0.0, "m2-sz": 0.0},
                    ingress_rate_bps=1e6, egress_rate_bps=1e6)
                self._assert_rejected(policy_id, topology, [foreign], 0)

    def test_raw_policy_object_does_not_validate_telemetry(self):
        """Unsupported assumption: the registered policy object itself accepts
        NaN rates and unmeasured egress without error, so any live wiring must
        pass telemetry through the M5A validation, not call ``decide`` raw."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                links = sorted(FluidNetwork(topology).capacity_bps)
                nan_obs = Observation(0.5, {lid: float("nan") for lid in links},
                                      float("nan"), float("nan"))
                no_egress = Observation(1.0, {lid: 0.0 for lid in links}, 1e6, None)
                raw = integration.build_policy(policy_id, topology)
                self.assertEqual(raw.decide(nan_obs), DEFAULT_ROUTE)
                self.assertEqual(raw.decide(no_egress), DEFAULT_ROUTE)
                for observations, index in (([nan_obs], 0), ([no_egress], 0)):
                    self._assert_rejected(policy_id, topology, observations, index)


# ---------------------------------------------------------------------------
# Live wiring gaps (current state, pinned offline)
# ---------------------------------------------------------------------------


def _counter_snapshot(plan, tx_bytes: Callable[[object], int]) -> dict[str, int]:
    return {b.interface_name: tx_bytes(b) for b in plan.port_bindings}


class LiveWiringGapTest(unittest.TestCase):
    """What the existing live path does NOT yet provide for AdaptiveFlow.

    These are offline facts about the unchanged production code at the M5A
    commit; they are expected to change only through a reviewed live
    integration, which should update these tests deliberately.
    """

    def test_controller_core_deltas_cannot_form_an_observation(self):
        """The controller's delta helper drops host-facing links, so the
        ingress (offered) and egress (delivered) rates AdaptiveFlow needs are
        not available from it; replay rejects such telemetry."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                plan = build_route_plan(topology)
                previous = _counter_snapshot(plan, lambda b: 0)
                current = _counter_snapshot(plan, lambda b: 625_000)  # 10 Mbit/s over 0.5 s
                deltas = build_link_deltas(plan.port_bindings, previous, current)
                self.assertEqual(set(deltas), CORE_LINKS)
                rates = {lid: delta * 8 / STEP_S for lid, delta in deltas.items()}
                partial = Observation(STEP_S, rates, ingress_rate_bps=10 * MBIT,
                                      egress_rate_bps=10 * MBIT)
                with self.assertRaisesRegex(ValueError, "missing rates for links"):
                    integration.replay_observations(policy_id, topology, [partial])

    def test_counter_reset_is_masked_by_controller_deltas(self):
        """``build_link_deltas`` takes the max of a link's endpoint deltas,
        starting from 0.  A reset on one interface is hidden by the peer
        interface; a reset on both becomes a 0 delta, i.e. an IDLE link.
        That is a valid-looking rate, so the M5A validator cannot catch it:
        reset handling must happen before rates reach the policy."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                plan = build_route_plan(topology)
                previous = _counter_snapshot(plan, lambda b: 5_000_000)

                def after(reset: set[str]) -> dict[str, int]:
                    return _counter_snapshot(
                        plan, lambda b: 1_000 if b.interface_name in reset else 5_625_000)

                one_side = build_link_deltas(plan.port_bindings, previous, after({"s2-eth2"}))
                self.assertEqual(one_side["s2-s4"], 625_000)
                both = build_link_deltas(plan.port_bindings, previous,
                                         after({"s2-eth2", "s4-eth2"}))
                self.assertEqual(both["s2-s4"], 0)
                rates = {lid: delta * 8 / STEP_S for lid, delta in both.items()}
                rates.update({lid: 10 * MBIT for lid in ACCESS_LINKS})
                observation = Observation(STEP_S, rates, 10 * MBIT, 10 * MBIT)
                result = integration.replay_observations(policy_id, topology, [observation])
                self.assertEqual(result["observation_count"], 1)
                # Explicit negative rates (an unclamped reset) are rejected.
                rates["s2-s4"] = -8.0
                with self.assertRaisesRegex(ValueError, "must be non-negative"):
                    integration.replay_observations(
                        policy_id, topology,
                        [Observation(STEP_S, rates, 10 * MBIT, 10 * MBIT)])

    def test_missing_interface_counter_is_an_error_not_idle(self):
        for topology_id, topology in TOPOLOGIES.items():
            with self.subTest(topology=topology_id):
                plan = build_route_plan(topology)
                current = _counter_snapshot(plan, lambda b: 1)
                del current["s3-eth2"]
                with self.assertRaises(ControllerPlanError) as caught:
                    build_link_deltas(plan.port_bindings, {}, current)
                self.assertTrue(str(caught.exception).startswith(MISSING_TELEMETRY_PREFIX))

    def test_runner_cannot_select_an_adaptiveflow_arm(self):
        parser = build_arg_parser()
        policy_action = next(a for a in parser._actions if a.dest == "policy")
        self.assertEqual(tuple(policy_action.choices), ("conventional", "reactive"))
        for policy_id in ARMS:
            with self.subTest(arm=policy_id), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(ValueError, "unknown routing policy"):
                    run_experiment(
                        topology_path=str(TOPOLOGY_PATHS["diamond-v1"]), seed=1,
                        experiment_id="m5b-offline-check", run_id="none", trial_index=1,
                        output_dir=str(Path(tmp) / "never-created"), backend=None,
                        routing_policy=policy_id)
                self.assertFalse((Path(tmp) / "never-created").exists())

    def test_controller_routing_config_has_no_adaptiveflow_mode(self):
        """Unsupported assumption: the controller accepts an unknown routing
        policy name without error and without a decision log.  Its start-up
        only branches on the reactive id, so an AdaptiveFlow id would run
        static shortest-path forwarding.  Live wiring must add an explicit
        mode (and refusal of unknown ids) before any AdaptiveFlow trial."""
        self.assertNotIn(ROUTING_POLICY_CONVENTIONAL, ARMS)
        self.assertNotIn(ROUTING_POLICY_REACTIVE, ARMS)
        for policy_id in ARMS:
            with self.subTest(arm=policy_id):
                self.assertEqual(read_routing_config({ENV_ROUTING_POLICY: policy_id}),
                                 (policy_id, None))
        with self.assertRaises(ControllerPlanError):
            read_routing_config({ENV_ROUTING_POLICY: ROUTING_POLICY_REACTIVE})
        self.assertEqual(
            read_routing_config({ENV_ROUTING_POLICY: ROUTING_POLICY_REACTIVE,
                                 ENV_DECISION_LOG: "/nonexistent/decision_log.jsonl"}),
            (ROUTING_POLICY_REACTIVE, "/nonexistent/decision_log.jsonl"))

    def test_adaptiveflow_decisions_are_not_decision_log_records(self):
        """AdaptiveFlow route changes have no ``mapleleaf.decision-log-v1``
        mapping yet (no trigger link, thresholds, latency or schema), so the
        runner's execution verification cannot consume them."""
        for topology_id, topology, policy_id in each_case():
            if not EXPECTED_CHANGES[(topology_id, policy_id)]:
                continue
            with self.subTest(topology=topology_id, arm=policy_id):
                policy, _, _ = run_mocked_loop(policy_id, topology)
                decision = dict(policy.decisions[0])
                decision["route"] = list(decision["route"])
                decision["previous_route"] = list(decision["previous_route"])
                with self.assertRaises(DecisionLogError):
                    validate_decision_record(decision)

    def test_build_policy_name_does_not_carry_the_arm(self):
        """Both arms report the generic name ``adaptiveflow``; a live log
        must record ``policy_id`` separately, as the M5A results do."""
        for topology_id, topology, policy_id in each_case():
            with self.subTest(topology=topology_id, arm=policy_id):
                self.assertEqual(integration.build_policy(policy_id, topology).name,
                                 "adaptiveflow")


if __name__ == "__main__":
    unittest.main()
