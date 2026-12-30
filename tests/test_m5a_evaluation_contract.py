"""Contract tests for the M5A evaluation adapter ``adaptiveflow.integration``.

These tests are written from the manager's shared public contract alone:

* ``build_policy(policy_id, topology)``
* ``replay_observations(policy_id, topology, observations)``
* ``evaluate_artifact(policy_id, topology, run_dir)``

with exactly two registered policy IDs, ``"adaptiveflow-r1"`` and
``"adaptiveflow-r1-no-forecast"``.  The adapter module is imported
unconditionally: this is a contract suite that must run (and pass) once the
manager combines the adapter commit with this one.  In a checkout where
``adaptiveflow.integration`` does not exist the import fails by design - the
adapter is never skipped, stubbed or approximated here, and integration
verification stays pending until the commits are combined.

Every input in this file is SYNTHETIC.  Observation telemetry is constructed
in memory, and run directories come from ``tests/comparative_fixtures.py``
(``execution_mode`` labelled ``"offline-dry-run"`` or ``"live-mininet"``
synthetic data).  Nothing here is a measured result, and every adapter
output must say so itself: ``execution_mode: "offline-replay"`` with
``evidence_kind: "simulated"``.  All fixtures are built under per-test
temporary directories; no historical artifact is read or written.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from adaptiveflow import integration, study
from adaptiveflow.network import FluidNetwork
from adaptiveflow.policies import AdaptiveFlowParams, AdaptiveFlowPolicy, Observation
from adaptiveflow.predictor import HoltPredictor, LastValuePredictor
from adaptiveflow.scenarios import diamond_topology

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:  # allow running this file directly
    sys.path.insert(0, str(TESTS_DIR))

import comparative_fixtures as fixtures  # noqa: E402

#: The only two policy IDs the evaluation contract registers.
POLICY_ID_R1 = "adaptiveflow-r1"
POLICY_ID_NO_FORECAST = "adaptiveflow-r1-no-forecast"
CONTRACT_POLICY_IDS = (POLICY_ID_R1, POLICY_ID_NO_FORECAST)

#: Names registered in ``study.ABLATIONS``/``study.POLICIES`` that are NOT
#: evaluation-contract IDs (frozen M4B variants and ablations are aliases a
#: caller must not be able to sneak in), plus misspellings, other types.
REJECTED_POLICY_IDS = (
    "adaptiveflow",
    "adaptiveflow-no-forecast",
    "no-stability",
    "no-loss-evidence",
    "conventional",
    "reactive",
    "oracle-static",
    "adaptiveflow-r0",
    "adaptiveflow-r2",
    "adaptiveflow-r1-no-forecast-x",
    "ADAPTIVEFLOW-R1",
    "AdaptiveFlow-R1",
    " adaptiveflow-r1",
    "adaptiveflow-r1 ",
    "adaptiveflow-r1\n",
    "",
    None,
    True,
    0,
    3,
    1.5,
    b"adaptiveflow-r1",
)

TOPOLOGY = diamond_topology()
NETWORK = FluidNetwork(TOPOLOGY)
DEFAULT_ROUTE = tuple(NETWORK.default_route)
ALTERNATE_ROUTE = next(route for route in NETWORK.routes if route != DEFAULT_ROUTE)
LINK_IDS = tuple(sorted(NETWORK.capacity_bps))
#: Spacing of the synthetic observation telemetry (the control interval).
STEPS_S = 0.5

#: Every decision the frozen r1 policies make on this file's overload
#: telemetry (verified against the registered ``study.ABLATIONS`` factories):
#: 9 Mbps on the default route predicts 0.9 utilization on the 10 Mbps
#: bottleneck, so the policy leaves for the alternate route one control
#: interval after the overload first appears.
OVERLOAD_SWITCH_S = STEPS_S * 2
OVERLOAD_INGRESS_BPS = 9_000_000.0
#: The diamond workload phases (``mapleleaf.workload``): 10-30 s and 40-60 s.
PHASE_IDS = ("uncongested", "congested")
#: The earliest recorded route change in any reactive fixture (44-55 s); the
#: re-simulation of the fixture demand always reacts to the 10-30 s surge
#: long before this, which is what separates simulated decisions from copies
#: of the recorded log.
EARLIEST_RECORDED_CHANGE_S = 44.0


# ---------------------------------------------------------------------------
# Synthetic observation telemetry (in memory; nothing measured)
# ---------------------------------------------------------------------------


def make_observation(
    now_s: float,
    *,
    ingress_bps: float,
    egress_bps: float,
    active_route: tuple[str, ...] = DEFAULT_ROUTE,
) -> Observation:
    """One Observation with a complete link-rate mapping for the diamond.

    By default the managed traffic appears on ``active_route``'s links and
    every other link is idle, so the telemetry is self-consistent.
    """
    on_route = set(NETWORK.route_links(active_route))
    rates = {lid: (float(ingress_bps) if lid in on_route else 0.0) for lid in LINK_IDS}
    return Observation(
        now_s=now_s,
        link_rates_bps=rates,
        ingress_rate_bps=ingress_bps,
        egress_rate_bps=egress_bps,
    )


def quiet_observations(count: int = 6) -> list[Observation]:
    """1 Mbps end to end on the default route: never near any threshold."""
    return [
        make_observation((k + 1) * STEPS_S, ingress_bps=1_000_000.0, egress_bps=1_000_000.0)
        for k in range(count)
    ]


def overload_observations(count: int = 6) -> list[Observation]:
    """9 Mbps on the default route with full delivery: sustained predicted
    overload of the 10 Mbps bottleneck, clear gain on the alternate."""
    return [
        make_observation(
            (k + 1) * STEPS_S, ingress_bps=OVERLOAD_INGRESS_BPS, egress_bps=OVERLOAD_INGRESS_BPS
        )
        for k in range(count)
    ]


def lossy_observations(count: int = 6) -> list[Observation]:
    """9 Mbps offered but only 4 Mbps delivered, so the r1 loss-evidence rule
    drives a second, later move (unlike ``overload_observations``)."""
    return [
        make_observation((k + 1) * STEPS_S, ingress_bps=9_000_000.0, egress_bps=4_000_000.0)
        for k in range(count)
    ]


# ---------------------------------------------------------------------------
# Fixture helpers (synthetic run directories, per-test temporary roots)
# ---------------------------------------------------------------------------


def _fixture_run(testcase: unittest.TestCase, *, policy_id: str, run_id: str, **kwargs) -> Path:
    return fixtures.build_run_dir(Path(testcase.tmp), policy_id=policy_id, run_id=run_id, **kwargs)


def _conventional_run(testcase: unittest.TestCase, run_id: str = "m5a-conv", **kwargs) -> Path:
    return _fixture_run(
        testcase, policy_id=fixtures.POLICY_CONVENTIONAL, run_id=run_id, **kwargs
    )


def _reactive_run(testcase: unittest.TestCase, run_id: str = "m5a-react", **kwargs) -> Path:
    kwargs.setdefault("route_change_times", (45.0, 50.0, 55.0))
    return _fixture_run(testcase, policy_id=fixtures.POLICY_REACTIVE, run_id=run_id, **kwargs)


def truncate_link_counters(run_dir, keep_through_s: float) -> Path:
    """Keep only counter samples at or before ``keep_through_s``.

    A prefix of the cumulative counters is still a valid counter series, so
    the run directory stays loadable; later workload phases lose ingress
    coverage.  (Test setup: the adapter under test must not write anything.)
    """
    path = Path(run_dir) / "raw" / "link_counters.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if json.loads(line)["elapsed_s"] <= keep_through_s]
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return Path(run_dir)


def edit_summary(run_dir, **updates) -> Path:
    """Rewrite selected top-level ``summary.json`` fields (test setup only)."""
    path = Path(run_dir) / "summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary.update(updates)
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return Path(run_dir)


def snapshot_tree(root) -> dict[str, str]:
    """``{relative posix path: file digest or "<dir>"}`` of a run directory."""
    root = Path(root)
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            snapshot[relative] = "<dir>"
    return snapshot


# ---------------------------------------------------------------------------
# JSON-native output and key-scanning helpers
# ---------------------------------------------------------------------------


def assert_json_native(testcase: unittest.TestCase, payload, *, label: str = "result") -> None:
    """The payload must be JSON-native and round-trip with no NaN/Infinity."""
    try:
        encoded = json.dumps(payload, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as error:
        testcase.fail(f"{label} is not JSON-native: {error!r}")
    testcase.assertEqual(json.loads(encoded), payload, f"{label} must round-trip through JSON")


def _walk(node):
    """Yield ``(key, value)`` for every mapping entry in a JSON-native tree."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from _walk(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk(value)


def matching_keys(payload, pattern: str) -> list[str]:
    """Sorted mapping keys anywhere in ``payload`` matching ``pattern``."""
    regex = re.compile(pattern)
    return sorted({key for key, _value in _walk(payload) if regex.search(key)})


def contains_string(payload, needle: str) -> bool:
    """Whether ``needle`` occurs in any string value of a JSON-native tree."""
    if isinstance(payload, str):
        return needle in payload
    if isinstance(payload, dict):
        return any(contains_string(value, needle) for value in payload.values())
    if isinstance(payload, (list, tuple)):
        return any(contains_string(value, needle) for value in payload)
    return False


class M5AContractTestCase(unittest.TestCase):
    """Shared per-test temporary directory for synthetic fixtures."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="m5a-evaluation-contract-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


# ---------------------------------------------------------------------------
# build_policy
# ---------------------------------------------------------------------------


class BuildPolicyContractTest(M5AContractTestCase):
    def test_registered_ids_build_fresh_r1_policies(self):
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                policy = integration.build_policy(policy_id, TOPOLOGY)
                self.assertIsInstance(policy, AdaptiveFlowPolicy)
                # fresh state per call: untouched, on the topology's default route
                self.assertEqual(policy.decisions, [])
                self.assertEqual(tuple(policy.current_route), DEFAULT_ROUTE)
                second = integration.build_policy(policy_id, TOPOLOGY)
                self.assertIsNot(policy, second)
                self.assertIsNot(policy.predictor, second.predictor)
                # the r1 revision parameters: M4A defaults + fresh loss evidence
                self.assertIs(policy.params.fresh_loss_evidence, True)
                self.assertEqual(
                    policy.params,
                    dataclasses.replace(AdaptiveFlowParams(), fresh_loss_evidence=True),
                )

    def test_registered_ids_split_forecasting(self):
        holts = integration.build_policy(POLICY_ID_R1, TOPOLOGY)
        last_value = integration.build_policy(POLICY_ID_NO_FORECAST, TOPOLOGY)
        self.assertIsInstance(holts.predictor, HoltPredictor)
        self.assertNotIsInstance(holts.predictor, LastValuePredictor)
        self.assertIsInstance(last_value.predictor, LastValuePredictor)
        self.assertNotIsInstance(last_value.predictor, HoltPredictor)

    def test_built_policy_behaves_like_the_registered_ablation(self):
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                built = integration.build_policy(policy_id, TOPOLOGY)
                reference = study.ABLATIONS[policy_id](FluidNetwork(TOPOLOGY), TOPOLOGY)
                for observation in overload_observations():
                    self.assertEqual(built.decide(observation), reference.decide(observation))
                self.assertEqual(built.decisions, reference.decisions)

    def test_rejects_alias_and_unknown_policy_ids(self):
        for policy_id in REJECTED_POLICY_IDS:
            with self.subTest(policy_id=repr(policy_id)):
                with self.assertRaises(ValueError):
                    integration.build_policy(policy_id, TOPOLOGY)


# ---------------------------------------------------------------------------
# replay_observations: policy IDs and happy-path contract
# ---------------------------------------------------------------------------


class ReplayObservationsContractTest(M5AContractTestCase):
    def test_rejects_alias_and_unknown_policy_ids(self):
        for policy_id in REJECTED_POLICY_IDS:
            with self.subTest(policy_id=repr(policy_id)):
                with self.assertRaises(ValueError):
                    integration.replay_observations(
                        policy_id, TOPOLOGY, overload_observations()
                    )

    def test_result_labels_the_replay_conservatively(self):
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                result = integration.replay_observations(
                    policy_id, TOPOLOGY, quiet_observations()
                )
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["replay_kind"], "observations")
                # explicit top-level ID even though the policy's own name is generic
                self.assertIsInstance(result["initial_route"], list)
                self.assertIsInstance(result["final_route"], list)
                self.assertEqual(result["initial_route"], list(DEFAULT_ROUTE))
                self.assertEqual(result["final_route"], list(DEFAULT_ROUTE))
                self.assertIsInstance(result["route_changes"], int)
                self.assertNotIsInstance(result["route_changes"], bool)
                self.assertEqual(result["route_changes"], 0)
                self.assertEqual(result["decisions"], [])
                assert_json_native(self, result)

    def test_replays_route_changes_from_observed_telemetry(self):
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                observations = overload_observations()
                result = integration.replay_observations(policy_id, TOPOLOGY, observations)
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["initial_route"], list(DEFAULT_ROUTE))
                self.assertEqual(result["final_route"], list(ALTERNATE_ROUTE))
                self.assertIsInstance(result["decisions"], list)
                decisions = result["decisions"]
                self.assertEqual(result["route_changes"], len(decisions))
                self.assertEqual(len(decisions), 1)
                decision = decisions[0]
                for key in ("time_s", "route", "previous_route"):
                    self.assertIn(key, decision)
                self.assertIsInstance(decision["route"], list)
                self.assertIsInstance(decision["previous_route"], list)
                self.assertEqual(decision["time_s"], OVERLOAD_SWITCH_S)
                self.assertEqual(decision["route"], list(ALTERNATE_ROUTE))
                self.assertEqual(decision["previous_route"], list(DEFAULT_ROUTE))
                # decision times come from the observed timestamps only
                self.assertIn(decision["time_s"], [o.now_s for o in observations])
                assert_json_native(self, result)

    def test_observed_delivery_evidence_reaches_the_policy(self):
        # 9 Mbps offered, 4 Mbps delivered: the loss penalty on the active
        # route makes the r1 policy move twice (the plain overload scenario
        # moves once), so this pins the egress telemetry into the replay.
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                result = integration.replay_observations(
                    policy_id, TOPOLOGY, lossy_observations()
                )
                moves = [
                    (d["time_s"], d["route"], d["previous_route"]) for d in result["decisions"]
                ]
                self.assertEqual(
                    moves,
                    [
                        (OVERLOAD_SWITCH_S, list(ALTERNATE_ROUTE), list(DEFAULT_ROUTE)),
                        (3.0, list(DEFAULT_ROUTE), list(ALTERNATE_ROUTE)),
                    ],
                )
                self.assertEqual(result["route_changes"], 2)
                assert_json_native(self, result)

    def test_accepts_generator_input_and_replays_statelessly(self):
        def as_generator():
            return (
                make_observation(
                    (k + 1) * STEPS_S,
                    ingress_bps=OVERLOAD_INGRESS_BPS,
                    egress_bps=OVERLOAD_INGRESS_BPS,
                )
                for k in range(6)
            )

        observations = overload_observations()
        first = integration.replay_observations(POLICY_ID_R1, TOPOLOGY, observations)
        # the very same list again: no policy state may survive an invocation
        second = integration.replay_observations(POLICY_ID_R1, TOPOLOGY, observations)
        self.assertEqual(first, second)
        # generators must be accepted and give the same replay
        third = integration.replay_observations(POLICY_ID_R1, TOPOLOGY, as_generator())
        self.assertEqual(first, third)
        assert_json_native(self, first)


# ---------------------------------------------------------------------------
# replay_observations: input validation (all rejects are ValueError)
# ---------------------------------------------------------------------------


class ReplayValidationContractTest(M5AContractTestCase):
    def _rejects(self, observations) -> None:
        with self.assertRaises(ValueError):
            integration.replay_observations(POLICY_ID_R1, TOPOLOGY, observations)

    def test_rejects_empty_input(self):
        with self.subTest(observations="empty-list"):
            self._rejects([])
        with self.subTest(observations="empty-generator"):
            self._rejects(item for item in ())

    def test_rejects_invalid_timestamps(self):
        base = overload_observations()
        # a numerically valid, strictly increasing continuation
        later = [
            make_observation(t, ingress_bps=1_000_000.0, egress_bps=1_000_000.0)
            for t in (1.5, 2.0)
        ]
        cases = {
            "zero": [dataclasses.replace(base[0], now_s=0.0), *base[1:]],
            "negative": [dataclasses.replace(base[0], now_s=-0.5), *base[1:]],
            "nan": [dataclasses.replace(base[0], now_s=float("nan")), *base[1:]],
            "infinite": [dataclasses.replace(base[0], now_s=float("inf")), *base[1:]],
            # True == 1.0 continues the sequence validly: only the bool is wrong
            "boolean": [dataclasses.replace(base[0], now_s=True), *later],
            "not-increasing": [base[1], base[0], *base[2:]],
            "duplicate": [
                base[0],
                dataclasses.replace(base[1], now_s=base[0].now_s),
                *base[2:],
            ],
        }
        for name, observations in cases.items():
            with self.subTest(case=name):
                self._rejects(observations)

    def test_rejects_incomplete_link_rate_mappings(self):
        base = overload_observations()

        def with_first_rates(rates) -> list[Observation]:
            return [
                Observation(
                    now_s=base[0].now_s,
                    link_rates_bps=rates,
                    ingress_rate_bps=base[0].ingress_rate_bps,
                    egress_rate_bps=base[0].egress_rate_bps,
                ),
                *base[1:],
            ]

        for dropped in ("s2-s4", "h1-s1"):
            with self.subTest(missing=dropped):
                rates = dict(base[0].link_rates_bps)
                del rates[dropped]
                with self.assertRaisesRegex(
                    ValueError, f"{re.escape(dropped)}|missing|incomplete|complete"
                ):
                    integration.replay_observations(POLICY_ID_R1, TOPOLOGY, with_first_rates(rates))
        with self.subTest(case="unknown-link"):
            rates = dict(base[0].link_rates_bps)
            rates["s9-s10"] = 0.0
            with self.assertRaisesRegex(ValueError, "s9-s10|unknown|unexpected"):
                integration.replay_observations(POLICY_ID_R1, TOPOLOGY, with_first_rates(rates))

    def test_rejects_invalid_link_rate_values(self):
        base = overload_observations()
        for name, value in (
            ("negative", -1.0),
            ("nan", float("nan")),
            ("infinite", float("inf")),
            ("boolean", True),
        ):
            with self.subTest(value=name):
                rates = dict(base[0].link_rates_bps)
                rates["s1-s2"] = value
                observations = [
                    Observation(
                        now_s=base[0].now_s,
                        link_rates_bps=rates,
                        ingress_rate_bps=base[0].ingress_rate_bps,
                        egress_rate_bps=base[0].egress_rate_bps,
                    ),
                    *base[1:],
                ]
                self._rejects(observations)

    def test_rejects_invalid_ingress_or_egress(self):
        base = overload_observations()
        cases = {
            "negative-ingress": dataclasses.replace(base[0], ingress_rate_bps=-1.0),
            "nan-ingress": dataclasses.replace(base[0], ingress_rate_bps=float("nan")),
            "infinite-ingress": dataclasses.replace(base[0], ingress_rate_bps=float("inf")),
            "boolean-ingress": dataclasses.replace(base[0], ingress_rate_bps=True),
            "missing-egress": dataclasses.replace(base[0], egress_rate_bps=None),
            "negative-egress": dataclasses.replace(base[0], egress_rate_bps=-0.5),
            "nan-egress": dataclasses.replace(base[0], egress_rate_bps=float("nan")),
            "infinite-egress": dataclasses.replace(base[0], egress_rate_bps=float("inf")),
            # False == 0.0 is numerically acceptable: only the bool is wrong
            "boolean-egress": dataclasses.replace(base[0], egress_rate_bps=False),
        }
        for name, first in cases.items():
            with self.subTest(case=name):
                self._rejects([first, *base[1:]])

    def test_rejects_invalid_data_inside_generators(self):
        base = overload_observations()
        spoiled = dataclasses.replace(base[2], ingress_rate_bps=-5.0)
        self._rejects(iter([base[0], base[1], spoiled]))

    def test_does_not_mutate_caller_telemetry(self):
        observations = overload_observations()
        before = [
            (o.now_s, dict(o.link_rates_bps), o.ingress_rate_bps, o.egress_rate_bps)
            for o in observations
        ]
        integration.replay_observations(POLICY_ID_R1, TOPOLOGY, observations)
        after = [
            (o.now_s, dict(o.link_rates_bps), o.ingress_rate_bps, o.egress_rate_bps)
            for o in observations
        ]
        self.assertEqual(before, after)

    def test_makes_no_counterfactual_delivery_claims(self):
        result = integration.replay_observations(POLICY_ID_R1, TOPOLOGY, overload_observations())
        # a decision replay of observed telemetry reports routing only
        self.assertEqual(matching_keys(result, "deliver|loss|goodput|measur|reorder"), [])
        # and no wall-clock or filesystem metadata is generated
        self.assertEqual(matching_keys(result, "generated|wall|utc|epoch|path|dir|file"), [])
        assert_json_native(self, result)


# ---------------------------------------------------------------------------
# evaluate_artifact
# ---------------------------------------------------------------------------


class EvaluateArtifactContractTest(M5AContractTestCase):
    def _evaluate(self, policy_id, run_dir, topology=TOPOLOGY):
        return integration.evaluate_artifact(policy_id, topology, run_dir)

    # -- source provenance --------------------------------------------------

    def test_conventional_artifact_provenance_is_reported(self):
        run = _conventional_run(self, run_id="m2b-run-001", git_commit="deadbeef01")
        result = self._evaluate(POLICY_ID_R1, run)
        source = result["source"]
        self.assertEqual(source["run_id"], "m2b-run-001")
        self.assertEqual(source["policy_id"], fixtures.POLICY_CONVENTIONAL)
        self.assertEqual(source["execution_mode"], "offline-dry-run")
        # the historical policy identity is distinct from the evaluated one
        self.assertNotEqual(source["policy_id"], result["policy_id"])
        self.assertEqual(result["policy_id"], POLICY_ID_R1)
        # available provenance (the historical manifest's commit) is surfaced
        self.assertTrue(contains_string(source, "deadbeef01"))
        assert_json_native(self, result)

    def test_reactive_artifact_provenance_is_reported(self):
        run = _reactive_run(self, run_id="m3.2-run-006")
        result = self._evaluate(POLICY_ID_NO_FORECAST, run)
        source = result["source"]
        self.assertEqual(source["run_id"], "m3.2-run-006")
        self.assertEqual(source["policy_id"], fixtures.POLICY_REACTIVE)
        self.assertEqual(source["execution_mode"], "offline-dry-run")
        self.assertNotEqual(source["policy_id"], result["policy_id"])
        self.assertEqual(result["policy_id"], POLICY_ID_NO_FORECAST)
        assert_json_native(self, result)

    def test_standard_fixture_inputs_are_compatible(self):
        conventional_dirs, reactive_dirs = fixtures.build_standard_inputs(self.tmp)
        historical = {Path(d).name: fixtures.POLICY_CONVENTIONAL for d in conventional_dirs}
        historical.update({Path(d).name: fixtures.POLICY_REACTIVE for d in reactive_dirs})
        for run_dir in (*conventional_dirs, *reactive_dirs):
            with self.subTest(run=Path(run_dir).name):
                result = self._evaluate(POLICY_ID_R1, run_dir)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["replay_kind"], "recorded-demand")
                self.assertEqual(result["source"]["run_id"], Path(run_dir).name)
                self.assertEqual(result["source"]["policy_id"], historical[Path(run_dir).name])
                self.assertNotEqual(result["source"]["policy_id"], result["policy_id"])

    def test_live_source_is_still_labelled_a_simulated_offline_replay(self):
        run = _conventional_run(self, run_id="m5a-live", execution_mode="live-mininet")
        result = self._evaluate(POLICY_ID_R1, run)
        self.assertEqual(result["source"]["execution_mode"], "live-mininet")
        # the input's live status never changes the simulation's status
        self.assertEqual(result["execution_mode"], "offline-replay")
        self.assertEqual(result["evidence_kind"], "simulated")
        self.assertEqual(result["replay_kind"], "recorded-demand")
        assert_json_native(self, result)

    # -- result shape -------------------------------------------------------

    def test_result_reports_the_recorded_demand_replay_contract(self):
        run = _conventional_run(self)
        result = self._evaluate(POLICY_ID_R1, run)
        self.assertEqual(result["execution_mode"], "offline-replay")
        self.assertEqual(result["evidence_kind"], "simulated")
        self.assertEqual(result["policy_id"], POLICY_ID_R1)
        self.assertEqual(result["replay_kind"], "recorded-demand")
        self.assertEqual(result["model"], "queue")
        self.assertEqual(result["dt_s"], 0.5)
        self.assertEqual(result["switch_outage_s"], 0.0)
        self.assertIsInstance(result["source"], dict)
        self.assertIsInstance(result["metrics"], dict)
        self.assertIsInstance(result["decisions"], list)
        assert_json_native(self, result)

    def test_metrics_identity_is_normalized_to_the_requested_policy(self):
        run = _reactive_run(self)
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                result = self._evaluate(policy_id, run)
                metrics = result["metrics"]
                self.assertEqual(metrics["policy"], policy_id)
                self.assertNotEqual(metrics["policy"], result["source"]["policy_id"])
                # modeled reorder exposure is labelled as modeled
                self.assertIn("reorder_exposed_pct", metrics)
                self.assertIn("loss_pct", metrics)
                self.assertIn("route_changes", metrics)
                self.assertEqual(metrics["route_changes"], len(result["decisions"]))
                # no measured-reordering output anywhere
                self.assertEqual(matching_keys(result, "^measured"), [])
                self.assertNotIn("measured_reordering", metrics)
                # the historical ingress counters drive the whole 60 s horizon
                self.assertEqual(metrics["duration_s"], 60.0)

    # -- ingress coverage ---------------------------------------------------

    def test_reports_ingress_coverage_per_workload_phase(self):
        run = _conventional_run(self)
        result = self._evaluate(POLICY_ID_R1, run)
        coverage = result["ingress_coverage"]
        self.assertEqual(set(coverage), set(PHASE_IDS))
        for phase in PHASE_IDS:
            entry = coverage[phase]
            self.assertIn("observed_s", entry)
            self.assertIn("expected_s", entry)
            self.assertGreater(entry["expected_s"], 0.0)
            # the fixture counters cover both phases completely
            self.assertEqual(entry["observed_s"], entry["expected_s"])

    def test_zero_phase_coverage_is_rejected(self):
        # counters stop at 30 s: the congested phase (40-60 s) is not covered
        # by any ingress counter interval at all
        run = truncate_link_counters(_conventional_run(self), keep_through_s=30.0)
        with self.assertRaisesRegex(ValueError, "coverage|congested|ingress|phase"):
            self._evaluate(POLICY_ID_R1, run)

    def test_partial_phase_coverage_is_retained_and_reported(self):
        # counters stop at 50 s: half of the congested phase is observed
        run = truncate_link_counters(_conventional_run(self), keep_through_s=50.0)
        result = self._evaluate(POLICY_ID_R1, run)
        coverage = result["ingress_coverage"]
        self.assertEqual(set(coverage), set(PHASE_IDS))
        self.assertEqual(coverage["uncongested"]["expected_s"], 20.0)
        self.assertAlmostEqual(coverage["uncongested"]["observed_s"], 20.0, places=6)
        self.assertEqual(coverage["congested"]["expected_s"], 20.0)
        self.assertAlmostEqual(coverage["congested"]["observed_s"], 10.0, places=6)
        self.assertLess(coverage["congested"]["observed_s"], coverage["congested"]["expected_s"])
        # the zero-filled remainder keeps the whole trial horizon simulated
        self.assertEqual(result["metrics"]["duration_s"], 60.0)
        self.assertEqual(result["execution_mode"], "offline-replay")
        self.assertEqual(result["evidence_kind"], "simulated")
        assert_json_native(self, result)

    # -- invalid inputs and topology checks ---------------------------------

    def test_rejects_alias_and_unknown_policy_ids(self):
        run = _conventional_run(self)
        for policy_id in REJECTED_POLICY_IDS:
            with self.subTest(policy_id=repr(policy_id)):
                with self.assertRaises(ValueError):
                    self._evaluate(policy_id, run)

    def test_missing_artifacts_are_rejected(self):
        with self.subTest(case="missing-run-directory"):
            with self.assertRaises(ValueError):
                self._evaluate(POLICY_ID_R1, Path(self.tmp) / "not-there")
        with self.subTest(case="missing-summary"):
            run = _conventional_run(self, run_id="m5a-no-summary")
            (Path(run) / "summary.json").unlink()
            with self.assertRaises(ValueError):
                self._evaluate(POLICY_ID_R1, run)
        with self.subTest(case="missing-workload"):
            run = _conventional_run(self, run_id="m5a-no-workload")
            (Path(run) / "workload.json").unlink()
            with self.assertRaises(ValueError):
                self._evaluate(POLICY_ID_R1, run)
        with self.subTest(case="missing-counters"):
            run = _conventional_run(self, run_id="m5a-no-counters")
            (Path(run) / "raw" / "link_counters.jsonl").unlink()
            with self.assertRaises(ValueError):
                self._evaluate(POLICY_ID_R1, run)
        with self.subTest(case="invalid-execution-mode"):
            run = _conventional_run(self, run_id="m5a-bad-mode")
            edit_summary(run, execution_mode="monte-carlo-simulation")
            with self.assertRaises(ValueError):
                self._evaluate(POLICY_ID_R1, run)

    def test_summary_must_match_the_supplied_topology(self):
        with self.subTest(case="other-topology"):
            variant = diamond_topology({"s2-s4": 20_000_000})  # id: diamond-v1-variant
            run = _conventional_run(self, run_id="m5a-topo")
            with self.assertRaisesRegex(ValueError, "topolog"):
                self._evaluate(POLICY_ID_R1, run, variant)
        with self.subTest(case="other-default-route"):
            run = _conventional_run(self, run_id="m5a-route")
            edit_summary(run, expected_route=list(fixtures.ALTERNATE_ROUTE))
            with self.assertRaisesRegex(ValueError, "route"):
                self._evaluate(POLICY_ID_R1, run)
        with self.subTest(case="other-bottleneck"):
            run = _conventional_run(self, run_id="m5a-bottleneck")
            edit_summary(run, bottleneck_link_id="s1-s3")
            with self.assertRaisesRegex(ValueError, "bottleneck|s1-s3"):
                self._evaluate(POLICY_ID_R1, run)

    # -- simulated decisions, immutability, determinism ----------------------

    def test_decisions_come_from_the_resimulation_not_the_recorded_log(self):
        artifacts = {
            "conventional": _conventional_run(self, run_id="m5a-conv"),
            "reactive": _reactive_run(self, run_id="m5a-react"),
        }
        for name, run in artifacts.items():
            with self.subTest(artifact=name):
                result = self._evaluate(POLICY_ID_R1, run)
                decisions = result["decisions"]
                self.assertGreaterEqual(len(decisions), 1)
                for decision in decisions:
                    for key in ("time_s", "route", "previous_route"):
                        self.assertIn(key, decision)
                    self.assertIsInstance(decision["route"], list)
                    self.assertIsInstance(decision["previous_route"], list)
                    self.assertIn(decision["route"], (list(DEFAULT_ROUTE), list(ALTERNATE_ROUTE)))
                    self.assertIn(
                        decision["previous_route"], (list(DEFAULT_ROUTE), list(ALTERNATE_ROUTE))
                    )
                    # the fixture demand surge (10-30 s) moves the fresh r1
                    # policy long before any recorded change (44-55 s, or
                    # never for the conventional artifact) - copies of the
                    # recorded log would fail this bound.
                    self.assertLess(decision["time_s"], EARLIEST_RECORDED_CHANGE_S)
                self.assertEqual(decisions[0]["previous_route"], list(DEFAULT_ROUTE))
                self.assertEqual(result["metrics"]["route_changes"], len(decisions))
                self.assertEqual(result["metrics"]["policy"], POLICY_ID_R1)

    def test_never_writes_into_the_artifact(self):
        run = _conventional_run(self)  # built without a manifest.json
        before = snapshot_tree(run)
        self.assertNotIn("manifest.json", before)  # historical manifests are optional
        self._evaluate(POLICY_ID_R1, run)
        self.assertEqual(snapshot_tree(run), before)

    def test_output_is_deterministic_and_path_free(self):
        run = _conventional_run(self, run_id="m5a-det")
        first = self._evaluate(POLICY_ID_R1, run)
        second = self._evaluate(POLICY_ID_R1, str(run))  # str paths must work too
        self.assertEqual(first, second)
        # the same artifact content at another location: identical output,
        # so no path or wall-clock value can be embedded in the result
        elsewhere = Path(self.tmp) / "elsewhere"
        elsewhere.mkdir()
        shutil.copytree(run, elsewhere / Path(run).name)
        third = self._evaluate(POLICY_ID_R1, elsewhere / Path(run).name)
        self.assertEqual(first, third)
        encoded = json.dumps(first, allow_nan=False, sort_keys=True)
        self.assertNotIn(str(run), encoded)
        self.assertNotIn(str(Path(self.tmp)), encoded)
        self.assertNotIn(str(elsewhere), encoded)
        self.assertEqual(matching_keys(first, "generated|wall|utc|epoch|path|dir|file"), [])
        assert_json_native(self, first)

    def test_both_contract_ids_evaluate_the_same_artifact(self):
        run = _conventional_run(self)
        for policy_id in CONTRACT_POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                result = self._evaluate(policy_id, run)
                self.assertEqual(result["policy_id"], policy_id)
                self.assertEqual(result["metrics"]["policy"], policy_id)
                self.assertEqual(result["execution_mode"], "offline-replay")
                self.assertEqual(result["evidence_kind"], "simulated")
                self.assertEqual(result["replay_kind"], "recorded-demand")


if __name__ == "__main__":
    unittest.main()
