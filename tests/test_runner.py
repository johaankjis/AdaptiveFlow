"""Offline tests for mapleleaf.runner (no Mininet, root, or external tools)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mapleleaf import metrics, runner
from mapleleaf.emulation_contracts import (
    HostCommandResult,
    RoutePlan,
    SmokeTestResult,
    TeardownReport,
)
from mapleleaf.manifest import read_manifest, validate_manifest
from mapleleaf.workload import generate_workload, read_workload
from mapleleaf.topology import load_topology
from mapleleaf.routing import shortest_path

import os

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAMOND_PATH = REPO_ROOT / "scenarios" / "diamond-v1.json"
SAMPLE_COMMIT = "12f51b3f470dc9922700b71bc9261291c3dd4b34"


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t


class FakeSleeper:
    def __init__(self, clock):
        self.clock = clock
        self.sleeps = []

    def __call__(self, seconds):
        self.sleeps.append(seconds)
        self.clock.t += max(0.0, seconds)


class FakeProcess:
    def __init__(self, host_id, command, output, fail=False):
        self.host_id = host_id
        self.command = tuple(command)
        self.output = output
        self.fail = fail
        self.terminated = False

    def wait(self, timeout_s=None):
        if self.fail:
            raise RuntimeError("injected process failure")
        started = 0.0
        return HostCommandResult(
            host_id=self.host_id, command=self.command, returncode=0,
            stdout=self.output, stderr="", started_s=started, ended_s=started,
        )

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


class FakeBackend:
    """Deterministic EmulationBackend with failure injection."""

    def __init__(self, fail_at=()):
        self.fail_at = set(fail_at)
        self.plan = None
        self.stop_calls = 0
        self._ping_started = None
        self._event_clock = 0.0

    def start(self, plan, *, controller_events_path, controller_ready_path,
              controller_host="127.0.0.1", controller_port=6653,
              routing_policy="conventional-shortest-path", decision_log_path=None):
        if "start" in self.fail_at:
            raise RuntimeError("injected start failure")
        self.routing_policy = routing_policy
        self.decision_log_path = decision_log_path
        self.plan = plan
        import time as _time
        lines = []
        for dpid in sorted(plan.switch_dpids.values()):
            self._event_clock += 0.05
            lines.append(json.dumps({
                "timestamp_s": 1700000000.0, "monotonic_s": self._event_clock,
                "event_type": "switch_connected", "dpid": dpid,
                "switch_id": None, "detail": {},
            }))
        for rule in plan.flow_rules:
            self._event_clock += 0.05
            lines.append(json.dumps({
                "timestamp_s": 1700000000.0, "monotonic_s": self._event_clock,
                "event_type": "flow_mod_install", "dpid": rule.dpid,
                "switch_id": rule.switch_id, "detail": {"priority": rule.priority},
            }))
        controller_events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        controller_ready_path.write_text('{"ready": true}\n', encoding="utf-8")

    def wait_for_switches(self, timeout_s=15.0):
        assert self.plan is not None
        return tuple(sorted(self.plan.switch_dpids.values()))

    def run_host_command(self, host_id, command, *, timeout_s=None):
        return HostCommandResult(host_id, tuple(command), 0, "", "", 0.0, 0.0)

    def start_host_process(self, host_id, command):
        args = list(command)
        if args[:1] == ["ping"]:
            return FakeProcess(host_id, command, self._ping_text(args))
        if "-u" in args:  # iperf3 UDP client
            rate = int(args[args.index("-b") + 1])
            duration = int(args[args.index("-t") + 1])
            size = int(args[args.index("-l") + 1])
            return FakeProcess(host_id, command, self._iperf_json(rate, duration, size))
        return FakeProcess(host_id, command, "")  # iperf3 server (-1)

    def read_link_counters(self, elapsed_s):
        if "read_link_counters" in self.fail_at:
            raise RuntimeError("injected counter failure")
        from mapleleaf.emulation_contracts import LinkCounterSample
        assert self.plan is not None
        on_route = set()
        for key in sorted(self.plan.routes):
            route = self.plan.routes[key]
            if route[0] == "h1" and route[-1] == "h2":
                on_route = {f"{min(a, b)}-{max(a, b)}" for a, b in zip(route, route[1:])}
                break
        samples = []
        for binding in self.plan.port_bindings:
            rate = 1_250_000 if binding.link_id in on_route else 0
            samples.append(LinkCounterSample(
                elapsed_s=elapsed_s, link_id=binding.link_id,
                endpoints=binding.link_endpoints,
                interface_name=binding.interface_name,
                capacity_bps=binding.capacity_bps,
                tx_bytes=int(rate * elapsed_s), rx_bytes=0,
                tx_packets=0, rx_packets=0,
                tx_dropped=0 if binding.capacity_bps >= 10_000_000 else 1_000,
                rx_dropped=0,
            ))
        return tuple(samples)

    def stop(self):
        self.stop_calls += 1
        if "stop" in self.fail_at:
            raise RuntimeError("injected stop failure")
        return TeardownReport(clean=True, leftover_bridges=(), leftover_interfaces=())

    def smoke_test(self, *, controller_events_path, controller_ready_path):
        if "smoke_test" in self.fail_at:
            raise RuntimeError("injected smoke failure")
        return SmokeTestResult(
            passed=True, controller_connected_switches=(1,), rules_installed=3,
            ping_transmitted=4, ping_received=4, ping_loss_pct=0.0,
            rtt_avg_ms=0.9, teardown_clean=True, detail="fake smoke",
        )

    # -- synthetic payload generators ---------------------------------------

    @staticmethod
    def _iperf_json(rate_bps, duration_s, packet_size):
        packets_sent = rate_bps * duration_s // (8 * packet_size)
        loss_pct = 0.0 if rate_bps < 2_500_000 else 20.0
        received = int(packets_sent * (100 - loss_pct) / 100)
        return json.dumps({
            "start": {"test_start": {"protocol": "UDP", "duration": duration_s,
                                     "target_bitrate": rate_bps}},
            "end": {
                "sum_sent": {"bits_per_second": float(rate_bps), "bytes": rate_bps * duration_s // 8,
                             "packets": packets_sent, "seconds": float(duration_s)},
                "sum_received": {"bits_per_second": received * packet_size * 8 / duration_s,
                                 "bytes": received * packet_size, "packets": received,
                                 "seconds": float(duration_s), "jitter_ms": 0.2,
                                 "lost_percent": loss_pct},
            },
        })

    @staticmethod
    def _ping_text(args):
        import time as _time
        interval = float(args[args.index("-i") + 1])
        dst_ip = args[-1]
        base = _time.time() - interval
        count = int(60 / interval)
        lines = [f"PING {dst_ip} 56(84) bytes of data."]
        for i in range(1, count + 1):
            rtt = 1.0 + (i % 5) * 0.05
            lines.append(f"[{base + i * interval:.6f}] 64 bytes from {dst_ip}: "
                         f"icmp_seq={i} ttl=64 time={rtt:.3f} ms")
        lines.append(f"{count} packets transmitted, {count} received, 0% packet loss")
        return "\n".join(lines) + "\n"


class RunnerEndToEndTest(unittest.TestCase):
    def run_trial(self, output_dir, backend=None, fail_at=(), routing_policy=None):
        kwargs = {}
        if routing_policy is not None:
            kwargs["routing_policy"] = routing_policy
        return runner.run_experiment(
            topology_path=str(DIAMOND_PATH),
            seed=42,
            experiment_id="m2b-conventional-baseline",
            run_id="m2b-run-001",
            trial_index=1,
            output_dir=output_dir,
            backend=backend if backend is not None else FakeBackend(fail_at),
            execution_mode="offline-dry-run",
            git_commit=SAMPLE_COMMIT,
            git_dirty=False,
            clock=self.clock,
            sleeper=self.sleeper,
            **kwargs,
        )

    def test_reactive_policy_passed_to_backend_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            backend = FakeBackend()
            result = self.run_trial(out, backend=backend, routing_policy="reactive-congestion-v1")
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(backend.routing_policy, "reactive-congestion-v1")
            self.assertTrue(str(backend.decision_log_path).endswith("decision_log.jsonl"))
            self.assertEqual(summary["policy_id"], "reactive-congestion-v1")
            # The control group must be untouched by the reactive option.
            result_baseline = self.run_trial(Path(tmp) / "run2")
            summary2 = json.loads((Path(tmp) / "run2" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary2["policy_id"], "conventional-shortest-path")

    def setUp(self):
        self.clock = FakeClock()
        self.sleeper = FakeSleeper(self.clock)

    def test_end_to_end_artifacts_and_validity(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            result = self.run_trial(out)

            # Required output files exist.
            for name in ("workload.json", "route_plan.json", "summary.json", "manifest.json"):
                self.assertTrue((out / name).is_file(), name)
            raw = out / "raw"
            expected_raw = {
                "ping.log", "link_counters.jsonl", "controller_events.jsonl",
                "controller_ready.json",
            }
            for phase in ("uncongested", "congested"):
                for flow in ("f1", "f2", "f3", "f4"):
                    expected_raw.add(f"iperf3_{phase}_{flow}.json")
            self.assertEqual({p.name for p in raw.iterdir()}, expected_raw)

            # Workload matches the deterministic generator with the route bottleneck.
            workload = read_workload(out / "workload.json")
            expected_workload = generate_workload(42, bottleneck_bps=10_000_000)
            self.assertEqual(workload, expected_workload)

            # Route plan round-trips.
            plan_doc = json.loads((out / "route_plan.json").read_text(encoding="utf-8"))
            self.assertEqual(RoutePlan.from_dict(plan_doc).to_dict(), plan_doc)

            # Summary conforms to mapleleaf.summary-v1.
            summary = metrics.read_summary(out / "summary.json")
            self.assertEqual(summary["execution_mode"], "offline-dry-run")
            self.assertEqual(summary["expected_route"], ["h1", "s1", "s2", "s4", "h2"])
            self.assertEqual(summary["bottleneck_link_id"], "s2-s4")
            self.assertEqual(summary["bottleneck_capacity_bps"], 10_000_000)
            self.assertEqual(result["summary"], summary)
            self.assertTrue(summary["controller"]["static_route_retained"])

            # Manifest conforms to mapleleaf.experiment-manifest-v1.
            manifest = read_manifest(out / "manifest.json")
            self.assertEqual(manifest["provenance"]["runner"], "mapleleaf-runner:offline-dry-run")
            self.assertEqual(manifest["git_commit"], SAMPLE_COMMIT)
            self.assertTrue(any(a["path"].endswith("summary.json") for a in manifest["artifacts"]))

            self.assertEqual(result["teardown"]["clean"], True)

    def test_summary_contents_match_expected_route_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            self.run_trial(out)
            summary = metrics.read_summary(out / "summary.json")
            topology = load_topology(DIAMOND_PATH)
            self.assertEqual(
                summary["expected_route"], list(shortest_path(topology, "h1", "h2")))
            congested = summary["phases"]["congested"]
            self.assertEqual(len(congested["flows"]), 4)
            # FakeBackend emits 20% loss on flows above 2.5 Mbps.
            self.assertAlmostEqual(congested["flows"][0]["loss_pct"], 20.0)
            self.assertIsNotNone(congested["probe_rtt"])
            self.assertGreater(congested["probe_rtt"]["rtt_avg_ms"], 0)
            bottleneck = congested["links"]["s2-s4"]
            self.assertEqual(bottleneck["capacity_bps"], 10_000_000)

    def test_teardown_guarantee_on_backend_failure(self):
        backend = FakeBackend(fail_at=("read_link_counters",))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                self.run_trial(Path(tmp) / "run", backend=backend)
        self.assertEqual(backend.stop_calls, 1)

    def test_teardown_guarantee_on_start_failure(self):
        backend = FakeBackend(fail_at=("start",))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                self.run_trial(Path(tmp) / "run", backend=backend)
        self.assertEqual(backend.stop_calls, 1)

    def test_no_real_sleeps_and_schedule_observed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_trial(Path(tmp) / "run")
        # The whole 60 s trial ran without any wall-clock sleeping: the fake
        # sleeper advanced the fake clock instead.
        self.assertTrue(all(s >= 0 for s in self.sleeper.sleeps))
        self.assertTrue(self.clock.t >= 1000.0 + 60)
        starts = [e for e in result["observed_schedule"] if e["kind"] == "client_start"]
        self.assertEqual(len(starts), 8)  # 4 flows x 2 phases
        planned = {(e["planned_s"], e["phase_id"]) for e in starts}
        self.assertIn((10, "uncongested"), planned)
        self.assertIn((40, "congested"), planned)


class ReproducibilityTest(unittest.TestCase):
    def test_two_runs_produce_identical_summaries(self):
        results = []
        for _ in range(2):
            clock = FakeClock()
            with tempfile.TemporaryDirectory() as tmp:
                result = runner.run_experiment(
                    topology_path=str(DIAMOND_PATH), seed=42,
                    experiment_id="m2b-conventional-baseline",
                    run_id="m2b-run-001", trial_index=1,
                    output_dir=Path(tmp) / "run",
                    backend=FakeBackend(),
                    execution_mode="offline-dry-run",
                    git_commit=SAMPLE_COMMIT, git_dirty=False,
                    clock=clock, sleeper=FakeSleeper(clock),
                )
                results.append(result)
        summary_a, summary_b = results[0]["summary"], results[1]["summary"]
        self.assertEqual(summary_a, summary_b)

        comparison = metrics.compare_summaries(summary_a, summary_b)
        self.assertTrue(comparison["matches"])
        self.assertEqual(comparison["mismatches"], [])
        for phase_entry in comparison["phase_variability"].values():
            for key, entry in phase_entry.items():
                if entry["a"] is not None:
                    self.assertEqual(entry["delta"], 0.0, key)


class SmokeTestTest(unittest.TestCase):
    def test_smoke_test_writes_result_and_guarantees_teardown(self):
        backend = FakeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "smoke"
            result = runner.run_smoke_test(backend=backend, output_dir=out)
            self.assertTrue(result.passed)
            record = json.loads((out / "smoke_result.json").read_text(encoding="utf-8"))
            self.assertTrue(record["passed"])
            self.assertTrue(record["teardown"]["clean"])
        self.assertEqual(backend.stop_calls, 1)

    def test_smoke_test_teardown_on_failure(self):
        backend = FakeBackend(fail_at=("smoke_test",))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                runner.run_smoke_test(backend=backend, output_dir=Path(tmp) / "smoke")
            record = json.loads((Path(tmp) / "smoke" / "smoke_result.json").read_text())
        self.assertFalse(record["passed"])
        self.assertEqual(backend.stop_calls, 1)


class ProvenanceTest(unittest.TestCase):
    def test_probe_tool_versions_offline_safe(self):
        tools = runner.probe_tool_versions()
        for key in ("python", "os", "kernel", "mininet", "openvswitch", "os_ken",
                    "iperf3", "iproute2"):
            self.assertIn(key, tools)
            self.assertIsInstance(tools[key], str)
            self.assertTrue(tools[key])
        self.assertEqual(tools["python"], __import__("platform").python_version())
        tools = runner.probe_tool_versions({"custom": "1.0"})
        self.assertEqual(tools["custom"], "1.0")

    def test_probe_git_state_overrides(self):
        commit, dirty = runner.probe_git_state(commit=SAMPLE_COMMIT, dirty=False)
        self.assertEqual((commit, dirty), (SAMPLE_COMMIT, False))
        commit, dirty = runner.probe_git_state(REPO_ROOT)
        self.assertEqual(len(commit), 40)
        self.assertIsInstance(dirty, bool)

    def test_git_commit_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            with self.assertRaises(RuntimeError):
                runner.run_experiment(
                    topology_path=str(DIAMOND_PATH), seed=42,
                    experiment_id="x", run_id="r", trial_index=1,
                    output_dir=Path(tmp) / "run", backend=FakeBackend(),
                    git_commit="deadbeef",
                    clock=clock, sleeper=FakeSleeper(clock),
                )


class _FakeTimeModule:
    """Replacement for the ``time`` module used inside runner for CLI tests."""

    _real_time = __import__("time").time
    _epoch_base = _real_time()

    def __init__(self, clock):
        self.clock = clock

    def monotonic(self):
        return self.clock()

    def time(self):
        return _FakeTimeModule._epoch_base + (self.clock() - 1000.0)

    def sleep(self, seconds):
        self.clock.t += max(0.0, seconds)


class CliTest(unittest.TestCase):
    def _write_summaries(self, tmp):
        import copy
        from tests.test_metrics import sample_summary
        a = sample_summary()
        b = sample_summary()
        path_a = Path(tmp) / "summary_a.json"
        path_b = Path(tmp) / "summary_b.json"
        metrics.write_summary(path_a, a)
        metrics.write_summary(path_b, b)
        return str(path_a), str(path_b), b

    def test_parser_defaults_and_flags(self):
        parser = runner.build_arg_parser()
        args = parser.parse_args([])
        self.assertEqual(args.mode, "offline")
        self.assertEqual(args.trial_index, 1)
        args = parser.parse_args([
            "--mode", "live", "--topology", "scenarios/diamond-v1.json",
            "--seed", "42", "--experiment-id", "e", "--run-id", "r",
            "--trial-index", "2", "--output-dir", "artifacts/x",
            "--poll-interval", "0.5", "--probe-interval", "0.25",
        ])
        self.assertEqual(args.mode, "live")
        self.assertEqual(args.poll_interval, 0.5)
        self.assertEqual(args.probe_interval, 0.25)
        compare = parser.parse_args(["--compare", "a.json", "b.json"])
        self.assertEqual(compare.compare, ["a.json", "b.json"])

    def test_compare_matching_and_mismatching_summaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b, _ = self._write_summaries(tmp)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = runner.main(["--compare", a, b])
            self.assertEqual(code, 0)
            comparison = json.loads(stdout.getvalue())
            self.assertTrue(comparison["matches"])

            from tests.test_metrics import sample_summary
            different = sample_summary(seed=7)
            path_c = str(Path(tmp) / "summary_c.json")
            metrics.write_summary(path_c, different)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = runner.main(["--compare", a, path_c])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout.getvalue())["matches"])

    def test_offline_cli_end_to_end(self):
        clock = FakeClock()
        import unittest.mock as mock
        with mock.patch.object(runner, "time", _FakeTimeModule(clock)):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "artifacts"
                code = runner.main([
                    "--mode", "offline", "--topology", str(DIAMOND_PATH),
                    "--seed", "7", "--experiment-id", "cli-test", "--run-id", "cli-run",
                    "--trial-index", "1", "--output-dir", str(out),
                    "--git-commit", SAMPLE_COMMIT,
                ])
                self.assertEqual(code, 0)
                summary = metrics.read_summary(out / "summary.json")
                self.assertEqual(summary["execution_mode"], "offline-dry-run")
                validate_manifest(read_manifest(out / "manifest.json"))

    def test_smoke_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "smoke"
            code = runner.main(["--mode", "offline", "--smoke-test",
                                "--output-dir", str(out)])
            self.assertEqual(code, 0)
            record = json.loads((out / "smoke_result.json").read_text())
            self.assertTrue(record["passed"])


if __name__ == "__main__":
    unittest.main()
