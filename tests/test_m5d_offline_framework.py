"""M5D: runner manifest identity and the shared offline mock path for all four arms.

Everything here is offline: the runner uses the in-test fake backend (no
Mininet, controller or host process) and ``adaptiveflow.mock_experiment``
uses no backend at all.  All results are simulated, never measured.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adaptiveflow import mock_experiment
from adaptiveflow.integration import POLICY_IDS
from adaptiveflow.m4c import PROTOCOL
from adaptiveflow.mock_experiment import (
    ARMS, MockExperimentError, run_mock_experiment, verify_mock_run,
)
from adaptiveflow.policies import AdaptiveFlowPolicy, ConventionalPolicy, ReactiveBaselinePolicy
from mapleleaf import decision_log, runner
from mapleleaf.emulation_contracts import (
    ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, RoutePlan,
)
from mapleleaf.measurement_audit import _ARM_BY_POLICY_ID, audit_trial
from mapleleaf.measurement_provenance import KNOWN_PRODUCER_MISMATCH, audit_manifest
from mapleleaf.topology import load_topology
from test_runner import DIAMOND_PATH, FakeBackend, FakeClock, FakeSleeper, SAMPLE_COMMIT

REPO = DIAMOND_PATH.parents[1]
BALANCED_PATH = REPO / "protocol" / "m4c" / "diamond-balanced-v1.json"
FOUR_ARMS = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE, *POLICY_IDS)
#: On diamond-v1 this protocol block seed gives four different simulated traces.
DISTINCT_SEED = 3001
SWITCH_AT_S = 41.0


def _snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class ReactiveFakeBackend(FakeBackend):
    """Fake backend that also records one corroborated reactive route switch.

    M6A.1 contract decision 2 changed this fake (docs/m6a1-integration-contract.md
    section 2): a dynamic trial now verifies only with a decision log that
    covers the trial (one record per 0.5 s controller poll), the controller
    poll log, and a ``flow_mod_remove`` plus ``flow_mod_install`` carrying the
    previous and new routes inside the trial.  Before, two records around the
    switch and a ``flow_mod_delete``/``flow_mod_install`` pair without routes
    were enough.  The switch itself is unchanged: one ``switch-route`` from
    the s2 path to the s3 path at ``SWITCH_AT_S``.

    M6A.1 review findings 5(b) and 5(e) (worker A fix round) tightened the
    rule again, so this fake now behaves as the controller does: every
    non-error poll lists the planned interfaces it read (every port
    binding), and the switch removes the previous route's rule on each of
    its switches before installing the new route's rule on each of its.
    """

    POLL_S = 0.5

    def __init__(self, clock: FakeClock) -> None:
        super().__init__()
        self._clock = clock
        self._next_poll = 0
        self._previous_poll_s = None

    def read_link_counters(self, elapsed_s):
        samples = super().read_link_counters(elapsed_s)
        if self.decision_log_path is not None:
            origin = self._clock() - elapsed_s
            while self._next_poll * self.POLL_S <= elapsed_s + 1e-9:
                self._poll(origin, self._next_poll)
                self._next_poll += 1
        return samples

    def _poll(self, origin, k):
        old, new = ["h1", "s1", "s2", "s4", "h2"], ["h1", "s1", "s3", "s4", "h2"]
        t = k * self.POLL_S
        now = origin + t
        if k > 0:
            switch = t == SWITCH_AT_S
            record = dict(
                schema=decision_log.SCHEMA_NAME, policy_id=ROUTING_POLICY_REACTIVE,
                timestamp_s=1700000000.0 + t, monotonic_s=now,
                action="switch-route" if switch else "keep-route",
                route=new if t >= SWITCH_AT_S else old,
                previous_route=old if t <= SWITCH_AT_S else new,
                trigger_link_id="s2-s4" if switch else None,
                trigger_utilization=0.95 if switch else 0.4,
                high_threshold=0.8, low_threshold=0.5,
                decision_latency_s=0.001, reason="offline fake")
            decision_log.validate_decision_record(record)
            with open(self.decision_log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
            if switch:
                mods = [("flow_mod_remove", old, sw) for sw in old[1:-1]]
                mods += [("flow_mod_install", new, sw) for sw in new[1:-1]]
                with open(self._events_path, "a", encoding="utf-8") as handle:
                    for step, (kind, route, sw) in enumerate(mods, start=1):
                        handle.write(json.dumps({
                            "timestamp_s": 1700000041.0, "monotonic_s": now + 0.001 * step,
                            "event_type": kind, "dpid": self.plan.switch_dpids[sw],
                            "switch_id": sw,
                            "detail": {"priority": 100, "route": route},
                        }) + "\n")
        poll_log = Path(self.decision_log_path).parent / "controller_polls.jsonl"
        with open(poll_log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "schema": "mapleleaf.controller-poll-v1",
                "policy_id": ROUTING_POLICY_REACTIVE, "poll_index": k,
                "monotonic_s": now, "timestamp_s": 1700000000.0 + t,
                "interval_s": None if self._previous_poll_s is None
                else now - self._previous_poll_s,
                "nominal_interval_s": self.POLL_S,
                "interfaces_read": sorted({b.interface_name for b in self.plan.port_bindings}),
                "status": "decided" if k > 0 else "warm-up",
            }, sort_keys=True) + "\n")
        self._previous_poll_s = now

    def start(self, plan, *, controller_events_path, **kwargs):
        self._events_path = controller_events_path
        super().start(plan, controller_events_path=controller_events_path, **kwargs)


class RunnerManifestIdentityTest(unittest.TestCase):
    """Future runner manifests carry the configured policy identity."""

    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5d-runner-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def _run(self, name, policy, backend=None, clock=None, **kwargs):
        clock = clock or FakeClock()
        backend = backend or FakeBackend()
        result = runner.run_experiment(
            topology_path=str(DIAMOND_PATH), seed=42, experiment_id="m5d-mock",
            run_id=name, trial_index=1, output_dir=self.root / name, backend=backend,
            execution_mode="offline-dry-run", routing_policy=policy,
            git_commit=SAMPLE_COMMIT, git_dirty=False, clock=clock,
            sleeper=FakeSleeper(clock), **kwargs)
        return result, backend

    def test_reactive_manifest_matches_summary_and_execution(self):
        clock = FakeClock()
        result, backend = self._run("reactive", ROUTING_POLICY_REACTIVE,
                                    ReactiveFakeBackend(clock), clock)
        run = self.root / "reactive"
        summary, manifest = result["summary"], result["manifest"]
        execution = summary["policy_execution"]
        self.assertEqual(backend.routing_policy, ROUTING_POLICY_REACTIVE)
        self.assertEqual(summary["policy_id"], ROUTING_POLICY_REACTIVE)
        self.assertEqual(execution["configured_policy"], ROUTING_POLICY_REACTIVE)
        self.assertEqual(manifest["policy"]["policy_id"], ROUTING_POLICY_REACTIVE)
        self.assertEqual(manifest["policy"]["policy_version"], summary["policy_version"])
        self.assertTrue(execution["execution_verified"])
        self.assertEqual(execution["route_change_count"], 1)
        self.assertEqual(manifest["policy"]["observed_route_changes"], 1)
        # The static plan stays conventional, fingerprinted provenance.
        plan = json.loads((run / "route_plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["policy_id"], ROUTING_POLICY_CONVENTIONAL)
        self.assertIn(str(run / "route_plan.json"), manifest["config_fingerprints"])
        self.assertIn("static initial-forwarding provenance", manifest["provenance"]["notes"])
        on_disk = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["policy"]["policy_id"], ROUTING_POLICY_REACTIVE)
        # The new manifest verifies outright; it is not the tolerated defect.
        audit = audit_manifest(run, json.loads((run / "summary.json").read_text()))
        self.assertEqual(audit["status"], "verified", audit["detail"])
        report = audit_trial(run, load_topology(DIAMOND_PATH))
        self.assertEqual(report["registered_arm"], "reactive")
        self.assertEqual(report["checks"]["manifest"]["status"], "verified")

    def test_conventional_identity_unchanged(self):
        result, backend = self._run("conventional", ROUTING_POLICY_CONVENTIONAL)
        self.assertEqual(backend.routing_policy, ROUTING_POLICY_CONVENTIONAL)
        self.assertIsNone(backend.decision_log_path)
        for value in (result["summary"]["policy_id"],
                      result["policy_execution"]["configured_policy"],
                      result["manifest"]["policy"]["policy_id"]):
            self.assertEqual(value, ROUTING_POLICY_CONVENTIONAL)
        self.assertTrue(result["policy_execution"]["execution_verified"])
        self.assertEqual(audit_manifest(self.root / "conventional",
                                        result["summary"])["status"], "verified")

    def test_unverified_reactive_still_names_reactive(self):
        result, _ = self._run("no-decisions", ROUTING_POLICY_REACTIVE)
        self.assertFalse(result["policy_execution"]["execution_verified"])
        self.assertEqual(result["manifest"]["policy"]["policy_id"], ROUTING_POLICY_REACTIVE)
        self.assertFalse(result["manifest"]["policy"]["execution_verified"])

    def test_historical_defect_is_still_flagged_and_left_untouched(self):
        clock = FakeClock()
        self._run("legacy", ROUTING_POLICY_REACTIVE, ReactiveFakeBackend(clock), clock)
        run = self.root / "legacy"
        # Reproduce the pre-M5D producer: manifest policy from the static plan.
        path = run / "manifest.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["policy"]["policy_id"] = KNOWN_PRODUCER_MISMATCH[0]
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        before = _snapshot(run)
        summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        audit = audit_manifest(run, summary)
        self.assertEqual(audit["status"], "unverified")
        self.assertIn("runner defect", audit["detail"])
        self.assertEqual(audit_trial(run, load_topology(DIAMOND_PATH))["registered_arm"],
                         "reactive")
        self.assertEqual(_snapshot(run), before)

    def test_adaptive_arms_are_not_live_runner_policies(self):
        for policy_id in POLICY_IDS:
            with self.subTest(policy_id=policy_id):
                backend = FakeBackend()
                with self.assertRaisesRegex(ValueError, "unknown routing policy"):
                    self._run(policy_id, policy_id, backend)
                self.assertIsNone(backend.plan)
                self.assertFalse((self.root / policy_id).exists())

    def test_conventional_run_rejects_a_plan_with_another_policy(self):
        topology = load_topology(DIAMOND_PATH)
        plan = runner._fallback_route_plan(topology).to_dict()
        plan["policy_id"] = "something-else"
        backend = FakeBackend()
        with self.assertRaisesRegex(ValueError, "does not match the configured"):
            self._run("mismatch", ROUTING_POLICY_CONVENTIONAL, backend,
                      route_plan=RoutePlan.from_dict(plan))
        self.assertIsNone(backend.plan)
        self.assertEqual(backend.stop_calls, 0)
        self.assertFalse((self.root / "mismatch").exists())


class MockExperimentTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m5d-mock-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)

    def test_arm_registry_matches_protocol_and_audit_ids(self):
        self.assertEqual(tuple(ARMS), FOUR_ARMS)
        self.assertEqual([ARMS[p]["registered_arm"] for p in FOUR_ARMS], PROTOCOL["arms"])
        self.assertEqual({p: ARMS[p]["registered_arm"] for p in ARMS}, _ARM_BY_POLICY_ID)
        self.assertEqual(ARMS["adaptiveflow-r1"]["registered_arm"], "adaptiveflow-r1")
        self.assertEqual(ARMS["adaptiveflow-r1-no-forecast"]["registered_arm"],
                         "adaptiveflow-r1-no-forecast")

    def test_registered_factories_build_the_expected_policy_classes(self):
        topology = load_topology(DIAMOND_PATH)
        from adaptiveflow.network import FluidNetwork
        expected = (ConventionalPolicy, ReactiveBaselinePolicy, AdaptiveFlowPolicy,
                    AdaptiveFlowPolicy)
        for policy_id, cls in zip(FOUR_ARMS, expected, strict=True):
            policy = ARMS[policy_id]["_factory"](FluidNetwork(topology), topology)
            self.assertIsInstance(policy, cls)

    def test_four_arms_give_distinct_consistent_simulated_evidence(self):
        results = {}
        for policy_id in FOUR_ARMS:
            with self.subTest(arm=policy_id):
                out = self.root / policy_id
                result = run_mock_experiment(policy_id, seed=DISTINCT_SEED, output_dir=out)
                results[policy_id] = result
                identity = (policy_id, ARMS[policy_id]["registered_arm"])
                docs = [result["configuration"], result["execution"], result["summary"],
                        result["manifest"], *result["decision_log"]]
                for document in docs:
                    self.assertEqual((document["policy_id"], document["registered_arm"])
                                     if "registered_arm" in document
                                     else (document["policy_id"], identity[1]), identity)
                self.assertEqual(result["configuration"]["factory"], ARMS[policy_id]["factory"])
                self.assertEqual(result["summary"]["metrics"]["policy"], policy_id)
                for document in (result["configuration"], result["manifest"]):
                    self.assertEqual(document["evidence_kind"], "simulated")
                    self.assertEqual(document["backend"], "none")
                self.assertIs(result["summary"]["measured"], False)
                self.assertIs(result["manifest"]["measured"], False)
                self.assertEqual(result["manifest"]["schema"], mock_experiment.MANIFEST_SCHEMA)
                self.assertEqual(result["manifest"]["schema_version"], 1)
                self.assertEqual(result["execution"]["status"], "verified")
                self.assertEqual(result["execution"]["decision_record_count"],
                                 result["execution"]["steps_planned"])
                self.assertEqual(result["configuration"]["runner_policy_supported"],
                                 policy_id in (ROUTING_POLICY_CONVENTIONAL,
                                               ROUTING_POLICY_REACTIVE))
                verdict = verify_mock_run(out)
                self.assertEqual(verdict["status"], "verified", verdict["detail"])
                self.assertEqual(verdict["policy_id"], policy_id)
                self.assertEqual(verdict["outcome"], result["execution"]["outcome"])

        # Same workload for every arm, different simulated behaviour.
        self.assertEqual(len({r["configuration"]["workload_sha256"]
                              for r in results.values()}), 1)
        traces = {p: tuple(r["summary"]["route_change_times_s"]) for p, r in results.items()}
        self.assertEqual(len(set(traces.values())), 4, traces)
        self.assertEqual(traces[ROUTING_POLICY_CONVENTIONAL], ())
        self.assertEqual(results[ROUTING_POLICY_CONVENTIONAL]["execution"]["outcome"],
                         "no-switch")
        for policy_id in FOUR_ARMS[1:]:
            self.assertEqual(results[policy_id]["execution"]["outcome"], "route-switch")
        self.assertNotEqual(results["adaptiveflow-r1"]["summary"]["first_switch_s"],
                            results["adaptiveflow-r1-no-forecast"]["summary"]["first_switch_s"])
        digests = {p: r["manifest"]["artifacts"][-1]["sha256"] for p, r in results.items()}
        self.assertEqual(len(set(digests.values())), 4)

    def test_runs_are_deterministic_and_written_bytes_match_manifest(self):
        for policy_id in FOUR_ARMS:
            a, b = self.root / "a" / policy_id, self.root / "b" / policy_id
            first = run_mock_experiment(policy_id, seed=7, output_dir=a)
            second = run_mock_experiment(policy_id, seed=7, output_dir=b)
            in_memory = run_mock_experiment(policy_id, seed=7)
            self.assertEqual(_snapshot(a), _snapshot(b))
            self.assertEqual(first["manifest"], in_memory["manifest"])
            self.assertIsNone(in_memory["output_dir"])
            self.assertEqual(second["summary"], in_memory["summary"])
            listed = {x["path"]: x["sha256"] for x in first["manifest"]["artifacts"]}
            self.assertEqual(set(listed), set(mock_experiment.DOCUMENTS))
            for name, digest in listed.items():
                self.assertEqual(hashlib.sha256((a / name).read_bytes()).hexdigest(), digest)

    def test_verified_no_switch_is_distinct_from_missing_and_failed(self):
        healthy = self.root / "healthy"
        result = run_mock_experiment("adaptiveflow-r1", seed=3001, topology_path=BALANCED_PATH,
                                     output_dir=healthy)
        self.assertEqual(result["execution"]["outcome"], "no-switch")
        self.assertEqual(result["execution"]["route_change_count"], 0)
        self.assertGreater(len(result["decision_log"]), 0)
        self.assertTrue(all(r["action"] == "hold" for r in result["decision_log"]))
        verdict = verify_mock_run(healthy)
        self.assertEqual((verdict["status"], verdict["outcome"]), ("verified", "no-switch"))

        self.assertEqual(verify_mock_run(self.root / "never-ran")["status"], "missing")
        partial = self.root / "partial"
        run_mock_experiment("adaptiveflow-r1", seed=3001, topology_path=BALANCED_PATH,
                            output_dir=partial)
        (partial / "execution.json").unlink()
        self.assertEqual(verify_mock_run(partial)["status"], "missing")

        failed = self.root / "failed"
        with mock.patch.object(mock_experiment, "simulate",
                               side_effect=RuntimeError("injected simulation failure")):
            with self.assertRaisesRegex(MockExperimentError, "injected simulation failure") as ctx:
                run_mock_experiment("adaptiveflow-r1", seed=3001, topology_path=BALANCED_PATH,
                                    output_dir=failed)
        self.assertEqual(ctx.exception.result["execution"]["status"], "failed")
        self.assertIsNone(ctx.exception.result["summary"])
        self.assertFalse((failed / "summary.json").exists())
        failed_verdict = verify_mock_run(failed)
        self.assertEqual(failed_verdict["status"], "failed")
        self.assertIsNone(failed_verdict["outcome"])
        self.assertEqual(failed_verdict["policy_id"], "adaptiveflow-r1")

    def test_tampering_and_identity_disagreement_are_invalid(self):
        for name, mutate in (
            ("summary", lambda run: (run / "summary.json").write_text(
                (run / "summary.json").read_text().replace('"no-switch"', '"route-switch"'))),
            ("decision", lambda run: (run / "decision_log.jsonl").write_text(
                (run / "decision_log.jsonl").read_text().replace(
                    "adaptiveflow-r1", "adaptiveflow-r1-no-forecast", 1))),
            ("arm", lambda run: (run / "manifest.json").write_text(
                (run / "manifest.json").read_text().replace(
                    '"registered_arm": "adaptiveflow-r1"', '"registered_arm": "reactive"'))),
        ):
            with self.subTest(tamper=name):
                run = self.root / name
                run_mock_experiment("adaptiveflow-r1", seed=3001,
                                    topology_path=BALANCED_PATH, output_dir=run)
                mutate(run)
                self.assertEqual(verify_mock_run(run)["status"], "invalid")

    def test_invalid_inputs_are_rejected_before_any_output(self):
        for arm in ("conventional", "adaptiveflow", "unknown", None):
            with self.subTest(arm=arm):
                out = self.root / f"bad-{arm}"
                with self.assertRaisesRegex(ValueError, "unknown experiment arm"):
                    run_mock_experiment(arm, seed=1, output_dir=out)
                self.assertFalse(out.exists())
        with self.assertRaisesRegex(ValueError, "model"):
            run_mock_experiment("adaptiveflow-r1", seed=1, model="emulated")
        with self.assertRaisesRegex(ValueError, "align to the workload"):
            run_mock_experiment("adaptiveflow-r1", seed=1, dt_s=0.7)

    def test_existing_output_is_refused_and_preserved(self):
        run = self.root / "preserve"
        run.mkdir()
        (run / "manifest.json").write_text("original artifact\n", encoding="utf-8")
        before = _snapshot(run)
        with self.assertRaises(FileExistsError):
            run_mock_experiment("adaptiveflow-r1", seed=1, output_dir=run)
        self.assertEqual(_snapshot(run), before)

    def test_even_fingerprinted_decisions_must_name_the_registered_arm(self):
        run = self.root / "wrong-arm"
        run_mock_experiment("adaptiveflow-r1", seed=1, output_dir=run)
        path = run / "decision_log.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        records[0]["registered_arm"] = "reactive"
        data = "".join(json.dumps(record) + "\n" for record in records).encode()
        path.write_bytes(data)
        manifest = run / "manifest.json"
        document = json.loads(manifest.read_text())
        for artifact in document["artifacts"]:
            if artifact["path"] == path.name:
                artifact.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        manifest.write_text(json.dumps(document), encoding="utf-8")
        report = verify_mock_run(run)
        self.assertEqual(report["status"], "invalid")
        self.assertIn("policy identity", report["detail"])

    def test_mock_path_never_activates_a_backend(self):
        with mock.patch.object(runner, "_load_live_backend",
                               side_effect=AssertionError("backend activated")), \
                mock.patch.object(runner.OfflineMockBackend, "start",
                                  side_effect=AssertionError("backend activated")), \
                mock.patch.object(subprocess, "Popen",
                                  side_effect=AssertionError("process started")):
            for policy_id in FOUR_ARMS:
                result = run_mock_experiment(policy_id, seed=3, model="fluid")
                self.assertEqual(result["configuration"]["model"], "fluid")
                self.assertEqual(result["execution"]["status"], "verified")


if __name__ == "__main__":
    unittest.main()
